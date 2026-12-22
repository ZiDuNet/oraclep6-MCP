"""MCP client registration: one adapter per client (p6mcp.clients.adapters), shared logic in base.

    from p6mcp import clients
    for st in clients.scan(): print(st.name, st.state)
    clients.get("cursor").register()

MCP has no local discovery: a client only reads its own config file, so "detection" means adding
the p6mcp entry to that file. New clients: subclass base.Adapter and add it to adapters.ADAPTERS.
"""

from __future__ import annotations

import json
import os
from typing import Iterable, Optional

from p6mcp.clients import files  # noqa: F401  (clients.files: the tests and the Settings app use it)
from p6mcp.clients.adapters import ADAPTERS, BY_ID
from p6mcp.clients.base import (ERROR, NOT_INSTALLED, NOT_REGISTERED, OUTDATED, REGISTERED, SERVER_KEY,
                                SKILLS_INSTALLED, SKILLS_NONE, SKILLS_OUTDATED, SKILLS_UNSUPPORTED, Adapter, HttpTarget,
                                Launch, Status, alias_dir, ensure_alias, launch, remove_alias)
from p6mcp.clients.base import _running_names
from p6mcp.jsonc import JsoncError

__all__ = ["ADAPTERS", "BY_ID", "Adapter", "HttpTarget", "Launch", "Status", "launch", "scan", "get", "snippet",
           "http_url", "target", "export_skills", "agent_instruction", "install_all", "alias_dir", "ensure_alias",
           "remove_alias",
           "SERVER_KEY", "NOT_INSTALLED", "NOT_REGISTERED", "REGISTERED", "OUTDATED", "ERROR",
           "SKILLS_UNSUPPORTED", "SKILLS_NONE", "SKILLS_INSTALLED", "SKILLS_OUTDATED"]


def get(client_id: str) -> Adapter:
    try:
        return BY_ID[client_id]
    except KeyError:
        raise ValueError(f"Unknown client {client_id!r}; known: {', '.join(BY_ID)}") from None


def http_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/mcp"


def target(data: dict) -> Optional[HttpTarget]:
    """The HTTP server clients should use under these settings (None for the stdio transport). The
    token comes from the Windows Credential Manager (created on first use)."""
    if data.get("transport") != "http":
        return None
    from p6mcp import credentials
    return HttpTarget(http_url(int(data.get("http_port", 39217))), credentials.http_token(create=True))


def scan(ids: Optional[Iterable[str]] = None, ln: Optional[Launch] = None,
         http: Optional[HttpTarget] = None) -> list[Status]:
    """Status of every client (or of ids), with whether each one is running."""
    running = _running_names()
    ln = ln or launch()
    return [get(i).status(ln, running, http) for i in (ids or BY_ID)]


def install_all(profile: str, allow_writes: bool, http: Optional[HttpTarget] = None,
                ids: Optional[Iterable[str]] = None, ln: Optional[Launch] = None) -> list[dict]:
    """One-click install to every client found on this PC (installed()): write or repair the PrimaPilot MCP entry
    in the client's own configuration file, and install the P6 skills in the client's skills folder when it reads
    one. Clients that are not installed are skipped; a client that fails never stops the others. Returns one
    record per installed client:
        {client, name, mcp: installed|updated|current|error, skills: installed|current|unsupported|error,
         error, backup, folder, written, skipped}"""
    records: list[dict] = []
    for cid in (ids or BY_ID):
        ad = get(cid)
        rec = {"client": ad.id, "name": ad.name, "mcp": "current", "skills": "unsupported", "error": None,
               "backup": None, "folder": None, "written": [], "skipped": []}
        try:
            st = ad.status(ln, None, http)
            if st.state == NOT_INSTALLED:
                continue
            if st.state == ERROR:
                rec["mcp"], rec["error"] = "error", st.message or ""
                records.append(rec)
                continue
            if st.state in (NOT_REGISTERED, OUTDATED):
                res = ad.register(ln=ln, http=http)
                rec["mcp"] = "installed" if st.state == NOT_REGISTERED else "updated"
                rec["backup"] = res.get("backup")
            if ad.skills_dir():
                if st.skills == SKILLS_INSTALLED:
                    rec["skills"], rec["folder"] = "current", ad.skills_dir()
                elif st.skills in (SKILLS_NONE, SKILLS_OUTDATED):
                    sres = ad.install_skills(profile, allow_writes)
                    rec["skills"] = "installed" if (sres.get("written") or sres.get("removed")) else "current"
                    rec["written"] = list(sres.get("written", []))
                    rec["skipped"] = list(sres.get("skipped", []))
                    rec["folder"] = sres.get("folder")
        except (ValueError, files.ClientFileError, JsoncError, OSError) as e:
            rec["error"] = str(e)
            if rec["mcp"] not in ("installed", "updated"):
                rec["mcp"] = "error"
            if rec["skills"] == "unsupported":
                rec["skills"] = "error"
        records.append(rec)
    return records


def snippet(kind: str = "stdio", port: int = 39217, token: Optional[str] = None,
            ln: Optional[Launch] = None) -> str:
    """Config text for a client PrimaPilot has no adapter for. kind: stdio, http (mcpServers notation,
    used by most clients) or vscode (VS Code servers notation, stdio)."""
    ln = ln or launch()
    if kind == "stdio":
        body = {"mcpServers": {SERVER_KEY: {"command": ln.command, "args": ln.args}}}
    elif kind == "http":
        body = {"mcpServers": {SERVER_KEY: {"url": http_url(port),
                                            "headers": {"Authorization": f"Bearer {token or '<access token>'}"}}}}
    elif kind == "vscode":
        body = {"servers": {SERVER_KEY: {"type": "stdio", "command": ln.command, "args": ln.args}}}
    else:
        raise ValueError("kind must be stdio, http or vscode")
    return json.dumps(body, indent=2)


def export_skills(root: Optional[str] = None, profile: Optional[str] = None,
                  allow_writes: Optional[bool] = None) -> dict:
    """Write every skill PrimaPilot offers under its saved settings (bundled core set, shop and own skills that
    are on and whose tools the settings offer) as Agent Skills folders under root (default:
    %LOCALAPPDATA%\\P6MCP\\agent-skills): each p6-<name> folder holds SKILL.md and its reference files, so another
    AI agent can copy them into its own skills folder. Returns {root, written: [folder names]}."""
    from p6mcp import config, skills
    cfg = skills.saved_config()
    prof, writes = skills.tool_settings(cfg)
    prof = prof if profile is None else profile
    writes = writes if allow_writes is None else allow_writes
    root = root or os.path.join(config.localdata_dir(), "agent-skills")
    written = []
    for s in skills.offered(prof, writes, cfg):
        name = skills.folder_name(s)
        for rel, text in skills.skill_files(s).items():
            files.write_atomic(os.path.join(root, name, *rel.split("/")), text)
        written.append(name)
    return {"root": root, "written": written}


def agent_instruction(port: int = 39217, token: Optional[str] = None, ln: Optional[Launch] = None,
                      transport: str = "stdio", skills_root: Optional[str] = None,
                      skill_names: Iterable[str] = ()) -> str:
    """One message to paste to another AI agent: how to add the PrimaPilot MCP connector (in the transport the
    app is set to, with this PC's real address and token) and where the exported P6 skills are, to install
    into its own skills folder. MCP itself installs no skills: the agent has to be told."""
    names = list(skill_names)
    if transport == "http":
        config_text = snippet("http", port=port, token=token)
        block = (f"地址：{http_url(port)}\n请求头：Authorization: Bearer {token or '<access token>'}\n"
                 f"把下面的配置加入你的 MCP 服务器配置（mcpServers 格式）：\n{config_text}")
        how = "HTTP（PrimaPilot 的本机 HTTP 服务须已开启）"
    else:
        config_text = snippet("stdio", ln=ln)
        block = ("把下面的配置加入你的 MCP 服务器配置（mcpServers 格式；Windows 路径含空格时 command 必须整体加引号，"
                 "配置里已按 JSON 规则处理）：\n" + config_text)
        how = "stdio（由客户端启动 PrimaPilot 的本地服务）"
    lines = [
        "请把 PrimaPilot（Oracle Primavera P6 的 AI 工具套件）安装为你的 MCP 连接器，"
        "并把它的 P6 技能安装到你的技能目录。",
        "", f"一、MCP 连接器：{how}", block, "",
        f"二、技能（共 {len(names)} 个）",
        ("PrimaPilot 的 P6 技能已导出到：" + skills_root) if skills_root else
        "PrimaPilot 的 P6 技能以 MCP prompts 的形式提供。",
        "请把该目录下所有 p6-* 文件夹（每个含 SKILL.md，符合 Agent Skills 规范）复制到你的技能目录（例如 "
        "~/.agents/skills、~/.claude/skills 或你所在客户端的 skills 目录），然后重新加载技能。"
        "如果连接后能读取 MCP 服务器的 prompts，也可以直接使用同名的技能提示。",
        "", "三、完成后请告诉我：可用的 p6_* 工具列表，以及已安装的技能名称。",
    ]
    return "\n".join(lines)
