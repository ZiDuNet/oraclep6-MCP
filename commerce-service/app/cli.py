from __future__ import annotations

import argparse
import getpass
import json

from .main import db, init, settings
from .security import verify_signed_envelope
from .services import create_user, parse_skill


def main() -> None:
    parser = argparse.ArgumentParser(prog="PrimaPilot-commerce", description="PrimaPilot 商业服务中心")
    parser.add_argument("command", choices=["serve", "init", "create-admin", "import-skill", "verify"])
    parser.add_argument("path", nargs="?")
    args = parser.parse_args()
    init()
    if args.command == "serve":
        from .main import run

        run()
    elif args.command == "init":
        print(f"初始化完成：{settings.data_dir}")
        print(f"管理后台：{settings.public_url}/admin")
    elif args.command == "create-admin":
        email = input("管理员用户名或邮箱：").strip()
        password = getpass.getpass("密码（至少 10 位）：")
        with db.transaction() as con:
            uid = create_user(con, email, password, "管理员", "admin")
        print(f"已创建管理员 ID {uid}")
    elif args.command == "import-skill":
        if not args.path:
            parser.error("import-skill 需要技能文件路径")
        from .web_admin import save_skill

        with open(args.path, "rb") as source:
            item = parse_skill(source.read(), args.path)
        with db.transaction(immediate=True) as con:
            save_skill(
                con,
                item=item,
                title=item.get("title", item["name"]),
                description=item["description"],
                author=item.get("author", "PrimaPilot"),
                category="精选",
                visibility="public",
                featured=True,
                group_ids=[],
                min_app=item.get("min_app_version", "4.4.1"),
                max_app=item.get("max_app_version"),
                publish=True,
            )
        print(f"已导入 {item['name']}")
    elif args.command == "verify":
        if not args.path:
            parser.error("verify 需要签名凭证 JSON 文件路径")
        envelope = json.loads(open(args.path, encoding="utf-8").read())
        from .main import signer

        print(json.dumps(verify_signed_envelope(envelope, signer.public_pem()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
