from __future__ import annotations

import hashlib
import json
import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from . import payments, presence
from .db import iso
from .main import admin, app, db, flash, render, settings, signer
from .security import hash_password
from .services import (
    create_user,
    installer_product_version,
    normalize_login,
    parse_skill,
    release_package,
    validate_skill,
    version_tuple,
)
from .subscriptions import (
    MODE_AUTO,
    apply_grant,
    cancel_scheduled,
    plan_view,
    quote_grant,
    subscription,
    subscription_view,
    terminate_subscriptions,
)

AUDIT_LABELS = {
    "user.create": "创建用户",
    "user.update": "修改用户权限",
    "user.profile": "修改用户资料",
    "subscription.grant": "开通或续期订阅",
    "subscription.cancel_scheduled": "取消预约订阅",
    "subscription.terminate": "终止订阅",
    "group.create": "创建用户组",
    "group.update": "修改用户组",
    "skill.publish": "发布技能",
    "skill.update": "编辑技能",
    "skill.visibility": "编辑技能",
    "product.create": "创建商品",
    "product.update": "编辑商品",
    "plan.create": "创建套餐",
    "plan.update": "编辑套餐",
    "order.cancel": "取消订单",
    "order.manual_paid": "人工确认收款",
    "payment.update": "修改支付配置",
    "payment.clear": "清除支付配置",
    "release.publish": "发布软件版本",
    "release.update": "编辑软件版本",
    "release.revoke": "撤回软件版本",
    "release.download_policy": "设置公开下载",
    "device.revoke": "解绑设备",
    "activity.note": "编辑设备活动备注",
}


def audit_rows(rows) -> list[dict]:
    return [dict(row, action_label=AUDIT_LABELS.get(row["action"], row["action"])) for row in rows]


def _product_values(
    sku: str, name: str, price_yuan: str, duration_days: int
) -> tuple[str, str, int]:
    sku = sku.strip()
    name = name.strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,39}", sku):
        raise ValueError("SKU 使用小写字母、数字和短横线")
    if not name or not 1 <= duration_days <= 3650:
        raise ValueError("请填写商品名称，订阅时长应为 1 至 3650 天")
    try:
        price = Decimal(price_yuan)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("商品价格格式无效") from exc
    if not price.is_finite() or price < 0 or price > Decimal("1000000") or price != price.quantize(Decimal("0.01")):
        raise ValueError("商品价格应为 0 至 1000000 元，最多两位小数")
    return sku, name, int(price * 100)


def _plan_features(seats: int, writes: int, shop: int, data_sources: list[str]) -> dict:
    if not 1 <= seats <= 100:
        raise ValueError("设备席位应为 1 至 100")
    allowed = {"database", "xer", "eppm", "pmdb"}
    if not data_sources or any(source not in allowed for source in data_sources):
        raise ValueError("请至少选择一种有效的数据源")
    return {"writes": bool(writes), "shop": bool(shop), "data_sources": sorted(set(data_sources))}


def save_skill(
    con,
    *,
    item: dict,
    title: str,
    description: str,
    author: str,
    category: str,
    visibility: str,
    featured: bool,
    group_ids: list[int],
    min_app: str,
    max_app: str | None,
    publish: bool,
    skill_id: int | None = None,
) -> None:
    validate_skill(item)
    version_tuple(min_app)
    if max_app:
        version_tuple(max_app)
        if version_tuple(min_app) > version_tuple(max_app):
            raise ValueError("最高客户端版本不能低于最低客户端版本")
    if visibility not in ("public", "groups", "hidden"):
        raise ValueError("无效可见范围")
    item = {
        **item,
        "title": title or item["name"],
        "description": description,
        "author": author,
        "min_app_version": min_app,
        "max_app_version": max_app or None,
    }
    content = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if skill_id:
        old = con.execute("SELECT * FROM skills WHERE id=?", (skill_id,)).fetchone()
        if not old:
            raise ValueError("技能不存在")
        name, version = old["name"], old["version"]
        item["name"] = name
        content = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        con.execute(
            """UPDATE skills SET title=?,description=?,author=?,category=?,content_json=?,sha256=?,
               min_app_version=?,max_app_version=?,visibility=?,featured=? WHERE id=?""",
            (
                item["title"],
                description,
                author,
                category,
                content,
                hashlib.sha256(content.encode()).hexdigest(),
                min_app,
                max_app or None,
                visibility,
                int(featured),
                skill_id,
            ),
        )
        target = skill_id
    else:
        name = item["name"]
        version = (con.execute("SELECT MAX(version) FROM skills WHERE name=?", (name,)).fetchone()[0] or 0) + 1
        item["version"] = version
        content = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        target = con.execute(
            """INSERT INTO skills(name,version,title,description,author,category,content_json,sha256,
               min_app_version,max_app_version,visibility,featured,published_at,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                name,
                version,
                item["title"],
                description,
                author,
                category,
                content,
                hashlib.sha256(content.encode()).hexdigest(),
                min_app,
                max_app or None,
                visibility,
                int(featured),
                iso() if publish else None,
                iso(),
            ),
        ).lastrowid
    con.execute("DELETE FROM skill_groups WHERE skill_id=?", (target,))
    if visibility == "groups":
        if not group_ids:
            raise ValueError("定向技能至少选择一个用户组")
        for group_id in sorted(set(group_ids)):
            if not con.execute("SELECT 1 FROM groups WHERE id=?", (group_id,)).fetchone():
                raise ValueError("所选用户组不存在")
            con.execute("INSERT INTO skill_groups(skill_id,group_id) VALUES(?,?)", (target, group_id))
    if publish:
        con.execute("UPDATE skills SET published_at=COALESCE(published_at,?) WHERE id=?", (iso(), target))


@app.get("/admin")
def dashboard(request: Request, user=Depends(admin)):
    with db.read() as con:
        metrics = {
            "users": con.execute("SELECT COUNT(*) FROM users WHERE role='user'").fetchone()[0],
            "active": con.execute(
                """SELECT COUNT(DISTINCT user_id) FROM subscriptions
                   WHERE status IN ('active','scheduled') AND starts_at<=? AND expires_at>?""",
                (iso(), iso()),
            ).fetchone()[0],
            "skills": con.execute("SELECT COUNT(*) FROM skills WHERE published_at IS NOT NULL").fetchone()[0],
            "revenue": con.execute("SELECT COALESCE(SUM(amount_fen),0) FROM orders WHERE status='paid'").fetchone()[0],
        }
        recent = audit_rows(con.execute("SELECT a.* FROM audit a ORDER BY id DESC LIMIT 8").fetchall())
        orders = con.execute("""SELECT o.*,u.email FROM orders o JOIN users u ON u.id=o.user_id
                                ORDER BY o.id DESC LIMIT 8""").fetchall()
    return render(request, "admin/dashboard.html", metrics=metrics, recent=recent, orders=orders, user=user)


@app.get("/admin/users")
def users_page(request: Request, user=Depends(admin)):
    with db.read() as con:
        users = con.execute("SELECT * FROM users ORDER BY id DESC").fetchall()
        groups = con.execute("SELECT * FROM groups ORDER BY name").fetchall()
        plans = con.execute("SELECT * FROM plans ORDER BY id").fetchall()
        memberships = con.execute("SELECT * FROM user_groups").fetchall()
        devices = con.execute("SELECT * FROM devices ORDER BY user_id, id DESC").fetchall()
        views = {row["id"]: subscription_view(con, row["id"]) for row in users}
        seat_limits = {}
        for row in users:
            current = subscription(con, row["id"])
            seat_limits[row["id"]] = int(current["seats"]) if current else 0
    return render(
        request,
        "admin/users.html",
        users=users,
        groups=groups,
        plans=plans,
        plan_options=[plan_view(row) for row in plans],
        memberships=memberships,
        devices=devices,
        seat_limits=seat_limits,
        views=views,
        user=user,
    )


@app.post("/admin/users/{user_id}/devices/{device_id}/revoke")
def admin_revoke_device(request: Request, user_id: int, device_id: int, user=Depends(admin)):
    """管理员解绑用户设备：设备立即失效、会话吊销并释放一个设备席位。"""
    with db.transaction(immediate=True) as con:
        device = con.execute(
            "SELECT id,device_uid,name FROM devices WHERE id=? AND user_id=? AND revoked_at IS NULL",
            (device_id, user_id),
        ).fetchone()
        if not device:
            raise HTTPException(404, "设备不存在或已解绑")
        stamp = iso()
        con.execute("UPDATE devices SET revoked_at=? WHERE id=?", (stamp, device_id))
        con.execute("UPDATE sessions SET revoked_at=? WHERE device_id=?", (stamp, device_id))
        occupied = con.execute(
            "SELECT COUNT(*) FROM devices WHERE user_id=? AND revoked_at IS NULL", (user_id,)
        ).fetchone()[0]
    db.audit(
        user["email"],
        "device.revoke",
        str(device_id),
        {"user_id": user_id, "device_uid": device["device_uid"], "name": device["name"], "by": "admin"},
    )
    return flash(request, f"已解绑设备「{device['name']}」，该用户当前占用 {occupied} 个设备席位")


@app.post("/admin/users/create")
def user_create(
    request: Request,
    email: str = Form(),
    password: str = Form(),
    name: str = Form(""),
    user=Depends(admin),
):
    try:
        with db.transaction() as con:
            uid = create_user(con, email, password, name)
        db.audit(user["email"], "user.create", str(uid))
        return flash(request, "用户已创建，可继续分配分组和订阅")
    except HTTPException:
        raise
    except Exception as exc:
        return flash(request, f"创建失败：{exc}", True)


@app.post("/admin/users/{user_id}/update")
def user_update(
    request: Request,
    user_id: int,
    active: int = Form(0),
    role: str = Form("user"),
    groups: list[int] = Form(default=[]),
    user=Depends(admin),
):
    if role not in ("user", "admin"):
        raise HTTPException(400, "角色无效")
    if active not in (0, 1):
        return flash(request, "账号状态无效", True)
    if user_id == user["id"] and (not active or role != "admin"):
        return flash(request, "不能禁用或降级当前管理员账号", True)
    with db.transaction(immediate=True) as con:
        if not con.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise HTTPException(404, "用户不存在")
        if any(not con.execute("SELECT 1 FROM groups WHERE id=?", (group_id,)).fetchone() for group_id in groups):
            raise HTTPException(400, "所选用户组不存在")
        con.execute("UPDATE users SET active=?,role=? WHERE id=?", (active, role, user_id))
        con.execute("DELETE FROM user_groups WHERE user_id=?", (user_id,))
        for group_id in sorted(set(groups)):
            con.execute("INSERT INTO user_groups(user_id,group_id) VALUES(?,?)", (user_id, group_id))
        if not active:
            con.execute("UPDATE sessions SET revoked_at=? WHERE user_id=?", (iso(), user_id))
    db.audit(user["email"], "user.update", str(user_id), {"active": active, "role": role, "groups": groups})
    return flash(request, "用户权限与分组已保存")


@app.post("/admin/users/{user_id}/profile")
def user_profile_update(
    request: Request,
    user_id: int,
    email: str = Form(),
    name: str = Form(""),
    password: str = Form(""),
    user=Depends(admin),
):
    try:
        email = normalize_login(email)
        name = name.strip()
        if len(name) > 100:
            raise ValueError("姓名不能超过 100 个字符")
        password_hash = hash_password(password) if password else None
        with db.transaction(immediate=True) as con:
            current = con.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
            if not current:
                raise HTTPException(404, "用户不存在")
            if con.execute("SELECT 1 FROM users WHERE email=? AND id<>?", (email, user_id)).fetchone():
                raise ValueError("该用户名或邮箱已被其他账号使用")
            con.execute("UPDATE users SET email=?,name=? WHERE id=?", (email, name, user_id))
            if password_hash:
                con.execute("UPDATE users SET password_hash=? WHERE id=?", (password_hash, user_id))
                if user_id != user["id"]:
                    con.execute(
                        "UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                        (iso(), user_id),
                    )
        db.audit(user["email"], "user.profile", str(user_id), {"email": email, "password_reset": bool(password)})
        return flash(request, "用户资料已保存" + ("，该用户需要使用新密码重新登录" if password else ""))
    except HTTPException:
        raise
    except ValueError as exc:
        return flash(request, f"用户资料保存失败：{exc}", True)


@app.post("/admin/users/{user_id}/grant")
def grant_subscription(
    request: Request,
    user_id: int,
    plan_id: int = Form(),
    days: int = Form(365),
    mode: str = Form(MODE_AUTO),
    note: str = Form(""),
    user=Depends(admin),
):
    try:
        with db.transaction(immediate=True) as con:
            result = apply_grant(
                con,
                user_id,
                plan_id,
                days,
                mode,
                note=note,
                operator=user["email"],
            )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        return flash(request, f"订阅办理失败：{exc}", True)
    db.audit(
        user["email"],
        "subscription.grant",
        str(user_id),
        {
            "grant_id": result["grant_id"],
            "plan_id": plan_id,
            "plan_code": result["plan_code"],
            "plan_name": result["plan_name"],
            "days": days,
            "requested_mode": mode,
            "mode": result["mode"],
            "mode_label": result["mode_label"],
            "before_plan": result["current"]["plan_name"] if result["current"] else "未开通",
            "before_expires_at": result["chain_end_before"],
            "after_expires_at": result["chain_end_after"],
            "remaining_before_days": result["remaining_before_days"],
            "remaining_after_days": result["remaining_after_days"],
            "note": result["note"],
        },
    )
    return flash(request, f"{result['summary']} 客户端刷新授权后生效。")


@app.post("/admin/users/{user_id}/subscription/preview")
def subscription_preview(
    user_id: int,
    plan_id: int = Form(),
    days: int = Form(365),
    mode: str = Form(MODE_AUTO),
    user=Depends(admin),
):
    try:
        with db.read() as con:
            quote = quote_grant(con, user_id, plan_id, days, mode)
    except LookupError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "quote": quote})


@app.post("/admin/users/{user_id}/subscriptions/{subscription_id}/cancel")
def subscription_cancel(
    request: Request,
    user_id: int,
    subscription_id: int,
    note: str = Form(""),
    user=Depends(admin),
):
    try:
        with db.transaction(immediate=True) as con:
            result = cancel_scheduled(con, user_id, subscription_id, actor=user["email"], note=note)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        return flash(request, f"取消预约失败：{exc}", True)
    db.audit(
        user["email"],
        "subscription.cancel_scheduled",
        str(user_id),
        {
            "grant_id": result["grant_id"],
            "subscription_id": subscription_id,
            "before_expires_at": result["before_expires_at"],
            "after_expires_at": result["after_expires_at"],
            "note": note.strip()[:200],
        },
    )
    return flash(request, result["summary"])


@app.post("/admin/users/{user_id}/subscriptions/terminate")
def subscription_terminate(
    request: Request,
    user_id: int,
    note: str = Form(""),
    user=Depends(admin),
):
    try:
        with db.transaction(immediate=True) as con:
            result = terminate_subscriptions(con, user_id, actor=user["email"], note=note)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        return flash(request, f"终止订阅失败：{exc}", True)
    db.audit(
        user["email"],
        "subscription.terminate",
        str(user_id),
        {
            "grant_id": result["grant_id"],
            "before_expires_at": result["before_expires_at"],
            "after_expires_at": result["after_expires_at"],
            "cancelled": result["cancelled"],
            "note": note.strip()[:200],
        },
    )
    return flash(request, result["summary"])


@app.post("/admin/groups/create")
def group_create(
    request: Request,
    name: str = Form(),
    description: str = Form(""),
    user=Depends(admin),
):
    if not name.strip() or len(name) > 50:
        raise HTTPException(400, "分组名称应为 1 至 50 个字符")
    try:
        with db.transaction() as con:
            con.execute(
                "INSERT INTO groups(name,description,created_at) VALUES(?,?,?)",
                (name.strip(), description.strip(), iso()),
            )
    except Exception as exc:
        return flash(request, f"分组创建失败：{exc}", True)
    db.audit(user["email"], "group.create", name)
    return flash(request, "用户组已创建")


@app.post("/admin/groups/{group_id}/update")
def group_update(
    request: Request,
    group_id: int,
    name: str = Form(),
    description: str = Form(""),
    user=Depends(admin),
):
    name = name.strip()
    if not name or len(name) > 50:
        return flash(request, "分组名称应为 1 至 50 个字符", True)
    try:
        with db.transaction(immediate=True) as con:
            if not con.execute("SELECT 1 FROM groups WHERE id=?", (group_id,)).fetchone():
                raise HTTPException(404, "分组不存在")
            if con.execute("SELECT 1 FROM groups WHERE name=? AND id<>?", (name, group_id)).fetchone():
                return flash(request, "分组名称已存在", True)
            con.execute(
                "UPDATE groups SET name=?,description=? WHERE id=?",
                (name, description.strip(), group_id),
            )
        db.audit(user["email"], "group.update", str(group_id), {"name": name})
        return flash(request, "用户组已保存")
    except HTTPException:
        raise
    except Exception as exc:
        return flash(request, f"分组保存失败：{exc}", True)


@app.get("/admin/skills")
def skills_page(request: Request, user=Depends(admin)):
    with db.read() as con:
        # One row per skill name: its latest version. Older versions stay in the table (catalog history
        # and client rollback evidence) but would otherwise fill the editor with duplicates.
        rows = con.execute(
            """SELECT * FROM skills s
               WHERE s.version=(SELECT MAX(s2.version) FROM skills s2 WHERE s2.name=s.name)
               ORDER BY s.name"""
        ).fetchall()
        groups = con.execute("SELECT * FROM groups ORDER BY name").fetchall()
        assigned = con.execute("SELECT * FROM skill_groups").fetchall()
    return render(request, "admin/skills.html", skills=rows, groups=groups, assigned=assigned, user=user)


@app.post("/admin/skills/upload")
async def skill_upload(
    request: Request,
    file: UploadFile = File(),
    title: str = Form(""),
    author: str = Form(""),
    category: str = Form("精选"),
    visibility: str = Form("public"),
    min_app_version: str = Form("4.4.1"),
    max_app_version: str = Form(""),
    groups: list[int] = Form(default=[]),
    featured: int = Form(0),
    publish: int = Form(1),
    user=Depends(admin),
):
    try:
        item = parse_skill(await file.read(1024 * 1024 + 1), file.filename or "")
        with db.transaction(immediate=True) as con:
            save_skill(
                con,
                item=item,
                title=title.strip() or item.get("title", item["name"]),
                description=item["description"],
                author=author,
                category=category,
                visibility=visibility,
                featured=bool(featured),
                group_ids=groups,
                min_app=min_app_version,
                max_app=max_app_version or None,
                publish=bool(publish),
            )
        db.audit(user["email"], "skill.publish", item["name"], {"version": "next", "visibility": visibility})
        return flash(request, "技能已校验并保存为新版本")
    except (ValueError, json.JSONDecodeError) as exc:
        return flash(request, f"技能上传失败：{exc}", True)


@app.post("/admin/skills/{skill_id}/visibility")
def skill_visibility(
    request: Request,
    skill_id: int,
    visibility: str = Form(),
    groups: list[int] = Form(default=[]),
    featured: int = Form(0),
    category: str = Form("精选"),
    description: str = Form(),
    published: int = Form(1),
    title: str | None = Form(None),
    author: str | None = Form(None),
    min_app_version: str | None = Form(None),
    max_app_version: str | None = Form(None),
    user=Depends(admin),
):
    try:
        with db.transaction(immediate=True) as con:
            row = con.execute("SELECT * FROM skills WHERE id=?", (skill_id,)).fetchone()
            if not row:
                raise HTTPException(404, "技能不存在")
            item = json.loads(row["content_json"])
            save_skill(
                con,
                item=item,
                title=(row["title"] if title is None else title.strip()) or item["name"],
                description=description.strip(),
                author=row["author"] if author is None else author.strip(),
                category=category.strip() or "精选",
                visibility=visibility,
                featured=bool(featured),
                group_ids=groups,
                min_app=row["min_app_version"] if min_app_version is None else min_app_version.strip(),
                max_app=(row["max_app_version"] if max_app_version is None
                         else max_app_version.strip() or None),
                publish=bool(published),
                skill_id=skill_id,
            )
            if not published:
                con.execute("UPDATE skills SET published_at=NULL WHERE id=?", (skill_id,))
        db.audit(user["email"], "skill.update", str(skill_id), {"visibility": visibility, "published": published})
        return flash(request, "技能资料与发布设置已保存")
    except (ValueError, json.JSONDecodeError) as exc:
        return flash(request, str(exc), True)


@app.get("/admin/commerce")
def commerce_page(request: Request, user=Depends(admin)):
    with db.read() as con:
        products = con.execute("""SELECT p.*,pl.name AS plan_name FROM products p JOIN plans pl ON pl.id=p.plan_id
                                  ORDER BY sort_order,p.id""").fetchall()
        orders = con.execute("""SELECT o.*,u.email FROM orders o JOIN users u ON u.id=o.user_id
                                ORDER BY o.id DESC LIMIT 100""").fetchall()
        plans = [dict(row, features=json.loads(row["features_json"]))
                 for row in con.execute("SELECT * FROM plans ORDER BY id").fetchall()]
    return render(request, "admin/commerce.html", products=products, orders=orders, plans=plans, user=user)


@app.post("/admin/products/create")
def product_create(
    request: Request,
    sku: str = Form(),
    name: str = Form(),
    description: str = Form(""),
    price_yuan: str = Form(),
    duration_days: int = Form(365),
    plan_id: int = Form(),
    sort_order: int = Form(0),
    user=Depends(admin),
):
    try:
        sku, name, price_fen = _product_values(sku, name, price_yuan, duration_days)
        with db.transaction() as con:
            if not con.execute("SELECT 1 FROM plans WHERE id=?", (plan_id,)).fetchone():
                raise ValueError("关联套餐不存在")
            con.execute(
                """INSERT INTO products(sku,name,description,plan_id,price_fen,duration_days,sort_order,created_at)
                           VALUES(?,?,?,?,?,?,?,?)""",
                (sku, name, description.strip(), plan_id, price_fen, duration_days, sort_order, iso()),
            )
        db.audit(user["email"], "product.create", sku, {"name": name, "price_fen": price_fen})
        return flash(request, "商品已上架")
    except Exception as exc:
        if isinstance(exc, HTTPException):
            raise
        return flash(request, f"商品保存失败：{exc}", True)


@app.post("/admin/products/{product_id}/update")
def product_update(
    request: Request,
    product_id: int,
    sku: str = Form(),
    name: str = Form(),
    description: str = Form(""),
    price_yuan: str = Form(),
    duration_days: int = Form(365),
    plan_id: int = Form(),
    sort_order: int = Form(0),
    active: int = Form(0),
    user=Depends(admin),
):
    try:
        sku, name, price_fen = _product_values(sku, name, price_yuan, duration_days)
        if active not in (0, 1):
            raise ValueError("商品状态无效")
        with db.transaction(immediate=True) as con:
            if not con.execute("SELECT 1 FROM products WHERE id=?", (product_id,)).fetchone():
                raise HTTPException(404, "商品不存在")
            if not con.execute("SELECT 1 FROM plans WHERE id=?", (plan_id,)).fetchone():
                raise ValueError("关联套餐不存在")
            if con.execute("SELECT 1 FROM products WHERE sku=? AND id<>?", (sku, product_id)).fetchone():
                raise ValueError("商品 SKU 已存在")
            con.execute(
                """UPDATE products SET sku=?,name=?,description=?,plan_id=?,price_fen=?,
                   duration_days=?,sort_order=?,active=? WHERE id=?""",
                (sku, name, description.strip(), plan_id, price_fen, duration_days, sort_order, active, product_id),
            )
        db.audit(
            user["email"],
            "product.update",
            str(product_id),
            {"sku": sku, "name": name, "price_fen": price_fen, "active": active},
        )
        return flash(request, "商品信息已保存")
    except HTTPException:
        raise
    except Exception as exc:
        return flash(request, f"商品保存失败：{exc}", True)


@app.post("/admin/plans/create")
def plan_create(
    request: Request,
    code: str = Form(),
    name: str = Form(),
    seats: int = Form(1),
    writes: int = Form(0),
    shop: int = Form(1),
    data_sources: list[str] = Form(default=[]),
    user=Depends(admin),
):
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,39}", code):
        raise HTTPException(400, "套餐代码使用小写字母、数字和短横线")
    if not name.strip():
        raise HTTPException(400, "请填写套餐名称")
    try:
        features = _plan_features(seats, writes, shop, data_sources)
        with db.transaction() as con:
            con.execute(
                "INSERT INTO plans(code,name,seats,features_json) VALUES(?,?,?,?)",
                (code, name.strip(), seats, json.dumps(features, ensure_ascii=False)),
            )
    except Exception as exc:
        return flash(request, f"套餐保存失败：{exc}", True)
    db.audit(user["email"], "plan.create", code, features)
    return flash(request, "套餐已创建，可在用户续期或商品中使用")


@app.post("/admin/plans/{plan_id}/update")
def plan_update(
    request: Request,
    plan_id: int,
    code: str = Form(),
    name: str = Form(),
    seats: int = Form(1),
    writes: int = Form(0),
    shop: int = Form(1),
    data_sources: list[str] = Form(default=[]),
    user=Depends(admin),
):
    try:
        code = code.strip()
        name = name.strip()
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,39}", code):
            raise ValueError("套餐代码使用小写字母、数字和短横线")
        if not name:
            raise ValueError("请填写套餐名称")
        features = _plan_features(seats, writes, shop, data_sources)
        with db.transaction(immediate=True) as con:
            if not con.execute("SELECT 1 FROM plans WHERE id=?", (plan_id,)).fetchone():
                raise HTTPException(404, "套餐不存在")
            if con.execute("SELECT 1 FROM plans WHERE code=? AND id<>?", (code, plan_id)).fetchone():
                raise ValueError("套餐代码已存在")
            con.execute(
                "UPDATE plans SET code=?,name=?,seats=?,features_json=? WHERE id=?",
                (code, name, seats, json.dumps(features, ensure_ascii=False), plan_id),
            )
        db.audit(user["email"], "plan.update", str(plan_id), {"code": code, **features})
        return flash(request, "套餐设置已保存，客户端刷新授权后生效")
    except HTTPException:
        raise
    except Exception as exc:
        return flash(request, f"套餐保存失败：{exc}", True)


@app.post("/admin/orders/{order_id}/mark-paid")
def mark_paid(request: Request, order_id: int, user=Depends(admin)):
    from .api import fulfill

    with db.read() as con:
        order = con.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not order:
        raise HTTPException(404, "订单不存在")
    try:
        fulfill(order["order_no"], f"MANUAL-{order['order_no']}", order["amount_fen"], {"operator": user["email"]})
        db.audit(user["email"], "order.manual_paid", order["order_no"])
        return flash(request, "订单已人工确认收款并开通权益")
    except ValueError as exc:
        return flash(request, str(exc), True)


@app.post("/admin/orders/{order_id}/cancel")
def cancel_order(request: Request, order_id: int, user=Depends(admin)):
    with db.transaction(immediate=True) as con:
        order = con.execute("SELECT order_no,status FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            raise HTTPException(404, "订单不存在")
        if order["status"] != "pending":
            return flash(request, "只有待支付订单可以取消", True)
        con.execute("UPDATE orders SET status='cancelled',updated_at=? WHERE id=?", (iso(), order_id))
    db.audit(user["email"], "order.cancel", order["order_no"])
    return flash(request, "订单已取消，不能再通过支付回调开通权益")


@app.get("/admin/payments")
def payments_page(request: Request, user=Depends(admin)):
    view = payments.admin_view(db, settings.public_url)
    return render(request, "admin/payments.html", payment=view, user=user)


@app.post("/admin/payments/save")
def payments_save(
    request: Request,
    gateway: str = Form(""),
    pid: str = Form(""),
    key: str = Form(""),
    enabled: int = Form(1),
    user=Depends(admin),
):
    try:
        if enabled not in (0, 1):
            raise payments.PaymentConfigError("启用状态无效")
        key_changed = bool((key or "").strip())
        saved = payments.save_epay(
            db, gateway=gateway, pid=pid, key=key, enabled=bool(enabled), actor=user["email"]
        )
        db.audit(
            user["email"],
            "payment.update",
            "epay",
            {
                "gateway": saved.gateway,
                "pid": saved.pid,
                "enabled": saved.enabled,
                "key_changed": key_changed,
            },
        )
        return flash(request, "支付配置已保存并立即生效")
    except payments.PaymentConfigError as exc:
        return flash(request, f"支付配置保存失败：{exc}", True)


@app.post("/admin/payments/probe")
def payments_probe(request: Request, gateway: str = Form(""), user=Depends(admin)):
    try:
        target = payments.validate_gateway(gateway or payments.load_epay(db).gateway)
    except payments.PaymentConfigError as exc:
        return flash(request, f"网关检测失败：{exc}", True)
    ok, message = payments.probe_gateway(target)
    return flash(request, message if ok else f"网关检测失败：{message}", not ok)


@app.post("/admin/payments/clear")
def payments_clear(request: Request, user=Depends(admin)):
    after = payments.clear_epay(db)
    db.audit(user["email"], "payment.clear", "epay", {"fallback": after.source})
    if after.configured:
        return flash(request, "已清除后台支付配置，当前改用服务器环境变量中的易支付配置。")
    return flash(request, "已清除后台支付配置，在线支付已关闭（未检测到完整的环境变量配置）。")


@app.get("/admin/updates")
def updates_page(request: Request, user=Depends(admin)):
    with db.read() as con:
        releases = con.execute("SELECT * FROM releases ORDER BY id DESC").fetchall()
    return render(
        request,
        "admin/updates.html",
        releases=releases,
        user=user,
        public_key=signer.public_pem(),
    )


@app.post("/admin/updates/upload")
async def release_upload(
    request: Request,
    file: UploadFile = File(),
    version: str = Form(),
    channel: str = Form("stable"),
    notes: str = Form(""),
    mandatory: int = Form(0),
    percent: int = Form(100),
    min_app_version: str = Form(""),
    public_download: int = Form(0),
    user=Depends(admin),
):
    temp_path: Path | None = None
    try:
        version = version.strip()
        minimum = min_app_version.strip()
        version_tuple(version)
        if minimum:
            version_tuple(minimum)
        if channel not in ("stable", "beta", "lts", "pilot"):
            raise ValueError("渠道或灰度比例无效")
        if not 1 <= percent <= 100 or mandatory not in (0, 1):
            raise ValueError("渠道、灰度比例或强制更新参数无效")
        if public_download not in (0, 1):
            raise ValueError("公开下载选项无效")
        if len(notes) > 20000:
            raise ValueError("发行说明不能超过 20000 个字符")
        filename = Path(file.filename or "").name
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.exe", filename, re.IGNORECASE):
            raise ValueError("更新包仅支持 exe")
        folder = settings.data_dir / "files" / "releases" / channel / version
        with db.read() as con:
            if con.execute("SELECT 1 FROM releases WHERE version=? AND channel=?", (version, channel)).fetchone():
                raise ValueError("该版本在此渠道已经存在")
        folder.mkdir(parents=True, exist_ok=True)
        temp_path = folder / f".upload-{uuid4().hex}.part"
        digest = hashlib.sha256()
        size = 0
        with temp_path.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > 512 * 1024 * 1024:
                    raise ValueError("更新包不能超过 512 MB")
                digest.update(chunk)
                out.write(chunk)
        if not size:
            raise ValueError("更新包不能为空")
        actual = installer_product_version(temp_path)
        if version_tuple(actual) != version_tuple(version):
            raise ValueError(f"版本号与安装包不符：填写 {version}，安装包实际为 {actual}")
        final_path = folder / f"{digest.hexdigest()}-{filename}"
        published = False
        with db.transaction(immediate=True) as con:
            if con.execute("SELECT 1 FROM releases WHERE version=? AND channel=?", (version, channel)).fetchone():
                raise ValueError("该版本在此渠道已经存在")
            con.execute(
                """INSERT INTO releases(version,channel,notes,mandatory,file_name,sha256,size,storage_path,
                           min_app_version,percent,public_download,published_at,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    version,
                    channel,
                    notes,
                    mandatory,
                    filename,
                    digest.hexdigest(),
                    size,
                    str(final_path.relative_to(settings.data_dir)),
                    minimum or None,
                    percent,
                    public_download,
                    iso(),
                    iso(),
                ),
            )
            os.replace(temp_path, final_path)
            temp_path = None
        published = True
        db.audit(
            user["email"],
            "release.publish",
            version,
            {"channel": channel, "sha256": digest.hexdigest(), "public_download": public_download},
        )
        suffix = "，并已开放官网公开下载" if public_download else ""
        return flash(request, f"版本 {version} 已发布到 {channel} 渠道{suffix}")
    except (ValueError, OSError) as exc:
        return flash(request, f"发布失败：{exc}", True)
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        if "final_path" in locals() and not published:
            try:
                final_path.unlink(missing_ok=True)
            except OSError:
                pass


@app.post("/admin/releases/{release_id}/update")
def release_update(
    request: Request,
    release_id: int,
    channel: str = Form("stable"),
    notes: str = Form(""),
    mandatory: int = Form(0),
    percent: int = Form(100),
    min_app_version: str = Form(""),
    revoked: int = Form(0),
    public_download: int = Form(0),
    user=Depends(admin),
):
    try:
        minimum = min_app_version.strip()
        if channel not in ("stable", "beta", "lts", "pilot"):
            raise ValueError("发布渠道无效")
        if not 1 <= percent <= 100 or mandatory not in (0, 1) or revoked not in (0, 1):
            raise ValueError("灰度比例、强制更新或发布状态无效")
        if public_download not in (0, 1):
            raise ValueError("公开下载选项无效")
        if len(notes) > 20000:
            raise ValueError("发行说明不能超过 20000 个字符")
        if revoked:
            public_download = 0  # withdrawn releases are never publicly downloadable
        if minimum:
            version_tuple(minimum)
        with db.transaction(immediate=True) as con:
            release = con.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()
            if not release:
                raise HTTPException(404, "版本不存在")
            if minimum and version_tuple(minimum) > version_tuple(release["version"]):
                raise ValueError("最低可升级版本不能高于当前发布版本")
            if con.execute(
                "SELECT 1 FROM releases WHERE version=? AND channel=? AND id<>?",
                (release["version"], channel, release_id),
            ).fetchone():
                raise ValueError("该版本号在目标渠道已经存在")
            con.execute(
                """UPDATE releases SET channel=?,notes=?,mandatory=?,percent=?,min_app_version=?,
                   revoked=?,public_download=? WHERE id=?""",
                (channel, notes.strip(), mandatory, percent, minimum or None, revoked, public_download, release_id),
            )
        db.audit(
            user["email"],
            "release.update",
            str(release_id),
            {"version": release["version"], "channel": channel, "percent": percent,
             "mandatory": mandatory, "revoked": revoked, "public_download": public_download},
        )
        return flash(request, "版本设置已保存")
    except HTTPException:
        raise
    except ValueError as exc:
        return flash(request, f"版本设置保存失败：{exc}", True)


@app.post("/admin/releases/{release_id}/revoke")
def revoke_release(request: Request, release_id: int, user=Depends(admin)):
    with db.transaction(immediate=True) as con:
        release = con.execute("SELECT revoked FROM releases WHERE id=?", (release_id,)).fetchone()
        if not release:
            raise HTTPException(404, "版本不存在")
        if release["revoked"]:
            return flash(request, "该版本已经撤回")
        con.execute("UPDATE releases SET revoked=1 WHERE id=?", (release_id,))
    db.audit(user["email"], "release.revoke", str(release_id))
    return flash(request, "版本已撤回，客户端不会再收到或下载该版本")


@app.post("/admin/releases/{release_id}/public-download")
def release_download_policy(
    request: Request,
    release_id: int,
    public_download: int = Form(),
    user=Depends(admin),
):
    """开关某个版本的官网公开下载；只影响公开下载页，客户端自动更新仍按订阅与灰度鉴权。"""
    if public_download not in (0, 1):
        return flash(request, "公开下载设置无效", True)
    with db.transaction(immediate=True) as con:
        release = con.execute(
            "SELECT id,version,revoked FROM releases WHERE id=?", (release_id,)
        ).fetchone()
        if not release:
            raise HTTPException(404, "版本不存在")
        if public_download and release["revoked"]:
            return flash(request, "已撤回的版本不能开放公开下载", True)
        con.execute("UPDATE releases SET public_download=? WHERE id=?", (public_download, release_id))
    db.audit(
        user["email"],
        "release.download_policy",
        str(release_id),
        {"version": release["version"], "public_download": public_download},
    )
    action = "已开放官网公开下载" if public_download else "已从官网下载页隐藏"
    return flash(request, f"PrimaPilot {release['version']} {action}")


@app.get("/admin/releases/{release_id}/download")
def admin_release_download(release_id: int, user=Depends(admin)):
    """管理员直接下载任意已上传的安装包，不受公开下载开关和灰度限制。"""
    with db.read() as con:
        release = con.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()
    if not release:
        raise HTTPException(404, "版本不存在")
    try:
        path = release_package(settings.data_dir, release)
    except FileNotFoundError as exc:
        raise HTTPException(404, "安装包文件缺失或路径无效") from exc
    except ValueError as exc:
        raise HTTPException(500, "安装包哈希不匹配，已停止下载") from exc
    return FileResponse(path, filename=release["file_name"], media_type="application/octet-stream")


@app.get("/admin/audit")
def audit_page(request: Request, user=Depends(admin)):
    with db.read() as con:
        rows = audit_rows(con.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 300").fetchall())
    return render(request, "admin/audit.html", rows=rows, user=user)


@app.get("/admin/activity")
def activity_page(request: Request, user=Depends(admin), q: str = "", status: str = "all", days: int = 7):
    """客户端活动：版本分布、每日活跃与设备列表（含未授权使用与疑似破解的标记）。"""
    days = max(1, min(int(days or 7), 90))
    status = status if status in presence.INSTALL_STATUSES else "all"
    with db.read() as con:
        stats = presence.overview(con, days)
        rows = presence.installs(con, q=q, status=status, days=days)
    return render(request, "admin/activity.html", stats=stats, rows=rows, q=q, status=status, days=days,
                  flag_labels=presence.FLAG_LABELS, user=user)


@app.get("/admin/activity/{install_id}")
def activity_detail(request: Request, install_id: str, user=Depends(admin)):
    with db.read() as con:
        detail = presence.install_detail(con, install_id)
    if detail is None:
        raise HTTPException(404, "设备活动记录不存在")
    return render(request, "admin/activity_detail.html", item=detail["install"], events=detail["events"],
                  kind_labels=presence.KIND_LABELS, packaging_labels=presence.PACKAGING_LABELS, days=1, user=user)


@app.post("/admin/activity/{install_id}/note")
def activity_note(request: Request, install_id: str, note: str = Form(""), user=Depends(admin)):
    with db.transaction(immediate=True) as con:
        saved = presence.set_note(con, install_id, note, user["email"])
    if not saved:
        raise HTTPException(404, "设备活动记录不存在")
    db.audit(user["email"], "activity.note", install_id, {"note": note[:300]})
    return flash(request, "已保存该设备的备注")
