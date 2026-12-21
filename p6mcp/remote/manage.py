"""Apply and clear the NPS/NPC remote-access settings."""

from __future__ import annotations

import copy
import os
from typing import Callable, Optional
from urllib.parse import urlsplit, urlunsplit

from p6mcp import config, credentials
from p6mcp.remote import RELAY_SECRET_KEY
from p6mcp.remote import quickcommand
from p6mcp.remote.supervise import NPC_VKEY_KEY, npc_config_path

NPC_CONFIG_KEYS = ("remote_mode", "remote_nps_server", "remote_public_host", "remote_public_url", "remote_cf",
                   "remote_nps_connection")


def public_origin(value: Optional[str]) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError("The public MCP origin must be text.")
    if not value.strip():
        return None
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
    except ValueError as e:
        raise ValueError("Enter a valid public MCP origin as http(s)://host[:port].") from e
    if (parsed.scheme.lower() not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or (parsed.path not in ("", "/", "/mcp")) or parsed.query or parsed.fragment
            or (port is not None and not 1 <= port <= 65535)):
        raise ValueError("Enter the public MCP origin as http(s)://host[:port], with no credentials or path.")
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), "", "", ""))


def public_address(data: dict) -> Optional[str]:
    """The explicit reverse-proxy origin, or the compatible NPS-host default."""
    return data.get("remote_public_url") or (
        f"https://{data['remote_public_host']}" if data.get("remote_public_host") else None)


def nps_default_origin(server: str) -> str:
    parsed = urlsplit(server if "://" in server else "tcp://" + server)
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    return f"https://{host}"


def apply_setup(data: dict, server: str, vkey: str, public_url: Optional[str] = None,
                *, save: Optional[Callable[[dict], None]] = None) -> dict:
    if not config.nps_server_ok(server):
        raise ValueError("Enter the NPS Bridge address and port, for example nps.example.com:8024.")
    if not vkey or not vkey.strip() or "\n" in vkey or "\r" in vkey:
        raise ValueError("Enter a non-empty, single-line NPC vkey.")
    origin = public_origin(public_url)
    out = copy.deepcopy(data)
    # Keep the effective host in the legacy field for existing authorization and file-link code.
    host = urlsplit(origin or nps_default_origin(server)).netloc
    out.update(remote_mode="domain", remote_nps_server=server, remote_public_host=host, remote_public_url=origin,
               remote_cf=None, remote_nps_connection=None)
    previous = credentials.get(NPC_VKEY_KEY) if save else None
    credentials.set(NPC_VKEY_KEY, vkey.strip())
    if save:
        try:
            save(out)
        except (OSError, config.ConfigError):
            if previous:
                credentials.set(NPC_VKEY_KEY, previous)
            else:
                credentials.delete(NPC_VKEY_KEY)
            raise
    credentials.delete(RELAY_SECRET_KEY)
    return out


def apply_quickcommand(data: dict, encoded: str, *, save: Optional[Callable[[dict], None]] = None) -> dict:
    """Parse an NPS quick command and save only its non-secret connection intent."""
    conn, vkey = quickcommand.decode(encoded)
    out = copy.deepcopy(data)
    # The quick command defines the tunnel client connection. The public MCP hostname is
    # configured on the NPS/reverse-proxy side. For this deployment the operator publishes
    # the MCP route on NPS_PUBLIC_HOST; it is not derived from the tunnel server address.
    out.update(remote_mode="domain", remote_nps_server=conn.uri, remote_public_host=config.NPS_PUBLIC_HOST,
               remote_public_url=None, remote_cf=None,
               remote_nps_connection=quickcommand.dump_public(conn))
    previous = credentials.get(NPC_VKEY_KEY) if save else None
    credentials.set(NPC_VKEY_KEY, vkey)
    if save:
        try:
            save(out)
        except (OSError, config.ConfigError):
            if previous:
                credentials.set(NPC_VKEY_KEY, previous)
            else:
                credentials.delete(NPC_VKEY_KEY)
            raise
    return out


def clear(data: dict, *, save: Optional[Callable[[dict], None]] = None) -> dict:
    out = copy.deepcopy(data)
    out.update(remote_enabled=False, remote_public_host=None, remote_public_url=None, remote_nps_server=None,
               remote_cf=None, remote_nps_connection=None)
    if save:
        save(out)
    for key in (NPC_VKEY_KEY, credentials.REMOTE_TOKEN, RELAY_SECRET_KEY, "remote:tunnel_token"):
        try:
            credentials.delete(key)
        except credentials.SecretStoreError:
            pass
    try:
        os.unlink(npc_config_path())
    except FileNotFoundError:
        pass
    return out
