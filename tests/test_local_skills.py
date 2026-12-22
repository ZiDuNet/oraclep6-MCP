"""Distribution-owned extension skills: validation, upgrade safety and Agent installation."""

import hashlib
import inspect
import json
import os

import pytest

from p6mcp import clients, config, local_skills, settings_logic, shop, skills


def test_removed_local_extension_stays_removed_until_reinstall_or_restore():
    data, _ = local_skills.install(config.validate({"core_skills_installed": True}))
    item = local_skills.items()[0]
    name = item["name"]
    removed = config.validate(settings_logic.remove_skill(data, name))
    assert not skills.pending_local(removed)
    assert shop.status(local_skills.install(removed)[0], item) == shop.AVAILABLE
    restored, _ = local_skills.install(removed, restore=True)
    assert shop.status(restored, item) == shop.INSTALLED and not restored["removed_local_skills"]
    reinstalled = shop.install(removed, item)
    assert shop.status(reinstalled, item) == shop.INSTALLED and not reinstalled["removed_local_skills"]
    assert removed["removed_local_skills"] == [name]


def test_cloud_catalog_recognizes_bundles_without_hiding_real_updates():
    from p6mcp import core_skills
    data, _ = core_skills.first_start(config.validate({}), index={"skills": []})
    for item in (core_skills.bundled(core_skills.names()[0]), local_skills.items()[0]):
        item.pop("sha256")
        payload = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        entry = dict(item, sha256=hashlib.sha256(payload).hexdigest())
        assert shop.status(data, entry) == shop.INSTALLED
        assert shop.status(data, dict(entry, sha256="changed")) == shop.UPDATE
        old = shop.installed_as(data, entry["name"])
        edited = settings_logic.put_skill(data, dict(old, template="Local edits"), old["name"])
        assert skills.edited(shop.installed_as(edited, entry["name"]))
        assert shop.status(edited, entry) == shop.INSTALLED
        updated = shop.install(edited, dict(entry, sha256="changed"))
        assert len(updated["custom_skills"]) == len(data["custom_skills"])


def test_local_bundle_is_valid_and_uses_real_tool_signatures(server):
    head = json.loads(open(os.path.join(local_skills.BUNDLE_DIR, local_skills.INDEX), encoding="utf-8").read())
    assert [row["name"] for row in head["skills"]] == local_skills.names()
    assert len(local_skills.names()) == 5  # four Chinese workflow extensions + plan-cn
    for item in local_skills.items():
        raw = open(os.path.join(local_skills.BUNDLE_DIR, item["name"] + ".json"), "rb").read()
        row = next(row for row in head["skills"] if row["name"] == item["name"])
        assert hashlib.sha256(raw).hexdigest() == row["sha256"]
        assert shop.check_shared(item) == []
        skill = skills.from_config(shop.to_stored(item))
        for path, text in skills.skill_files(skill).items():
            for tool, args in skills.tool_calls(text):
                parameters = inspect.signature(server.REGISTERED[tool]).parameters
                assert not set(skills.call_params(args)) - set(parameters), (item["name"], path, tool, args)
        assert shop.import_bytes(shop.export_bytes(item))["name"] == item["name"]


def test_local_skills_install_without_overwriting_user_work():
    data = config.validate({"core_skills_installed": True, "custom_skills": []})
    data, rep = local_skills.install(data)
    assert rep["installed"] == local_skills.names()
    assert config.validate(data) == data
    assert skills.pending_local(data) is False
    assert all(settings_logic.skill_source(row) == "local" for row in settings_logic.skill_rows(data))

    first = local_skills.names()[0]
    edited = dict(next(c for c in data["custom_skills"] if c["name"] == first), template="用户修改的工作流。")
    data = settings_logic.put_skill(data, edited, old_name=first)
    data = settings_logic.set_skill_enabled(data, first, False)
    kept, rep = local_skills.install(data)
    assert kept == data and rep["edited"] == [first]
    assert settings_logic.skill_source(settings_logic.skill_rows(kept)[0]) == "local_edited"

    restored, rep = local_skills.install(kept, restore=True)
    assert rep["updated"] == [first] and rep["kept"] == local_skills.names()[1:]
    row = next(c for c in restored["custom_skills"] if c["name"] == first)
    assert row["template"] == local_skills.bundled(first)["template"] and row["enabled"] is False


def test_existing_configuration_gets_extensions_and_agent_files(tmp_path, monkeypatch):
    from p6mcp import core_skills
    for var, sub in (("APPDATA", "Roaming"), ("LOCALAPPDATA", "Local"), ("USERPROFILE", "User")):
        (tmp_path / sub).mkdir()
        monkeypatch.setenv(var, str(tmp_path / sub))
    monkeypatch.setenv("P6MCP_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr("p6mcp.clients._running_names", lambda: set())
    data = config.validate({"core_skills_installed": True, "tool_profile": "full", "allow_writes": True})
    config.save(data)
    assert skills.pending_local(data)
    rep = core_skills.run_first_start(lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("offline")))
    assert rep["local"]["installed"] == local_skills.names()
    assert core_skills.run_first_start() is None
    adapter = clients.get("claude_code")
    result = adapter.install_skills("full", True)
    assert set(local_skills.names()) <= {name.removeprefix(skills.PREFIX) for name in result["written"]}
    for name in local_skills.names():
        path = os.path.join(adapter.skills_dir(), skills.PREFIX + name, "SKILL.md")
        text = open(path, encoding="utf-8").read()
        assert skills.MARKER in text and "description:" in text
    assert adapter.skills_state("full", True) == clients.SKILLS_INSTALLED


def test_local_skill_files_are_in_both_package_inputs():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pyproject = open(os.path.join(root, "pyproject.toml"), encoding="utf-8").read()
    spec = open(os.path.join(root, "packaging", "p6mcp.spec"), encoding="utf-8").read()
    assert '"data/local_skills/*.json"' in pyproject
    assert '"p6mcp", "data", "local_skills", "*.json"' in spec


def test_read_only_workflow_calls_run_on_synthetic_data(p6):
    summary = p6.call("p6_project_summary", project="DEMO-A")
    window = p6.call("p6_lookahead", project="DEMO-A", weeks=1, limit=100,
                     fields=["task_name", "status_code", "total_float_d"])
    progress = p6.call("p6_progress_check", project="DEMO-A", limit=100)
    portfolio = p6.call("p6_portfolio", eps="EPS-DEMO", limit=100)
    assert summary["project"]["project_id"] == "DEMO-A"
    assert window["data_date"] and window["next_offset"] is None
    assert "out_of_sequence" in progress and "status_checks" in progress
    assert [row["project"] for row in portfolio["rows"]] == ["DEMO-A"]
    for row in window["rows"]:
        detail = p6.call("p6_get_activity", project="DEMO-A", task_code=row["task_code"], detail="brief")
        assert detail["task_code"] == row["task_code"] and "predecessors" in detail
    assert p6.call("p6_edit_log", project="DEMO-A", limit=100)["rows"] == []


def test_xer_handover_read_only_path_and_option_import(p6, tmp_path):
    path = str(tmp_path / "handover.xer")
    p6.call("p6_export_xer", project="DEMO-A", path=path)
    inspected = p6.call("p6_inspect_xer", path=path, xer_project="DEMO-A", db_preview=False)
    assert inspected["projects"][0]["short_name"] == "DEMO-A" and inspected["preflight"]["errors"] == []
    options = p6.call("p6_schedule_options", xer_path=path, xer_project="DEMO-A")
    assert options["xer"]["has_schedoptions"]
    imported = p6.apply("p6_import_xer", path=path, xer_project="DEMO-A", new_short_name="DEMO-REVIEW",
                        eps="EPS-DEMO")
    assert imported["applied"] and imported["schedule_options"]["imported"]
    assert p6.call("p6_project_summary", project="DEMO-REVIEW")["project"]["project_id"] == "DEMO-REVIEW"
    assert p6.call("p6_list_wbs", project="DEMO-REVIEW")["total"] == 3
    read_back = p6.call("p6_schedule_options", project="DEMO-REVIEW", xer_path=path, xer_project="DEMO-A")
    original = {row["option"] for row in options["options"] if row["xer"] is not None}
    by_option = {row["option"]: row for row in read_back["options"]}
    assert all(by_option[option]["same"] is True for option in original)
    assert len(original) == 6  # five stored options and the normalized empty key activity
    defaults = [row for row in read_back["options"]
                if row["xer"] is None and row["db"] is not None and row["option"] != "levelprioritylist"]
    assert len(defaults) == 16 and all(row["same"] is False for row in defaults)
    assert any(row["option"] == "levelprioritylist" and row["same"] is None for row in read_back["options"])


def test_writes_off_hides_only_the_xer_extension():
    data, _rep = local_skills.install(config.validate({"core_skills_installed": True, "custom_skills": []}))
    # xer-handover imports an XER and plan-cn adds activities/pushes to EPPM: both need writes on.
    assert {s.name for s in skills.offered("full", False, data)} == set(local_skills.names()) - {
        "xer-handover", "plan-cn"}
    assert {s.name for s in skills.offered("full", True, data)} == set(local_skills.names())


def test_unedited_extension_upgrades_but_edited_one_is_kept(monkeypatch):
    data, _rep = local_skills.install(config.validate({"core_skills_installed": True, "custom_skills": []}))
    original = local_skills.items()[0]
    revised = dict(original, template=original["template"] + "\n新增核对步骤。", version=2, sha256="new-version")
    others = local_skills.items()[1:]
    monkeypatch.setattr(local_skills, "items", lambda: [revised] + others)
    assert skills.pending_local(data)
    data, rep = local_skills.install(data)
    assert rep["updated"] == [original["name"]]
    assert not skills.pending_local(data)
    data = settings_logic.put_skill(data, dict(data["custom_skills"][0], template="保留我的修改。"),
                                    old_name=original["name"])
    kept, rep = local_skills.install(data)
    assert rep["edited"] == [original["name"]] and kept["custom_skills"][0]["template"] == "保留我的修改。"
    assert not skills.pending_local(kept)


def test_invalid_local_source_is_rejected():
    source = {"source": {"bundle": "unknown", "version": 1}}
    with pytest.raises(config.ConfigError, match="source"):
        config.validate({"custom_skills": [dict(local_skills.stored(local_skills.items()[0]), **source)]})


def test_name_conflict_does_not_block_other_extensions():
    name = local_skills.names()[0]
    mine = {"name": name, "title": "我的同名技能", "description": "保留用户技能。",
            "args": [], "template": "不调用工具。", "files": [], "enabled": True}
    data, rep = local_skills.install(config.validate({"core_skills_installed": True, "custom_skills": [mine]}))
    assert rep["conflicts"] == [name] and rep["installed"] == local_skills.names()[1:]
    assert not skills.pending_local(data)
    data, rep = local_skills.install(data, restore=True)
    assert rep["conflicts"] == [name] and rep["kept"] == local_skills.names()[1:]
    assert next(c for c in data["custom_skills"] if c["name"] == name)["template"] == "不调用工具。"
