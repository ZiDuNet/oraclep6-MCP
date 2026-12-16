"""Validate and package the distribution-owned local extension skills.

    python tools/bundle_local_skills.py
    python tools/bundle_local_skills.py --export path/to/review/skills

The index contains the exact JSON byte digests used by p6mcp.local_skills at startup. Run this
after editing a local skill so the index, install bundle and review ZIPs cannot diverge.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from p6mcp import local_skills, shop  # noqa: E402


def build(export: str | None = None) -> dict:
    rows, raw_items = [], {}
    for name in sorted(f[:-5] for f in os.listdir(local_skills.BUNDLE_DIR)
                       if f.endswith(".json") and f != local_skills.INDEX):
        path = os.path.join(local_skills.BUNDLE_DIR, name + ".json")
        with open(path, "rb") as fh:
            raw = fh.read()
        item = json.loads(raw.decode("utf-8"))
        errors = shop.check_shared(item)
        if item.get("name") != name or errors:
            raise ValueError(f"{name}: " + "; ".join(errors or ["name does not match the file name"]))
        rows.append({"name": name, "version": int(item.get("version") or 1),
                     "sha256": hashlib.sha256(raw).hexdigest()})
        raw_items[name] = item
    head = {"schema": 1, "origin": "P6-MCP-CN local extensions", "skills": rows}
    index = os.path.join(local_skills.BUNDLE_DIR, local_skills.INDEX)
    with open(index, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(head, ensure_ascii=False, indent=2) + "\n")
    local_skills._bundle.cache_clear()
    if local_skills.names() != [row["name"] for row in rows]:
        raise ValueError("the written local skill index could not be read back")
    if export:
        os.makedirs(export, exist_ok=True)
        for name, item in raw_items.items():
            shop.export_zip(item, os.path.join(export, f"p6-{name}.zip"))
    return head


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--export", help="also write one importable ZIP per local extension skill")
    args = parser.parse_args()
    head = build(args.export)
    print(f"Validated {len(head['skills'])} local extension skills.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
