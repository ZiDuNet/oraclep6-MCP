from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import __version__, payments
from .db import Database, iso
from .security import Signer, verify_password
from .services import (
    catalog,
    create_user,
    create_web_session,
    group_names,
    release_package,
    subscription,
    web_user,
)
from .settings import get_settings, validate_settings
from .subscriptions import format_local, subscription_view

settings = get_settings()
validate_settings(settings)
db = Database(settings.data_dir / "commerce.db")
signer = Signer(settings.data_dir / "keys")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["localtime"] = format_local


@asynccontextmanager
async def lifespan(_app):
    init()
    yield


app = FastAPI(title="PrimaPilot 商业服务中心", version=__version__, docs_url="/api/docs", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
app.state.db = db
app.state.signer = signer
app.state.settings = settings
app.state.attempts = {}
app.state.attempts_lock = threading.Lock()

LOGIN_WINDOW_SECONDS = 300
LOGIN_MAX_ATTEMPTS = 8
LOGIN_MAX_KEYS = 1024
CHANNEL_LABELS = {"stable": "正式版", "beta": "测试版", "lts": "长期支持版", "pilot": "试点版"}


def init() -> None:
    db.init()
    with db.transaction(immediate=True) as con:
        if not con.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            create_user(con, settings.bootstrap_email, settings.bootstrap_password, "系统管理员", "admin")
        if not con.execute("SELECT 1 FROM plans").fetchone():
            con.execute(
                "INSERT INTO plans(code,name,duration_days,seats,features_json) VALUES(?,?,?,?,?)",
                (
                    "professional",
                    "专业版",
                    365,
                    1,
                    json.dumps({"writes": True, "shop": True, "data_sources": ["database", "xer", "eppm"]}),
                ),
            )
        plan_id = con.execute("SELECT id FROM plans WHERE code='professional'").fetchone()[0]
        if not con.execute("SELECT 1 FROM products").fetchone():
            con.execute(
                """INSERT INTO products(sku,name,description,plan_id,price_fen,duration_days,sort_order,created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                ("pro-year", "专业版 · 年度订阅", "1 台设备，包含技能商店与软件更新", plan_id, 0, 365, 1, iso()),
            )
        if not con.execute("SELECT 1 FROM groups WHERE name='精选用户'").fetchone():
            con.execute(
                "INSERT INTO groups(name,description,created_at) VALUES(?,?,?)", ("精选用户", "精选及内测技能", iso())
            )
        from .skills_seed import seed_skills

        seed_skills(con)


def current_user(request: Request):
    with db.read() as con:
        return web_user(con, request.cookies.get("p6c_session"))


def member(request: Request):
    user = current_user(request)
    if not user:
        raise HTTPException(401, "请先登录")
    return user


def admin(request: Request):
    user = current_user(request)
    if not user:
        raise HTTPException(401, "请先登录管理员账号")
    if user["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user


def flash(request: Request, text: str, error: bool = False) -> RedirectResponse:
    target = safe_return_target(request.headers.get("referer"))
    response = RedirectResponse(target, 303)
    payload = json.dumps({"text": text, "error": error}, ensure_ascii=False, separators=(",", ":"))
    encoded = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    signature = hmac.new(settings.session_secret.encode(), encoded.encode(), hashlib.sha256).hexdigest()
    response.set_cookie(
        "p6c_flash",
        encoded + "." + signature,
        max_age=20,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return response


def take_flash(request: Request) -> dict | None:
    raw = request.cookies.get("p6c_flash")
    if not raw or "." not in raw:
        return None
    encoded, signature = raw.rsplit(".", 1)
    expected = hmac.new(settings.session_secret.encode(), encoded.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
        return json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        return None


def _origin(value: str) -> tuple[str, str]:
    parsed = urlsplit(value)
    return parsed.scheme.lower(), parsed.netloc.lower()


def is_api_request(request: Request) -> bool:
    return request.url.path.startswith(("/api/", "/v4/"))


def safe_return_target(target: str | None) -> str:
    if not target:
        return "/admin"
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc:
        if _origin(target) != _origin(settings.public_url):
            return "/admin"
        return parsed.path + (("?" + parsed.query) if parsed.query else "")
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/admin"
    return target


def same_origin_request(request: Request) -> bool:
    """A browser POST must come from this site. Empty headers keep CLI/tests usable."""
    fetch_site = request.headers.get("sec-fetch-site", "").lower()
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return False
    allowed = {_origin(settings.public_url)}
    request_origin = _origin(str(request.base_url))
    if request_origin[0] and request_origin[1]:
        allowed.add(request_origin)
    source = request.headers.get("origin")
    if source:
        return _origin(source) in allowed
    referer = request.headers.get("referer")
    if referer:
        return _origin(referer) in allowed
    return True


def render(request: Request, page: str, **context):
    message = take_flash(request)
    response = templates.TemplateResponse(
        request,
        page,
        {
            "user": current_user(request),
            "message": message,
            "settings": settings,
            **context,
        },
    )
    if message:
        response.delete_cookie("p6c_flash")
    return response


def begin_login_attempt(key: str) -> bool:
    """Reserve one attempt atomically so parallel guesses cannot bypass the limit."""
    timestamp = time.monotonic()
    cutoff = timestamp - LOGIN_WINDOW_SECONDS
    with app.state.attempts_lock:
        attempts = app.state.attempts
        for stale_key in [name for name, window in attempts.items() if not window or window[-1] < cutoff]:
            attempts.pop(stale_key, None)
        window = attempts.get(key)
        while window and window[0] < cutoff:
            window.popleft()
        if window is not None and len(window) >= LOGIN_MAX_ATTEMPTS:
            return False
        if window is None:
            if len(attempts) >= LOGIN_MAX_KEYS:
                oldest = min(attempts, key=lambda name: attempts[name][-1])
                attempts.pop(oldest, None)
            window = attempts[key] = deque()
        window.append(timestamp)
        return True


def clear_login_attempts(key: str) -> None:
    with app.state.attempts_lock:
        app.state.attempts.pop(key, None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not is_api_request(request):
        if not same_origin_request(request):
            return HTMLResponse(
                "<h1>403</h1><p>请求来源校验失败，请从本站页面重新提交。</p><a href='/'>返回首页</a>",
                403,
            )
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "media-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self' https:"
    )
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if settings.public_url.startswith("https://") and request.url.path != "/api/health":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if is_api_request(request):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if is_api_request(request):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    if exc.status_code == 401:
        if request.url.path == "/activate" and request.method == "GET":
            target = "/activate?" + urlencode({"code": request.query_params.get("code", "")})
            return RedirectResponse("/login?" + urlencode({"next": target}), 303)
        return RedirectResponse("/login", 303)
    return HTMLResponse(f"<h1>{exc.status_code}</h1><p>{exc.detail}</p><a href='/'>返回首页</a>", exc.status_code)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return render(request, "home.html", version=__version__)


@app.get("/skills", response_class=HTMLResponse)
def skill_square(request: Request, q: str = "", category: str = ""):
    """Public marketing metadata only. Skill bodies stay behind device authorization."""
    with db.read() as con:
        rows = con.execute(
            """SELECT s.id,s.name,s.title,s.description,s.author,s.category,s.version,
                      s.visibility,s.featured
               FROM skills s
               WHERE s.published_at IS NOT NULL AND s.visibility!='hidden'
                 AND s.version=(SELECT MAX(s2.version) FROM skills s2
                                WHERE s2.name=s.name AND s2.published_at IS NOT NULL)
               ORDER BY s.featured DESC,s.category,s.title"""
        ).fetchall()
    categories = sorted({row["category"] for row in rows})
    query = q.strip().lower()
    skills = [
        row for row in rows
        if (not category or row["category"] == category)
        and (not query or query in f"{row['name']} {row['title']} {row['description']} {row['author']}".lower())
    ]
    return render(request, "skill_square.html", skills=skills, categories=categories,
                  q=q.strip(), selected_category=category)


@app.get("/download", response_class=HTMLResponse)
def download_page(request: Request):
    """Public installer downloads. Only releases explicitly opened by an administrator appear here."""
    with db.read() as con:
        releases = con.execute(
            """SELECT id,version,channel,notes,file_name,sha256,size,published_at
               FROM releases
               WHERE published_at IS NOT NULL AND revoked=0 AND public_download=1
               ORDER BY CASE channel WHEN 'stable' THEN 0 ELSE 1 END, published_at DESC, id DESC"""
        ).fetchall()
    featured_id = next((row["id"] for row in releases if row["channel"] == "stable"), None)
    return render(
        request,
        "download.html",
        releases=releases,
        channel_labels=CHANNEL_LABELS,
        featured_id=featured_id,
    )


@app.get("/download/{release_id}")
def download_release(release_id: int):
    with db.read() as con:
        release = con.execute(
            """SELECT * FROM releases
               WHERE id=? AND published_at IS NOT NULL AND revoked=0 AND public_download=1""",
            (release_id,),
        ).fetchone()
    if not release:
        raise HTTPException(404, "安装包不存在或未开放下载")
    try:
        path = release_package(settings.data_dir, release)
    except FileNotFoundError as exc:
        raise HTTPException(404, "安装包文件缺失") from exc
    except ValueError as exc:
        raise HTTPException(500, "安装包校验失败，已停止下载") from exc
    return FileResponse(path, filename=release["file_name"], media_type="application/octet-stream")


def next_page(next: str) -> str:
    """Where to go after login: a path on this site, never another origin."""
    return next if next.startswith("/") and not next.startswith("//") and "\\" not in next else "/account"


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/account", switch: int = 0):
    target = next_page(next)
    # This browser is already signed in: go straight on to the next page, for example the desktop app's
    # /activate?code=..., instead of asking for the same password again. switch=1 asks for the form to sign in
    # as another account.
    if not switch and current_user(request):
        return RedirectResponse(target, 303)
    return render(request, "login.html", next=target)


@app.post("/login")
def login(request: Request, email: str = Form(), password: str = Form(), next: str = Form("/account")):
    target = next_page(next)
    login_key = f"{request.client.host if request.client else 'local'}:{email.strip().lower()}"
    if not begin_login_attempt(login_key):
        return render(request, "login.html", error="登录尝试过于频繁，请五分钟后再试", next=target)
    with db.transaction(immediate=True) as con:
        user = con.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        if not user or not user["active"] or not verify_password(password, user["password_hash"]):
            return render(request, "login.html", error="用户名、邮箱或密码错误", next=target, email=email)
        session = create_web_session(con, user["id"])
    clear_login_attempts(login_key)
    response = RedirectResponse(target, 303)
    response.set_cookie(
        "p6c_session", session, max_age=7 * 86400, httponly=True, samesite="lax", secure=settings.cookie_secure
    )
    return response


@app.post("/logout")
def logout(request: Request):
    with db.transaction() as con:
        from .security import token_hash

        con.execute(
            "UPDATE sessions SET revoked_at=? WHERE token_hash=?",
            (iso(), token_hash(request.cookies.get("p6c_session", ""))),
        )
    response = RedirectResponse("/", 303)
    response.delete_cookie("p6c_session")
    return response


@app.get("/account", response_class=HTMLResponse)
def account(request: Request, user=Depends(member)):
    with db.read() as con:
        sub = subscription(con, user["id"])
        view = subscription_view(con, user["id"])
        orders = con.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 20", (user["id"],)).fetchall()
        devices = con.execute("SELECT * FROM devices WHERE user_id=? ORDER BY id DESC", (user["id"],)).fetchall()
        skills = catalog(con, user["id"])
        products = con.execute("SELECT * FROM products WHERE active=1 ORDER BY sort_order,price_fen").fetchall()
        groups = group_names(con, user["id"])
    active_devices = [device for device in devices if not device["revoked_at"]]
    seat_limit = int(sub["seats"]) if sub else 0
    return render(
        request,
        "account.html",
        sub=sub,
        view=view,
        orders=orders,
        devices=devices,
        active_devices=active_devices,
        seat_limit=seat_limit,
        skills=skills,
        products=products,
        groups=groups,
        payment_ready=payments.load_epay(db).configured,
        user=user,
    )


@app.get("/activate", response_class=HTMLResponse)
def activate_page(request: Request, user=Depends(member), code: str = ""):
    with db.read() as con:
        subscribed = bool(subscription(con, user["id"]))
    return render(request, "activate.html", code=code, user=user, subscribed=subscribed)


@app.post("/activate")
def activate(request: Request, user=Depends(member), user_code: str = Form()):
    from .services import approve_device

    with db.transaction(immediate=True) as con:
        ok = approve_device(con, user_code, user["id"])
    if ok:
        return RedirectResponse("/activate/confirmed", 303)
    return flash(request, "授权码无效、已使用或已过期，请在客户端重新发起登录。", True)


@app.get("/activate/confirmed", response_class=HTMLResponse)
def activated(request: Request, user=Depends(member)):
    return render(request, "activate.html", confirmed=True, user=user)


@app.post("/account/devices/{device_id}/revoke")
def revoke_device(request: Request, device_id: int, user=Depends(member)):
    with db.transaction(immediate=True) as con:
        device = con.execute(
            "SELECT id,device_uid,name FROM devices WHERE id=? AND user_id=? AND revoked_at IS NULL",
            (device_id, user["id"]),
        ).fetchone()
        if not device:
            raise HTTPException(404, "设备不存在或已解绑")
        stamp = iso()
        con.execute("UPDATE devices SET revoked_at=? WHERE id=?", (stamp, device_id))
        con.execute("UPDATE sessions SET revoked_at=? WHERE device_id=?", (stamp, device_id))
    db.audit(
        user["email"],
        "device.revoke",
        str(device_id),
        {"user_id": user["id"], "device_uid": device["device_uid"], "name": device["name"], "by": "self"},
    )
    return flash(request, "设备已解绑，该设备的登录令牌已失效")


from . import api, web_admin  # noqa: E402,F401  routes share the initialized application services


def run() -> None:
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=os.getenv("P6C_HOST", "127.0.0.1"),
        port=int(os.getenv("P6C_PORT", "8080")),
        reload=False,
        proxy_headers=True,
        forwarded_allow_ips=os.getenv("P6C_FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )


if __name__ == "__main__":
    run()
