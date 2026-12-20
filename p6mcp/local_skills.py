"""Local extension skills shipped with this distribution.

These skills are installed through the same custom_skills channel as shop and user skills. They
do not pretend to be entries of the upstream catalog, and an edited extension is never replaced
during application startup. The Restore core skills action also restores this local set.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
from typing import Optional

from p6mcp import settings_logic, shop, skills

BUNDLE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "local_skills")
INDEX = "local.json"
SOURCE = "local"


@functools.lru_cache(maxsize=1)
def _bundle() -> tuple:
    with open(os.path.join(BUNDLE_DIR, INDEX), encoding="utf-8") as fh:
        rows = json.load(fh)["skills"]
    out = []
    for row in rows:
        with open(os.path.join(BUNDLE_DIR, row["name"] + ".json"), encoding="utf-8") as fh:
            item = json.load(fh)
        if item["name"] != row["name"] or shop.check_shared(item):
            raise ValueError(f"Invalid bundled local skill: {row['name']}")
        with open(os.path.join(BUNDLE_DIR, row["name"] + ".json"), "rb") as fh:
            if hashlib.sha256(fh.read()).hexdigest() != row["sha256"]:
                raise ValueError(f"Bundled local skill digest mismatch: {row['name']}")
        item["sha256"] = row["sha256"]
        out.append(item)
    return tuple(out)


def items() -> list[dict]:
    return [dict(item) for item in _bundle()]


def names() -> list[str]:
    return [item["name"] for item in _bundle()]


def bundled(name: str) -> Optional[dict]:
    return next((dict(item) for item in _bundle() if item["name"] == name), None)


def stored(item: dict) -> dict:
    out = shop.to_stored(item)
    out["source"] = {"bundle": SOURCE, "name": item["name"], "version": int(item.get("version") or 1),
                     "sha256": item["sha256"]}
    out["source"]["content_sha"] = skills.content_sha(out)
    return out


def install(data: dict, restore: bool = False) -> tuple[dict, dict]:
    """Add missing local skills. restore=True also replaces edited or outdated local copies.

    User skills keep precedence on a name conflict. Enabled state and local edits survive the
    ordinary startup sync. The report is deliberately separate from the upstream shop report.
    """
    rep = {"installed": [], "updated": [], "kept": [], "edited": [], "conflicts": [], "failed": []}
    if restore and data.get("removed_local_skills"):
        data = dict(data, removed_local_skills=[])
    for item in items():
        name = item["name"]
        if name in data.get("removed_local_skills", []):
            continue
        rows = data.get("custom_skills") or []
        old = next((c for c in rows
                    if (c.get("source") or {}).get("bundle") == SOURCE
                    and (c.get("source") or {}).get("name") == name), None)
        if old is None and any(c.get("name") == name for c in rows):
            rep["conflicts"].append(name)
            continue
        if old is not None and not restore:
            if skills.edited(old):
                rep["edited"].append(old["name"])
                continue
            if (old.get("source") or {}).get("sha256") == item["sha256"]:
                rep["kept"].append(old["name"])
                continue
        elif old is not None and not skills.edited(old) \
                and (old.get("source") or {}).get("sha256") == item["sha256"]:
            rep["kept"].append(old["name"])
            continue
        new = stored(item)
        if old is not None:
            new["enabled"] = bool(old.get("enabled", True))
        try:
            data = settings_logic.put_skill(data, new, old_name=old["name"] if old is not None else None)
        except ValueError as e:
            rep["failed"].append({"name": name, "error": str(e)})
            continue
        rep["updated" if old is not None else "installed"].append(new["name"])
    return data, rep

