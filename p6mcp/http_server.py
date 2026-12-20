"""One Streamable HTTP listener for local MCP and remote clients through NPC.

    p6mcp-server --http [--port N]

The local app requires a loopback Host and a Windows Credential Manager token. The public Host
goes to a separate MCP app with remote policy, OAuth and managed Bearer grants. Both use /mcp.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import hmac
import logging
import sys
from typing import Callable, Optional

from starlette.routing import Router

from p6mcp import config, credentials, runtime
from p6mcp.remote import RELAY_HEADER, RELAY_SECRET_KEY, public_origin, remote_wanted, resource_url

HOST = "127.0.0.1"
PATH = "/mcp"
log = logging.getLogger("p6mcp.http")


class Guard:
    """ASGI middleware in front of the SDK app: Host, Origin and bearer token on every HTTP request."""

    def __init__(self, app, port: int, token: str | Callable[[], Optional[str]]):
        if not token:
            raise ValueError("an access token is required")
        self.app = app
        self.token = token
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # lifespan: the SDK's session manager starts and stops here
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if headers.get("host", "").lower() not in self.hosts:
            await _reply(send, 421, "Invalid Host header")
            return
        if any(key.startswith("x-forwarded-") or key in ("forwarded", "x-real-ip", RELAY_HEADER) for key in headers):
            await _reply(send, 403, "Use the public Host for forwarded requests")
            return
        origin = headers.get("origin")
        if origin is not None and origin.lower() not in self.origins:
            await _reply(send, 403, "Invalid Origin header")
            return
        auth = headers.get("authorization", "")
        scheme, _, given = auth.partition(" ")
        try:
            token = await asyncio.to_thread(self.token) if callable(self.token) else self.token
        except credentials.SecretStoreError:
            await _reply(send, 503, "Credential Manager unavailable")
            return
        if (not token or scheme.lower() != "bearer" or
                not hmac.compare_digest(given.strip().encode("utf-8"), token.encode("utf-8"))):
            await _reply(send, 401, "Missing or invalid access token", {"www-authenticate": 'Bearer realm="p6mcp"'})
            return
        await self.app(scope, receive, send)


async def _reply(send, status: int, text: str, extra: Optional[dict] = None) -> None:
    body = text.encode("utf-8")
    headers = [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode())]
    headers += [(k.encode(), v.encode()) for k, v in (extra or {}).items()]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def build_app(port: int, token: str | Callable[[], Optional[str]]):
    """The guarded ASGI app (the SDK's own Host/Origin protection stays on as a second layer)."""
    from mcp.server.transport_security import TransportSecuritySettings

    from p6mcp.core import state
    from p6mcp.server import mcp
    state.TRANSPORT = "http"  # p6_use_database: a switch then applies to every later request of every client
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                         allowed_hosts=sorted({f"127.0.0.1:{port}", f"localhost:{port}"}),
                                         allowed_origins=sorted({f"http://127.0.0.1:{port}",
                                                                 f"http://localhost:{port}"}))
    app = mcp.streamable_http_app(streamable_http_path=PATH, transport_security=security, host=HOST)
    return Guard(app, port, token)


def _remote_key(st: config.Settings):
    if not remote_wanted(st):
        return None
    return (st.remote_mode, st.remote_public_host, st.remote_public_url, st.remote_allow_files,
            st.remote_allow_writes, st.allow_writes, st.tool_profile, st.raw.get("remote_pair_port"),
            st.raw.get("remote_ip_allowlist"), st.raw.get("remote_extra_redirect_uris"), st.raw.get("language"))


class SharedListener:
    """Keep local sessions alive across remote changes. Each SDK owns its own session manager."""

    def __init__(self, port: int, *, managed: bool = True):
        self.port = port
        self.managed = managed
        self.local = build_app(port, lambda: credentials.http_token(create=False))
        self.remote = None
        self.remote_key = None
        self.lifespan = Router(lifespan=self._lifespan)

    @asynccontextmanager
    async def _lifespan(self, _app):
        async with self.local.app.router.lifespan_context(self.local.app):
            self.closing = asyncio.Event()
            watcher = asyncio.create_task(self._watch_remote())
            try:
                yield
            finally:
                self.closing.set()
                await watcher

    async def _wait_for_change(self, key) -> None:
        while not self.closing.is_set() and key == _remote_key(config.load()):
            try:
                await asyncio.wait_for(self.closing.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                pass

    def _build_remote(self, st):
        from p6mcp.remote import server
        secret = credentials.get(RELAY_SECRET_KEY) if st.remote_mode == "relay" else None
        return server.build_app(st, relay_secret=secret, port=self.port)

    async def _watch_remote(self):
        from p6mcp.remote.files import start_sweeper
        while not self.closing.is_set():
            st = config.load()
            key = _remote_key(st)
            if key is None:
                await self._wait_for_change(None)
                continue
            runtime.write_status("starting", self.port, name="remote")
            try:
                remote = await asyncio.to_thread(self._build_remote, st)
                async with remote.app.router.lifespan_context(remote.app):
                    stop = start_sweeper(remote.handoff)
                    try:
                        self.remote, self.remote_key = remote, key
                        runtime.write_status("running", self.port, name="remote", url=resource_url(public_origin(st)))
                        await self._wait_for_change(key)
                    finally:
                        self.remote = self.remote_key = None
                        stop.set()
                runtime.write_status("stopped", self.port, name="remote")
            except Exception as exc:
                runtime.write_status("error", self.port, str(exc), name="remote")
                log.exception("Remote MCP setup failed")
                await self._wait_for_change(key)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.lifespan(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        headers = scope.get("headers", [])
        names = [name.lower() for name, _ in headers]
        if names.count(b"host") != 1 or names.count(b"authorization") > 1 or names.count(b"origin") > 1:
            await _reply(send, 400, "Invalid request headers")
            return
        host = dict(headers).get(b"host", b"").decode("latin-1").lower()
        st = config.load()
        relay = st.remote_mode == "relay" and RELAY_HEADER.encode() in names
        if host in self.local.hosts and not relay:
            if self.managed and not config.local_http_enabled(st.transport):
                await _reply(send, 403, "Local HTTP is off")
                return
            await self.local(scope, receive, send)
        elif self.remote is not None and _remote_key(st) == self.remote_key:
            await self.remote(scope, receive, send)
        else:
            await _reply(send, 421, "Invalid Host header")


def make_server(port: int, token: Optional[str] = None, *, managed: bool = False):
    import uvicorn
    app = build_app(port, token) if token is not None else SharedListener(port, managed=managed)
    cfg = uvicorn.Config(app, host=HOST, port=port, log_config=None, access_log=False, proxy_headers=False,
                         lifespan="on", timeout_graceful_shutdown=3)
    return uvicorn.Server(cfg)


def serve(port: Optional[int] = None, *, managed: bool = False) -> int:
    runtime.setup_logging("http-server")
    st = config.load()
    port = int(port or st.http_port)
    try:
        if not managed or config.local_http_enabled(st.transport) or remote_wanted(st):
            credentials.http_token(create=True)
    except credentials.SecretStoreError as e:
        runtime.write_status("error", port, str(e))
        log.error("no access token: %s", e)
        return 2
    from p6mcp import settings_logic
    if not settings_logic.port_free(port):
        msg = f"Port {port} is already in use. Choose another port in MCP service."
        runtime.write_status("error", port, msg)
        log.error(msg)
        return 3
    server = make_server(port, managed=managed)
    runtime.write_status("starting", port)
    log.info("HTTP server on http://%s:%s%s", HOST, port, PATH)

    orig_startup = server.startup

    async def startup(*a, **k):
        await orig_startup(*a, **k)
        if server.started:
            runtime.write_status("running", port, url=f"http://{HOST}:{port}{PATH}")
    server.startup = startup
    try:
        server.run()
    except Exception as e:  # reported to the tray app through the status file
        runtime.write_status("error", port, f"{type(e).__name__}: {e}")
        log.exception("HTTP server failed")
        return 1
    runtime.write_status("stopped", port)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="p6mcp-server --http")
    ap.add_argument("--http", action="store_true")
    ap.add_argument("--managed", action="store_true")
    ap.add_argument("--port", type=int)
    a = ap.parse_args(argv)
    return serve(a.port, managed=a.managed)


if __name__ == "__main__":
    sys.exit(main())
