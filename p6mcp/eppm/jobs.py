"""Scheduling on the P6 EPPM server (docs/EPPM_PLAN.md section 4.4), measured on P6 EPPM 25.12:
POST /job/schedule {ProjectObjectId: [..], NewDataDate?} -> [{"JobId": "1:21", "JobStatus": "Pending"}];
GET /job/readJobStatus?JobId=.. -> {"JobStatus": "Complete"} (5 s for 214 activities);
POST /job/readJobLog [{"JobId": ..}] -> a scheduling log. The Release 25 and 26 OpenAPI schemas declare a
ReadJobLogResponse containing JobLog for readJobStatus too, while the tested deployment returned JobStatus.
Only an explicit, recognized success status is treated as scheduled.
"""

from __future__ import annotations

import re
import time
import urllib.parse
from typing import Callable, Optional

from p6mcp.messages import _t

POLL_S = 3.0          # between two status reads (tests lower it)
TIMEOUT_S = 900       # a schedule job that runs longer is reported, not waited for
SUCCESS = {"complete", "completed", "success", "successful", "done"}
FAILURE = {"failed", "failure", "error", "cancelled", "canceled", "aborted", "abort"}
RUNNING = {"pending", "running", "queued", "progress", "starting", "started", "in progress"}
LOG_MAX = 6000        # characters of the scheduling log returned


class JobError(ValueError):
    """The job could not be started or followed; the message is meant for the user."""


def _status(obj) -> str:
    if isinstance(obj, list) and obj:
        obj = obj[0]
    if isinstance(obj, dict):
        return str(obj.get("JobStatus") or obj.get("Status") or "")
    return str(obj or "")


def _status_kind(status: str) -> str:
    normalized = re.sub(r"[^a-z]+", " ", status.lower()).strip()
    if normalized in SUCCESS:
        return "success"
    if normalized in FAILURE:
        return "failure"
    if normalized in RUNNING:
        return "running"
    return "unknown"


def schedule(sess, project_oids: list[int], new_data_date: Optional[str] = None, timeout_s: float = TIMEOUT_S,
             sleep: Callable[[float], None] = time.sleep) -> dict:
    """Start a schedule job and wait for its end. Returns {job_id, status, seconds, log, finished}."""
    body: dict = {"ProjectObjectId": [int(x) for x in project_oids]}
    if new_data_date:
        body["NewDataDate"] = new_data_date
    started = time.perf_counter()
    res = sess.call("POST", "/job/schedule", body=body, name="schedule job")
    first = res[0] if isinstance(res, list) and res else res
    job = (first or {}).get("JobId") if isinstance(first, dict) else None
    if not job:
        raise JobError(_t("The server did not return a job id for the schedule: {answer!r}", answer=res))
    status = _status(first) or "Unknown"
    state = _status_kind(status)
    while state == "running" and time.perf_counter() - started < timeout_s:
        sleep(POLL_S)
        status = _status(sess.call("GET", "/job/readJobStatus?JobId=" + urllib.parse.quote(str(job)),
                                   name="job status")) or "Unknown"
        state = _status_kind(status)
    finished = state == "success"
    log = ""
    try:
        got = sess.call("POST", "/job/readJobLog", body=[{"JobId": str(job)}], name="job log")
        entry = got[0] if isinstance(got, list) and got else got
        log = str((entry or {}).get("JobLog") or "") if isinstance(entry, dict) else str(entry or "")
    except ValueError as e:
        log = _t("(the scheduling log could not be read: {error})", error=e)
    return {"job_id": str(job), "status": status, "finished": finished,
            "seconds": round(time.perf_counter() - started, 1), "log": log if len(log) <= LOG_MAX else log[:LOG_MAX],
            "log_truncated": len(log) > LOG_MAX}


def log_facts(log: str) -> dict:
    """A few figures from P6's scheduling log text (None when a line is absent)."""
    def num(label: str) -> Optional[int]:
        m = re.search(rf"{label}:\s*(\d+)", log)
        return int(m.group(1)) if m else None

    def text(label: str) -> Optional[str]:
        m = re.search(rf"{label}:\s*([^\r\n]+)", log)
        return m.group(1).strip() if m else None
    return {"activities": num("Number of Activities"), "critical": num("Critical Activities"),
            "data_date": text("Earliest Data Date"), "latest_early_finish": text("Latest Early Finish Date"),
            "loops": None if "invalid relationship loops" not in log else
            not re.search(r"invalid relationship loops\s*\r?\n\s*none", log)}
