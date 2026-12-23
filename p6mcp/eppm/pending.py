"""Pending changes of a P6 EPPM working copy (docs/EPPM_PLAN.md section 4.1).

A confirmed edit on the working copy writes edit log entries (operation, table, keys, before, after), exactly as on
a P6 Professional database. The pending changes are those entries of the working copy made since its pull, not
undone by a restore and not pushed yet, netted per server object and field: the first `before` (the pulled value)
against the last `after` (the local value). A field set back to its pulled value drops out; a relationship created
then deleted locally drops out; an object updated then deleted becomes a delete.
"""

from __future__ import annotations

import json
from typing import Callable, Iterable, Optional

# edit log operation -> what it does to its object. The push sends these (docs/EPPM_PLAN.md section 4): WBS nodes
# (new, edited, moved, deleted), activity edits and moves, new and deleted activities, relationships, resource
# assignments (new, deleted, edited, swapped; the cost reprice that follows is P6's own arithmetic and is not sent),
# activity details: steps, notebooks and expenses (new, edited, deleted), activity UDF values (udfValue: set,
# changed, cleared) and activity code values (activityCodeAssignment: assigned, replaced, cleared).
OPERATIONS = {"update_activity": "update", "update_assignment": "update", "update_udf": "set", "clear_udf": "delete",
              "add_relationship": "create", "update_relationship": "update", "delete_relationship": "delete",
              "add_activity": "create", "delete_activity": "delete", "move_activity": "update",
              "add_assignment": "create", "delete_assignment": "delete", "swap_assignment": "update",
              "reprice_assignment": "update", "add_wbs": "create", "update_wbs": "update", "delete_wbs": "delete",
              "add_step": "create", "update_step": "update", "delete_step": "delete",
              "add_notebook": "create", "set_notebook": "update", "delete_notebook": "delete",
              "add_expense": "create", "update_expense": "update", "delete_expense": "delete",
              "update_activity_code": "set", "clear_activity_code": "delete",
              "set_schedule_options": "update"}
# the object an id key names, when it is not the entry's own table: a UDF value (udf_type_id, fk_id) and an
# activity code value (task_id, actv_code_type_id) name their activity, which a push may have created on the server
# (the manifest's id_map holds "TASK:<local id>" -> ObjectId)
ID_KEYS = {"TASK": ("task_id",), "TASKPRED": ("task_pred_id",), "TASKRSRC": ("taskrsrc_id",),
           "UDFVALUE": ("udf_type_id", "fk_id"), "PROJWBS": ("wbs_id",), "TASKPROC": ("proc_id",),
           "TASKMEMO": ("memo_id",), "PROJCOST": ("cost_item_id",), "TASKACTV": ("task_id", "actv_code_type_id"),
           "PROJPROP": ("proj_id", "prop_name")}
# PROJPROP holds the project's scheduling options ('scheduling': sent to the server as scheduleOptions) and the
# Check Schedule thresholds ('schedule_check': read by p6_health_check, local only: no REST field)
PROJPROP_SENT = ("scheduling",)
KEY_TABLE = {("UDFVALUE", "fk_id"): "TASK", ("TASKACTV", "task_id"): "TASK"}
# labels kept for the user next to the ids (Activity IDs, resource, UDF name, code type, WBS ID and name)
LABEL_KEYS = ("task_code", "successor", "predecessor", "resource", "role", "udf", "label", "wbs_short_name",
              "wbs_name", "step", "topic", "expense", "code_type")
# the other ids the push needs (a new relationship: its two activities and the predecessor's project)
REF_KEYS = ("task_id", "pred_task_id", "pred_proj_id", "udf_type_id", "fk_id", "taskrsrc_id", "memo_type_id")
# the activity detail tables: a change to one of them goes when its activity is not deleted in the same copy
DETAIL_TABLES = ("TASKPROC", "TASKMEMO", "PROJCOST")
# the activity's own values: a change to one of them goes when its activity is not deleted in the same copy (an
# activity deleted in the copy takes its UDF values and code assignments with it, as P6 does)
ACTIVITY_VALUE_TABLES = ("TASKACTV", "UDFVALUE")


def _stamp(ts: str) -> str:
    return str(ts or "").replace("T", " ")[:23]


def ident(e: dict) -> str:
    """One edit log entry's identity (a commit can hold several objects: a batch tool)."""
    return f"{e.get('commit')}|{e.get('table')}|{json.dumps(_key(e))}"


def entries_since(entries: Iterable[dict], pulled_at: str, undone: Callable[[dict], bool],
                  pushed: Iterable[str] = ()) -> list[dict]:
    """The edit log entries that count: made after the pull, not undone, not pushed (by identity), supported."""
    since, done = _stamp(pulled_at), set(pushed)
    return [e for e in entries if _stamp(e.get("ts")) >= since and not undone(e)
            and ident(e) not in done and e.get("operation") in OPERATIONS]


def _key(e: dict, id_map: Optional[dict] = None) -> Optional[tuple]:
    """Identity of the object an edit log entry names. With id_map, an object that a push created on the server
    (it had a local id when the entry was logged) is named by the server's ObjectId."""
    t, keys = e.get("table"), e.get("keys") or {}
    ids = ID_KEYS.get(t)
    if not ids or any(keys.get(k) is None for k in ids):
        return None
    if t == "PROJPROP" and str(keys.get("prop_name") or "").lower() not in PROJPROP_SENT:
        return None  # local only (Check Schedule thresholds): never a pending change
    return (t,) + tuple(_mapped(keys[k], KEY_TABLE.get((t, k), t), id_map) for k in ids)


def _mapped(v, table: str, id_map: Optional[dict]):
    """The server's ObjectId today for a local id a push has since created on the server, else v."""
    if not id_map or v is None:
        return v
    return id_map.get(f"{table}:{v}", v)


def net(entries: Iterable[dict], id_map: Optional[dict] = None) -> list[dict]:
    """Net changes per object, in the order of their first edit. id_map (manifest "id_map"): the server ObjectIds
    of objects a push created on the server, so that what names or edits one of them afterwards is its change."""
    objs: dict[tuple, dict] = {}
    for e in entries:
        k = _key(e, id_map)
        if k is None:
            continue
        kind = OPERATIONS[e["operation"]]
        before, after = e.get("before") or {}, e.get("after") or {}
        o = objs.get(k)
        if o is None:
            o = objs[k] = {"table": k[0], "keys": {n: v for n, v in zip(ID_KEYS[k[0]], k[1:], strict=True)},
                           "labels": {}, "project": e.get("project"), "proj_id": e.get("proj_id"),
                           "created": kind == "create", "deleted": False, "pulled": {}, "local": {},
                           "first_ts": e.get("ts"), "last_ts": e.get("ts"), "edits": 0}
        o["labels"].update({n: v for n, v in (e.get("keys") or {}).items() if n in LABEL_KEYS and v is not None})
        o.setdefault("refs", {}).update({n: v for n, v in (e.get("keys") or {}).items()
                                         if n in REF_KEYS and v is not None and n not in o["keys"]})
        o["edits"] += 1
        if e.get("tool"):  # what made the change: the write scope its push needs (p6mcp.eppm.safety)
            o.setdefault("tools", set()).add(str(e["tool"]))
        o["last_ts"] = e.get("ts")
        o.setdefault("entries", []).append(ident(e))
        if kind == "delete":
            o["deleted"] = True
            # the values the object had (for the conflict check of a delete). A deleted activity's log entry keeps
            # the TASK row's snapshot under "task" beside what else its delete removed.
            values = before["task"] if isinstance(before.get("task"), dict) else before
            for f, v in values.items():
                if not isinstance(v, (dict, list)):  # "full": a snapshot for a discard, not a TASK column
                    o["pulled"].setdefault(f, v)
            if isinstance(before.get("full"), dict):  # what p6_eppm_discard puts back (EPPM working copy only)
                o.setdefault("restore", before["full"])
            continue
        if o["deleted"]:  # a UDF value cleared then set again: a set
            o["deleted"] = False
        for f, v in before.items():
            o["pulled"].setdefault(f, v)
        for f, v in after.items():
            o["pulled"].setdefault(f, before.get(f))
            o["local"][f] = v
    # an activity deleted (or added and deleted) in the copy took its relationships and assignments with it: pending
    # edits of those are no longer changes to send (the delete change itself carries what the server needs)
    gone = {k[1] for k, o in objs.items() if k[0] == "TASK" and o["deleted"]}
    out = []
    for o in objs.values():
        if o["created"] and o["deleted"]:
            continue  # created and deleted locally: nothing to send
        if o["created"]:
            action = "create"
        elif o["deleted"]:
            action = "delete"
        else:
            action = "update"
        fields = {}
        if action != "delete":
            for f, v in o["local"].items():
                if f.startswith("TASK."):  # rollups P6 recomputes from the assignment
                    continue
                pulled = None if action == "create" else o["pulled"].get(f)
                if o["table"] in ("TASK", "PROJWBS") and f in ("wbs_id", "parent_wbs_id"):
                    # a WBS node a push has created on the server: what names it carries the server's ObjectId
                    v, pulled = _mapped(v, "PROJWBS", id_map), _mapped(pulled, "PROJWBS", id_map)
                if action == "update" and _same(pulled, v):
                    continue
                fields[f] = {"pulled": pulled, "local": v}
            if action == "update" and not fields:
                continue  # every field back to its pulled value
        else:
            fields = {f: {"pulled": v, "local": None} for f, v in o["pulled"].items() if not f.startswith("TASK.")}
            if all(v["pulled"] is None for v in fields.values()):
                continue  # nothing existed at the pull (a UDF value set then cleared locally)
        # activity totals the edit moved (TASK.<column> keys of the log entries): P6 recomputes them from the
        # assignment change, they are never sent; a discard puts them back to their before values
        if action == "delete":
            rollups = {f[5:]: {"pulled": v, "local": None} for f, v in o["pulled"].items() if f.startswith("TASK.")}
        else:
            rollups = {f[5:]: {"pulled": o["pulled"].get(f), "local": v} for f, v in o["local"].items()
                       if f.startswith("TASK.") and not _same(o["pulled"].get(f), v)}
        ch = {"id": change_id(o["table"], o["keys"]), "table": o["table"], "action": action,
              "keys": o["keys"],
              "refs": {n: (_mapped(v, "TASK", id_map) if n in ("task_id", "pred_task_id") else v)
                       for n, v in o.get("refs", {}).items()},
              "labels": o["labels"],
              "project": o["project"], "proj_id": o["proj_id"], "fields": fields, "edits": o["edits"],
              "tools": sorted(o.get("tools", ())),
              "first_edit": str(o["first_ts"])[:19], "last_edit": str(o["last_ts"])[:19],
              "entries": o["entries"], "rollups": rollups}
        if o.get("restore") is not None:  # what p6_eppm_discard puts back (not shown by p6_eppm_status)
            ch["restore"] = o["restore"]
        if ch["table"] in ("TASKPRED", "TASKRSRC", *DETAIL_TABLES, *ACTIVITY_VALUE_TABLES) and _activity_of(ch) in gone:
            continue  # its activity was deleted in the copy: the relationship, assignment or detail went with it
        out.append(ch)
    return out


def _activity_of(ch: dict) -> Optional[int]:
    """The activity a pending change hangs on: the refs task_id (a relationship: the successor), else the activity's
    own key of a UDF value (fk_id) or code value (task_id)."""
    t, refs, keys = ch["table"], ch.get("refs") or {}, ch.get("keys") or {}
    if t == "UDFVALUE":
        return keys.get("fk_id")
    if t == "TASKACTV":
        return keys.get("task_id")
    return refs.get("task_id")


def change_id(table: str, keys: dict) -> str:
    """The id p6_eppm_status shows for a pending change and p6_eppm_discard takes: table and key values
    ('TASK:36272', 'TASKPRED:2247', 'UDFVALUE:12:36272')."""
    return ":".join([table] + [str(v) for v in keys.values()])


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-9
    return a == b


def summary(changes: list[dict]) -> dict:
    """Counts per table and action, for p6_eppm_status."""
    out: dict[str, dict[str, int]] = {}
    for c in changes:
        t = out.setdefault(c["table"], {})
        t[c["action"]] = t.get(c["action"], 0) + 1
    return out
