from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .db import iso
from .services import validate_skill


def seed_skills(con) -> None:
    """Add missing names, leaving all administrator-managed versions and permissions intact."""
    folder = Path(__file__).resolve().parents[1] / "seed_skills"
    if not folder.is_dir():
        return
    metadata = json.loads((folder / 'catalog.zh.json').read_text(encoding='utf-8'))
    existing = {row[0] for row in con.execute('SELECT DISTINCT name FROM skills')}
    for path in sorted(folder.glob("*.json")):
        if path.name == 'catalog.zh.json' or path.stem in existing:
            continue
        item = json.loads(path.read_text(encoding="utf-8"))
        validate_skill(item)
        if item['name'] != path.stem:
            raise ValueError(f'技能名称与文件名不一致 {path.name}')
        category, title, description = metadata.get(item['name'], ('精选', item['title'], item['description']))
        content = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        con.execute(
            """INSERT INTO skills(name,version,title,description,author,category,content_json,sha256,
               min_app_version,max_app_version,visibility,featured,published_at,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                item["name"],
                int(item.get("version", 1)),
                title,
                description,
                item.get('author') or "PrimaPilot",
                category,
                content,
                hashlib.sha256(content.encode()).hexdigest(),
                item.get("min_app_version", "4.4.1"),
                item.get("max_app_version"),
                "public",
                int(category == '精选' or item['name'] == 'plan-cn'),
                iso(),
                iso(),
            ),
        )
