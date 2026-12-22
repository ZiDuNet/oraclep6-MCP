from __future__ import annotations

import hashlib
import io
import json
import re
import secrets
import struct
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .db import iso, now
from .security import entitlement_payload, hash_password, token, token_hash

SKILL_NAME = re.compile(r"^[a-z][a-z0-9-]{1,62}[a-z0-9]$")
LOGIN_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,63}|[^\s@]+@[^\s@]+\.[^\s@]+")
VERSION = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:[-.]?(dev|a|alpha|b|beta|rc)\.?(\d+))?$",
    re.IGNORECASE,
)


def installer_product_version(path) -> str:
    """Read ProductVersion from an Inno Setup EXE's version resource.

    Publish validation must compare the operator's version field with the bytes being distributed. This
    deliberately reads the PE resource without executing the uploaded file or adding a PE dependency.
    """
    raw = memoryview(path.read_bytes())
    if len(raw) < 64 or raw[:2] != b"MZ":
        raise ValueError("更新包不是有效的 Windows EXE")
    pe_offset = struct.unpack_from("<I", raw, 0x3C)[0]
    if pe_offset + 24 > len(raw) or raw[pe_offset:pe_offset + 4] != b"PE\0\0":
        raise ValueError("更新包不是有效的 Windows PE 文件")
    sections = struct.unpack_from("<H", raw, pe_offset + 6)[0]
    optional_size = struct.unpack_from("<H", raw, pe_offset + 20)[0]
    optional = pe_offset + 24
    magic = struct.unpack_from("<H", raw, optional)[0]
    if magic not in (0x10B, 0x20B):
        raise ValueError("更新包缺少有效的 PE 可选头")
    data_directories = optional + (96 if magic == 0x10B else 112)
    resource_rva, resource_size = struct.unpack_from("<II", raw, data_directories + 2 * 8)
    if not resource_rva or not resource_size:
        raise ValueError("更新包没有版本资源")
    section_table = optional + optional_size
    for index in range(sections):
        offset = section_table + index * 40
        virtual_size, virtual_address, raw_size, raw_offset = struct.unpack_from("<IIII", raw, offset + 8)
        if virtual_address <= resource_rva < virtual_address + max(virtual_size, raw_size):
            resource_base = resource_rva - virtual_address + raw_offset
            break
    else:
        raise ValueError("更新包版本资源不在任何 PE 节中")

    def directory(relative):
        # Resource directory entries are offsets from the resource root; the first one is zero.
        base = resource_base if relative == 0 else resource_base + relative
        if base + 16 > len(raw):
            raise ValueError("更新包版本资源已损坏")
        _characteristics, _timestamp, _major, _minor, named, ids = struct.unpack_from("<IIHHHH", raw, base + 8)
        return base, (named, ids)

    def entry(relative, wanted_id):
        base, (named, ids) = directory(relative)
        if relative and base + 16 + (named + ids) * 8 > len(raw):
            raise ValueError("更新包版本资源已损坏")
        for index in range(named + ids):
            name, target = struct.unpack_from("<II", raw, base + 16 + index * 8)
            if name & 0x80000000 == 0 and name == wanted_id:
                # Resource offsets are relative to the resource root; directories and data entries
                # both carry the high bit in their target field.
                return target & 0x7FFFFFFF
        raise ValueError("更新包缺少 ProductVersion 版本资源")

    language_entry = entry(entry(entry(0, 16), 1), 1033)
    data_entry = resource_base + language_entry
    data_rva = struct.unpack_from("<I", raw, data_entry)[0]
    for index in range(sections):
        offset = section_table + index * 40
        virtual_size, section_va, raw_size, section_raw = struct.unpack_from("<IIII", raw, offset + 8)
        if section_va <= data_rva < section_va + max(virtual_size, raw_size):
            data_offset = data_rva - section_va + section_raw
            break
    else:
        raise ValueError("更新包版本资源不在任何 PE 节中")
    data_length = struct.unpack_from("<I", raw, data_entry + 4)[0]
    data = raw[data_offset:data_offset + data_length].tobytes()
    if "VS_VERSION_INFO".encode("utf-16le") not in data[:64]:
        raise ValueError("更新包版本资源格式无效")
    marker = "ProductVersion".encode("utf-16le") + b"\0\0"
    start = data.find(marker)
    if start >= 0:
        pos = start + len(marker)
        while pos + 1 < len(data) and data[pos:pos + 2] == b"\0\0":
            pos += 2
        end = pos
        while end + 1 < len(data) and data[end:end + 2] != b"\0\0":
            end += 2
        value = data[pos:end].decode("utf-16le", errors="ignore").strip()
        if VERSION.fullmatch(value):
            return value
        raise ValueError(f"安装包 ProductVersion 无法识别：{value!r}")
    raise ValueError("安装包缺少 ProductVersion")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def subscription(con, user_id: int):
    """当前时刻生效中的订阅；完整生命周期规则见 ``app.subscriptions``。"""
    from .subscriptions import subscription as current_subscription

    return current_subscription(con, user_id)


def group_names(con, user_id: int) -> list[str]:
    return [
        r["name"]
        for r in con.execute(
            "SELECT g.name FROM groups g JOIN user_groups ug ON ug.group_id=g.id WHERE ug.user_id=? ORDER BY g.name",
            (user_id,),
        )
    ]


def create_user(con, email: str, password: str, name: str = "", role: str = "user") -> int:
    email = normalize_login(email)
    cur = con.execute(
        "INSERT INTO users(email,name,password_hash,role,created_at) VALUES(?,?,?,?,?)",
        (email, name.strip(), hash_password(password), role, iso()),
    )
    return cur.lastrowid


def normalize_login(email: str) -> str:
    email = email.strip().lower()
    if not LOGIN_NAME.fullmatch(email):
        raise ValueError("请输入有效邮箱或 3 至 64 位用户名，用户名以字母或数字开头，可含点、下划线和短横线")
    return email


def create_web_session(con, user_id: int, days: int = 7) -> str:
    raw = token()
    stamp = now()
    con.execute(
        "INSERT INTO sessions(user_id,token_hash,expires_at,created_at) VALUES(?,?,?,?)",
        (user_id, token_hash(raw), iso(stamp + timedelta(days=days)), iso(stamp)),
    )
    return raw


def web_user(con, raw: str | None):
    if not raw:
        return None
    return con.execute(
        """SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id
           WHERE s.token_hash=? AND s.device_id IS NULL AND s.revoked_at IS NULL
             AND s.expires_at>? AND u.active=1""",
        (token_hash(raw), iso()),
    ).fetchone()


def begin_device_authorization(con, device_uid: str, device_name: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,128}", device_uid):
        raise ValueError("invalid device_id")
    raw = token()
    user_code = "-".join((secrets.token_hex(2).upper(), secrets.token_hex(2).upper()))
    con.execute("DELETE FROM device_codes WHERE expires_at<?", (iso(),))
    con.execute(
        """INSERT INTO device_codes(device_code_hash,user_code,device_uid,device_name,expires_at,created_at)
           VALUES(?,?,?,?,?,?)""",
        (token_hash(raw), user_code, device_uid, device_name[:100], iso(now() + timedelta(minutes=10)), iso()),
    )
    return {"device_code": raw, "user_code": user_code, "expires_in": 600, "interval": 3}


def approve_device(con, user_code: str, user_id: int) -> bool:
    normalized = user_code.strip().upper().replace(" ", "")
    if re.fullmatch(r"[0-9A-F]{8}", normalized):
        normalized = normalized[:4] + "-" + normalized[4:]
    cur = con.execute(
        """UPDATE device_codes SET user_id=?,status='approved'
           WHERE user_code=? AND status='pending' AND expires_at>?""",
        (user_id, normalized, iso()),
    )
    return cur.rowcount == 1


def release_package(data_dir: Path, release) -> Path:
    """Return the stored installer for a release after verifying it stays inside data_dir and
    still matches the SHA-256 recorded when it was uploaded.

    Raises FileNotFoundError when the path escapes the data directory or the file is missing,
    and ValueError when the bytes no longer match the recorded hash.
    """
    root = data_dir.resolve()
    path = (root / release["storage_path"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise FileNotFoundError("更新文件缺失")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != release["sha256"]:
        raise ValueError("更新包哈希不匹配，已停止下载")
    return path


def issue_device_session(con, user_id: int, device_uid: str, device_name: str) -> dict:
    user = con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not user or not user["active"]:
        raise PermissionError("账号已停用，请联系管理员")
    sub = subscription(con, user_id)
    if not sub:
        raise PermissionError("当前账号没有有效订阅，请先购买或联系管理员开通")
    existing = con.execute(
        "SELECT * FROM devices WHERE user_id=? AND device_uid=?",
        (user_id, device_uid),
    ).fetchone()
    if not existing:
        count = con.execute(
            "SELECT COUNT(*) FROM devices WHERE user_id=? AND revoked_at IS NULL",
            (user_id,),
        ).fetchone()[0]
        if count >= sub["seats"]:
            raise PermissionError(f"当前套餐最多允许 {sub['seats']} 台设备，请先解绑旧设备")
        device_id = con.execute(
            "INSERT INTO devices(user_id,device_uid,name,last_seen_at) VALUES(?,?,?,?)",
            (user_id, device_uid, device_name[:100], iso()),
        ).lastrowid
    elif existing["revoked_at"]:
        count = con.execute(
            "SELECT COUNT(*) FROM devices WHERE user_id=? AND revoked_at IS NULL",
            (user_id,),
        ).fetchone()[0]
        if count >= sub["seats"]:
            raise PermissionError(f"当前套餐最多允许 {sub['seats']} 台设备，请先解绑旧设备")
        device_id = existing["id"]
        con.execute(
            "UPDATE devices SET revoked_at=NULL,last_seen_at=?,name=? WHERE id=?",
            (iso(), device_name[:100], device_id),
        )
    else:
        device_id = existing["id"]
        con.execute("UPDATE devices SET last_seen_at=?,name=? WHERE id=?", (iso(), device_name[:100], device_id))
    access, refresh = token(), token()
    stamp = now()
    session_id = con.execute(
        """INSERT INTO sessions(user_id,device_id,token_hash,refresh_hash,expires_at,refresh_expires_at,created_at)
           VALUES(?,?,?,?,?,?,?)""",
        (
            user_id,
            device_id,
            token_hash(access),
            token_hash(refresh),
            iso(stamp + timedelta(hours=1)),
            iso(stamp + timedelta(days=30)),
            iso(stamp),
        ),
    ).lastrowid
    device = con.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": 3600,
        "session_id": session_id,
        "entitlement_claims": entitlement_payload(user, device, sub, sub, group_names(con, user_id)),
        "expires_at": sub["expires_at"],
    }


def exchange_device_code(con, device_code: str, device_uid: str) -> dict | None:
    row = con.execute(
        """SELECT * FROM device_codes WHERE device_code_hash=? AND device_uid=?
           AND status='approved' AND expires_at>?""",
        (token_hash(device_code), device_uid, iso()),
    ).fetchone()
    if not row:
        return None
    result = issue_device_session(con, row["user_id"], device_uid, row["device_name"])
    con.execute("UPDATE device_codes SET status='consumed' WHERE id=? AND status='approved'", (row["id"],))
    return result


def bearer_session(con, raw: str | None):
    if not raw:
        return None
    return con.execute(
        """SELECT s.id AS session_id,s.device_id,s.user_id,u.email,u.active,
                  d.device_uid,d.name AS device_name,d.revoked_at AS device_revoked
           FROM sessions s JOIN users u ON u.id=s.user_id JOIN devices d ON d.id=s.device_id
           WHERE s.token_hash=? AND s.device_id IS NOT NULL AND s.revoked_at IS NULL
             AND s.expires_at>? AND u.active=1""",
        (token_hash(raw), iso()),
    ).fetchone()


def refresh_session(con, raw_refresh: str) -> dict:
    old = con.execute(
        "SELECT * FROM sessions WHERE refresh_hash=? AND device_id IS NOT NULL",
        (token_hash(raw_refresh),),
    ).fetchone()
    if not old or old["revoked_at"] or parse_time(old["refresh_expires_at"]) <= now():
        raise PermissionError("登录已失效，请重新登录")
    device = con.execute("SELECT device_uid,name,revoked_at FROM devices WHERE id=?", (old["device_id"],)).fetchone()
    if not device or device["revoked_at"]:
        raise PermissionError("设备已解绑，请重新登录")
    new = issue_device_session(con, old["user_id"], device["device_uid"], device["name"])
    con.execute("UPDATE sessions SET revoked_at=?,replaced_by=? WHERE id=?", (iso(), new["session_id"], old["id"]))
    return new


def revoke_reused_refresh(con, raw_refresh: str) -> bool:
    old = con.execute("SELECT * FROM sessions WHERE refresh_hash=?", (token_hash(raw_refresh),)).fetchone()
    if not old or not old["revoked_at"]:
        return False
    # Revoke every descendant of the reused token. An earlier web-session logout
    # or a device switch must not revoke an unrelated device on the same account.
    con.execute(
        """WITH RECURSIVE descendants(id) AS (
               SELECT replaced_by FROM sessions WHERE id=? AND replaced_by IS NOT NULL
               UNION ALL
               SELECT s.id FROM sessions s JOIN descendants d ON s.replaced_by=d.id
           )
           UPDATE sessions SET revoked_at=? WHERE id IN (SELECT id FROM descendants)""",
        (old["id"], iso()),
    )
    return True


def catalog(con, user_id: int | None, app_version: str | None = None) -> list[dict]:
    latest = "(SELECT MAX(s2.version) FROM skills s2 WHERE s2.name=s.name AND s2.published_at IS NOT NULL)"
    clauses = ["s.published_at IS NOT NULL", "s.visibility='public'", f"s.version={latest}"]
    params: list = []
    if user_id:
        clauses = [
            "s.published_at IS NOT NULL",
            """(
            s.visibility='public' OR (s.visibility='groups' AND EXISTS(
                SELECT 1 FROM skill_groups sg JOIN user_groups ug ON ug.group_id=sg.group_id
                WHERE sg.skill_id=s.id AND ug.user_id=?))
        )""",
            f"s.version={latest}",
        ]
        params.append(user_id)
    rows = con.execute(
        f"""SELECT s.* FROM skills s WHERE {" AND ".join(clauses)}
            ORDER BY s.featured DESC,s.category,s.name""",
        params,
    ).fetchall()
    return [
        dict(row, featured=bool(row["featured"]), has_update_access=True)
        for row in rows
        if not app_version or compatible(app_version, row["min_app_version"], row["max_app_version"])
    ]


def version_tuple(value: str) -> tuple[int, int, int, int, int]:
    match = VERSION.fullmatch(str(value or "").strip())
    if not match:
        raise ValueError("版本格式应为 x.y.z，可附带 -rc.1 等预发布后缀")
    rank = {"dev": 0, "a": 1, "alpha": 1, "b": 2, "beta": 2, "rc": 3}.get(
        (match.group(4) or "").lower(), 4
    )
    return int(match.group(1)), int(match.group(2)), int(match.group(3)), rank, int(match.group(5) or 0)


def compatible(current: str, minimum: str, maximum: str | None) -> bool:
    try:
        return version_tuple(current) >= version_tuple(minimum) and (
            not maximum or version_tuple(current) <= version_tuple(maximum)
        )
    except ValueError:
        return False


def parse_skill(raw: bytes, filename: str) -> dict:
    if len(raw) > 1024 * 1024:
        raise ValueError("技能包不能超过 1 MB")
    if filename.lower().endswith(".json"):
        item = json.loads(raw.decode("utf-8-sig"))
    else:
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile as exc:
            raise ValueError("请上传 p6mcp.json 或技能 ZIP 包") from exc
        infos = [x for x in archive.infolist() if not x.is_dir()]
        if len(infos) > 20 or sum(x.file_size for x in infos) > 1024 * 1024:
            raise ValueError("技能包中的文件过多或过大")
        texts = {}
        for info in infos:
            parts = info.filename.split("/")
            if info.filename.startswith(("/", "\\")) or "\\" in info.filename or ".." in parts or ":" in info.filename:
                raise ValueError("技能包包含不安全路径")
            if info.filename.split("/")[-1] in (".DS_Store", "Thumbs.db") or "__MACOSX" in parts:
                continue
            relative = "/".join(parts[1:]) if len(parts) > 1 else parts[0]
            if not relative:
                continue
            try:
                texts[relative] = archive.read(info).decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError("技能包只允许 UTF-8 文本文件") from exc
        if "p6mcp.json" in texts:
            item = json.loads(texts["p6mcp.json"])
        elif "SKILL.md" in texts:
            source = texts.pop("SKILL.md")
            match = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", source, re.S)
            front, body = (match.group(1), match.group(2)) if match else ("", source)
            fields = dict(re.findall(r"^(name|description|title):\s*[\"']?([^\n\"']+)", front, re.M))
            name = fields.get("name", "").removeprefix("p6-")
            item = {
                "name": name,
                "title": fields.get("title", name),
                "description": fields.get("description", ""),
                "args": [],
                "template": body.strip(),
                "files": [{"path": path, "text": text} for path, text in texts.items()],
            }
        else:
            raise ValueError("技能 ZIP 中需要一个 p6mcp.json 或 SKILL.md")
    validate_skill(item)
    return item


def validate_skill(item: dict) -> None:
    if not isinstance(item, dict) or not SKILL_NAME.fullmatch(str(item.get("name", ""))):
        raise ValueError("技能名称应为小写字母开头的 kebab-case 名称")
    if not str(item.get("description", "")).strip() or not str(item.get("template", "")).strip():
        raise ValueError("技能必须包含描述和提示词模板")
    if len(str(item["description"])) > 1000:
        raise ValueError("技能对外简介不能超过 1000 个字符")
    if not isinstance(item.get("args", []), list) or not isinstance(item.get("files", []), list):
        raise ValueError("技能 args/files 格式错误")
    blocked_suffixes = (
        ".py", ".pyc", ".exe", ".dll", ".com", ".msi", ".bat", ".cmd", ".ps1", ".psm1",
        ".vbs", ".vbe", ".wsf", ".wsh", ".hta", ".cpl", ".scr", ".pif", ".lnk", ".jar",
        ".js", ".jse", ".reg", ".sh",
    )
    for file in item.get("files", []):
        path = str(file.get("path", ""))
        if (
            not re.fullmatch(r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*", path)
            or path.lower().endswith(blocked_suffixes)
        ):
            raise ValueError(f"不允许的技能附件: {path}")
        if not isinstance(file.get("text"), str):
            raise ValueError("技能附件必须为文本")
    for name in item.get("tools", []):
        if not re.fullmatch(r"p6_[a-z0-9_]+", str(name)):
            raise ValueError(f"工具名称无效: {name}")
