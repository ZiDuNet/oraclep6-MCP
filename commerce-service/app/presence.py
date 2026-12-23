"""客户端活动统计（服务端）。

记录桌面客户端（托盘程序、MCP 服务进程）与设备授权会话上报的基础运行信息：安装标识、设备指纹哈希、
版本、操作系统、授权状态与工具调用次数。不包含项目、作业、资源、文件或任何客户业务数据。

规则：

- 携带有效 Bearer 访问令牌的上报按会话绑定到账号；服务端据此判定 ``licensed``。
- 没有令牌或令牌无效（例如授权过期、被解绑、被修改过的客户端、从源码运行的副本）的上报同样接收，
  只按安装标识与设备指纹归档，不返回任何鉴权信息，并在后台标记为未授权使用。
- 所有字段按白名单截断；任何解析问题只让这一条上报返回 400，不影响其它接口。
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from .db import iso, now

REPORT_KINDS = frozenset({"app_start", "heartbeat", "server_start", "tools"})
SESSION_KINDS = frozenset({"login", "refresh"})
ALL_KINDS = REPORT_KINDS | SESSION_KINDS

MAX_BODY = 96 * 1024  # bytes of one report
RAW_EVENT_DAYS = 120  # raw events are pruned after this; daily rollups stay
MAX_TOOLS = 200
MAX_COUNT = 10_000_000
BEIJING = timezone(timedelta(hours=8))

INSTALL_ID = re.compile(r"[A-Za-z0-9_.:-]{8,128}")
HWID_RE = re.compile(r"[0-9a-f]{16,64}")
TOOL_NAME = re.compile(r"[a-z0-9_]{1,64}")

# 服务端判定的标记
NO_ACCOUNT = "no_account"            # 使用中的设备从未关联到任何账号
UNLICENSED_USE = "unlicensed_use"    # 没有有效订阅却在调用工具
EXPIRED_USE = "expired_use"          # 账号订阅已到期或被停用，设备仍在使用
SOURCE_RUN = "source_run"            # 不是安装包/便携版，而是从源码运行的副本
HWID_CHANGED = "hwid_changed"        # 同一安装标识换了一台机器（设备指纹变化）
TOKEN_MISSING = "token_missing"      # 客户端自称已授权，但服务端没有收到有效令牌
DEVICE_MISMATCH = "device_mismatch"  # 令牌所属设备与上报的安装标识不一致
TOKEN_REJECTED = "token_rejected"    # 上报带了令牌，但令牌无效、过期或已被吊销
BLOCKED_START = "blocked_start"      # 客户端启动时被本地授权校验拦下

SUSPICIOUS_FLAGS = frozenset({NO_ACCOUNT, UNLICENSED_USE, EXPIRED_USE, SOURCE_RUN, HWID_CHANGED, DEVICE_MISMATCH,
                              TOKEN_MISSING, TOKEN_REJECTED})

FLAG_LABELS = {
    NO_ACCOUNT: "未关联账号",
    UNLICENSED_USE: "未授权调用工具",
    EXPIRED_USE: "到期后仍在使用",
    SOURCE_RUN: "源码运行",
    HWID_CHANGED: "设备指纹变化",
    TOKEN_MISSING: "无有效令牌",
    DEVICE_MISMATCH: "令牌与设备不符",
    TOKEN_REJECTED: "令牌无效或被吊销",
    BLOCKED_START: "启动被拦截",
}

PACKAGING_LABELS = {"frozen": "安装包", "source": "源码运行", "": "未上报"}

KIND_LABELS = {
    "app_start": "客户端启动",
    "heartbeat": "定时活动",
    "server_start": "MCP 服务启动",
    "tools": "工具调用",
    "login": "设备登录",
    "refresh": "令牌续期",
}


class ReportError(ValueError):
    """一条上报不符合格式；对应 HTTP 400。"""


# -- 频率限制：同一 IP 每小时最多这么多条上报 ----------------------------------------------
RATE_WINDOW = 3600.0
RATE_MAX = 600
_rate_lock = threading.Lock()
_rate: dict[str, deque] = {}


def allow_report(ip: str, at: float | None = None) -> bool:
    """滑动窗口限流。正常客户端每条路径每小时几十条，600 条的上限只拦滥用。"""
    stamp = time.monotonic() if at is None else at
    cutoff = stamp - RATE_WINDOW
    with _rate_lock:
        window = _rate.get(ip)
        if window is None:
            if len(_rate) > 5000:  # 不让随机 IP 撑爆内存
                for stale in [key for key, item in _rate.items() if not item or item[-1] < cutoff][:1000]:
                    _rate.pop(stale, None)
            window = _rate[ip] = deque()
        while window and window[0] < cutoff:
            window.popleft()
        if len(window) >= RATE_MAX:
            return False
        window.append(stamp)
        return True


def reset_rate_limit() -> None:
    with _rate_lock:
        _rate.clear()


# -- 输入清洗 ------------------------------------------------------------------------------
def _text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.replace("\x00", "").strip()[:limit]


def _count(value) -> int:
    if isinstance(value, bool):
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(number, MAX_COUNT))


def _tool_counts(value) -> dict[str, int]:
    out: dict[str, int] = {}
    if isinstance(value, dict):
        for name, count in list(value.items())[:MAX_TOOLS]:
            if isinstance(name, str) and TOOL_NAME.fullmatch(name):
                number = _count(count)
                if number:
                    out[name] = number
    return out


def parse(payload) -> dict:
    """校验并截断一条客户端上报为内部字典。"""
    if not isinstance(payload, dict):
        raise ReportError("报告格式错误")
    if payload.get("v") != 1:
        raise ReportError("不支持的报告版本")
    kind = payload.get("kind")
    if kind not in REPORT_KINDS:
        raise ReportError("未知的报告类型")
    install_id = payload.get("install_id")
    if not isinstance(install_id, str) or not INSTALL_ID.fullmatch(install_id):
        raise ReportError("安装标识无效")
    hwid = _text(payload.get("hwid"), 64).lower()
    if hwid and not HWID_RE.fullmatch(hwid):
        hwid = ""
    license_raw = payload.get("license") if isinstance(payload.get("license"), dict) else {}
    os_raw = payload.get("os") if isinstance(payload.get("os"), dict) else {}
    tools = _tool_counts(payload.get("tools"))
    denied = _tool_counts(payload.get("denied"))
    return {
        "kind": kind,
        "install_id": install_id,
        "hwid": hwid,
        "app_version": _text(payload.get("app_version"), 32),
        "channel": _text(payload.get("channel"), 24),
        "packaging": _text(payload.get("packaging"), 16),
        "transport": _text(payload.get("transport"), 16),
        "device_name": _text(payload.get("device_name"), 64),
        "os_name": _text(os_raw.get("name"), 40),
        "os_version": _text(os_raw.get("version"), 80),
        "arch": _text(os_raw.get("arch"), 24),
        "license_mode": _text(license_raw.get("mode"), 24),
        "license_valid": bool(license_raw.get("valid")),
        "plan": _text(license_raw.get("plan"), 40),
        "blocked": bool(payload.get("blocked")),
        "tools": tools,
        "denied": denied,
        "tool_calls": sum(tools.values()),
        "denied_calls": sum(denied.values()),
    }


def client_ip(request) -> tuple[str, str]:
    """(对端地址, 代理链原文)。uvicorn 只在受信代理转发时改写 request.client。"""
    peer = request.client.host if request.client else ""
    chain = _text(request.headers.get("x-forwarded-for", ""), 300)
    return _text(peer, 64), chain


# -- 写入 ----------------------------------------------------------------------------------
def local_day(stamp: datetime | None = None) -> str:
    return (stamp or now()).astimezone(BEIJING).strftime("%Y-%m-%d")


def _active_subscription(con, user_id: int):
    from .subscriptions import subscription as current_subscription

    return current_subscription(con, user_id)


def _upsert_install(con, report: dict, *, stamp: str, ip: str, user_id, email: str, plan: str,
                    licensed: bool, flags: set[str], row) -> None:
    day_flag = ",".join(sorted(flags))
    if row is None:
        con.execute(
            """INSERT INTO presence_installs(install_id,hwid,hwids,first_seen_at,last_seen_at,first_ip,last_ip,
                   user_id,email,plan,app_version,channel,packaging,os_name,os_version,arch,device_name,
                   licensed,ever_licensed,events,tool_calls,denied_calls,tool_totals_json,suspicious,flags)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                report["install_id"], report["hwid"], report["hwid"], stamp, stamp, ip, ip,
                user_id, email, plan, report["app_version"], report["channel"], report["packaging"],
                report["os_name"], report["os_version"], report["arch"], report["device_name"],
                int(licensed), int(licensed), 1, report["tool_calls"], report["denied_calls"],
                json.dumps(report["tools"], ensure_ascii=False), int(bool(flags & SUSPICIOUS_FLAGS)), day_flag,
            ),
        )
        return
    previous_flags = {item for item in (row["flags"] or "").split(",") if item}
    merged_flags = previous_flags | flags
    hwids = [item for item in (row["hwids"] or "").split(",") if item]
    if report["hwid"] and report["hwid"] not in hwids:
        hwids.append(report["hwid"])
    try:
        totals = json.loads(row["tool_totals_json"] or "{}")
        if not isinstance(totals, dict):
            totals = {}
    except ValueError:
        totals = {}
    for name, count in report["tools"].items():
        totals[name] = min(int(totals.get(name) or 0) + count, MAX_COUNT)
    con.execute(
        """UPDATE presence_installs SET
               hwid=CASE WHEN ?<>'' THEN ? ELSE hwid END, hwids=?, last_seen_at=?,
               last_ip=?, user_id=COALESCE(?,user_id), email=CASE WHEN ?<>'' THEN ? ELSE email END,
               plan=CASE WHEN ?<>'' THEN ? ELSE plan END,
               app_version=CASE WHEN ?<>'' THEN ? ELSE app_version END,
               channel=CASE WHEN ?<>'' THEN ? ELSE channel END,
               packaging=CASE WHEN ?<>'' THEN ? ELSE packaging END,
               os_name=CASE WHEN ?<>'' THEN ? ELSE os_name END,
               os_version=CASE WHEN ?<>'' THEN ? ELSE os_version END,
               arch=CASE WHEN ?<>'' THEN ? ELSE arch END,
               device_name=CASE WHEN ?<>'' THEN ? ELSE device_name END,
               licensed=?, ever_licensed=MAX(ever_licensed,?), events=events+1,
               tool_calls=tool_calls+?, denied_calls=denied_calls+?, tool_totals_json=?,
               suspicious=MAX(suspicious,?), flags=?
           WHERE install_id=?""",
        (
            report["hwid"], report["hwid"], ",".join(hwids)[:400], stamp,
            ip, user_id, email, email, plan, plan,
            report["app_version"], report["app_version"], report["channel"], report["channel"],
            report["packaging"], report["packaging"], report["os_name"], report["os_name"],
            report["os_version"], report["os_version"], report["arch"], report["arch"],
            report["device_name"], report["device_name"],
            int(licensed), int(licensed), report["tool_calls"], report["denied_calls"],
            json.dumps(totals, ensure_ascii=False), int(bool(merged_flags & SUSPICIOUS_FLAGS)),
            ",".join(sorted(merged_flags)), report["install_id"],
        ),
    )


def _rollup(con, install_id: str, day: str, licensed: bool, tool_calls: int, tools: dict, denied: dict) -> None:
    con.execute(
        """INSERT INTO presence_days(day,install_id,licensed,events,tool_calls) VALUES(?,?,?,1,?)
           ON CONFLICT(day,install_id) DO UPDATE SET
               events=events+1, tool_calls=tool_calls+excluded.tool_calls,
               licensed=MAX(licensed,excluded.licensed)""",
        (day, install_id, int(licensed), tool_calls),
    )
    for name, count in tools.items():
        con.execute(
            """INSERT INTO presence_tools(day,tool,calls,denied) VALUES(?,?,?,0)
               ON CONFLICT(day,tool) DO UPDATE SET calls=calls+excluded.calls""",
            (day, name, count),
        )
    for name, count in denied.items():
        con.execute(
            """INSERT INTO presence_tools(day,tool,calls,denied) VALUES(?,?,0,?)
               ON CONFLICT(day,tool) DO UPDATE SET denied=denied+excluded.denied""",
            (day, name, count),
        )


def record(con, report: dict, *, ip: str, ip_chain: str = "", session=None, user_agent: str = "",
           token_supplied: bool = False) -> dict:
    """把一条已校验的上报写入事件、设备汇总与按日统计，返回 {"licensed": bool, "flags": [...]}。
    调用方负责事务。"""
    stamp = now()
    stamp_iso = iso(stamp)
    day = local_day(stamp)
    row = con.execute("SELECT * FROM presence_installs WHERE install_id=?", (report["install_id"],)).fetchone()

    token_valid = session is not None and not session["device_revoked"]
    user_id = session["user_id"] if token_valid else (row["user_id"] if row is not None else None)
    device_id = session["device_id"] if token_valid else None
    email = session["email"] if token_valid else ""
    sub = _active_subscription(con, user_id) if user_id else None
    licensed = sub is not None
    plan = (sub["code"] if sub is not None else "") or (row["plan"] if row is not None else "")

    flags: set[str] = set()
    if report["kind"] in REPORT_KINDS:
        # 只有真正调用了工具（完成工作）才算“使用”；单纯的启动/心跳来自尚未登录的全新安装不算可疑。
        if not licensed and report["tool_calls"] > 0:
            flags.add(UNLICENSED_USE)
            flags.add(NO_ACCOUNT if user_id is None else EXPIRED_USE)
        if report["packaging"] == "source":
            flags.add(SOURCE_RUN)
        if row is not None and row["hwid"] and report["hwid"] and row["hwid"] != report["hwid"]:
            flags.add(HWID_CHANGED)
        if report["license_valid"] and report["license_mode"] in ("online", "offline") and not token_valid \
                and not licensed:
            flags.add(TOKEN_MISSING)
        if token_supplied and not token_valid:
            flags.add(TOKEN_REJECTED)
        if token_valid and session["device_uid"] != report["install_id"]:
            flags.add(DEVICE_MISMATCH)
        if report["blocked"]:
            flags.add(BLOCKED_START)

    if report["kind"] in SESSION_KINDS:
        # 服务端自己记下的登录/刷新活动：账号与设备可信，只补全安装档案。
        _upsert_install(con, report, stamp=stamp_iso, ip=ip, user_id=user_id, email=email, plan=plan,
                        licensed=licensed, flags=set(), row=row)
    else:
        _upsert_install(con, report, stamp=stamp_iso, ip=ip, user_id=user_id, email=email, plan=plan,
                        licensed=licensed, flags=flags, row=row)

    detail = {
        "transport": report["transport"],
        "license_mode": report["license_mode"],
        "license_valid": report["license_valid"],
        "plan": report["plan"],
        "blocked": report["blocked"],
        "tools": report["tools"],
        "denied": report["denied"],
        "ua": _text(user_agent, 200),
    }
    con.execute(
        """INSERT INTO presence_events(received_at,install_id,hwid,user_id,device_id,licensed,ip,ip_chain,kind,
               app_version,packaging,os_name,os_version,device_name,tool_calls,denied_calls,flags,detail_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            stamp_iso, report["install_id"], report["hwid"], user_id, device_id, int(licensed), ip, ip_chain,
            report["kind"], report["app_version"], report["packaging"], report["os_name"], report["os_version"],
            report["device_name"], report["tool_calls"], report["denied_calls"], ",".join(sorted(flags)),
            json.dumps(detail, ensure_ascii=False),
        ),
    )
    _rollup(con, report["install_id"], day, licensed, report["tool_calls"], report["tools"], report["denied"])
    con.execute("DELETE FROM presence_events WHERE received_at<?", (iso(stamp - timedelta(days=RAW_EVENT_DAYS)),))
    return {"licensed": licensed, "flags": sorted(flags)}


def note_session(con, session_id: int, *, ip: str, ip_chain: str = "", kind: str = "login",
                 user_agent: str = "", app_version: str = "", device_name: str = "") -> None:
    """设备授权会话建立或刷新时由服务端记录一条活动（不依赖客户端上报）。"""
    row = con.execute(
        """SELECT s.user_id,s.device_id,u.email,d.device_uid,d.name AS device_name
           FROM sessions s JOIN users u ON u.id=s.user_id JOIN devices d ON d.id=s.device_id WHERE s.id=?""",
        (session_id,),
    ).fetchone()
    if row is None:
        return
    report = {
        "kind": kind if kind in SESSION_KINDS else "login",
        "install_id": row["device_uid"], "hwid": "", "app_version": _text(app_version, 32), "channel": "",
        "packaging": "", "transport": "", "device_name": _text(device_name or row["device_name"], 64),
        "os_name": "", "os_version": "", "arch": "", "license_mode": "", "license_valid": False, "plan": "",
        "blocked": False, "tools": {}, "denied": {}, "tool_calls": 0, "denied_calls": 0,
    }
    record(con, report, ip=ip, ip_chain=ip_chain, session={
        "user_id": row["user_id"], "device_id": row["device_id"], "email": row["email"],
        "device_uid": row["device_uid"], "device_revoked": None,
    }, user_agent=user_agent)


# -- 后台查询 ------------------------------------------------------------------------------
def _window_start_day(days: int) -> str:
    return local_day(now() - timedelta(days=max(1, min(days, 365)) - 1))


def overview(con, days: int = 7) -> dict:
    days = max(1, min(int(days), 365))
    today = local_day()
    start = _window_start_day(days)
    one = lambda sql, *args: con.execute(sql, args).fetchone()[0]  # noqa: E731
    cards = {
        "today_devices": one("SELECT COUNT(DISTINCT install_id) FROM presence_days WHERE day=?", today),
        "period_devices": one("SELECT COUNT(DISTINCT install_id) FROM presence_days WHERE day>=?", start),
        "licensed_devices": one(
            "SELECT COUNT(DISTINCT install_id) FROM presence_days WHERE day>=? AND licensed=1", start),
        "unlicensed_devices": one(
            "SELECT COUNT(DISTINCT install_id) FROM presence_days WHERE day>=? AND licensed=0", start),
        "suspicious_total": one("SELECT COUNT(*) FROM presence_installs WHERE suspicious=1"),
        "tool_calls": one("SELECT COALESCE(SUM(tool_calls),0) FROM presence_days WHERE day>=?", start),
        "installs_total": one("SELECT COUNT(*) FROM presence_installs"),
    }
    trend = [
        dict(row) for row in con.execute(
            """SELECT day, COUNT(DISTINCT install_id) AS devices, COALESCE(SUM(tool_calls),0) AS calls
               FROM presence_days WHERE day>=? GROUP BY day ORDER BY day""", (start,))
    ]
    peak = max([row["devices"] for row in trend] or [1]) or 1
    for row in trend:
        row["bar"] = max(5, min(100, int(round(row["devices"] * 100 / peak / 5)) * 5))
    versions = [
        dict(row) for row in con.execute(
            """SELECT i.app_version AS name, COUNT(DISTINCT d.install_id) AS devices
               FROM presence_days d JOIN presence_installs i ON i.install_id=d.install_id
               WHERE d.day>=? GROUP BY i.app_version ORDER BY devices DESC, name""", (start,))
    ]
    packaging = [
        dict(row, label=PACKAGING_LABELS.get(row["name"], row["name"] or "未上报")) for row in con.execute(
            """SELECT i.packaging AS name, COUNT(DISTINCT d.install_id) AS devices
               FROM presence_days d JOIN presence_installs i ON i.install_id=d.install_id
               WHERE d.day>=? GROUP BY i.packaging ORDER BY devices DESC""", (start,))
    ]
    tools = [
        dict(row) for row in con.execute(
            """SELECT tool, SUM(calls) AS calls, SUM(denied) AS denied FROM presence_tools
               WHERE day>=? GROUP BY tool ORDER BY calls DESC, tool LIMIT 24""", (start,))
    ]
    return {"cards": cards, "trend": trend, "versions": versions, "packaging": packaging, "tools": tools,
            "days": days}


INSTALL_STATUSES = ("all", "suspicious", "licensed", "unlicensed")


def installs(con, *, q: str = "", status: str = "all", days: int = 0, limit: int = 300) -> list[dict]:
    """后台设备列表。status: all / suspicious / licensed / unlicensed。days>0 只看该窗口内活跃过的设备。"""
    clauses, params = [], []
    q = (q or "").strip()
    if q:
        like = "%" + q.replace("%", "").replace("_", "") + "%"
        clauses.append("(install_id LIKE ? OR hwid LIKE ? OR email LIKE ? OR first_ip LIKE ? OR device_name LIKE ? "
                       "OR last_ip LIKE ? OR plan LIKE ? OR flags LIKE ?)")
        params += [like] * 8
    if status == "suspicious":
        clauses.append("suspicious=1")
    elif status == "licensed":
        clauses.append("licensed=1")
    elif status == "unlicensed":
        clauses.append("licensed=0")
    if days:
        clauses.append("last_seen_at>=?")
        params.append(iso(now() - timedelta(days=max(1, min(days, 365)))))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"""SELECT * FROM presence_installs {where}
              ORDER BY suspicious DESC, last_seen_at DESC LIMIT ?"""
    params.append(max(1, min(int(limit), 1000)))
    out = []
    for row in con.execute(sql, params):
        item = dict(row)
        item["flag_list"] = [{"key": key, "label": FLAG_LABELS.get(key, key),
                              "suspicious": key in SUSPICIOUS_FLAGS}
                             for key in (item["flags"] or "").split(",") if key]
        item["packaging_label"] = PACKAGING_LABELS.get(item["packaging"], item["packaging"] or "未上报")
        out.append(item)
    return out


def install_detail(con, install_id: str) -> dict | None:
    row = con.execute("SELECT * FROM presence_installs WHERE install_id=?", (install_id,)).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["flag_list"] = [{"key": key, "label": FLAG_LABELS.get(key, key),
                          "suspicious": key in SUSPICIOUS_FLAGS}
                         for key in (item["flags"] or "").split(",") if key]
    item["packaging_label"] = PACKAGING_LABELS.get(item["packaging"], item["packaging"] or "未上报")
    try:
        totals = json.loads(item["tool_totals_json"] or "{}")
    except ValueError:
        totals = {}
    item["tools"] = sorted(({"tool": k, "calls": v} for k, v in totals.items()),
                           key=lambda x: (-x["calls"], x["tool"]))[:40] if isinstance(totals, dict) else []
    peak = max([row["calls"] for row in item["tools"]] or [1]) or 1
    for row in item["tools"]:
        row["bar"] = max(5, min(100, int(round(row["calls"] * 100 / peak / 5)) * 5))
    events = []
    for event in con.execute("SELECT * FROM presence_events WHERE install_id=? ORDER BY id DESC LIMIT 200",
                             (install_id,)):
        entry = dict(event)
        try:
            entry["detail"] = json.loads(entry["detail_json"] or "{}")
        except ValueError:
            entry["detail"] = {}
        if not isinstance(entry["detail"], dict):
            entry["detail"] = {}
        entry["tools_items"] = _tool_items(entry["detail"].get("tools"))
        entry["denied_items"] = _tool_items(entry["detail"].get("denied"))
        entry["flag_list"] = [FLAG_LABELS.get(key, key) for key in (entry["flags"] or "").split(",") if key]
        events.append(entry)
    return {"install": item, "events": events}


def _tool_items(raw) -> list[dict]:
    """事件明细里的 {工具: 次数} 排成列表，供模板逐个显示。"""
    if not isinstance(raw, dict):
        return []
    pairs = [(name, _count(count)) for name, count in raw.items()
             if isinstance(name, str) and TOOL_NAME.fullmatch(name)]
    pairs = [(name, count) for name, count in pairs if count]
    pairs.sort(key=lambda pair: (-pair[1], pair[0]))
    return [{"tool": name, "count": count} for name, count in pairs[:60]]


def set_note(con, install_id: str, note: str, actor: str) -> bool:
    note = _text(note, 300)
    cur = con.execute(
        "UPDATE presence_installs SET note=?,note_by=?,noted_at=? WHERE install_id=?",
        (note, _text(actor, 120), iso(), install_id),
    )
    return cur.rowcount == 1


def purge_old_events(con, days: int = RAW_EVENT_DAYS) -> int:
    cur = con.execute("DELETE FROM presence_events WHERE received_at<?",
                      (iso(now() - timedelta(days=days)),))
    return cur.rowcount
