from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import urllib.parse
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from .db import iso, now
from .main import app, db, member, settings, signer
from .security import entitlement_payload, epay_sign, epay_verify, token_hash
from .services import (
    bearer_session,
    begin_device_authorization,
    catalog,
    exchange_device_code,
    group_names,
    installer_product_version,
    refresh_session,
    revoke_reused_refresh,
    subscription,
    version_tuple,
)


class DeviceStart(BaseModel):
    device_id: str = Field(min_length=8, max_length=128)
    device_name: str = Field(default="PrimaPilot Workstation", max_length=100)


class DevicePoll(BaseModel):
    device_code: str
    device_id: str


class RefreshRequest(BaseModel):
    refresh_token: str


def bearer(request: Request):
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(401, "需要 Bearer 访问令牌")
    with db.read() as con:
        session = bearer_session(con, header[7:].strip())
    if not session or session["device_revoked"]:
        raise HTTPException(401, "访问令牌无效或已过期")
    return session


def subscriber(session=Depends(bearer)):
    """A valid device session also needs an active subscription for cloud content."""
    with db.read() as con:
        sub = subscription(con, session["user_id"])
        if not sub:
            raise HTTPException(403, "订阅已到期，请续费后访问技能商店")
        if json.loads(sub["features_json"]).get("shop") is False:
            raise HTTPException(403, "当前套餐未开通技能商店")
    return session


@app.get("/api/health")
def health():
    with db.read() as con:
        con.execute("SELECT 1").fetchone()
    return {"ok": True, "service": "PrimaPilot-commerce", "time": iso()}


@app.get("/api/v1/config")
def client_config():
    return {
        "authorization_endpoint": "/api/v1/auth/device",
        "token_endpoint": "/api/v1/auth/token",
        "catalog_endpoint": "/api/v1/skills",
        "legacy_catalog_path": "/v4/index.json",
        "update_endpoint": "/api/v1/updates/check",
        "entitlement_public_key": signer.public_pem(),
        "canonical_json": {"sort_keys": True, "separators": [",", ":"], "ensure_ascii": False},
    }


@app.post("/api/v1/auth/device")
def start_device(data: DeviceStart, request: Request):
    try:
        with db.transaction() as con:
            result = begin_device_authorization(con, data.device_id, data.device_name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        **result,
        "verification_uri": f"{settings.public_url}/activate",
        "verification_uri_complete": f"{settings.public_url}/activate?code={result['user_code']}",
    }


@app.post("/api/v1/auth/token")
def poll_device(data: DevicePoll):
    with db.transaction(immediate=True) as con:
        try:
            result = exchange_device_code(con, data.device_code, data.device_id)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        if not result:
            pending = con.execute(
                "SELECT status,expires_at FROM device_codes WHERE device_code_hash=?", (token_hash(data.device_code),)
            ).fetchone()
            if pending and pending["status"] == "pending" and pending["expires_at"] > iso():
                raise HTTPException(428, "authorization_pending")
            raise HTTPException(400, "授权码无效、过期或已使用")
        signed = signer.sign(result.pop("entitlement_claims"))
    return {**result, "entitlement": signed}


@app.post("/api/v1/auth/refresh")
def refresh(data: RefreshRequest):
    con = db.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        try:
            result = refresh_session(con, data.refresh_token)
        except PermissionError as exc:
            revoke_reused_refresh(con, data.refresh_token)
            con.commit()
            raise HTTPException(401, str(exc)) from exc
        signed = signer.sign(result.pop("entitlement_claims"))
        con.commit()
    except BaseException:
        if con.in_transaction:
            con.rollback()
        raise
    finally:
        con.close()
    return {**result, "entitlement": signed}


@app.get("/api/v1/auth/entitlement")
def entitlement(session=Depends(bearer)):
    with db.read() as con:
        sub = subscription(con, session["user_id"])
        if not sub:
            raise HTTPException(403, "订阅已到期")
        user = con.execute("SELECT * FROM users WHERE id=?", (session["user_id"],)).fetchone()
        device = con.execute("SELECT * FROM devices WHERE id=?", (session["device_id"],)).fetchone()
        payload = entitlement_payload(user, device, sub, sub, group_names(con, session["user_id"]))
    return {
        "status": "active",
        "expires_at": sub["expires_at"],
        "plan": sub["code"],
        "entitlement": signer.sign(payload),
    }


@app.post("/api/v1/auth/logout")
def device_logout(session=Depends(bearer), request: Request = None):
    with db.transaction() as con:
        con.execute("UPDATE sessions SET revoked_at=? WHERE id=?", (iso(), session["session_id"]))
    return {"ok": True}


def skill_for_user(con, name: str, user_id: int | None):
    row = next((item for item in catalog(con, user_id) if item["name"] == name), None)
    if not row:
        raise HTTPException(404, "技能不存在或当前账号无权访问")
    return row


def index_entry(row) -> dict:
    content = json.loads(row["content_json"])
    return {
        "name": row["name"],
        "title": row["title"],
        "description": row["description"],
        "author": row["author"],
        "version": row["version"],
        "sha256": row["sha256"],
        "min_app_version": row["min_app_version"],
        "max_app_version": row["max_app_version"],
        "tools": content.get("tools", []),
        "writes": content.get("writes", False),
        "category": row["category"],
        "featured": row["featured"],
    }


@app.get("/v4/index.json")
def legacy_index(app_version: str | None = None, session=Depends(subscriber)):
    with db.read() as con:
        rows = catalog(con, session["user_id"], app_version)
    return {"schema": 1, "skills": [index_entry(row) for row in rows]}


@app.get("/v4/skills/{name}/p6mcp.json")
def legacy_skill(name: str, session=Depends(subscriber)):
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,62}[a-z0-9]", name):
        raise HTTPException(404, "技能不存在")
    with db.read() as con:
        row = skill_for_user(con, name, session["user_id"])
        content = json.loads(row["content_json"])
        if (
            hashlib.sha256(
                json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            != row["sha256"]
        ):
            raise HTTPException(500, "技能元数据校验失败")
    return Response(row["content_json"].encode("utf-8"), media_type="application/json")


@app.get("/api/v1/skills")
def list_skills(session=Depends(subscriber), app_version: str | None = None):
    with db.read() as con:
        rows = catalog(con, session["user_id"], app_version)
        groups = group_names(con, session["user_id"])
    return {"schema": 1, "groups": groups, "skills": [index_entry(r) for r in rows]}


@app.get("/api/v1/skills/{name}")
def get_skill(name: str, session=Depends(subscriber)):
    with db.read() as con:
        row = skill_for_user(con, name, session["user_id"])
        content = json.loads(row["content_json"])
    return {
        **content,
        "category": row["category"],
        "featured": row["featured"],
        "signature": signer.sign({"name": name, "version": row["version"], "sha256": row["sha256"]}),
    }


def epay_config() -> tuple[str, str, str]:
    return (os.getenv("EPAY_GATEWAY", "").rstrip("/"), os.getenv("EPAY_PID", ""), os.getenv("EPAY_KEY", ""))


@app.post("/account/orders")
def create_order(request: Request, user=Depends(member), product_id: int = Form(), channel: str = Form("alipay")):
    if channel not in ("alipay", "wxpay"):
        raise HTTPException(400, "不支持的支付方式")
    with db.transaction(immediate=True) as con:
        product = con.execute("SELECT * FROM products WHERE id=? AND active=1", (product_id,)).fetchone()
        if not product:
            raise HTTPException(404, "商品不存在或已下架")
        from .security import token

        order_no = "P6" + now().strftime("%Y%m%d%H%M%S") + token()[:8].upper()
        con.execute(
            """INSERT INTO orders(order_no,user_id,product_id,product_name,amount_fen,duration_days,
                                channel,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                order_no,
                user["id"],
                product["id"],
                product["name"],
                product["price_fen"],
                product["duration_days"],
                channel,
                iso(),
                iso(),
            ),
        )
        order_id = con.execute("SELECT id FROM orders WHERE order_no=?", (order_no,)).fetchone()[0]
    return RedirectResponse(f"/account/orders/{order_id}", 303)


@app.get("/account/orders/{order_id}")
def order_page(request: Request, order_id: int, user=Depends(member)):
    with db.read() as con:
        order = con.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
    if not order:
        raise HTTPException(404, "订单不存在")
    gateway, pid, secret = epay_config()
    configured = bool(gateway.startswith("https://") and pid and secret)
    return __import__("app.main", fromlist=["render"]).render(
        request, "order.html", order=order, user=user, configured=configured
    )


@app.post("/account/orders/{order_id}/pay")
def pay_order(request: Request, order_id: int, user=Depends(member)):
    gateway, pid, secret = epay_config()
    if not all((gateway, pid, secret)) or not gateway.startswith("https://"):
        raise HTTPException(503, "易支付尚未配置，请联系管理员开通")
    with db.read() as con:
        order = con.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
    if not order or order["status"] != "pending":
        raise HTTPException(409, "订单不可支付")
    params = {
        "pid": pid,
        "type": order["channel"],
        "out_trade_no": order["order_no"],
        "notify_url": f"{settings.public_url}/api/v1/payments/epay/notify",
        "return_url": f"{settings.public_url}/account/orders/{order_id}",
        "name": order["product_name"],
        "money": f"{order['amount_fen'] / 100:.2f}",
    }
    params["sign"] = epay_sign(params, secret)
    params["sign_type"] = "MD5"
    return RedirectResponse(f"{gateway}/submit.php?{urllib.parse.urlencode(params)}", 303)


def money_fen(value) -> int:
    try:
        amount = Decimal(str(value))
        return int(amount * 100) if amount == amount.quantize(Decimal("0.01")) else -1
    except (InvalidOperation, ValueError):
        return -1


def fulfill(order_no: str, trade_no: str, amount: int, notify: dict) -> None:
    with db.transaction(immediate=True) as con:
        order = con.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()
        if not order:
            raise ValueError("订单不存在")
        if order["amount_fen"] != amount:
            raise ValueError("订单金额不一致")
        if order["status"] == "paid":
            if order["trade_no"] != trade_no:
                raise ValueError("支付流水号不一致")
            return
        if order["status"] != "pending":
            raise ValueError("订单状态不可开通")
        stamp = now()
        sub = subscription(con, order["user_id"])
        next_revision = (sub["revision"] if sub else 0) + 1
        start = (
            max(stamp, __import__("app.services", fromlist=["parse_time"]).parse_time(sub["expires_at"]))
            if sub
            else stamp
        )
        product = con.execute("SELECT * FROM products WHERE id=?", (order["product_id"],)).fetchone()
        expires = start + timedelta(days=order["duration_days"])
        if sub and sub["plan_id"] == product["plan_id"]:
            con.execute(
                "UPDATE subscriptions SET expires_at=?,revision=revision+1 WHERE id=?", (iso(expires), sub["id"])
            )
        else:
            if sub:
                con.execute("UPDATE subscriptions SET status='replaced',revision=revision+1 WHERE id=?", (sub["id"],))
            con.execute(
                """INSERT INTO subscriptions(user_id,plan_id,starts_at,expires_at,revision,source_order_id,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (order["user_id"], product["plan_id"], iso(stamp), iso(expires), next_revision, order["id"], iso()),
            )
        con.execute(
            "UPDATE orders SET status='paid',trade_no=?,paid_at=?,notify_json=?,updated_at=? WHERE id=?",
            (trade_no, iso(), json.dumps(notify, ensure_ascii=False), iso(), order["id"]),
        )


@app.api_route("/api/v1/payments/epay/notify", methods=["GET", "POST"])
async def epay_notify(request: Request):
    _gateway, pid, secret = epay_config()
    if not secret:
        return PlainTextResponse("fail", 503)
    data = dict(request.query_params)
    if request.method == "POST":
        data.update(dict(await request.form()))
    if not epay_verify(data, secret) or str(data.get("pid")) != pid:
        return PlainTextResponse("fail", 400)
    if data.get("trade_status") != "TRADE_SUCCESS":
        return PlainTextResponse("success")
    try:
        amount = money_fen(data.get("money"))
        if amount < 0:
            raise ValueError("金额格式错误")
        fulfill(str(data.get("out_trade_no", "")), str(data.get("trade_no", "")), amount, data)
    except (ValueError, TypeError):
        return PlainTextResponse("fail", 400)
    return PlainTextResponse("success")


def _rollout_bucket(release_id: int, device_uid: str) -> int:
    digest = hashlib.sha256(f"{release_id}:{device_uid}".encode()).hexdigest()
    return int(digest[:8], 16) % 100


def _release_eligible(release, current: tuple[int, ...], device_uid: str) -> bool:
    if release["revoked"] or release["published_at"] is None:
        return False
    try:
        if version_tuple(release["version"]) <= current:
            return False
        if release["min_app_version"]:
            if current < version_tuple(release["min_app_version"]):
                return False
    except ValueError:
        return False
    try:
        # Older servers accepted a mislabeled upload (for example 4.4.6 bytes published as 4.6.0).
        # Never advertise that record again, even before an administrator revokes it.
        storage = settings.data_dir / release["storage_path"]
        if not storage.is_file() or installer_product_version(storage) != release["version"]:
            return False
    except (OSError, ValueError):
        return False
    return _rollout_bucket(release["id"], device_uid) < release["percent"]


def _download_grant(release_id: int, device_uid: str, channel: str, current: str, expires: int) -> str:
    message = f"update-download|{release_id}|{device_uid}|{channel}|{current}|{expires}".encode()
    return hmac.new(settings.session_secret.encode(), message, hashlib.sha256).hexdigest()


@app.post("/api/v1/updates/check")
def update_check(data: dict, session=Depends(bearer)):
    current = str(data.get("app_version", "0.0.0"))
    channel = str(data.get("channel", "stable"))
    device_id = str(data.get("device_id", ""))
    if device_id != session["device_uid"]:
        raise HTTPException(403, "更新请求与已授权设备不一致")
    with db.read() as con:
        if not subscription(con, session["user_id"]):
            raise HTTPException(403, "订阅已到期，请续费后检查更新")
    if channel not in ("stable", "beta", "lts", "pilot"):
        raise HTTPException(400, "无效更新渠道")
    try:
        current_tuple = version_tuple(current)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    with db.read() as con:
        releases = con.execute(
            "SELECT * FROM releases WHERE channel=? AND published_at IS NOT NULL", (channel,)
        ).fetchall()
    eligible = [r for r in releases if _release_eligible(r, current_tuple, device_id)]
    if not eligible:
        return {"current": current, "newer": False, "latest": current, "mandatory": False}
    latest = max(eligible, key=lambda r: version_tuple(r["version"]))
    mandatory = latest["mandatory"] or any(r["mandatory"] for r in eligible)
    expires = int(time.time()) + 3600
    grant = _download_grant(latest["id"], device_id, channel, current, expires)
    download_url = (
        f"{settings.public_url}/api/v1/updates/download/{latest['id']}?"
        + urllib.parse.urlencode({
            "channel": channel,
            "from": current,
            "expires": expires,
            "grant": grant,
        })
    )
    manifest = {
        "version": latest["version"],
        "channel": channel,
        "file_name": latest["file_name"],
        "sha256": latest["sha256"],
        "size": latest["size"],
        "url": download_url,
        "mandatory": bool(mandatory),
        "notes": latest["notes"],
    }
    return {
        "current": current,
        "latest": latest["version"],
        "newer": True,
        **manifest,
        "manifest_signature": signer.sign(manifest),
    }


@app.get("/api/v1/updates/download/{release_id}")
def download_update(
    release_id: int,
    channel: str = Query(...),
    from_version: str = Query(..., alias="from"),
    expires: int = Query(...),
    grant: str = Query(...),
    session=Depends(bearer),
):
    now_ts = int(time.time())
    if expires < now_ts or expires > now_ts + 7200:
        raise HTTPException(403, "更新下载凭据已过期，请重新检查更新")
    expected = _download_grant(release_id, session["device_uid"], channel, from_version, expires)
    if not hmac.compare_digest(grant, expected):
        raise HTTPException(403, "更新下载凭据与当前设备不匹配")
    with db.read() as con:
        if not subscription(con, session["user_id"]):
            raise HTTPException(403, "订阅已到期，请续费后下载更新")
        release = con.execute(
            """SELECT * FROM releases WHERE id=? AND channel=? AND published_at IS NOT NULL AND revoked=0""",
            (release_id, channel),
        ).fetchone()
    if not release:
        raise HTTPException(404, "更新包不存在或已撤回")
    try:
        current_tuple = version_tuple(from_version)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not _release_eligible(release, current_tuple, session["device_uid"]):
        raise HTTPException(403, "当前设备不符合此更新的渠道、版本或灰度条件")
    path = (settings.data_dir / release["storage_path"]).resolve()
    if not path.is_relative_to(settings.data_dir.resolve()) or not path.is_file():
        raise HTTPException(404, "更新文件缺失")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != release["sha256"]:
        raise HTTPException(500, "更新包哈希不匹配，已停止下载")
    return FileResponse(path, filename=release["file_name"], media_type="application/octet-stream")
