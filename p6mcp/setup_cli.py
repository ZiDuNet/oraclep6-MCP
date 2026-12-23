"""Commands the installer runs (plain ASCII output, exit code 0 on success):

    p6mcp-server setup detected-clients       ids of the MCP clients installed on this PC, one per line
    p6mcp-server setup startup on|off [--minimized|--normal]
                                              run at Windows startup, in config.json and the registry
    p6mcp-server setup alias                   create C:\\P6MCP (junction to an install folder whose path has a
                                               space; a broken junction of an earlier install is replaced)
    p6mcp-server setup migrate                 after setup copied the files into the space-free folder: point
                                               C:\\P6MCP at it, repair the client entries and the startup value
                                               that name the old "Programs\\P6 MCP" folder, remove that folder
    p6mcp-server setup unalias                 uninstall: remove C:\\P6MCP when it links to this installation
"""

from __future__ import annotations

import argparse
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="p6mcp-server setup")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("detected-clients")
    sub.add_parser("alias")
    sub.add_parser("migrate")
    sub.add_parser("unalias")
    st = sub.add_parser("startup")
    st.add_argument("state", choices=("on", "off"))
    st.add_argument("--normal", action="store_true", help="open the window instead of starting in the tray")
    a = ap.parse_args(argv)

    if a.cmd == "detected-clients":
        from p6mcp import clients
        for s in clients.scan():
            if s.state != clients.NOT_INSTALLED:
                print(s.client)
        return 0

    if a.cmd == "alias":
        from p6mcp import relocate
        state = relocate.ensure_install_alias()
        print(state if state in ("created", "kept", "replaced") else "")
        return 0

    if a.cmd == "migrate":
        from p6mcp import relocate
        report = relocate.migrate()
        print(f"alias: {report['alias']}")
        for item in report["repaired"]:
            print(f"client {item['client']}: {'updated' if item.get('changed') else 'unchanged'}")
        print("startup: " + ("updated" if report["startup"] else "unchanged"))
        print(f"legacy folder: {report['removed'].get('reason')}")
        for note in report["errors"]:
            print(f"note: {note}")
        return 0

    if a.cmd == "unalias":
        from p6mcp.clients import base as client_base
        print(client_base.remove_alias())
        return 0

    from p6mcp import config, startup
    try:
        data = config.read_file()[0] or dict(config.DEFAULTS)
    except config.ConfigError as e:  # never overwrite a file the user may want to repair
        print(f"config.json is unreadable, left unchanged: {e}", file=sys.stderr)
        return 1
    data = dict(data, run_at_startup=a.state == "on", start_minimized=not a.normal)
    config.save(data)
    cmd = startup.sync(data)
    print(f"startup: {cmd or 'off'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
