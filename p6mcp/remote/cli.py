"""p6mcp-server remote forget: remove remote access secrets and pending file handoffs on uninstall.

Local and remote MCP share one token and there are no per-client approval grants. Rotate or revoke that token in
PrimaPilot under MCP service. NPS/NPC only carries the connection.
"""

from __future__ import annotations

import argparse
import sys


def forget(out) -> int:
    """Uninstall: the NPC vkey, legacy secrets, auth.db (every connection) and the files waiting for a
    remote client (file handoff) are removed from this PC."""
    import os
    import shutil
    from p6mcp import credentials
    from p6mcp.remote import RELAY_SECRET_KEY
    from p6mcp.remote.store import default_path
    from p6mcp.remote.supervise import NPC_VKEY_KEY, npc_config_path
    for key in (NPC_VKEY_KEY, credentials.REMOTE_TOKEN, "remote:tunnel_token", RELAY_SECRET_KEY):
        try:
            credentials.delete(key)
        except credentials.SecretStoreError as e:
            print(f"Not removed: {e}", file=out)
    path = default_path()
    for p in (path, path + "-wal", path + "-shm", npc_config_path()):
        try:
            os.unlink(p)
        except FileNotFoundError:
            pass
        except OSError as e:
            print(f"Not removed: {p}: {e}", file=out)
    from p6mcp.remote.files import root
    shutil.rmtree(root(), ignore_errors=True)
    print("Remote access secrets and connections removed from this PC.", file=out)
    return 0


def main(argv=None, out=None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog="p6mcp-server remote")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("forget")
    ap.parse_args(argv)
    return forget(out)


if __name__ == "__main__":
    sys.exit(main())
