"""Editable XER workspaces: open, inspect, validate, edit, write, merge, filter, split.

The synthetic DEMO-SS225 XER comes from the shared fixture writer (cp1252, CRLF); the
workspace is a private copy in a temporary local-data folder, so the source file stays
byte-identical throughout.
"""

import hashlib
import os

import pytest

from p6mcp import xer_workspace


@pytest.fixture
def xer_file(tmp_path, monkeypatch):
    import make_demo as md
    monkeypatch.setattr(xer_workspace, "workspace_root", lambda: str(tmp_path / "workspaces"))
    path = tmp_path / "demo.xer"
    md.write_xer(str(path), md.project_tables(md.schedules(), False))
    return str(path)


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def test_xer_open_tables_validate_close(p6, xer_file, tmp_path):
    before = sha(xer_file)
    opened = p6.call("p6_xer_open", path=xer_file)
    wid = opened["workspace_id"]
    assert opened["encoding"] in ("cp1252", "utf-8")
    assert opened["tables"]["TASK"] == 214
    assert opened["validation"]["valid"] is True
    inventory = p6.call("p6_xer_tables", workspace_id=wid)
    assert inventory["table_count"] >= 8
    rows = p6.call("p6_xer_tables", workspace_id=wid, table="PROJECT",
                   fields=["proj_id", "proj_short_name"], limit=5)
    assert rows["rows"][0]["proj_short_name"] == "DEMO-SS225"
    assert p6.call("p6_xer_validate", workspace_id=wid)["error_count"] == 0
    closed = p6.call("p6_xer_close", workspace_id=wid)
    assert closed["closed"] is True
    assert sha(xer_file) == before
    with pytest.raises(ValueError):
        p6.call("p6_xer_tables", workspace_id=wid)


def test_xer_edit_dry_run_then_apply_and_write(p6, xer_file, tmp_path):
    wid = p6.call("p6_xer_open", path=xer_file)["workspace_id"]
    op = {"action": "update_activity", "project": "DEMO-SS225", "task_code": "MS-1000",
          "changes": {"task_name": "Notice to proceed (revised)"}}
    dry = p6.call("p6_xer_edit", workspace_id=wid, operations=[op])
    assert dry["dry_run"] is True
    assert dry["confirmation_token"]
    before = p6.call("p6_xer_tables", workspace_id=wid, table="TASK",
                     fields=["task_code", "task_name"])
    name = next(r["task_name"] for r in before["rows"] if r["task_code"] == "MS-1000")
    assert name == "Notice to proceed"
    applied = p6.call("p6_xer_edit", workspace_id=wid, operations=[op], dry_run=False,
                      confirmation_token=dry["confirmation_token"])
    assert applied["applied"] is True
    after = p6.call("p6_xer_tables", workspace_id=wid, table="TASK", fields=["task_code", "task_name"])
    assert next(r["task_name"] for r in after["rows"] if r["task_code"] == "MS-1000") == \
        "Notice to proceed (revised)"
    target = tmp_path / "out.xer"
    dryw = p6.call("p6_xer_write", workspace_id=wid, path=str(target))
    assert dryw["dry_run"] is True and not target.exists()
    wrote = p6.call("p6_xer_write", workspace_id=wid, path=str(target), dry_run=False,
                    confirmation_token=dryw["confirmation_token"])
    assert wrote["applied"] is True and target.exists()
    reopened = xer_workspace.read_document(str(target))
    names = {r["task_code"]: r["task_name"] for r in reopened.table("TASK").decoded_rows(
        ["task_code", "task_name"])}
    assert names["MS-1000"] == "Notice to proceed (revised)"
    p6.call("p6_xer_close", workspace_id=wid)


def test_xer_edit_refuses_unknown_field(p6, xer_file):
    wid = p6.call("p6_xer_open", path=xer_file)["workspace_id"]
    with pytest.raises(Exception, match="cannot be edited"):
        p6.call("p6_xer_edit", workspace_id=wid, operations=[
            {"action": "update_activity", "project": "DEMO-SS225", "task_code": "MS-1000",
             "changes": {"proj_id": 9}}])
    p6.call("p6_xer_close", workspace_id=wid)


def test_xer_transform_filter_and_merge(p6, xer_file, tmp_path):
    wid = p6.call("p6_xer_open", path=xer_file)["workspace_id"]
    out = tmp_path / "filtered.xer"
    dry = p6.call("p6_xer_transform", sources=[wid], mode="filter", output=str(out),
                  projects=["DEMO-SS225"])
    assert dry["dry_run"] is True
    res = p6.call("p6_xer_transform", sources=[wid], mode="filter", output=str(out),
                  projects=["DEMO-SS225"], dry_run=False, confirmation_token=dry["confirmation_token"])
    assert res["applied"] is True and out.exists()
    doc = xer_workspace.read_document(str(out))
    assert len(doc.table("PROJECT").rows) == 1
    merged_out = tmp_path / "merged.xer"
    drym = p6.call("p6_xer_transform", sources=[xer_file, xer_file], mode="merge",
                   output=str(merged_out))
    resm = p6.call("p6_xer_transform", sources=[xer_file, xer_file], mode="merge",
                   output=str(merged_out), dry_run=False, confirmation_token=drym["confirmation_token"])
    assert resm["applied"] is True
    merged = xer_workspace.read_document(str(merged_out))
    # Colliding primary keys were remapped, so both projects are present and valid.
    assert len(merged.table("PROJECT").rows) == 2
    assert resm["outputs"][0]["renamed_projects"] == [
        {"from": "DEMO-SS225", "to": "DEMO-SS225_2"}]
    assert xer_workspace.validate_document(merged)["valid"] is True
    p6.call("p6_xer_close", workspace_id=wid)


def test_xer_malformed_and_path_checks(xer_file, tmp_path):
    bad = tmp_path / "bad.xer"
    bad.write_text("not an xer file", encoding="utf-8")
    with pytest.raises(xer_workspace.XerWorkspaceError):
        xer_workspace.read_document(str(bad))
    with pytest.raises(xer_workspace.XerWorkspaceError):
        xer_workspace.load_manifest("../../etc/passwd")
    doc = xer_workspace.read_document(xer_file)
    # Chinese text round-trips in UTF-8 when the source encoding cannot hold it.
    table = doc.table("TASK")
    row = next(r for r in table.rows if table.value(r, "task_code") == "MS-1000")
    table.set(row, "task_name", "开工通知")
    raw, enc = doc.to_bytes("auto")
    assert enc == "utf-8"
    again = xer_workspace.XerDocument(doc.header, doc.tables, enc, doc.line_ending, doc.ends_with_newline,
                                      doc.unknown_records, doc.source_path)
    assert any(r["task_name"] == "开工通知" for r in again.table("TASK").decoded_rows(["task_name"]))


def test_xer_every_edit_action_and_relationship_lifecycle(p6, xer_file, tmp_path):
    wid = p6.call("p6_xer_open", path=xer_file)["workspace_id"]
    try:
        added = p6.call("p6_xer_edit", workspace_id=wid, operations=[
            {"action": "add_activity", "project": "DEMO-SS225", "task_code": "NEW-1",
             "task_name": "新作业", "wbs": "MS", "duration_hours": 16}])
        assert added["dry_run"] is True
        operations = [
            {"action": "add_activity", "project": "DEMO-SS225", "task_code": "NEW-1",
             "task_name": "新作业", "wbs": "MS", "duration_hours": 16},
            {"action": "set_progress", "project": "DEMO-SS225", "task_code": "NEW-1",
             "status_code": "TK_Active", "phys_complete_pct": 25, "remain_drtn_hr_cnt": 12},
            {"action": "add_relationship", "project": "DEMO-SS225", "predecessor": "NEW-1",
             "successor": "MS-1000", "rel_type": "PR_SS", "lag_hours": 4},
            {"action": "update_relationship", "project": "DEMO-SS225", "predecessor": "NEW-1",
             "successor": "MS-1000", "rel_type": "PR_SS", "new_type": "PR_FS", "lag_hours": -2},
            {"action": "update_activity", "project": "DEMO-SS225", "task_code": "NEW-1",
             "changes": {"task_name": "新作业（修订）"}},
            {"action": "update_assignment", "project": "DEMO-SS225", "task_code": "PM-1000",
             "resource": "DM-PM", "changes": {"target_qty": 48, "remain_qty": 12}},
        ]
        dry = p6.call("p6_xer_edit", workspace_id=wid, operations=operations)
        applied = p6.call("p6_xer_edit", workspace_id=wid, operations=operations, dry_run=False,
                          confirmation_token=dry["confirmation_token"])
        assert applied["applied"] is True and len(applied["changes"]) == 6
        new_rows = p6.call("p6_xer_tables", workspace_id=wid, table="TASK",
                           fields=["task_id", "task_code", "task_name", "status_code",
                                   "phys_complete_pct", "remain_drtn_hr_cnt"],
                           offset=200, limit=200)["rows"]
        names = {r["task_code"]: r for r in new_rows}
        assert names["NEW-1"]["task_name"] == "新作业（修订）"
        assert names["NEW-1"]["status_code"] == "TK_Active"
        assert float(names["NEW-1"]["phys_complete_pct"]) == 25
        pred_total = p6.call("p6_xer_tables", workspace_id=wid, table="TASKPRED",
                             fields=["task_pred_id"], limit=1)["total"]
        rels = p6.call("p6_xer_tables", workspace_id=wid, table="TASKPRED",
                       fields=["pred_task_id", "task_id", "pred_type", "lag_hr_cnt"],
                       offset=max(0, pred_total - 200), limit=200)["rows"]
        new_id = names["NEW-1"]["task_id"]
        first_tasks = p6.call("p6_xer_tables", workspace_id=wid, table="TASK",
                              fields=["task_id", "task_code"], limit=200)["rows"]
        ms_id = next(r["task_id"] for r in first_tasks if r["task_code"] == "PM-1000")
        rel = next(r for r in rels if str(r["pred_task_id"]) == str(new_id))
        assert str(rel["task_id"]) == "1"
        assert rel["pred_type"] == "PR_FS" and float(rel["lag_hr_cnt"]) == -2
        assignments = p6.call("p6_xer_tables", workspace_id=wid, table="TASKRSRC",
                              fields=["task_id", "rsrc_id", "target_qty", "remain_qty"],
                              limit=200)["rows"]
        resource_id = next(r["rsrc_id"] for r in p6.call(
            "p6_xer_tables", workspace_id=wid, table="RSRC",
            fields=["rsrc_id", "rsrc_short_name"], limit=100)["rows"]
            if r["rsrc_short_name"] == "DM-PM")
        assignment = next(r for r in assignments if str(r["task_id"]) == str(ms_id)
                          and str(r["rsrc_id"]) == str(resource_id))
        assert float(assignment["target_qty"]) == 48 and float(assignment["remain_qty"]) == 12
        delete_ops = [
            {"action": "delete_relationship", "project": "DEMO-SS225", "predecessor": "NEW-1",
             "successor": "MS-1000"},
            {"action": "delete_assignment", "project": "DEMO-SS225", "task_code": "PM-1000",
             "resource": "DM-PM"},
            {"action": "delete_activity", "project": "DEMO-SS225", "task_code": "NEW-1"},
        ]
        deleted = p6.call("p6_xer_edit", workspace_id=wid, operations=delete_ops)
        # Dry-run output still reports the planned removals; apply them and
        # check the removed activity and assignment are really gone.
        assert deleted["dry_run"] is True
        applied_delete = p6.call("p6_xer_edit", workspace_id=wid, operations=delete_ops,
                                 dry_run=False, confirmation_token=deleted["confirmation_token"])
        assert applied_delete["applied"] is True
        after_rows = p6.call("p6_xer_tables", workspace_id=wid, table="TASK",
                             fields=["task_code"], offset=200, limit=200)["rows"]
        assert all(r["task_code"] != "NEW-1" for r in after_rows)
        assignments = p6.call("p6_xer_tables", workspace_id=wid, table="TASKRSRC",
                              fields=["task_id", "rsrc_id"], limit=200)["rows"]
        assert all(not (str(r["task_id"]) == str(ms_id)
                        and str(r["rsrc_id"]) == str(resource_id)) for r in assignments)
        with pytest.raises(Exception, match="Edit 2 failed"):
            p6.call("p6_xer_edit", workspace_id=wid, operations=[
                {"action": "add_activity", "project": "DEMO-SS225", "task_code": "BAD-1",
                 "task_name": "bad", "wbs": "MS", "duration_hours": 8},
                {"action": "delete_activity", "project": "DEMO-SS225", "task_code": "NO-SUCH"}])
        after_bad = p6.call("p6_xer_tables", workspace_id=wid, table="TASK",
                            fields=["task_code"], offset=200, limit=200)["rows"]
        assert all(r["task_code"] != "BAD-1" for r in after_bad)
    finally:
        p6.call("p6_xer_close", workspace_id=wid)


def test_xer_filter_wbs_ids_and_split(p6, xer_file, tmp_path):
    wid = p6.call("p6_xer_open", path=xer_file)["workspace_id"]
    try:
        out = tmp_path / "wbs.xer"
        dry = p6.call("p6_xer_transform", sources=[wid], mode="filter", output=str(out),
                      projects=["DEMO-SS225"], wbs_ids=[8])
        assert dry["dry_run"] is True
        res = p6.call("p6_xer_transform", sources=[wid], mode="filter", output=str(out),
                      projects=["DEMO-SS225"], wbs_ids=[8], dry_run=False,
                      confirmation_token=dry["confirmation_token"])
        assert res["applied"] is True
        doc = xer_workspace.read_document(str(out))
        wbs = doc.table("PROJWBS")
        kept = {str(wbs.value(r, "wbs_id")) for r in wbs.rows}
        # The requested leaf plus its project root and ancestors survive.
        assert {"8", "4", "1"} <= kept
        assert "9" not in kept and "10" not in kept
        split_dir = tmp_path / "split"
        dry_split = p6.call("p6_xer_transform", sources=[xer_file], mode="split",
                            output=str(split_dir))
        assert dry_split["dry_run"] is True
        split_res = p6.call("p6_xer_transform", sources=[xer_file], mode="split",
                            output=str(split_dir), dry_run=False,
                            confirmation_token=dry_split["confirmation_token"])
        assert split_res["applied"] is True and len(split_res["outputs"]) == 1
        assert all(os.path.isfile(item["path"]) for item in split_res["outputs"])
    finally:
        p6.call("p6_xer_close", workspace_id=wid)


def test_xer_write_after_edit_reopens_utf8_chinese(p6, xer_file, tmp_path):
    wid = p6.call("p6_xer_open", path=xer_file)["workspace_id"]
    try:
        ops = [{"action": "update_activity", "project": "DEMO-SS225", "task_code": "MS-1000",
                "changes": {"task_name": "开工通知（中文）"}}]
        dry = p6.call("p6_xer_edit", workspace_id=wid, operations=ops)
        p6.call("p6_xer_edit", workspace_id=wid, operations=ops, dry_run=False,
                confirmation_token=dry["confirmation_token"])
        out = tmp_path / "edited.xer"
        dw = p6.call("p6_xer_write", workspace_id=wid, path=str(out))
        wr = p6.call("p6_xer_write", workspace_id=wid, path=str(out), dry_run=False,
                     confirmation_token=dw["confirmation_token"])
        assert wr["applied"] is True and wr["encoding"] == "utf-8"
        reopened = xer_workspace.read_document(str(out))
        row = next(r for r in reopened.table("TASK").decoded_rows(["task_code", "task_name"])
                   if r["task_code"] == "MS-1000")
        assert row["task_name"] == "开工通知（中文）"
    finally:
        p6.call("p6_xer_close", workspace_id=wid)


REAL_XER = r"C:\Users\wushuo\Desktop\历史项目\P6数据库\恒基消防施工总进度计划20180201.xer"


@pytest.mark.skipif(not os.path.isfile(REAL_XER), reason="the user's historical XER is not on this machine")
def test_real_historical_xer_gb18030_euro_byte_and_filter(p6, tmp_path):
    """A real P6 6.1 export: CP936 text with a standalone 0x80 euro byte, five
    projects and WBS rows but no activity tables.  It must open, validate and
    filter without touching the source file."""
    before = sha(REAL_XER)
    opened = p6.call("p6_xer_open", path=REAL_XER)
    assert opened["encoding"] == "gb18030"
    assert opened["tables"]["PROJECT"] == 5
    assert opened["validation"]["valid"] is True
    wid = opened["workspace_id"]
    try:
        inventory = p6.call("p6_xer_tables", workspace_id=wid)
        names = {item["table"]: item["rows"] for item in inventory["items"]}
        assert names["PROJWBS"] == 273
        wbs = p6.call("p6_xer_tables", workspace_id=wid, table="PROJWBS",
                      fields=["proj_id", "wbs_name"], limit=3)
        assert wbs["rows"][0]["wbs_name"]
        out = tmp_path / "one_project.xer"
        dry = p6.call("p6_xer_transform", sources=[wid], mode="filter", output=str(out), projects=["1"])
        applied = p6.call("p6_xer_transform", sources=[wid], mode="filter", output=str(out), projects=["1"],
                          dry_run=False, confirmation_token=dry["confirmation_token"])
        assert applied["applied"] is True
        filtered = xer_workspace.read_document(str(out))
        assert len(filtered.table("PROJECT").rows) == 1
        assert len(filtered.table("PROJWBS").rows) == 13
        assert filtered.table("PROJECT").value(filtered.table("PROJECT").rows[0], "proj_short_name") == "1"
    finally:
        p6.call("p6_xer_close", workspace_id=wid)
    assert sha(REAL_XER) == before
