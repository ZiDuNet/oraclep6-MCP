"""WBS nodes added, changed, moved and deleted in the local database: p6_create_wbs, p6_update_wbs and
p6_delete_wbs (DEMO-A: project node wbs_id 10 'DEMO-A' 'Demo project A', children 11 'ENG' 'Engineering' and
12 'CON' 'Construction' with seq_num 1 and 2; NEXTKEY projwbs_wbs_id = 50)."""

from __future__ import annotations

import sqlite3

import pytest

from conftest import fingerprint
from p6mcp import policy

COLS = ("wbs_id", "proj_id", "parent_wbs_id", "wbs_short_name", "wbs_name", "seq_num", "proj_node_flag",
        "status_code", "obs_id", "sum_data_flag", "guid", "create_date", "create_user")


def nodes(p6) -> list[dict]:
    return [dict(zip(COLS, r, strict=True)) for r in p6.sql(
        f"SELECT {', '.join(COLS)} FROM PROJWBS WHERE proj_id = 2 ORDER BY wbs_id")]


def node(p6, wid: int):
    return next((n for n in nodes(p6) if n["wbs_id"] == wid), None)


def log(p6, tool: str) -> list[dict]:
    return [e for e in p6.s._log_entries() if e.get("tool") == tool]


def test_create_wbs_nodes(p6):
    before = p6.hash()
    items = [
        {"wbs_code": "DES", "wbs_name": "Design"},  # the project node by default
        {"wbs_code": "DES-CIV", "wbs_name": "Civil design", "parent": "DEMO-A.DES"},  # absolute code, added above
        {"wbs_code": "PRO", "wbs_name": "Procurement", "parent": "Engineering", "sequence": 5},  # by WBS name
        {"wbs_code": "PIP", "wbs_name": "Piping", "parent": "DES"},  # relative code of the new node
    ]
    dry = p6.call("p6_create_wbs", project="DEMO-A", items=items)
    assert dry["dry_run"] and not dry["would_refuse"] and dry["confirmation_token"], dry
    assert p6.hash() == before  # a dry run writes nothing
    assert dry["would_do"] == [
        "Add 4 WBS nodes to DEMO-A",
        "  Add WBS DEMO-A.DES 'Design' under DEMO-A (wbs_id 50)",
        "  Add WBS DEMO-A.DES.DES-CIV 'Civil design' under DEMO-A.DES (wbs_id 51)",
        "  Add WBS DEMO-A.ENG.PRO 'Procurement' under DEMO-A.ENG (wbs_id 52)",
        "  Add WBS DEMO-A.DES.PIP 'Piping' under DEMO-A.DES (wbs_id 53)",
    ]
    rep = dry["items"]
    assert [x["ok"] for x in rep] == [True] * 4
    assert rep[0]["wbs_id"] == 50 and rep[0]["wbs_code"] == "DEMO-A.DES" and rep[0]["sequence"] == 12
    # default sequence: after the last brother (ENG 1, CON 2 -> 12); under the new node: 10, then 20
    assert rep[1]["sequence"] == 10 and rep[1]["parent_wbs_code"] == "DEMO-A.DES"
    assert rep[2]["sequence"] == 5 and rep[2]["wbs_id"] == 52 and rep[2]["parent_wbs_code"] == "DEMO-A.ENG"
    assert rep[3]["sequence"] == 20 and rep[3]["parent_wbs_code"] == "DEMO-A.DES"
    assert dry["summaries_stale"]["stale"] is False
    assert dry["next"].startswith("Show this plan to the user. Only after their explicit yes, call p6_create_wbs "
                                  "again") and 'confirmation_text="' not in dry["next"]  # a write, not a delete
    assert len(nodes(p6)) == 3  # untouched

    res = p6.apply("p6_create_wbs", project="DEMO-A", items=items)
    assert res["applied"] and res["done"][:len(dry["would_do"])] == dry["would_do"]
    assert res["done"][-1].startswith("Backup: ") and res["done"][-1].endswith(".db")
    assert res["next"] == ("WBS rollups (p6_list_wbs) show the new nodes at once. Add activities under them with "
                           "p6_add_activities (wbs=...); the nodes themselves need no F9.")
    assert "stale_projects" not in res  # adding nodes moves no date
    parent = node(p6, 10)
    des = node(p6, 50)
    assert (des["proj_id"], des["parent_wbs_id"], des["wbs_short_name"], des["wbs_name"], des["seq_num"]) == (
        2, 10, "DES", "Design", 12)
    assert (des["proj_node_flag"], des["status_code"], des["obs_id"]) == (
        "N", parent["status_code"], parent["obs_id"])
    assert des["sum_data_flag"] == "Y"  # the project node leaves it empty: the P6 default
    assert len(des["guid"]) > 0 and des["create_date"] and des["create_user"]
    assert (node(p6, 51)["parent_wbs_id"], node(p6, 51)["seq_num"]) == (50, 10)
    assert (node(p6, 52)["parent_wbs_id"], node(p6, 52)["seq_num"]) == (11, 5)
    assert (node(p6, 53)["parent_wbs_id"], node(p6, 53)["seq_num"]) == (50, 20)
    assert p6.sql("SELECT key_seq_num FROM NEXTKEY WHERE lower(key_name) = 'projwbs_wbs_id'") == [(54,)]
    es = log(p6, "p6_create_wbs")
    assert [e["operation"] for e in es] == ["add_wbs"] * 4 and len({e["commit"] for e in es}) == 1
    assert es[0]["keys"] == {"wbs_id": 50, "wbs_short_name": "DES", "wbs_name": "Design", "parent_wbs_id": 10}
    assert es[0]["before"] is None and es[0]["after"] == {
        "wbs_short_name": "DES", "wbs_name": "Design", "parent_wbs_id": 10, "seq_num": 12}
    assert es[0]["project"] == "DEMO-A" and es[0]["table"] == "PROJWBS"

    # p6_list_wbs shows the new nodes in P6 order (pre-order, brothers by seq_num)
    tree = p6.call("p6_list_wbs", project="DEMO-A")
    assert [(r["wbs_code"], r["depth"], r["wbs_name"]) for r in tree["rows"]] == [
        ("DEMO-A", 0, "Demo project A"), ("DEMO-A.ENG", 1, "Engineering"), ("DEMO-A.ENG.PRO", 2, "Procurement"),
        ("DEMO-A.CON", 1, "Construction"), ("DEMO-A.DES", 1, "Design"), ("DEMO-A.DES.DES-CIV", 2, "Civil design"),
        ("DEMO-A.DES.PIP", 2, "Piping")]
    # activities go under a new node
    added = p6.apply("p6_add_activities", project="DEMO-A", items=[
        {"task_code": "N200", "task_name": "Civil drawings", "wbs": "DEMO-A.DES.DES-CIV", "original_days": 3}])
    assert added["applied"] and p6.sql("SELECT wbs_id FROM TASK WHERE task_code = 'N200'") == [(51,)]
    tree = p6.call("p6_list_wbs", project="DEMO-A")
    assert next(r for r in tree["rows"] if r["wbs_code"] == "DEMO-A.DES.DES-CIV")["rollup"]["activities"] == 1
    assert next(r for r in tree["rows"] if r["wbs_code"] == "DEMO-A")["rollup"]["activities"] == 8


@pytest.mark.parametrize("item,message", [
    ({"wbs_code": "ENG", "wbs_name": "Taken"}, "WBS code 'ENG' is already used under DEMO-A in DEMO-A"),
    ({"wbs_code": "eng", "wbs_name": "Taken twice"}, "WBS code 'eng' is already used under DEMO-A in DEMO-A"),
    ({"wbs_code": "X.1", "wbs_name": "Separator"}, "WBS code 'X.1' contains the name separator '.'"),
    ({"wbs_code": "X" * 41, "wbs_name": "Too long"}, "wbs_code has 41 characters, P6 takes at most 40"),
    ({"wbs_code": "OK", "wbs_name": "N" * 101}, "wbs_name has 101 characters, P6 takes at most 100"),
    ({"wbs_code": "OK", "wbs_name": "  "}, "wbs_name is required"),
    ({"wbs_code": "", "wbs_name": "No code"}, "wbs_code is required"),
    ({"wbs_code": "OK", "wbs_name": "Tab\there"}, "wbs_name 'Tab\\there': no tabs or line breaks"),
    ({"wbs_code": "OK", "wbs_name": "Line\nbreak"}, "wbs_name 'Line\\nbreak': no tabs or line breaks"),
    ({"wbs_code": "OK", "wbs_name": "Bad key", "colour": "red"}, "unknown key(s) ['colour']; allowed: ['parent', "
     "'sequence', 'wbs_code', 'wbs_name']"),
    ({"wbs_code": "OK", "wbs_name": "Bad seq", "sequence": -1}, "sequence must be a whole number 0 or more"),
    ({"wbs_code": "OK", "wbs_name": "Bad seq", "sequence": 1.5}, "sequence must be a whole number 0 or more"),
    ({"wbs_code": "OK", "wbs_name": "Bad seq", "sequence": True}, "sequence must be a whole number 0 or more"),
    ({"wbs_code": "OK", "wbs_name": "No parent", "parent": "NOPE"}, "WBS 'NOPE' not found in DEMO-A; WBS codes: "
     "['DEMO-A', 'DEMO-A.ENG', 'DEMO-A.CON', 'DEMO-A.GOOD']"),  # GOOD, added earlier in this call, is there
    ("not an object", "an item must be an object with wbs_code and wbs_name"),
])
def test_create_refusals_are_all_or_nothing(p6, item, message):
    before = p6.hash()
    good = {"wbs_code": "GOOD", "wbs_name": "Good node"}
    dry = p6.call("p6_create_wbs", project="DEMO-A", items=[good, item])
    assert dry["dry_run"] and dry["would_refuse"] is True
    assert dry["items"][0]["ok"] is True and dry["items"][0]["wbs_id"] == 50
    assert dry["items"][1]["ok"] is False and dry["items"][1]["error"].startswith(message), dry["items"][1]
    assert "confirmation_token" not in dry  # no token for a plan that would be refused
    assert dry["refuse_reasons"] == ["1 of 2 item(s) cannot be applied (see items): nothing is written"]
    assert dry["next"] == ("The apply (dry_run=false) would be refused: 1 of 2 item(s) cannot be applied (see items): "
                           "nothing is written")
    res = p6.s.p6_create_wbs(project="DEMO-A", items=[good, item], confirm=True)  # direct call: no token needed
    assert res["applied"] is False and res["items"] == dry["items"]
    assert res["error"] == "1 of 2 item(s) cannot be applied (see items): nothing is written (all or nothing)."
    assert p6.hash() == before and len(nodes(p6)) == 3 and not log(p6, "p6_create_wbs")


def test_create_wbs_edge_cases(p6):
    # a WBS ID is unique among brothers only: ENG's code is free under CON and under a new node
    res = p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "ENG", "wbs_name": "Engineering under construction", "parent": "DEMO-A.CON"}])
    assert res["applied"] and res["items"][0]["wbs_id"] == 50 and res["items"][0]["wbs_code"] == "DEMO-A.CON.ENG"
    # a WBS name may repeat (only codes are unique among brothers)
    res = p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "ENG2", "wbs_name": "Engineering", "parent": "DEMO-A.CON"}])
    assert res["applied"] and res["items"][0]["wbs_code"] == "DEMO-A.CON.ENG2"
    # two nodes with one code in one call: the second is refused (the first is already in the tree)
    dry = p6.call("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "DUP", "wbs_name": "First"}, {"wbs_code": "dup", "wbs_name": "Second"}])
    assert dry["would_refuse"] and dry["items"][0]["ok"] and not dry["items"][1]["ok"]
    # an empty list is refused, nothing is written
    dry = p6.call("p6_create_wbs", project="DEMO-A", items=[])
    assert dry["would_refuse"] and dry["refuse_reasons"] == ["no items"] and "confirmation_token" not in dry
    res = p6.s.p6_create_wbs(project="DEMO-A", items=[], confirm=True)
    assert res["applied"] is False and res["error"] == "no items (all or nothing)." and res["items"] == []
    assert [n["wbs_id"] for n in nodes(p6)] == [10, 11, 12, 50, 51]
    with pytest.raises(ValueError, match="Project not found: NOPE"):
        p6.call("p6_create_wbs", project="NOPE", items=[{"wbs_code": "A", "wbs_name": "A"}])
    with pytest.raises(ValueError, match="items: a list of objects"):
        p6.call("p6_create_wbs", project="DEMO-A", items="DES")


def test_create_refuses_a_project_without_project_node(p6):
    con = sqlite3.connect(p6.db)
    con.execute("UPDATE PROJWBS SET proj_node_flag = 'N' WHERE wbs_id = 10")
    con.commit()
    con.close()
    with pytest.raises(ValueError, match="DEMO-A has no project WBS node: P6 cannot hold a WBS there"):
        p6.call("p6_create_wbs", project="DEMO-A", items=[{"wbs_code": "DES", "wbs_name": "Design"}])


def test_update_wbs_nodes(p6):
    # prefix: add DES (50) under the project node and DES-CIV (51) under DES
    res = p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "DES", "wbs_name": "Design"},
        {"wbs_code": "DES-CIV", "wbs_name": "Civil design", "parent": "DES"}])
    assert res["applied"]
    before = p6.hash()
    items = [
        {"wbs": "DEMO-A.DES", "wbs_name": "Detailed design"},  # by code
        {"wbs": "DES.DES-CIV", "wbs_code": "CIV", "sequence": 3},  # relative code: rename the WBS ID, new sequence
        {"wbs": "DES", "parent": "DEMO-A.ENG"},  # move DES (with its subtree) under ENG
    ]
    dry = p6.call("p6_update_wbs", project="DEMO-A", items=items)
    assert dry["dry_run"] and not dry["would_refuse"] and dry["confirmation_token"], dry
    assert p6.hash() == before
    assert dry["would_do"] == [
        "Change 3 WBS nodes in DEMO-A",
        "  Change WBS DEMO-A.DES: wbs_name 'Design' -> 'Detailed design'",
        "  Change WBS DEMO-A.DES.DES-CIV: wbs_short_name 'DES-CIV' -> 'CIV', seq_num 10 -> 3",
        "  Change WBS DEMO-A.DES: parent_wbs_id 10 -> 11",
    ]
    rep = dry["items"]
    assert [x["ok"] for x in rep] == [True] * 3
    assert rep[0]["wbs_code"] == "DEMO-A.DES" and rep[0]["wbs_name"] == "Detailed design"
    assert rep[1]["wbs_code"] == "DEMO-A.DES.CIV" and rep[1]["wbs_short_name"] == "CIV"
    assert rep[2]["wbs_code"] == "DEMO-A.ENG.DES" and rep[2]["parent_wbs_code"] == "DEMO-A.ENG"
    assert dry["schedule_effect"] == ("Dates do not depend on the WBS here (no WBS summary activity spans the old or "
                                       "the new parent): no F9 needed.")
    res = p6.call("p6_update_wbs", project="DEMO-A", items=items, dry_run=False,
                  confirmation_token=dry["confirmation_token"])
    assert res["applied"] and res["done"][:len(dry["would_do"])] == dry["would_do"]
    assert res["done"][-1].startswith("Backup: ")
    assert "stale_projects" not in res and res["summaries_stale"]["stale"] is False
    assert res["schedule_effect"] == dry["schedule_effect"]
    assert res["next"] == ("Open P6 to see the WBS in its new place. " + dry["schedule_effect"] + " WBS rollups "
                           "(p6_list_wbs) follow at once; P6's summary tables only after Tools > Summarize.")
    des = node(p6, 50)
    assert (des["parent_wbs_id"], des["wbs_name"], des["wbs_short_name"]) == (11, "Detailed design", "DES")
    civ = node(p6, 51)
    assert (civ["parent_wbs_id"], civ["wbs_short_name"], civ["wbs_name"], civ["seq_num"]) == (50, "CIV", "Civil design",
                                                                                               3)
    tree = p6.call("p6_list_wbs", project="DEMO-A")
    assert [r["wbs_code"] for r in tree["rows"]] == ["DEMO-A", "DEMO-A.ENG", "DEMO-A.ENG.DES", "DEMO-A.ENG.DES.CIV",
                                                     "DEMO-A.CON"]
    es = log(p6, "p6_update_wbs")
    assert [e["operation"] for e in es] == ["update_wbs"] * 3 and len({e["commit"] for e in es}) == 1
    assert es[0]["before"] == {"wbs_name": "Design"} and es[0]["after"] == {"wbs_name": "Detailed design"}
    assert es[0]["keys"] == {"wbs_id": 50, "wbs_short_name": "DES", "wbs_name": "Detailed design",
                             "parent_wbs_id": 10}
    assert es[2]["before"] == {"parent_wbs_id": 10} and es[2]["after"] == {"parent_wbs_id": 11}
    assert es[2]["keys"]["parent_wbs_id"] == 11
    assert p6.sql("SELECT key_seq_num FROM NEXTKEY WHERE lower(key_name) = 'projwbs_wbs_id'") == [(52,)]


def test_update_wbs_refusals(p6):
    res = p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "DES", "wbs_name": "Design"},
        {"wbs_code": "DES-CIV", "wbs_name": "Civil design", "parent": "DES"}])
    assert res["applied"]
    con = sqlite3.connect(p6.db)
    con.execute("INSERT INTO PROJWBS (wbs_id, proj_id, parent_wbs_id, wbs_short_name, wbs_name, seq_num, "
                "proj_node_flag) VALUES (60, 2, 10, 'OPS', 'Operations', 20, 'N')")
    con.commit()
    con.close()
    cases = [
        ("DES", "an item must be an object with wbs and what to change"),
        ({"wbs": "DEMO-A.DES", "wbs_name": "Design"}, "Nothing to change: WBS DEMO-A.DES already has these values."),
        ({"wbs": "DEMO-A.DES", "sequence": 12}, "Nothing to change: WBS DEMO-A.DES already has these values."),
        ({"wbs": "DEMO-A.DES", "parent": "DES"}, "WBS DEMO-A.DES cannot move under itself or under one of its own "
         "descendants (DEMO-A.DES)"),
        ({"wbs": "DEMO-A.DES", "parent": "DEMO-A.DES.DES-CIV"}, "WBS DEMO-A.DES cannot move under itself or under one "
         "of its own descendants (DEMO-A.DES.DES-CIV)"),
        ({"wbs": "DEMO-A", "wbs_name": "Renamed"}, "WBS 'DEMO-A' is the project node: it cannot be changed or deleted "
         "here. Name a WBS node below it."),
        ({"wbs": "DEMO-A.DES", "parent": "DEMO-A", "wbs_code": "CON"}, "WBS code 'CON' is already used under DEMO-A "
         "in DEMO-A: a WBS ID is unique among brothers."),
        ({"wbs": "DEMO-A.DES", "wbs_code": "ENG"}, "WBS code 'ENG' is already used under DEMO-A in DEMO-A: a WBS ID "
         "is unique among brothers."),
        ({"wbs": "DEMO-A.DES", "wbs_code": "A.B"}, "WBS code 'A.B' contains the name separator '.'"),
        ({"wbs": "DEMO-A.DES", "wbs_name": ""}, "wbs_name is required"),
        ({"wbs": "DEMO-A.DES", "wbs_name": "X" * 101}, "wbs_name has 101 characters, P6 takes at most 100"),
        ({"wbs": "DEMO-A.DES", "sequence": "5"}, "sequence must be a whole number 0 or more"),
        ({"wbs": "DEMO-A.DES", "colour": "red"}, "unknown key(s) ['colour']; allowed: ['parent', 'sequence', 'wbs', "
         "'wbs_code', 'wbs_name']"),
        ({"wbs": "NOPE", "wbs_name": "x"}, "WBS 'NOPE' not found in DEMO-A; WBS codes: ['DEMO-A', 'DEMO-A.ENG', "
         "'DEMO-A.CON', 'DEMO-A.DES', 'DEMO-A.DES.DES-CIV', 'DEMO-A.OPS']"),
    ]
    for item, message in cases:
        before = p6.hash()
        dry = p6.call("p6_update_wbs", project="DEMO-A", items=[
            {"wbs": "DEMO-A.OPS", "wbs_name": "Operations renamed"}, item])
        assert dry["dry_run"] and dry["would_refuse"], (item, dry)
        assert dry["items"][0]["ok"] is True, (item, dry["items"][0])
        assert dry["items"][1]["ok"] is False and dry["items"][1]["error"].startswith(message), (item, dry["items"][1])
        assert "confirmation_token" not in dry
        res = p6.s.p6_update_wbs(project="DEMO-A", items=[{"wbs": "DEMO-A.OPS", "wbs_name": "Operations renamed"},
                                                            item], confirm=True)
        assert res["applied"] is False and res["error"].startswith("1 of 2 item(s) cannot be applied")
        assert p6.hash() == before, item
    assert node(p6, 60)["wbs_name"] == "Operations" and node(p6, 50)["wbs_name"] == "Design"
    assert not log(p6, "p6_update_wbs")

    # a unique WBS name works as well as a code; a name used twice in the project is refused
    res = p6.apply("p6_update_wbs", project="DEMO-A", items=[{"wbs": "Operations", "sequence": 30}])
    assert res["applied"] and node(p6, 60)["seq_num"] == 30
    res = p6.apply("p6_update_wbs", project="DEMO-A", items=[{"wbs": "DES", "wbs_name": "Engineering"}])
    assert res["applied"] and node(p6, 50)["wbs_name"] == "Engineering"  # now two nodes are named Engineering
    dry = p6.call("p6_update_wbs", project="DEMO-A", items=[{"wbs": "Engineering", "sequence": 1}])
    assert dry["would_refuse"] and dry["items"][0]["error"] == (
        "Several WBS nodes of DEMO-A match 'Engineering': ['DEMO-A.ENG', 'DEMO-A.DES']; give the WBS code.")


def test_update_wbs_move_with_a_wbs_summary_activity(p6):
    # a WBS summary activity in CON (wbs_id 12): moving a node into CON (or out of it) needs F9 for it
    con = sqlite3.connect(p6.db)
    con.execute("INSERT INTO TASK (task_id, proj_id, wbs_id, clndr_id, task_type, status_code, task_code, task_name) "
                "VALUES (190, 2, 12, 1, 'TT_WBS', 'TK_NotStart', 'S1000', 'Construction summary')")
    con.commit()
    con.close()
    res = p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "DES", "wbs_name": "Design"},
        {"wbs_code": "DES-CIV", "wbs_name": "Civil design", "parent": "DES"}])
    assert res["applied"]
    # inside ENG's subtree: no summary spans ENG
    ok = p6.apply("p6_update_wbs", project="DEMO-A", items=[{"wbs": "DES", "sequence": 9}])
    assert ok["applied"] and ok["schedule_effect"].startswith("Dates do not depend on the WBS here")
    # a rename never needs F9
    dry = p6.call("p6_update_wbs", project="DEMO-A", items=[{"wbs": "DES", "wbs_name": "Detailed design"}])
    assert dry["schedule_effect"].startswith("Dates do not depend on the WBS here")
    assert not any("WBS summary activities" in line for line in dry["would_do"])
    # CON holds the summary activity: a node moved under CON brings its subtree into the summary's span
    dry = p6.call("p6_update_wbs", project="DEMO-A", items=[{"wbs": "DEMO-A.DES", "parent": "Construction"}])
    assert dry["dry_run"] and not dry["would_refuse"], dry
    assert dry["would_do"][1] == ("  Change WBS DEMO-A.DES: parent_wbs_id 10 -> 12; WBS summary activities to "
                                  "reschedule: S1000")
    assert dry["items"][0]["wbs_summaries"] == ["S1000"] and dry["items"][0]["wbs_code"] == "DEMO-A.CON.DES"
    assert dry["summaries_stale"]["stale"] is False
    eff = "A WBS summary activity sits above the old or the new parent: press F9 in P6 to reschedule it."
    assert dry["schedule_effect"] == eff
    res = p6.call("p6_update_wbs", project="DEMO-A", items=[{"wbs": "DEMO-A.DES", "parent": "Construction"}],
                  dry_run=False, confirmation_token=dry["confirmation_token"])
    assert res["applied"] and res["stale_projects"] == ["DEMO-A"] and res["schedule_effect"] == eff
    assert res["next"] == ("Open P6 to see the WBS in its new place. " + eff + " WBS rollups (p6_list_wbs) follow "
                           "at once; P6's summary tables only after Tools > Summarize.")
    assert node(p6, 50)["parent_wbs_id"] == 12 and node(p6, 51)["parent_wbs_id"] == 50
    # moving it back out of CON still touches the summary's span
    dry = p6.call("p6_update_wbs", project="DEMO-A", items=[{"wbs": "DEMO-A.CON.DES", "parent": "DEMO-A"}])
    assert dry["items"][0]["wbs_summaries"] == ["S1000"] and dry["schedule_effect"] == eff
    # moving a node that holds the summary activity itself: the summary stays in CON, no other change
    res = p6.call("p6_update_wbs", project="DEMO-A", items=[{"wbs": "DEMO-A.CON.DES", "parent": "DEMO-A"}],
                  dry_run=False, confirmation_token=dry["confirmation_token"])
    assert res["applied"] and res["stale_projects"] == ["DEMO-A"]


def test_delete_wbs_refusals(p6):
    res = p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "DES", "wbs_name": "Design"},
        {"wbs_code": "DES-CIV", "wbs_name": "Civil design", "parent": "DES"},
        {"wbs_code": "EMPTY", "wbs_name": "Empty node", "parent": "DES"}])
    assert res["applied"]
    before = p6.hash()
    with pytest.raises(ValueError, match=r"WBS DEMO-A\.DES has child nodes \(DEMO-A\.DES\.DES-CIV, "
                       r"DEMO-A\.DES\.EMPTY\): delete or move them first\."):
        p6.call("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.DES")
    with pytest.raises(ValueError, match=r"WBS DEMO-A\.ENG holds 3 activities \(A1000, A1010, A1020\): move or delete "
                       r"them first\."):
        p6.call("p6_delete_wbs", project="DEMO-A", wbs="ENG")
    with pytest.raises(ValueError, match="WBS 'DEMO-A' is the project node: it cannot be changed or deleted here"):
        p6.call("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A")
    with pytest.raises(ValueError, match="WBS 'NOPE' not found in DEMO-A"):
        p6.call("p6_delete_wbs", project="DEMO-A", wbs="NOPE")
    # a row of another table naming the node: refused, listing the table and its count
    con = sqlite3.connect(p6.db)
    con.execute("CREATE TABLE PROJDOC (doc_id INTEGER, wbs_id INTEGER)")
    con.execute("INSERT INTO PROJDOC VALUES (1, 52), (2, 52)")
    con.commit()
    con.close()
    p6.set(trusted_schemas=[fingerprint(p6.db)])  # a P6 database has other tables naming a WBS
    p6.s._schema_cache.pop(p6.db, None)  # the schema of this file changed: read it again
    empty = "DEMO-A.DES.EMPTY"
    with pytest.raises(ValueError, match=r"WBS DEMO-A\.DES\.EMPTY is named by other rows \(PROJDOC 2\): remove what "
                       r"hangs on it in P6 first\."):
        p6.call("p6_delete_wbs", project="DEMO-A", wbs=empty)
    assert len(nodes(p6)) == 6
    # without the row it goes
    con = sqlite3.connect(p6.db)
    con.execute("DELETE FROM PROJDOC")
    con.commit()
    con.close()
    dry = p6.call("p6_delete_wbs", project="DEMO-A", wbs=empty)
    assert dry["dry_run"] and dry["confirmation_token"] and dry["confirmation_text_required"] == (
        "DELETE WBS DEMO-A DEMO-A.DES.EMPTY"), dry
    assert dry["would_do"] == ["Delete WBS DEMO-A.DES.EMPTY 'Empty node' (wbs_id 52)"], dry["would_do"]
    assert p6.hash() != before and len(nodes(p6)) == 6  # the dry run rolled back
    with pytest.raises(ValueError, match='confirmation_text="DELETE WBS DEMO-A DEMO-A.DES.EMPTY"'):
        p6.call("p6_delete_wbs", project="DEMO-A", wbs=empty, dry_run=False,
                confirmation_token=dry["confirmation_token"], confirmation_text="DELETE WBS DEMO-A DES")
    assert node(p6, 52) is not None  # nothing deleted
    res = p6.call("p6_delete_wbs", project="DEMO-A", wbs=empty, dry_run=False,
                  confirmation_token=dry["confirmation_token"],
                  confirmation_text=dry["confirmation_text_required"])
    assert res["applied"] and res["done"][:len(dry["would_do"])] == dry["would_do"]
    assert res["done"][-1].startswith("Backup: ")
    assert node(p6, 52) is None and len(nodes(p6)) == 5
    assert "stale_projects" not in res
    es = log(p6, "p6_delete_wbs")
    assert len(es) == 1 and es[0]["operation"] == "delete_wbs" and es[0]["after"] is None
    assert es[0]["keys"] == {"wbs_id": 52, "wbs_short_name": "EMPTY", "wbs_name": "Empty node",
                             "parent_wbs_id": 50}
    snap = es[0]["before"]
    assert snap["wbs_short_name"] == "EMPTY" and snap["wbs_name"] == "Empty node"
    assert snap["full"]["wbs_id"] == 52 and snap["full"]["parent_wbs_id"] == 50 and snap["full"]["wbs_name"] == (
        "Empty node") and snap["full"]["proj_node_flag"] == "N" and len(snap["full"]["guid"]) > 0
    # after the delete the code is free again (a new node with the same code gets the next id)
    res = p6.apply("p6_create_wbs", project="DEMO-A", items=[{"wbs_code": "EMPTY", "wbs_name": "Reborn"}])
    assert res["applied"] and res["items"][0]["wbs_id"] == 53


def test_delete_wbs_node_by_name_and_project_node_guard(p6):
    res = p6.apply("p6_create_wbs", project="DEMO-A", items=[{"wbs_code": "DES", "wbs_name": "Design"}])
    assert res["applied"]
    dry = p6.call("p6_delete_wbs", project="DEMO-A", wbs="Design")  # a unique WBS name
    assert dry["would_do"] == ["Delete WBS DEMO-A.DES 'Design' (wbs_id 50)"]
    res = p6.call("p6_delete_wbs", project="DEMO-A", wbs="Design", dry_run=False,
                  confirmation_token=dry["confirmation_token"],
                  confirmation_text=dry["confirmation_text_required"])
    assert res["applied"] and node(p6, 50) is None
    with pytest.raises(ValueError, match="is the project node: it cannot be changed or deleted here"):
        p6.call("p6_delete_wbs", project="DEMO-A", wbs="Demo project A")


def test_wbs_tools_are_classified_for_gates():
    from p6mcp.core.constants import EPPM_EDIT_TOOLS
    assert policy.TOOL_KIND["p6_create_wbs"] == policy.WRITE
    assert policy.TOOL_KIND["p6_update_wbs"] == policy.WRITE
    assert policy.TOOL_KIND["p6_delete_wbs"] == policy.DESTRUCTIVE
    assert {"p6_create_wbs", "p6_update_wbs", "p6_delete_wbs"} <= EPPM_EDIT_TOOLS
