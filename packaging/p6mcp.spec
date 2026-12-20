# PyInstaller spec: dist/P6MCP (p6mcp-server.exe + p6mcp-settings.exe sharing one folder) and
# dist/P6MCP-server (the server alone, without Qt, for the MCPB bundle).
#   pyinstaller packaging/p6mcp.spec --noconfirm --distpath packaging/dist --workpath packaging/build/pyi
# Run packaging/make_assets.py first (version resources). Icon and images: assets/brand.
import os
import ssl
from pathlib import Path
from urllib.parse import urlsplit

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
ASSETS = os.path.join(SPECPATH, "build")
BRAND = os.path.join(ROOT, "assets", "brand")
ICON = os.path.join(BRAND, "ico", "p6mcp.ico")

# The agent starts the MCP executable independently of the Settings process.
# Embed the same public service profile in both executables at build time.
runtime_hooks = []
if os.environ.get("P6MCP_COMMERCIAL_BUILD") == "1":
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    service_url = os.environ["P6MCP_CLOUD_URL"].strip().rstrip("/")
    service = urlsplit(service_url)
    local = service.scheme == "http" and service.hostname in ("127.0.0.1", "localhost")
    if (not service.hostname or service.username is not None or service.query or service.fragment
            or (service.scheme != "https" and not local)):
        raise SystemExit("Invalid commercial service URL")
    key = serialization.load_pem_public_key(os.environ["P6MCP_CLOUD_PUBLIC_KEY"].encode())
    if not isinstance(key, Ed25519PublicKey):
        raise SystemExit("The commercial service requires an Ed25519 public key")
    pem = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    hook = Path(workpath) / "p6mcp_service_profile.py"
    hook.write_text(
        "import os\n"
        "os.environ['P6MCP_COMMERCIAL_BUILD'] = '1'\n"
        f"os.environ['P6MCP_CLOUD_URL'] = {service_url!r}\n"
        f"os.environ['P6MCP_CLOUD_PUBLIC_KEY'] = {pem!r}\n"
        "os.environ.setdefault('P6MCP_SECRET_SERVICE', 'P6MCP-Commercial')\n",
        encoding="utf-8",
    )
    runtime_hooks.append(str(hook))

# the core skills bundled for offline first starts (p6mcp.core_skills): both exes offer them as MCP prompts
datas = [(os.path.join(ROOT, "p6mcp", "locales", "*.json"), os.path.join("p6mcp", "locales")),
         (os.path.join(ROOT, "p6mcp", "locales", "tools", "*.json"), os.path.join("p6mcp", "locales", "tools")),
         (os.path.join(ROOT, "p6mcp", "data", "core_skills", "*.json"), os.path.join("p6mcp", "data", "core_skills")),
         (os.path.join(ROOT, "p6mcp", "data", "local_skills", "*.json"), os.path.join("p6mcp", "data", "local_skills")),
         (os.path.join(ROOT, "p6mcp", "remote", "brand_mark.svg"), os.path.join("p6mcp", "remote")),
         # the HTML dashboard page: template, script, styles, the fonts it embeds and their licences
         (os.path.join(ROOT, "p6mcp", "core", "htmldash", "web", "*.*"), os.path.join("p6mcp", "core", "htmldash", "web")),
         (os.path.join(ROOT, "p6mcp", "core", "htmldash", "web", "fonts", "*.*"),
          os.path.join("p6mcp", "core", "htmldash", "web", "fonts"))]
datas += collect_data_files("docx")  # python-docx's default document and part templates (the Word exports)
# Some Windows Python distributions load this file relative to ssl.py for every SSLContext.
ssl_policy = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
if ssl_policy.is_file():
    datas.append((str(ssl_policy), "."))
for dist in ("mcp", "pydantic", "pydantic_core", "uvicorn", "starlette", "anyio", "keyring", "jsonschema",
             "sse-starlette", "httpx2", "p6mcp"):
    try:
        datas += copy_metadata(dist)
    except Exception:  # a distribution that is not installed in this environment
        pass
# the Settings app reads its window, tray and header images from assets/brand
gui_datas = datas + [(ICON, os.path.join("assets", "brand", "ico")),
                     (os.path.join(BRAND, "png", "p6mcp-icon-*.png"), os.path.join("assets", "brand", "png")),
                     (os.path.join(BRAND, "png", "p6mcp-lockup*.png"), os.path.join("assets", "brand", "png"))]
# openpyxl and python-docx (with lxml): imported on use by the exports (inside functions), collected explicitly
hidden = (collect_submodules("mcp") + collect_submodules("uvicorn") + collect_submodules("keyring.backends")
          + collect_submodules("openpyxl") + collect_submodules("docx") + ["lxml.etree", "lxml._elementpath"]
          + ["win32ctypes.core", "p6mcp.server", "p6mcp.http_server", "p6mcp.clients.__main__", "p6mcp.setup_cli"])
excl = ["tkinter", "matplotlib", "numpy", "pytest", "PyInstaller", "PIL", "fontTools"]

srv = Analysis([os.path.join(ROOT, "p6mcp", "__main__.py")], pathex=[ROOT], datas=datas, hiddenimports=hidden,
               runtime_hooks=runtime_hooks, excludes=excl + ["PySide6", "shiboken6"], noarchive=False)
gui = Analysis([os.path.join(ROOT, "p6mcp", "settings_app", "__main__.py")], pathex=[ROOT], datas=gui_datas,
               hiddenimports=hidden + ["p6mcp.settings_app.window", "p6mcp.settings_app.tray"], excludes=excl,
               runtime_hooks=runtime_hooks,
               noarchive=False)

srv_exe = EXE(PYZ(srv.pure), srv.scripts, [], exclude_binaries=True, name="p6mcp-server", console=True,
              icon=ICON, version=os.path.join(ASSETS, "version_p6mcp-server.txt"), upx=False)
gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name="p6mcp-settings", console=False,
              icon=ICON, version=os.path.join(ASSETS, "version_p6mcp-settings.txt"), upx=False)

# ZiDuNet/nps client, fetched and checked by packaging/npc.py (the full app, not the server-only MCP bundle)
NPC = os.path.join(SPECPATH, "build", "npc", "npc.exe")
NPC_LICENSE = os.path.join(SPECPATH, "build", "npc", "NPC-LICENSE.txt")
if not os.path.isfile(NPC) or not os.path.isfile(NPC_LICENSE):
    raise SystemExit("run packaging/npc.py first (npc.exe for remote access)")
tunnel = [(os.path.join("npc", "npc.exe"), NPC, "BINARY"),
          (os.path.join("npc", "NPC-LICENSE.txt"), NPC_LICENSE, "DATA")]
COLLECT(srv_exe, srv.binaries, srv.datas, gui_exe, gui.binaries, gui.datas, tunnel, name="P6MCP", upx=False)
COLLECT(srv_exe, srv.binaries, srv.datas, name="P6MCP-server", upx=False)
