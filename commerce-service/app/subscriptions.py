"""订阅生命周期：管理员开通、续期、套餐变更、预约切换与终止。

规则摘要（后台手动续期）
========================

- ``subscription(con, user_id, at)`` 返回在 ``at`` 时刻真正生效的订阅段：
  状态为 ``active`` 或 ``scheduled``，且 ``starts_at <= at < expires_at``。
  过去只看 ``status='active'`` 与 ``expires_at``，不检查 ``starts_at``，
  无法表达“到期后生效”的预约订阅。
- 同套餐续期：在现有到期日上顺延，不新建订阅段；如果后面还有预约段，
  预约段整体顺延同样的天数，保持首尾相接。
- 更换套餐（立即生效）：新套餐从当前时刻生效，旧套餐剩余时间按天顺延到新套餐：
  新到期日 = 旧到期日 + 本次天数；旧段标记为 ``replaced``。
- 更换套餐（到期后生效）：当前套餐继续有效到原到期日，新套餐以 ``scheduled``
  状态排队，在原到期日生效并持续本次天数。
- 立即生效并重新计时：显式放弃当前剩余时间，从今天起重新计算本次天数。
  仅用于纠错等特殊场景，预览和页面都会给出明确警告。
- 任一操作后，生效中与预约中的订阅段共享同一个用户级单调修订号 ``revision``；
  历史段保留其被替换时的修订号。

``quote_grant`` 只读地计算结果，供后台预览接口使用；``apply_grant`` 在同一个
写事务内重新计算并落库，保证预览与提交一致。``auto`` 模式的推荐策略：

- 没有生效中的订阅：立即开通；
- 同套餐：到期日顺延；
- 新套餐包含当前套餐的全部权益且席位数不少于当前套餐：立即生效并顺延剩余时间
  （用户不会损失任何已购权益）；
- 其余情况（降级或跨级）：到期后生效，避免提前收回用户已购买的剩余时间。
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta, timezone

from .db import iso, now

BEIJING = timezone(timedelta(hours=8))

MODE_AUTO = "auto"
MODE_EXTEND = "extend"
MODE_CARRY = "immediate_carry"
MODE_RESET = "immediate_reset"
MODE_AFTER = "after_expiry"
MODE_NEW = "new"
ALLOWED_MODES = (MODE_AUTO, MODE_EXTEND, MODE_CARRY, MODE_RESET, MODE_AFTER)

MIN_DAYS = 1
MAX_DAYS = 3650

MODE_LABELS = {
    MODE_NEW: "立即开通",
    MODE_EXTEND: "同套餐续期 · 到期日顺延",
    MODE_CARRY: "立即生效 · 剩余时间顺延",
    MODE_RESET: "立即生效 · 重新计时",
    MODE_AFTER: "到期后生效 · 预约",
}

GRANT_ACTION_LABELS = {
    MODE_NEW: "开通订阅",
    MODE_EXTEND: "同套餐续期",
    MODE_CARRY: "立即切换 · 剩余顺延",
    MODE_RESET: "立即切换 · 重新计时",
    MODE_AFTER: "预约到期后切换",
    "cancel_scheduled": "取消预约",
    "terminate": "终止订阅",
}

DATA_SOURCE_LABELS = {
    "database": "本地数据库",
    "xer": "XER 文件",
    "eppm": "EPPM",
    "pmdb": "SQL Server / Oracle",
}

STATUS_LABELS = {
    "active": "生效中",
    "scheduled": "待生效",
    "expired": "已到期",
    "replaced": "已变更",
    "cancelled": "已终止",
}

SOURCE_LABELS = {"manual": "管理员手动", "order": "订单开通"}

_SUB_SELECT = """SELECT s.*, p.code, p.name AS plan_name, p.seats, p.features_json
                 FROM subscriptions s JOIN plans p ON p.id = s.plan_id"""


# ---------------------------------------------------------------------------
# 时间与特性辅助
# ---------------------------------------------------------------------------


def _utc(value: datetime | None = None) -> datetime:
    if value is None:
        return now()
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _days_between(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 86400.0


def _ceil_days(days: float) -> int:
    return max(0, math.ceil(days - 1e-9))


def _fmt(value: datetime) -> str:
    return value.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")


def _fmt_date(value: datetime | str | None) -> str:
    if value is None:
        return "—"
    parsed = _parse(value) if isinstance(value, str) else value
    return parsed.astimezone(BEIJING).strftime("%Y-%m-%d")


def format_local(value: datetime | str | None) -> str:
    """把数据库中的 ISO 时间格式化为北京时间，供网页模板展示。"""
    if not value:
        return "—"
    try:
        parsed = _parse(value) if isinstance(value, str) else _utc(value)
    except ValueError:
        return str(value)
    return _fmt(parsed)


def _validate_days(days: int) -> None:
    if isinstance(days, bool) or not isinstance(days, int) or not MIN_DAYS <= days <= MAX_DAYS:
        raise ValueError(f"授权天数应为 {MIN_DAYS} 至 {MAX_DAYS} 天的整数")


def plan_features(row) -> dict:
    """与客户端 ``require_tool`` 的风控语义保持一致：只有显式 False 才关闭。"""
    try:
        raw = json.loads(row["features_json"] or "{}")
    except (TypeError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    sources = raw.get("data_sources") or []
    if not isinstance(sources, list):
        sources = []
    return {
        "writes": raw.get("writes") is not False,
        "shop": raw.get("shop") is not False,
        "data_sources": sorted({str(source) for source in sources}),
        "seats": int(row["seats"] or 1),
    }


def _capabilities(features: dict) -> dict[str, str]:
    items: dict[str, str] = {}
    if features["writes"]:
        items["writes"] = "P6 写操作"
    if features["shop"]:
        items["shop"] = "技能商店"
    for source in features["data_sources"]:
        items[f"source:{source}"] = DATA_SOURCE_LABELS.get(source, source)
    return items


def features_text(features: dict) -> str:
    parts = [
        f"{features['seats']} 台设备",
        "允许写入" if features["writes"] else "只读",
        "技能商店" if features["shop"] else "无技能商店",
    ]
    if features["data_sources"]:
        parts.append(" / ".join(DATA_SOURCE_LABELS.get(source, source) for source in features["data_sources"]))
    else:
        parts.append("数据源未限制")
    return " · ".join(parts)


def plan_view(row) -> dict:
    features = plan_features(row)
    return {
        "id": row["id"],
        "code": row["code"],
        "name": row["name"],
        "seats": features["seats"],
        "features": features,
        "feature_text": features_text(features),
    }


def _dominates(target: dict, current: dict) -> bool:
    """新套餐是否覆盖当前套餐的全部权益（含席位）。"""
    return (
        (target["writes"] or not current["writes"])
        and (target["shop"] or not current["shop"])
        and set(current["data_sources"]) <= set(target["data_sources"])
        and target["seats"] >= current["seats"]
    )


def _capability_diff(current: dict | None, target: dict) -> tuple[list[str], list[str]]:
    target_items = _capabilities(target)
    if current is None:
        return list(target_items.values()), []
    current_items = _capabilities(current)
    gained = [label for key, label in target_items.items() if key not in current_items]
    lost = [label for key, label in current_items.items() if key not in target_items]
    if target["seats"] > current["seats"]:
        gained.append(f"设备席位 {current['seats']} → {target['seats']} 台")
    elif target["seats"] < current["seats"]:
        lost.append(f"设备席位 {current['seats']} → {target['seats']} 台")
    return gained, lost


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------


def subscription(con, user_id: int, at: datetime | None = None):
    """返回 ``at`` 时刻生效中的订阅（含套餐字段）。

    ``scheduled`` 段在其 ``starts_at`` 到达后自然成为当前订阅，无须等待后台改状态。
    """
    stamp = iso(_utc(at))
    return con.execute(
        f"""{_SUB_SELECT}
            WHERE s.user_id = ? AND s.status IN ('active', 'scheduled')
              AND s.starts_at <= ? AND s.expires_at > ?
            ORDER BY s.expires_at DESC, s.id DESC LIMIT 1""",
        (user_id, stamp, stamp),
    ).fetchone()


def scheduled_subscriptions(con, user_id: int, at: datetime | None = None):
    """返回尚未开始的预约订阅段，按生效顺序排列。"""
    stamp = iso(_utc(at))
    return con.execute(
        f"""{_SUB_SELECT}
            WHERE s.user_id = ? AND s.status = 'scheduled' AND s.starts_at > ? AND s.expires_at > ?
            ORDER BY s.starts_at, s.id""",
        (user_id, stamp, stamp),
    ).fetchall()


def _next_revision(con, user_id: int) -> int:
    row = con.execute(
        "SELECT COALESCE(MAX(revision), 0) AS revision FROM subscriptions WHERE user_id = ?", (user_id,)
    ).fetchone()
    return int(row["revision"]) + 1


def _segment(row) -> dict:
    starts, expires = _parse(row["starts_at"]), _parse(row["expires_at"])
    features = plan_features(row)
    return {
        "subscription_id": row["id"],
        "plan_id": row["plan_id"],
        "plan_code": row["code"],
        "plan_name": row["plan_name"],
        "starts_at": iso(starts),
        "expires_at": iso(expires),
        "status": row["status"],
        "days": _ceil_days(_days_between(starts, expires)),
        "feature_text": features_text(features),
    }


def _new_segment(plan_row, starts: datetime, expires: datetime, status: str) -> dict:
    features = plan_features(plan_row)
    return {
        "subscription_id": None,
        "plan_id": plan_row["id"],
        "plan_code": plan_row["code"],
        "plan_name": plan_row["name"],
        "starts_at": iso(starts),
        "expires_at": iso(expires),
        "status": status,
        "days": _ceil_days(_days_between(starts, expires)),
        "feature_text": features_text(features),
    }


def _shifted(segments: list[dict], anchor: datetime) -> list[dict]:
    """把预约段首尾相接地排到 ``anchor`` 之后，每段自身天数不变。"""
    cursor = anchor
    shifted: list[dict] = []
    for segment in segments:
        duration = _parse(segment["expires_at"]) - _parse(segment["starts_at"])
        shifted.append({**segment, "starts_at": iso(cursor), "expires_at": iso(cursor + duration)})
        cursor = cursor + duration
    return shifted


def _remaining_days(segments: list[dict], at: datetime) -> int:
    total_days = 0.0
    for segment in segments:
        start = max(_parse(segment["starts_at"]), at)
        end = _parse(segment["expires_at"])
        if end > start:
            total_days += _days_between(start, end)
    return _ceil_days(total_days)


def normalize_subscriptions(con, user_id: int, at: datetime | None = None) -> None:
    """在写事务中把状态推进到 ``at``：到期的置 expired，已到开始时间的预约置 active。"""
    stamp = iso(_utc(at))
    con.execute(
        """UPDATE subscriptions SET status = 'active'
           WHERE user_id = ? AND status = 'scheduled' AND starts_at <= ? AND expires_at > ?""",
        (user_id, stamp, stamp),
    )
    con.execute(
        """UPDATE subscriptions SET status = 'expired'
           WHERE user_id = ? AND status IN ('active', 'scheduled') AND expires_at <= ?""",
        (user_id, stamp),
    )


def _allowed_modes(cur_row, same_plan: bool) -> list[dict]:
    if cur_row is None:
        return [
            {
                "value": MODE_AUTO,
                "label": "立即开通（推荐）",
                "hint": "用户当前没有生效中的订阅，将立即开通所选套餐。",
                "danger": False,
                "recommended": True,
            }
        ]
    if same_plan:
        return [
            {
                "value": MODE_AUTO,
                "label": "到期日顺延（推荐）",
                "hint": "在当前到期日基础上增加天数；已排队的预约订阅同步顺延。",
                "danger": False,
                "recommended": True,
            },
            {
                "value": MODE_AFTER,
                "label": "排到预约队列末尾",
                "hint": "在现有预约之后追加一段同套餐订阅，当前到期日不变。",
                "danger": False,
                "recommended": False,
            },
            {
                "value": MODE_RESET,
                "label": "从现在重新计时",
                "hint": "放弃当前剩余时间，从今天起重新计算本次天数。",
                "danger": True,
                "recommended": False,
            },
        ]
    return [
        {
            "value": MODE_AUTO,
            "label": "智能推荐（推荐）",
            "hint": "升级立即生效并顺延剩余时间；降级或跨级到期后生效。",
            "danger": False,
            "recommended": True,
        },
        {
            "value": MODE_CARRY,
            "label": "立即生效 · 顺延剩余时间",
            "hint": "新套餐立即生效，新到期日 = 原到期日 + 本次天数。",
            "danger": False,
            "recommended": False,
        },
        {
            "value": MODE_AFTER,
            "label": "到期后生效 · 预约",
            "hint": "当前套餐用到到期日，之后新套餐生效并持续本次天数。",
            "danger": False,
            "recommended": False,
        },
        {
            "value": MODE_RESET,
            "label": "立即生效 · 重新计时",
            "hint": "新套餐立即生效，从今天起重新计算本次天数，放弃剩余时间。",
            "danger": True,
            "recommended": False,
        },
    ]


# ---------------------------------------------------------------------------
# 预览（只读）
# ---------------------------------------------------------------------------


def quote_grant(
    con,
    user_id: int,
    plan_id: int,
    days: int,
    mode: str = MODE_AUTO,
    at: datetime | None = None,
) -> dict:
    """计算一次开通/续期/变更的结果，不写入数据库。"""
    stamp = _utc(at)
    _validate_days(days)
    if mode not in ALLOWED_MODES:
        raise ValueError("无效的生效方式")
    if not con.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
        raise LookupError("用户不存在")
    target_row = con.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
    if target_row is None:
        raise LookupError("套餐不存在")

    target = plan_features(target_row)
    cur_row = subscription(con, user_id, at=stamp)
    sched_rows = scheduled_subscriptions(con, user_id, at=stamp)
    cur = _segment(cur_row) if cur_row is not None else None
    cur_features = plan_features(cur_row) if cur_row is not None else None
    sched = [_segment(row) for row in sched_rows]
    same_plan = cur_row is not None and cur_row["plan_id"] == plan_id

    if cur_row is None:
        resolved = MODE_NEW
    elif mode == MODE_AUTO:
        if same_plan:
            resolved = MODE_EXTEND
        elif _dominates(target, cur_features):
            resolved = MODE_CARRY
        else:
            resolved = MODE_AFTER
    elif mode == MODE_EXTEND:
        if not same_plan:
            raise ValueError("“同套餐续期”仅适用于当前套餐；更换套餐请选择“立即生效”或“到期后生效”")
        resolved = MODE_EXTEND
    elif mode == MODE_CARRY:
        resolved = MODE_EXTEND if same_plan else MODE_CARRY
    elif mode == MODE_RESET:
        resolved = MODE_RESET
    else:
        resolved = MODE_AFTER

    delta = timedelta(days=days)
    cur_expiry = _parse(cur_row["expires_at"]) if cur_row is not None else None
    cur_remaining = _ceil_days(_days_between(stamp, cur_expiry)) if cur_expiry is not None else 0

    if resolved == MODE_NEW:
        new_expiry = stamp + delta
        after = [_new_segment(target_row, stamp, new_expiry, "active")] + _shifted(sched, new_expiry)
    elif resolved == MODE_EXTEND:
        new_expiry = cur_expiry + delta
        extended = {
            **cur,
            "expires_at": iso(new_expiry),
            "status": "active",
            "days": _ceil_days(_days_between(_parse(cur["starts_at"]), new_expiry)),
        }
        after = [extended] + _shifted(sched, new_expiry)
    elif resolved == MODE_CARRY:
        new_expiry = cur_expiry + delta
        after = [_new_segment(target_row, stamp, new_expiry, "active")] + _shifted(sched, new_expiry)
    elif resolved == MODE_RESET:
        new_expiry = stamp + delta
        after = [_new_segment(target_row, stamp, new_expiry, "active")] + _shifted(sched, new_expiry)
    else:  # MODE_AFTER
        if sched:
            tail_start = _parse(sched[-1]["expires_at"])
            if sched[-1]["plan_id"] == plan_id:
                new_expiry = tail_start + delta
                merged = {
                    **sched[-1],
                    "expires_at": iso(new_expiry),
                    "days": _ceil_days(_days_between(_parse(sched[-1]["starts_at"]), new_expiry)),
                }
                after = [cur, *sched[:-1], merged]
            else:
                new_expiry = tail_start + delta
                after = [cur, *sched, _new_segment(target_row, tail_start, new_expiry, "scheduled")]
        else:
            new_expiry = cur_expiry + delta
            after = [cur, _new_segment(target_row, cur_expiry, new_expiry, "scheduled")]

    before = ([cur] if cur is not None else []) + sched
    remaining_before = _remaining_days(before, stamp)
    remaining_after = _remaining_days(after, stamp)
    gained, lost = _capability_diff(cur_features, target)
    warnings: list[str] = []
    notes: list[str] = []
    target_name = target_row["name"]
    cur_name = cur["plan_name"] if cur is not None else ""

    if resolved == MODE_NEW:
        summary = f"立即开通「{target_name}」{days} 天，有效期至 {_fmt(new_expiry)}（北京时间）。"
    elif resolved == MODE_EXTEND:
        summary = (
            f"「{target_name}」在现有到期日基础上顺延 {days} 天："
            f"{_fmt(cur_expiry)} → {_fmt(new_expiry)}，共剩余 {remaining_after} 天。"
        )
    elif resolved == MODE_CARRY:
        summary = (
            f"立即切换为「{target_name}」并顺延剩余时间：本次 {days} 天 + 原套餐剩余时间，"
            f"新到期日 {_fmt(new_expiry)}，共剩余 {remaining_after} 天。"
        )
    elif resolved == MODE_RESET:
        summary = f"立即切换为「{target_name}」并从现在重新计时 {days} 天，新到期日 {_fmt(new_expiry)}。"
    elif sched and sched[-1]["plan_id"] == plan_id:
        summary = (
            f"「{target_name}」的预约段延长 {days} 天：{_fmt(_parse(sched[-1]['starts_at']))} 起，"
            f"至 {_fmt(new_expiry)}，共剩余 {remaining_after} 天。"
        )
    else:
        summary = (
            f"「{cur_name}」继续有效至 {_fmt(cur_expiry)}，之后「{target_name}」生效 {days} 天"
            f"（{_fmt(cur_expiry)} 至 {_fmt(new_expiry)}），共剩余 {remaining_after} 天。"
        )

    if cur_row is not None:
        if resolved == MODE_RESET and cur_remaining > 0:
            warning = (
                f"将从现在起重新计时 {days} 天，当前「{cur_name}」剩余 {cur_remaining} 天"
                f"（至 {_fmt(cur_expiry)}）将被放弃，新到期日为 {_fmt(new_expiry)}。"
            )
            if new_expiry < cur_expiry:
                warning += "用户可用期会比现在缩短。"
            warnings.append(warning)
        if resolved in (MODE_CARRY, MODE_RESET) and lost:
            warnings.append("新套餐立即生效后将收回：" + "、".join(lost) + "。")
        if resolved == MODE_AFTER and lost:
            notes.append(
                f"当前套餐的以下权益将保留至 {_fmt(cur_expiry)}，到期后不再提供：" + "、".join(lost) + "。"
            )
        if resolved == MODE_AFTER and gained:
            notes.append(f"新增权益将于 {_fmt(cur_expiry)} 起生效：" + "、".join(gained) + "。")
    if resolved == MODE_AFTER and sched and sched[-1]["plan_id"] == plan_id:
        notes.append(f"预约队列末尾已是「{target_name}」，本次 {days} 天直接合并到该预约段。")
    if resolved in (MODE_NEW, MODE_EXTEND, MODE_CARRY, MODE_RESET) and sched:
        notes.append(f"已排队的 {len(sched)} 段预约订阅将整体顺延到新的到期日之后，各自天数不变。")
    if resolved == MODE_CARRY:
        notes.append("剩余时间按天等量顺延：新到期日 = 原到期日 + 本次天数。")

    reason = ""
    if cur_row is not None and mode == MODE_AUTO:
        if same_plan:
            reason = "自动策略：套餐未变化，直接在现有到期日上顺延。"
        elif resolved == MODE_CARRY:
            reason = (
                "自动策略：新套餐包含当前套餐的全部权益且席位不少于当前套餐，"
                "立即生效并顺延剩余时间，用户不会损失任何已购权益。"
            )
        else:
            reason = (
                "自动策略：新套餐会减少当前权益（降级或跨级），默认到期后生效，"
                "避免提前收回用户已购买的剩余时间。"
            )

    def _decorate(segments: list[dict]) -> list[dict]:
        return [
            {
                **segment,
                "starts_local": _fmt(_parse(segment["starts_at"])),
                "ends_local": _fmt(_parse(segment["expires_at"])),
            }
            for segment in segments
        ]

    return {
        "user_id": user_id,
        "plan_id": plan_id,
        "plan_code": target_row["code"],
        "plan_name": target_name,
        "plan_feature_text": features_text(target),
        "days": days,
        "requested_mode": mode,
        "mode": resolved,
        "mode_label": MODE_LABELS[resolved],
        "summary": summary,
        "reason": reason,
        "revision": _next_revision(con, user_id),
        "current": (
            {
                **cur,
                "remaining_days": cur_remaining,
                "starts_local": _fmt(_parse(cur["starts_at"])),
                "expires_local": _fmt(cur_expiry),
            }
            if cur is not None
            else None
        ),
        "scheduled": _decorate(sched),
        "timeline_before": _decorate(before),
        "timeline_after": _decorate(after),
        "chain_end_before": iso(_parse(before[-1]["expires_at"])) if before else None,
        "chain_end_after": iso(_parse(after[-1]["expires_at"])) if after else None,
        "expires_at": iso(new_expiry),
        "effective_at": iso(stamp),
        "remaining_before_days": remaining_before,
        "remaining_after_days": remaining_after,
        "delta_days": remaining_after - remaining_before,
        "gained": gained,
        "lost": lost,
        "warnings": warnings,
        "notes": notes,
        "allowed_modes": _allowed_modes(cur_row, same_plan),
        "recommended_mode": MODE_AUTO,
        "can_apply": True,
        "blocked_reason": "",
    }


# ---------------------------------------------------------------------------
# 落库
# ---------------------------------------------------------------------------


def _shift_scheduled(con, rows, anchor: datetime) -> None:
    cursor = anchor
    for row in rows:
        duration = _parse(row["expires_at"]) - _parse(row["starts_at"])
        con.execute(
            "UPDATE subscriptions SET starts_at = ?, expires_at = ? WHERE id = ?",
            (iso(cursor), iso(cursor + duration), row["id"]),
        )
        cursor = cursor + duration


def _set_live_revision(con, user_id: int, revision: int) -> None:
    con.execute(
        "UPDATE subscriptions SET revision = ? WHERE user_id = ? AND status IN ('active', 'scheduled')",
        (revision, user_id),
    )


def _insert_grant(
    con,
    *,
    user_id: int,
    actor: str,
    action: str,
    plan_id: int,
    plan_name: str,
    days: int,
    mode: str,
    note: str,
    before_plan: str,
    after_plan: str,
    before_expires_at: str | None,
    after_expires_at: str | None,
    detail: dict,
    at: datetime,
) -> int:
    cursor = con.execute(
        """INSERT INTO subscription_grants(
               user_id, actor, action, plan_id, plan_name, days, mode, note,
               before_plan, after_plan, before_expires_at, after_expires_at, detail_json, created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            user_id,
            actor,
            action,
            plan_id,
            plan_name,
            days,
            mode,
            note,
            before_plan,
            after_plan,
            before_expires_at,
            after_expires_at,
            json.dumps(detail, ensure_ascii=False),
            iso(at),
        ),
    )
    return int(cursor.lastrowid)


def apply_grant(
    con,
    user_id: int,
    plan_id: int,
    days: int,
    mode: str = MODE_AUTO,
    *,
    note: str = "",
    operator: str = "",
    source: str = "manual",
    source_order_id: int | None = None,
    at: datetime | None = None,
) -> dict:
    """在调用方的写事务内执行一次订阅变更，返回与预览一致的报价及落库结果。"""
    stamp = _utc(at)
    note = (note or "").strip()[:200]
    normalize_subscriptions(con, user_id, at=stamp)
    quote = quote_grant(con, user_id, plan_id, days, mode, at=stamp)
    resolved = quote["mode"]
    revision = quote["revision"]
    cur_row = subscription(con, user_id, at=stamp)
    sched_rows = scheduled_subscriptions(con, user_id, at=stamp)

    def insert_segment(plan: int, starts: datetime, expires: datetime, status: str) -> int:
        cursor = con.execute(
            """INSERT INTO subscriptions(
                   user_id, plan_id, starts_at, expires_at, status, revision, source_order_id,
                   created_at, source, granted_days, note, operator)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                user_id,
                plan,
                iso(starts),
                iso(expires),
                status,
                revision,
                source_order_id,
                iso(stamp),
                source,
                days,
                note,
                operator,
            ),
        )
        return int(cursor.lastrowid)

    subscription_id: int
    if resolved == MODE_NEW:
        new_expiry = stamp + timedelta(days=days)
        subscription_id = insert_segment(plan_id, stamp, new_expiry, "active")
        _shift_scheduled(con, sched_rows, new_expiry)
    elif resolved == MODE_EXTEND:
        new_expiry = _parse(cur_row["expires_at"]) + timedelta(days=days)
        con.execute(
            "UPDATE subscriptions SET expires_at = ?, revision = ?, granted_days = COALESCE(granted_days, 0) + ?, "
            "operator = ? WHERE id = ?",
            (iso(new_expiry), revision, days, operator or cur_row["operator"], cur_row["id"]),
        )
        subscription_id = int(cur_row["id"])
        _shift_scheduled(con, sched_rows, new_expiry)
    elif resolved in (MODE_CARRY, MODE_RESET):
        old_expiry = _parse(cur_row["expires_at"])
        new_expiry = old_expiry + timedelta(days=days) if resolved == MODE_CARRY else stamp + timedelta(days=days)
        con.execute(
            "UPDATE subscriptions SET status = 'replaced', replaced_at = ? WHERE id = ?",
            (iso(stamp), cur_row["id"]),
        )
        subscription_id = insert_segment(plan_id, stamp, new_expiry, "active")
        _shift_scheduled(con, sched_rows, new_expiry)
    else:  # MODE_AFTER
        if sched_rows:
            tail_row = sched_rows[-1]
            tail_start = _parse(tail_row["expires_at"])
            if tail_row["plan_id"] == plan_id:
                new_expiry = tail_start + timedelta(days=days)
                con.execute(
                    "UPDATE subscriptions SET expires_at = ?, revision = ?, "
                    "granted_days = COALESCE(granted_days, 0) + ?, operator = ? WHERE id = ?",
                    (iso(new_expiry), revision, days, operator or tail_row["operator"], tail_row["id"]),
                )
                subscription_id = int(tail_row["id"])
            else:
                new_expiry = tail_start + timedelta(days=days)
                subscription_id = insert_segment(plan_id, tail_start, new_expiry, "scheduled")
        else:
            tail_start = _parse(cur_row["expires_at"])
            new_expiry = tail_start + timedelta(days=days)
            subscription_id = insert_segment(plan_id, tail_start, new_expiry, "scheduled")
    _set_live_revision(con, user_id, revision)

    after_current = subscription(con, user_id, at=stamp)
    before_plan = quote["current"]["plan_name"] if quote["current"] else "未开通"
    after_plan = after_current["plan_name"] if after_current is not None else quote["plan_name"]
    grant_id = _insert_grant(
        con,
        user_id=user_id,
        actor=operator,
        action=resolved,
        plan_id=plan_id,
        plan_name=quote["plan_name"],
        days=days,
        mode=mode,
        note=note,
        before_plan=before_plan,
        after_plan=after_plan,
        before_expires_at=quote["chain_end_before"],
        after_expires_at=quote["chain_end_after"],
        detail={
            "summary": quote["summary"],
            "reason": quote["reason"],
            "warnings": quote["warnings"],
            "notes": quote["notes"],
            "gained": quote["gained"],
            "lost": quote["lost"],
            "timeline_before": quote["timeline_before"],
            "timeline_after": quote["timeline_after"],
        },
        at=stamp,
    )
    quote.update(
        {
            "grant_id": grant_id,
            "subscription_id": subscription_id,
            "note": note,
            "operator": operator,
            "source": source,
        }
    )
    return quote


def cancel_scheduled(
    con,
    user_id: int,
    subscription_id: int,
    *,
    actor: str = "",
    note: str = "",
    at: datetime | None = None,
) -> dict:
    """取消一段尚未生效的预约订阅，后面的预约段自动前移补齐。"""
    stamp = _utc(at)
    note = (note or "").strip()[:200]
    normalize_subscriptions(con, user_id, at=stamp)
    row = con.execute(f"{_SUB_SELECT} WHERE s.id = ? AND s.user_id = ?", (subscription_id, user_id)).fetchone()
    if row is None:
        raise LookupError("订阅记录不存在")
    if row["status"] != "scheduled" or _parse(row["starts_at"]) <= stamp:
        raise ValueError("只有尚未生效的预约订阅可以取消；生效中的订阅请使用“终止订阅”")
    cur_row = subscription(con, user_id, at=stamp)
    sched_rows = scheduled_subscriptions(con, user_id, at=stamp)
    before = ([_segment(cur_row)] if cur_row is not None else []) + [_segment(r) for r in sched_rows]
    before_end = before[-1]["expires_at"] if before else None
    before_plan = cur_row["plan_name"] if cur_row is not None else "未开通"
    revision = _next_revision(con, user_id)
    con.execute(
        "UPDATE subscriptions SET status = 'cancelled', cancelled_at = ? WHERE id = ?",
        (iso(stamp), subscription_id),
    )
    remaining = [r for r in sched_rows if r["id"] != subscription_id]
    anchor = _parse(cur_row["expires_at"]) if cur_row is not None else stamp
    _shift_scheduled(con, remaining, anchor)
    _set_live_revision(con, user_id, revision)
    after = ([_segment(cur_row)] if cur_row is not None else []) + [_segment(r) for r in remaining]
    after_end = after[-1]["expires_at"] if after else None
    summary = f"已取消预约「{row['plan_name']}」（原定 {_fmt(_parse(row['starts_at']))} 生效）。"
    grant_id = _insert_grant(
        con,
        user_id=user_id,
        actor=actor,
        action="cancel_scheduled",
        plan_id=row["plan_id"],
        plan_name=row["plan_name"],
        days=0,
        mode="",
        note=note,
        before_plan=before_plan,
        after_plan=before_plan,
        before_expires_at=before_end,
        after_expires_at=after_end,
        detail={"summary": summary, "cancelled_subscription_id": subscription_id},
        at=stamp,
    )
    return {
        "grant_id": grant_id,
        "subscription_id": subscription_id,
        "summary": summary,
        "before_expires_at": before_end,
        "after_expires_at": after_end,
    }


def terminate_subscriptions(
    con,
    user_id: int,
    *,
    actor: str = "",
    note: str = "",
    at: datetime | None = None,
) -> dict:
    """立即终止用户当前生效及排队中的全部订阅。"""
    stamp = _utc(at)
    note = (note or "").strip()[:200]
    normalize_subscriptions(con, user_id, at=stamp)
    live = con.execute(
        f"""{_SUB_SELECT}
            WHERE s.user_id = ? AND s.status IN ('active', 'scheduled') AND s.expires_at > ?
            ORDER BY s.starts_at, s.id""",
        (user_id, iso(stamp)),
    ).fetchall()
    if not live:
        raise ValueError("该用户当前没有可终止的订阅")
    cur_row = subscription(con, user_id, at=stamp)
    before_end = iso(max(_parse(r["expires_at"]) for r in live))
    before_plan = cur_row["plan_name"] if cur_row is not None else live[0]["plan_name"]
    revision = _next_revision(con, user_id)
    for row in live:
        con.execute(
            "UPDATE subscriptions SET status = 'cancelled', cancelled_at = ?, revision = ? WHERE id = ?",
            (iso(stamp), revision, row["id"]),
        )
    summary = f"已终止「{before_plan}」及全部后续预约，该用户立即失去订阅权益。"
    grant_id = _insert_grant(
        con,
        user_id=user_id,
        actor=actor,
        action="terminate",
        plan_id=live[0]["plan_id"],
        plan_name=before_plan,
        days=0,
        mode="",
        note=note,
        before_plan=before_plan,
        after_plan="已终止",
        before_expires_at=before_end,
        after_expires_at=None,
        detail={"summary": summary, "cancelled": [int(r["id"]) for r in live]},
        at=stamp,
    )
    return {
        "grant_id": grant_id,
        "summary": summary,
        "before_expires_at": before_end,
        "after_expires_at": None,
        "cancelled": len(live),
    }


# ---------------------------------------------------------------------------
# 管理后台与个人中心视图
# ---------------------------------------------------------------------------


def _display_status(row, at: datetime) -> str:
    status = row["status"]
    if status in ("active", "scheduled"):
        if _parse(row["expires_at"]) <= at:
            return "expired"
        if _parse(row["starts_at"]) > at:
            return "scheduled"
        return "active"
    return status


def subscription_view(con, user_id: int, at: datetime | None = None, *, grant_limit: int = 30) -> dict:
    """后台用户行、个人中心与订阅历史对话框所需的完整视图数据。"""
    stamp = _utc(at)
    cur_row = subscription(con, user_id, at=stamp)
    sched_rows = scheduled_subscriptions(con, user_id, at=stamp)

    current = None
    if cur_row is not None:
        current = _segment(cur_row)
        current["remaining_days"] = _ceil_days(_days_between(stamp, _parse(cur_row["expires_at"])))
        current["starts_local"] = _fmt(_parse(cur_row["starts_at"]))
        current["expires_local"] = _fmt(_parse(cur_row["expires_at"]))

    scheduled = []
    for row in sched_rows:
        segment = _segment(row)
        segment["starts_local"] = _fmt(_parse(row["starts_at"]))
        segment["expires_local"] = _fmt(_parse(row["expires_at"]))
        scheduled.append(segment)

    live = ([current] if current is not None else []) + scheduled
    remaining = _remaining_days(live, stamp) if live else 0

    past_row = con.execute(
        f"""{_SUB_SELECT}
            WHERE s.user_id = ? AND s.expires_at <= ?
            ORDER BY s.expires_at DESC, s.id DESC LIMIT 1""",
        (user_id, iso(stamp)),
    ).fetchone()
    past = None
    if past_row is not None:
        past = {
            "plan_name": past_row["plan_name"],
            "expires_local": _fmt(_parse(past_row["expires_at"])),
        }

    if current is not None:
        state = "expiring" if current["remaining_days"] <= 14 else "active"
    elif scheduled:
        state = "scheduled"
    elif past is not None:
        state = "expired"
    else:
        state = "none"

    segments = []
    for row in con.execute(f"{_SUB_SELECT} WHERE s.user_id = ? ORDER BY s.id DESC", (user_id,)).fetchall():
        status = _display_status(row, stamp)
        segments.append(
            {
                "id": row["id"],
                "plan_name": row["plan_name"],
                "plan_code": row["code"],
                "starts_local": _fmt(_parse(row["starts_at"])),
                "expires_local": _fmt(_parse(row["expires_at"])),
                "status": status,
                "status_label": STATUS_LABELS.get(status, status),
                "source_label": SOURCE_LABELS.get(row["source"] or "manual", row["source"] or ""),
                "granted_days": row["granted_days"] or 0,
                "note": row["note"] or "",
                "cancellable": status == "scheduled",
            }
        )

    grants = []
    for row in con.execute(
        "SELECT * FROM subscription_grants WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user_id, grant_limit)
    ).fetchall():
        grants.append(
            {
                "id": row["id"],
                "actor": row["actor"],
                "action": row["action"],
                "action_label": GRANT_ACTION_LABELS.get(row["action"], row["action"]),
                "plan_name": row["plan_name"],
                "days": row["days"],
                "note": row["note"],
                "before_plan": row["before_plan"],
                "after_plan": row["after_plan"],
                "before_date": _fmt_date(row["before_expires_at"]) if row["before_expires_at"] else "—",
                "after_date": _fmt_date(row["after_expires_at"]) if row["after_expires_at"] else "已终止",
                "created_local": _fmt(_parse(row["created_at"])),
            }
        )

    return {
        "state": state,
        "current": current,
        "scheduled": scheduled,
        "remaining_days": remaining,
        "past": past,
        "segments": segments,
        "grants": grants,
    }
