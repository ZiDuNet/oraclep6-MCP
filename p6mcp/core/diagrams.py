"""Diagram renderers: Mermaid Gantt, Graphviz DOT and an iCalendar milestone feed.

The renderers read the schedule directly from a read-only P6 connection.  They
do not run F9 and do not claim to reproduce P6's calendar arithmetic exactly:
they present the dates P6 stored for the project, with critical/status styling
and explicit truncation.  Output is escaped for the target syntax, and all-day
milestones are the only entries used for the RFC 5545 calendar feed.
"""

from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime, timedelta
from typing import Any, Optional, Sequence

from p6mcp.core.db import _alive, _cols, _connect, _db_dt, _project_id
from p6mcp.messages import _t


DIAGRAM_FORMATS = ("mermaid_gantt", "graphviz_dot", "icalendar")
EXTENSIONS = {"mermaid_gantt": ".mmd", "graphviz_dot": ".dot", "icalendar": ".ics"}
MAX_TEXT = 200_000
MAX_GANTT_ROWS = 300
MAX_DOT_NODES = 500
MAX_ICS_EVENTS = 500


def _ident(code: str) -> str:
    return "n_" + re.sub(r"[^A-Za-z0-9_]", "_", code)


def _esc_mermaid(text: str) -> str:
    return (str(text or "").replace("<", "-").replace(">", "-").replace(":", " -")
            .replace("\r\n", " ").replace("\n", " ").replace("\r", " "))


def _esc_dot(text: str) -> str:
    return (str(text or "").replace("\\", "\\\\").replace('"', '\\"')
            .replace("\r\n", " ").replace("\n", " ").replace("\r", " "))


def _esc_ics(text: str) -> str:
    return (str(text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n"))


def _load(con, project: str, activity_ids: Optional[Sequence[str]], include_completed: bool) -> dict[str, Any]:
    pid = _project_id(con, project)
    where = "t.proj_id = ?" + _alive(con, "TASK", "t")
    args: list[Any] = [pid]
    if include_completed is False:
        where += " AND COALESCE(t.status_code, 'TK_NotStart') <> 'TK_Complete'"
    if activity_ids:
        codes = list(dict.fromkeys(str(c).strip() for c in activity_ids if str(c).strip()))
        if codes:
            where += " AND t.task_code IN (" + ", ".join("?" * len(codes)) + ")"
            args.extend(codes)
    order = "COALESCE(t.act_start_date, t.early_start_date, t.target_start_date), t.task_code, t.task_id"
    rows = []
    for r in con.execute(f"SELECT t.* FROM TASK t WHERE {where} ORDER BY {order}", args):
        d = {k.lower(): r[k] for k in r.keys()}
        if "wbs_id" in d and d["wbs_id"] is not None:
            for name in ("wbs_short_name", "wbs_name", "proj_node_flag"):
                d[name] = None
        rows.append(d)
    # Build a WBS map only when needed for groups.
    wbs: dict[Any, dict[str, Any]] = {}
    if _has(con, "PROJWBS", "wbs_id"):
        for r in con.execute("SELECT * FROM PROJWBS WHERE proj_id = ?" + _alive(con, "PROJWBS"), (pid,)):
            w = {k.lower(): r[k] for k in r.keys()}
            wbs[w.get("wbs_id")] = w
    # Attach WBS segments to activities.
    wbs_cols = _cols(con, "PROJWBS")
    for row in rows:
        if row.get("wbs_id") is None or not wbs_cols:
            continue
        node = wbs.get(row["wbs_id"])
        parts: list[str] = []
        cur = node
        seen: set[Any] = set()
        while cur is not None:
            node_id = cur.get("wbs_id")
            if node_id in seen:
                break
            seen.add(node_id)
            code = cur.get("wbs_short_name")
            if code:
                parts.insert(0, str(code))
            cur = wbs.get(cur.get("parent_wbs_id")) if "parent_wbs_id" in wbs_cols and cur.get("parent_wbs_id") else None
        row["wbs_path"] = ".".join(parts) or (node or {}).get("wbs_name") or "(no WBS)"
        if node and str(node.get("proj_node_flag") or "").upper() == "Y":
            row["wbs_path"] = node.get("wbs_short_name") or "Project"
    project_row = con.execute("SELECT * FROM PROJECT WHERE proj_id = ?", (pid,)).fetchone()
    name = project_row["proj_short_name"] if project_row is not None else project
    links: list[dict[str, Any]] = []
    if _table_exists(con, "TASKPRED"):
        for r in con.execute(
                "SELECT task_id, pred_task_id, pred_type, lag_hr_cnt FROM TASKPRED WHERE proj_id = ?"
                + _alive(con, "TASKPRED"), (pid,)):
            links.append({"task_id": r[0], "pred_task_id": r[1], "pred_type": r[2], "lag_hr_cnt": r[3]})
    return {"project": name, "pid": pid, "rows": rows, "links": links, "now": datetime.now()}


def _table_exists(con, table: str) -> bool:
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND lower(name)=lower(?)", (table,)).fetchone() is not None


def _has(con, table: str, *cols: str) -> bool:
    return all(c.lower() in _cols(con, table) for c in cols)


def _dates(row: dict[str, Any]) -> tuple[Optional[datetime], Optional[datetime], bool, bool]:
    start = _db_dt(row.get("act_start_date") or row.get("early_start_date") or row.get("target_start_date"))
    finish = _db_dt(row.get("act_end_date") or row.get("early_end_date") or row.get("target_end_date")
                    or row.get("expect_end_date") or row.get("scd_end_date"))
    type_ = str(row.get("task_type") or "")
    is_milestone = type_ in ("TT_Mile", "TT_FinMile")
    is_summary = type_ == "TT_WBS"
    return start, finish, is_milestone, is_summary


def _prepare(data: dict[str, Any], activity_ids: Optional[Sequence[str]], include_completed: bool,
             max_items: int) -> tuple[list[dict[str, Any]], bool, str]:
    rows = []
    for row in data["rows"]:
        if row.get("task_type") == "TT_WBS":
            continue
        start, finish, is_milestone, _ = _dates(row)
        if not start:
            continue
        if finish is None:
            finish = start
        if is_milestone and finish is None:
            finish = start
        float_hours = _num(row.get("total_float_hr_cnt"))
        status = str(row.get("status_code") or "")
        rows.append({**row, "_start": start, "_finish": finish, "_milestone": is_milestone,
                     "_completed": status == "TK_Complete", "_in_progress": status == "TK_Active",
                     "_critical": bool(float_hours is not None and float_hours <= 0), "_float_hours": float_hours})
    rows.sort(key=lambda x: (x["_start"] or datetime.max, x.get("task_code") or ""))
    truncated = len(rows) > max_items
    return rows[:max_items], truncated, (_t("{n:,} scheduled rows available; the diagram shows {shown:,}.",
                                            n=len(rows), shown=len(rows[:max_items])) if truncated else "")


def _num(value: Any) -> Optional[float]:
    try:
        f = float(value)
        return f if f == f and abs(f) != float("inf") else None
    except (TypeError, ValueError):
        return None


def gantt_mermaid(data: dict[str, Any], activity_ids: Optional[Sequence[str]] = None,
                  include_completed: bool = True, max_items: int = MAX_GANTT_ROWS,
                  group_by_wbs: bool = True) -> tuple[str, bool, list[str]]:
    rows, truncated, warning = _prepare(data, activity_ids, include_completed, max_items)
    lines = ["gantt", f"    title {_esc_mermaid(data['project'])} schedule",
             "    dateFormat YYYY-MM-DD", "    axisFormat %Y-%m"]
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = (row.get("wbs_path") or "Activities") if group_by_wbs else "Activities"
        groups.setdefault(key, []).append(row)
    for section, members in groups.items():
        lines.append(f"    section {_esc_mermaid(section)}")
        for row in members:
            tags = []
            if row["_completed"]:
                tags.append("done")
            elif row["_in_progress"]:
                tags.append("active")
            if not row["_completed"] and row["_critical"]:
                tags.append("crit")
            if row["_milestone"]:
                tags.append("milestone")
            prefix = f"{', '.join(tags)}, " if tags else ""
            start = row["_start"]
            finish = row["_finish"] or start
            end = finish + timedelta(days=1) if finish.date() == start.date() else finish
            lines.append(f"    {_esc_mermaid(row.get('task_code') or '')}: {prefix}{_ident(row.get('task_code') or '')}, "
                         f"{start.date().isoformat()}, {end.date().isoformat()}")
    if truncated:
        lines.append("    %% truncated")
    return "\n".join(lines), truncated, [warning] if warning else []


def network_dot(data: dict[str, Any], activity_ids: Optional[Sequence[str]] = None,
                include_completed: bool = True, max_items: int = MAX_DOT_NODES) -> tuple[str, bool, list[str]]:
    rows, truncated, warning = _prepare(data, activity_ids, include_completed, max_items)
    ids = {str(row.get("task_id")): row for row in rows}
    lines = ["digraph schedule {", "  rankdir=LR;",
             '  node [shape=box, style="rounded,filled", fontname="Helvetica"];']
    for row in rows:
        code = row.get("task_code") or str(row.get("task_id"))
        if row["_milestone"]:
            shape = ", shape=diamond"
        else:
            shape = ""
        if row["_completed"]:
            fill = "#d9d9d9"
        elif row["_critical"]:
            fill = "#ffcccc"
        elif row["_in_progress"]:
            fill = "#cce5ff"
        else:
            fill = "#ffffff"
        label = f"{code}\n{_esc_dot(row.get('task_name') or '')}"
        lines.append(f'  {_ident(code)} [label="{label}", fillcolor="{fill}"{shape}];')
    for link in data.get("links") or ():
        pred = ids.get(str(link.get("pred_task_id")))
        succ = ids.get(str(link.get("task_id")))
        if not pred or not succ:
            continue
        a = _ident(pred.get("task_code") or str(pred.get("task_id")))
        b = _ident(succ.get("task_code") or str(succ.get("task_id")))
        kind = str(link.get("pred_type") or "")
        style = {"PR_FS": "", "PR_SS": ", style=dashed", "PR_FF": ", style=dotted",
                 "PR_SF": ", style=dashed"}.get(kind, "")
        lag = _num(link.get("lag_hr_cnt"))
        attrs = []
        if lag:
            attrs.append(f'label="{lag:g}h"')
        if style:
            attrs.append(style.strip(", "))
        suffix = f" [{', '.join(attrs)}]" if attrs else ""
        lines.append(f"  {a} -> {b}{suffix};")
    lines.append("}")
    return "\n".join(lines), truncated, [warning] if warning else []


def milestones_ics(data: dict[str, Any], max_items: int = MAX_ICS_EVENTS) -> tuple[str, bool, list[str]]:
    rows = []
    for row in data["rows"]:
        start, finish, is_milestone, _ = _dates(row)
        if not is_milestone or not finish:
            continue
        rows.append((row, finish))
    rows.sort(key=lambda x: x[1] or datetime.min)
    truncated = len(rows) > max_items
    rows = rows[:max_items]
    stamp = datetime.now().strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0",
             "PRODID:-//PrimaPilot//P6 milestones//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    for row, when in rows:
        code = row.get("task_code") or str(row.get("task_id"))
        name = row.get("task_name") or ""
        uid = f"{row.get('task_id')}-{code}@prima-p6"
        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{when.date().isoformat().replace('-', '')}",
            f"DTEND;VALUE=DATE:{(when + timedelta(days=1)).date().isoformat().replace('-', '')}",
            f"SUMMARY:{_esc_ics(code + ' ' + name)}",
            f"DESCRIPTION:Project {_esc_ics(data['project'])}; status {_esc_ics(row.get('status_code') or '')}",
            "TRANSP:TRANSPARENT",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n", truncated, ([_t("{n:,} milestones available; the calendar shows {shown:,}.",
                                                              n=len(rows), shown=len(rows))] if truncated else [])


def render(format_name: str, project: str, activity_ids: Optional[Sequence[str]] = None,
           include_completed: bool = True, max_items: int = 100, group_by_wbs: bool = True) -> dict[str, Any]:
    if format_name not in DIAGRAM_FORMATS:
        raise ValueError(_t("Diagram format must be one of {formats}.", formats=list(DIAGRAM_FORMATS)))
    if max_items < 1:
        raise ValueError(_t("max_items must be 1 or more."))
    con = _connect()
    try:
        data = _load(con, project, activity_ids, include_completed)
    finally:
        con.close()
    if format_name == "mermaid_gantt":
        content, truncated, warnings = gantt_mermaid(data, activity_ids, include_completed, max_items, group_by_wbs)
    elif format_name == "graphviz_dot":
        content, truncated, warnings = network_dot(data, activity_ids, include_completed, max_items)
    else:
        content, truncated, warnings = milestones_ics(data, max_items)
    return {"format": format_name, "project": data["project"], "content": content,
            "truncated": truncated, "warnings": warnings}


def export(format_name: str, project: str, path: str, activity_ids: Optional[Sequence[str]] = None,
           include_completed: bool = True, max_items: int = 100, group_by_wbs: bool = True,
           overwrite: bool = False) -> dict[str, Any]:
    result = render(format_name, project, activity_ids, include_completed, max_items, group_by_wbs)
    target = os.path.abspath(path)
    ext = EXTENSIONS[format_name]
    if not target.lower().endswith(ext):
        raise ValueError(_t("Diagram output must end with {ext}: {path!r}", ext=ext, path=target))
    folder = os.path.dirname(target)
    if not os.path.isdir(folder):
        raise ValueError(_t("Folder not found: {folder!r}", folder=folder))
    if os.path.exists(target) and not overwrite:
        raise ValueError(_t("{path} already exists: pass overwrite=True to replace it.", path=target))
    raw = result["content"].encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".diagram-", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    result["path"] = target
    result["bytes"] = len(raw)
    return result
