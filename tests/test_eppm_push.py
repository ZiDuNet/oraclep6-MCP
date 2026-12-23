"""P6 EPPM milestone 5: the push of pending changes (dry run, conflict check, ordered calls, stop at the first
failure, journal, resume). The server is a fake with a live state built from the synthetic database: it answers
reads by ObjectId, PUT, POST and DELETE as P6 EPPM 25.12 did on the test server (`true`, `["<new id>"]`)."""

import base64
import json
import os
import re
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from p6mcp.eppm import mapping, store

USER, PW, SPW = "planner", "S3cret-pass", "sql-pass"


class SqliteDriver:
    def __init__(self, path):
        self.path = path

    def connect(self, **kw):
        return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)


def live_objects(db) -> dict:
    """{entity: {ObjectId: object}} of project 2, as REST text values."""
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    out = {}
    for entity, table, spec in (("activity", "TASK", mapping.ACTIVITY), ("relationship", "TASKPRED",
                                                                          mapping.RELATIONSHIP),
                                ("resourceAssignment", "TASKRSRC", mapping.ASSIGNMENT),
                                ("wbs", "PROJWBS", mapping.WBS)):
        objs = {}
        for r in con.execute(f"SELECT * FROM {table}"):
            o = {}
            for f, c, k in spec:
                v = r[c] if c in r.keys() else None
                if v is None:
                    continue
                if isinstance(k, dict):
                    v = {"PR_FS": "Finish to Start", "PR_SS": "Start to Start", "PR_FF": "Finish to Finish",
                         "PR_SF": "Start to Finish"}.get(v, v) if c == "pred_type" else v
                elif k == "date":
                    v = str(v).replace(" ", "T")
                o[f] = str(v)
            objs[o["ObjectId"]] = o
        out[entity] = objs
    # activity details: steps, notebook notes and expenses (REST text values, as P6 EPPM 25.12 answered them:
    # PercentComplete a fraction 0..1, IsCompleted / AutoComputeActuals JSON booleans, AccrualType its English text)
    out["activityStep"] = {str(r["proc_id"]): {
        "ObjectId": str(r["proc_id"]), "ActivityObjectId": str(r["task_id"]), "Name": r["proc_name"],
        "Description": _doc_text(r["proc_descr"]), "SequenceNumber": str(r["seq_num"]), "Weight": str(r["proc_wt"]),
        "PercentComplete": str(float(r["complete_pct"] or 0) / 100.0),
        "IsCompleted": "true" if r["complete_flag"] == "Y" else "false"} for r in con.execute("SELECT * FROM TASKPROC")}
    out["activityNote"] = {str(r["memo_id"]): {
        "ObjectId": str(r["memo_id"]), "ActivityObjectId": str(r["task_id"]),
        "NotebookTopicObjectId": str(r["memo_type_id"]), "Note": _doc_text(r["task_memo"])}
        for r in con.execute("SELECT * FROM TASKMEMO")}
    accrual = {"CL_Uniform": "Uniform Over Activity", "CL_Start": "Start of Activity", "CL_End": "End of Activity"}
    out["activityExpense"] = {}
    for r in con.execute("SELECT * FROM PROJCOST"):
        o = {"ObjectId": str(r["cost_item_id"]), "ActivityObjectId": str(r["task_id"]), "ExpenseItem": r["cost_name"],
             "ExpenseCategoryObjectId": None if r["cost_type_id"] is None else str(r["cost_type_id"]),
             "PlannedCost": str(r["target_cost"]), "ActualCost": str(r["act_cost"]),
             "RemainingCost": str(r["remain_cost"]), "PlannedUnits": str(r["target_qty"]),
             "UnitOfMeasure": r["qty_name"], "PricePerUnit": str(r["cost_per_qty"]),
             "AccrualType": accrual.get(r["cost_load_type"], r["cost_load_type"]),
             "AutoComputeActuals": "true" if r["auto_compute_act_flag"] == "Y" else "false",
             "Vendor": r["vendor_name"], "DocumentNumber": r["po_number"],
             "ExpenseDescription": _doc_text(r["cost_descr"])}
        out["activityExpense"][str(r["cost_item_id"])] = {k: v for k, v in o.items() if v is not None}
    # activity UDF values and activity code assignments have no ObjectId on the server: keyed "type:activity" and
    # "activity:codetype" (the tests seed them: seed_values); a pull of this database would find none
    out["udfValue"] = {}
    out["activityCodeAssignment"] = {}
    con.close()
    return out


def _doc_text(v):
    """A document column of the synthetic database (HTML bytes with a BOM and a NUL, or text) as REST text."""
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).rstrip(b"\x00").decode("utf-8-sig")
    return str(v)


def conds(filt: str) -> list[tuple[str, str]]:
    return re.findall(r"(\w+) :eq: '?([^' ]+)'?", filt)


def make_handler(db):
    con = sqlite3.connect(db)
    projects = [{"ObjectId": "2", "Id": "DEMO-A", "Name": "Demo", "CurrentBaselineProjectObjectId": "",
                 "LastUpdateDate": "2026-01-06T10:00:00-08:00", "DataDate": "2026-01-05T08:00:00"}]
    con.close()
    state = live_objects(db)
    seq = {"n": 900000}
    clock = {"n": 0}
    # the signed-in user's schedule options of project 2 (GET /scheduleOptions?Filter=ProjectObjectId :eq: 2):
    # REST text values as P6 EPPM 25.12 answers them; PUT takes JSON booleans / numbers and needs UserObjectId
    sched_row = {"ProjectObjectId": "2", "UserObjectId": "25", "MakeOpenEndedActivitiesCritical": "false",
             "StartToStartLagCalculationType": "true", "UseExpectedFinishDates": "true",
             "CalculateFloatBasedOnFinishDate": "true", "MultipleFloatPathsEnabled": "false",
             "MultipleFloatPathsUseTotalFloat": "true", "LevelAllResources": "true", "LevelWithinFloat": "false",
             "PreserveScheduledEarlyAndLateDates": "true", "IncludeExternalResAss": "false",
             "MaximumMultipleFloatPaths": "10", "MinFloatToPreserve": "0", "OverAllocationPercentage": "25.0",
             "ExternalProjectPriorityLimit": "5", "IgnoreOtherProjectRelationships": "false",
             "ComputeTotalFloatType": "Finish Float = Late Finish - Early Finish",
             "RelationshipLagCalendar": "Predecessor Activity Calendar",
             "OutOfSequenceScheduleType": "Retained Logic",
             "MultipleFloatPathsEndingActivityObjectId": None,
             "PriorityList": "[(0||priority_type(sort_type|ASC|source_field|priority_type|alternate_sort_enabled|N|"
                             "display_name|Activity Leveling Priority|alternate_sort_type|)())]"}

    def tick() -> str:  # LastUpdateDate the server stamps on what it writes (after the pull stamp, server clock)
        clock["n"] += 1
        return f"2026-01-07T09:00:{clock['n']:02d}-08:00"

    class H(BaseHTTPRequestHandler):
        live = state
        sched = sched_row
        calls: list = []
        fail_on: set = set()  # (method, entity) answered 500
        scalar_id = False
        write_ok = True
        jobs: list = []
        job_polls = 0
        job_state = "Running"
        code_types: dict = {}  # activityCode ObjectId -> its type's ObjectId (POST does not send the type)

        def log_message(self, *a):
            pass

        def _send(self, status, body):
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if self.path.startswith("/p6ws/restapi/login") and status == 200:
                self.send_header("Set-Cookie", "JSESSIONID=x1; Path=/p6ws")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _body(self):
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")

        def _auth(self):
            return "JSESSIONID=x1" in (self.headers.get("Cookie") or "")

        def do_POST(self):
            u = urlsplit(self.path)
            if u.path.endswith("/login"):
                ok = self.headers.get("authToken") == base64.b64encode(f"{USER}:{PW}".encode()).decode()
                return self._send(200 if ok else 401, {"message": "ok"})
            if u.path.endswith("/logout"):
                return self._send(200, {"message": "bye"})
            if u.path.endswith("/job/schedule"):
                body = self._body()
                H.jobs.append(body)
                H.calls_at_job = len(H.calls)  # push calls the server had when the job started
                H.job_polls = 0
                return self._send(201, [{"JobId": "1:7", "JobStatus": "Pending"}])
            if u.path.endswith("/job/readJobLog"):
                self._body()  # read the request body first: an unread body can reset the connection on Windows
                return self._send(201, [{"JobLog": "Primavera P6 Scheduling Log\nStatistics\n  Number of Activities: "
                                                   "7\nErrors\n  Activities that have invalid relationship loops\n"
                                                   "    none\nScheduling Results\n  Earliest Data Date: January-05-2026"
                                                   "\n  Latest Early Finish Date: March-02-2026 05:00 PM\nExceptions\n"
                                                   "  Critical Activities: 3\n"}])
            entity = u.path.rsplit("/", 1)[1]
            body = self._body()
            H.calls.append(("POST", entity, body))
            if ("POST", entity) in H.fail_on:
                return self._send(500, {"message": "server error"})
            if entity in ("udfValue", "activityCodeAssignment"):  # no ObjectId: 25.12 answers the created objects
                made = []
                for o in body:
                    row = {k: str(v) for k, v in o.items()}
                    if entity == "udfValue":
                        H.live[entity][f"{row['UDFTypeObjectId']}:{row['ForeignObjectId']}"] = row
                        made.append({"UDFTypeObjectId": row["UDFTypeObjectId"],
                                     "ForeignObjectId": row["ForeignObjectId"]})
                    else:
                        typ = H.code_types[str(row["ActivityCodeObjectId"])]
                        row["ActivityCodeTypeObjectId"] = typ
                        H.live[entity][f"{row['ActivityObjectId']}:{typ}"] = row
                        made.append({"ActivityCodeTypeObjectId": typ, "ActivityObjectId": row["ActivityObjectId"]})
                return self._send(201, made)
            ids = []
            for o in body:
                seq["n"] += 1
                o = {k: str(v) for k, v in o.items()}
                o["ObjectId"] = str(seq["n"])
                o["LastUpdateDate"] = tick()
                H.live[entity][o["ObjectId"]] = o
                ids.append(o["ObjectId"])
            return self._send(201, ids[0] if H.scalar_id else ids)

        def do_PUT(self):
            entity = urlsplit(self.path).path.rsplit("/", 1)[1]
            body = self._body()
            H.calls.append(("PUT", entity, body))
            if ("PUT", entity) in H.fail_on:
                return self._send(500, {"message": "server error"})
            if not H.write_ok:
                return self._send(200, False)
            if entity == "scheduleOptions":  # one row per project and user; without UserObjectId 25.12 answers 500
                for o in body:
                    if not isinstance(o.get("UserObjectId"), int) or not isinstance(o.get("ProjectObjectId"), int):
                        return self._send(500, {"message": "Request failed."})
                    for k, v in o.items():
                        if k in ("ProjectObjectId", "UserObjectId"):
                            continue
                        if isinstance(v, bool):
                            H.sched[k] = "true" if v else "false"
                        elif k == "MultipleFloatPathsEndingActivityObjectId" and v == 0:
                            H.sched[k] = None  # 0 clears the key activity: the GET answers null
                        elif isinstance(v, (int, float)):
                            H.sched[k] = str(v)
                        else:
                            H.sched[k] = v
                return self._send(200, True)
            for o in body:
                if entity == "udfValue":  # keyed: the value field(s) the body carries are set
                    row = H.live[entity][f"{o['UDFTypeObjectId']}:{o['ForeignObjectId']}"]
                    row.update({k: str(v) for k, v in o.items() if k not in ("UDFTypeObjectId", "ForeignObjectId")})
                    continue
                if entity == "activityCodeAssignment":  # keyed: the code value is replaced
                    row = H.live[entity][f"{o['ActivityObjectId']}:{o['ActivityCodeTypeObjectId']}"]
                    row["ActivityCodeObjectId"] = str(o["ActivityCodeObjectId"])
                    continue
                H.live[entity][str(o["ObjectId"])].update({k: str(v) for k, v in o.items()}, LastUpdateDate=tick())
            return self._send(200, True)

        def do_DELETE(self):
            u = urlsplit(self.path)
            entity = u.path.rsplit("/", 1)[1]
            if "ObjectId" in parse_qs(u.query):  # by query string (the entities with an ObjectId)
                ids = parse_qs(u.query)["ObjectId"][0].split(",")
                H.calls.append(("DELETE", entity, ids))
                for i in ids:
                    H.live[entity].pop(i, None)
            else:  # by a body of keys (udfValue: UDFTypeObjectId + ForeignObjectId; activityCodeAssignment:
                body = self._body()  # ActivityObjectId + ActivityCodeTypeObjectId)
                H.calls.append(("DELETE", entity, body))
                for o in body:
                    key = (f"{o['UDFTypeObjectId']}:{o['ForeignObjectId']}" if entity == "udfValue"
                           else f"{o['ActivityObjectId']}:{o['ActivityCodeTypeObjectId']}")
                    H.live[entity].pop(key, None)
            return self._send(200, True)

        def do_GET(self):
            u = urlsplit(self.path)
            if not self._auth():
                return self._send(401, {"message": "not signed in"})
            entity = u.path.rsplit("/", 1)[1]
            filt = parse_qs(u.query).get("Filter", [""])[0]
            if entity == "readJobStatus":
                H.job_polls += 1
                if H.job_state is None and H.job_polls == 1:
                    return self._send(200, [{"JobLog": "Complete"}])
                return self._send(200, {"JobStatus": "Complete" if H.job_polls > 1 else H.job_state})
            if entity == "fields":
                return self._send(404, {"message": "no"})
            if entity == "project":
                return self._send(200, projects)
            if entity == "scheduleOptions":
                return self._send(200, [H.sched] if H.sched else [])
            if entity in H.live:
                cs = conds(filt)
                rows = list(H.live[entity].values())
                gt = re.search(r"LastUpdateDate:gt:'([^']+)'", filt)
                if gt:  # as P6 EPPM: the stored date has fractions of a second (.4), the filter whole seconds
                    rows = [r for r in rows if str(r.get("LastUpdateDate") or "").replace("T", " ")[:19] + ".4"
                            > gt[1]]
                if " :and: " in filt:
                    rows = [r for r in rows if all(r.get(f) == v for f, v in cs)]
                else:
                    rows = [r for r in rows if any(r.get(f) == v for f, v in cs)]
                return self._send(200, rows)
            return self._send(404, {"message": "no"})
    return H


@pytest.fixture
def push_env(p6, tmp_path, monkeypatch, golden):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    handler = make_handler(golden)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    prof = {"name": "srv", "base_url": f"http://127.0.0.1:{srv.server_address[1]}", "context": "p6ws",
            "database": "PMDB", "user": USER, "auth": "login", "ca_bundle": None, "timeout_s": 10,
            "sql": {"driver": "mssql", "host": "db", "port": 1433, "service": "PMDB", "user": "r", "schema": "",
                    "table_prefix": ""}, "allow_delete": True, "confirmed": True}
    vault = {"eppm:srv": PW, "eppm-sql:srv": SPW}
    monkeypatch.setattr("p6mcp.credentials.get", lambda k: vault.get(k))
    monkeypatch.setattr("p6mcp.eppm.sql.driver_module", lambda d: SqliteDriver(golden))
    p6.set(data_source="eppm", eppm_profiles=[prof], eppm_active="srv")
    p6.call("p6_eppm_pull", projects=["DEMO-A"])
    yield p6, handler
    srv.shutdown()
    srv.server_close()


def rows(db, q):
    con = sqlite3.connect(db)
    try:
        return con.execute(q).fetchall()
    finally:
        con.close()


def push(p6, **extra):
    """Dry run, then apply with its token and confirmation text (as a client does after the user's yes)."""
    dry = p6.call("p6_eppm_push")
    assert dry.get("confirmation_token"), dry
    return dry, p6.call("p6_eppm_push", dry_run=False, confirmation_token=dry["confirmation_token"],
                        confirmation_text=dry["confirmation_text_required"], **extra)


@pytest.mark.parametrize("scalar_id", [True, False], ids=["release25-string", "release26-array"])
def test_push_sends_the_changes_in_order_and_records_them(push_env, scalar_id):
    p6, H = push_env
    H.scalar_id = scalar_id
    wc = store.store_path("srv")
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    codes = [r[0] for r in rows(wc, "SELECT task_code FROM TASK WHERE proj_id = 2 ORDER BY task_id")]
    a, c = codes[0], codes[-1]
    links = rows(wc, "SELECT task_pred_id, pred_task_id, task_id FROM TASKPRED ORDER BY task_pred_id")
    code_of = {v: k for k, v in ids.items()}
    upd_link, del_link = links[0], links[1]
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": a, "remaining_days": 9}])
    p6.apply("p6_add_relationships", project="DEMO-A",
             items=[{"predecessor_code": a, "successor_code": c, "rel_type": "SS"}])
    p6.apply("p6_update_relationships", project="DEMO-A",
             items=[{"predecessor_code": code_of[upd_link[1]], "successor_code": code_of[upd_link[2]], "lag_days": 2}])
    p6.apply("p6_delete_relationships", project="DEMO-A",
             pairs=[{"predecessor_code": code_of[del_link[1]], "successor_code": code_of[del_link[2]]}])
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 4
    dry, res = push(p6)
    assert dry["calls"] == 4 and not dry.get("would_refuse") and dry["confirmation_text_required"] == "PUSH TO srv"
    assert [x.split(" ")[1] for x in dry["would_do"]] == ["DELETE", "PUT", "POST", "PUT"]  # deletes first
    assert res["applied"] and len(res["sent"]) == 4 and not res.get("failed")
    assert [(m, e) for m, e, _b in H.calls] == [("DELETE", "relationship"), ("PUT", "activity"),
                                                 ("POST", "relationship"), ("PUT", "relationship")]
    act = H.live["activity"][str(ids[a])]
    assert float(act["RemainingDuration"]) == 72.0  # 9 days of 8 h
    assert str(del_link[0]) not in H.live["relationship"]
    new_server_id = int(res["new_ids"][next(iter(res["new_ids"]))])
    assert new_server_id == 900001
    new = H.live["relationship"][str(new_server_id)]
    assert (new["PredecessorActivityObjectId"], new["SuccessorActivityObjectId"], new["Type"]) == \
        (str(ids[a]), str(ids[c]), "Start to Start")
    # the working copy now uses the server's id for the new relationship, and nothing is pending
    assert rows(wc, f"SELECT COUNT(*) FROM TASKPRED WHERE task_pred_id = {new_server_id}") == [(1,)]
    assert rows(wc, f"SELECT COUNT(*) FROM TASKPRED WHERE task_pred_id >= {store.LOCAL_ID_BASE}") == [(0,)]
    st = p6.call("p6_eppm_status", check_server=False)
    assert st["pending"]["count"] == 0 and st["last_push"]["sent"] == 4
    lines = [json.loads(x) for x in open(res["journal"], encoding="utf-8")]
    assert [x["ok"] for x in lines] == [True] * 4 and lines[2]["server_id"] == new_server_id
    again = p6.call("p6_eppm_push")
    assert again["would_refuse"] and again["refuse_reasons"] == ["No pending change to push."]
    assert "confirmation_token" not in again


def test_false_result_keeps_change_pending_and_skips_schedule(push_env):
    p6, handler = push_env
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": "A1000", "task_name": "CN draft"}])
    handler.write_ok = False
    result = p6.apply("p6_eppm_push", schedule=True)
    assert not result["applied"] and not result["sent"] and result["failed"]
    assert not handler.jobs and not result["schedule"]["applied"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 1
    handler.write_ok = True
    assert p6.apply("p6_eppm_push")["applied"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_status_counts_own_pushes_apart_from_server_changes(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    codes = [r[0] for r in rows(wc, "SELECT task_code FROM TASK WHERE proj_id = 2 ORDER BY task_id")]
    a, b, c = codes[0], codes[1], codes[-1]
    st = p6.call("p6_eppm_status")["changed_on_server"]
    assert st["activities"] == {"DEMO-A": 0} and st["pushed_by_you"] == {"DEMO-A": 0}
    assert st["since"] == p6.call("p6_eppm_status", check_server=False)["pulled_at"]  # this PC's clock
    assert st["since_server_clock"] == "2026-01-06 10:00:00"
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": a, "remaining_days": 9}])
    p6.apply("p6_add_relationships", project="DEMO-A",
             items=[{"predecessor_code": a, "successor_code": c, "rel_type": "SS"}])
    _dry, res = push(p6)
    assert res["applied"]
    # the push changed activity a on the server: that is the user's own change, not someone else's
    st = p6.call("p6_eppm_status")["changed_on_server"]
    assert st["activities"] == {"DEMO-A": 0} and st["pushed_by_you"] == {"DEMO-A": 1}
    # someone edits b, then a again, in P6 EPPM: both count as server changes
    H.live["activity"][str(ids[b])]["LastUpdateDate"] = "2026-01-07T11:00:00-08:00"
    H.live["activity"][str(ids[a])]["LastUpdateDate"] = "2026-01-07T11:00:01-08:00"
    st = p6.call("p6_eppm_status")["changed_on_server"]
    assert st["activities"] == {"DEMO-A": 2} and st["pushed_by_you"] == {"DEMO-A": 0}


def test_status_starts_from_the_latest_activity_change_of_the_pull(push_env):
    # an activity edit leaves the project's LastUpdateDate as it was (P6 EPPM 25.12): an activity changed before
    # the pull, so already in the copy, must not count as changed since the pull
    p6, H = push_env
    first = next(iter(H.live["activity"].values()))
    first["LastUpdateDate"] = "2026-01-06T12:00:00-08:00"  # after the project's 10:00
    assert p6.call("p6_eppm_status")["changed_on_server"]["activities"] == {"DEMO-A": 1}  # after the old pull
    p6.call("p6_eppm_pull", projects=["DEMO-A"])
    st = p6.call("p6_eppm_status")["changed_on_server"]
    assert st["activities"] == {"DEMO-A": 0} and st["since_server_clock"] == "2026-01-06 12:00:00"
    assert "_stamp" not in p6.call("p6_eppm_status", check_server=False)["projects"][0]


def test_conflicts_refuse_the_push(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    code, tid = rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2 ORDER BY task_id")[1]
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": code, "task_name": "Local name"}])
    H.live["activity"][str(tid)]["Name"] = "Changed by someone else"  # a change on the server since the pull
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and "conflict" in dry["refuse_reasons"][0] and "confirmation_token" not in dry
    H.live["activity"][str(tid)]["Name"] = "Local name"  # the server already holds the local value
    dry, res = push(p6)
    assert dry["calls"] == 0 and dry["already_done"] and res["applied"] and not [c for c in H.calls if c[0] == "PUT"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_first_failure_stops_and_a_new_push_resumes(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    (a, ta), (b, tb) = rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2 ORDER BY task_id")[:2]
    links = rows(wc, "SELECT pred_task_id, task_id FROM TASKPRED ORDER BY task_pred_id")
    code_of = dict(rows(wc, "SELECT task_id, task_code FROM TASK"))
    p6.apply("p6_delete_relationships", project="DEMO-A",
             pairs=[{"predecessor_code": code_of[links[0][0]], "successor_code": code_of[links[0][1]]}])
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": a, "task_name": "First"}])
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": b, "task_name": "Second"}])
    H.fail_on.add(("PUT", "activity"))
    _dry, res = push(p6)
    assert res["applied"] is False and res["sent"] == ["relationship " + code_of[links[0][0]] + " -> "
                                                       + code_of[links[0][1]]]
    assert "500" in res["failed"]["error"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 2  # the delete is done
    H.fail_on.clear()
    H.calls.clear()
    _dry, res = push(p6)
    assert res["applied"] and len(res["sent"]) == 2 and [m for m, _e, _b in H.calls] == ["PUT", "PUT"]
    assert H.live["activity"][str(ta)]["Name"] == "First" and H.live["activity"][str(tb)]["Name"] == "Second"


def test_schedule_on_the_server_then_pull(push_env, monkeypatch):
    from p6mcp.eppm import jobs
    monkeypatch.setattr(jobs, "POLL_S", 0.01)
    p6, H = push_env
    dry = p6.call("p6_eppm_schedule")
    assert dry["would_do"][0].startswith("Schedule DEMO-A on srv (data date 2026-01-05 08:00, unchanged)")
    assert "confirmation_text_required" not in dry and dry.get("confirmation_token")
    res = p6.call("p6_eppm_schedule", dry_run=False, confirmation_token=dry["confirmation_token"])
    assert res["applied"] and H.jobs == [{"ProjectObjectId": [2]}] and res["job"]["status"] == "Complete"
    assert res["log_facts"] == {"activities": 7, "critical": 3, "data_date": "January-05-2026",
                                "latest_early_finish": "March-02-2026 05:00 PM", "loops": False}
    assert res["pull"]["rows"]["TASK"] == 7
    # a new data date is sent as such
    dry = p6.call("p6_eppm_schedule", new_data_date="2026-02-02 08:00", pull_after=False)
    assert "-> 2026-02-02 08:00" in dry["would_do"][0]
    p6.call("p6_eppm_schedule", new_data_date="2026-02-02 08:00", pull_after=False, dry_run=False,
            confirmation_token=dry["confirmation_token"])
    assert H.jobs[-1] == {"ProjectObjectId": [2], "NewDataDate": "2026-02-02T08:00:00"}
    # local changes pending: scheduling then pulling would drop them, so it is refused
    code = rows(store.store_path("srv"), "SELECT task_code FROM TASK WHERE proj_id = 2 ORDER BY task_id")[0][0]
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": code, "task_name": "Not pushed"}])
    dry = p6.call("p6_eppm_schedule")
    assert dry["would_refuse"] and "pending" in dry["refuse_reasons"][0] and "confirmation_token" not in dry
    # a job that fails is reported with its log, and nothing is pulled
    H.job_state = "Failed"  # the first status read answers it
    dry = p6.call("p6_eppm_schedule", pull_after=False)
    res = p6.call("p6_eppm_schedule", pull_after=False, dry_run=False, confirmation_token=dry["confirmation_token"])
    assert res["applied"] is False and res["job"]["status"] == "Failed" and "pull" not in res


@pytest.mark.parametrize("state", [None, "Incomplete", "Not Complete", "Completed with errors"])
def test_unconfirmed_schedule_does_not_replace_working_copy(push_env, monkeypatch, state):
    from p6mcp.eppm import jobs
    monkeypatch.setattr(jobs, "POLL_S", 0.01)
    p6, handler = push_env
    handler.job_state = state
    result = p6.apply("p6_eppm_schedule")
    assert not result["applied"] and "pull" not in result
    assert result["job"]["job_id"] == "1:7" and handler.job_polls == 1
    assert result["job"]["status"] == (state or "Unknown")
    assert "1:7" in result["next"]


def test_push_needs_the_confirmation_text_and_writes_allowed(push_env):
    p6, _H = push_env
    code = rows(store.store_path("srv"), "SELECT task_code FROM TASK WHERE proj_id = 2 ORDER BY task_id")[0][0]
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": code, "task_name": "X"}])
    dry = p6.call("p6_eppm_push")
    with pytest.raises(ValueError, match="PUSH TO srv"):
        p6.call("p6_eppm_push", dry_run=False, confirmation_token=dry["confirmation_token"], confirmation_text="yes")
    p6.set(allow_writes=False)
    with pytest.raises(ValueError):
        p6.call("p6_eppm_push")


def test_discard_drops_chosen_changes_and_keeps_the_others(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    codes = [r[0] for r in rows(wc, "SELECT task_code FROM TASK WHERE proj_id = 2 ORDER BY task_id")]
    a, b, c = codes[0], codes[1], codes[-1]
    links = rows(wc, "SELECT task_pred_id, pred_task_id, task_id, pred_type, lag_hr_cnt FROM TASKPRED ORDER BY 1")
    code_of = {v: k for k, v in ids.items()}
    upd_link, del_link = links[0], links[1]
    rem = dict(rows(wc, "SELECT task_code, remain_drtn_hr_cnt FROM TASK WHERE proj_id = 2"))
    # batch edits are pending changes
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": a, "remaining_days": 9},
                                                              {"task_code": b, "task_name": "Renamed"}])
    p6.apply("p6_add_relationships", project="DEMO-A",
             items=[{"predecessor_code": a, "successor_code": c, "rel_type": "SS"}])
    p6.apply("p6_update_relationships", project="DEMO-A",
             items=[{"predecessor_code": code_of[upd_link[1]], "successor_code": code_of[upd_link[2]], "lag_days": 2}])
    p6.apply("p6_delete_relationships", project="DEMO-A",
             pairs=[{"predecessor_code": code_of[del_link[1]], "successor_code": code_of[del_link[2]]}])
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    by = {(x["table"], x["action"], x.get("labels", {}).get("task_code")): x["id"] for x in pend["changes"]}
    assert pend["count"] == 5 and all("rollups" not in x for x in pend["changes"])
    new_id = by[("TASKPRED", "create", None)]
    assert by[("TASK", "update", a)] == f"TASK:{ids[a]}"
    assert by[("TASKPRED", "delete", None)] == f"TASKPRED:{del_link[0]}"
    with pytest.raises(ValueError, match="Not a pending change: TASK:1. Pending: TASK:"):
        p6.call("p6_eppm_discard", changes=["TASK:1"])
    # drop the new link and the deletion: the copy has the pulled links again, the other three stay pending
    dry = p6.call("p6_eppm_discard", changes=[new_id, f"TASKPRED:{del_link[0]}"])
    assert dry["would_do"][0].startswith("Drop 2 pending change(s)") and "3 stay pending" in dry["would_do"][0]
    assert "added locally, removed" in dry["would_do"][1] and "deleted locally, put back (" in dry["would_do"][2]
    res = p6.apply("p6_eppm_discard", changes=[new_id, f"TASKPRED:{del_link[0]}"])
    assert res["applied"] and "pulled values" in res["next"]
    now = rows(wc, "SELECT task_pred_id, pred_task_id, task_id, pred_type, lag_hr_cnt FROM TASKPRED ORDER BY 1")
    assert del_link in now and len(now) == len(links)  # put back with its server id, type and lag
    assert rows(wc, f"SELECT COUNT(*) FROM TASKPRED WHERE task_pred_id >= {store.LOCAL_ID_BASE}") == [(0,)]
    left = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert left["count"] == 3 and {x["id"] for x in left["changes"]} == {
        f"TASK:{ids[a]}", f"TASK:{ids[b]}", f"TASKPRED:{upd_link[0]}"}
    # the push sends only what is left
    dry = p6.call("p6_eppm_push")
    assert dry["calls"] == 3 and [x.split(" ")[1] for x in dry["would_do"]] == ["PUT", "PUT", "PUT"]
    # all: the copy is as pulled, nothing to push
    p6.apply("p6_eppm_discard", changes=["all"])
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert dict(rows(wc, "SELECT task_code, remain_drtn_hr_cnt FROM TASK WHERE proj_id = 2")) == rem
    assert rows(wc, "SELECT task_pred_id, pred_task_id, task_id, pred_type, lag_hr_cnt FROM TASKPRED ORDER BY 1") \
        == links
    assert p6.call("p6_eppm_push")["refuse_reasons"] == ["No pending change to push."]
    assert p6.call("p6_eppm_discard", changes=["all"]) == {"applied": False, "error": "No pending change to drop."}
    assert H.calls == []  # the server was never written


def test_a_conflict_is_cleared_by_discarding_that_change(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    codes = [r[0] for r in rows(wc, "SELECT task_code FROM TASK WHERE proj_id = 2 ORDER BY task_id")]
    a, b = codes[0], codes[1]
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": a, "remaining_days": 9}])
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": b, "task_name": "Mine"}])
    H.live["activity"][str(ids[a])]["RemainingDuration"] = "99.0"  # someone else, in P6 EPPM
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and dry["conflicts"] == [
        {"what": f"activity {a}", "why": dry["conflicts"][0]["why"], "id": f"TASK:{ids[a]}"}]
    p6.apply("p6_eppm_discard", changes=[dry["conflicts"][0]["id"]])
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse") and dry["calls"] == 1 and dry["would_do"][0].startswith(f"1. PUT activity {b}")


def test_push_then_schedule_under_one_confirmation(push_env, monkeypatch):
    from p6mcp.eppm import jobs
    monkeypatch.setattr(jobs, "POLL_S", 0.01)
    p6, H = push_env
    wc = store.store_path("srv")
    code, tid = rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2 ORDER BY task_id")[0]
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": code, "remaining_days": 9}])
    with pytest.raises(ValueError, match="schedule=True"):
        p6.call("p6_eppm_push", new_data_date="2026-02-02 08:00")
    dry = p6.call("p6_eppm_push", schedule=True, new_data_date="2026-02-02 08:00")
    assert dry["calls"] == 1 and dry["would_do"][0].startswith(f"1. PUT activity {code}")
    assert dry["would_do"][1:] == ["After the push, schedule DEMO-A on srv (data date 2026-01-05 08:00 -> "
                                   "2026-02-02 08:00)", "Then pull them again into the working copy"]
    assert dry["schedule"]["projects"] == ["DEMO-A"] and dry["schedule"]["new_data_date"] == "2026-02-02T08:00:00"
    assert dry["confirmation_text_required"] == "PUSH TO srv AND SCHEDULE" and not H.jobs and not H.calls
    # the text of a push alone does not cover the schedule, and the token is bound to the arguments
    kw = {"schedule": True, "new_data_date": "2026-02-02 08:00", "dry_run": False,
          "confirmation_token": dry["confirmation_token"]}
    with pytest.raises(ValueError, match="PUSH TO srv AND SCHEDULE"):
        p6.call("p6_eppm_push", **kw, confirmation_text="PUSH TO srv")
    with pytest.raises(ValueError):
        p6.call("p6_eppm_push", **dict(kw, new_data_date="2026-03-02 08:00"),
                confirmation_text="PUSH TO srv AND SCHEDULE")
    assert not H.calls and not H.jobs
    res = p6.call("p6_eppm_push", **kw, confirmation_text="PUSH TO srv AND SCHEDULE")
    assert res["applied"] and res["sent"] == [f"activity {code}"]
    assert float(H.live["activity"][str(tid)]["RemainingDuration"]) == 72.0
    # one job, started after the push call, for the pushed project, with the new data date
    assert H.jobs == [{"ProjectObjectId": [2], "NewDataDate": "2026-02-02T08:00:00"}] and H.calls_at_job == 1
    sch = res["schedule"]
    assert sch["applied"] and sch["projects"] == ["DEMO-A"] and sch["job"]["status"] == "Complete"
    assert sch["log_facts"]["critical"] == 3 and sch["pull"]["rows"]["TASK"] == 7 and "next" not in sch
    assert res["next"].startswith("Pushed. Scheduled on the server and pulled again")
    st = p6.call("p6_eppm_status", check_server=False)
    assert st["pending"]["count"] == 0 and st["pulled_at"] == sch["pull"]["pulled_at"]
    # the edit log holds both steps, from the push tool
    es = [e for e in p6.s._log_entries() if e.get("tool") == "p6_eppm_push"]
    assert [e["operation"] for e in es] == ["push_eppm", "schedule_eppm"]
    assert es[1]["after"] == {"job": sch["job"], "new_data_date": "2026-02-02T08:00:00"}
    assert es[1]["summary"].startswith("After the push, schedule DEMO-A on srv")


def test_a_push_that_fails_or_conflicts_schedules_nothing(push_env, monkeypatch):
    from p6mcp.eppm import jobs
    monkeypatch.setattr(jobs, "POLL_S", 0.01)
    p6, H = push_env
    wc = store.store_path("srv")
    (a, ta), (b, _tb) = rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2 ORDER BY task_id")[:2]
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": a, "task_name": "First"}])
    # a conflict: the dry run refuses, no token, nothing sent or scheduled
    H.live["activity"][str(ta)]["Name"] = "Changed by someone else"
    dry = p6.call("p6_eppm_push", schedule=True)
    assert dry["would_refuse"] and "conflict" in dry["refuse_reasons"][0] and "confirmation_token" not in dry
    p6.apply("p6_eppm_discard", changes=["all"])
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": b, "task_name": "Second"}])
    # a failed call: the push stops, the schedule is skipped and said so
    H.fail_on.add(("PUT", "activity"))
    dry = p6.call("p6_eppm_push", schedule=True, pull_after=False)
    assert dry["would_do"][-1].startswith("After the push, schedule DEMO-A")  # no pull line
    res = p6.call("p6_eppm_push", schedule=True, pull_after=False, dry_run=False,
                  confirmation_token=dry["confirmation_token"], confirmation_text=dry["confirmation_text_required"])
    assert res["applied"] is False and "500" in res["failed"]["error"]
    assert res["schedule"] == {"applied": False, "projects": ["DEMO-A"],
                               "skipped": "The push did not complete: nothing was scheduled."}
    assert H.jobs == [] and not [e for e in p6.s._log_entries() if e.get("operation") == "schedule_eppm"]
    # pushed, then the job fails: the push stands, the schedule reports the job and its log, nothing is pulled
    H.fail_on.clear()
    H.job_state = "Failed"
    pulled_at = p6.call("p6_eppm_status", check_server=False)["pulled_at"]
    dry = p6.call("p6_eppm_push", schedule=True)
    res = p6.call("p6_eppm_push", schedule=True, dry_run=False, confirmation_token=dry["confirmation_token"],
                  confirmation_text=dry["confirmation_text_required"])
    assert res["applied"] and res["sent"] == [f"activity {b}"]
    assert res["schedule"]["applied"] is False and res["schedule"]["job"]["status"] == "Failed"
    assert "pull" not in res["schedule"] and "ended as 'Failed'" in res["next"]
    assert p6.call("p6_eppm_status", check_server=False)["pulled_at"] == pulled_at


def test_push_without_schedule_keeps_its_confirmation_text(push_env):
    p6, H = push_env
    code = rows(store.store_path("srv"), "SELECT task_code FROM TASK WHERE proj_id = 2 ORDER BY task_id")[0][0]
    p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": code, "task_name": "X"}])
    dry = p6.call("p6_eppm_push")
    assert dry["confirmation_text_required"] == "PUSH TO srv" and "schedule" not in dry
    assert not [x for x in dry["would_do"] if "schedule" in x.lower()]


def test_diagnose_reports_the_proxy_without_secrets(push_env, monkeypatch):
    from p6mcp.eppm import proxy
    p6, _H = push_env
    monkeypatch.setattr(proxy, "_pac", lambda: None)
    vault = {"eppm:srv": PW, "eppm-sql:srv": SPW, "eppm-proxy:srv": "proxy-secret"}
    monkeypatch.setattr("p6mcp.credentials.get", lambda k: vault.get(k))
    prof = dict(p6.cfg["eppm_profiles"][0], proxy="custom", proxy_url="http://proxy.example.com:3128",
                proxy_user="me")
    p6.set(eppm_profiles=[prof])
    px = p6.call("p6_diagnose")["eppm_mode"]["proxy"]
    # the fake server is on this PC: never proxied, and said so
    assert px["mode"] == "custom" and px["url"] is None and px["bypassed"] and px["user"] == "me"
    assert "proxy-secret" not in json.dumps(p6.call("p6_diagnose"))
    assert p6.call("p6_eppm_status")["changed_on_server"]["activities"] == {"DEMO-A": 0}  # direct, and it works


# ---- activities and assignments added, moved or deleted in the working copy (push and discard)

def add_resource(wc, rid=900, name="DEV"):
    con = sqlite3.connect(wc)
    cols = {r[1] for r in con.execute("PRAGMA table_info(RSRC)")}
    row = {k: v for k, v in {"rsrc_id": rid, "rsrc_short_name": name, "rsrc_name": name + " team",
                             "rsrc_type": "RT_Labor", "clndr_id": 1, "def_qty_per_hr": 1.0}.items() if k in cols}
    con.execute(f"INSERT INTO RSRC ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    con.commit()
    con.close()


def stable(wc, table):
    """Every row of the table (all columns but the edit stamps, which a discard's own edit rewrites)."""
    con = sqlite3.connect(wc)
    cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")
            if r[1].lower() not in ("update_date", "update_user", "create_date", "create_user", "last_update_date")]
    out = con.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY 1").fetchall()
    con.close()
    return out


def test_push_creates_an_activity_with_its_link_and_assignment(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    add_resource(wc)
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    res = p6.apply("p6_add_activities", project="DEMO-A", items=[
        {"task_code": "N100", "task_name": "Added review", "wbs": "ENG", "original_days": 10,
         "predecessors": [{"task_code": "A1020"}]}])
    assert res["applied"]
    new_tid = rows(wc, "SELECT task_id FROM TASK WHERE task_code = 'N100'")[0][0]
    assert new_tid >= store.LOCAL_ID_BASE
    assert p6.apply("p6_add_assignments", project="DEMO-A", items=[{"task_code": "N100", "resource": "DEV"}])["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"TASK": {"create": 1}, "TASKPRED": {"create": 1}, "TASKRSRC": {"create": 1}}
    assert all("restore" not in x for x in pend["changes"])
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse"), dry
    assert dry["calls"] == 3 and [x.split(" ")[1] for x in dry["would_do"]] == ["POST", "POST", "POST"]
    _dry, out = push(p6)
    assert out["applied"] and len(out["sent"]) == 3
    assert [(m, e) for m, e, _b in H.calls] == [("POST", "activity"), ("POST", "relationship"),
                                                ("POST", "resourceAssignment")]
    srv_tid = out["new_ids"][f"TASK:{new_tid}"]
    act = H.live["activity"][str(srv_tid)]
    assert act["Name"] == "Added review" and act["WBSObjectId"] == "11" and float(act["PlannedDuration"]) == 80.0
    link = next(v for v in H.live["relationship"].values() if v["SuccessorActivityObjectId"] == str(srv_tid))
    assert link["PredecessorActivityObjectId"] == str(ids["A1020"]) and link["Type"] == "Finish to Start"
    asg = next(v for v in H.live["resourceAssignment"].values() if v["ActivityObjectId"] == str(srv_tid))
    assert asg["ResourceObjectId"] == "900" and float(asg["PlannedUnits"]) == 80.0
    # the working copy now names the server's ObjectIds everywhere, and nothing is pending
    assert rows(wc, f"SELECT COUNT(*) FROM TASK WHERE task_id >= {store.LOCAL_ID_BASE}") == [(0,)]
    assert rows(wc, f"SELECT COUNT(*) FROM TASKPRED WHERE task_id >= {store.LOCAL_ID_BASE} OR "
                    f"pred_task_id >= {store.LOCAL_ID_BASE}") == [(0,)]
    assert rows(wc, f"SELECT COUNT(*) FROM TASKRSRC WHERE taskrsrc_id >= {store.LOCAL_ID_BASE}") == [(0,)]
    assert rows(wc, "SELECT task_id FROM TASK WHERE task_code = 'N100'") == [(srv_tid,)]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert p6.call("p6_eppm_push")["refuse_reasons"] == ["No pending change to push."]


def test_push_deletes_and_moves_an_activity(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    assert p6.apply("p6_delete_activity", project="DEMO-A", task_code="A1060")["applied"]
    assert p6.apply("p6_move_activities", project="DEMO-A", items=[{"task_code": "A1010", "wbs": "CON"}])["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"TASK": {"delete": 1, "update": 1}}
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse") and dry["calls"] == 2
    _dry, out = push(p6)
    assert out["applied"] and out["sent"] == ["activity A1010", "activity A1060"]
    assert [(m, e) for m, e, _b in H.calls] == [("PUT", "activity"), ("DELETE", "activity")]
    assert str(ids["A1060"]) not in H.live["activity"]
    assert H.live["activity"][str(ids["A1010"])]["WBSObjectId"] == "12"
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_push_sends_a_swapped_resource_and_a_deleted_assignment(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    add_resource(wc, 900, "DEV")
    add_resource(wc, 901, "DEV2")
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    rid = 800
    H.live["resourceAssignment"][str(rid)] = {
        "ObjectId": str(rid), "ActivityObjectId": str(ids["A1030"]), "ProjectObjectId": "2",
        "ResourceObjectId": "900", "ResourceType": "Labor", "PlannedUnits": "200.0", "RemainingUnits": "200.0",
        "ActualRegularUnits": "0.0", "PlannedUnitsPerTime": "1.0", "RemainingUnitsPerTime": "1.0"}
    con = sqlite3.connect(wc)
    cols = {r[1] for r in con.execute("PRAGMA table_info(TASKRSRC)")}
    row = {k: v for k, v in {"taskrsrc_id": rid, "task_id": ids["A1030"], "proj_id": 2, "rsrc_id": 900, "role_id": None,
                             "rsrc_type": "RT_Labor", "target_qty": 200.0, "remain_qty": 200.0, "act_reg_qty": 0.0,
                             "target_qty_per_hr": 1.0, "remain_qty_per_hr": 1.0, "cost_per_qty": 0.0,
                             "cost_per_qty_source_type": "ST_Rsrc", "cost_qty_link_flag": "Y"}.items() if k in cols}
    con.execute(f"INSERT INTO TASKRSRC ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    con.commit()
    con.close()
    assert p6.apply("p6_update_assignments", project="DEMO-A", items=[{"taskrsrc_id": rid, "new_resource": "DEV2"}])[
        "applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"]["TASKRSRC"]["update"] == 1
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse"), dry
    assert dry["calls"] == 1 and "ResourceObjectId = 901" in dry["would_do"][0]
    _dry, out = push(p6)
    assert out["applied"] and [(m, e) for m, e, _b in H.calls] == [("PUT", "resourceAssignment")]
    live = H.live["resourceAssignment"][str(rid)]
    assert live["ResourceObjectId"] == "901" and float(live["PlannedUnitsPerTime"]) == 1.0
    # now delete the assignment in the copy: one DELETE /resourceAssignment
    assert p6.apply("p6_delete_assignments", project="DEMO-A", items=[{"taskrsrc_id": rid}])["applied"]
    dry = p6.call("p6_eppm_push")
    assert dry["calls"] == 1 and dry["would_do"][0].startswith("1. DELETE assignment")
    _dry, out = push(p6)
    assert out["applied"] and str(rid) not in H.live["resourceAssignment"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_a_push_that_stops_after_creating_resolves_the_server_ids_on_resume(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    p6.apply("p6_add_activities", project="DEMO-A", items=[
        {"task_code": "N100", "task_name": "Added review", "wbs": "ENG", "original_days": 10,
         "predecessors": [{"task_code": "A1020"}]}])
    new_tid = rows(wc, "SELECT task_id FROM TASK WHERE task_code = 'N100'")[0][0]
    H.fail_on.add(("POST", "relationship"))
    _dry, res = push(p6)
    assert res["applied"] is False and res["sent"] == ["activity N100"]
    assert res["failed"]["what"].startswith("relationship")
    srv_tid = int(res["new_ids"][f"TASK:{new_tid}"])
    assert str(srv_tid) in H.live["activity"]
    assert rows(wc, "SELECT task_id FROM TASK WHERE task_code = 'N100'") == [(srv_tid,)]
    # the rest is still pending, named by the server's ObjectId now
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"TASKPRED": {"create": 1}}
    assert pend["changes"][0]["refs"]["task_id"] == srv_tid
    H.fail_on.clear()
    H.calls.clear()
    _dry, res = push(p6)
    assert res["applied"] and len(res["sent"]) == 1
    link = next(v for v in H.live["relationship"].values() if v["SuccessorActivityObjectId"] == str(srv_tid))
    assert link["PredecessorActivityObjectId"] == "103"
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_discard_drops_an_added_activity_and_put_back_a_deleted_one(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    tables = ("TASK", "TASKPRED", "TASKRSRC")
    snap = {t: stable(wc, t) for t in tables}
    p6.apply("p6_add_activities", project="DEMO-A", items=[
        {"task_code": "N100", "task_name": "Added review", "wbs": "ENG", "original_days": 10,
         "predecessors": [{"task_code": "A1020"}]}])
    p6.apply("p6_delete_activity", project="DEMO-A", task_code="A1060")
    p6.apply("p6_move_activities", project="DEMO-A", items=[{"task_code": "A1010", "wbs": "CON"}])
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"TASK": {"create": 1, "delete": 1, "update": 1}, "TASKPRED": {"create": 1}}
    # dropping only the new activity needs its own new relationship dropped too
    add_id = next(x["id"] for x in pend["changes"] if x["action"] == "create" and x["table"] == "TASK")
    with pytest.raises(ValueError, match="drop them in the same call"):
        p6.call("p6_eppm_discard", changes=[add_id])
    res = p6.apply("p6_eppm_discard", changes=["all"])
    assert res["applied"]
    for t in tables:  # every row back as pulled: the deleted activity with its links, the move undone
        assert stable(wc, t) == snap[t], t
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert H.calls == []


def test_discard_puts_back_a_deleted_assignment_and_undoes_a_swap(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    add_resource(wc, 900, "DEV")
    add_resource(wc, 901, "DEV2")
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    rid = 800
    H.live["resourceAssignment"][str(rid)] = {
        "ObjectId": str(rid), "ActivityObjectId": str(ids["A1030"]), "ProjectObjectId": "2",
        "ResourceObjectId": "900", "ResourceType": "Labor", "PlannedUnits": "200.0", "RemainingUnits": "200.0",
        "ActualRegularUnits": "0.0", "PlannedUnitsPerTime": "1.0", "RemainingUnitsPerTime": "1.0"}
    con = sqlite3.connect(wc)
    cols = {r[1] for r in con.execute("PRAGMA table_info(TASKRSRC)")}
    row = {k: v for k, v in {"taskrsrc_id": rid, "task_id": ids["A1030"], "proj_id": 2, "rsrc_id": 900, "role_id": None,
                             "rsrc_type": "RT_Labor", "target_qty": 200.0, "remain_qty": 200.0, "act_reg_qty": 0.0,
                             "target_qty_per_hr": 1.0, "remain_qty_per_hr": 1.0, "cost_per_qty": 0.0,
                             "cost_per_qty_source_type": "ST_Rsrc", "cost_qty_link_flag": "Y"}.items() if k in cols}
    con.execute(f"INSERT INTO TASKRSRC ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    con.commit()
    con.close()
    before_asg = stable(wc, "TASKRSRC")
    before_task = stable(wc, "TASK")
    p6.apply("p6_update_assignments", project="DEMO-A", items=[{"taskrsrc_id": rid, "new_resource": "DEV2"}])
    assert rows(wc, "SELECT rsrc_id FROM TASKRSRC WHERE taskrsrc_id = 800") == [(901,)]
    p6.apply("p6_delete_assignments", project="DEMO-A", items=[{"taskrsrc_id": rid}])
    p6.apply("p6_add_assignments", project="DEMO-A", items=[{"task_code": "A1040", "resource": "DEV"}])
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"]["TASKRSRC"] == {"delete": 1, "create": 1}
    assert all("restore" not in x for x in pend["changes"])  # the snapshots are not shown by status
    res = p6.apply("p6_eppm_discard", changes=["all"])
    assert res["applied"]
    assert stable(wc, "TASKRSRC") == before_asg
    assert stable(wc, "TASK") == before_task
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert H.calls == []


# ---- WBS nodes added, changed, moved or deleted in the working copy (push and discard)

WBS_Q = "SELECT wbs_id, parent_wbs_id, wbs_short_name, wbs_name, seq_num FROM PROJWBS WHERE proj_id = 2 ORDER BY wbs_id"


@pytest.mark.parametrize("scalar_id", [True, False], ids=["release25-string", "release26-array"])
def test_push_creates_wbs_nodes_and_an_activity_under_them(push_env, scalar_id):
    p6, H = push_env
    H.scalar_id = scalar_id
    wc = store.store_path("srv")
    assert rows(wc, WBS_Q) == [(10, 1, "DEMO-A", "Demo project A", 0), (11, 10, "ENG", "Engineering", 1),
                               (12, 10, "CON", "Construction", 2)]
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "DES", "wbs_name": "Design"},
        {"wbs_code": "CIV", "wbs_name": "Civil design", "parent": "DES"}])["applied"]
    assert p6.apply("p6_add_activities", project="DEMO-A", items=[
        {"task_code": "N100", "task_name": "Civil drawings", "wbs": "DES.CIV", "original_days": 5}])["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"PROJWBS": {"create": 2}, "TASK": {"create": 1}}
    assert [c["id"] for c in pend["changes"]] == ["PROJWBS:2000000000", "PROJWBS:2000000001", "TASK:2000000000"]
    assert pend["changes"][0]["labels"] == {"wbs_short_name": "DES", "wbs_name": "Design"}
    assert pend["changes"][1]["fields"]["parent_wbs_id"] == {"pulled": None, "local": 2000000000}
    assert pend["changes"][2]["fields"]["wbs_id"] == {"pulled": None, "local": 2000000001}
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse"), dry
    assert dry["calls"] == 3
    assert dry["would_do"] == [
        "1. POST WBS DES 'Design' (DEMO-A): Code = 'DES', Name = 'Design', ParentObjectId = 10, SequenceNumber = 12",
        "2. POST WBS CIV 'Civil design' (DEMO-A): Code = 'CIV', Name = 'Civil design', ParentObjectId = 2000000000, "
        "SequenceNumber = 10",
        "3. POST activity N100 (DEMO-A): Id = 'N100', Name = 'Civil drawings', Type = 'Task Dependent', WBSObjectId = "
        "2000000001, CalendarObjectId = 1, PlannedDuration = 40.0, RemainingDuration = 40.0, DurationType = 'Fixed "
        "Duration and Units/Time', PercentCompleteType = 'Duration', PhysicalPercentComplete = 0.0",
    ]
    _dry, out = push(p6)
    assert out["applied"] and len(out["sent"]) == 3 and not out.get("failed")
    assert [(m, e) for m, e, _b in H.calls] == [("POST", "wbs"), ("POST", "wbs"), ("POST", "activity")]
    # the body of the second node names the ObjectId the server gave the first one, the activity names the second's
    assert H.calls[0][2] == [{"Code": "DES", "Name": "Design", "ParentObjectId": 10, "SequenceNumber": 12,
                              "ProjectObjectId": 2}]
    assert H.calls[1][2][0]["ParentObjectId"] == 900001
    assert H.calls[2][2][0]["WBSObjectId"] == 900002 and H.calls[2][2][0]["ProjectObjectId"] == 2
    assert H.live["wbs"]["900001"]["Code"] == "DES" and H.live["wbs"]["900001"]["ParentObjectId"] == "10"
    assert H.live["wbs"]["900002"]["ParentObjectId"] == "900001"
    assert H.live["activity"]["900003"]["WBSObjectId"] == "900002"
    assert out["new_ids"] == {"PROJWBS:2000000000": 900001, "PROJWBS:2000000001": 900002, "TASK:2000000000": 900003}
    # the working copy now holds the server's ObjectIds everywhere, and nothing is pending
    assert rows(wc, WBS_Q) == [(10, 1, "DEMO-A", "Demo project A", 0), (11, 10, "ENG", "Engineering", 1),
                               (12, 10, "CON", "Construction", 2), (900001, 10, "DES", "Design", 12),
                               (900002, 900001, "CIV", "Civil design", 10)]
    assert rows(wc, f"SELECT COUNT(*) FROM PROJWBS WHERE wbs_id >= {store.LOCAL_ID_BASE} OR "
                    f"parent_wbs_id >= {store.LOCAL_ID_BASE} OR "
                    f"wbs_name = 'Civil design' AND wbs_id <> 900002") == [(0,)]
    assert rows(wc, "SELECT task_id, wbs_id FROM TASK WHERE task_code = 'N100'") == [(900003, 900002)]
    assert rows(wc, f"SELECT COUNT(*) FROM TASK WHERE task_id >= {store.LOCAL_ID_BASE}") == [(0,)]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert p6.call("p6_eppm_push")["refuse_reasons"] == ["No pending change to push."]
    lines = [json.loads(x) for x in open(out["journal"], encoding="utf-8")]
    assert [x["ok"] for x in lines] == [True] * 3 and [x.get("server_id") for x in lines] == [900001, 900002, 900003]
    assert [x["label"] for x in lines] == ["WBS DES 'Design'", "WBS CIV 'Civil design'", "activity N100"]
    # the pushed nodes are the ones the local tools read as pulled: renaming DES now is an ordinary update
    assert p6.apply("p6_update_wbs", project="DEMO-A", items=[{"wbs": "DEMO-A.DES", "wbs_name": "Detailed design"}])[
        "applied"]
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse") and dry["calls"] == 1
    assert dry["would_do"] == ["1. PUT WBS DES 'Detailed design' (DEMO-A): Name = 'Detailed design'"]
    _dry, out = push(p6)
    assert out["applied"] and [(m, e) for m, e, _b in H.calls][-1] == ("PUT", "wbs")
    assert H.live["wbs"]["900001"]["Name"] == "Detailed design"
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_push_wbs_create_conflict_and_plan_checks(push_env):
    p6, H = push_env
    H.live["wbs"]["800001"] = {"ObjectId": "800001", "ProjectObjectId": "2", "ParentObjectId": "10", "Code": "DES",
                               "Name": "Existing design", "SequenceNumber": "15"}
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[{"wbs_code": "DES", "wbs_name": "Design"}])["applied"]
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and "confirmation_token" not in dry and dry["calls"] == 0
    assert dry["conflicts"] == [{"what": "WBS DES 'Design'", "id": "PROJWBS:2000000000",
                                 "why": "a WBS with code DES already exists under the same parent on the server "
                                        "(ObjectId 800001)"}]
    assert dry["refuse_reasons"] == ["conflict: WBS DES 'Design': a WBS with code DES already exists under the same "
                                     "parent on the server (ObjectId 800001)"]
    assert H.calls == [] and p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 1
    # the checks of a new node before any call is planned (push._plan_create called directly)
    from p6mcp.eppm import push as _push

    class Sess:
        def __init__(self, rows=()):
            self.rows, self.reads = list(rows), []

        def read(self, entity, fields, filt):
            self.reads.append((entity, tuple(fields), filt))
            return self.rows if entity == "wbs" else []

    item = {"table": "PROJWBS", "action": "create", "object_id": 2000000000, "label": "WBS DES 'Design'"}
    base = {"wbs_short_name": {"pulled": None, "local": "DES"}, "wbs_name": {"pulled": None, "local": "Design"},
            "parent_wbs_id": {"pulled": None, "local": 10}}
    calls, done, conflicts = [], [], []
    _push._plan_create(Sess(), "PROJWBS", {"proj_id": None, "fields": dict(base)}, dict(item), calls, done,
                       conflicts, store.LOCAL_ID_BASE)
    assert conflicts == [{**item, "reason": "the new WBS names no project"}] and not calls
    conflicts.clear()
    _push._plan_create(Sess(), "PROJWBS", {"proj_id": 2, "fields": {"wbs_short_name": base["wbs_short_name"]}},
                       dict(item), calls, done, conflicts, store.LOCAL_ID_BASE)
    assert [c["reason"] for c in conflicts] == ["the new WBS lacks ParentObjectId, Name"] and not calls
    conflicts.clear()
    hit = Sess([{"ObjectId": "800001", "Code": "DES", "ParentObjectId": "10"}])
    _push._plan_create(hit, "PROJWBS", {"proj_id": 2, "fields": dict(base)}, dict(item), calls, done, conflicts,
                       store.LOCAL_ID_BASE)
    assert [c["reason"] for c in conflicts] == ["a WBS with code DES already exists under the same parent on the "
                                                "server (ObjectId 800001)"] and not calls
    assert hit.reads == [("wbs", ("ObjectId", "Code", "ParentObjectId"),
                          "ProjectObjectId :eq: 2 :and: Code :eq: 'DES'")]
    conflicts.clear()
    # same code under another parent on the server: no conflict, POST /wbs
    other = Sess([{"ObjectId": "800001", "Code": "DES", "ParentObjectId": "12"}])
    _push._plan_create(other, "PROJWBS", {"proj_id": 2, "fields": dict(base)}, dict(item), calls, done, conflicts,
                       store.LOCAL_ID_BASE)
    assert not conflicts and len(calls) == 1 and calls[0]["method"] == "POST" and calls[0]["path"] == "/wbs"
    assert calls[0]["body"] == [{"Code": "DES", "Name": "Design", "ParentObjectId": 10, "ProjectObjectId": 2}]


def test_push_updates_moves_and_deletes_wbs_nodes(push_env):
    p6, H = push_env
    assert p6.apply("p6_update_wbs", project="DEMO-A", items=[
        {"wbs": "DEMO-A.CON", "wbs_name": "Construction renamed", "wbs_code": "CONS", "sequence": 7}])["applied"]
    assert p6.apply("p6_update_wbs", project="DEMO-A", items=[
        {"wbs": "DEMO-A.ENG", "parent": "DEMO-A.CONS"}])["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"PROJWBS": {"update": 2}}
    assert [c["id"] for c in pend["changes"]] == ["PROJWBS:12", "PROJWBS:11"]
    assert pend["changes"][1]["fields"] == {"parent_wbs_id": {"pulled": 10, "local": 12}}
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse"), dry
    assert dry["would_do"] == [
        "1. PUT WBS CONS 'Construction renamed' (DEMO-A): Code = 'CONS', Name = 'Construction renamed', "
        "SequenceNumber = 7",
        "2. PUT WBS ENG 'Engineering' (DEMO-A): ParentObjectId = 12",
    ]
    _dry, out = push(p6)
    assert out["applied"] and out["sent"] == ["WBS CONS 'Construction renamed'", "WBS ENG 'Engineering'"]
    assert [(m, e) for m, e, _b in H.calls] == [("PUT", "wbs"), ("PUT", "wbs")]
    assert H.calls[0][2] == [{"ObjectId": 12, "Code": "CONS", "Name": "Construction renamed", "SequenceNumber": 7}]
    assert H.calls[1][2] == [{"ObjectId": 11, "ParentObjectId": 12}]
    assert H.live["wbs"]["12"]["Code"] == "CONS" and H.live["wbs"]["11"]["ParentObjectId"] == "12"
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    # a new node, pushed; then deleted in the copy and on the server
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[{"wbs_code": "TMP", "wbs_name": "Temp"}])["applied"]
    _dry, out = push(p6)
    assert out["applied"] and out["new_ids"] == {"PROJWBS:2000000000": 900001}
    assert p6.apply("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP")["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"PROJWBS": {"delete": 1}} and pend["changes"][0]["id"] == "PROJWBS:900001"
    H.calls.clear()
    dry = p6.call("p6_eppm_push")
    assert dry["would_do"] == ["1. DELETE WBS TMP 'Temp' (DEMO-A)"]
    _dry, out = push(p6)
    assert out["applied"] and H.calls == [("DELETE", "wbs", ["900001"])]
    assert "900001" not in H.live["wbs"] and p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_wbs_delete_is_refused_while_the_server_holds_children_or_activities(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[{"wbs_code": "TMP", "wbs_name": "Temp"}])["applied"]
    _dry, out = push(p6)
    assert out["applied"] and out["new_ids"] == {"PROJWBS:2000000000": 900001}
    assert p6.apply("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP")["applied"]
    # in P6 EPPM someone adds a child node and an activity under the node the copy wants to delete
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    H.live["wbs"]["900002"] = {"ObjectId": "900002", "ProjectObjectId": "2", "ParentObjectId": "900001",
                               "Code": "SUB", "Name": "Sub node", "SequenceNumber": "10"}
    H.live["activity"][str(ids["A1000"])]["WBSObjectId"] = "900001"
    H.calls.clear()
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and "confirmation_token" not in dry and dry["calls"] == 0
    why = ("the WBS holds 1 child node(s) and 1 activities on the server now: P6 EPPM would delete them with it")
    assert dry["conflicts"] == [{"what": "WBS TMP 'Temp'", "why": why, "id": "PROJWBS:900001"}]
    assert dry["refuse_reasons"] == ["conflict: WBS TMP 'Temp': " + why]
    assert H.calls == []
    res = p6.s.p6_eppm_push(confirm=True)  # direct call: no token needed
    assert res["applied"] is False and res["error"] == "The push is refused: conflict: WBS TMP 'Temp': " + why
    assert H.calls == [] and "900001" in H.live["wbs"]
    # once P6 EPPM no longer holds anything in the node, the same pending delete goes through
    del H.live["wbs"]["900002"]
    H.live["activity"][str(ids["A1000"])]["WBSObjectId"] = "11"
    _dry, out = push(p6)
    assert out["applied"] and H.calls == [("DELETE", "wbs", ["900001"])] and "900001" not in H.live["wbs"]


def test_discard_undoes_wbs_creates_edits_and_deletes(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[{"wbs_code": "TMP", "wbs_name": "Temp"}])["applied"]
    _dry, out = push(p6)
    assert out["applied"] and out["new_ids"] == {"PROJWBS:2000000000": 900001}
    snap = stable(wc, "PROJWBS")
    assert p6.apply("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP")["applied"]  # a pulled node deleted locally
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "DES", "wbs_name": "Design"},
        {"wbs_code": "CIV", "wbs_name": "Civil design", "parent": "DES"}])["applied"]
    assert p6.apply("p6_update_wbs", project="DEMO-A", items=[
        {"wbs": "DEMO-A.ENG", "wbs_name": "Engineering (edited)"}])["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"PROJWBS": {"delete": 1, "update": 1, "create": 2}}
    assert [c["id"] for c in pend["changes"]] == ["PROJWBS:900001", "PROJWBS:2000000001", "PROJWBS:2000000002",
                                                  "PROJWBS:11"]
    # dropping the new parent alone needs the new child dropped with it
    with pytest.raises(ValueError, match=r"WBS DES has pending nodes or activities under it "
                       r"\(PROJWBS:2000000002\): drop them in the same call, or drop \['all'\]\."):
        p6.call("p6_eppm_discard", changes=["PROJWBS:2000000001"])
    # one change alone: the rename of ENG goes back to its pulled name, the other three stay pending
    res = p6.apply("p6_eppm_discard", changes=["PROJWBS:11"])
    assert res["applied"]
    assert rows(wc, "SELECT wbs_name FROM PROJWBS WHERE wbs_id = 11") == [("Engineering",)]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert [c["id"] for c in pend["changes"]] == ["PROJWBS:900001", "PROJWBS:2000000001", "PROJWBS:2000000002"]
    calls = list(H.calls)
    res = p6.apply("p6_eppm_discard", changes=["all"])
    assert res["applied"]
    assert stable(wc, "PROJWBS") == snap  # the deleted node is back, the new nodes and the rename are gone
    assert rows(wc, "SELECT wbs_name FROM PROJWBS WHERE wbs_id = 11") == [("Engineering",)]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert H.calls == calls  # the server is not touched
    es = [e for e in p6.s._log_entries() if e.get("tool") == "p6_eppm_discard"]
    assert [e["operation"] for e in es] == ["update_wbs", "add_wbs", "delete_wbs", "delete_wbs"]


def test_discard_of_a_new_wbs_needs_its_new_activities_dropped_too(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[{"wbs_code": "DES", "wbs_name": "Design"}])["applied"]
    assert p6.apply("p6_add_activities", project="DEMO-A", items=[
        {"task_code": "N100", "task_name": "Civil drawings", "wbs": "DEMO-A.DES", "original_days": 5}])["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"PROJWBS": {"create": 1}, "TASK": {"create": 1}}
    with pytest.raises(ValueError, match=r"WBS DES has pending nodes or activities under it \(TASK:2000000000\): "
                       r"drop them in the same call, or drop \['all'\]\."):
        p6.call("p6_eppm_discard", changes=["PROJWBS:2000000000"])
    # dropping the activity and then the node in one call works (deepest first, whatever the order given)
    res = p6.apply("p6_eppm_discard", changes=["PROJWBS:2000000000", "TASK:2000000000"])
    assert res["applied"]
    assert rows(wc, "SELECT COUNT(*) FROM PROJWBS WHERE proj_id = 2") == [(3,)]
    assert rows(wc, "SELECT COUNT(*) FROM TASK WHERE task_code = 'N100'") == [(0,)]
    assert rows(wc, "SELECT COUNT(*) FROM PROJWBS WHERE wbs_id >= 2000000000") == [(0,)]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert H.calls == []


def test_push_deletes_wbs_children_before_their_parent_in_one_push(push_env):
    """A branch emptied in the working copy (leaves first, then the parent) is one push: the children's DELETEs
    go before their parent's, and the parent's delete is not refused for children this push removes itself."""
    p6, H = push_env
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "TMP", "wbs_name": "Temp"},
        {"wbs_code": "SUB", "wbs_name": "Sub node", "parent": "DEMO-A.TMP"}])["applied"]
    _dry, out = push(p6)
    assert out["applied"] and out["new_ids"] == {"PROJWBS:2000000000": 900001, "PROJWBS:2000000001": 900002}
    assert H.live["wbs"]["900002"]["ParentObjectId"] == "900001"
    assert p6.apply("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP.SUB")["applied"]
    assert p6.apply("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP")["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"PROJWBS": {"delete": 2}}
    H.calls.clear()
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse"), dry
    assert dry["would_do"] == ["1. DELETE WBS SUB 'Sub node' (DEMO-A)", "2. DELETE WBS TMP 'Temp' (DEMO-A)"]
    _dry, out = push(p6)
    assert out["applied"] and out["sent"] == ["WBS SUB 'Sub node'", "WBS TMP 'Temp'"]
    assert H.calls == [("DELETE", "wbs", ["900002"]), ("DELETE", "wbs", ["900001"])]
    assert "900001" not in H.live["wbs"] and "900002" not in H.live["wbs"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_push_deletes_a_nodes_activities_then_the_node_in_one_push(push_env):
    """The activities of a node deleted in the working copy are sent as activity deletes before the node's
    DELETE; the node's delete is not refused for activities this push removes itself."""
    p6, H = push_env
    wc = store.store_path("srv")
    ids = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[{"wbs_code": "TMP", "wbs_name": "Temp"}])["applied"]
    _dry, out = push(p6)
    assert out["applied"] and out["new_ids"] == {"PROJWBS:2000000000": 900001}
    # an activity of the project moved into the new node, then node and activity deleted in the working copy
    assert p6.apply("p6_move_activities", project="DEMO-A", items=[{"task_code": "A1020", "wbs": "DEMO-A.TMP"}])[
        "applied"]
    _dry, out = push(p6)
    assert out["applied"] and out["sent"] == ["activity A1020"]
    assert H.live["activity"][str(ids["A1020"])]["WBSObjectId"] == "900001"
    # the local copy still refuses the node while its activity is in it (delete the activity first)
    with pytest.raises(ValueError, match=r"WBS DEMO-A\.TMP holds 1 activities \(A1020\): move or delete them first\."):
        p6.call("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP")
    assert p6.apply("p6_delete_activity", project="DEMO-A", task_code="A1020")["applied"]
    assert p6.apply("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP")["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"TASK": {"delete": 1}, "PROJWBS": {"delete": 1}}
    H.calls.clear()
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse"), dry
    assert dry["would_do"] == ["1. DELETE activity A1020 (DEMO-A)", "2. DELETE WBS TMP 'Temp' (DEMO-A)"]
    _dry, out = push(p6)
    assert out["applied"] and H.calls == [("DELETE", "activity", [str(ids["A1020"])]),
                                           ("DELETE", "wbs", ["900001"])]
    assert "900001" not in H.live["wbs"] and str(ids["A1020"]) not in H.live["activity"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_push_moves_a_child_out_and_deletes_its_old_parent_in_one_push(push_env):
    """A child moved to another node in the working copy travels as a PUT before its old parent's DELETE."""
    p6, H = push_env
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "TMP", "wbs_name": "Temp"},
        {"wbs_code": "SUB", "wbs_name": "Sub node", "parent": "DEMO-A.TMP"}])["applied"]
    _dry, out = push(p6)
    assert out["applied"] and out["new_ids"] == {"PROJWBS:2000000000": 900001, "PROJWBS:2000000001": 900002}
    assert p6.apply("p6_update_wbs", project="DEMO-A", items=[{"wbs": "DEMO-A.TMP.SUB", "parent": "DEMO-A.ENG"}])[
        "applied"]
    assert p6.apply("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP")["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"PROJWBS": {"update": 1, "delete": 1}}
    H.calls.clear()
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse"), dry
    assert dry["would_do"] == ["1. PUT WBS SUB 'Sub node' (DEMO-A): ParentObjectId = 11",
                              "2. DELETE WBS TMP 'Temp' (DEMO-A)"]
    _dry, out = push(p6)
    assert out["applied"] and H.calls == [("PUT", "wbs", [{"ObjectId": 900002, "ParentObjectId": 11}]),
                                           ("DELETE", "wbs", ["900001"])]
    assert H.live["wbs"]["900002"]["ParentObjectId"] == "11" and "900001" not in H.live["wbs"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_wbs_delete_plan_puts_children_first_and_counts_only_what_it_leaves(push_env):
    """push.plan called directly: whatever order the pending list has, a parent's DELETE is planned after its
    children's, and the server-side guard only counts children and activities this push does not remove."""
    p6, H = push_env
    from p6mcp.eppm import push as _push
    assert p6.apply("p6_create_wbs", project="DEMO-A", items=[
        {"wbs_code": "TMP", "wbs_name": "Temp"},
        {"wbs_code": "SUB", "wbs_name": "Sub node", "parent": "DEMO-A.TMP"}])["applied"]
    _dry, out = push(p6)
    assert out["applied"] and out["new_ids"] == {"PROJWBS:2000000000": 900001, "PROJWBS:2000000001": 900002}
    assert p6.apply("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP.SUB")["applied"]
    assert p6.apply("p6_delete_wbs", project="DEMO-A", wbs="DEMO-A.TMP")["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]["changes"]
    assert [c["id"] for c in pend] == ["PROJWBS:900002", "PROJWBS:900001"]

    class Sess:
        """Reads like the fake server: by ObjectId list, by ParentObjectId, by WBSObjectId."""
        def read(self, entity, fields, filt):
            rows = list(H.live.get(entity, {}).values())
            if filt.startswith("ObjectId :eq:"):
                ids = re.findall(r"ObjectId :eq: (\d+)", filt)
                return [r for r in rows if str(r.get("ObjectId")) in ids]
            m = re.match(r"(ParentObjectId|WBSObjectId) :eq: (\d+)$", filt)
            assert m, filt
            return [r for r in rows if str(r.get(m.group(1))) == m.group(2)]

    pl = _push.plan(Sess(), list(reversed(pend)), store.LOCAL_ID_BASE)  # parent listed before its child
    assert pl["conflicts"] == [] and pl["already_done"] == []
    assert [(c["method"], c["path"], c["label"]) for c in pl["calls"]] == [
        ("DELETE", "/wbs?ObjectId=900002", "WBS SUB 'Sub node'"),
        ("DELETE", "/wbs?ObjectId=900001", "WBS TMP 'Temp'")]
    # the parent's delete alone, with a child on the server that this push does not delete: still refused
    pl = _push.plan(Sess(), [pend[1]], store.LOCAL_ID_BASE)
    assert pl["calls"] == []
    assert [c["reason"] for c in pl["conflicts"]] == [
        "the WBS holds 1 child node(s) and 0 activities on the server now: P6 EPPM would delete them with it"]



# ---------------------------------------------------------------------------------------------------------------
# activity details on a P6 EPPM working copy: steps (TASKPROC -> activityStep), notebook notes (TASKMEMO ->
# activityNote) and expenses (PROJCOST -> activityExpense). Measured on P6 EPPM 25.12: PercentComplete is a fraction
# 0..1 (a value above 1 is refused), IsCompleted / AutoComputeActuals are JSON booleans, AccrualType is its English
# text, the descriptions and notes keep the HTML they are sent, PUT takes the changed fields only.

def test_detail_create_push_sends_steps_notebooks_expenses(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    assert p6.apply("p6_update_steps", project="DEMO-A", items=[
        {"task_code": "A1010", "step": "QA check", "action": "add", "weight": 2, "pct_complete": 25,
         "description": "Kickoff & QA"}])["applied"]
    assert p6.apply("p6_update_notebooks", project="DEMO-A", items=[
        {"task_code": "A1040", "topic": "Site notes", "text": "Gate opens at 7\n\nBadge required"}])["applied"]
    assert p6.apply("p6_update_expenses", project="DEMO-A", items=[
        {"task_code": "A1040", "expense": "Scaffolding", "action": "add", "category": "Travel", "budgeted_units": 2,
         "price_per_unit": 500, "vendor": "Vendor B", "po_number": "PO-9", "accrual": "end",
         "description": "Two weeks"}])["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"TASKPROC": {"create": 1}, "TASKMEMO": {"create": 1}, "PROJCOST": {"create": 1}}
    dry, res = push(p6)
    assert not dry.get("would_refuse") and dry["calls"] == 3
    assert dry["risk"] == {"low": 3, "medium": 0, "high": 0} and dry["reschedule_needed"] is False
    assert [x.split(" ")[1] for x in dry["would_do"]] == ["POST", "POST", "POST"]
    assert str(dry["would_do"][0]).startswith("1. POST step QA check of activity A1010 (DEMO-A)")
    assert res["applied"] and len(res["sent"]) == 3
    assert [(m, e) for m, e, _b in H.calls] == [("POST", "activityStep"), ("POST", "activityNote"),
                                                 ("POST", "activityExpense")]
    step, note, exp = H.calls[0][2][0], H.calls[1][2][0], H.calls[2][2][0]
    assert (step["ActivityObjectId"], step["Name"], step["Weight"], step["PercentComplete"], step["IsCompleted"]) == \
        (102, "QA check", 2.0, 0.25, False)  # 25 % of the working copy is the fraction 0.25 on the wire
    assert "Kickoff &amp; QA" in step["Description"] and "\n" not in step["Description"]
    assert (note["ActivityObjectId"], note["NotebookTopicObjectId"]) == (105, 2)
    assert "Gate opens at 7" in note["Note"] and "\n" not in note["Note"]  # the XER export drops line breaks
    assert (exp["ActivityObjectId"], exp["ExpenseItem"], exp["ExpenseCategoryObjectId"]) == (105, "Scaffolding", 2)
    assert (exp["PlannedCost"], exp["RemainingCost"], exp["PlannedUnits"], exp["PricePerUnit"]) == \
        (1000.0, 1000.0, 2.0, 500.0)
    assert (exp["AccrualType"], exp["AutoComputeActuals"], exp["Vendor"], exp["DocumentNumber"]) == \
        ("End of Activity", False, "Vendor B", "PO-9")
    assert "Two weeks" in exp["ExpenseDescription"]
    assert res["new_ids"] == {"TASKPROC:2000000000": 900001, "TASKMEMO:2000000000": 900002,
                              "PROJCOST:2000000000": 900003}
    # the working copy uses the ObjectIds the server answered; nothing is pending any more
    assert rows(wc, "SELECT proc_id, proc_name, seq_num, proc_wt, complete_pct, complete_flag FROM TASKPROC "
                    "WHERE proc_name = 'QA check'") == [(900001, "QA check", 130, 2.0, 25.0, "N")]
    assert rows(wc, "SELECT memo_id, memo_type_id, task_id FROM TASKMEMO WHERE task_id = 105") == [(900002, 2, 105)]
    assert rows(wc, "SELECT cost_item_id, cost_name, target_cost, remain_cost FROM PROJCOST WHERE task_id = 105") == \
        [(900003, "Scaffolding", 1000.0, 1000.0)]
    assert not rows(wc, f"SELECT 1 FROM TASKPROC WHERE proc_id >= {store.LOCAL_ID_BASE}")
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert H.live["activityStep"]["900001"]["Name"] == "QA check" and H.live["activityNote"]["900002"]["Note"]
    assert H.live["activityExpense"]["900003"]["ExpenseItem"] == "Scaffolding"


def test_detail_update_push_sends_changed_fields_only(push_env):
    p6, H = push_env
    # step 1 (task 102 "Concept"): rename, weight, percent (100 % -> 50 %), description
    assert p6.apply("p6_update_steps", project="DEMO-A", items=[
        {"task_code": "A1010", "proc_id": 1, "new_name": "Concept v2", "weight": 2.5, "pct_complete": 50,
         "description": "Agreed with client & QA"}])["applied"]
    # notebook memo 1 (task 102, topic Scope): a BLOB in the P6 table, a REST text on the server
    assert p6.apply("p6_update_notebooks", project="DEMO-A", items=[
        {"task_code": "A1010", "topic": "Scope", "text": "New scope text"}])["applied"]
    # expense 1 (task 103 "Switchgear", 4 x 2500): price 3000 -> budget 12000 (the activity has not started)
    assert p6.apply("p6_update_expenses", project="DEMO-A", items=[
        {"task_code": "A1020", "expense": "Switchgear", "price_per_unit": 3000}])["applied"]
    st = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert st["by_table"] == {"TASKPROC": {"update": 1}, "TASKMEMO": {"update": 1}, "PROJCOST": {"update": 1}}
    by_id = {c["id"]: c for c in st["changes"]}
    assert sorted(by_id["TASKPROC:1"]["fields"]) == ["complete_flag", "complete_pct", "proc_descr", "proc_name",
                                                     "proc_wt"]
    assert by_id["TASKPROC:1"]["labels"] == {"task_code": "A1010", "step": "Concept v2"}
    assert by_id["TASKMEMO:1"]["labels"] == {"task_code": "A1010", "topic": "Scope"}
    assert by_id["PROJCOST:1"]["labels"] == {"task_code": "A1020", "expense": "Switchgear"}
    dry, res = push(p6)
    assert not dry.get("would_refuse") and dry["calls"] == 3 and dry["risk"]["low"] == 3
    assert res["applied"]
    assert [(m, e) for m, e, _b in H.calls] == [("PUT", "activityStep"), ("PUT", "activityNote"),
                                                 ("PUT", "activityExpense")]
    step, note, exp = H.calls[0][2][0], H.calls[1][2][0], H.calls[2][2][0]
    assert step["ObjectId"] == 1 and step["Name"] == "Concept v2" and step["Weight"] == 2.5
    assert (step["PercentComplete"], step["IsCompleted"]) == (0.5, False)  # 50 % -> 0.5, the flag back to false
    assert "Agreed with client &amp; QA" in step["Description"] and "SequenceNumber" not in step  # unchanged: not sent
    assert note["ObjectId"] == 1 and "New scope text" in note["Note"]
    assert exp["ObjectId"] == 1 and exp["PlannedCost"] == 12000.0 and exp["RemainingCost"] == 12000.0
    assert exp["PricePerUnit"] == 3000.0
    # unchanged fields (the item name, its units, the vendor...) are left out of the PUT
    assert not {"ExpenseItem", "PlannedUnits", "Vendor"} & set(exp)
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_detail_conflict_refuses_the_whole_push(push_env):
    p6, H = push_env
    assert p6.apply("p6_update_steps", project="DEMO-A", items=[
        {"task_code": "A1010", "proc_id": 2, "weight": 4}])["applied"]
    H.live["activityStep"]["2"]["Weight"] = "9"  # someone changed the same step in P6 EPPM since the pull
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and "conflict" in dry["refuse_reasons"][0] and "confirmation_token" not in dry
    assert dry["conflicts"][0]["what"].startswith("step Detail of activity A1010")
    assert "Weight" in dry["conflicts"][0]["why"] and dry["calls"] == 0
    assert not [c for c in H.calls if c[0] == "PUT"]  # nothing was sent
    # the server already holds the local value: the change counts as done, nothing is sent
    H.live["activityStep"]["2"]["Weight"] = "4.0"
    dry, res = push(p6)
    assert dry["calls"] == 0 and dry["already_done"] and res["applied"]
    assert not [c for c in H.calls if c[0] == "PUT"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_detail_delete_push_and_risk_summary(push_env):
    p6, H = push_env
    from p6mcp.eppm import push as _push
    assert [_push.risk("TASK", "delete"), _push.risk("PROJWBS", "delete"), _push.risk("TASK", "update"),
            _push.risk("TASKRSRC", "create"), _push.risk("TASKPROC", "delete")] == \
        ["high", "high", "medium", "medium", "low"]
    assert p6.apply("p6_update_steps", project="DEMO-A",
                    items=[{"task_code": "A1010", "proc_id": 2, "action": "delete"}])["applied"]
    assert p6.apply("p6_update_notebooks", project="DEMO-A", items=[
        {"task_code": "A1030", "topic": "Site notes", "action": "delete"}])["applied"]
    assert p6.apply("p6_update_expenses", project="DEMO-A", items=[
        {"task_code": "A1030", "expense": "Site visits", "action": "delete"}])["applied"]
    assert p6.apply("p6_update_activities", project="DEMO-A",
                    items=[{"task_code": "A1010", "task_name": "Renamed"}])["applied"]
    dry, res = push(p6)
    # one schedule change beside the three detail deletes: the summary says the server is to be rescheduled
    assert dry["risk"] == {"low": 3, "medium": 1, "high": 0} and dry["reschedule_needed"] is True
    assert sorted(str(x).split(" ", 1)[1].split(" ")[0] for x in dry["would_do"]) == \
        ["DELETE", "DELETE", "DELETE", "PUT"]
    assert res["applied"] and len(res["sent"]) == 4
    deletes = [(m, e, b) for m, e, b in H.calls if m == "DELETE"]
    assert ("DELETE", "activityStep", ["2"]) in deletes and ("DELETE", "activityNote", ["2"]) in deletes
    assert ("DELETE", "activityExpense", ["2"]) in deletes
    assert all("2" not in H.live[e] for e in ("activityStep", "activityNote", "activityExpense"))
    assert H.live["activityStep"]["1"]["Name"] == "Concept" and H.live["activityNote"]["1"]["Note"]  # the others stay
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_detail_discard_puts_the_working_copy_back(push_env):
    p6, H = push_env
    wc = store.store_path("srv")
    q = "SELECT proc_id, proc_name, proc_wt, complete_pct, complete_flag FROM TASKPROC ORDER BY proc_id"
    before = rows(wc, q)
    assert p6.apply("p6_update_steps", project="DEMO-A",
                    items=[{"task_code": "A1010", "proc_id": 1, "weight": 5}])["applied"]
    assert p6.apply("p6_update_steps", project="DEMO-A", items=[
        {"task_code": "A1040", "step": "Temp step", "action": "add"}])["applied"]
    assert p6.apply("p6_update_expenses", project="DEMO-A", items=[
        {"task_code": "A1030", "expense": "Site visits", "action": "delete"}])["applied"]
    ids = [c["id"] for c in p6.call("p6_eppm_status", check_server=False)["pending"]["changes"]]
    assert ids == ["TASKPROC:1", "TASKPROC:2000000000", "PROJCOST:2"]
    dry = p6.call("p6_eppm_discard", changes=ids)
    assert dry["dry_run"] and "step Concept of activity A1010: back to its pulled values" in " ".join(dry["would_do"])
    res = p6.apply("p6_eppm_discard", changes=ids)
    assert res["applied"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert rows(wc, q) == before
    assert rows(wc, "SELECT cost_item_id, cost_name, target_cost FROM PROJCOST WHERE cost_item_id = 2") == \
        [(2, "Site visits", 800.0)]
    assert not [c for c in H.calls if c[0] in ("PUT", "POST", "DELETE")]  # the server was not touched


# ----------------------------------------------------------------- write safety of an EPPM server (p6mcp.eppm.safety)

def rename_activity(p6, code, name):
    """A local edit of the working copy: the name of one activity (one pending update)."""
    return p6.apply("p6_update_activities", project="DEMO-A", items=[{"task_code": code, "task_name": name}])["applied"]


def set_server(p6, **changes):
    """Change the EPPM server profile of the fixture in place (a value None removes the key)."""
    prof = dict(p6.cfg["eppm_profiles"][0])
    for k, v in changes.items():
        if v is None:
            prof.pop(k, None)
        else:
            prof[k] = v
    p6.set(eppm_profiles=[prof], eppm_active="srv")


def test_write_safety_deletes_refused_by_default(push_env):
    p6, H = push_env
    set_server(p6, allow_delete=None)  # a profile without the key: the default, deleting is off
    assert p6.apply("p6_delete_activity", project="DEMO-A", task_code="A1060")["applied"]
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and "confirmation_token" not in dry
    assert dry["write_safety"] == {"write_scope": "plan", "needed_scope": "plan", "allow_delete": False,
                                   "max_changes_per_push": 200, "allowed_projects": [], "deletes": 1}
    assert dry["risk"]["high"] == 1 and dry["calls"] == 1
    assert any("allow_delete" in str(r) and "activity A1060" in str(r) for r in dry["refuse_reasons"])
    assert not H.calls  # the server was not touched
    # turning deletion on asks for AND DELETE 1 in the confirmation text
    set_server(p6, allow_delete=True)
    dry = p6.call("p6_eppm_push")
    assert not dry.get("would_refuse") and dry["confirmation_text_required"] == "PUSH TO srv AND DELETE 1"
    assert dry["write_safety"]["deletes"] == 1 and dry["write_safety"]["allow_delete"] is True
    tok = dry["confirmation_token"]
    with pytest.raises(ValueError, match="PUSH TO srv AND DELETE 1"):
        p6.call("p6_eppm_push", dry_run=False, confirmation_token=tok, confirmation_text="PUSH TO srv")
    assert not H.calls
    res = p6.call("p6_eppm_push", dry_run=False, confirmation_token=tok, confirmation_text="PUSH TO srv AND DELETE 1")
    assert res["applied"] and [c[0] for c in H.calls] == ["DELETE"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_write_safety_a_push_without_deletes_keeps_its_confirmation_text(push_env):
    p6, H = push_env
    set_server(p6, allow_delete=None)
    assert rename_activity(p6, "A1010", "N1")
    dry, res = push(p6)
    assert dry["confirmation_text_required"] == "PUSH TO srv" and res["applied"]
    assert dry["write_safety"]["deletes"] == 0 and dry["write_safety"]["allow_delete"] is False


def test_write_safety_max_changes_per_push(push_env):
    p6, H = push_env
    set_server(p6, max_changes_per_push=1)
    assert rename_activity(p6, "A1010", "N1")
    assert rename_activity(p6, "A1020", "N2")
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and dry["calls"] == 2 and "confirmation_token" not in dry
    assert any("max_changes_per_push" in str(r) for r in dry["refuse_reasons"])
    assert not H.calls
    set_server(p6, max_changes_per_push=2)
    dry, res = push(p6)
    assert res["applied"] and len(res["sent"]) == 2 and dry["write_safety"]["max_changes_per_push"] == 2


def test_write_safety_allowed_projects(push_env):
    p6, H = push_env
    set_server(p6, allowed_projects=["OTHER-PROJ"])
    assert rename_activity(p6, "A1010", "N1")
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and not H.calls
    assert any("allowed_projects" in str(r) and "DEMO-A" in str(r) for r in dry["refuse_reasons"])
    assert dry["write_safety"]["allowed_projects"] == ["OTHER-PROJ"]
    set_server(p6, allowed_projects=["demo-a"])  # Project IDs are compared without case
    dry, res = push(p6)
    assert res["applied"]


def test_write_safety_scopes_and_needs():
    from p6mcp import policy
    from p6mcp.eppm import safety
    assert safety.limits({}) == {"write_scope": "plan", "allow_delete": False, "max_changes_per_push": 200,
                                 "allowed_projects": []}
    assert safety.limits({"write_scope": "bogus", "max_changes_per_push": 0}) == safety.limits({})
    assert safety.need_of({"table": "TASK"}) == "plan"
    assert safety.need_of({"table": "UDFVALUE"}) == "extended"
    assert safety.need_of({"table": "TASKPRED", "tools": ["p6_fix_out_of_sequence"]}) == "extended"
    assert safety.need_of({"table": "UDFVALUE", "tools": ["p6_eppm_push"]}) == "extended"
    assert safety.need_of({"table": "PROJECT"}) == "admin"
    calls = [{"table": "TASK", "action": "update", "risk": "medium", "change": {"table": "TASK"}},
             {"table": "TASK", "action": "delete", "risk": "high", "change": {"table": "TASK"}}]
    assert safety.confirm_suffix(calls) == " AND DELETE 1" and safety.confirm_suffix(calls[:1]) == ""
    assert safety.edit_refusal({"write_scope": "plan"}, "p6_update_udfs") is not None
    assert safety.edit_refusal({"write_scope": "extended"}, "p6_update_udfs") is None
    assert safety.edit_refusal({}, "p6_delete_activity") is None
    assert all(t in policy.TOOL_KIND for t in safety.TOOL_SCOPE)
    assert set(safety.SCOPES) == {"plan", "extended", "admin"}


def test_write_safety_settings_are_validated(p6):
    from p6mcp import config, settings_logic
    base = {"name": "s", "base_url": "http://h/p6", "confirmed": True}

    def errs(**kw):
        return config._check_eppm({"eppm_profiles": [dict(base, **kw)], "eppm_active": None})

    assert errs() == []  # absent keys: the defaults
    assert errs(write_scope="plan", allow_delete=False, max_changes_per_push=200, allowed_projects=["A"]) == []
    assert any("write_scope" in e for e in errs(write_scope="root"))
    assert any("allow_delete" in e for e in errs(allow_delete="yes"))
    assert any("max_changes_per_push" in e for e in errs(max_changes_per_push=0))
    assert any("max_changes_per_push" in e for e in errs(max_changes_per_push=True))
    assert any("allowed_projects" in e for e in errs(allowed_projects=[""]))
    data = {"eppm_profiles": [dict(base, allow_delete=False)], "eppm_active": "s"}
    out = settings_logic.update_eppm_profile(data, "s", allow_delete=True, write_scope="extended",
                                             allowed_projects=[" P1 ", "", "P2"])
    e = out["eppm_profiles"][0]
    assert e["allow_delete"] is True and e["write_scope"] == "extended" and e["allowed_projects"] == ["P1", "P2"]
    assert e["confirmed"] is True  # a safety setting is not a connection setting: the tested connection stands
    with pytest.raises(config.ConfigError):
        settings_logic.update_eppm_profile(data, "s", allow_delete_now=True)


def test_push_snapshots_the_working_copy_first(push_env, monkeypatch):
    p6, H = push_env
    assert rename_activity(p6, "A1010", "N1")
    dry, res = push(p6)
    snap = res["snapshot"]
    assert res["applied"] and os.path.isfile(snap) and os.path.basename(os.path.dirname(snap)) == "snapshots"
    assert os.path.dirname(os.path.dirname(snap)) == store.store_dir("srv")
    assert rows(snap, "SELECT task_name FROM TASK WHERE task_code = 'A1010'") == [("N1",)]  # the copy as it was
    assert store.read_manifest("srv")["pushes"][-1]["snapshot"] == snap
    # a snapshot that cannot be written stops the push before anything is sent
    assert rename_activity(p6, "A1010", "N2")
    calls = len(H.calls)

    def boom(*a, **k):
        raise OSError("disk full")

    orig = store.snapshot
    monkeypatch.setattr(store, "snapshot", boom)
    dry, res = push(p6)
    assert res["applied"] is False and "disk full" in res["error"] and "nothing was sent" in res["error"]
    assert len(H.calls) == calls and p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 1
    # the newest backup_retention snapshots are kept
    monkeypatch.setattr(store, "snapshot", orig)
    p6.set(backup_retention=1)
    dry, res = push(p6)
    assert res["applied"]
    assert len([f for f in os.listdir(os.path.dirname(snap)) if f.endswith(".db")]) == 1


# ---------------------------------------------------------------------------------------------------------------
# activity UDF values (udfValue) and activity code values (activityCodeAssignment) on a P6 EPPM working copy.
# Measured on P6 EPPM 25.12 (docs/EPPM_PLAN.md section 18): udfValue takes {UDFTypeObjectId, ForeignObjectId,
# ProjectObjectId, <value field>} (POST) or {UDFTypeObjectId, ForeignObjectId, <value field>} (PUT): Text, Double,
# Integer, Cost, StartDate, FinishDate or Indicator (Red / Yellow / Green / Blue for the working copy's
# UDF_G1..UDF_G4; None for no icon); a cleared value is DELETE /udfValue with the body [{UDFTypeObjectId,
# ForeignObjectId}]. activityCodeAssignment: POST {ActivityObjectId, ActivityCodeObjectId}; a replaced value is PUT
# with ActivityCodeTypeObjectId too; a cleared value is DELETE with the body [{ActivityObjectId,
# ActivityCodeTypeObjectId}]. Neither has an ObjectId: POST answers the created object(s), DELETE true.

UDF_TYPES = ((501, "Area", "FT_TEXT"), (502, "Weight", "FT_FLOAT_2_DECIMALS"), (503, "Crew", "FT_INT"),
             (504, "Budget", "FT_MONEY"), (505, "Start window", "FT_START_DATE"), (506, "Cutoff", "FT_END_DATE"),
             (507, "Flag", "FT_STATICTYPE"), (508, "Discipline code", "FT_CODE"))
CODE_TYPE_ID, CODES = 205, ((3174, "CIV", "Civil"), (3175, "MEC", "Mechanical"), (3176, "ELE", "Electrical"))


def seed_values(p6, H):
    """UDF types of every data type and one global activity code type in the working copy, with the values the fake
    server holds: A1010 (102) Area 'North yard', Crew 4, Start window 2026-03-01 08:00, Flag Red = UDF_G1 and code
    Discipline CIV (3174); A1020 (103) Weight 2.5, Budget 1000, Cutoff 2026-04-01 17:00. No code UDF value."""
    wc = store.store_path("srv")
    con = sqlite3.connect(wc)
    con.executemany("INSERT INTO UDFTYPE (udf_type_id, table_name, udf_type_label, logical_data_type) "
                    "VALUES (?, 'TASK', ?, ?)", UDF_TYPES)
    con.executemany("INSERT INTO UDFVALUE (udf_type_id, fk_id, proj_id, udf_text, udf_number, udf_date) "
                    "VALUES (?, ?, 2, ?, ?, ?)",
                    [(501, 102, "North yard", None, None), (502, 103, None, 2.5, None),
                     (503, 102, None, 4.0, None), (504, 103, None, 1000.0, None),
                     (505, 102, None, None, "2026-03-01 08:00:00"),
                     (506, 103, None, None, "2026-04-01 17:00:00"), (507, 102, "UDF_G1", None, None)])
    con.execute("INSERT INTO ACTVTYPE (actv_code_type_id, actv_code_type, proj_id, actv_code_type_scope, seq_num) "
                "VALUES (?, 'Discipline', NULL, 'AS_Global', 900)", (CODE_TYPE_ID,))
    con.executemany("INSERT INTO ACTVCODE (actv_code_id, parent_actv_code_id, actv_code_type_id, short_name, "
                    "actv_code_name, seq_num) VALUES (?, NULL, ?, ?, ?, ?)",
                    [(cid, CODE_TYPE_ID, short, name, i + 1) for i, (cid, short, name) in enumerate(CODES)])
    con.execute("INSERT INTO TASKACTV (task_id, actv_code_type_id, actv_code_id, proj_id) VALUES (102, ?, 3174, 2)",
                (CODE_TYPE_ID,))
    # a code UDF's code list (a table a P6 database with code UDFs has; the synthetic database has none)
    con.execute("CREATE TABLE UDFCODE (udf_code_id INTEGER PRIMARY KEY, udf_type_id INTEGER, short_name TEXT, "
                "udf_code_name TEXT)")
    con.execute("INSERT INTO UDFCODE (udf_code_id, udf_type_id, short_name, udf_code_name) VALUES (1, 508, 'A', "
                "'Alpha')")
    con.commit()
    con.close()
    live = H.live
    live["udfValue"].update({
        "501:102": {"UDFTypeObjectId": "501", "ForeignObjectId": "102", "ProjectObjectId": "2",
                    "Text": "North yard"},
        "502:103": {"UDFTypeObjectId": "502", "ForeignObjectId": "103", "ProjectObjectId": "2", "Double": "2.5"},
        "503:102": {"UDFTypeObjectId": "503", "ForeignObjectId": "102", "ProjectObjectId": "2", "Integer": "4"},
        "504:103": {"UDFTypeObjectId": "504", "ForeignObjectId": "103", "ProjectObjectId": "2", "Cost": "1000.0"},
        "505:102": {"UDFTypeObjectId": "505", "ForeignObjectId": "102", "ProjectObjectId": "2",
                    "StartDate": "2026-03-01T08:00:00"},
        "506:103": {"UDFTypeObjectId": "506", "ForeignObjectId": "103", "ProjectObjectId": "2",
                    "FinishDate": "2026-04-01T17:00:00"},
        "507:102": {"UDFTypeObjectId": "507", "ForeignObjectId": "102", "ProjectObjectId": "2", "Indicator": "Red"},
    })
    live["activityCodeAssignment"]["102:205"] = {"ActivityObjectId": "102", "ActivityCodeTypeObjectId": "205",
                                                 "ActivityCodeObjectId": "3174", "ActivityCodeValue": "CIV"}
    H.code_types = {str(cid): str(CODE_TYPE_ID) for cid, _s, _n in CODES}


def test_value_udf_push_sets_changes_and_creates(push_env):
    p6, H = push_env
    seed_values(p6, H)
    set_server(p6, write_scope="extended")
    items = [{"task_code": "A1010", "udf": "Area", "value": "South yard"},
             {"task_code": "A1010", "udf": "Flag", "value": "UDF_G2"},
             {"task_code": "A1020", "udf": "Area", "value": "New area"},
             {"task_code": "A1020", "udf": "Weight", "value": 3.25},
             {"task_code": "A1010", "udf": "Crew", "value": 7},
             {"task_code": "A1020", "udf": "Budget", "value": 1500.5},
             {"task_code": "A1010", "udf": "Start window", "value": "2026-03-05 09:30"},
             {"task_code": "A1020", "udf": "Cutoff", "value": "2026-04-10"}]
    res = p6.apply("p6_update_udfs", project="DEMO-A", items=items)
    assert res["applied"], res
    st = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert st["by_table"] == {"UDFVALUE": {"update": 8}}
    ch = {c["id"]: c for c in st["changes"]}
    assert ch["UDFVALUE:501:103"]["labels"] == {"task_code": "A1020", "udf": "Area"}
    assert ch["UDFVALUE:501:103"]["fields"] == {"udf_text": {"pulled": None, "local": "New area"}}
    assert ch["UDFVALUE:507:102"]["fields"] == {"udf_text": {"pulled": "UDF_G1", "local": "UDF_G2"}}
    assert ch["UDFVALUE:503:102"]["fields"] == {"udf_number": {"pulled": 4.0, "local": 7.0}}
    dry, out = push(p6)
    assert not dry.get("would_refuse"), dry
    assert dry["calls"] == 8 and dry["risk"] == {"low": 8, "medium": 0, "high": 0}
    assert dry["reschedule_needed"] is False and dry["write_safety"]["needed_scope"] == "extended"
    assert dry["confirmation_text_required"] == "PUSH TO srv"  # clearing nothing and deleting nothing
    assert dry["would_do"][0] == "1. PUT UDF Area of activity A1010 (DEMO-A): Text = 'South yard'"
    assert dry["would_do"][2] == "3. POST UDF Area of activity A1020 (DEMO-A): Text = 'New area'"
    assert out["applied"] and len(out["sent"]) == 8 and out["new_ids"] == {}, out.get("failed")
    assert [m for m, _e, _b in H.calls] == ["PUT", "PUT", "POST"] + ["PUT"] * 5
    assert all(e == "udfValue" for _m, e, _b in H.calls)
    sent = {(b[0]["UDFTypeObjectId"], b[0]["ForeignObjectId"]): (m, b[0]) for m, _e, b in H.calls}
    # POST carries the project; a PUT carries the two ids and the one value field that changed
    assert sent[(501, 103)] == ("POST", {"UDFTypeObjectId": 501, "ForeignObjectId": 103, "Text": "New area",
                                         "ProjectObjectId": 2})
    assert sent[(501, 102)] == ("PUT", {"UDFTypeObjectId": 501, "ForeignObjectId": 102, "Text": "South yard"})
    assert sent[(507, 102)] == ("PUT", {"UDFTypeObjectId": 507, "ForeignObjectId": 102, "Indicator": "Yellow"})
    assert sent[(502, 103)] == ("PUT", {"UDFTypeObjectId": 502, "ForeignObjectId": 103, "Double": 3.25})
    assert sent[(503, 102)] == ("PUT", {"UDFTypeObjectId": 503, "ForeignObjectId": 102, "Integer": 7})
    assert sent[(504, 103)] == ("PUT", {"UDFTypeObjectId": 504, "ForeignObjectId": 103, "Cost": 1500.5})
    assert sent[(505, 102)] == ("PUT", {"UDFTypeObjectId": 505, "ForeignObjectId": 102,
                                        "StartDate": "2026-03-05T09:30:00"})
    assert sent[(506, 103)] == ("PUT", {"UDFTypeObjectId": 506, "ForeignObjectId": 103,
                                        "FinishDate": "2026-04-10T00:00:00"})
    live = H.live["udfValue"]
    assert live["501:103"]["Text"] == "New area" and live["507:102"]["Indicator"] == "Yellow"
    assert live["502:103"]["Double"] == "3.25" and live["505:102"]["StartDate"] == "2026-03-05T09:30:00"
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_value_udf_clear_deletes_the_value_on_the_server(push_env):
    p6, H = push_env
    seed_values(p6, H)
    set_server(p6, write_scope="extended")
    res = p6.apply("p6_update_udfs", project="DEMO-A", items=[{"task_code": "A1010", "udf": "Area", "clear": True},
                                                             {"task_code": "A1010", "udf": "Flag", "clear": True}])
    assert res["applied"], res
    st = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert st["by_table"] == {"UDFVALUE": {"delete": 2}}
    dry, out = push(p6)
    assert not dry.get("would_refuse") and dry["calls"] == 2 and dry["risk"] == {"low": 2, "medium": 0, "high": 0}
    assert dry["would_do"] == ["1. DELETE UDF Area of activity A1010 (DEMO-A)",
                               "2. DELETE UDF Flag of activity A1010 (DEMO-A)"]
    assert out["applied"] and len(out["sent"]) == 2
    assert [(m, e) for m, e, _b in H.calls] == [("DELETE", "udfValue"), ("DELETE", "udfValue")]
    assert H.calls[0][2] == [{"UDFTypeObjectId": 501, "ForeignObjectId": 102}]
    assert H.calls[1][2] == [{"UDFTypeObjectId": 507, "ForeignObjectId": 102}]
    assert "501:102" not in H.live["udfValue"] and "507:102" not in H.live["udfValue"]
    assert "502:103" in H.live["udfValue"]  # the other values stay
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_value_activity_code_push_assign_replace_and_clear(push_env):
    p6, H = push_env
    seed_values(p6, H)
    set_server(p6, write_scope="extended")
    res = p6.apply("p6_update_activity_codes", project="DEMO-A", items=[
        {"task_code": "A1020", "code_type": "Discipline", "code_value": "MEC"},
        {"task_code": "A1010", "code_type": "Discipline", "code_value": "ELE"}])
    assert res["applied"], res
    st = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert st["by_table"] == {"TASKACTV": {"update": 2}}
    ch = {c["id"]: c for c in st["changes"]}
    assert ch["TASKACTV:103:205"]["labels"] == {"task_code": "A1020", "code_type": "Discipline"}
    assert ch["TASKACTV:103:205"]["fields"] == {"actv_code_id": {"pulled": None, "local": 3175}}
    assert ch["TASKACTV:102:205"]["fields"] == {"actv_code_id": {"pulled": 3174, "local": 3176}}
    dry, out = push(p6)
    assert not dry.get("would_refuse"), dry
    assert dry["calls"] == 2 and dry["risk"] == {"low": 2, "medium": 0, "high": 0}
    assert dry["reschedule_needed"] is False and dry["confirmation_text_required"] == "PUSH TO srv"
    assert dry["would_do"] == ["1. POST activity code Discipline of activity A1020 (DEMO-A)",
                               "2. PUT activity code Discipline of activity A1010 (DEMO-A)"]
    assert out["applied"] and len(out["sent"]) == 2 and out["new_ids"] == {}
    assert H.calls[0] == ("POST", "activityCodeAssignment",
                          [{"ActivityObjectId": 103, "ActivityCodeObjectId": 3175}])
    assert H.calls[1] == ("PUT", "activityCodeAssignment",
                          [{"ActivityObjectId": 102, "ActivityCodeObjectId": 3176,
                            "ActivityCodeTypeObjectId": 205}])
    assert H.live["activityCodeAssignment"]["103:205"]["ActivityCodeObjectId"] == "3175"
    assert H.live["activityCodeAssignment"]["102:205"]["ActivityCodeObjectId"] == "3176"
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    # clearing a code value: DELETE with the activity and the code type in the body
    H.calls.clear()
    assert p6.apply("p6_update_activity_codes", project="DEMO-A", items=[
        {"task_code": "A1010", "code_type": "Discipline", "clear": True}])["applied"]
    dry, out = push(p6)
    assert dry["would_do"] == ["1. DELETE activity code Discipline of activity A1010 (DEMO-A)"] and out["applied"]
    assert H.calls == [("DELETE", "activityCodeAssignment",
                        [{"ActivityObjectId": 102, "ActivityCodeTypeObjectId": 205}])]
    assert "102:205" not in H.live["activityCodeAssignment"] and "103:205" in H.live["activityCodeAssignment"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_value_conflicts_refuse_the_whole_push(push_env):
    p6, H = push_env
    seed_values(p6, H)
    set_server(p6, write_scope="extended")
    assert p6.apply("p6_update_udfs", project="DEMO-A", items=[
        {"task_code": "A1010", "udf": "Area", "value": "South yard"}])["applied"]
    assert p6.apply("p6_update_activity_codes", project="DEMO-A", items=[
        {"task_code": "A1010", "code_type": "Discipline", "code_value": "ELE"}])["applied"]
    H.live["udfValue"]["501:102"]["Text"] = "Changed in P6"  # someone edited the same value since the pull
    H.live["activityCodeAssignment"]["102:205"]["ActivityCodeObjectId"] = "3175"
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and "confirmation_token" not in dry and dry["calls"] == 0
    assert [c["what"] for c in dry["conflicts"]] == ["UDF Area of activity A1010",
                                                     "activity code Discipline of activity A1010"]
    assert "Text: pulled 'North yard', now 'Changed in P6' on the server" in dry["conflicts"][0]["why"]
    assert "code: pulled 'CIV', now 'MEC' on the server" in dry["conflicts"][1]["why"]
    assert not [c for c in H.calls if c[0] in ("PUT", "POST", "DELETE")]
    # the server already holds the local values: both count as done, nothing is sent
    H.live["udfValue"]["501:102"]["Text"] = "South yard"
    H.live["activityCodeAssignment"]["102:205"]["ActivityCodeObjectId"] = "3176"
    dry, out = push(p6)
    assert dry["calls"] == 0 and len(dry["already_done"]) == 2 and out["applied"]
    assert not [c for c in H.calls if c[0] in ("PUT", "POST", "DELETE")]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_value_discard_puts_the_working_copy_back(push_env):
    p6, H = push_env
    seed_values(p6, H)
    set_server(p6, write_scope="extended")
    wc = store.store_path("srv")
    q_udf = "SELECT udf_type_id, fk_id, udf_text, udf_number, udf_date FROM UDFVALUE ORDER BY udf_type_id, fk_id"
    q_code = "SELECT task_id, actv_code_type_id, actv_code_id FROM TASKACTV ORDER BY task_id, actv_code_type_id"
    udf_before, code_before = rows(wc, q_udf), rows(wc, q_code)
    assert p6.apply("p6_update_udfs", project="DEMO-A", items=[
        {"task_code": "A1010", "udf": "Area", "value": "South yard"},        # change a pulled value
        {"task_code": "A1020", "udf": "Area", "value": "New area"},          # a value the pull did not have
        {"task_code": "A1010", "udf": "Crew", "clear": True},                # clear a pulled value
        {"task_code": "A1020", "udf": "Flag", "value": "UDF_G4"}])["applied"]  # new value on an indicator UDF
    assert p6.apply("p6_update_activity_codes", project="DEMO-A", items=[
        {"task_code": "A1010", "code_type": "Discipline", "code_value": "ELE"},      # replace a pulled code
        {"task_code": "A1020", "code_type": "Discipline", "code_value": "MEC"}])["applied"]  # a new code
    ids = [c["id"] for c in p6.call("p6_eppm_status", check_server=False)["pending"]["changes"]]
    assert sorted(ids) == ["TASKACTV:102:205", "TASKACTV:103:205", "UDFVALUE:501:102", "UDFVALUE:501:103",
                           "UDFVALUE:503:102", "UDFVALUE:507:103"], ids
    dry = p6.call("p6_eppm_discard", changes=ids)
    assert dry["dry_run"] and "UDF Area of activity A1010: back to its pulled value" in " ".join(dry["would_do"])
    assert "activity code Discipline of activity A1010: back to its pulled code" in " ".join(dry["would_do"])
    res = p6.apply("p6_eppm_discard", changes=ids)
    assert res["applied"], res
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert rows(wc, q_udf) == udf_before and rows(wc, q_code) == code_before
    assert not [c for c in H.calls if c[0] in ("PUT", "POST", "DELETE")]  # the server was not touched


def test_value_push_needs_the_extended_write_scope(push_env):
    p6, H = push_env
    seed_values(p6, H)
    # the fixture's server is on the default scope (plan): the edit tools refuse before anything is written
    with pytest.raises(ValueError, match="needs the extended write scope"):
        p6.call("p6_update_udfs", project="DEMO-A", items=[{"task_code": "A1010", "udf": "Area", "value": "X"}])
    with pytest.raises(ValueError, match="needs the extended write scope"):
        p6.call("p6_update_activity_codes", project="DEMO-A", items=[
            {"task_code": "A1010", "code_type": "Discipline", "code_value": "ELE"}])
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    set_server(p6, write_scope="extended")
    assert p6.apply("p6_update_udfs", project="DEMO-A", items=[
        {"task_code": "A1010", "udf": "Area", "value": "South yard"}])["applied"]
    # a scope lowered after the edits still holds at the push
    set_server(p6, write_scope="plan")
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and "confirmation_token" not in dry and dry["calls"] == 1
    assert dry["write_safety"]["needed_scope"] == "extended" and dry["write_safety"]["write_scope"] == "plan"
    assert any("extended write scope" in str(r) and "UDF Area of activity A1010" in str(r)
               for r in dry["refuse_reasons"])
    assert not H.calls
    set_server(p6, write_scope="extended")
    dry, out = push(p6)
    assert not dry.get("would_refuse") and out["applied"] and [c[0] for c in H.calls] == ["PUT"]


def test_value_push_refuses_what_the_server_cannot_take(push_env):
    p6, H = push_env
    seed_values(p6, H)
    set_server(p6, write_scope="extended")
    # a code UDF (FT_CODE) cannot be set through the REST API; UDF_G0 has no indicator colour on the server
    assert p6.apply("p6_update_udfs", project="DEMO-A", items=[
        {"task_code": "A1010", "udf": "Discipline code", "value": "A"},
        {"task_code": "A1010", "udf": "Flag", "value": "UDF_G0"}])["applied"]
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and dry["calls"] == 0 and "confirmation_token" not in dry
    assert [c["what"] for c in dry["conflicts"]] == ["UDF Discipline code of activity A1010",
                                                     "UDF Flag of activity A1010"]
    assert "code UDF values (FT_CODE) are not supported" in dry["conflicts"][0]["why"]
    assert "UDF_G0" in dry["conflicts"][1]["why"] and "UDF_G4 (Blue)" in dry["conflicts"][1]["why"]
    assert not H.calls
    # discarding them clears the pending changes; the server was never touched
    res = p6.apply("p6_eppm_discard", changes=["all"])
    assert res["applied"] and p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert not H.calls


def test_value_push_on_an_activity_added_in_the_same_push(push_env):
    p6, H = push_env
    seed_values(p6, H)
    set_server(p6, write_scope="extended")
    assert p6.apply("p6_add_activities", project="DEMO-A", items=[
        {"task_code": "N200", "task_name": "Added with values", "wbs": "ENG", "original_days": 5}])["applied"]
    assert p6.apply("p6_update_udfs", project="DEMO-A", items=[
        {"task_code": "N200", "udf": "Area", "value": "New yard"}])["applied"]
    assert p6.apply("p6_update_activity_codes", project="DEMO-A", items=[
        {"task_code": "N200", "code_type": "Discipline", "code_value": "CIV"}])["applied"]
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"TASK": {"create": 1}, "TASKACTV": {"update": 1}, "UDFVALUE": {"update": 1}}
    dry, out = push(p6)
    assert not dry.get("would_refuse"), dry
    assert [x.split(" ")[1] for x in dry["would_do"]] == ["POST", "POST", "POST"]
    assert out["applied"] and len(out["sent"]) == 3
    assert [(m, e) for m, e, _b in H.calls] == [("POST", "activity"), ("POST", "udfValue"),
                                                ("POST", "activityCodeAssignment")]
    srv_tid = out["new_ids"][next(k for k in out["new_ids"] if k.startswith("TASK:"))]
    assert H.calls[1][2][0]["ForeignObjectId"] == srv_tid  # the activity's server ObjectId, not its local id
    assert H.calls[1][2][0]["Text"] == "New yard" and H.calls[1][2][0]["ProjectObjectId"] == 2
    assert H.calls[2][2][0] == {"ActivityObjectId": srv_tid, "ActivityCodeObjectId": 3174}
    assert H.live["udfValue"][f"501:{srv_tid}"]["Text"] == "New yard"
    assert H.live["activityCodeAssignment"][f"{srv_tid}:205"]["ActivityCodeObjectId"] == "3174"
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


# --- schedule options and out-of-sequence fixes (docs/EPPM_PLAN.md section 19) -------------------------------------

def sched_prop(wc) -> str:
    """The working copy's PROJPROP 'scheduling' text of project 2."""
    (v,) = rows(wc, "SELECT prop_value FROM PROJPROP WHERE proj_id = 2 AND prop_name = 'scheduling'")[0]
    return v.decode("utf-8", "ignore") if isinstance(v, (bytes, bytearray)) else str(v)


def test_sched_push_sets_the_options_the_rest_api_takes(push_env):
    p6, H = push_env
    set_server(p6, write_scope="extended")
    res = p6.apply("p6_set_schedule_options", project="DEMO-A", options={
        "sched_open_critical_flag": "Y", "sched_float_type": "FT_SS", "sched_retained_logic": "N",
        "sched_progress_override": "Y", "level_over_alloc_pct": 30, "max_multiple_longest_path": 5,
        "sched_calendar_on_relationship_lag": "rcal_24Hour", "sched_outer_depend_type": "SD_None"})
    assert res["applied"], res
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"PROJPROP": {"update": 1}}
    ch = pend["changes"][0]
    assert ch["id"] == "PROJPROP:2:scheduling" and ch["project"] == "DEMO-A"
    assert ch["fields"]["sched_float_type"] == {"pulled": "FT_FF", "local": "FT_SS"}
    assert ch["fields"]["sched_retained_logic"] == {"pulled": "Y", "local": "N"}
    dry, out = push(p6)
    assert not dry.get("would_refuse"), dry
    assert dry["calls"] == 1 and dry["risk"] == {"low": 0, "medium": 1, "high": 0} and dry["reschedule_needed"]
    assert dry["write_safety"]["needed_scope"] == "extended"
    assert dry["confirmation_text_required"] == "PUSH TO srv"
    assert len(dry["would_do"]) == 1, dry["would_do"]
    head, _, tail = dry["would_do"][0].partition(": ")
    assert head == "1. PUT schedule options of project DEMO-A (DEMO-A)", dry["would_do"]
    assert set(tail.split(", ")) == {
        "MakeOpenEndedActivitiesCritical = True",
        "ComputeTotalFloatType = 'Start Float = Late Start - Early Start'",
        "OutOfSequenceScheduleType = 'Progress Override'", "MaximumMultipleFloatPaths = 5",
        "OverAllocationPercentage = 30.0", "RelationshipLagCalendar = '24 Hour Calendar'",
        "IgnoreOtherProjectRelationships = True"}, tail
    (method, entity, body) = H.calls[0]
    assert (method, entity) == ("PUT", "scheduleOptions")
    assert body == [{"ProjectObjectId": 2, "UserObjectId": 25,
                     "MakeOpenEndedActivitiesCritical": True,
                     "ComputeTotalFloatType": "Start Float = Late Start - Early Start",
                     "OutOfSequenceScheduleType": "Progress Override", "MaximumMultipleFloatPaths": 5,
                     "OverAllocationPercentage": 30.0, "RelationshipLagCalendar": "24 Hour Calendar",
                     "IgnoreOtherProjectRelationships": True}], body
    assert out["applied"] and out["sent"] == ["schedule options of project DEMO-A"]
    assert H.sched["OutOfSequenceScheduleType"] == "Progress Override"
    assert H.sched["ComputeTotalFloatType"] == "Start Float = Late Start - Early Start"
    assert H.sched["MakeOpenEndedActivitiesCritical"] == "true" and H.sched["OverAllocationPercentage"] == "30.0"
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_sched_push_key_activity_and_out_of_sequence_pair(push_env):
    p6, H = push_env
    set_server(p6, write_scope="extended")
    wc = store.store_path("srv")
    tid = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))["A1020"]
    assert p6.apply("p6_set_schedule_options", project="DEMO-A", key_activity="A1020",
                    options={"enable_multiple_longest_path_calc": "Y"})["applied"]
    ch = p6.call("p6_eppm_status", check_server=False)["pending"]["changes"][0]
    assert ch["fields"]["key_activity_for_multiple_longest_paths"] == {"pulled": "(none)", "local": "A1020"}
    dry, out = push(p6)
    assert not dry.get("would_refuse"), dry
    body = H.calls[0][2][0]
    assert body["MultipleFloatPathsEndingActivityObjectId"] == tid and body["MultipleFloatPathsEnabled"] is True
    assert H.sched["MultipleFloatPathsEndingActivityObjectId"] == str(tid)
    # clearing the key activity sends 0 (the server refuses a JSON null); retained logic N with progress override
    # N (it already is N) is (N, N): Actual Dates
    assert p6.apply("p6_set_schedule_options", project="DEMO-A", key_activity="none",
                    options={"sched_retained_logic": "N"})["applied"]
    dry, out = push(p6)
    assert not dry.get("would_refuse"), dry
    body = H.calls[1][2][0]
    assert body == {"ProjectObjectId": 2, "UserObjectId": 25, "MultipleFloatPathsEndingActivityObjectId": 0,
                    "OutOfSequenceScheduleType": "Actual Dates"}, body
    assert H.sched["MultipleFloatPathsEndingActivityObjectId"] is None
    assert H.sched["OutOfSequenceScheduleType"] == "Actual Dates"
    # retained logic and progress override both Y has no OutOfSequenceScheduleType text: refused
    assert p6.apply("p6_set_schedule_options", project="DEMO-A", options={"sched_retained_logic": "Y"})["applied"]
    dry, _out = push(p6)
    assert dry["calls"] == 1 and H.calls[-1][2][0]["OutOfSequenceScheduleType"] == "Retained Logic"  # (Y, N) is fine
    assert p6.apply("p6_set_schedule_options", project="DEMO-A", options={"sched_progress_override": "Y"})["applied"]
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and dry["calls"] == 0 and "confirmation_token" not in dry
    assert "retained logic 'Y' with progress override 'Y'" in dry["conflicts"][0]["why"]
    assert len(H.calls) == 3  # the refused dry run sent nothing


def test_sched_push_conflict_already_done_and_discard(push_env):
    p6, H = push_env
    set_server(p6, write_scope="extended")
    wc = store.store_path("srv")
    assert p6.apply("p6_set_schedule_options", project="DEMO-A",
                    options={"max_multiple_longest_path": 5, "level_within_float_flag": "Y"})["applied"]
    H.sched["MaximumMultipleFloatPaths"] = "7"  # changed in P6 EPPM since the pull
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and dry["calls"] == 0 and "confirmation_token" not in dry
    (c,) = dry["conflicts"]
    assert c["what"] == "schedule options of project DEMO-A" and c["id"] == "PROJPROP:2:scheduling"
    assert c["why"] == ("changed on the server since the pull: MaximumMultipleFloatPaths: pulled 10, now 7 on the "
                        "server"), c
    assert not H.calls
    # the server already holds the local values: nothing to send
    H.sched["MaximumMultipleFloatPaths"] = "5"
    H.sched["LevelWithinFloat"] = "true"
    dry, out = push(p6)
    assert dry["calls"] == 0 and len(dry["already_done"]) == 1 and out["applied"] and not H.calls
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    # discard: PROJPROP 'scheduling' takes the pulled values back (options, pair and key activity)
    assert p6.apply("p6_set_schedule_options", project="DEMO-A", key_activity="A1020", options={
        "sched_float_type": "FT_SS", "sched_retained_logic": "N", "sched_progress_override": "Y",
        "level_over_alloc_pct": 40})["applied"]
    assert "FT_SS" in sched_prop(wc) and "A1020" not in sched_prop(wc)
    res = p6.apply("p6_eppm_discard", changes=["PROJPROP:2:scheduling"])
    assert res["applied"] and p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    text = sched_prop(wc)
    assert "FT_FF" in text and "FT_SS" not in text and "-99" in text and "|25.0|" in text, text
    assert not H.calls  # a discard never touches the server


def test_sched_push_refuses_what_the_rest_api_has_not_and_needs_extended(push_env):
    p6, H = push_env
    # the default scope (plan) refuses the edit tool before anything is written
    with pytest.raises(ValueError, match="needs the extended write scope"):
        p6.call("p6_set_schedule_options", project="DEMO-A", options={"sched_float_type": "FT_SS"})
    set_server(p6, write_scope="extended")
    # the Check Schedule thresholds are local only: not a pending change, no REST field
    assert p6.apply("p6_set_schedule_options", project="DEMO-A", check_options={"logic_target": 8})["applied"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    # options without a scheduleOptions field this push sends: refused, nothing sent
    assert p6.apply("p6_set_schedule_options", project="DEMO-A", options={
        "limit_multiple_longest_path_calc": "N", "sched_float_type": "FT_SS"})["applied"]
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and dry["calls"] == 0 and "confirmation_token" not in dry, dry
    assert dry["conflicts"] == [{"what": "schedule options of project DEMO-A", "id": "PROJPROP:2:scheduling",
                                 "why": "schedule option(s) limit_multiple_longest_path_calc cannot be sent to P6 "
                                        "EPPM (not among the scheduleOptions fields this push sends): discard the "
                                        "change, or set them in P6 EPPM"}], dry["conflicts"]
    assert not H.calls
    assert p6.apply("p6_eppm_discard", changes=["all"])["applied"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    # the scope lowered after the edits still holds at the push: one schedulable option edited under extended
    assert p6.apply("p6_set_schedule_options", project="DEMO-A", options={"sched_float_type": "FT_SS"})["applied"]
    set_server(p6, write_scope="plan")
    dry = p6.call("p6_eppm_push")
    assert dry["would_refuse"] and dry["calls"] == 1 and dry["write_safety"]["needed_scope"] == "extended", dry
    assert any("extended write scope" in str(r) and "schedule options of project DEMO-A" in str(r)
               for r in dry["refuse_reasons"]), dry["refuse_reasons"]
    assert not H.calls
    set_server(p6, write_scope="extended")
    assert p6.apply("p6_eppm_discard", changes=["all"])["applied"]
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    assert not H.calls


def test_fix_out_of_sequence_pushes_the_relationship_edit(push_env):
    p6, H = push_env
    # the default scope (plan) refuses the fix before anything is written
    with pytest.raises(ValueError, match="needs the extended write scope"):
        p6.call("p6_fix_out_of_sequence", project="DEMO-A", fix="change_type")
    set_server(p6, write_scope="extended")
    con = sqlite3.connect(store.store_path("srv"))
    con.execute("UPDATE TASK SET status_code = 'TK_Active', act_start_date = '2026-02-23 08:00:00' "
                "WHERE task_id = 103")  # the synthetic out-of-sequence case (tests/test_out_of_sequence.py)
    con.commit()
    con.close()
    assert p6.call("p6_out_of_sequence", project="DEMO-A")["total"] == 1
    res = p6.apply("p6_fix_out_of_sequence", project="DEMO-A", fixes=[{"task_pred_id": 202, "fix": "change_type"}])
    assert res["applied"], res
    pend = p6.call("p6_eppm_status", check_server=False)["pending"]
    assert pend["by_table"] == {"TASKPRED": {"update": 1}}
    dry, out = push(p6)
    assert not dry.get("would_refuse"), dry
    assert dry["write_safety"]["needed_scope"] == "extended" and dry["calls"] == 1
    assert [(m, e) for m, e, _b in H.calls] == [("PUT", "relationship")]
    assert H.calls[0][2] == [{"ObjectId": 202, "Type": "Start to Start", "Lag": 120.0}], H.calls[0][2]
    assert out["applied"] and p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0


def test_sched_push_key_activity_survives_a_new_pull(push_env):
    # P6 EPPM 25.12 keeps MultipleFloatPathsEndingActivityShortName empty after a PUT of the ObjectId (measured):
    # a new pull reads the key activity back from the ObjectId (docs/EPPM_PLAN.md section 19)
    p6, H = push_env
    set_server(p6, write_scope="extended")
    wc = store.store_path("srv")
    tid = dict(rows(wc, "SELECT task_code, task_id FROM TASK WHERE proj_id = 2"))["A1020"]
    assert p6.apply("p6_set_schedule_options", project="DEMO-A", key_activity="A1020")["applied"]
    dry, out = push(p6)
    assert out["applied"] and H.sched["MultipleFloatPathsEndingActivityObjectId"] == str(tid)
    assert not H.sched.get("MultipleFloatPathsEndingActivityShortName")
    p6.call("p6_eppm_pull", projects=["DEMO-A"])
    assert p6.call("p6_eppm_status", check_server=False)["pending"]["count"] == 0
    opts = {o["option"]: o["db"] for o in p6.call("p6_schedule_options", project="DEMO-A")["options"]}
    assert opts["key_activity_for_multiple_longest_paths"] == "A1020"
    # the server's key activity cleared in P6 EPPM: a pull stores none again
    H.sched["MultipleFloatPathsEndingActivityObjectId"] = None
    p6.call("p6_eppm_pull", projects=["DEMO-A"])
    opts = {o["option"]: o["db"] for o in p6.call("p6_schedule_options", project="DEMO-A")["options"]}
    assert opts["key_activity_for_multiple_longest_paths"] == "(none)"
