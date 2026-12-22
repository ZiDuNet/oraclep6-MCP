"""More MCP clients, data-driven from the per-agent wiring of yetone/magpie (internal/library/targets.go,
internal/library/mcp.go and internal/agent/*.go, read 2026-12-22): where each client keeps its user-wide MCP
servers (path and entry shape) and the folder it reads Agent Skills from.

Only clients whose places could be checked against magpie's source are listed. A client is "installed" when
its config folder exists. Every JSON/JSONC file is edited through the shared Adapter (minimal edit, backup,
atomic write), TOML ones through tomledit, with the entry shape that client's own `mcp add` / settings write:

    claude       {"type": "stdio", command, args}                {"type": "http", url, headers}
    plain        {command, args}                                  {url, headers}
    omp          {command, args}                                  {"type": "http", url, headers}
    gemini       {command, args}                                  {httpUrl, headers}
    antigravity  {command, args}                                  {serverUrl, headers}
    copilot      {"type": "local", command, args, tools: ["*"]}   {"type": "http", url, headers, tools: ["*"]}
    kimi         {command, args}                                  {url, transport: "http", headers}
    opencode     {"type": "local", command: [cmd, ...args]}       {"type": "remote", url, headers}
    commandcode  {"transport": "stdio", enabled, command, args}   {"transport": "http", enabled, url, headers}
    openclaw     {command, args}                                  {url, transport: "streamable-http", headers}
    juggler      {command, args}                                  {url, transport: "http", headers}
    deeptutor    {"type": "stdio", command, args}                 {"type": "streamableHttp", url, headers}
    liveagent    {enabled, transport: "stdio", command, args}     {enabled, transport: "http", url, headers}
    fx           {command, args}                                  {"type": "http", url, headers}

Where magpie's own place depends on a desktop app's private state file (MiniMax's moved data folder, the
HOME override of ZCode on Windows), the documented default is used.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Optional

from p6mcp import tomledit
from p6mcp.clients.base import Adapter, HttpTarget, Launch


def _home() -> str:
    return os.environ.get("USERPROFILE") or os.path.expanduser("~")


def _env(name: str) -> str:
    return os.environ.get(name) or ""


def _abs_env(name: str) -> str:
    """Value of name when it is an absolute folder, else '' (a relative value names nothing we may write)."""
    value = _env(name).strip()
    return value if value and os.path.isabs(value) else ""


def _expand_home(value: str) -> str:
    """A leading ~ (or ~/ , ~\\ ) stands for the user's home, as magpie's openClawTilde / homeDir read it."""
    value = value.strip()
    if value == "~":
        return _home()
    if value.startswith("~/") or value.startswith("~\\"):
        return os.path.join(_home(), value[2:])
    return value


# every environment variable that moves a catalog client's folder: the tests clear them for a fake user profile
ENV_VARS = ("QWEN_HOME", "KIMI_CODE_HOME", "KIMI_SHARE_DIR", "QODER_CONFIG_DIR", "QODERCN_CONFIG_DIR", "COPILOT_HOME",
            "ATOMCODE_HOME", "PI_CODING_AGENT_DIR", "CODEBUDDY_CONFIG_DIR", "OPENCODE_CONFIG_DIR", "XDG_CONFIG_HOME",
            "MINIMAX_DATA_DIR", "MAVIS_DATA_DIR", "GROK_HOME", "OPENCLAW_HOME", "OPENCLAW_PROFILE",
            "OPENCLAW_STATE_DIR", "OPENCLAW_CONFIG_PATH", "JUGGLER_CONFIG_DIR", "OMP_PROFILE", "PI_PROFILE",
            "PI_CONFIG_DIR", "OMO_CODING_AGENT_DIR", "SENPI_CODING_AGENT_DIR", "MU_AGENT_DIR", "KYRN_AGENT_DIR",
            "MU_CODING_AGENT_DIR", "KYRN_CODING_AGENT_DIR", "FEYNMAN_HOME", "ANTE_HOME", "LIVEAGENT_HOME",
            "K_BRAIN_HOME", "BUB_HOME")


class JsonAgent(Adapter):
    """A JSON/JSONC client: a folder, one MCP file in it and a skills folder in it."""
    format = "claude"          # entry shape (module docstring)
    folder_env = ""            # environment variable that moves the client's folder
    folder_parts: tuple[str, ...] = ()
    mcp_name = "mcp.json"      # relative to the folder ('/' separates)
    skills_name: Optional[str] = "skills"
    container: tuple[str, ...] = ("mcpServers",)
    supports_http = True
    token_in_file = True

    def agent_dir(self) -> str:
        return _abs_env(self.folder_env) or os.path.join(_home(), *self.folder_parts)

    def config_path(self) -> str:
        return os.path.join(self.agent_dir(), *self.mcp_name.split("/"))

    def skills_dir(self) -> Optional[str]:
        if not self.skills_name:
            return None
        return os.path.join(self.agent_dir(), *self.skills_name.split("/"))

    def installed(self) -> bool:
        return os.path.isdir(self.agent_dir())

    def stdio_entry(self, ln: Launch) -> dict:
        cmd, args = ln.command, list(ln.args)
        if self.format == "claude":
            return {"type": "stdio", "command": cmd, "args": args}
        if self.format == "copilot":
            return {"type": "local", "command": cmd, "args": args, "tools": ["*"]}
        if self.format == "opencode":
            return {"type": "local", "command": [cmd, *args], "enabled": True}
        if self.format == "commandcode":
            return {"transport": "stdio", "enabled": True, "command": cmd, "args": args}
        if self.format == "deeptutor":
            return {"type": "stdio", "command": cmd, "args": args}
        if self.format == "liveagent":
            return {"enabled": True, "transport": "stdio", "command": cmd, "args": args}
        return {"command": cmd, "args": args}

    def http_entry(self, http: HttpTarget) -> dict:
        url, auth = http.url, {"Authorization": f"Bearer {http.token}"}
        if self.format == "plain":
            return {"url": url, "headers": auth}
        if self.format == "omp":
            return {"type": "http", "url": url, "headers": auth}
        if self.format == "gemini":
            return {"httpUrl": url, "headers": auth}
        if self.format == "antigravity":
            return {"serverUrl": url, "headers": auth}
        if self.format == "copilot":
            return {"type": "http", "url": url, "headers": auth, "tools": ["*"]}
        if self.format == "kimi":
            return {"url": url, "transport": "http", "headers": auth}
        if self.format == "opencode":
            return {"type": "remote", "url": url, "headers": auth, "enabled": True}
        if self.format == "commandcode":
            return {"transport": "http", "enabled": True, "url": url, "headers": auth}
        if self.format == "openclaw":
            return {"url": url, "transport": "streamable-http", "headers": auth}
        if self.format == "juggler":
            return {"url": url, "transport": "http", "headers": auth}
        if self.format == "deeptutor":
            return {"type": "streamableHttp", "url": url, "headers": auth}
        if self.format == "liveagent":
            return {"enabled": True, "transport": "http", "url": url, "headers": auth}
        return {"type": "http", "url": url, "headers": auth}


# ------------------------------------------------------------------ original catalog (magpie targets.go)

class QwenCode(JsonAgent):
    id, name = "qwen", "Qwen Code"
    folder_env, folder_parts = "QWEN_HOME", (".qwen",)
    mcp_name, format = "settings.json", "gemini"
    docs = "magpie internal/agent/qwen.go, targets.go case qwen"


class KimiCode(JsonAgent):
    id, name = "kimi", "Kimi Code"
    mcp_name, format = "mcp.json", "kimi"
    docs = "magpie internal/agent/kimi.go (KIMI_CODE_HOME, ~/.kimi-code, ~/.kimi), targets.go case kimi"

    def agent_dir(self) -> str:
        for path in (_abs_env("KIMI_CODE_HOME"), _abs_env("KIMI_SHARE_DIR"), os.path.join(_home(), ".kimi-code"),
                     os.path.join(_home(), ".kimi")):
            if path and os.path.isdir(path):
                return path
        return os.path.join(_home(), ".kimi-code")


class Droid(JsonAgent):
    id, name = "droid", "Droid"
    folder_parts = (".factory",)
    docs = "magpie internal/agent/droid.go, targets.go case droid"


class Qoder(JsonAgent):
    id, name = "qoder", "Qoder"
    folder_env, folder_parts = "QODER_CONFIG_DIR", (".qoder",)
    mcp_name, format = "settings.json", "omp"
    docs = "magpie internal/agent/qoder.go (qoderGlobal), targets.go case qoder"


class QoderCN(JsonAgent):
    id, name = "qoder_cn", "Qoder CN"
    folder_env, folder_parts = "QODERCN_CONFIG_DIR", (".qoder-cn",)
    mcp_name, format = "settings.json", "omp"
    docs = "magpie internal/agent/qoder.go (qoderChina), targets.go case qoder-cn"


class CopilotCli(JsonAgent):
    id, name = "copilot", "GitHub Copilot CLI"
    folder_env, folder_parts = "COPILOT_HOME", (".copilot",)
    mcp_name, format = "mcp-config.json", "copilot"
    docs = "magpie internal/agent/copilot_app.go, targets.go case copilot"


class Antigravity(JsonAgent):
    id, name = "antigravity", "Antigravity"
    mcp_name, format = "mcp_config.json", "antigravity"
    docs = "magpie internal/library/targets.go case agy/antigravity (~/.gemini/config)"

    def agent_dir(self) -> str:
        return os.path.join(_home(), ".gemini", "config")

    def installed(self) -> bool:
        return (os.path.isdir(self.agent_dir())
                or os.path.isdir(os.path.join(_home(), ".gemini", "antigravity")))


class KiroCli(JsonAgent):
    id, name = "kiro", "Kiro CLI"
    folder_parts = (".kiro",)
    mcp_name, format = "settings/mcp.json", "plain"
    docs = "magpie internal/library/targets.go case kiro-cli (~/.kiro/settings/mcp.json)"


class AtomCode(JsonAgent):
    id, name = "atomcode", "AtomCode"
    folder_env, folder_parts = "ATOMCODE_HOME", (".atomcode",)
    mcp_name, format = "mcp.json", "omp"
    docs = "magpie internal/agent/atomcode.go, targets.go case atomcode"


class PiAgent(JsonAgent):
    id, name = "pi", "Pi"
    folder_env, folder_parts = "PI_CODING_AGENT_DIR", (".pi", "agent")
    mcp_name, format = "mcp.json", "plain"
    docs = "magpie internal/agent/pi.go (PiDir), targets.go case pi"


class Alma(JsonAgent):
    id, name = "alma", "Alma"
    folder_parts = (".config", "alma")
    format = "plain"
    docs = "magpie internal/library/targets.go case alma (~/.config/alma/mcp.json)"

    def agent_dir(self) -> str:
        cfg = _abs_env("XDG_CONFIG_HOME") or os.path.join(_home(), ".config")
        return os.path.join(cfg, "alma")


class OpenCode(JsonAgent):
    id, name = "opencode", "OpenCode"
    container = ("mcp",)
    format = "opencode"
    docs = "magpie internal/agent/agents.go (openCodeDir), targets.go case opencode"

    def agent_dir(self) -> str:
        return (_abs_env("OPENCODE_CONFIG_DIR") or os.path.join(_abs_env("XDG_CONFIG_HOME") or
                                                                os.path.join(_home(), ".config"), "opencode"))

    def config_path(self) -> str:
        for name in ("opencode.json", "opencode.jsonc"):
            path = os.path.join(self.agent_dir(), name)
            if os.path.isfile(path):
                return path
        return os.path.join(self.agent_dir(), "opencode.json")


class CodeBuddy(JsonAgent):
    id, name = "codebuddy", "CodeBuddy"
    folder_env, folder_parts = "CODEBUDDY_CONFIG_DIR", (".codebuddy",)
    docs = "magpie internal/library/targets.go codebuddyMCP: .mcp.json, mcp.json, ~/.codebuddy.json"

    def config_path(self) -> str:
        d = self.agent_dir()
        for path in (os.path.join(d, ".mcp.json"), os.path.join(d, "mcp.json"),
                     os.path.join(_home(), ".codebuddy.json")):
            if os.path.isfile(path):
                return path
        return os.path.join(d, ".mcp.json")


# ------------------------------------------------------------------ catalog added 2026-12-22 (second pass)

class Crush(JsonAgent):
    id, name = "crush", "Crush"
    mcp_name = "crush.json"
    container = ("mcp",)
    docs = ("magpie internal/agent/agents.go crush(): %LOCALAPPDATA%\\crush\\crush.json on Windows "
            "(XDG_CONFIG_HOME/crush elsewhere); skills beside it")

    def agent_dir(self) -> str:
        local = _abs_env("LOCALAPPDATA")
        if sys.platform == "win32" and local:
            return os.path.join(local, "crush")
        cfg = _abs_env("XDG_CONFIG_HOME") or os.path.join(_home(), ".config")
        return os.path.join(cfg, "crush")


class ZCode(JsonAgent):
    id, name = "zcode", "ZCode"
    mcp_name, format = "cli/config.json", "claude"
    container = ("mcp", "servers")
    docs = "magpie targets.go case zcode: ~/.zcode/cli/config.json mcp.servers; skills ~/.zcode/skills"

    def agent_dir(self) -> str:
        return os.path.join(_home(), ".zcode")


class MiniMaxCode(JsonAgent):
    id, name = "minimax", "MiniMax Code"
    format = "claude"
    docs = ("magpie internal/agent/minimax.go MiniMaxDirIn: $MINIMAX_DATA_DIR / $MAVIS_DATA_DIR, "
            "else ~/.minimax; mcp.json mcpServers, skills/skills")

    def agent_dir(self) -> str:
        for var in ("MINIMAX_DATA_DIR", "MAVIS_DATA_DIR"):
            value = _env(var).strip()
            if value:
                return value
        return os.path.join(_home(), ".minimax")


class CommandCode(JsonAgent):
    id, name = "commandcode", "Command Code"
    folder_parts = (".commandcode",)
    format = "commandcode"
    docs = "magpie internal/agent/commandcode.go, targets.go case commandcode: ~/.commandcode/mcp.json, skills/skills"


class GrokCli(JsonAgent):
    id, name = "grok", "Grok Build"
    folder_env, folder_parts = "GROK_HOME", (".grok",)
    mcp_name, format = "config.toml", "plain"
    container = ("mcp_servers",)
    docs = ("magpie internal/agent/grok.go grokLikeIn: $GROK_HOME or ~/.grok, config.toml "
            "[mcp_servers.<name>]; targets.go case grok")

    def parse(self, text: str) -> dict:
        return tomledit.loads(text)

    def set_entry(self, text: str, key: str, entry: dict) -> str:
        return tomledit.set_table(text, [*self.container, key], entry)

    def delete_entry(self, text: str, key: str) -> Optional[str]:
        return tomledit.delete_table(text, [*self.container, key])


class TraeCN(JsonAgent):
    id, name = "trae_cn", "TRAE CN"
    format = "plain"
    docs = "magpie targets.go case trae-cn: %APPDATA%\\Trae CN\\User\\mcp.json mcpServers; skills ~/.trae-cn/skills"

    def agent_dir(self) -> str:
        roaming = _abs_env("APPDATA") or os.path.join(_home(), "AppData", "Roaming")
        return os.path.join(roaming, "Trae CN")

    def config_path(self) -> str:
        return os.path.join(self.agent_dir(), "User", "mcp.json")

    def skills_dir(self) -> Optional[str]:
        return os.path.join(_home(), ".trae-cn", "skills")


class OpenClaw(JsonAgent):
    id, name = "openclaw", "OpenClaw"
    mcp_name, format = "openclaw.json", "openclaw"
    container = ("mcp", "servers")
    skills_name = None
    docs = ("magpie internal/agent/openclaw.go openClawPaths (OPENCLAW_HOME, OPENCLAW_PROFILE, "
            "OPENCLAW_STATE_DIR, OPENCLAW_CONFIG_PATH), targets.go case openclaw mcp.servers")

    def agent_dir(self) -> str:
        raw_home = _env("OPENCLAW_HOME").strip()
        home = _expand_home(raw_home) if raw_home and raw_home not in ("undefined", "null") else _home()
        profile = _env("OPENCLAW_PROFILE").strip()
        folder = f".openclaw-{profile}" if profile and profile.lower() != "default" else ".openclaw"
        directory = os.path.join(home, folder)
        state = _env("OPENCLAW_STATE_DIR").strip()
        return _expand_home(state) if state else directory

    def config_path(self) -> str:
        path = _env("OPENCLAW_CONFIG_PATH").strip()
        return _expand_home(path) if path else os.path.join(self.agent_dir(), "openclaw.json")


class Juggler(JsonAgent):
    id, name = "juggler", "Juggler"
    format = "juggler"
    docs = ("magpie internal/agent/juggler.go jugglerDir: JUGGLER_CONFIG_DIR, else ~/.juggler on "
            "Windows/macOS, $XDG_CONFIG_HOME/juggler on Linux")

    def agent_dir(self) -> str:
        explicit = _abs_env("JUGGLER_CONFIG_DIR")
        if explicit:
            return explicit
        if sys.platform == "win32" or sys.platform == "darwin":
            return os.path.join(_home(), ".juggler")
        cfg = _abs_env("XDG_CONFIG_HOME") or os.path.join(_home(), ".config")
        return os.path.join(cfg, "juggler")


class Omp(JsonAgent):
    id, name = "omp", "omp"
    format = "omp"
    docs = ("magpie internal/agent/omp.go ompDir: <PI_CONFIG_DIR or "
            "~/.omp>/[profiles/<OMP_PROFILE|PI_PROFILE>/]agent or PI_CODING_AGENT_DIR, mcp.json")

    def agent_dir(self) -> str:
        root_name = _env("PI_CONFIG_DIR").strip()
        root = os.path.join(_home(), root_name) if root_name else os.path.join(_home(), ".omp")
        profile = (_env("OMP_PROFILE").strip() or _env("PI_PROFILE").strip())
        if profile and profile.lower() != "default":
            return os.path.join(root, "profiles", profile, "agent")
        moved = _abs_env("PI_CODING_AGENT_DIR")
        return moved or os.path.join(root, "agent")


class Omo(JsonAgent):
    id, name = "omo", "OmO"
    format = "plain"
    docs = ("magpie internal/agent/omo.go omoDir: OMO_CODING_AGENT_DIR, SENPI_CODING_AGENT_DIR, else "
            "~/.omo/agent; mcp.json (Pi shape), skills/skills")

    def agent_dir(self) -> str:
        for var in ("OMO_CODING_AGENT_DIR", "SENPI_CODING_AGENT_DIR"):
            explicit = _abs_env(var)
            if explicit:
                return explicit
        return os.path.join(_home(), ".omo", "agent")


class Mu(JsonAgent):
    id, name = "mu", "mu"
    format = "plain"
    docs = ("magpie internal/agent/mu.go muDir: MU_/KYRN_ AGENT_DIR, else ~/.mu/agent (or "
            "~/.kyrn/agent); mcp.json (Pi shape), skills/skills")

    def agent_dir(self) -> str:
        for var in ("MU_AGENT_DIR", "KYRN_AGENT_DIR", "MU_CODING_AGENT_DIR", "KYRN_CODING_AGENT_DIR"):
            value = _env(var).strip()
            if value:
                expanded = _expand_home(value)
                if os.path.isabs(expanded):
                    return expanded
        current, legacy = os.path.join(_home(), ".mu"), os.path.join(_home(), ".kyrn")
        if not os.path.isdir(current) and os.path.isdir(legacy):
            return os.path.join(legacy, "agent")
        return os.path.join(current, "agent")


class Feynman(JsonAgent):
    id, name = "feynman", "Feynman"
    format = "plain"
    docs = ("magpie internal/agent/feynman.go feynmanDir: <$FEYNMAN_HOME or "
            "home>/.feynman/agent; mcp.json (Pi shape), skills/skills")

    def agent_dir(self) -> str:
        base = _env("FEYNMAN_HOME").strip()
        expanded = _expand_home(base) if base else ""
        if expanded and os.path.isabs(expanded):
            return os.path.join(expanded, ".feynman", "agent")
        return os.path.join(_home(), ".feynman", "agent")


class Oi(JsonAgent):
    id, name = "oi", "oi"
    container = ("servers",)
    format = "plain"
    docs = ("magpie internal/agent/oi.go + targets.go case oi: ($XDG_CONFIG_HOME or "
            "~/.config)/oi/mcp.json servers, skills/skills")

    def agent_dir(self) -> str:
        cfg = _abs_env("XDG_CONFIG_HOME") or os.path.join(_home(), ".config")
        return os.path.join(cfg, "oi")


class Ante(JsonAgent):
    id, name = "ante", "Ante"
    format = "plain"
    skills_name = None
    docs = ("magpie internal/agent/ante.go + targets.go case ante: $ANTE_HOME or ~/.ante, "
            "mcp.json mcpServers; skills come from ~/.claude/skills")

    def agent_dir(self) -> str:
        return _abs_env("ANTE_HOME") or os.path.join(_home(), ".ante")


class DeepTutor(JsonAgent):
    id, name = "deeptutor", "DeepTutor"
    mcp_name, format = "data/user/settings/mcp.json", "deeptutor"
    container = ("servers",)
    skills_name = None
    docs = ("magpie internal/agent/deeptutor.go deeptutorHome: %LOCALAPPDATA%\\Open DeepTutor\\workspace; "
            "targets.go case deeptutor data/user/settings/mcp.json servers")

    def agent_dir(self) -> str:
        base = _abs_env("LOCALAPPDATA") or os.path.join(_home(), "AppData", "Local")
        return os.path.join(base, "Open DeepTutor", "workspace")


class LiveAgent(JsonAgent):
    id, name = "liveagent", "LiveAgent"
    mcp_name, format = "config.json.live-mcp.json", "liveagent"
    docs = ("magpie internal/agent/liveagent.go liveAgentDir: LIVEAGENT_HOME, K_BRAIN_HOME, "
            "~/.liveagent/data-dir.json, ~/.liveagent; targets.go case liveagent")

    def agent_dir(self) -> str:
        for var in ("LIVEAGENT_HOME", "K_BRAIN_HOME"):
            explicit = _abs_env(var)
            if explicit:
                return explicit
        default = os.path.join(_home(), ".liveagent")
        try:
            with open(os.path.join(default, "data-dir.json"), encoding="utf-8") as fh:
                moved = (json.load(fh) or {}).get("path")
            if isinstance(moved, str) and os.path.isabs(moved):
                return os.path.normpath(moved)
        except (OSError, ValueError, AttributeError):
            pass
        return default


class Bub(JsonAgent):
    id, name = "bub", "Bub"
    format = "kimi"
    docs = ("magpie internal/agent/bub.go bubDir: $BUB_HOME or ~/.bub, mcp.json (Kimi "
            "shape); skills ~/.agents/skills (shared)")

    def agent_dir(self) -> str:
        value = _env("BUB_HOME").strip()
        if value:
            expanded = _expand_home(value)
            if os.path.isabs(expanded):
                return expanded
        return os.path.join(_home(), ".bub")

    def skills_dir(self) -> Optional[str]:
        return os.path.join(_home(), ".agents", "skills")


class Fx(JsonAgent):
    id, name = "fx", "fx"
    folder_parts = (".fx",)
    format = "fx"
    docs = "magpie internal/agent/fx.go fxIn: ~/.fx/mcp.json, targets.go case fx (skills ~/.fx/skills)"


CATALOG: tuple[Adapter, ...] = (
    QwenCode(), KimiCode(), Droid(), Qoder(), QoderCN(), CopilotCli(), Antigravity(), KiroCli(), AtomCode(),
    PiAgent(), Alma(), OpenCode(), CodeBuddy(),
    Crush(), ZCode(), MiniMaxCode(), CommandCode(), GrokCli(), TraeCN(), OpenClaw(), Juggler(), Omp(), Omo(), Mu(),
    Feynman(), Oi(), Ante(), DeepTutor(), LiveAgent(), Bub(), Fx(),
)
