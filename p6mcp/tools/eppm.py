"""P6 EPPM tools: projects, pull, status, push, discard, server schedule (p6mcp.eppm)."""

from __future__ import annotations

import os
import uuid
from contextlib import closing
from datetime import datetime
from typing import Any, Literal, Optional

from p6mcp import config as _config
from p6mcp.eppm import store as _eppm_store

from p6mcp.core import state as _state
from p6mcp.core.state import _cols_cache, _engine_cache_clear, _refresh, _schema_cache
from p6mcp.core.constants import REL_TYPES_REV, UDF_VALUE
from p6mcp.registry import _CALL, DateTimeStr, _plan_gate, _tool
from p6mcp.core.db import _alive, _check_page, _cols, _connect, _now_str, _parse_dt, _slice, _stamp_cols
from p6mcp.core.editlog import _log_entries, _log_ts, _log_write, _undone_fn
from p6mcp.core.writes import ACT_SNAPSHOT, REL_LOG_COLS, _act_delete_rows, _commit, _write_session
from p6mcp.messages import _join, _t


# ----------------------------------------------------------------- P6 EPPM server (p6mcp.eppm)

def _eppm_profile() -> dict:
    """The confirmed active P6 EPPM server profile; ValueError outside P6 EPPM mode."""
    st = _state.SETTINGS
    p = _config.eppm_profile(st.raw, st.eppm) if st.eppm else None
    if p is None:
        raise ValueError(_t("Not in P6 EPPM mode: in PrimaPilot Settings (Database), choose 'A P6 EPPM "
                            "server', add the server, test the connection, click Use this server, then Save."))
    return p


def _eppm_secret(key: str, what: str) -> str:
    from p6mcp import credentials
    try:
        pw = credentials.get(key)
    except credentials.SecretStoreError as e:
        raise ValueError(str(e)) from None
    if not pw:
        raise ValueError(_t("No {what} is stored for this server: enter it in PrimaPilot Settings "
                            "(Database) and click Test connection.", what=what))
    return pw


def _eppm_pending() -> list[dict]:
    """Net pending changes of the working copy (edits since the pull, not undone, not pushed)."""
    from p6mcp.eppm import pending
    m = _state.EPPM_MANIFEST
    if not m or not _state.DB_PATH:
        return []
    es = _log_entries()
    ignored = list(dict.fromkeys(list(m.get("pushed_entries", [])) + list(m.get("discarded_entries", []))))
    return pending.net(pending.entries_since(es, m.get("pulled_ts") or m["pulled_at"], _undone_fn(es), ignored),
                       m.get("id_map"))


def _eppm_push_ctx() -> dict:
    """What the working copy knows about the UDF values and activity code values a push plans: the logical data type
    of every activity UDF type (UDFTYPE -> udf_types) and the short name of every activity code (ACTVCODE -> codes,
    for readable conflicts). A working copy without those tables (a project with no UDFs or codes) gives empty
    maps: the push then reports a change to one of them as not supported."""
    # for the schedule options: Activity ID -> task_id of every activity (the key activity option stores an Activity
    # ID) and the id_map of the manifest (a key activity added and pushed before is on the server under its ObjectId)
    ctx: dict = {"udf_types": {}, "codes": {}, "task_ids": {},
                 "id_map": dict((_state.EPPM_MANIFEST or {}).get("id_map") or {})}
    try:
        with closing(_connect(readonly=True)) as con:
            if {"udf_type_id", "logical_data_type"} <= _cols(con, "UDFTYPE"):
                for r in con.execute("SELECT * FROM UDFTYPE"):
                    if "table_name" in r.keys() and r["table_name"] and str(r["table_name"]).upper() != "TASK":
                        continue  # a project, WBS or resource UDF: not an activity value
                    ctx["udf_types"][int(r["udf_type_id"])] = r["logical_data_type"]
            if {"actv_code_id", "short_name"} <= _cols(con, "ACTVCODE"):
                alive = " WHERE delete_session_id IS NULL" if "delete_session_id" in _cols(con, "ACTVCODE") else ""
                for r in con.execute("SELECT actv_code_id, short_name FROM ACTVCODE" + alive):
                    ctx["codes"][int(r["actv_code_id"])] = r["short_name"] if r["short_name"] is not None else str(
                        r["actv_code_id"])
            if {"task_id", "task_code"} <= _cols(con, "TASK"):
                for r in con.execute("SELECT task_id, task_code FROM TASK"):
                    if r["task_code"] is not None:
                        ctx["task_ids"][str(r["task_code"])] = int(r["task_id"])
    except Exception:  # noqa: BLE001 - the map only names types and codes: without it the plan refuses such a change
        return {"udf_types": {}, "codes": {}, "task_ids": {}, "id_map": ctx["id_map"]}
    return ctx


def _eppm_session(p: dict):
    from p6mcp import credentials, eppm
    from p6mcp.eppm import rest
    try:
        return rest.from_profile(p, _eppm_secret(credentials.eppm_key(p["name"]), _t("P6 password")),
                                 lock_check=eppm.lock_check(p))
    except rest.EppmError as e:
        raise ValueError(str(e)) from None


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True})
def p6_eppm_projects(search: str = "", offset: int = 0, limit: int = 100) -> dict:
    """P6 EPPM mode: the projects this P6 user can read on the server (Project ID, name, data date, last
    schedule, whether a baseline is set, whether it is in the working copy). Reads the server.
    search: part of the Project ID or name (case ignored)."""
    offset, limit = _check_page(offset, limit)
    p = _eppm_profile()
    pulled = {x["project_id"].lower() for x in (_state.EPPM_MANIFEST or {}).get("projects", [])}
    from p6mcp.eppm import rest
    try:
        with _eppm_session(p) as s:
            rows = s.read("project", ["ObjectId", "Id", "Name", "DataDate", "LastScheduleDate", "Status",
                                      "CurrentBaselineProjectObjectId"])
    except rest.EppmError as e:
        raise ValueError(str(e)) from None
    q = search.strip().lower()
    out = sorted(({"project_id": r.get("Id"), "name": r.get("Name"), "status": r.get("Status"),
                   "data_date": (r.get("DataDate") or "").replace("T", " ")[:19] or None,
                   "last_schedule": (r.get("LastScheduleDate") or "").replace("T", " ")[:19] or None,
                   "has_baseline": r.get("CurrentBaselineProjectObjectId") not in (None, ""),
                   "pulled": str(r.get("Id", "")).lower() in pulled}
                  for r in rows if not q or q in f"{r.get('Id', '')} {r.get('Name', '')}".lower()),
                 key=lambda r: (str(r["project_id"]).lower(), str(r["name"])))
    return dict(_slice(out, offset, limit), server=p["name"])


@_tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": True})
def p6_eppm_pull(projects: list[str], include_baseline: bool = True,
                 route: Literal["auto", "sql", "rest"] = "auto", discard_pending: bool = False) -> dict:
    """P6 EPPM mode: copy projects from the server into the local working copy that every other tool
    reads (the projects pulled before are refreshed too). Reads the server only: nothing is changed there.
    projects: Project IDs (see p6_eppm_projects). include_baseline: also copy each project's current
    baseline (needed by baseline variance, BEI and milestones vs baseline).
    route: sql (the read-only SQL account set in PrimaPilot Settings: every table as stored),
    rest (the server's XER export, for servers without a SQL account), auto = sql when it is set up and
    its driver installed, else rest.
    A pull rebuilds the working copy: it is refused while local edits are pending (see p6_eppm_status)
    unless discard_pending=True, which drops them (ask the user first)."""
    p = _eppm_profile()
    if not projects:
        raise ValueError(_t("Name at least one project (Project ID, see p6_eppm_projects)."))
    waiting = _eppm_pending()
    if waiting and not discard_pending:
        raise ValueError(_t("{n} local change(s) are pending in the working copy and a pull would drop them. "
                            "Push them first (p6_eppm_push), or pull with discard_pending=True if the user agrees to "
                            "lose them. See p6_eppm_status.", n=len(waiting)))
    discarded_entries = [entry for change in waiting for entry in change.get("entries", [])]
    out = _eppm_pull_now(p, projects, include_baseline, route)
    if waiting:
        _eppm_store.update_manifest(p["name"], discarded_entries=discarded_entries)
        _refresh()
        out["discarded_changes"] = len(waiting)
    return out


def _eppm_pull_now(p: dict, projects: list[str], include_baseline: bool = True, route: str = "auto") -> dict:
    """Pull into the working copy (the checks on pending changes are the caller's)."""
    from p6mcp import credentials
    from p6mcp.eppm import rest, sql
    if route not in _eppm_store.ROUTES:
        raise ValueError(_t("route must be one of {routes}", routes=list(_eppm_store.ROUTES)))
    spw = None
    if route == "sql" or (route == "auto" and p.get("sql")):
        if not p.get("sql"):
            raise ValueError(_t("This server has no read-only SQL account: use route='rest', or add the account in "
                                "PrimaPilot Settings (Database)."))
        driver_ok = sql.driver_module(p["sql"]["driver"]) is not None
        if route == "sql" and not driver_ok:
            raise ValueError(_t("The {driver} driver is not installed: install it from PrimaPilot Settings "
                                "(Database, Test connection), or use route='rest'.",
                                driver=sql.DRIVERS[p["sql"]["driver"]]))
        if driver_ok:
            spw = _eppm_secret(credentials.eppm_sql_key(p["name"]), _t("SQL password"))
        route = "sql" if driver_ok else "rest"
    elif route == "auto":
        route = "rest"
    pw = _eppm_secret(credentials.eppm_key(p["name"]), _t("P6 password"))
    try:
        m = _eppm_store.pull(p, projects, pw, spw, include_baseline, route)
    except (rest.EppmError, sql.SqlError, _eppm_store.PullError) as e:
        raise ValueError(str(e)) from None
    except OSError as e:
        raise ValueError(_t("The working copy could not be replaced (is another tool reading it?): {error}",
                            error=e)) from None
    _cols_cache.clear()
    _schema_cache.clear()
    _engine_cache_clear()
    _refresh()
    return {"server": p["name"], "pulled_at": m["pulled_at"], "seconds": m["seconds"], "route": m["route"],
            "projects": m["projects"], "rows": m["rows"], "warnings": m["warnings"],
            "next": _t("Every tool now reads the working copy. Edits change the copy only (p6_eppm_status lists them) "
                       "until p6_eppm_push.")}


def _srv_time(v: Any) -> str:
    """A server LastUpdateDate as 'YYYY-MM-DD HH:MM:SS' on the server's clock (offset dropped, as the filters take it)."""
    return str(v or "").replace("T", " ")[:19]


def _eppm_pushed_stamps(sess, sent: list[dict], created: Optional[dict] = None) -> dict[str, str]:
    """{activity ObjectId: server LastUpdateDate} read back just after a push, for the activities its calls touched
    (updated ones, both ends of a relationship, the activity of an assignment, UDF value or code value).
    p6_eppm_status leaves an activity out of the server changes while its LastUpdateDate is still this one. A read
    failure only loses that filter."""
    from p6mcp.eppm import rest
    ids: set[int] = set()
    for x in sent:
        if x["table"] == "TASK":
            ids.add(int(x.get("server_id") or x["object_id"]))  # a new activity: the ObjectId the server gave it
        for k in ("task_id", "pred_task_id"):
            v = (x["change"].get("refs") or {}).get(k)
            if v is not None:
                ids.add(int((created or {}).get(("TASK", int(v)), v)))  # a new activity named by its local id
        ck = x["change"].get("keys") or {}  # a UDF value (fk_id) or a code value (task_id): the activity is its key
        v = ck.get("fk_id") if x["table"] == "UDFVALUE" else (ck.get("task_id") if x["table"] == "TASKACTV" else None)
        if v is not None:
            ids.add(int((created or {}).get(("TASK", int(v)), v)))
    out: dict[str, str] = {}
    todo = sorted(ids)
    try:
        for i in range(0, len(todo), 100):
            for r in sess.read("activity", ["ObjectId", "LastUpdateDate"],
                               " :or: ".join(f"ObjectId :eq: {x}" for x in todo[i:i + 100])):
                out[str(int(r["ObjectId"]))] = _srv_time(r.get("LastUpdateDate"))
    except rest.EppmError:
        return {}
    return out


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True})
def p6_eppm_status(check_server: bool = True) -> dict:
    """P6 EPPM mode: the working copy (server, pull time, route, projects, rows, warnings) and, with
    check_server, how many activities of each pulled project someone changed on the server since the pull
    (one read per project: pull again to bring them in); the user's own pushes are counted apart."""
    p = _eppm_profile()
    m = _state.EPPM_MANIFEST
    out: dict[str, Any] = {"server": p["name"], "address": p["base_url"], "pulled": m is not None}
    if m is None:
        out["next"] = _t("Nothing pulled yet: list the projects with p6_eppm_projects, then p6_eppm_pull.")
        return out
    out.update(working_copy=_eppm_store.store_path(p["name"]), pulled_at=m["pulled_at"], route=m["route"],
               projects=m["projects"], rows=m["rows"], warnings=m["warnings"])
    from p6mcp.eppm import pending
    changes = _eppm_pending()
    out["pending"] = {"count": len(changes), "by_table": pending.summary(changes),
                      "changes": [{k: v for k, v in c.items() if k not in ("entries", "rollups", "restore")}
                                  for c in changes[:50]],
                      "truncated": len(changes) > 50}
    if m.get("pushes"):
        out["last_push"] = m["pushes"][-1]
    if check_server and m.get("server_stamp"):
        from p6mcp.eppm import rest
        stamp = m["server_stamp"].replace("T", " ")
        mine = m.get("pushed_activities") or {}
        changed, yours = {}, {}
        try:
            with _eppm_session(p) as s:
                for x in m["projects"]:
                    rows = s.read("activity", ["ObjectId", "LastUpdateDate"],
                                  f"ProjectObjectId :eq: {int(x['object_id'])} :and: LastUpdateDate:gt:'{stamp}'")
                    # the server keeps fractions of a second: the activity whose change is the stamp matches gt
                    rows = [r for r in rows if _srv_time(r.get("LastUpdateDate")) > stamp]
                    own = [r for r in rows if str(int(r["ObjectId"])) in mine
                           and _srv_time(r.get("LastUpdateDate")) <= mine[str(int(r["ObjectId"]))]]
                    changed[x["project_id"]] = len(rows) - len(own)
                    yours[x["project_id"]] = len(own)
            out["changed_on_server"] = {
                "since": m["pulled_at"], "since_server_clock": stamp, "activities": changed, "pushed_by_you": yours,
                "note": _t("activities = changed on the server by someone else since the pull (since: the pull, on "
                           "this PC's clock; since_server_clock: where the server comparison starts, on the server's "
                           "clock). pushed_by_you = activities your own pushes changed: the working copy already has "
                           "them.")}
        except rest.EppmError as e:
            out["changed_on_server"] = {"error": str(e)}
    return out


def _eppm_pushed_projects(changes: list[dict], m: dict) -> list[str]:
    """Project IDs of the pulled projects the pending changes touch (a relationship: both ends' projects), in the
    working copy's order."""
    by_oid = {int(x["object_id"]): x["project_id"] for x in m.get("projects", [])}
    by_name = {str(x["project_id"]).lower(): x["project_id"] for x in m.get("projects", [])}
    hit: set[str] = set()
    for c in changes:
        for oid in (c.get("proj_id"), (c.get("refs") or {}).get("pred_proj_id")):
            if oid is not None and str(oid).lstrip("-").isdigit() and int(oid) in by_oid:
                hit.add(by_oid[int(oid)])
        if c.get("project") and str(c["project"]).lower() in by_name:
            hit.add(by_name[str(c["project"]).lower()])
    return [x["project_id"] for x in m.get("projects", []) if x["project_id"] in hit]


def _eppm_targets(sess, names: list[str]) -> list[dict]:
    """The server's project rows (ObjectId, Id, DataDate) of these Project IDs; ValueError for one this user cannot
    read."""
    listed = {str(r.get("Id", "")).lower(): r for r in sess.read("project", ["ObjectId", "Id", "DataDate"])}
    missing = [n for n in names if n.lower() not in listed]
    if missing:
        raise ValueError(_t("Not found among the projects this P6 user can read: {missing}",
                            missing=", ".join(missing)))
    return [listed[n.lower()] for n in names]


def _eppm_schedule_lines(p: dict, targets: list[dict], dd: Optional[str], after_push: bool = False) -> list[str]:
    out = []
    for t in targets:
        vals = {"project": t["Id"], "server": p["name"]}
        if dd:
            vals.update(old=(t.get("DataDate") or "")[:16].replace("T", " "), new=dd[:16].replace("T", " "))
            out.append(_t("After the push, schedule {project} on {server} (data date {old} -> {new})", **vals)
                       if after_push else _t("Schedule {project} on {server} (data date {old} -> {new})", **vals))
        else:
            vals.update(old=(t.get("DataDate") or "?")[:16].replace("T", " "))
            out.append(_t("After the push, schedule {project} on {server} (data date {old}, unchanged)", **vals)
                       if after_push else _t("Schedule {project} on {server} (data date {old}, unchanged)", **vals))
    return out


def _eppm_scheduled(p: dict, targets: list[dict], job: dict, dd: Optional[str], plan: list[str], pull_after: bool,
                    tool: str) -> dict:
    """The result of a finished schedule job: its log in the edit log, then the pull when asked (its failure is
    reported, not raised: the server was scheduled). Shared by p6_eppm_schedule and p6_eppm_push(schedule=True)."""
    from p6mcp.eppm import jobs
    out = {"applied": job["finished"], "server": p["name"], "projects": [t["Id"] for t in targets],
           "job": {k: job[k] for k in ("job_id", "status", "seconds")}, "log_facts": jobs.log_facts(job["log"]),
           "log": job["log"], "log_truncated": job["log_truncated"]}
    try:
        _log_write([{"ts": _log_ts(), "commit": uuid.uuid4().hex[:12], "db": os.path.basename(_state.DB_PATH or "eppm"),
                     "tool": tool, "operation": "schedule_eppm", "project": ", ".join(out["projects"]),
                     "proj_id": None, "table": None, "keys": {"server": p["name"]}, "before": None,
                     "after": {"job": out["job"], "new_data_date": dd}, "summary": "; ".join(plan)}])
    except OSError:
        pass
    if not job["finished"]:
        out["next"] = _t("The schedule job {job_id} ended as {status!r}: read the log, fix the cause in P6 EPPM, "
                         "then schedule again (p6_eppm_schedule).", job_id=job["job_id"], status=job["status"])
        return out
    if not pull_after:
        out["next"] = _t("Scheduled on the server. Pull again (p6_eppm_pull) to read the new dates.")
        return out
    waiting = _eppm_pending()
    if waiting:  # a pull would drop them
        out["pull"] = {"skipped": _t("{n} local change(s) are still pending: the working copy was not pulled "
                                     "again.", n=len(waiting))}
        out["next"] = _t("Scheduled on the server. Push the pending changes, then pull again to read the new dates.")
        return out
    m = _state.EPPM_MANIFEST or {}
    try:
        pulled = _eppm_pull_now(p, sorted({x["project_id"] for x in m.get("projects", [])} | set(out["projects"])),
                                route=m.get("route") if m.get("route") in ("sql", "rest") else "auto")
    except ValueError as e:
        out["pull"] = {"error": str(e)}
        out["next"] = _t("Scheduled on the server, but the pull failed: pull again (p6_eppm_pull) to read the new "
                         "dates.")
        return out
    out["pull"] = {k: pulled[k] for k in ("pulled_at", "seconds", "route", "rows", "warnings")}
    out["next"] = _t("Scheduled on the server and pulled again: the tools read P6's new dates.")
    return out


@_tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True})
def p6_eppm_push(schedule: bool = False, new_data_date: Optional[DateTimeStr] = None, pull_after: bool = True,
                 confirm: bool = False) -> dict:
    """P6 EPPM mode: send the pending changes of the working copy to the server (see p6_eppm_status).
    The dry run reads every changed object on the server and lists the calls; a change made on the
    server since the pull is a conflict and refuses the push (pull again, or drop the local change).
    Calls go one object at a time in a fixed order (relationship deletes, assignment deletes, new WBS
    nodes, activity updates and WBS moves, new activities, new and updated relationships, new and updated
    assignments, WBS node edits and moves, activity deletes, WBS node deletes); activity details go right
    after the activities they belong to: steps (activityStep), notebook notes (activityNote) and expenses
    (activityExpense), added, edited or deleted, and activity UDF values (udfValue: text, number, integer,
    cost, start date, finish date, indicator UDF_G1..UDF_G4 as Red / Yellow / Green / Blue; code UDFs are
    not supported) and activity code values (activityCodeAssignment: assigned, replaced, cleared), none of
    which P6 reschedules from. UDF values and activity codes need the extended write scope of the server
    (p6mcp.eppm.safety). The first failure stops
    the push: the result and the journal say what reached the server, and a new push sends the rest. A
    WBS node, activity or assignment added in the working copy is created by the server; its ObjectId
    (new_ids) is written into the working copy, and relationships, assignments, activities or child WBS
    nodes of it that follow in the same push name the server's id. A WBS node is deleted on the server
    only when the server still has no child node and no activity in it (P6 EPPM deletes them with it).
    The dry run also gives the risk of the calls it lists: risk.low counts activity details (steps,
    notebook notes, expenses: no date changes), risk.medium schedule data (WBS nodes, activities,
    relationships, assignments: the server recalculates dates at the next schedule) and risk.high a
    deleted activity or WBS node; reschedule_needed is true when any call is medium or high.
    schedule: once every call has succeeded, also schedule the pushed projects on the server with P6's
    own scheduler (as p6_eppm_schedule: new_data_date moves the data date, YYYY-MM-DD [HH:MM]; pull_after
    pulls them again so the tools read the new dates); the same confirmation covers both steps, and a push
    that fails or has a conflict schedules nothing. Without schedule the server is not rescheduled: dates
    move when the project is scheduled in P6 EPPM (or with p6_eppm_schedule)."""
    from p6mcp.eppm import jobs
    from p6mcp.eppm import push as _push
    from p6mcp.eppm import rest
    p = _eppm_profile()
    m = _state.EPPM_MANIFEST
    if not m:
        raise ValueError(_t("Nothing pulled yet: there is nothing to push."))
    if new_data_date and not schedule:
        raise ValueError(_t("new_data_date moves the data date of a schedule: pass schedule=True with it."))
    dd = _parse_dt(new_data_date, "new_data_date")[0].strftime("%Y-%m-%dT%H:%M:%S") if new_data_date else None
    changes = _eppm_pending()
    if not changes:
        return {"dry_run": not confirm, "would_refuse": True, "refuse_reasons": [_t("No pending change to push.")],
                "would_do": [_t("Nothing to send.")]} if not confirm else {"applied": False,
                                                                        "error": _t("No pending change to push.")}
    names = _eppm_pushed_projects(changes, m) if schedule else []
    if schedule and not names:
        raise ValueError(_t("The pending changes name no pulled project to schedule: push without schedule, then use "
                            "p6_eppm_schedule."))
    touched = _eppm_pushed_projects(changes, m)
    try:
        with _eppm_session(p) as sess:
            pl = _push.plan(sess, changes, _eppm_store.LOCAL_ID_BASE, _eppm_push_ctx())
            targets = _eppm_targets(sess, names) if schedule else []
            sched_plan = _eppm_schedule_lines(p, targets, dd, after_push=True) + (
                [_t("Then pull them again into the working copy")] if pull_after else []) if schedule else []
            from p6mcp.eppm import safety
            view = {"calls": len(pl["calls"]),
                    "risk": pl["risk"], "reschedule_needed": pl["reschedule_needed"],
                    "write_safety": safety.report(p, pl["calls"]),
                    "already_done": [{"what": x["label"], "why": x["reason"]} for x in pl["already_done"]],
                    "conflicts": [{"what": x["label"], "why": x["reason"], "id": x["change"].get("id")}
                                  for x in pl["conflicts"]],
                    "unsupported": [f"{c['table']} {c['action']}" for c in pl["unsupported"]],
                    "not_sent_fields": {x["label"]: x["not_sent"] for x in pl["calls"] if x.get("not_sent")}}
            reasons = ([_t("conflict: {what}: {why}", what=x["what"], why=x["why"]) for x in view["conflicts"]]
                       + [_t("not supported by the push: {what}", what=u) for u in view["unsupported"]]
                       + safety.push_refusals(p, pl["calls"], touched))
            ctx = _CALL.get()
            if ctx is not None:  # the confirmation text of a destructive push that deletes: PUSH TO <srv> AND DELETE <n>
                ctx["confirm_extra"] = safety.confirm_suffix(pl["calls"])
            mismatch = _plan_gate(pl["plan"] + sched_plan, confirm)
            if not confirm:
                out = {"dry_run": True, "server": p["name"], "would_do": pl["plan"] + sched_plan, **view}
                if schedule:
                    out["schedule"] = {"projects": [t["Id"] for t in targets], "new_data_date": dd,
                                       "pull_after": pull_after,
                                       "note": _t("Runs only when every call of the push succeeds. P6 rewrites the "
                                                  "early and late dates and the float of every activity of these "
                                                  "projects on the server.")}
                if reasons:
                    out.update(would_refuse=True, refuse_reasons=reasons)
                return out
            if mismatch:
                return {"applied": False, "error": mismatch}
            if reasons:
                return {"applied": False, "error": _t("The push is refused: {reasons}", reasons=_join("; ", reasons))}
            try:
                snapshot = _eppm_store.snapshot(p["name"], keep=max(1, int(_state.SETTINGS.backup_retention or 10)))
            except OSError as e:
                return {"applied": False, "server": p["name"],
                        "error": _t("No snapshot of the working copy could be made before the push ({error}): nothing "
                                    "was sent to the server.", error=e)}
            journal = os.path.join(_eppm_store.store_dir(p["name"]), f"push_{datetime.now():%Y%m%d_%H%M%S}.jsonl")
            res = _push.apply(sess, pl["calls"], journal)
            mine = _eppm_pushed_stamps(sess, res["sent"], res["created"])
    except rest.EppmError as e:
        raise ValueError(str(e)) from None
    # what reached the server (or was there already) no longer counts as pending; the objects the server created
    # take the ObjectIds it answered
    created = dict(res["created"])
    created.update({(x["table"], x["object_id"]): x["server_id"] for x in pl["already_done"] if x.get("server_id")})
    id_map = {f"{table}:{local}": server_id for (table, local), server_id in created.items()}
    if created:
        with closing(_connect(readonly=False)) as con:
            for (table, local), server_id in created.items():
                _push.remap(con, table, local, server_id)
            con.commit()
        _engine_cache_clear()
    done = [e for x in res["sent"] + pl["already_done"] for e in x["change"]["entries"]]
    record = {"at": datetime.now().isoformat(timespec="seconds"), "sent": len(res["sent"]),
              "already_done": len(pl["already_done"]), "failed": (res["failed"] or {}).get("label"),
              "journal": journal, "snapshot": snapshot}
    _eppm_store.update_manifest(p["name"], pushed_entries=done, push=record, pushed_activities=mine, id_map=id_map)
    try:
        _log_write([{"ts": _log_ts(), "commit": uuid.uuid4().hex[:12], "db": os.path.basename(_state.DB_PATH),
                     "tool": "p6_eppm_push", "operation": "push_eppm", "project": None, "proj_id": None,
                     "table": None, "keys": {"server": p["name"]}, "before": None, "after": record,
                     "summary": f"pushed {len(res['sent'])} change(s) to {p['name']}"}])
    except OSError:
        pass
    _refresh()
    out = {"applied": res["failed"] is None, "server": p["name"], "sent": [x["label"] for x in res["sent"]],
           "already_done": [x["label"] for x in pl["already_done"]], "journal": journal,
           "snapshot": snapshot,
           "new_ids": {f"{table}:{local}": server for (table, local), server in sorted(created.items())},
           "next": _t("The server is not rescheduled: schedule the project in P6 EPPM (or with p6_eppm_schedule), "
                      "then pull it again to read the new dates.")}
    if res["failed"]:
        out["failed"] = {"what": res["failed"]["label"], "error": res["failed"].get("error")}
        out["next"] = _t("The push stopped at the first failure; the changes listed in sent reached the server. Fix "
                         "the cause, then push again: only the rest is sent.")
        if schedule:
            out["schedule"] = {"applied": False, "projects": [t["Id"] for t in targets],
                               "skipped": _t("The push did not complete: nothing was scheduled.")}
        return out
    if schedule:
        try:
            with _eppm_session(p) as sess:
                job = jobs.schedule(sess, [int(t["ObjectId"]) for t in targets], dd)
        except (ValueError, jobs.JobError) as e:  # the push is done: report, never raise
            out["schedule"] = {"applied": False, "projects": [t["Id"] for t in targets], "error": str(e)}
            out["next"] = _t("Pushed, but the schedule could not run on the server: read schedule.error, then "
                             "schedule with p6_eppm_schedule.")
            return out
        out["schedule"] = _eppm_scheduled(p, targets, job, dd, sched_plan, pull_after, "p6_eppm_push")
        out["next"] = _t("Pushed. {next}", next=out["schedule"].pop("next"))
    return out


def _eppm_revert(con, c: dict) -> dict:
    """Give one pending change's object back the values it had at the pull, on an open write connection, as an
    ordinary logged edit (same operations as the edit tools): the netting of pending.net then cancels the change.
    Returns {plan, log, projects}."""
    t, act, keys, refs, lb = c["table"], c["action"], c["keys"], c.get("refs") or {}, c.get("labels") or {}
    fields = c.get("fields") or {}
    stamp = lambda table, create=False: _stamp_cols(con, table, _now_str(con), create=create)  # noqa: E731
    if t == "TASK" and act == "update":
        tid = int(keys["task_id"])
        row = con.execute("SELECT * FROM TASK WHERE task_id = ?", (tid,)).fetchone()
        if row is None:
            raise ValueError(_t("activity {code} is no longer in the working copy", code=lb.get("task_code", tid)))
        cols = [k for k in fields if k in _cols(con, "TASK")]
        sets = {k: fields[k]["pulled"] for k in cols}
        before = {k: row[k] for k in cols}
        full = {**sets, **{k: v for k, v in stamp("TASK").items() if k in _cols(con, "TASK")}}
        con.execute(f"UPDATE TASK SET {', '.join(k + '=?' for k in full)} WHERE task_id=?", [*full.values(), tid])
        plan = _t("activity {code}: {items}",
                  code=lb.get("task_code", tid), items=", ".join(f"{k} {before[k]!r} -> {sets[k]!r}" for k in cols))
        return {"plan": plan, "projects": [c.get("proj_id")],
                "log": [{"operation": "update_activity", "proj_id": c.get("proj_id"), "table": "TASK",
                         "keys": {"task_id": tid, "task_code": lb.get("task_code")}, "before": before,
                         "after": sets, "summary": "discard: " + plan}]}
    if t == "TASK" and act == "create":  # added locally: removed with every row its delete owns
        tid, code = int(keys["task_id"]), lb.get("task_code", keys["task_id"])
        row = con.execute("SELECT * FROM TASK WHERE task_id = ?", (tid,)).fetchone()
        if row is None:
            raise ValueError(_t("activity {code} is no longer in the working copy", code=code))
        before = {k: row[k] for k in ACT_SNAPSHOT if k in row.keys()}
        _act_delete_rows(con, [tid])
        plan = _t("activity {code}: added locally, removed", code=code)
        return {"plan": plan, "projects": [c.get("proj_id")],
                "log": [{"operation": "delete_activity", "proj_id": c.get("proj_id"), "table": "TASK",
                         "keys": {"task_id": tid, "task_code": code}, "before": {"task": before}, "after": None,
                         "summary": "discard: " + plan}]}
    if t == "TASK" and act == "delete":  # deleted locally: its rows put back from the snapshot the delete logged
        tid, code = int(keys["task_id"]), lb.get("task_code", keys["task_id"])
        snap = c.get("restore")
        if not isinstance(snap, dict) or not isinstance(snap.get("rows"), dict):
            raise ValueError(_t("activity {code}: the delete logged no snapshot to put it back from (written by an "
                                "older version): pull again with discard_pending=True to get it back.",
                                code=code))
        if con.execute("SELECT 1 FROM TASK WHERE task_id = ?", (tid,)).fetchone():
            raise ValueError(_t("activity {code}: id {tid} is in use again in the working copy; pull again to get "
                                "it back.", code=code, tid=tid))
        for tname, rows in snap["rows"].items():
            cols = _cols(con, tname)
            if not cols:
                continue
            for r in rows:
                ks = [k for k in r if k in cols]
                con.execute(f'INSERT INTO "{tname}" ({", ".join(chr(34) + k + chr(34) for k in ks)}) VALUES '
                            f'({", ".join("?" * len(ks))})', [r[k] for k in ks])
        for cl in snap.get("cleared") or []:
            con.execute(f'UPDATE "{cl["table"]}" SET "{cl["column"]}" = ? WHERE rowid = ?', (cl["value"], cl["rowid"]))
        # edits of the activity made before its delete in the copy (a WBS move, a rename) go back to pulled values
        tcols = _cols(con, "TASK")
        undo = {k: v["pulled"] for k, v in fields.items() if k in tcols}
        if undo:
            con.execute(f"UPDATE TASK SET {', '.join(k + ' = ?' for k in undo)} WHERE task_id = ?",
                        [*undo.values(), tid])
        trow = con.execute("SELECT * FROM TASK WHERE task_id = ?", (tid,)).fetchone()
        after = {k: trow[k] for k in ACT_SNAPSHOT if k in trow.keys()}
        after.update({k: v for k, v in undo.items() if k not in after})
        plan = _t("activity {code}: deleted locally, put back", code=code)
        return {"plan": plan, "projects": [c.get("proj_id")],
                "log": [{"operation": "add_activity", "proj_id": c.get("proj_id"), "table": "TASK",
                         "keys": {"task_id": tid, "task_code": code}, "before": None, "after": after,
                         "summary": "discard: " + plan}]}
    if t == "TASKRSRC" and act == "update":
        rid, tid = int(keys["taskrsrc_id"]), refs.get("task_id")
        row = con.execute("SELECT * FROM TASKRSRC WHERE taskrsrc_id = ?", (rid,)).fetchone()
        if row is None:
            raise ValueError(_t("assignment {rid} is no longer in the working copy", rid=rid))
        tid = int(tid if tid is not None else row["task_id"])
        cols = [k for k in fields if k in _cols(con, "TASKRSRC")]
        sets = {k: fields[k]["pulled"] for k in cols}
        before = {k: row[k] for k in cols}
        full = {**sets, **{k: v for k, v in stamp("TASKRSRC").items() if k in _cols(con, "TASKRSRC")}}
        con.execute(f"UPDATE TASKRSRC SET {', '.join(k + '=?' for k in full)} WHERE taskrsrc_id=?", [*full.values(), rid])
        trow = con.execute("SELECT * FROM TASK WHERE task_id = ?", (tid,)).fetchone()
        tbefore, tafter = {}, {}
        for col, v in (c.get("rollups") or {}).items():  # the activity totals lose this assignment's delta only
            if trow is None or col not in _cols(con, "TASK"):
                continue
            delta = float(v["local"] or 0) - float(v["pulled"] or 0)
            tbefore[col] = trow[col]
            tafter[col] = float(trow[col] or 0) - delta
        if tafter:
            con.execute(f"UPDATE TASK SET {', '.join(k + '=?' for k in tafter)} WHERE task_id=?", [*tafter.values(), tid])
        who = lb.get("resource") or lb.get("role") or rid
        plan = _t("assignment {code} {who}: {items}", code=lb.get("task_code", tid), who=who,
                  items=", ".join(f"{k} {before[k]!r} -> {sets[k]!r}" for k in cols))
        return {"plan": plan, "projects": [],
                "log": [{"operation": "update_assignment", "proj_id": c.get("proj_id"), "table": "TASKRSRC",
                         "keys": {"taskrsrc_id": rid, "task_id": tid, "task_code": lb.get("task_code"),
                                  "resource": lb.get("resource"), "role": lb.get("role")},
                         "before": {**before, **{f"TASK.{k}": v for k, v in tbefore.items()}},
                         "after": {**sets, **{f"TASK.{k}": v for k, v in tafter.items()}},
                         "summary": "discard: " + plan}]}
    if t == "TASKRSRC" and act == "create":  # added locally: removed
        rid = int(keys["taskrsrc_id"])
        row = con.execute("SELECT * FROM TASKRSRC WHERE taskrsrc_id = ?", (rid,)).fetchone()
        if row is None:
            raise ValueError(_t("assignment {rid} is no longer in the working copy", rid=rid))
        full = {k: row[k] for k in row.keys()}
        if {"fk_id", "udf_type_id"} <= _cols(con, "UDFVALUE") and _cols(con, "UDFTYPE"):
            con.execute("DELETE FROM UDFVALUE WHERE fk_id = ? AND udf_type_id IN (SELECT udf_type_id FROM UDFTYPE "
                        "WHERE table_name = 'TASKRSRC')", (rid,))
        for dt in ("TRSRCFIN", "RSRCHOUR", "ASGNMNTACAT"):
            if "taskrsrc_id" in _cols(con, dt):
                con.execute(f"DELETE FROM {dt} WHERE taskrsrc_id = ?", (rid,))
        con.execute("DELETE FROM TASKRSRC WHERE taskrsrc_id = ?", (rid,))
        tid = refs.get("task_id", row["task_id"])
        tcols = _cols(con, "TASK")
        for col, v in (c.get("rollups") or {}).items():  # the activity totals the new assignment moved
            if col in tcols:
                con.execute(f"UPDATE TASK SET {col} = ? WHERE task_id = ?", (v.get("pulled"), tid))
        who = lb.get("resource") or lb.get("role") or rid
        code = lb.get("task_code", tid)
        plan = _t("assignment {code} {who}: added locally, removed", code=code, who=who)
        return {"plan": plan, "projects": [],
                "log": [{"operation": "delete_assignment", "proj_id": c.get("proj_id"), "table": "TASKRSRC",
                         "keys": {"taskrsrc_id": rid, "task_id": tid, "task_code": code, "resource": lb.get("resource"),
                                  "role": lb.get("role")}, "before": full, "after": None,
                         "summary": "discard: " + plan}]}
    if t == "TASKRSRC" and act == "delete":  # deleted locally: put back with its server id and every column
        rid = int(keys["taskrsrc_id"])
        restore = c.get("restore")
        if not isinstance(restore, dict):
            raise ValueError(_t("assignment {rid}: the delete logged no snapshot to put it back from (written by an "
                                "older version): pull again with discard_pending=True to get it back.", rid=rid))
        if con.execute("SELECT 1 FROM TASKRSRC WHERE taskrsrc_id = ?", (rid,)).fetchone():
            raise ValueError(_t("assignment {rid}: id {rid} is in use again in the working copy; pull again to get "
                                "it back.", rid=rid))
        cols = _cols(con, "TASKRSRC")
        row = {k: v for k, v in restore.items() if k in cols}
        for k, v in fields.items():  # an edit made before the delete (a swap) goes back to its pulled value too
            if k in cols:
                row[k] = v["pulled"]
        con.execute(f"INSERT INTO TASKRSRC ({', '.join(chr(34) + k + chr(34) for k in row)}) VALUES "
                    f"({', '.join('?' * len(row))})", list(row.values()))
        tid = row.get("task_id", refs.get("task_id"))
        tcols = _cols(con, "TASK")
        for col, v in (c.get("rollups") or {}).items():  # the activity totals the delete moved: back to before
            if col in tcols and "pulled" in v:
                con.execute(f"UPDATE TASK SET {col} = ? WHERE task_id = ?", (v["pulled"], tid))
        code = lb.get("task_code", tid)
        who = lb.get("resource") or lb.get("role") or rid
        plan = _t("assignment {code} {who}: deleted locally, put back", code=code, who=who)
        return {"plan": plan, "projects": [],
                "log": [{"operation": "add_assignment", "proj_id": c.get("proj_id"), "table": "TASKRSRC",
                         "keys": {"taskrsrc_id": rid, "task_id": tid, "task_code": code, "resource": lb.get("resource"),
                                  "role": lb.get("role")}, "before": None,
                         "after": {k: row[k] for k in fields if k in row and not isinstance(row[k], (dict, list))},
                         "summary": "discard: " + plan}]}
    if t == "TASKPRED":
        pid = int(keys["task_pred_id"])
        link = _t("relationship {pred} -> {succ}", pred=lb.get("predecessor", refs.get("pred_task_id")),
                  succ=lb.get("successor", refs.get("task_id")))
        lkeys = {"task_pred_id": pid, "task_id": refs.get("task_id"), "pred_task_id": refs.get("pred_task_id"),
                 "successor": lb.get("successor"), "predecessor": lb.get("predecessor"),
                 "pred_proj_id": refs.get("pred_proj_id")}
        projects = [c.get("proj_id"), refs.get("pred_proj_id")]
        row = con.execute("SELECT * FROM TASKPRED WHERE task_pred_id = ?", (pid,)).fetchone()
        if act == "create":  # added locally: removed
            if row is not None:
                con.execute("DELETE FROM TASKPRED WHERE task_pred_id = ?", (pid,))
            before = None if row is None else {k: row[k] for k in REL_LOG_COLS}
            plan = _t("{link}: added locally, removed", link=link)
            return {"plan": plan, "projects": projects,
                    "log": [{"operation": "delete_relationship", "proj_id": c.get("proj_id"), "table": "TASKPRED",
                             "keys": lkeys, "before": before, "after": None, "summary": "discard: " + plan}]}
        if act == "update":
            if row is None:
                raise ValueError(_t("{link} is no longer in the working copy", link=link))
            cols = [k for k in fields if k in _cols(con, "TASKPRED")]
            sets = {k: fields[k]["pulled"] for k in cols}
            before = {k: row[k] for k in cols}
            full = {**sets, **{k: v for k, v in stamp("TASKPRED").items() if k in _cols(con, "TASKPRED")}}
            con.execute(f"UPDATE TASKPRED SET {', '.join(k + '=?' for k in full)} WHERE task_pred_id=?",
                        [*full.values(), pid])
            plan = _t("{link}: {items}", link=link, items=", ".join(f"{k} {before[k]!r} -> {sets[k]!r}" for k in cols))
            return {"plan": plan, "projects": projects,
                    "log": [{"operation": "update_relationship", "proj_id": c.get("proj_id"), "table": "TASKPRED",
                             "keys": lkeys, "before": before, "after": sets, "summary": "discard: " + plan}]}
        if act == "delete":  # deleted locally: put back with its server id
            vals = {k: (fields.get(k) or {}).get("pulled") for k in REL_LOG_COLS}
            if row is not None:
                raise ValueError(_t("{link}: id {pid} is in use again in the working copy", link=link, pid=pid))
            if None in (refs.get("task_id"), refs.get("pred_task_id"), vals["pred_type"]):
                raise ValueError(_t("{link}: the edit log lacks what is needed to put it back (pull again)", link=link))
            same = con.execute("SELECT task_pred_id FROM TASKPRED WHERE task_id=? AND pred_task_id=? AND pred_type=?"
                               + _alive(con, "TASKPRED", "TASKPRED"),
                               (refs["task_id"], refs["pred_task_id"], vals["pred_type"])).fetchone()
            if same is not None:
                raise ValueError(_t("{link}: a relationship of this type links these activities again in the working "
                                    "copy (TASKPRED:{same}): drop that change first", link=link, same=same[0]))
            row = {"task_pred_id": pid, "task_id": refs["task_id"], "pred_task_id": refs["pred_task_id"],
                   "proj_id": c.get("proj_id"), "pred_proj_id": refs.get("pred_proj_id") or c.get("proj_id"),
                   "pred_type": vals["pred_type"], "lag_hr_cnt": vals["lag_hr_cnt"] or 0.0, **stamp("TASKPRED", True)}
            row = {k: v for k, v in row.items() if k in _cols(con, "TASKPRED")}
            con.execute(f"INSERT INTO TASKPRED ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                        list(row.values()))
            plan = _t("{link}: deleted locally, put back ({type})", link=link,
                      type=REL_TYPES_REV.get(vals["pred_type"], vals["pred_type"]))
            return {"plan": plan, "projects": projects,
                    "log": [{"operation": "add_relationship", "proj_id": c.get("proj_id"), "table": "TASKPRED",
                             "keys": lkeys, "before": None, "after": {k: row.get(k) for k in REL_LOG_COLS},
                             "summary": "discard: " + plan}]}
    if t == "PROJWBS":
        wid, code = int(keys["wbs_id"]), lb.get("wbs_short_name", keys["wbs_id"])
        row = con.execute("SELECT * FROM PROJWBS WHERE wbs_id = ?", (wid,)).fetchone()
        wkeys = {"wbs_id": wid, "wbs_short_name": lb.get("wbs_short_name"), "wbs_name": lb.get("wbs_name")}
        if act == "update":
            if row is None:
                raise ValueError(_t("WBS {code} is no longer in the working copy", code=code))
            cols = [k for k in fields if k in _cols(con, "PROJWBS")]
            sets = {k: fields[k]["pulled"] for k in cols}
            before = {k: row[k] for k in cols}
            full = {**sets, **{k: v for k, v in stamp("PROJWBS").items() if k in _cols(con, "PROJWBS")}}
            con.execute(f"UPDATE PROJWBS SET {', '.join(k + '=?' for k in full)} WHERE wbs_id=?",
                        [*full.values(), wid])
            plan = _t("WBS {code}: {items}", code=code,
                      items=", ".join(f"{k} {before[k]!r} -> {sets[k]!r}" for k in cols))
            return {"plan": plan, "projects": [c.get("proj_id")],
                    "log": [{"operation": "update_wbs", "proj_id": c.get("proj_id"), "table": "PROJWBS",
                             "keys": wkeys, "before": before, "after": sets, "summary": "discard: " + plan}]}
        if act == "create":  # added locally: removed (the changes under it are dropped first)
            if row is None:
                raise ValueError(_t("WBS {code} is no longer in the working copy", code=code))
            kids = con.execute("SELECT COUNT(*) FROM PROJWBS WHERE parent_wbs_id = ?", (wid,)).fetchone()[0]
            tasks = con.execute("SELECT COUNT(*) FROM TASK WHERE wbs_id = ?", (wid,)).fetchone()[0]
            if kids or tasks:
                raise ValueError(_t("WBS {code} still has {n} child node(s) and {m} activities in the working copy: "
                                    "drop those changes in the same call, or drop ['all'].", code=code, n=kids,
                                    m=tasks))
            full = {k: row[k] for k in row.keys()}
            con.execute("DELETE FROM PROJWBS WHERE wbs_id = ?", (wid,))
            plan = _t("WBS {code}: added locally, removed", code=code)
            return {"plan": plan, "projects": [c.get("proj_id")],
                    "log": [{"operation": "delete_wbs", "proj_id": c.get("proj_id"), "table": "PROJWBS",
                             "keys": wkeys, "before": {**full, "full": full}, "after": None,
                             "summary": "discard: " + plan}]}
        if act == "delete":  # deleted locally: put back from the snapshot the delete logged
            snap = c.get("restore")
            if not isinstance(snap, dict) or snap.get("wbs_id") is None:
                raise ValueError(_t("WBS {code}: the delete logged no snapshot to put it back from (written by an "
                                    "older version): pull again with discard_pending=True to get it back.", code=code))
            if row is not None:
                raise ValueError(_t("WBS {code}: id {wid} is in use again in the working copy; pull again to get it "
                                    "back.", code=code, wid=wid))
            cols = _cols(con, "PROJWBS")
            rec = {k: v for k, v in snap.items() if k in cols}
            con.execute(f"INSERT INTO PROJWBS ({', '.join(chr(34) + k + chr(34) for k in rec)}) VALUES "
                        f"({', '.join('?' * len(rec))})", list(rec.values()))
            after = {k: rec.get(k) for k in ("wbs_short_name", "wbs_name", "parent_wbs_id", "seq_num")}
            plan = _t("WBS {code}: deleted locally, put back", code=code)
            return {"plan": plan, "projects": [c.get("proj_id")],
                    "log": [{"operation": "add_wbs", "proj_id": c.get("proj_id"), "table": "PROJWBS",
                             "keys": wkeys, "before": None, "after": after, "summary": "discard: " + plan}]}
    if t in ("TASKPROC", "TASKMEMO", "PROJCOST"):
        return _eppm_revert_detail(con, c, stamp)
    if t == "UDFVALUE":
        return _eppm_revert_udf(con, c, stamp)
    if t == "TASKACTV":
        return _eppm_revert_code(con, c, stamp)
    if t == "PROJPROP":
        return _eppm_revert_sched(con, c)
    raise ValueError(_t("{id}: a {table} {action} cannot be dropped (pull again)", id=c.get("id"), table=t, action=act))


def _eppm_revert_detail(con, c: dict, stamp) -> dict:
    """Give one pending step, notebook note or expense the values it had at the pull (or put a deleted one back), as
    an ordinary logged edit of the detail tools: pending.net then cancels the change."""
    t, act, keys, refs, lb = c["table"], c["action"], c["keys"], c.get("refs") or {}, c.get("labels") or {}
    fields = c.get("fields") or {}
    idcol, add_op, set_op, del_op = {
        "TASKPROC": ("proc_id", "add_step", "update_step", "delete_step"),
        "TASKMEMO": ("memo_id", "add_notebook", "set_notebook", "delete_notebook"),
        "PROJCOST": ("cost_item_id", "add_expense", "update_expense", "delete_expense")}[t]
    oid = int(keys[idcol])
    cols = _cols(con, t)
    code = lb.get("task_code", "?")
    who = (_t("step {step} of activity {code}", step=lb.get("step", oid), code=code) if t == "TASKPROC" else
           _t("notebook {topic} of activity {code}", topic=lb.get("topic", oid), code=code) if t == "TASKMEMO" else
           _t("expense {expense} of activity {code}", expense=lb.get("expense", oid), code=code))
    lkeys = {idcol: oid, "task_id": refs.get("task_id"), "task_code": code}
    for k in ("step", "topic", "expense"):
        if lb.get(k) is not None:
            lkeys[k] = lb[k]
    if t == "TASKMEMO" and refs.get("memo_type_id") is not None:
        lkeys["memo_type_id"] = refs["memo_type_id"]
    row = con.execute(f"SELECT * FROM {t} WHERE {idcol} = ?", (oid,)).fetchone()
    if act == "update":
        if row is None:
            raise ValueError(_t("{what} is no longer in the working copy", what=who))
        sets = {k: fields[k]["pulled"] for k in fields if k in cols}
        before = {k: row[k] for k in sets}
        full = {**sets, **{k: v for k, v in stamp(t).items() if k in cols}}
        con.execute(f"UPDATE {t} SET {', '.join(k + '=?' for k in full)} WHERE {idcol}=?", [*full.values(), oid])
        plan = _t("{what}: back to its pulled values", what=who)
        return {"plan": plan, "projects": [],
                "log": [{"operation": set_op, "proj_id": c.get("proj_id"), "table": t, "keys": lkeys,
                         "before": before, "after": sets, "summary": "discard: " + plan}]}
    if act == "create":  # added locally: removed
        if row is None:
            raise ValueError(_t("{what} is no longer in the working copy", what=who))
        before = {k: row[k] for k in fields if k in cols}
        con.execute(f"DELETE FROM {t} WHERE {idcol} = ?", (oid,))
        plan = _t("{what}: added locally, removed", what=who)
        return {"plan": plan, "projects": [],
                "log": [{"operation": del_op, "proj_id": c.get("proj_id"), "table": t, "keys": lkeys,
                         "before": before, "after": None, "summary": "discard: " + plan}]}
    if act == "delete":  # deleted locally: put back with its server id and the pulled values
        if row is not None:
            raise ValueError(_t("{what}: id {oid} is in use again in the working copy; pull again to get it back.",
                                what=who, oid=oid))
        rec: dict = {idcol: oid, "task_id": refs.get("task_id")}
        if c.get("proj_id") is not None:
            rec["proj_id"] = c.get("proj_id")
        if t == "TASKMEMO" and refs.get("memo_type_id") is not None:
            rec["memo_type_id"] = refs["memo_type_id"]
        rec.update({k: v["pulled"] for k, v in fields.items() if k in cols})
        rec = {k: v for k, v in rec.items() if k in cols and (v is not None or k in (idcol, "task_id"))}
        con.execute(f"INSERT INTO {t} ({', '.join(chr(34) + k + chr(34) for k in rec)}) VALUES "
                    f"({', '.join('?' * len(rec))})", list(rec.values()))
        plan = _t("{what}: deleted locally, put back", what=who)
        return {"plan": plan, "projects": [],
                "log": [{"operation": add_op, "proj_id": c.get("proj_id"), "table": t, "keys": lkeys,
                         "before": None, "after": {k: rec.get(k) for k in fields}, "summary": "discard: " + plan}]}
    raise ValueError(_t("{id}: a {table} {action} cannot be dropped (pull again)", id=c.get("id"), table=t, action=act))


def _eppm_revert_udf(con, c: dict, stamp) -> dict:
    """Give one pending activity UDF value back the value it had at the pull: a value the pull did not have is
    removed (clear_udf), a cleared pulled value is put back, a changed one gets its pulled value (update_udf). An
    ordinary logged edit, so pending.net then cancels the change."""
    keys, lb, fields = c["keys"], c.get("labels") or {}, c.get("fields") or {}
    uid, fk, act = int(keys["udf_type_id"]), int(keys["fk_id"]), c["action"]
    label, code = lb.get("udf", uid), lb.get("task_code", fk)
    who = _t("UDF {udf} of activity {code}", udf=label, code=code)
    cols = _cols(con, "UDFVALUE")
    y = con.execute("SELECT * FROM UDFTYPE WHERE udf_type_id = ?", (uid,)).fetchone() if _cols(con, "UDFTYPE") else None
    ldt = y["logical_data_type"] if y is not None else None
    col = ("udf_code_id" if ldt == "FT_CODE" else UDF_VALUE.get(ldt, "udf_text")) if ldt else None
    if col not in cols:  # the type is not in UDFTYPE: the column the edit logged is the one to give back
        col = next((k for k in fields if k in cols), None)
    if col is None:
        raise ValueError(_t("{what}: the working copy has no value column for it (pull again)", what=who))
    pulled = (fields.get(col) or {}).get("pulled")
    lkeys = {"udf_type_id": uid, "fk_id": fk, "task_code": lb.get("task_code"), "udf": label}
    row = con.execute("SELECT * FROM UDFVALUE WHERE udf_type_id = ? AND fk_id = ?", (uid, fk)).fetchone()
    if act == "delete" and pulled is not None:  # cleared locally: the pulled value (which may be NULL) is put back
        rec = {"udf_type_id": uid, "fk_id": fk, "proj_id": c.get("proj_id"), col: pulled,
               **{k: v for k, v in stamp("UDFVALUE", create=True).items() if k in cols}}
        rec = {k: v for k, v in rec.items() if k in cols}
        con.execute(f"INSERT INTO UDFVALUE ({', '.join(chr(34) + k + chr(34) for k in rec)}) VALUES "
                    f"({', '.join('?' * len(rec))})", list(rec.values()))
        plan = _t("{what}: back to its pulled value", what=who)
        return {"plan": plan, "projects": [c.get("proj_id")],
                "log": [{"operation": "update_udf", "proj_id": c.get("proj_id"), "table": "UDFVALUE", "keys": lkeys,
                         "before": None, "after": {col: pulled}, "summary": "discard: " + plan}]}
    if pulled is None or act == "delete":  # the pull had no value here: the row is removed
        before = {col: row[col]} if row is not None else {}
        con.execute("DELETE FROM UDFVALUE WHERE udf_type_id = ? AND fk_id = ?", (uid, fk))
        plan = _t("{what}: added locally, removed", what=who)
        return {"plan": plan, "projects": [c.get("proj_id")],
                "log": [{"operation": "clear_udf", "proj_id": c.get("proj_id"), "table": "UDFVALUE", "keys": lkeys,
                         "before": before, "after": None, "summary": "discard: " + plan}]}
    if row is None:
        raise ValueError(_t("{what} is no longer in the working copy", what=who))
    before = {col: row[col]}
    sets = {col: pulled, **{k: v for k, v in stamp("UDFVALUE").items() if k in cols}}
    con.execute(f"UPDATE UDFVALUE SET {', '.join(k + ' = ?' for k in sets)} WHERE udf_type_id = ? AND fk_id = ?",
                [*sets.values(), uid, fk])
    plan = _t("{what}: back to its pulled value", what=who)
    return {"plan": plan, "projects": [c.get("proj_id")],
            "log": [{"operation": "update_udf", "proj_id": c.get("proj_id"), "table": "UDFVALUE", "keys": lkeys,
                     "before": before, "after": {col: pulled}, "summary": "discard: " + plan}]}


def _eppm_revert_code(con, c: dict, stamp) -> dict:
    """Give one pending activity code value back the code it had at the pull: a code the pull did not have is removed
    (clear_activity_code), a cleared pulled code is put back, a replaced one gets its pulled code
    (update_activity_code). An ordinary logged edit, so pending.net then cancels the change."""
    keys, lb, fields = c["keys"], c.get("labels") or {}, c.get("fields") or {}
    tid, typ, act = int(keys["task_id"]), int(keys["actv_code_type_id"]), c["action"]
    code, tname = lb.get("task_code", tid), lb.get("code_type", typ)
    who = _t("activity code {type} of activity {code}", type=tname, code=code)
    pulled = (fields.get("actv_code_id") or {}).get("pulled")
    lkeys = {"task_id": tid, "actv_code_type_id": typ, "task_code": lb.get("task_code"),
             "code_type": lb.get("code_type")}
    cols = _cols(con, "TASKACTV")
    row = con.execute("SELECT * FROM TASKACTV WHERE task_id = ? AND actv_code_type_id = ?", (tid, typ)).fetchone()
    if act == "delete" and pulled is not None:  # cleared locally: the pulled code is put back
        rec = {"task_id": tid, "actv_code_type_id": typ, "actv_code_id": pulled, "proj_id": c.get("proj_id"),
               **{k: v for k, v in stamp("TASKACTV", create=True).items() if k in cols}}
        rec = {k: v for k, v in rec.items() if k in cols}
        con.execute(f"INSERT INTO TASKACTV ({', '.join(chr(34) + k + chr(34) for k in rec)}) VALUES "
                    f"({', '.join('?' * len(rec))})", list(rec.values()))
        plan = _t("{what}: back to its pulled code", what=who)
        return {"plan": plan, "projects": [c.get("proj_id")],
                "log": [{"operation": "update_activity_code", "proj_id": c.get("proj_id"), "table": "TASKACTV",
                         "keys": lkeys, "before": None, "after": {"actv_code_id": pulled},
                         "summary": "discard: " + plan}]}
    if pulled is None or act == "delete":  # the pull had no code here: the row is removed
        before = {"actv_code_id": row["actv_code_id"]} if row is not None else {}
        con.execute("DELETE FROM TASKACTV WHERE task_id = ? AND actv_code_type_id = ?", (tid, typ))
        plan = _t("{what}: added locally, removed", what=who)
        return {"plan": plan, "projects": [c.get("proj_id")],
                "log": [{"operation": "clear_activity_code", "proj_id": c.get("proj_id"), "table": "TASKACTV",
                         "keys": lkeys, "before": before, "after": None, "summary": "discard: " + plan}]}
    if row is None:
        raise ValueError(_t("{what} is no longer in the working copy", what=who))
    before = {"actv_code_id": row["actv_code_id"]}
    sets = {"actv_code_id": pulled, **{k: v for k, v in stamp("TASKACTV").items() if k in cols}}
    con.execute(f"UPDATE TASKACTV SET {', '.join(k + ' = ?' for k in sets)} WHERE task_id = ? AND "
                "actv_code_type_id = ?", [*sets.values(), tid, typ])
    plan = _t("{what}: back to its pulled code", what=who)
    return {"plan": plan, "projects": [c.get("proj_id")],
            "log": [{"operation": "update_activity_code", "proj_id": c.get("proj_id"), "table": "TASKACTV",
                     "keys": lkeys, "before": before, "after": {"actv_code_id": pulled},
                     "summary": "discard: " + plan}]}


def _eppm_revert_sched(con, c: dict) -> dict:
    """Drop a pending change of a project's scheduling options: PROJPROP 'scheduling' takes the pulled value of
    every changed option back, as an ordinary set_schedule_options edit (pending.net then cancels the change)."""
    from p6mcp.core import props as _props
    pid = int(c["keys"]["proj_id"])
    fields = c.get("fields") or {}
    if str(c["keys"].get("prop_name") or "").lower() != "scheduling":
        raise ValueError(_t("{id}: this project setting cannot be dropped (pull again)", id=c.get("id")))
    row = con.execute("SELECT * FROM PROJPROP WHERE proj_id = ? AND prop_name = 'scheduling'", (pid,)).fetchone()
    if row is None:
        raise ValueError(_t("the schedule options of project {project} are no longer in the working copy",
                            project=c.get("project") or pid))
    pulled = {k: (v or {}).get("pulled") for k, v in fields.items()}
    before = {k: (v or {}).get("local") for k, v in fields.items()}
    lpl, vals = None, {}
    for k, v in pulled.items():
        if k == "levelprioritylist":
            lpl = _props._xer_lpl(v) if v else []
        elif k == "key_activity_for_multiple_longest_paths":  # the log holds the Activity ID: stored as a task_id
            vals[k] = "-99" if v in (None, "", "(none)") else _props._key_task(con, pid, v)
        elif v is not None:
            vals[k] = str(v)
    if vals or lpl is not None:
        _props._set_props(con, pid, "scheduling", vals, lpl, _now_str(con))
    after = dict(pulled)
    if lpl is not None:
        after["levelprioritylist"] = _props._lpl_text(lpl) if lpl else None
    plan = _t("schedule options of {project}: {items}", project=c.get("project") or pid,
              items=", ".join(f"{k} {before.get(k)!r} -> {after.get(k)!r}" for k in pulled))
    return {"plan": plan, "projects": [c.get("proj_id")],
            "log": [{"operation": "set_schedule_options", "proj_id": pid, "project": c.get("project"),
                     "table": "PROJPROP", "keys": {"proj_id": pid, "prop_name": "scheduling"}, "before": before,
                     "after": after, "summary": "discard: " + plan}]}


def _wbs_depends(x: dict, wid: int) -> bool:
    """Whether pending change x puts a WBS node or an activity under the locally added WBS node wid."""
    col = "wbs_id" if x["table"] == "TASK" else "parent_wbs_id" if x["table"] == "PROJWBS" else None
    if col is None or x["action"] == "delete":
        return False
    v = ((x.get("fields") or {}).get(col) or {}).get("local")
    return v is not None and not isinstance(v, bool) and str(v).lstrip("-").isdigit() and int(v) == int(wid)


@_tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False})
def p6_eppm_discard(changes: list[str], confirm: bool = False) -> dict:
    """P6 EPPM mode: drop pending changes of the local working copy, by their id in p6_eppm_status
    (pending.changes[].id, also given with each conflict of a p6_eppm_push dry run), or ["all"]. Each object
    gets back the values it had at the pull and stops counting as pending; the other changes stay pending.
    The server is not touched. Use it after a push conflict on one change, instead of a new pull that drops
    every change."""
    _eppm_profile()
    if not _state.EPPM_MANIFEST:
        raise ValueError(_t("Nothing pulled yet: there is nothing to discard."))
    want = list(dict.fromkeys(str(x).strip() for x in (changes or []) if str(x).strip()))
    if not want:
        raise ValueError(_t("Name the changes to drop: their id in p6_eppm_status (pending.changes), or ['all']."))
    pend = _eppm_pending()
    by_id = {c["id"]: c for c in pend}
    if [w.lower() for w in want] == ["all"]:
        sel = pend
    else:
        unknown = [w for w in want if w not in by_id]
        if unknown:
            ids = ", ".join(list(by_id)[:20]) or "none"
            raise ValueError(_t("Not a pending change: {unknown}. Pending: {ids}.", unknown=", ".join(unknown),
                                ids=ids))
        sel = [by_id[w] for w in want]
    if not sel:
        return {"applied": False, "error": _t("No pending change to drop.")}
    chosen = {x["id"] for x in sel}
    for c in sel:  # an activity added locally: its own new relationships and assignments go with it
        if c["table"] == "TASK" and c["action"] == "create":
            tid = c["keys"]["task_id"]
            deps = [x["id"] for x in pend if x["id"] not in chosen and x["table"] in ("TASKPRED", "TASKRSRC")
                    and tid in ((x.get("refs") or {}).get("task_id"), (x.get("refs") or {}).get("pred_task_id"))]
            if deps:
                raise ValueError(_t("activity {code} has pending relationships or assignments of its own ({ids}): "
                                    "drop them in the same call, or drop ['all'].", code=c["labels"].get("task_code", tid),
                                    ids=", ".join(deps[:10])))
    for c in sel:  # a WBS node added locally: the pending nodes and activities under it go with it
        if c["table"] == "PROJWBS" and c["action"] == "create":
            wid = c["keys"]["wbs_id"]
            deps = [x["id"] for x in pend if x["id"] not in chosen and _wbs_depends(x, wid)]
            if deps:
                code = (c.get("labels") or {}).get("wbs_short_name", wid)
                raise ValueError(_t("WBS {code} has pending nodes or activities under it ({ids}): drop them in the "
                                    "same call, or drop ['all'].", code=code, ids=", ".join(deps[:10])))
    # children and the changes of other tables first, then the locally added WBS nodes deepest first (a child's
    # local id is always higher than its parent's), so that a node is only removed once nothing names it
    sel = sorted(sel, key=lambda c: (1, -int(c["keys"]["wbs_id"]))
                 if c["table"] == "PROJWBS" and c["action"] == "create" else (0, 0))
    with _write_session(confirm) as (con, backup):
        plan, log, projects = [], [], set()
        for c in sel:
            r = _eppm_revert(con, c)
            plan.append(_t("  {id}: {plan}", id=c["id"], plan=r["plan"]))
            log += r["log"]
            projects |= {x for x in r["projects"] if x is not None}
        left = len(pend) - len(sel)
        plan = ([_t("Drop {n} pending change(s) from the working copy (the server is not touched); {left} stay "
                    "pending", n=len(sel), left=left)] + plan)
        if backup:
            plan.append(_t("Backup: {path}", path=backup))
        res = _commit(con, plan, confirm, projects=tuple(projects), log=log)
    if confirm and res.get("applied"):
        res["next"] = _t("Dropped from the working copy: these objects hold their pulled values again. "
                         "p6_eppm_status lists what is still pending.")
    return res


@_tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True})
def p6_eppm_schedule(projects: Optional[list[str]] = None, new_data_date: Optional[DateTimeStr] = None,
                     pull_after: bool = True, confirm: bool = False) -> dict:
    """P6 EPPM mode: schedule projects on the server with P6's own scheduler (F9 in P6), wait for the job,
    return P6's scheduling log, then pull them again so the tools read the new dates.
    projects: Project IDs (default: the pulled ones). new_data_date: move the data date (YYYY-MM-DD
    [HH:MM]); omitted, the data date stays. It rewrites the dates of every activity on the server: ask the
    user first. With pull_after, it is refused while local changes are pending (push them first)."""
    from p6mcp.eppm import jobs, rest
    p = _eppm_profile()
    m = _state.EPPM_MANIFEST or {}
    names = [str(x).strip() for x in (projects or [x["project_id"] for x in m.get("projects", [])]) if str(x).strip()]
    if not names:
        raise ValueError(_t("Name the projects to schedule (Project IDs, see p6_eppm_projects)."))
    dd = None
    if new_data_date:
        dd = _parse_dt(new_data_date, "new_data_date")[0].strftime("%Y-%m-%dT%H:%M:%S")
    waiting = _eppm_pending() if pull_after else []
    try:
        with _eppm_session(p) as sess:
            targets = _eppm_targets(sess, names)
            plan = _eppm_schedule_lines(p, targets, dd)
            if pull_after:
                plan.append(_t("Then pull them again into the working copy"))
            mismatch = _plan_gate(plan, confirm)
            if not confirm:
                out = {"dry_run": True, "would_do": plan,
                       "note": _t("P6 rewrites the early and late dates and the float of every activity of these "
                                  "projects on the server.")}
                if waiting:
                    out.update(would_refuse=True, refuse_reasons=[
                        _t("{n} local change(s) are pending: push them (p6_eppm_push) before scheduling, or schedule "
                           "with pull_after=False", n=len(waiting))])
                return out
            if mismatch:
                return {"applied": False, "error": mismatch}
            if waiting:
                return {"applied": False, "error": _t("{n} local change(s) are pending: push them first.",
                                                      n=len(waiting))}
            job = jobs.schedule(sess, [int(t["ObjectId"]) for t in targets], dd)
    except (rest.EppmError, jobs.JobError) as e:
        raise ValueError(str(e)) from None
    return _eppm_scheduled(p, targets, job, dd, plan, pull_after, "p6_eppm_schedule")
