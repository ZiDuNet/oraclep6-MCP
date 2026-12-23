"""Working copy of P6 EPPM projects (docs/EPPM_PLAN.md sections 3.1 and 3.3).

One SQLite file per server profile, %LOCALAPPDATA%\\P6MCP\\eppm\\<profile>\\working.db, with P6's table and column
names, so every read tool of the server runs on it unchanged. `pull.json` beside it records the server, the route,
the pulled projects (Project ID, ObjectId, baseline), the pull time and the largest LastUpdateDate read (the
"changed since" stamp of the conflict check, without its offset).

A pull rebuilds the whole file for the set of pulled projects (the new one added): a temporary file is filled and
checked, then replaces the old one, so a failed pull leaves the previous copy intact. Ids are the server's
(SQL task_id = REST ObjectId). The SQL route copies rows as stored; the schedule options are not in the PMDB, so
they come from REST `scheduleOptions` into PROJPROP 'scheduling' through the server's own writer. The REST route
(no SQL account) builds the copy from the server's XER export with the XER mode's builder, then adds the schedule
options and the baseline links the same way.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Iterable, Optional

from p6mcp import config
from p6mcp.eppm import sql as _sql
from p6mcp.messages import _t

MANIFEST_FILE = "pull.json"
STORE_VERSION = 3  # 2: the file is named after the profile (the edit log keys its entries by file name);
#                    3: NEXTKEY also seeds TASK and TASKRSRC for activities and assignments added in the copy
# Rows created locally (a new relationship) get ids from here up, above every server ObjectId: the push sends them
# as creations and maps them to the ObjectIds the server returns. Seeded in NEXTKEY for each LOCAL_KEYS table.
LOCAL_ID_BASE = 2_000_000_000
# WBS nodes, activities, relationships, assignments and activity details (steps, notebooks, expenses) the user adds
# locally get ids above the server's; the push creates them on the server and writes the server's ObjectIds back
# (eppm.push.remap)
LOCAL_KEYS = (("TASKPRED", "task_pred_id"), ("TASK", "task_id"), ("TASKRSRC", "taskrsrc_id"),
              ("PROJWBS", "wbs_id"), ("TASKPROC", "proc_id"), ("TASKMEMO", "memo_id"), ("PROJCOST", "cost_item_id"))
BATCH = 1000

# (table, WHERE clause with {S} = the pulled project ids, optional table)
TABLES: tuple[tuple[str, str, bool], ...] = (
    ("PROJECT", "proj_id IN ({S}) OR project_flag = 'N'", False),
    ("PROJWBS", "proj_id IN ({S}) OR proj_id IN (SELECT proj_id FROM {PROJECT} WHERE project_flag = 'N')", False),
    ("TASK", "proj_id IN ({S})", False),
    ("TASKPRED", "proj_id IN ({S}) AND pred_proj_id IN ({S})", False),
    ("CALENDAR", "", False),
    ("TASKRSRC", "proj_id IN ({S})", True),
    ("RSRC", "rsrc_id IN (SELECT rsrc_id FROM {TASKRSRC} WHERE proj_id IN ({S}))", True),
    ("ROLES", "role_id IN (SELECT role_id FROM {TASKRSRC} WHERE proj_id IN ({S}))", True),
    ("ACTVTYPE", "", True),
    ("ACTVCODE", "", True),
    ("TASKACTV", "proj_id IN ({S})", True),
    ("UDFTYPE", "", True),
    ("UDFCODE", "", True),
    ("UDFVALUE", "proj_id IN ({S})", True),
    ("MEMOTYPE", "", True),
    ("TASKMEMO", "proj_id IN ({S})", True),
    ("TASKPROC", "proj_id IN ({S})", True),
    ("COSTTYPE", "", True),
    ("PROJCOST", "proj_id IN ({S})", True),
    ("ROLERATE", "role_id IN (SELECT role_id FROM {TASKRSRC} WHERE proj_id IN ({S}))", True),
    ("PREFER", "", True),
    ("NEXTKEY", "", True),
)
INDEXES = (("TASK", "task_id"), ("TASK", "task_code"), ("TASK", "proj_id"), ("TASKPRED", "task_id"),
           ("TASKPRED", "pred_task_id"), ("PROJWBS", "wbs_id"), ("PROJWBS", "proj_id"), ("TASKRSRC", "task_id"),
           ("TASKACTV", "task_id"), ("UDFVALUE", "fk_id"), ("CALENDAR", "clndr_id"))

# REST scheduleOptions -> PROJPROP 'scheduling' (keys of the server's SCHED_SPEC); values are text on the wire
SCHED_FLAGS = {
    "MakeOpenEndedActivitiesCritical": "sched_open_critical_flag",
    "StartToStartLagCalculationType": "sched_lag_early_start_flag",  # true = from early start
    "UseExpectedFinishDates": "sched_use_expect_end_flag",
    "CalculateFloatBasedOnFinishDate": "sched_use_project_end_date_for_float",
    "MultipleFloatPathsEnabled": "enable_multiple_longest_path_calc",
    "MultipleFloatPathsUseTotalFloat": "use_total_float_multiple_longest_paths",
    "LevelAllResources": "level_all_rsrc_flag",
    "LevelWithinFloat": "level_within_float_flag",
    "PreserveScheduledEarlyAndLateDates": "level_keep_sched_date_flag",
    "IncludeExternalResAss": "level_outer_assign_flag",
}
SCHED_NUMS = {"MaximumMultipleFloatPaths": "max_multiple_longest_path", "MinFloatToPreserve": "level_float_thrs_cnt",
              "OverAllocationPercentage": "level_over_alloc_pct",
              "ExternalProjectPriorityLimit": "level_outer_assign_priority"}
OOS = {"retained logic": ("Y", "N"), "progress override": ("N", "Y"), "actual dates": ("N", "N")}
FLOAT_TYPE = {"finish": "FT_FF", "start": "FT_SS", "smallest": "FT_Min"}
LAG_CAL = {"predecessor": "rcal_Predecessor", "successor": "rcal_Successor", "24": "rcal_24Hour",
           "project": "rcal_ProjDefault"}


class PullError(ValueError):
    """A pull failed; the message is meant for the user. The previous working copy is unchanged."""


def _safe(name: str) -> str:
    return re.sub(r"[^\w.-]+", "_", name).strip("._") or "server"


def store_dir(profile_name: str) -> str:
    return os.path.join(config.localdata_dir(), "eppm", _safe(profile_name))


def store_path(profile_name: str) -> str:
    """eppm_<profile>.db: a name of its own, so the edit log (one folder, entries keyed by file name) keeps the
    servers apart."""
    return os.path.join(store_dir(profile_name), f"eppm_{_safe(profile_name)}.db")


SNAPSHOT_DIR = "snapshots"


def snapshot(profile_name: str, keep: int = 10) -> str:
    """Copy the working copy just before a push (the local edits stay recoverable when the push went wrong):
    <store>/snapshots/eppm_<stamp>.db, the newest `keep` copies kept. Returns the path of the copy."""
    src = store_path(profile_name)
    folder = os.path.join(store_dir(profile_name), SNAPSHOT_DIR)
    os.makedirs(folder, exist_ok=True)
    dst = os.path.join(folder, f"eppm_{datetime.now():%Y%m%d_%H%M%S_%f}.db")
    tmp = dst + ".tmp"
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
    olds = sorted(f for f in os.listdir(folder) if f.startswith("eppm_") and f.endswith(".db"))
    for f in (olds[:-keep] if keep > 0 else olds):
        try:
            os.remove(os.path.join(folder, f))
        except OSError:
            pass
    return dst


def read_manifest(profile_name: str) -> Optional[dict]:
    path = os.path.join(store_dir(profile_name), MANIFEST_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            m = json.load(fh)
    except (OSError, ValueError):
        return None
    if m.get("store_version") != STORE_VERSION or not os.path.isfile(store_path(profile_name)):
        return None
    return m


def update_manifest(profile_name: str, pushed_entries: Iterable[str] = (), push: Optional[dict] = None,
                    pushed_activities: Optional[dict] = None, discarded_entries: Iterable[str] = (),
                    id_map: Optional[dict] = None) -> dict:
    """Record a push in pull.json: the edit log entries it sent (no longer pending), a short summary and
    pushed_activities = {activity ObjectId: its server LastUpdateDate read just after the push}, so that
    p6_eppm_status does not report the user's own push as a change made by someone else on the server.
    id_map = {"TABLE:<local id>": server ObjectId}: objects created in the copy that a push sent to the server
    (pending.net and the push read later changes of theirs with the server's id)."""
    m = read_manifest(profile_name)
    if m is None:
        raise PullError(_t("No working copy to update."))
    m["pushed_entries"] = list(dict.fromkeys(list(m.get("pushed_entries", [])) + list(pushed_entries)))
    # A discarded local edit remains in the shared edit log. Keep its identity in the manifest so a
    # pull made in the same Windows clock tick cannot resurrect it as a new pending change.
    m["discarded_entries"] = list(dict.fromkeys(list(m.get("discarded_entries", [])) + list(discarded_entries)))
    if pushed_activities:
        m["pushed_activities"] = {**m.get("pushed_activities", {}), **pushed_activities}
    if push:
        m["pushes"] = (m.get("pushes", []) + [push])[-20:]
    if id_map:
        m["id_map"] = {**m.get("id_map", {}), **id_map}
    path = os.path.join(store_dir(profile_name), MANIFEST_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(m, fh, indent=2)
    os.replace(tmp, path)
    return m


def _value(v: Any) -> Any:
    """A driver value -> what the standalone database stores (dates as 'YYYY-MM-DD HH:MM:SS' text). An Oracle BLOB
    or CLOB comes as a LOB object (oracledb's default): its content is read, bytes or text."""
    if hasattr(v, "read") and not isinstance(v, (str, bytes, bytearray, memoryview)):
        v = v.read()
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d 00:00:00")
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() and abs(v) < 2 ** 63 else float(v)
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, memoryview):
        return bytes(v)
    return v


IN_MAX = 1000  # Oracle refuses an IN list of more than 1000 items (ORA-01795)


def _in_lists(where: str, ids: Iterable[int]) -> str:
    """Every 'col IN ({S})' / 'col NOT IN ({S})' of a WHERE template filled with the ids, in groups of IN_MAX."""
    ids = list(ids)
    groups = [",".join(str(int(i)) for i in ids[k:k + IN_MAX]) for k in range(0, len(ids), IN_MAX)] or ["NULL"]

    def one(m: re.Match) -> str:
        col, neg = m.group(1), m.group(2) or ""
        parts = [f"{col} {neg}IN ({g})" for g in groups]
        return parts[0] if len(parts) == 1 else "(" + (" AND " if neg else " OR ").join(parts) + ")"
    return re.sub(r"([\w.]+) (NOT )?IN \(\{S\}\)", one, where)


def _affinity(col: str) -> str:
    """Column type of the copy from the P6 column name (the XER store's hints): ids and counters INTEGER, hours,
    quantities, costs and percentages REAL, the rest untyped (values kept as the driver gave them). A driver gives
    decimal columns as Decimal, stored as int when whole: without REAL, hours / hours per day would be an integer
    division in SQLite (12 / 8 = 1)."""
    from p6mcp import xerstore
    if col.endswith(xerstore.INT_HINTS) or col in xerstore.INT_HINTS:
        return " INTEGER"
    if col.endswith(xerstore.NUM_HINTS) or col in xerstore.NUM_HINTS:
        return " REAL"
    return ""


def _copy_table(cur, out: sqlite3.Connection, sqlcfg: dict, table: str, where: str,
                ids: "str | Iterable[int]") -> Optional[int]:
    """Rows of one PMDB table into the working copy; None when the table cannot be read (optional tables).
    where: a template with {S} = the ids (IN lists) and {TABLE} = a qualified table name."""
    if isinstance(ids, str):
        ids = [int(i) for i in ids.split(",") if i.strip()]
    names = {t: _sql.table(sqlcfg, t) for t in set(re.findall(r"\{([A-Z_]+)\}", where or ""))}
    clause = _in_lists(where, ids).format(**names) if where else ""
    q = f"SELECT * FROM {_sql.table(sqlcfg, table)}" + (f" WHERE {clause}" if clause else "")
    cur.execute(q)
    cols = [d[0].lower() for d in cur.description or []]
    if not cols:
        return None
    out.execute(f'CREATE TABLE "{table}" ({", ".join(f"{c!s}{_affinity(c)}" for c in cols)})')
    ins = f'INSERT INTO "{table}" VALUES ({", ".join("?" for _ in cols)})'
    n = 0
    while True:
        rows = cur.fetchmany(BATCH)
        if not rows:
            break
        out.executemany(ins, [tuple(_value(v) for v in r) for r in rows])
        n += len(rows)
    return n


def sched_values(row: dict, task_ids: Callable[[str], Optional[int]],
                 task_ids_by_id: Optional[Callable[[str], Optional[int]]] = None
                 ) -> tuple[dict, Optional[list], list[str]]:
    """REST scheduleOptions row -> (PROJPROP 'scheduling' values, level priority list, warnings). task_ids maps an
    Activity ID (the server's MultipleFloatPathsEndingActivityShortName) to the working copy task_id, task_ids_by_id
    maps a server task ObjectId (MultipleFloatPathsEndingActivityObjectId) to the same."""
    vals, warn = {}, []

    def flag(v) -> Optional[str]:
        s = str(v).strip().lower()
        return "Y" if s in ("true", "y", "yes", "1") else "N" if s in ("false", "n", "no", "0") else None

    for k, key in SCHED_FLAGS.items():
        if k in row and flag(row[k]) is not None:
            vals[key] = flag(row[k])
    for k, key in SCHED_NUMS.items():
        try:
            if row.get(k) not in (None, ""):
                vals[key] = str(float(row[k]))
        except ValueError:
            warn.append(_t("schedule option {option}={value!r} is not a number: the default is kept", option=k,
                           value=row[k]))
    ign = flag(row.get("IgnoreOtherProjectRelationships", ""))
    if ign is not None:
        vals["sched_outer_depend_type"] = "SD_None" if ign == "Y" else "SD_Both"
    text = str(row.get("OutOfSequenceScheduleType") or "").strip().lower()
    if text in OOS:
        vals["sched_retained_logic"], vals["sched_progress_override"] = OOS[text]
    elif text:
        warn.append(_t("out of sequence option {value!r} not known: the default is kept",
                       value=row["OutOfSequenceScheduleType"]))
    for field, table, key in (("ComputeTotalFloatType", FLOAT_TYPE, "sched_float_type"),
                              ("RelationshipLagCalendar", LAG_CAL, "sched_calendar_on_relationship_lag")):
        text = str(row.get(field) or "").strip().lower()
        hit = next((v for w, v in table.items() if text.startswith(w)), None)
        if hit:
            vals[key] = hit
        elif text:
            warn.append(_t("schedule option {option}={value!r} not known: the default is kept", option=field,
                           value=row[field]))
    # the key activity: P6 EPPM 25.12 leaves MultipleFloatPathsEndingActivityShortName empty when the key
    # activity was set through PUT /scheduleOptions (measured, docs/EPPM_PLAN.md section 19); the ObjectId is
    # then the only name the server answers, and a pulled activity's working copy task_id is that ObjectId
    end = str(row.get("MultipleFloatPathsEndingActivityShortName") or "").strip()
    end_id = str(row.get("MultipleFloatPathsEndingActivityObjectId") or "").strip()
    if end_id in ("0", "None"):
        end_id = ""
    tid = task_ids(end) if end else None
    if tid is None and end_id and task_ids_by_id is not None:
        tid = task_ids_by_id(end_id)
    if tid:
        vals["key_activity_for_multiple_longest_paths"] = str(tid)
    elif end:
        vals["key_activity_for_multiple_longest_paths"] = "-99"
        warn.append(_t("multiple float paths ending activity {code!r} not found in the project: none kept",
                       code=end))
    elif end_id:
        vals["key_activity_for_multiple_longest_paths"] = "-99"
        warn.append(_t("multiple float paths ending activity ObjectId {id} is not an activity of the project: "
                       "none kept", id=end_id))
    lpl = [(f, o) for f, o in re.findall(r"\(0\|\|(\w+)\(sort_type\|(ASC|DESC)", str(row.get("PriorityList") or ""))]
    return vals, (lpl or None), warn


SCHED_FIELDS = list(SCHED_FLAGS) + list(SCHED_NUMS) + [
    "IgnoreOtherProjectRelationships", "OutOfSequenceScheduleType", "ComputeTotalFloatType", "RelationshipLagCalendar",
    "MultipleFloatPathsEndingActivityShortName", "MultipleFloatPathsEndingActivityObjectId", "PriorityList",
    "ProjectObjectId"]
ROUTES = ("auto", "sql", "rest")


def _session(profile: dict, password: str, rest_opener: Optional[Callable] = None,
             sql_password: Optional[str] = None, sql_module: Any = None):
    from p6mcp import eppm
    from p6mcp.eppm import rest
    return rest.from_profile(profile, password, opener=rest_opener() if rest_opener else None,
                             lock_check=eppm.lock_check(profile, sql_password,
                                                        (lambda _d: sql_module) if sql_module is not None else None))


def _wanted(profile: dict, project_ids: Iterable[str]) -> set[str]:
    old = read_manifest(profile["name"]) or {}
    wanted = {str(p).strip() for p in project_ids if str(p).strip()}
    wanted |= {p["project_id"] for p in old.get("projects", [])}
    if not wanted:
        raise PullError(_t("Name at least one project (its Project ID)."))
    return wanted


def _server_info(sess, wanted: set[str], include_baseline: bool) -> tuple[list, list[dict], dict]:
    """(project list, the pulled projects, their REST schedule options), read with the user's own rights."""
    listed = sess.read("project", ["ObjectId", "Id", "Name", "CurrentBaselineProjectObjectId", "DataDate",
                                   "LastUpdateDate"])
    by_id = {str(p.get("Id", "")).lower(): p for p in listed}
    missing = sorted(w for w in wanted if w.lower() not in by_id)
    if missing:
        raise PullError(_t("Not found among the projects this P6 user can read: {missing}",
                           missing=", ".join(missing)))
    projects = []
    for w in sorted(wanted, key=str.lower):
        p = by_id[w.lower()]
        bl = p.get("CurrentBaselineProjectObjectId")
        projects.append({"project_id": p["Id"], "object_id": int(p["ObjectId"]), "name": p.get("Name"),
                         "baseline_object_id": int(bl) if include_baseline and bl not in (None, "") else None})
    sched_rows = {}
    for p in projects:
        rows = sess.read("scheduleOptions", SCHED_FIELDS, f"ProjectObjectId :eq: {p['object_id']}")
        sched_rows[p["object_id"]] = rows[0] if rows else None
        # the latest activity change, read before the copy: an activity edit does not change the project's
        # LastUpdateDate, so that alone would start p6_eppm_status's comparison too early (an activity changed
        # before the pull, already in the copy, counted as changed since; seen on P6 EPPM 25.12)
        acts = sess.read("activity", ["ObjectId", "LastUpdateDate"], f"ProjectObjectId :eq: {p['object_id']}")
        p["_stamp"] = max((str(a.get("LastUpdateDate") or "")[:19] for a in acts), default="")
    return listed, projects, sched_rows


def _write(profile: dict, tmp: str, route: str, started: datetime, listed: list, projects: list[dict],
           counts: dict, warnings: list[str]) -> dict:
    oids = {p["object_id"] for p in projects}
    stamp = max([str(p.get("LastUpdateDate") or "")[:19] for p in listed if int(p["ObjectId"]) in oids]
                + [p.pop("_stamp", "") for p in projects], default="")
    previous = read_manifest(profile["name"]) or {}
    manifest = {"store_version": STORE_VERSION, "server": profile["base_url"], "profile": profile["name"],
                "route": route, "pulled_at": started.isoformat(timespec="seconds"),
                "pulled_ts": started.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],  # edit log precision (pending changes)
                "seconds": round((datetime.now() - started).total_seconds(), 2),
                "server_stamp": stamp[:19], "projects": projects, "rows": counts, "warnings": warnings}
    if previous.get("discarded_entries"):
        manifest["discarded_entries"] = list(dict.fromkeys(previous["discarded_entries"]))
    os.replace(tmp, store_path(profile["name"]))
    with open(os.path.join(store_dir(profile["name"]), MANIFEST_FILE), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    return manifest


def _temp(profile: dict) -> str:
    folder = store_dir(profile["name"])
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".working.", suffix=".db", dir=folder)
    os.close(fd)
    return tmp


def _drop(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def pull(profile: dict, project_ids: Iterable[str], password: str, sql_password: Optional[str] = None,
         include_baseline: bool = True, route: str = "auto", **kw) -> dict:
    """Pull by SQL when the profile has a SQL account with a password and its driver (route auto), else by REST."""
    if route not in ROUTES:
        raise PullError(_t("route must be one of {routes}", routes=list(ROUTES)))
    if route == "auto":
        sqlcfg = profile.get("sql")
        usable = bool(sqlcfg and sql_password and (kw.get("sql_module") or _sql.driver_module(sqlcfg["driver"])))
        route = "sql" if usable else "rest"
    if route == "sql":
        return pull_sql(profile, project_ids, password, sql_password or "", include_baseline, **kw)
    kw.pop("sql_module", None)
    return pull_rest(profile, project_ids, password, include_baseline, **kw)


def pull_sql(profile: dict, project_ids: Iterable[str], password: str, sql_password: str,
             include_baseline: bool = True, rest_opener: Optional[Callable] = None, sql_module: Any = None,
             server_module: Any = None) -> dict:
    """Pull the given projects (Project IDs, plus the ones already pulled) by SQL, with REST for the project list
    (the user's rights) and the schedule options. Returns the manifest written to pull.json."""
    if not profile.get("sql"):
        raise PullError(_t("This server has no SQL account: pull by REST (route 'rest'), or add the read-only SQL "
                           "account in PrimaPilot Settings (Database)."))
    sqlcfg = profile["sql"]
    wanted = _wanted(profile, project_ids)
    started = datetime.now()
    with _session(profile, password, rest_opener, sql_password, sql_module) as sess:
        listed, projects, sched_rows = _server_info(sess, wanted, include_baseline)
    oids = [p["object_id"] for p in projects]
    id_set = sorted(set(oids) | {p["baseline_object_id"] for p in projects if p["baseline_object_id"]})
    ids = ",".join(str(int(i)) for i in id_set)
    tmp = _temp(profile)
    warnings: list[str] = []
    counts: dict[str, int] = {}
    out: Optional[sqlite3.Connection] = None
    try:
        con = _sql.connect(sqlcfg, sql_password, sql_module)
        out = sqlite3.connect(tmp)
        try:
            cur = con.cursor()
            for table, where, optional in TABLES:
                try:
                    n = _copy_table(cur, out, sqlcfg, table, where, ids)
                except Exception as e:  # noqa: BLE001  (each driver raises its own classes)
                    if hasattr(con, "rollback"):
                        try:
                            con.rollback()
                        except Exception:  # noqa: BLE001
                            pass
                    if optional:
                        warnings.append(_t("{table} not copied: {error}",
                                           table=table, error=" ".join(str(e).split())[:160]))
                        continue
                    raise PullError(_t("{table} cannot be read by SQL: {error}", table=table,
                                       error=" ".join(str(e).split())[:200])) from e
                if n is not None:
                    counts[table] = n
            cur.execute(f"SELECT COUNT(*) FROM {_sql.table(sqlcfg, 'TASKPRED')} WHERE (proj_id IN ({ids}) AND "
                        f"pred_proj_id NOT IN ({ids})) OR (pred_proj_id IN ({ids}) AND proj_id NOT IN ({ids}))")
            cross = int(cur.fetchall()[0][0])
            if cross:
                warnings.append(_t("{n} relationship(s) to or from projects that were not pulled are left out",
                                   n=cross))
        finally:
            con.close()
        _finish(out, profile, projects, sched_rows, warnings, server_module)
        out.commit()
        out.close()
    except BaseException:
        if out is not None:
            try:
                out.close()
            except sqlite3.Error:
                pass
        _drop(tmp)
        raise
    return _write(profile, tmp, "sql", started, listed, projects, counts, warnings)


def _export(sess, oids: list[int], folder: str, name: str) -> str:
    """POST /export/exportXERProject for these ObjectIds; the XER is in the answer (measured on 25.12)."""
    from p6mcp.eppm import rest
    st, raw = sess._send("POST", sess.rest + "/export/exportXERProject",
                         body={"FileType": "XER", "ProjectObjectId": oids}, name="export xer")
    # Release 25 and 26 document 201. The upstream 25.12 installation returned 200.
    if st not in (200, 201) or not raw.removeprefix(b"\xef\xbb\xbf").startswith(b"ERMHDR\t"):
        detail = sess._detail(raw) if raw[:2] != b"PK" else _t("a zip file (not handled yet)")
        raise rest.EppmError(_t("XER export refused (HTTP {status}): {detail}", status=st, detail=detail))
    path = os.path.join(folder, name)
    with open(path, "wb") as fh:
        fh.write(raw)
    return path


def _yn(v: Any) -> str:
    return "Y" if str(v).strip().lower() in ("true", "y", "yes", "1") else "N"


def _catalogs(sess, out: sqlite3.Connection) -> dict[str, int]:
    """Notebook topics (MEMOTYPE) and expense categories (COSTTYPE) of the whole server, added to the working copy
    beside the ones the pulled projects use (the XER export carries only those): the notebook and expense edit
    tools pick a topic or a category by its name, so they need every one the server offers."""
    counts: dict[str, int] = {}
    topics = sess.read("notebookTopic", ["ObjectId", "Name", "SequenceNumber", "AvailableForActivity",
                                         "AvailableForProject", "AvailableForWBS", "AvailableForEPS"])
    have = {int(r[0]) for r in out.execute("SELECT memo_type_id FROM MEMOTYPE")}
    for t in topics:
        oid = int(t["ObjectId"])
        if oid in have or not t.get("Name"):
            continue
        out.execute("INSERT INTO MEMOTYPE (memo_type_id, seq_num, eps_flag, proj_flag, wbs_flag, task_flag, "
                    "memo_type) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (oid, int(t.get("SequenceNumber") or 0), _yn(t.get("AvailableForEPS")),
                     _yn(t.get("AvailableForProject")), _yn(t.get("AvailableForWBS")),
                     _yn(t.get("AvailableForActivity")), str(t["Name"])))
    counts["MEMOTYPE"] = len(topics)
    cats = sess.read("expenseCategory", ["ObjectId", "Name", "SequenceNumber"])
    have = {int(r[0]) for r in out.execute("SELECT cost_type_id FROM COSTTYPE")}
    for c in cats:
        oid = int(c["ObjectId"])
        if oid in have or not c.get("Name"):
            continue
        out.execute("INSERT INTO COSTTYPE (cost_type_id, seq_num, cost_type) VALUES (?, ?, ?)",
                    (oid, int(c.get("SequenceNumber") or 0), str(c["Name"])))
    counts["COSTTYPE"] = len(cats)
    return counts


def pull_rest(profile: dict, project_ids: Iterable[str], password: str, include_baseline: bool = True,
              rest_opener: Optional[Callable] = None, server_module: Any = None) -> dict:
    """Pull by REST alone: the server's XER export of the projects (one file, so the ids stay the ObjectIds), built
    by the XER mode's store builder; their baselines from REST object reads (P6 EPPM refuses to export a baseline,
    measured on 25.12; p6mcp.eppm.mapping); then the schedule options from REST."""
    from p6mcp import xerstore
    from p6mcp.eppm import mapping, rest
    wanted = _wanted(profile, project_ids)
    started = datetime.now()
    tmp = _temp(profile)
    work = tempfile.mkdtemp(prefix=".export.", dir=store_dir(profile["name"]))
    warnings: list[str] = []
    out: Optional[sqlite3.Connection] = None
    try:
        with _session(profile, password, rest_opener) as sess:
            listed, projects, sched_rows = _server_info(sess, wanted, include_baseline)
            xer = _export(sess, [p["object_id"] for p in projects], work, "projects.xer")
            manifest = xerstore.build([xer], tmp)
            warnings += manifest["files"][0]["warnings"]
            counts = dict(manifest["files"][0]["rows"])
            out = sqlite3.connect(tmp)
            cols = {r[1].lower() for r in out.execute("PRAGMA table_info(PROJECT)")}
            if "sum_base_proj_id" not in cols:
                out.execute("ALTER TABLE PROJECT ADD COLUMN sum_base_proj_id INTEGER")
            xerstore._support_tables(out, None)  # the activity detail tables an export without them lacks
            try:
                counts.update(_catalogs(sess, out))
            except (rest.EppmError, ValueError, sqlite3.Error) as e:
                warnings.append(_t("notebook topics and expense categories not pulled: {error}", error=e))
            done: set[int] = set()
            for p in projects:
                bl = p["baseline_object_id"]
                if not bl:
                    continue
                try:
                    if bl not in done:
                        for t, n in mapping.baseline(sess, out, bl, p["object_id"], warnings).items():
                            counts[f"baseline {t}"] = counts.get(f"baseline {t}", 0) + n
                        done.add(bl)
                    out.execute("UPDATE PROJECT SET sum_base_proj_id = ? WHERE proj_id = ?", (bl, p["object_id"]))
                except (rest.EppmError, ValueError, sqlite3.Error) as e:
                    warnings.append(_t("{project}: baseline not pulled: {error}", project=p["project_id"], error=e))
                    p["baseline_object_id"] = None
        _finish(out, profile, projects, sched_rows, warnings, server_module)
        out.commit()
        out.close()
        out = None
    except BaseException:
        if out is not None:
            try:
                out.close()
            except sqlite3.Error:
                pass
        _drop(tmp)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return _write(profile, tmp, "rest", started, listed, projects, counts, warnings)


def _finish(out: sqlite3.Connection, profile: dict, projects: list[dict], sched_rows: dict, warnings: list[str],
            server_module: Any) -> None:
    """Support tables, indexes and the schedule options of the working copy."""
    from p6mcp import xerstore
    out.row_factory = sqlite3.Row  # the server's writers read rows by column name
    xerstore._support_tables(out, None)
    have = {r[0].upper() for r in out.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for t, c in INDEXES:
        if t in have:
            out.execute(f"CREATE INDEX IF NOT EXISTS ix_{t}_{c} ON {t} ({c})")
    for t, c in LOCAL_KEYS:  # local ids start above the server's (the server's own counters are not ours to use)
        key = f"{t}_{c}"
        if out.execute("UPDATE NEXTKEY SET key_seq_num = ? WHERE lower(key_name) = lower(?)",
                       (LOCAL_ID_BASE, key)).rowcount == 0:
            out.execute("INSERT INTO NEXTKEY (key_name, key_seq_num) VALUES (?, ?)", (key, LOCAL_ID_BASE))
    # the schedule option writer and the column cache of the server (server_module: accepted from older
    # callers, no longer needed); imported here, not at the top: p6mcp.core.state imports this module
    from p6mcp.core import props, state
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    state._cols_cache.clear()
    try:
        for p in projects:
            row = sched_rows.get(p["object_id"])
            if not row:
                warnings.append(_t("{project}: no schedule options from the server, P6 defaults assumed",
                                   project=p["project_id"]))
                continue

            def task_ids(code: str, pid=p["object_id"]) -> Optional[int]:
                r = out.execute("SELECT task_id FROM TASK WHERE proj_id = ? AND task_code = ?", (pid, code)).fetchone()
                return int(r[0]) if r else None

            def task_ids_by_id(tid: str, pid=p["object_id"]) -> Optional[int]:
                try:
                    key = int(tid)
                except ValueError:
                    return None
                r = out.execute("SELECT task_id FROM TASK WHERE proj_id = ? AND task_id = ?", (pid, key)).fetchone()
                return int(r[0]) if r else None
            vals, lpl, warn = sched_values(row, task_ids, task_ids_by_id)
            warnings += [_t("{project}: {warning}", project=p["project_id"], warning=w) for w in warn]
            try:
                vals = {k: (v if k == "key_activity_for_multiple_longest_paths"
                            else props._norm_opt("scheduling", k, v, lenient=True)[0]) for k, v in vals.items()}
                props._set_props(out, p["object_id"], "scheduling", vals, lpl, now)
                # a copy of the server's options, not an edit: stamped with the project's last schedule, so the
                # staleness check (rows changed after the last F9) does not count the pull itself
                cols = {r[1].lower() for r in out.execute("PRAGMA table_info(PROJPROP)")}
                lsd = out.execute("SELECT last_schedule_date FROM PROJECT WHERE proj_id = ?",
                                  (p["object_id"],)).fetchone()
                for c in ("update_date", "create_date"):
                    if c in cols:
                        out.execute(f"UPDATE PROJPROP SET {c} = ? WHERE proj_id = ? AND prop_name = 'scheduling'",
                                    (lsd[0] if lsd else None, p["object_id"]))
            except (ValueError, sqlite3.Error) as e:
                warnings.append(_t("{project}: schedule options not stored: {error}", project=p["project_id"],
                                   error=e))
    finally:
        state._cols_cache.clear()  # the cache describes the active database, not this copy
