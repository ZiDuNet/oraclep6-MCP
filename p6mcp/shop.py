"""Skill shop: P6 skills shared through GitHub, with updates.py the only network calls PrimaPilot makes.

- The catalog is the public repository nizarhamza/p6-mcp-shop. 4.0 reads its own catalog there (plan D12): v4/index.json
  and one folder per skill (v4/skills/<name>/p6mcp.json = the whole skill, plus SKILL.md and its reference files to
  browse); the root index.json and skills/ stay the 3.x catalog. An entry may carry max_app_version: an app newer
  than that never lists it (fetch_index), never installs it (check_shared). Reads are
  anonymous, from raw.githubusercontent.com (no API rate limit), only when the Shop page or a shop tool asks.
- Sharing opens the GitHub issue form in the browser and puts the skill on the clipboard (share_url): no
  token in the app, GitHub asks the user to sign in, the user pastes the skill. The maintainer approves it
  with a label and the catalog's GitHub Action checks it with check_shared (this module, stdlib only,
  imported by the workflow) and publishes it.
- Without a GitHub account: export_zip / import_file (the zip is also Claude Desktop's skill upload file).
- The core set (index entries flagged core, p6mcp.core_skills) is installed like any other skill.
- Catalogs written for PrimaPilot 1.8.2 also list its built-in skills (flag builtin): since 1.9 there is none, so
  such an entry reads as needing a newer PrimaPilot and is never fetched or installed.
No Qt here: the Shop and Skills pages and the p6_shop_* tools drive it; the tests fake the network (opener).
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import urllib.parse
import urllib.request
import zipfile
from typing import Optional

from p6mcp import __version__, policy, skills
from p6mcp.messages import _join, _t

REPO = "nizarhamza/p6-mcp-shop"
REPO_URL = f"https://github.com/{REPO}"

def catalog_url() -> str:
    """The address the shop tools report: the account service when one is configured, else GitHub."""
    from p6mcp import commercial

    return commercial.url() + "/skills" if commercial.url() else REPO_URL
RAW_PREFIX = f"https://raw.githubusercontent.com/{REPO}/main/"  # every read is under this prefix
INDEX = "v4/index.json"  # the 4.0 catalog (3.x apps read the root index.json)
SKILLS = "v4/skills"  # its skill folders
ISSUE_TEMPLATE = "share-skill.yml"
LICENSE = "Apache-2.0"
TIMEOUT = 8
MAX_BYTES = 256 * 1024  # one catalog file
SCHEMA = 1
KIND = "p6mcp-skill"
META = "p6mcp.json"
MAX_ZIP_ENTRIES = 20
MAX_ZIP_BYTES = 1024 * 1024
# shop status of a catalog skill on this PC
AVAILABLE, INSTALLED, UPDATE, CONFLICT, NEWER_APP = "available", "installed", "update", "conflict", "newer_app"
BUILTIN = "builtin"  # status of a built-in skill of this PrimaPilot listed by the catalog (none since 1.9)


def _version(v: str) -> tuple:
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", str(v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def needs_newer_app(item: dict) -> bool:
    return _version(item.get("min_app_version") or "0.0.0") > _version(__version__)


def made_for_older_app(item: dict) -> bool:
    """An entry whose max_app_version is lower than this app: it uses tools or arguments this app removed."""
    top = item.get("max_app_version")
    return bool(top) and _version(top) < _version(__version__)


# ----------------------------------------------------------------- shared form of a skill

def _writes(tools: list[str]) -> bool:
    return any(t in policy.TOOL_KIND and policy.is_write(t) for t in tools)


def meta(item: dict, **extra) -> dict:
    """p6mcp.json of a skill (export, issue, catalog): the shared fields plus what it needs."""
    tools = skills.item_tools(item)
    out = {"schema": SCHEMA, "kind": KIND, **skills.shared_item(item), "tools": tools, "writes": _writes(tools),
           "min_app_version": item.get("min_app_version") or __version__}
    if item.get("max_app_version"):
        out["max_app_version"] = item["max_app_version"]
    out.update(extra)
    return out


def check_shared(item) -> list[str]:
    """Errors of a shared skill (p6mcp.json of the catalog, an issue or a file): the strict rules of
    skills.check_skill, its kind and schema, and the app version it needs. The catalog's workflow calls it."""
    if not isinstance(item, dict):
        return [_t("a skill must be a JSON object")]
    errs = []
    if item.get("kind", KIND) != KIND or item.get("schema", SCHEMA) != SCHEMA:
        errs.append(_t("not a PrimaPilot skill (kind {kind!r}, schema {schema})", kind=KIND, schema=SCHEMA))
    if needs_newer_app(item):
        errs.append(_t("this skill needs PrimaPilot {needed} or later (this is {version})",
                       needed=item["min_app_version"], version=__version__))
    if made_for_older_app(item):
        errs.append(_t("this skill is made for PrimaPilot up to {top} (this is {version})",
                       top=item["max_app_version"], version=__version__))
    return errs + skills.check_skill(skills.shared_item(item), strict=True)


def to_stored(item: dict, source: Optional[dict] = None) -> dict:
    """The custom_skills entry of a shared skill."""
    out = dict(skills.shared_item(item), enabled=True)
    if source:
        out["source"] = source
    return out


# ----------------------------------------------------------------- sharing

def issue_json(item: dict) -> str:
    return json.dumps(meta(item), indent=2, ensure_ascii=False)


def share_url(item: dict) -> tuple[str, str]:
    """(URL of the share issue form, the skill JSON for the clipboard). The URL never carries the skill:
    GitHub's sign-in (with Google in particular) fails on a long return URL, so the user pastes it."""
    errs = check_shared(meta(item))
    if errs:
        raise ValueError("; ".join(errs))
    url = f"{REPO_URL}/issues/new?" + urllib.parse.urlencode(
        {"template": ISSUE_TEMPLATE, "title": f"Share: {item['name']}"})
    return url, issue_json(item)


# ----------------------------------------------------------------- catalog reads

def _cloud_api(path: str, opener, token: str) -> bytes:
    """Read one cloud catalog response; refresh a rejected access token once."""
    req = urllib.request.Request(path, headers={"User-Agent": f"p6mcp/{__version__}",
                                                 "Authorization": f"Bearer {token}"})
    with opener(req, timeout=TIMEOUT) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(_t("{path} of the catalog is larger than {kb} KB", path=path, kb=MAX_BYTES // 1024))
    return data


def _cloud_get(path: str, opener) -> bytes:
    """Read a skill or catalog from the commercial service's versioned API.

    The service requires a short-lived access token and restricts each catalog to the
    authenticated account. Its public skill endpoint signs name/version/content hash;
    fetch_skill verifies that signature against the key pinned by the commercial build.
    """
    from p6mcp import commercial
    cloud = commercial.url().rstrip("/")
    if not cloud or not path.startswith("/api/v1/skills"):
        raise ValueError(_t("refusing to read {path!r}: not a file of the catalog {repo}", path=path, repo=REPO))
    state = commercial.status()
    if not state.get("valid") or not state.get("claims"):
        raise ValueError("请先登录云服务中心并验证订阅，再读取技能商店")
    token = commercial.access_token()
    try:
        return _cloud_api(cloud + path, opener, token)
    except urllib.error.HTTPError as error:
        if error.code != 401:
            raise
        commercial.invalidate_access()
        return _cloud_api(cloud + path, opener, commercial.access_token())


def _get(path: str, opener) -> bytes:
    from p6mcp import commercial
    cloud = commercial.url()
    if cloud:
        if path == INDEX:
            return _cloud_get("/api/v1/skills?app_version=" + urllib.parse.quote(__version__), opener)
        prefix = SKILLS + "/"
        if path.startswith(prefix) and path.endswith("/" + META):
            name = path[len(prefix):-len("/" + META)]
            if not skills.NAME_RE.match(name):
                raise ValueError(_t("bad skill name {name!r} in the catalog", name=name))
            return _cloud_get("/api/v1/skills/" + urllib.parse.quote(name, safe=""), opener)
        raise ValueError(_t("refusing to read {path!r}: not a file of the catalog {repo}", path=path, repo=REPO))
    url = RAW_PREFIX + path
    if not url.startswith(RAW_PREFIX) or ".." in path or "\\" in path:
        raise ValueError(_t("refusing to read {path!r}: not a file of the catalog {repo}", path=path, repo=REPO))
    headers = {"User-Agent": f"p6mcp/{__version__}"}
    req = urllib.request.Request(url, headers=headers)
    with opener(req, timeout=TIMEOUT) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(_t("{path} of the catalog is larger than {kb} KB", path=path, kb=MAX_BYTES // 1024))
    return data

def fetch_index(opener=urllib.request.urlopen) -> dict:
    """{skills: [catalog entries], error}. Never raises (offline, catalog missing...)."""
    from p6mcp import commercial
    out = {"skills": [], "error": None, "url": commercial.url() + "/skills" if commercial.url() else REPO_URL}
    try:
        data = json.loads(_get(INDEX, opener).decode("utf-8"))
        rows = data.get("skills") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError(_t("index.json has no skills list"))
        out["skills"] = sorted((e for e in rows if isinstance(e, dict) and isinstance(e.get("name"), str)
                                and skills.NAME_RE.match(e["name"]) and not made_for_older_app(e)),
                               key=lambda e: e["name"])
    except Exception as e:  # offline, 404, malformed file...
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def fetch_skill(entry: dict, opener=urllib.request.urlopen) -> dict:
    """The catalog's p6mcp.json of an index entry, checked against the index's sha256 (the raw cache can
    lag the index by a few minutes: one new read of the index on a mismatch) and check_shared."""
    name = entry["name"]
    if not skills.NAME_RE.match(name):
        raise ValueError(_t("bad skill name {name!r} in the catalog", name=name))
    if entry.get("builtin"):
        raise ValueError(_t("{name} is a built-in skill of PrimaPilot: it is never installed from the shop",
                            name=name))
    path = f"{SKILLS}/{name}/{META}"
    from p6mcp import commercial
    cloud = bool(commercial.url())
    data = _get(path, opener)
    payload = json.loads(data.decode("utf-8")) if cloud else None
    if cloud:
        # The cloud response includes a server signature beside the skill content.
        # Verify the signed name/version/content hash before accepting any skill data.
        if not isinstance(payload, dict):
            raise ValueError(_t("The cloud catalog returned an invalid skill"))
        signature = payload.pop("signature", None)
        if not isinstance(signature, dict):
            raise ValueError(_t("The cloud catalog did not sign this skill; installation was refused"))
        claims = commercial.verify_envelope(signature, expected_device=False)
        if (claims.get("name") != name or claims.get("version") != entry.get("version")
                or claims.get("sha256") != entry.get("sha256")):
            raise ValueError(_t("The skill signature does not match the shop catalog; installation was refused"))
        data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    actual_sha = hashlib.sha256(data).hexdigest()
    if payload is None and actual_sha != entry.get("sha256"):
        fresh = next((e for e in fetch_index(opener)["skills"] if e["name"] == name), None)
        if not fresh or actual_sha != fresh.get("sha256"):
            raise ValueError(_t("{path} does not match the catalog index (it may be updating: try again in a few "
                                "minutes)", path=path))
        entry = fresh
    if payload is not None:
        item = payload
    else:
        try:
            item = json.loads(data.decode("utf-8"))
        except ValueError as e:
            raise ValueError(_t("{path} is not valid JSON: {error}", path=path, error=e)) from e
    errs = check_shared(item)
    if errs:
        raise ValueError(_t("{name} from the shop: {errors}", name=name, errors=_join("; ", errs)))
    if item.get("name") != name:
        raise ValueError(_t("{path} holds the skill {name!r}", path=path, name=item.get("name")))
    item["sha256"] = entry.get("sha256")
    if payload is not None:
        item["content_sha256"] = actual_sha
    return item


def search(rows: list[dict], query: str = "") -> list[dict]:
    """Catalog entries whose name, title, description or author contain every word of query."""
    words = (query or "").lower().split()

    def text(e):
        return " ".join(str(e.get(k) or "") for k in ("name", "title", "description", "author")).lower()
    return [e for e in rows if all(w in text(e) for w in words)]


# ----------------------------------------------------------------- install on this PC

def matches_bundle(source: dict, entry: dict) -> bool:
    """A bundled file and the service's compact JSON can represent the same signed-off release."""
    from p6mcp import core_skills, local_skills
    bundle = local_skills if source.get("bundle") == local_skills.SOURCE else core_skills
    item = bundle.bundled(entry["name"])
    if not item or not source.get("sha256") or item.pop("sha256") != source["sha256"]:
        return False
    payload = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest() == entry.get("sha256")


def status(data: dict, entry: dict) -> str:
    """available, installed (same version), update (a newer version; also for a skill edited here, which the
    automatic update leaves alone: skills.edited), conflict (the name is one of the user's own skills) or
    newer_app (needs a newer PrimaPilot; also the built-in entries of a 1.8.2 catalog)."""
    if entry.get("builtin"):
        return BUILTIN if entry["name"] in skills.BY_NAME else NEWER_APP
    mine = installed_as(data, entry["name"])
    if mine is not None:
        source = mine["source"]
        if source.get("sha256") == entry.get("sha256") or matches_bundle(source, entry):
            return INSTALLED
    if needs_newer_app(entry):
        return NEWER_APP
    if mine is not None:
        return UPDATE
    if any(c.get("name") == entry["name"] for c in data.get("custom_skills") or []):
        return CONFLICT
    return AVAILABLE


def installed_as(data: dict, shop_name: str) -> Optional[dict]:
    """Match a shop install, including aliases, before a local extension published in the same catalog."""
    extension = None
    for skill in data.get("custom_skills") or []:
        source = skill.get("source") or {}
        if source.get("shop") == shop_name:
            return skill
        if source.get("bundle") == "local" and source.get("name") == shop_name:
            extension = skill
    return extension


def install(data: dict, item: dict, as_name: Optional[str] = None) -> dict:
    """data with the shop skill item (a fetch_skill result) added, or updated when it is installed already
    (under whatever name). A name held by another skill is refused unless as_name gives a free one. The
    stored item keeps source {shop, version, sha256} so the Shop page sees updates, and content_sha (of the
    content as stored) so an edit made here is seen (skills.edited)."""
    from p6mcp import settings_logic
    if item.get("builtin"):
        raise ValueError(_t("{name} is a built-in skill of PrimaPilot 1.8: it is not installed from the shop",
                            name=item["name"]))
    old = installed_as(data, item["name"]) if as_name is None else None
    name = as_name or (old["name"] if old else item["name"])
    if old is None and any(c.get("name") == name for c in data.get("custom_skills") or []):
        raise ValueError(_t("You already have a skill named {name!r}: install this one under another name", name=name))
    stored = to_stored(dict(item, name=name))
    if old is not None:
        stored["enabled"] = bool(old.get("enabled", True))
    data = settings_logic.put_skill(data, stored, old_name=name if old is not None else None)
    new = next(c for c in data["custom_skills"] if c["name"] == name)
    new["source"] = {"shop": item["name"], "version": int(item.get("version") or 1), "sha256": item.get("sha256"),
                     "content_sha": skills.content_sha(new)}
    if item["name"] in data.get("removed_local_skills", []):
        data["removed_local_skills"].remove(item["name"])
    return data


# ----------------------------------------------------------------- files (no GitHub account needed)

def export_bytes(item: dict) -> bytes:
    """Zip of p6-<name>/: SKILL.md, the reference files and p6mcp.json (import_file reads it back; the
    same zip is a skill Claude Desktop can upload)."""
    skill = skills.from_config(dict(skills.shared_item(item), enabled=True))
    folder = skills.folder_name(skill)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, text in skills.skill_files(skill).items():
            z.writestr(f"{folder}/{rel}", text)
        by = f"PrimaPilot {__version__}"
        z.writestr(f"{folder}/{META}", json.dumps(meta(item, exported_by=by), indent=2, ensure_ascii=False) + "\n")
    return buf.getvalue()


def export_zip(item: dict, path: str) -> str:
    with open(path, "wb") as fh:
        fh.write(export_bytes(item))
    return path


def _frontmatter(text: str) -> tuple[dict, str]:
    """Simple SKILL.md frontmatter (one-line key: value, quoted or not) and the body."""
    m = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", text, re.S)
    if not m:
        return {}, text
    head = {}
    for line in m.group(1).splitlines():
        k, sep, v = line.partition(":")
        if not sep or line[:1].isspace():
            continue
        v = v.strip()
        if v.startswith('"'):
            try:
                v = json.loads(v)
            except ValueError:
                v = v.strip('"')
        elif v.startswith("'") and v.endswith("'"):
            v = v[1:-1].replace("''", "'")
        head[k.strip()] = v
    return head, m.group(2)


def _from_plain(md: str, refs: dict[str, str]) -> dict:
    """A skill of the user's from a plain SKILL.md (no p6mcp.json): name, description and body; no arguments."""
    head, body = _frontmatter(md)
    name = str(head.get("name") or "").strip()
    if name.startswith(skills.PREFIX):
        name = name[len(skills.PREFIX):]
    body = re.sub(r"\A(<!--.*?-->\s*)+", "", body.strip(), flags=re.S)  # PrimaPilot's own markers
    return {"name": name, "title": name.replace("-", " ").capitalize(), "description": head.get("description") or "",
            "args": [], "template": body.strip(), "files": [{"path": p, "text": t} for p, t in sorted(refs.items())]}


def import_bytes(raw: bytes, file_name: str = "skill.zip") -> dict:
    """The skill (custom_skills shape, no source) in a skill file: a zip with p6mcp.json (PrimaPilot export),
    else a zip of any skill folder with SKILL.md and text reference files, or a p6mcp.json alone. Scripts
    and other files are refused. Raises ValueError with every problem."""
    if file_name.lower().endswith(".json"):
        try:
            item = json.loads(raw.decode("utf-8-sig"))
        except ValueError as e:
            raise ValueError(_t("{file_name} is not valid JSON: {error}", file_name=file_name, error=e)) from e
        errs = check_shared(item)
        if errs:
            raise ValueError("; ".join(errs))
        return to_stored(item)
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as e:
        raise ValueError(_t("{file_name} is not a zip file", file_name=file_name)) from e
    infos = [i for i in z.infolist() if not i.is_dir()]
    if len(infos) > MAX_ZIP_ENTRIES or sum(i.file_size for i in infos) > MAX_ZIP_BYTES:
        raise ValueError(_t("{file_name} holds too many or too large files for a skill", file_name=file_name))
    names = [i.filename for i in infos]
    for n in names:
        if n.startswith(("/", "\\")) or "\\" in n or ":" in n or ".." in n.split("/"):
            raise ValueError(_t("{file_name}: unsafe path {path!r}", file_name=file_name, path=n))
    tops = {n.split("/")[0] for n in names if "/" in n}
    root = tops.pop() + "/" if len(tops) == 1 and all("/" in n for n in names) else ""
    rel = {n[len(root):]: n for n in names}
    texts = {}
    for r, n in rel.items():
        if r.startswith("__MACOSX/") or r.split("/")[-1] in (".DS_Store", "Thumbs.db"):
            continue
        try:
            texts[r] = z.read(n).decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise ValueError(_t("{file_name}: {file} is not UTF-8 text (scripts and binary files are not imported)",
                                file_name=file_name, file=r)) from e
    if META in texts:
        item = json.loads(texts[META])
        errs = check_shared(item)
        if errs:
            raise ValueError("; ".join(errs))
        return to_stored(item)
    md = next((r for r in texts if r.lower() == "skill.md"), None)
    if md is None:
        raise ValueError(_t("{file_name} has no SKILL.md or {meta}", file_name=file_name, meta=META))
    refs = {r: t for r, t in texts.items() if r != md}
    bad = [r for r in refs if skills.file_problem(r)]
    if bad:
        raise ValueError(_t("{file_name}: only text reference files (.md, .txt, .csv, .json) are imported, not {bad}",
                            file_name=file_name, bad=", ".join(bad)))
    item = _from_plain(texts[md], refs)
    errs = skills.check_skill(item, strict=True)
    if errs:
        raise ValueError("; ".join(errs))
    return dict(item, enabled=True)


def import_file(path: str) -> dict:
    import os
    if os.path.getsize(path) > MAX_ZIP_BYTES:
        raise ValueError(_t("{path} is too large for a skill file", path=os.path.basename(path)))
    with open(path, "rb") as fh:
        return import_bytes(fh.read(), os.path.basename(path))
