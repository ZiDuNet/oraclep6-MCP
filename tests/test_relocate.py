"""Installing into the space-free folder (4.6.2): moving there from "...\\Programs\\P6 MCP"."""

import os
import subprocess
import sys

import pytest

from p6mcp import relocate, setup_cli
from p6mcp.clients import base as client_base
from p6mcp.clients.base import Status

WINDOWS = sys.platform == "win32"


def _junction(link, target) -> bool:
    if not WINDOWS:
        return False
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    return made.returncode == 0


def _legacy(tmp_path):
    folder = tmp_path / "Local" / "Programs" / "P6 MCP"
    folder.mkdir(parents=True)
    (folder / "p6mcp-server.exe").write_bytes(b"MZ")
    (folder / "p6mcp-settings.exe").write_bytes(b"MZ")
    (folder / "unins000.exe").write_bytes(b"MZ")
    return folder


def _target(tmp_path):
    folder = tmp_path / "Local" / "Programs" / "PrimaPilot"
    folder.mkdir(parents=True)
    (folder / "p6mcp-server.exe").write_bytes(b"MZ")
    (folder / "p6mcp-settings.exe").write_bytes(b"MZ")
    (folder / "unins000.exe").write_bytes(b"MZ")
    return folder


def test_default_folders_have_no_space_from_462_on():
    local = os.path.join("C:\\", "Users", "someone", "AppData", "Local")
    assert relocate.legacy_dir(local) == os.path.join(local, "Programs", "P6 MCP")
    assert relocate.default_install_dir(local) == os.path.join(local, "Programs", "PrimaPilot")
    assert " " not in relocate.INSTALL_FOLDER[-1]


# ---- the C:\P6MCP junction ----


@pytest.mark.skipif(not WINDOWS, reason="directory junctions are Windows only")
def test_ensure_install_alias_creates_the_link_even_when_the_folder_has_no_space(tmp_path):
    target, alias = _target(tmp_path), tmp_path / "P6MCP"
    assert relocate.ensure_install_alias(str(target), alias_path=str(alias)) == "created"
    assert os.path.samefile(str(alias), str(target))
    assert relocate.ensure_install_alias(str(target), alias_path=str(alias)) == "kept"
    assert os.path.samefile(str(alias), str(target))


@pytest.mark.skipif(not WINDOWS, reason="directory junctions are Windows only")
def test_ensure_install_alias_moves_the_link_away_from_the_legacy_folder(tmp_path):
    """Client entries of 4.6.1 name C:\\P6MCP\\p6mcp-server.exe: after the upgrade the link leads to the new folder."""
    legacy, target, alias = _legacy(tmp_path), _target(tmp_path), tmp_path / "P6MCP"
    if not _junction(alias, legacy):
        pytest.skip("this account cannot create a directory junction")
    assert relocate.ensure_install_alias(str(target), alias_path=str(alias), legacy=str(legacy)) == "replaced"
    assert os.path.samefile(str(alias), str(target))
    assert os.path.isfile(str(alias / "p6mcp-server.exe"))
    assert legacy.is_dir() and (legacy / "p6mcp-server.exe").is_file()  # the old folder itself was not harmed


@pytest.mark.skipif(not WINDOWS, reason="directory junctions are Windows only")
def test_ensure_install_alias_replaces_a_broken_link(tmp_path):
    legacy, target, alias = _legacy(tmp_path), _target(tmp_path), tmp_path / "P6MCP"
    dangling_target = tmp_path / "Gone"
    dangling_target.mkdir()
    if not _junction(alias, dangling_target):
        pytest.skip("this account cannot create a directory junction")
    os.rmdir(str(dangling_target))
    assert os.path.lexists(str(alias)) and not os.path.exists(str(alias))
    assert relocate.ensure_install_alias(str(target), alias_path=str(alias), legacy=str(legacy)) == "replaced"
    assert os.path.samefile(str(alias), str(target))


@pytest.mark.skipif(not WINDOWS, reason="directory junctions are Windows only")
def test_ensure_install_alias_never_steals_a_link_to_another_folder_or_a_real_folder(tmp_path):
    legacy, target, alias = _legacy(tmp_path), _target(tmp_path), tmp_path / "P6MCP"
    other = tmp_path / "AnotherProgram"
    other.mkdir()
    if not _junction(alias, other):
        pytest.skip("this account cannot create a directory junction")
    assert relocate.ensure_install_alias(str(target), alias_path=str(alias), legacy=str(legacy)) == "kept-other"
    assert os.path.samefile(str(alias), str(other))
    # a real folder named P6MCP belongs to the user
    alias2 = tmp_path / "P6MCP-real"
    alias2.mkdir()
    (alias2 / "notes.txt").write_text("mine", encoding="utf-8")
    assert relocate.ensure_install_alias(str(target), alias_path=str(alias2), legacy=str(legacy)) == "kept-real"
    assert (alias2 / "notes.txt").read_text(encoding="utf-8") == "mine"
    assert relocate.ensure_install_alias(str(tmp_path / "missing"), alias_path=str(tmp_path / "x")) == "failed"


# ---- client entries ----


def test_entry_references_matches_only_paths_inside_the_folder(tmp_path):
    legacy = str(tmp_path / "Programs" / "P6 MCP")
    inside = os.path.join(legacy, "p6mcp-server.exe")
    assert relocate.entry_references({"command": inside, "args": []}, [legacy]) is True
    assert relocate.entry_references({"command": inside.replace("\\", "/"), "args": []}, [legacy]) is True
    assert relocate.entry_references({"command": "node", "args": ["x.js", inside]}, [legacy]) is True
    assert relocate.entry_references({"command": os.path.join(legacy + "2", "p6mcp-server.exe")}, [legacy]) is False
    assert relocate.entry_references({"command": os.path.join(str(tmp_path / "Programs" / "PrimaPilot"),
                                                             "p6mcp-server.exe")}, [legacy]) is False
    assert relocate.entry_references({"url": "http://127.0.0.1:39217/mcp", "headers": {"Authorization": "Bearer x"}},
                                     [legacy]) is False
    assert relocate.entry_references(None, [legacy]) is False
    alias = str(tmp_path / "P6MCP")
    assert relocate.entry_references({"command": os.path.join(alias, "p6mcp-server.exe")}, [legacy, alias]) is True


def test_repair_entries_rewrites_only_outdated_entries_that_name_the_old_folder(tmp_path, monkeypatch):
    from p6mcp import clients

    legacy = str(tmp_path / "Programs" / "P6 MCP")
    alias = str(tmp_path / "P6MCP")
    ln = client_base.Launch(str(tmp_path / "Programs" / "PrimaPilot" / "p6mcp-server.exe"))
    statuses = [
        Status("old-direct", "Old direct", client_base.OUTDATED, "a.json",
               entry={"command": os.path.join(legacy, "p6mcp-server.exe"), "args": []}),
        Status("old-alias", "Old alias", client_base.OUTDATED, "b.json",
               entry={"command": os.path.join(alias, "p6mcp-server.exe"), "args": []}),
        Status("current", "Current", client_base.REGISTERED, "c.json", entry={"command": ln.command, "args": []}),
        Status("user-choice", "User choice", client_base.OUTDATED, "d.json",
               entry={"command": "npx", "args": ["-y", "own-p6-bridge"]}),
        Status("missing", "Missing", client_base.NOT_REGISTERED, "e.json"),
        Status("broken", "Broken", client_base.ERROR, "f.json", message="bad json"),
    ]
    registered = []

    class FakeAdapter:
        def __init__(self, cid):
            self.id = cid

        def register(self, ln=None, http=None):
            registered.append((self.id, ln.command))
            return {"changed": True, "backup": "bak"}

    monkeypatch.setattr(clients, "get", lambda cid: FakeAdapter(cid))
    out = relocate.repair_entries(legacy, alias_path=alias, ln=ln, scan=lambda ln=None: statuses)
    assert [item["client"] for item in out] == ["old-direct", "old-alias"]
    assert registered == [("old-direct", ln.command), ("old-alias", ln.command)]
    assert all(item["changed"] for item in out)


def test_repair_entries_keeps_going_when_one_client_file_fails(tmp_path, monkeypatch):
    from p6mcp import clients

    legacy = str(tmp_path / "Programs" / "P6 MCP")
    ln = client_base.Launch(str(tmp_path / "Programs" / "PrimaPilot" / "p6mcp-server.exe"))
    entry = {"command": os.path.join(legacy, "p6mcp-server.exe"), "args": []}
    statuses = [Status("bad", "Bad", client_base.OUTDATED, "a", entry=entry),
                Status("good", "Good", client_base.OUTDATED, "b", entry=entry)]

    class FakeAdapter:
        def __init__(self, cid):
            self.id = cid

        def register(self, ln=None, http=None):
            if self.id == "bad":
                raise OSError("file is read-only")
            return {"changed": True, "backup": "bak"}

    monkeypatch.setattr(clients, "get", lambda cid: FakeAdapter(cid))
    out = relocate.repair_entries(legacy, alias_path=str(tmp_path / "P6MCP"), ln=ln,
                                   scan=lambda ln=None: statuses)
    assert out[0]["client"] == "bad" and out[0]["changed"] is False and "read-only" in out[0]["error"]
    assert out[1] == {"client": "good", "changed": True, "backup": "bak"}


# ---- startup value ----


def test_repair_startup_rewrites_only_a_command_that_starts_from_the_legacy_folder(tmp_path):
    legacy = str(tmp_path / "Programs" / "P6 MCP")
    target = tmp_path / "Programs" / "PrimaPilot"
    calls = {}

    def enable(minimized=True):
        calls["minimized"] = minimized
        return '"new\\p6mcp-settings.exe" --minimized'

    old = f'"{os.path.join(legacy, "p6mcp-settings.exe")}" --minimized'
    new_cmd = '"new\\p6mcp-settings.exe" --minimized'
    assert relocate.repair_startup(legacy, current=lambda: old, enable=enable) == new_cmd
    assert calls == {"minimized": True}
    plain = f'"{os.path.join(legacy, "p6mcp-settings.exe")}"'
    assert relocate.repair_startup(legacy, current=lambda: plain, enable=enable)
    assert calls["minimized"] is False
    new = f'"{os.path.join(str(target), "p6mcp-settings.exe")}" --minimized'
    assert relocate.repair_startup(legacy, current=lambda: new, enable=enable) is None
    assert relocate.repair_startup(legacy, current=lambda: None, enable=enable) is None
    assert relocate.startup_points_to(None, legacy) is False
    assert relocate.startup_points_to(f'"{os.path.join(legacy + " 2", "p6mcp-settings.exe")}"', legacy) is False


# ---- the legacy folder ----


def test_remove_legacy_removes_only_a_prima_pilot_install_folder(tmp_path):
    current = _target(tmp_path)
    legacy = _legacy(tmp_path)
    assert relocate.remove_legacy(str(legacy), str(current)) == {"removed": True, "reason": "removed"}
    assert not legacy.exists()
    other = tmp_path / "Local" / "Programs" / "P6 MCP again"
    other.mkdir(parents=True)
    (other / "thesis.docx").write_text("keep", encoding="utf-8")
    assert relocate.remove_legacy(str(other), str(current)) == {"removed": False, "reason": "not-ours"}
    assert (other / "thesis.docx").is_file()
    assert relocate.remove_legacy(str(current), str(current)) == {"removed": False, "reason": "same"}
    assert relocate.remove_legacy(str(tmp_path / "gone"), str(current)) == {"removed": False, "reason": "absent"}


@pytest.mark.skipif(not WINDOWS, reason="directory junctions are Windows only")
def test_remove_legacy_never_follows_a_link(tmp_path):
    current = _target(tmp_path)
    real = tmp_path / "Real"
    real.mkdir()
    (real / "p6mcp-server.exe").write_bytes(b"MZ")
    link = tmp_path / "LinkedLegacy"
    if not _junction(link, real):
        pytest.skip("this account cannot create a directory junction")
    assert relocate.remove_legacy(str(link), str(current)) == {"removed": False, "reason": "link"}
    assert (real / "p6mcp-server.exe").is_file()


# ---- the whole step ----


@pytest.mark.skipif(not WINDOWS, reason="directory junctions are Windows only")
def test_migrate_moves_the_junction_repairs_the_startup_value_and_removes_the_old_folder(tmp_path, monkeypatch):
    legacy, target, alias = _legacy(tmp_path), _target(tmp_path), tmp_path / "P6MCP"
    if not _junction(alias, legacy):
        pytest.skip("this account cannot create a directory junction")
    called = {}
    monkeypatch.setattr(relocate, "repair_entries",
                        lambda legacy=None, alias_path=None, **kw: called.setdefault("repaired", [{"client": "codex"}]))

    def enable(minimized=True):
        called["startup"] = minimized
        return "new --minimized"

    old = f'"{os.path.join(str(legacy), "p6mcp-settings.exe")}" --minimized'
    report = relocate.migrate(str(target), str(legacy), str(alias), startup_current=lambda: old, startup_enable=enable)
    assert report["alias"] == "replaced" and os.path.samefile(str(alias), str(target))
    assert called["repaired"] == [{"client": "codex"}] and report["repaired"] == [{"client": "codex"}]
    assert called["startup"] is True and report["startup"] == "new --minimized"
    assert report["removed"] == {"removed": True, "reason": "removed"} and not legacy.exists()
    assert report["errors"] == []


def test_migrate_does_nothing_while_the_program_still_lives_in_the_legacy_folder(tmp_path, monkeypatch):
    legacy = _legacy(tmp_path)
    monkeypatch.setattr(relocate, "repair_entries", lambda *a, **k: pytest.fail("must not repair"))
    report = relocate.migrate(str(legacy), str(legacy), str(tmp_path / "P6MCP"))
    assert report["alias"] == "same" and report["removed"]["reason"] == "same" and report["repaired"] == []
    assert legacy.is_dir()


def test_migrate_without_legacy_folder_still_repairs_entries_and_keeps_the_link(tmp_path, monkeypatch):
    target = _target(tmp_path)
    monkeypatch.setattr(relocate, "repair_entries", lambda legacy=None, alias_path=None, **k: [])
    report = relocate.migrate(str(target), str(tmp_path / "no-such-legacy"), str(tmp_path / "P6MCP-alias"),
                              startup_current=lambda: None)
    assert report["removed"] == {"removed": False, "reason": "absent"}
    assert report["alias"] in ("created", "unsupported", "failed")


def test_setup_cli_migrate_prints_a_plain_report(monkeypatch, capsys):
    report = {"target": "C:\\n", "legacy": "C:\\o", "alias": "replaced",
              "repaired": [{"client": "codex", "changed": True}, {"client": "cursor", "changed": False}],
              "startup": "new --minimized", "removed": {"removed": True, "reason": "removed"}, "errors": ["alias"]}
    monkeypatch.setattr(relocate, "migrate", lambda: report)
    assert setup_cli.main(["migrate"]) == 0
    out = capsys.readouterr().out
    assert "alias: replaced" in out and "client codex: updated" in out and "client cursor: unchanged" in out
    assert "startup: updated" in out and "legacy folder: removed" in out and "note: alias" in out


def test_setup_cli_alias_prints_the_state(monkeypatch, capsys):
    monkeypatch.setattr(relocate, "ensure_install_alias", lambda: "created")
    assert setup_cli.main(["alias"]) == 0
    assert capsys.readouterr().out.strip() == "created"
    monkeypatch.setattr(relocate, "ensure_install_alias", lambda: "kept-real")
    assert setup_cli.main(["alias"]) == 0
    assert capsys.readouterr().out.strip() == ""
