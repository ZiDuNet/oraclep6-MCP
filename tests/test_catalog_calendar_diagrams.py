"""Resource, cost, enterprise and activity-context catalogs, calendar arithmetic, metadata and diagrams.

Uses the synthetic DEMO-A database (one 8 h calendar "Standard 5 day", holiday 2026-04-06,
data date 2026-03-02).  Catalog tables that the synthetic database does not seed are inserted
by the test itself with p6.sql so the query paths are exercised on real SQLite rows.
"""

import sqlite3

import pytest


def _sql(p6, *statements):
    con = sqlite3.connect(p6.db)
    try:
        for q in statements:
            con.execute(q)
        con.commit()
    finally:
        con.close()


def _ensure_table(p6, table, columns):
    """The synthetic schema is a subset; add an optional table when the test needs it."""
    existing = {r[1].lower() for r in p6.sql(f"PRAGMA table_info({table})")}
    if existing:
        return
    cols = ", ".join(f"{name} {kind}" for name, kind in columns)
    _sql(p6, f"CREATE TABLE {table} ({cols})")


def _calendar_id(p6):
    return p6.call("p6_list_calendars", project="DEMO-A")["rows"][0]["clndr_id"]


def test_resource_catalog_resources_roles_and_rates(p6):
    _sql(p6,
         "INSERT INTO RSRC (rsrc_id, rsrc_short_name, rsrc_name, rsrc_type) "
         "VALUES (901, 'ENG-1', 'Mechanical engineer', 'RT_Labor')",
         "INSERT INTO ROLES (role_id, role_short_name, role_name) VALUES (902, 'MECH', 'Mechanical')",
         "INSERT INTO ROLERATE (role_rate_id, role_id, cost_per_qty, start_date) "
         "VALUES (904, 902, 95.0, '2026-01-01 00:00:00')")
    res = p6.call("p6_resource_catalog", subject="resources", search="Mechanical")
    assert res["total"] == 1 and res["rows"][0]["rsrc_short_name"] == "ENG-1"
    assert res["rows"][0]["rsrc_name"] == "Mechanical engineer"
    roles = p6.call("p6_resource_catalog", subject="roles", search="MECH")
    assert roles["total"] == 1 and roles["rows"][0]["role_short_name"] == "MECH"
    role_rates = p6.call("p6_resource_catalog", subject="role_rates", limit=5)
    assert role_rates["total"] >= 1
    assert any(r.get("role_short_name") == "MECH" for r in role_rates["rows"])


def test_cost_catalog_accounts_periods_and_actuals(p6):
    _ensure_table(p6, "ACCOUNT", [("acct_id", "INTEGER PRIMARY KEY"), ("parent_acct_id", "INTEGER"),
                                  ("acct_short_name", "TEXT"), ("acct_name", "TEXT"), ("acct_descr", "TEXT"),
                                  ("delete_session_id", "INTEGER")])
    _ensure_table(p6, "FINDATES", [("fin_dates_id", "INTEGER PRIMARY KEY"), ("fin_dates_name", "TEXT"),
                                   ("start_date", "TEXT"), ("end_date", "TEXT"), ("fintmpl_id", "INTEGER"),
                                   ("delete_session_id", "INTEGER")])
    _ensure_table(p6, "TASKFIN", [("fin_dates_id", "INTEGER"), ("task_id", "INTEGER"), ("proj_id", "INTEGER"),
                                  ("act_work_cost", "REAL"), ("delete_session_id", "INTEGER")])
    _ensure_table(p6, "TRSRCFIN", [("fin_dates_id", "INTEGER"), ("taskrsrc_id", "INTEGER"), ("task_id", "INTEGER"),
                                   ("proj_id", "INTEGER"), ("act_cost", "REAL"), ("delete_session_id", "INTEGER")])
    _sql(p6,
         "INSERT INTO ACCOUNT (acct_id, acct_short_name, acct_name) VALUES (911, 'DIRECT', 'Direct cost')",
         "INSERT INTO FINDATES (fin_dates_id, fin_dates_name, start_date, end_date) "
         "VALUES (912, '2026-03', '2026-03-01', '2026-03-31')",
         "INSERT INTO TASKFIN (fin_dates_id, task_id, proj_id, act_work_cost) "
         "SELECT 912, task_id, proj_id, 500.0 FROM TASK WHERE task_code = 'A1010' AND proj_id = 2")
    accounts = p6.call("p6_cost_catalog", subject="cost_accounts", search="Direct")
    assert accounts["total"] == 1 and accounts["rows"][0]["acct_short_name"] == "DIRECT"
    periods = p6.call("p6_cost_catalog", subject="financial_periods", search="2026-03")
    assert periods["total"] == 1
    actuals = p6.call("p6_cost_catalog", subject="task_period_actuals", project="DEMO-A")
    assert actuals["total"] == 1 and actuals["rows"][0]["task_code"] == "A1010"
    assert actuals["rows"][0]["financial_period"] == "2026-03"
    empty = p6.call("p6_cost_catalog", subject="assignment_period_actuals", project="DEMO-A")
    assert empty["total"] == 0


def test_enterprise_catalog_currencies_obs_and_wbs(p6):
    _sql(p6, "INSERT INTO CURRTYPE (curr_id, curr_short_name) VALUES (921, 'CNY')")
    cur = p6.call("p6_enterprise_catalog", subject="currencies", search="CNY")
    assert cur["total"] == 1
    uom = p6.call("p6_enterprise_catalog", subject="units_of_measure", search="Tonne")
    assert uom["total"] == 0
    obs = p6.call("p6_enterprise_catalog", subject="obs")
    assert obs["total"] >= 1
    codes = p6.call("p6_enterprise_catalog", subject="project_codes", limit=5)
    assert "rows" in codes
    missing = p6.call("p6_enterprise_catalog", subject="wbs_budgets", project="DEMO-A")
    assert missing["total"] == 0


def test_activity_context_constraints_and_feedback(p6):
    _ensure_table(p6, "TASKFDBK", [("task_id", "INTEGER"), ("proj_id", "INTEGER"), ("task_fdbk", "TEXT"),
                                   ("delete_session_id", "INTEGER")])
    _sql(p6,
         "UPDATE TASK SET cstr_type = 'CS_MSO', cstr_date = '2026-02-15 08:00:00' "
         "WHERE task_code = 'A1030' AND proj_id = 2",
         "INSERT INTO TASKFDBK (task_id, proj_id, task_fdbk) "
         "SELECT task_id, proj_id, 'Check drawing revision' FROM TASK WHERE task_code = 'A1010' AND proj_id = 2")
    constraints = p6.call("p6_activity_context", subject="constraints", project="DEMO-A")
    row = next(r for r in constraints["rows"] if r["task_code"] == "A1030")
    assert row["hard"] is True and row["constraint_label"] == "Start On"
    assert row["stale_before_data_date"] is True
    feedback = p6.call("p6_activity_context", subject="feedback", project="DEMO-A", search="drawing")
    assert feedback["total"] == 1 and feedback["rows"][0]["task_code"] == "A1010"
    documents = p6.call("p6_activity_context", subject="documents", project="DEMO-A")
    assert documents["total"] == 0


def test_calendar_tools_count_add_and_compare(p6):
    cid = _calendar_id(p6)
    worked = p6.call("p6_calendar_workdays", calendar=cid, start="2026-04-06", end="2026-04-10")
    assert worked["working_days"] == 4 and worked["working_hours"] == 32
    assert worked["non_working_days"] == 1
    holiday = p6.call("p6_calendar_is_working_day", calendar=cid, date="2026-04-06")
    assert holiday["is_working_day"] is False and holiday["is_exception"] is True
    weekday = p6.call("p6_calendar_is_working_day", calendar=cid, date="2026-04-07")
    assert weekday["is_working_day"] is True and weekday["hours"] == 8
    added = p6.call("p6_calendar_add_workdays", calendar=cid, start="2026-04-03", days=2)
    assert added["result_date"] == "2026-04-07"
    same = p6.call("p6_compare_calendars", calendar_a=cid, calendar_b=cid)
    assert same["identical"] is True and same["workweek_differences"] == {}
    with pytest.raises(ValueError, match="Calendar not found"):
        p6.call("p6_compare_calendars", calendar_a=cid, calendar_b="no such calendar")


def test_metadata_tools_do_not_need_a_database(p6):
    explained = p6.call("p6_explain_field", table="TASK", field="early_start_date")
    assert explained["inferred"] is False and explained["parsed_as"] == "date"
    unknown = p6.call("p6_explain_field", table="TASK", field="made_up_field")
    assert unknown["inferred"] is True
    enums = p6.call("p6_enum_values", enum_name="task_type")
    assert enums["values"]["TT_Mile"] == "Start Milestone"
    every = p6.call("p6_enum_values")
    assert "task_type" in every["enums"] and len(every["enums"]) >= 5
    dictionary = p6.call("p6_data_dictionary")
    assert dictionary["tables"]["TASKPRED"] and dictionary["fields"]["task_code"]


def test_render_and_export_diagrams(p6, tmp_path):
    gantt = p6.call("p6_render_diagram", format="mermaid_gantt", project="DEMO-A", max_items=3)
    assert gantt["content"].startswith("gantt") and "dateFormat YYYY-MM-DD" in gantt["content"]
    assert gantt["truncated"] is True and gantt["warnings"]
    dot = p6.call("p6_render_diagram", format="graphviz_dot", project="DEMO-A", include_completed=False)
    assert dot["content"].startswith("digraph schedule {") and dot["content"].rstrip().endswith("}")
    assert "->" in dot["content"]
    ics = p6.call("p6_render_diagram", format="icalendar", project="DEMO-A")
    assert "BEGIN:VCALENDAR" in ics["content"] and "DTSTART;VALUE=DATE:" in ics["content"]
    target = tmp_path / "schedule.mmd"
    exported = p6.call("p6_export_diagram", format="mermaid_gantt", project="DEMO-A", path=str(target))
    assert exported["path"] == str(target) and target.is_file()
    with pytest.raises(ValueError, match="already exists"):
        p6.call("p6_export_diagram", format="mermaid_gantt", project="DEMO-A", path=str(target))
    replaced = p6.call("p6_export_diagram", format="mermaid_gantt", project="DEMO-A", path=str(target),
                       overwrite=True)
    assert replaced["bytes"] == target.stat().st_size
    with pytest.raises(ValueError, match="must end with"):
        p6.call("p6_export_diagram", format="graphviz_dot", project="DEMO-A", path=str(tmp_path / "x.mmd"))


def test_diagrams_survive_a_cyclic_wbs_parent_and_combine_dot_attributes(p6):
    _sql(p6,
         "UPDATE PROJWBS SET parent_wbs_id = 12 WHERE wbs_id = 11",
         "UPDATE TASKPRED SET pred_type = 'PR_SS', lag_hr_cnt = 8 WHERE task_pred_id = 201")
    gantt = p6.call("p6_render_diagram", format="mermaid_gantt", project="DEMO-A")
    assert "section DEMO-A.CON.ENG" in gantt["content"]
    dot = p6.call("p6_render_diagram", format="graphviz_dot", project="DEMO-A")
    assert 'n_A1000 -> n_A1010 [label="8h", style=dashed];' in dot["content"]


def test_calendar_invalid_inputs_are_refused(p6):
    cid = _calendar_id(p6)
    with pytest.raises(ValueError):
        p6.call("p6_calendar_workdays", calendar=cid, start="2026-04-10", end="2026-04-06")
    with pytest.raises(ValueError):
        p6.call("p6_calendar_add_workdays", calendar=cid, start="2026-04-03", days=-1)
    with pytest.raises(ValueError):
        p6.call("p6_calendar_is_working_day", calendar="no such calendar", date="2026-04-07")
    assert p6.call("p6_calendar_add_workdays", calendar=cid, start="2026-04-03", days=0)["result_date"] == "2026-04-03"


def test_diagram_escaping_and_invalid_format(p6):
    _sql(p6, "UPDATE TASK SET task_name = 'A; B, C\nline' WHERE task_code = 'A1000' AND proj_id = 2")
    ics = p6.call("p6_render_diagram", format="icalendar", project="DEMO-A")
    assert "SUMMARY:" in ics["content"] and "\\;" in ics["content"] and "\\," in ics["content"]
    assert "\\n" in ics["content"]
    with pytest.raises(ValueError, match="Diagram format"):
        p6.call("p6_render_diagram", format="svg", project="DEMO-A")


def test_catalog_pagination_search_and_sensitive_field_filter(p6):
    _sql(p6, "ALTER TABLE RSRC ADD COLUMN access_token TEXT",
         "INSERT INTO RSRC (rsrc_id, rsrc_short_name, rsrc_name, rsrc_type, access_token) "
         "VALUES (931, 'ENG-2', 'Mechanical planner', 'RT_Labor', 'secret-token')")
    page = p6.call("p6_resource_catalog", subject="resources", search="Mechanical",
                   offset=0, limit=1)
    assert page["total"] >= 1 and page["returned"] == 1
    assert all("access_token" not in row for row in page["rows"])
