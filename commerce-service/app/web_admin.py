from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile

from .db import iso, now
from .main import admin, app, db, flash, render, settings, signer
from .services import (
    create_user,
    installer_product_version,
    parse_skill,
    parse_time,
    subscription,
    validate_skill,
    version_tuple,
)

AUDIT_LABELS = {
    "user.create": "创建用户",
    "user.update": "修改用户权限",
    "subscription.grant": "开通或续期订阅",
    "group.create": "创建用户组",
    "skill.publish": "发布技能",
    "skill.visibility": "修改技能发布设置",
    "order.manual_paid": "人工确认收款",
    "release.publish": "发布软件版本",
    "release.revoke": "撤回软件版本",
    "device.revoke": "解绑设备",
}


def audit_rows(rows) -> list[dict]:
    return [dict(row, action_label=AUDIT_LABELS.get(row["action"], row["action"])) for row in rows]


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
    if visibility not in ("public", "groups", "hidden"):
        raise ValueError("无效可见范围")
    item = {
        **item,
        "title": title or item["name"],
        "description": description,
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
        for group_id in group_ids:
            con.execute("INSERT INTO skill_groups(skill_id,group_id) VALUES(?,?)", (target, group_id))
    if publish:
        con.execute("UPDATE skills SET published_at=COALESCE(published_at,?) WHERE id=?", (iso(), target))


@app.get("/admin")
def dashboard(request: Request, user=Depends(admin)):
    with db.read() as con:
        metrics = {
            "users": con.execute("SELECT COUNT(*) FROM users WHERE role='user'").fetchone()[0],
            "active": con.execute(
                "SELECT COUNT(*) FROM subscriptions WHERE status='active' AND expires_at>?", (iso(),)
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
        subs = {
            row["user_id"]: row
            for row in con.execute("SELECT * FROM subscriptions WHERE status='active' ORDER BY expires_at DESC")
        }
    return render(
        request,
        "admin/users.html",
        users=users,
        groups=groups,
        plans=plans,
        memberships=memberships,
        subs=subs,
        user=user,
    )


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
    except (ValueError, Exception) as exc:
        if isinstance(exc, HTTPException):
            raise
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
    if user_id == user["id"] and (not active or role != "admin"):
        return flash(request, "不能禁用或降级当前管理员账号", True)
    with db.transaction(immediate=True) as con:
        if not con.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise HTTPException(404, "用户不存在")
        con.execute("UPDATE users SET active=?,role=? WHERE id=?", (active, role, user_id))
        con.execute("DELETE FROM user_groups WHERE user_id=?", (user_id,))
        for group_id in groups:
            con.execute("INSERT INTO user_groups(user_id,group_id) VALUES(?,?)", (user_id, group_id))
        if not active:
            con.execute("UPDATE sessions SET revoked_at=? WHERE user_id=?", (iso(), user_id))
    db.audit(user["email"], "user.update", str(user_id), {"active": active, "role": role, "groups": groups})
    return flash(request, "用户权限与分组已保存")


@app.post("/admin/users/{user_id}/grant")
def grant_subscription(
    request: Request,
    user_id: int,
    plan_id: int = Form(),
    days: int = Form(365),
    user=Depends(admin),
):
    if not 1 <= days <= 3650:
        raise HTTPException(400, "授权天数应在 1 至 3650 天之间")
    with db.transaction(immediate=True) as con:
        if not con.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise HTTPException(404, "用户不存在")
        if not con.execute("SELECT 1 FROM plans WHERE id=?", (plan_id,)).fetchone():
            raise HTTPException(404, "套餐不存在")
        old = subscription(con, user_id)
        start = max(now(), parse_time(old["expires_at"])) if old else now()
        if old and old["plan_id"] == plan_id:
            con.execute(
                "UPDATE subscriptions SET expires_at=?,revision=revision+1 WHERE id=?",
                (iso(start + timedelta(days=days)), old["id"]),
            )
        else:
            next_revision = (old["revision"] if old else 0) + 1
            if old:
                con.execute(
                    "UPDATE subscriptions SET status='replaced',revision=revision+1 WHERE id=?", (old["id"],)
                )
            con.execute(
                """INSERT INTO subscriptions(user_id,plan_id,starts_at,expires_at,revision,created_at)
                           VALUES(?,?,?,?,?,?)""",
                (user_id, plan_id, iso(), iso(start + timedelta(days=days)), next_revision, iso()),
            )
    db.audit(user["email"], "subscription.grant", str(user_id), {"days": days, "plan_id": plan_id})
    return flash(request, "订阅已开通或续期，客户端刷新授权后生效")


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


@app.get("/admin/skills")
def skills_page(request: Request, user=Depends(admin)):
    with db.read() as con:
        rows = con.execute("SELECT * FROM skills ORDER BY name,version DESC").fetchall()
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
    user=Depends(admin),
):
    try:
        with db.transaction(immediate=True) as con:
            row = con.execute("SELECT * FROM skills WHERE id=?", (skill_id,)).fetchone()
            if not row:
                raise HTTPException(404, "技能不存在")
            save_skill(
                con,
                item=json.loads(row["content_json"]),
                title=row["title"],
                description=description.strip(),
                author=row["author"],
                category=category,
                visibility=visibility,
                featured=bool(featured),
                group_ids=groups,
                min_app=row["min_app_version"],
                max_app=row["max_app_version"],
                publish=bool(published),
                skill_id=skill_id,
            )
            if not published:
                con.execute("UPDATE skills SET published_at=NULL WHERE id=?", (skill_id,))
        db.audit(user["email"], "skill.visibility", str(skill_id), {"visibility": visibility, "published": published})
        return flash(request, "技能发布设置已保存")
    except ValueError as exc:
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
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,39}", sku):
        raise HTTPException(400, "SKU 使用小写字母、数字和短横线")
    if not name.strip() or not 1 <= duration_days <= 3650:
        raise HTTPException(400, "请填写商品名称，订阅时长应为 1 至 3650 天")
    try:
        from decimal import Decimal

        price = Decimal(price_yuan)
        if not price.is_finite() or price < 0 or price > Decimal("1000000") or price != price.quantize(Decimal("0.01")):
            raise ValueError
        with db.transaction() as con:
            con.execute(
                """INSERT INTO products(sku,name,description,plan_id,price_fen,duration_days,sort_order,created_at)
                           VALUES(?,?,?,?,?,?,?,?)""",
                (sku, name.strip(), description.strip(), plan_id, int(price * 100), duration_days, sort_order, iso()),
            )
        return flash(request, "商品已上架")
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
    if not name.strip() or not 1 <= seats <= 100:
        raise HTTPException(400, "请填写套餐名称，设备席位应为 1 至 100")
    allowed = {"database", "xer", "eppm", "pmdb"}
    if not data_sources or any(source not in allowed for source in data_sources):
        raise HTTPException(400, "请至少选择一种有效的数据源")
    features = {"writes": bool(writes), "shop": bool(shop), "data_sources": sorted(set(data_sources))}
    try:
        with db.transaction() as con:
            con.execute(
                "INSERT INTO plans(code,name,seats,features_json) VALUES(?,?,?,?)",
                (code, name.strip(), seats, json.dumps(features, ensure_ascii=False)),
            )
    except Exception as exc:
        return flash(request, f"套餐保存失败：{exc}", True)
    db.audit(user["email"], "plan.create", code, features)
    return flash(request, "套餐已创建，可在用户续期或商品中使用")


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
                           min_app_version,percent,published_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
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
                    iso(),
                    iso(),
                ),
            )
            os.replace(temp_path, final_path)
            temp_path = None
        published = True
        db.audit(user["email"], "release.publish", version, {"channel": channel, "sha256": digest.hexdigest()})
        return flash(request, f"版本 {version} 已发布到 {channel} 渠道")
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


@app.get("/admin/audit")
def audit_page(request: Request, user=Depends(admin)):
    with db.read() as con:
        rows = audit_rows(con.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 300").fetchall())
    return render(request, "admin/audit.html", rows=rows, user=user)
