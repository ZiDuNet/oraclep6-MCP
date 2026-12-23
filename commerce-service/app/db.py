from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin')),
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_groups (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    PRIMARY KEY(user_id, group_id)
);
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    duration_days INTEGER NOT NULL DEFAULT 365, seats INTEGER NOT NULL DEFAULT 1,
    features_json TEXT NOT NULL DEFAULT '{}', active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    plan_id INTEGER NOT NULL REFERENCES plans(id), starts_at TEXT NOT NULL, expires_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', revision INTEGER NOT NULL DEFAULT 1,
    source_order_id INTEGER, created_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual', granted_days INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '', operator TEXT NOT NULL DEFAULT '',
    replaced_at TEXT, cancelled_at TEXT
);
CREATE INDEX IF NOT EXISTS subscriptions_user_status ON subscriptions(user_id, status, expires_at);
CREATE TABLE IF NOT EXISTS subscription_grants (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    actor TEXT NOT NULL DEFAULT '', action TEXT NOT NULL, plan_id INTEGER NOT NULL,
    plan_name TEXT NOT NULL DEFAULT '', days INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
    before_plan TEXT NOT NULL DEFAULT '', after_plan TEXT NOT NULL DEFAULT '',
    before_expires_at TEXT, after_expires_at TEXT, detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS subscription_grants_user ON subscription_grants(user_id, id);
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_uid TEXT NOT NULL, name TEXT NOT NULL, public_key TEXT NOT NULL DEFAULT '',
    last_seen_at TEXT NOT NULL, revoked_at TEXT, UNIQUE(user_id, device_uid)
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_id INTEGER REFERENCES devices(id) ON DELETE CASCADE, token_hash TEXT NOT NULL UNIQUE,
    refresh_hash TEXT UNIQUE, expires_at TEXT NOT NULL, refresh_expires_at TEXT,
    revoked_at TEXT, replaced_by INTEGER, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS device_codes (
    id INTEGER PRIMARY KEY, device_code_hash TEXT NOT NULL UNIQUE, user_code TEXT NOT NULL UNIQUE,
    device_uid TEXT NOT NULL, device_name TEXT NOT NULL, user_id INTEGER REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'pending', expires_at TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL,
    title TEXT NOT NULL, description TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '精选', content_json TEXT NOT NULL,
    sha256 TEXT NOT NULL, min_app_version TEXT NOT NULL DEFAULT '4.4.1', max_app_version TEXT,
    visibility TEXT NOT NULL DEFAULT 'public' CHECK(visibility IN ('public','groups','hidden')),
    featured INTEGER NOT NULL DEFAULT 0, published_at TEXT, created_at TEXT NOT NULL,
    UNIQUE(name, version)
);
CREATE TABLE IF NOT EXISTS skill_groups (
    skill_id INTEGER NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    PRIMARY KEY(skill_id, group_id)
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '', plan_id INTEGER NOT NULL REFERENCES plans(id),
    price_fen INTEGER NOT NULL, duration_days INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY, order_no TEXT NOT NULL UNIQUE, user_id INTEGER NOT NULL REFERENCES users(id),
    product_id INTEGER NOT NULL REFERENCES products(id), product_name TEXT NOT NULL,
    amount_fen INTEGER NOT NULL, duration_days INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','paid','cancelled','refunded')),
    channel TEXT NOT NULL DEFAULT 'alipay', trade_no TEXT, paid_at TEXT,
    notify_json TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS orders_trade_no ON orders(trade_no) WHERE trade_no IS NOT NULL;
CREATE TABLE IF NOT EXISTS releases (
    id INTEGER PRIMARY KEY, version TEXT NOT NULL, channel TEXT NOT NULL DEFAULT 'stable',
    notes TEXT NOT NULL DEFAULT '', mandatory INTEGER NOT NULL DEFAULT 0,
    file_name TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
    storage_path TEXT NOT NULL, min_app_version TEXT, revoked INTEGER NOT NULL DEFAULT 0,
    percent INTEGER NOT NULL DEFAULT 100, public_download INTEGER NOT NULL DEFAULT 0,
    published_at TEXT, created_at TEXT NOT NULL,
    UNIQUE(version, channel)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS presence_installs (
    install_id TEXT PRIMARY KEY, hwid TEXT NOT NULL DEFAULT '', hwids TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
    first_ip TEXT NOT NULL DEFAULT '', last_ip TEXT NOT NULL DEFAULT '',
    user_id INTEGER, email TEXT NOT NULL DEFAULT '', plan TEXT NOT NULL DEFAULT '',
    app_version TEXT NOT NULL DEFAULT '', channel TEXT NOT NULL DEFAULT '', packaging TEXT NOT NULL DEFAULT '',
    os_name TEXT NOT NULL DEFAULT '', os_version TEXT NOT NULL DEFAULT '', arch TEXT NOT NULL DEFAULT '',
    device_name TEXT NOT NULL DEFAULT '',
    licensed INTEGER NOT NULL DEFAULT 0, ever_licensed INTEGER NOT NULL DEFAULT 0,
    events INTEGER NOT NULL DEFAULT 0, tool_calls INTEGER NOT NULL DEFAULT 0,
    denied_calls INTEGER NOT NULL DEFAULT 0, tool_totals_json TEXT NOT NULL DEFAULT '{}',
    suspicious INTEGER NOT NULL DEFAULT 0, flags TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '', note_by TEXT NOT NULL DEFAULT '', noted_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS presence_installs_seen ON presence_installs(last_seen_at);
CREATE TABLE IF NOT EXISTS presence_events (
    id INTEGER PRIMARY KEY, received_at TEXT NOT NULL, install_id TEXT NOT NULL, hwid TEXT NOT NULL DEFAULT '',
    user_id INTEGER, device_id INTEGER, licensed INTEGER NOT NULL DEFAULT 0,
    ip TEXT NOT NULL DEFAULT '', ip_chain TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '',
    app_version TEXT NOT NULL DEFAULT '', packaging TEXT NOT NULL DEFAULT '',
    os_name TEXT NOT NULL DEFAULT '', os_version TEXT NOT NULL DEFAULT '', device_name TEXT NOT NULL DEFAULT '',
    tool_calls INTEGER NOT NULL DEFAULT 0, denied_calls INTEGER NOT NULL DEFAULT 0,
    flags TEXT NOT NULL DEFAULT '', detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS presence_events_time ON presence_events(received_at);
CREATE INDEX IF NOT EXISTS presence_events_install ON presence_events(install_id, id);
CREATE TABLE IF NOT EXISTS presence_days (
    day TEXT NOT NULL, install_id TEXT NOT NULL, licensed INTEGER NOT NULL DEFAULT 0,
    events INTEGER NOT NULL DEFAULT 0, tool_calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(day, install_id)
);
CREATE TABLE IF NOT EXISTS presence_tools (
    day TEXT NOT NULL, tool TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0, denied INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(day, tool)
);
"""


def now() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime | None = None) -> str:
    return (value or now()).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._local = threading.local()

    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA busy_timeout=15000")
        con.execute("PRAGMA journal_mode=WAL")
        return con

    def init(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as con:
            con.executescript(SCHEMA)
            self._migrate(con)
            con.commit()

    @staticmethod
    def _migrate(con: sqlite3.Connection) -> None:
        """为已有数据库补上后续版本新增的列（幂等）。"""
        additions: dict[str, dict[str, str]] = {
            "subscriptions": {
                "source": "TEXT NOT NULL DEFAULT 'manual'",
                "granted_days": "INTEGER NOT NULL DEFAULT 0",
                "note": "TEXT NOT NULL DEFAULT ''",
                "operator": "TEXT NOT NULL DEFAULT ''",
                "replaced_at": "TEXT",
                "cancelled_at": "TEXT",
            },
            "releases": {
                "public_download": "INTEGER NOT NULL DEFAULT 0",
            },
        }
        for table, columns in additions.items():
            existing = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
            for name, ddl in columns.items():
                if name not in existing:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    @contextmanager
    def transaction(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        con = self.connect()
        try:
            con.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        con = self.connect()
        try:
            yield con
        finally:
            con.close()

    def setting(self, key: str, default: str = "") -> str:
        with self.read() as con:
            row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def audit(self, actor: str, action: str, subject: str = "", detail: dict | None = None) -> None:
        with self.transaction() as con:
            con.execute(
                "INSERT INTO audit(actor,action,subject,detail_json,created_at) VALUES(?,?,?,?,?)",
                (actor, action, subject, json.dumps(detail or {}, ensure_ascii=False), iso()),
            )
