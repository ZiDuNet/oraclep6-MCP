"""Read-only P6 catalogs: resources, roles, cost accounts, enterprise data and activity context.

The functions in this module deliberately inspect the live schema before
building SQL.  P6 Professional databases differ between releases, and a
catalog must still work when an optional table or column is absent.  Every
query uses a read-only connection and paginates in SQLite; secrets are removed
from result rows defensively even though P6 catalog tables normally do not
contain credentials.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional, Sequence

from p6mcp.core.constants import HARD_CSTR_SET
from p6mcp.core.db import _alive, _cols, _connect, _dict, _page, _parse_dt, _project_id
from p6mcp.messages import _t


_SECRET = re.compile(r"(?:pass(?:word|wd)?|secret|token|credential|private[_-]?key|api[_-]?key)", re.I)
_MAX_TEXT = 4000


def _table_exists(con, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND lower(name)=lower(?)", (name,)).fetchone() is not None


def _has(con, table: str, *columns: str) -> bool:
    return _table_exists(con, table) and all(c.lower() in _cols(con, table) for c in columns)


def _safe_value(value: Any) -> Any:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str) and len(value) > _MAX_TEXT:
        return value[:_MAX_TEXT] + "..."
    return value


def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
    return {k: _safe_value(v) for k, v in row.items() if not _SECRET.search(k)}


def _empty(subject: str, table: str, offset: int, limit: int, **extra) -> dict[str, Any]:
    out = {"subject": subject, "total": 0, "offset": offset, "returned": 0, "next_offset": None, "rows": [],
           "note": _t("The database has no {table} table for this catalog.", table=table)}
    out.update(extra)
    return out


def _order(con, table: str, alias: str, candidates: Sequence[str], fallback: str = "rowid") -> str:
    for name in candidates:
        if name in _cols(con, table):
            return f"{alias}.{name}"
    return fallback


def _search(con, table: str, alias: str, columns: Sequence[str], search: Optional[str]) -> tuple[str, list[Any]]:
    if not search:
        return "", []
    present = [c for c in columns if c in _cols(con, table)]
    if not present:
        return "", []
    needle = f"%{search.strip()}%"
    clauses = [f"COALESCE(CAST({alias}.{c} AS TEXT), '') LIKE ?" for c in present]
    return " AND (" + " OR ".join(clauses) + ")", [needle] * len(clauses)


def _page_query(con, subject: str, select: str, from_sql: str, where: str, args: Sequence[Any],
                order: str, offset: int, limit: int, extra: Optional[dict[str, Any]] = None,
                row_fn: Optional[Callable[[Any], dict[str, Any]]] = None) -> dict[str, Any]:
    sql = f"SELECT {select} {from_sql} WHERE {where} ORDER BY {order}"
    fn = row_fn or (lambda r: _clean_row(_dict(r)))
    result = _page(con, sql, args, offset, limit, fn)
    result["subject"] = subject
    if extra:
        result.update(extra)
    return result


def _count(con, table: str, where: str = "1=1", args: Sequence[Any] = ()) -> int:
    if not _table_exists(con, table):
        return 0
    return int(con.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", args).fetchone()[0])


def _lookup_join(con, left: str, left_alias: str, left_col: str, right: str, right_alias: str,
                 right_col: str, extra_select: str = "") -> tuple[str, str]:
    if _has(con, left, left_col) and _has(con, right, right_col):
        join = (f" LEFT JOIN {right} {right_alias} ON {right_alias}.{right_col} = {left_alias}.{left_col}"
                + _alive(con, right, right_alias))
        return join, extra_select
    return "", ""


def resource_catalog(subject: str, search: Optional[str] = None, rsrc_type: Optional[str] = None,
                     active_only: bool = False, offset: int = 0, limit: int = 100) -> dict[str, Any]:
    con = _connect()
    if subject == "resources":
        if not _table_exists(con, "RSRC"):
            return _empty(subject, "RSRC", offset, limit)
        join, extra = _lookup_join(con, "RSRC", "r", "role_id", "ROLES", "ro", "role_id",
                                   ", ro.role_short_name AS role_short_name, ro.role_name AS role_name")
        cal_join, cal_extra = _lookup_join(con, "RSRC", "r", "clndr_id", "CALENDAR", "c", "clndr_id",
                                           ", c.clndr_name AS calendar_name")
        where = "1=1" + _alive(con, "RSRC", "r")
        args: list[Any] = []
        if rsrc_type and "rsrc_type" in _cols(con, "RSRC"):
            where += " AND r.rsrc_type = ?"
            args.append(rsrc_type)
        if active_only and "active_flag" in _cols(con, "RSRC"):
            where += " AND COALESCE(r.active_flag, 'Y') <> 'N'"
        extra_search, more = _search(con, "RSRC", "r", ("rsrc_short_name", "rsrc_name", "rsrc_title_name"), search)
        where += extra_search
        args += more
        order = _order(con, "RSRC", "r", ("rsrc_short_name", "rsrc_id"))
        return _page_query(con, subject, "r.*" + extra + cal_extra, "FROM RSRC r" + join + cal_join,
                           where, args, order, offset, limit)
    if subject == "roles":
        if not _table_exists(con, "ROLES"):
            return _empty(subject, "ROLES", offset, limit)
        where = "1=1" + _alive(con, "ROLES", "r")
        extra_search, args = _search(con, "ROLES", "r", ("role_short_name", "role_name"), search)
        where += extra_search
        order = _order(con, "ROLES", "r", ("role_short_name", "role_id"))
        return _page_query(con, subject, "r.*", "FROM ROLES r", where, args, order, offset, limit)
    if subject in ("resource_rates", "role_rates"):
        table, right, right_alias = ("RSRCRATE", "RSRC", "s") if subject == "resource_rates" else ("ROLERATE", "ROLES", "s")
        key, name_cols = ("rsrc_id", ("rsrc_short_name", "rsrc_name")) if subject == "resource_rates" else ("role_id", ("role_short_name", "role_name"))
        if not _table_exists(con, table):
            return _empty(subject, table, offset, limit)
        join, extra = "", ""
        if _has(con, table, key) and _has(con, right, key):
            join = (f" LEFT JOIN {right} {right_alias} ON {right_alias}.{key} = t.{key}"
                    + _alive(con, right, right_alias))
            label = "resource" if subject == "resource_rates" else "role"
            extra = (f", {right_alias}.{name_cols[0]} AS {label}_short_name"
                     f", {right_alias}.{name_cols[1]} AS {label}_name")
        where = "1=1" + _alive(con, table, "t")
        extra_search, args = _search(con, right, right_alias, name_cols, search) if search and join else ("", [])
        if extra_search:
            where += extra_search
        order = _order(con, table, "t", ("start_date", f"{key}", "rowid"))
        return _page_query(con, subject, "t.*" + extra, f"FROM {table} t" + join, where, args, order, offset, limit)
    if subject == "resource_curves":
        table = "RSRCCURVDATA" if _table_exists(con, "RSRCCURVDATA") else "RSRCCURV"
        if not _table_exists(con, table):
            return _empty(subject, table, offset, limit)
        name_cols = [c for c in ("rsrc_curve_name", "curv_name") if c in _cols(con, table)]
        where = "1=1" + _alive(con, table, "t")
        extra_search, args = _search(con, table, "t", name_cols, search)
        where += extra_search
        order = _order(con, table, "t", (name_cols[0] if name_cols else "rowid",))
        return _page_query(con, subject, "t.*", f"FROM {table} t", where, args, order, offset, limit)
    if subject in ("resource_codes", "role_codes"):
        prefix = "RSRC" if subject == "resource_codes" else "ROLE"
        if subject == "resource_codes":
            type_table, val_table, map_table = "RCATTYPE", "RCATVAL", "RSRCRCAT"
        else:
            type_table, val_table, map_table = "ROLECATTYPE", "ROLECATVAL", "ROLERCAT"
        if not _table_exists(con, val_table):
            return _empty(subject, val_table, offset, limit)
        type_id = f"{prefix.lower()}_catg_type_id"
        short, name = f"{prefix.lower()}_catg_short_name", f"{prefix.lower()}_catg_name"
        type_col = f"{prefix.lower()}_catg_type"
        join, extra = "", ""
        if _has(con, val_table, type_id) and _has(con, type_table, type_id):
            join = f" LEFT JOIN {type_table} ty ON ty.{type_id} = v.{type_id}" + _alive(con, type_table, "ty")
            if type_col in _cols(con, type_table):
                extra = f", ty.{type_col} AS code_type"
        where = "1=1" + _alive(con, val_table, "v")
        extra_search, args = _search(con, val_table, "v", (short, name), search)
        where += extra_search
        order = _order(con, val_table, "v", (short, "rowid"))
        code_types = []
        if _table_exists(con, type_table):
            code_types = [_clean_row(_dict(r)) for r in con.execute(
                f"SELECT * FROM {type_table} WHERE 1=1" + _alive(con, type_table))]
        result = _page_query(con, subject, "v.*" + extra, f"FROM {val_table} v" + join, where, args, order,
                             offset, limit, {"code_types": code_types,
                                             "assignments": _count(con, map_table, "1=1" + _alive(con, map_table))})
        return result
    if subject == "role_limits":
        if not _table_exists(con, "ROLELIMIT"):
            return _empty(subject, "ROLELIMIT", offset, limit)
        join, extra = _lookup_join(con, "ROLELIMIT", "t", "role_id", "ROLES", "r", "role_id",
                                   ", r.role_short_name AS role_short_name, r.role_name AS role_name")
        where = "1=1" + _alive(con, "ROLELIMIT", "t")
        extra_search, args = _search(con, "ROLES", "r", ("role_short_name", "role_name"), search) if search and join else ("", [])
        where += extra_search
        order = _order(con, "ROLELIMIT", "t", ("start_date", "role_id", "rowid"))
        return _page_query(con, subject, "t.*" + extra, "FROM ROLELIMIT t" + join, where, args, order, offset, limit)
    if subject == "shifts":
        if not _table_exists(con, "SHIFT"):
            if _table_exists(con, "SHIFTPER"):
                return _page_query(con, subject, "p.*", "FROM SHIFTPER p", "1=1" + _alive(con, "SHIFTPER", "p"),
                                   [], _order(con, "SHIFTPER", "p", ("shift_id", "shift_period_id")), offset, limit)
            return _empty(subject, "SHIFT", offset, limit)
        periods: dict[str, list[dict[str, Any]]] = {}
        if _has(con, "SHIFTPER", "shift_id"):
            for r in con.execute("SELECT * FROM SHIFTPER WHERE 1=1" + _alive(con, "SHIFTPER")):
                d = _clean_row(_dict(r))
                periods.setdefault(str(d.get("shift_id")), []).append(d)
        where = "1=1" + _alive(con, "SHIFT", "s")
        extra_search, args = _search(con, "SHIFT", "s", ("shift_name",), search)
        where += extra_search
        order = _order(con, "SHIFT", "s", ("shift_name", "shift_id"))

        def row(r):
            d = _clean_row(_dict(r))
            d["periods"] = periods.get(str(d.get("shift_id")), [])
            return d
        return _page_query(con, subject, "s.*", "FROM SHIFT s", where, args, order, offset, limit, row_fn=row)
    raise ValueError(_t("Unknown resource catalog subject: {subject}.", subject=subject))


def _project_where(con, alias: str, project: Optional[str]) -> tuple[str, list[Any]]:
    if not project:
        return "", []
    return f" AND {alias}.proj_id = ?", [_project_id(con, project)]


def cost_catalog(subject: str, project: Optional[str] = None, search: Optional[str] = None,
                 offset: int = 0, limit: int = 100) -> dict[str, Any]:
    con = _connect()
    if subject == "cost_accounts":
        if not _table_exists(con, "ACCOUNT"):
            return _empty(subject, "ACCOUNT", offset, limit)
        join, extra = _lookup_join(con, "ACCOUNT", "a", "parent_acct_id", "ACCOUNT", "p", "acct_id",
                                   ", p.acct_short_name AS parent_short_name")
        where = "1=1" + _alive(con, "ACCOUNT", "a")
        extra_search, args = _search(con, "ACCOUNT", "a", ("acct_short_name", "acct_name", "acct_descr"), search)
        where += extra_search
        order = _order(con, "ACCOUNT", "a", ("acct_short_name", "acct_id"))
        return _page_query(con, subject, "a.*" + extra, "FROM ACCOUNT a" + join, where, args, order, offset, limit)
    if subject == "financial_periods":
        if not _table_exists(con, "FINDATES"):
            return _empty(subject, "FINDATES", offset, limit)
        join, extra = _lookup_join(con, "FINDATES", "f", "fintmpl_id", "FINTMPL", "t", "fintmpl_id",
                                   ", t.fintmpl_name AS template_name")
        where = "1=1" + _alive(con, "FINDATES", "f")
        extra_search, args = _search(con, "FINDATES", "f", ("fin_dates_name",), search)
        where += extra_search
        order = _order(con, "FINDATES", "f", ("start_date", "fin_dates_id"))
        return _page_query(con, subject, "f.*" + extra, "FROM FINDATES f" + join, where, args, order, offset, limit)
    if subject in ("task_period_actuals", "assignment_period_actuals"):
        table = "TASKFIN" if subject == "task_period_actuals" else "TRSRCFIN"
        if not _table_exists(con, table):
            return _empty(subject, table, offset, limit)
        joins, extras = "", []
        if _has(con, table, "fin_dates_id") and _has(con, "FINDATES", "fin_dates_id", "fin_dates_name"):
            joins += " LEFT JOIN FINDATES fd ON fd.fin_dates_id = t.fin_dates_id" + _alive(con, "FINDATES", "fd")
            extras.append("fd.fin_dates_name AS financial_period")
        if _has(con, table, "task_id") and _has(con, "TASK", "task_id"):
            joins += " LEFT JOIN TASK tk ON tk.task_id = t.task_id" + _alive(con, "TASK", "tk")
            extras += ["tk.task_code AS task_code", "tk.task_name AS task_name"]
        if _has(con, table, "proj_id") and _has(con, "PROJECT", "proj_id"):
            joins += " LEFT JOIN PROJECT p ON p.proj_id = t.proj_id" + _alive(con, "PROJECT", "p")
            extras.append("p.proj_short_name AS project")
        if subject == "assignment_period_actuals" and _has(con, table, "taskrsrc_id") and _has(con, "TASKRSRC", "taskrsrc_id"):
            joins += " LEFT JOIN TASKRSRC a ON a.taskrsrc_id = t.taskrsrc_id" + _alive(con, "TASKRSRC", "a")
            if _has(con, "TASKRSRC", "rsrc_id") and _has(con, "RSRC", "rsrc_id"):
                joins += " LEFT JOIN RSRC rs ON rs.rsrc_id = a.rsrc_id" + _alive(con, "RSRC", "rs")
                extras += ["rs.rsrc_short_name AS resource_short_name", "rs.rsrc_name AS resource_name"]
        where = "1=1" + _alive(con, table, "t")
        args: list[Any] = []
        if project and _has(con, table, "proj_id"):
            where += " AND t.proj_id = ?"
            args.append(_project_id(con, project))
        elif project and _has(con, "TASK", "proj_id"):
            where += " AND tk.proj_id = ?"
            args.append(_project_id(con, project))
        if search and extras:
            joined = {"fd": "FINDATES", "tk": "TASK", "p": "PROJECT", "a": "TASKRSRC", "rs": "RSRC"}
            clauses = []
            for expr in extras:
                col = expr.split(" AS ")[0]
                alias, _, name = col.partition(".")
                if alias in joined and _table_exists(con, joined[alias]) and name in _cols(con, joined[alias]):
                    clauses.append(f"COALESCE(CAST({col} AS TEXT), '') LIKE ?")
                    args.append(f"%{search.strip()}%")
            if clauses:
                where += " AND (" + " OR ".join(clauses) + ")"
        order = _order(con, table, "t", ("fin_dates_id", "task_id", "rowid"))
        return _page_query(con, subject, "t.*" + (", " + ", ".join(extras) if extras else ""),
                           f"FROM {table} t" + joins, where, args, order, offset, limit)
    if subject == "cost_by_account":
        if not _table_exists(con, "PROJCOST"):
            return _empty(subject, "PROJCOST", offset, limit)
        join, extra = "", ""
        if _has(con, "PROJCOST", "acct_id") and _has(con, "ACCOUNT", "acct_id"):
            join += " LEFT JOIN ACCOUNT a ON a.acct_id = t.acct_id" + _alive(con, "ACCOUNT", "a")
            extra += ", a.acct_short_name AS account_short_name, a.acct_name AS account_name"
        if _has(con, "PROJCOST", "proj_id") and _has(con, "PROJECT", "proj_id"):
            join += " LEFT JOIN PROJECT p ON p.proj_id = t.proj_id" + _alive(con, "PROJECT", "p")
            extra += ", p.proj_short_name AS project"
        where = "1=1" + _alive(con, "PROJCOST", "t")
        args = []
        if project and _has(con, "PROJCOST", "proj_id"):
            where += " AND t.proj_id = ?"
            args.append(_project_id(con, project))
        search_sql, more = _search(con, "PROJCOST", "t", ("cost_name", "vendor_name", "po_number"), search)
        where += search_sql
        args += more
        pcols = _cols(con, "PROJCOST")
        acct = "t.acct_id" if "acct_id" in pcols else "NULL"
        pid = "t.proj_id" if "proj_id" in pcols else "NULL"
        group = f"{acct}, {pid}"
        def total(col):
            return f"ROUND(SUM(COALESCE(t.{col}, 0)), 2)" if col in pcols else "0"
        select = (f"{acct} AS acct_id, {pid} AS proj_id, COUNT(*) AS item_count, "
                  f"{total('target_cost')} AS target_cost, {total('act_cost')} AS act_cost, "
                  f"{total('remain_cost')} AS remain_cost" + extra)
        sql = f"SELECT {select} FROM PROJCOST t{join} WHERE {where} GROUP BY {group} ORDER BY target_cost DESC, acct_id, proj_id"
        result = _page(con, sql, args, offset, limit, lambda r: _clean_row(_dict(r)))
        result["subject"] = subject
        return result
    raise ValueError(_t("Unknown cost catalog subject: {subject}.", subject=subject))


def enterprise_catalog(subject: str, project: Optional[str] = None, search: Optional[str] = None,
                       offset: int = 0, limit: int = 100) -> dict[str, Any]:
    con = _connect()
    if subject == "currencies":
        if not _table_exists(con, "CURRTYPE"):
            return _empty(subject, "CURRTYPE", offset, limit)
        where = "1=1" + _alive(con, "CURRTYPE", "t")
        extra_search, args = _search(con, "CURRTYPE", "t", ("curr_short_name", "curr_symbol"), search)
        where += extra_search
        return _page_query(con, subject, "t.*", "FROM CURRTYPE t", where, args,
                           _order(con, "CURRTYPE", "t", ("curr_short_name", "curr_id")), offset, limit)
    if subject == "units_of_measure":
        if not _table_exists(con, "UMEASURE"):
            return _empty(subject, "UMEASURE", offset, limit)
        where = "1=1" + _alive(con, "UMEASURE", "t")
        extra_search, args = _search(con, "UMEASURE", "t", ("unit_abbrev", "unit_name"), search)
        where += extra_search
        return _page_query(con, subject, "t.*", "FROM UMEASURE t", where, args,
                           _order(con, "UMEASURE", "t", ("unit_name", "unit_id")), offset, limit)
    if subject == "obs":
        if not _table_exists(con, "OBS"):
            return _empty(subject, "OBS", offset, limit)
        join, extra = _lookup_join(con, "OBS", "o", "parent_obs_id", "OBS", "p", "obs_id",
                                   ", p.obs_name AS parent_name")
        where = "1=1" + _alive(con, "OBS", "o")
        extra_search, args = _search(con, "OBS", "o", ("obs_name", "obs_descr"), search)
        where += extra_search
        return _page_query(con, subject, "o.*" + extra, "FROM OBS o" + join, where, args,
                           _order(con, "OBS", "o", ("seq_num", "obs_id")), offset, limit)
    if subject == "shifts":
        return resource_catalog("shifts", search, offset=offset, limit=limit)
    if subject == "project_codes":
        if not _table_exists(con, "PCATVAL"):
            return _empty(subject, "PCATVAL", offset, limit)
        join, extra = "", ""
        if _has(con, "PCATVAL", "proj_catg_type_id") and _has(con, "PCATTYPE", "proj_catg_type_id"):
            join = " LEFT JOIN PCATTYPE ty ON ty.proj_catg_type_id = v.proj_catg_type_id" + _alive(con, "PCATTYPE", "ty")
            if "proj_catg_type" in _cols(con, "PCATTYPE"):
                extra = ", ty.proj_catg_type AS code_type"
        where = "1=1" + _alive(con, "PCATVAL", "v")
        extra_search, args = _search(con, "PCATVAL", "v", ("proj_catg_short_name", "proj_catg_name"), search)
        where += extra_search
        order = _order(con, "PCATVAL", "v", ("proj_catg_short_name", "proj_catg_id"))
        return _page_query(con, subject, "v.*" + extra, "FROM PCATVAL v" + join, where, args, order, offset, limit)
    if subject in ("wbs_budgets", "wbs_notes", "wbs_steps"):
        table = {"wbs_budgets": "WBSBUDG", "wbs_notes": "WBSMEMO", "wbs_steps": "WBSSTEP"}[subject]
        if not _table_exists(con, table):
            return _empty(subject, table, offset, limit)
        joins, extras = "", []
        if _has(con, table, "proj_id") and _has(con, "PROJECT", "proj_id"):
            joins += " LEFT JOIN PROJECT p ON p.proj_id = t.proj_id" + _alive(con, "PROJECT", "p")
            extras.append("p.proj_short_name AS project")
        if _has(con, table, "wbs_id") and _has(con, "PROJWBS", "wbs_id"):
            joins += " LEFT JOIN PROJWBS w ON w.wbs_id = t.wbs_id" + _alive(con, "PROJWBS", "w")
            extras += ["w.wbs_short_name AS wbs_short_name", "w.wbs_name AS wbs_name"]
        if subject == "wbs_notes" and _has(con, table, "memo_type_id") and _has(con, "MEMOTYPE", "memo_type_id"):
            joins += " LEFT JOIN MEMOTYPE m ON m.memo_type_id = t.memo_type_id" + _alive(con, "MEMOTYPE", "m")
            if "memo_type" in _cols(con, "MEMOTYPE"):
                extras.append("m.memo_type AS topic")
        where = "1=1" + _alive(con, table, "t")
        args: list[Any] = []
        if project and _has(con, table, "proj_id"):
            where += " AND t.proj_id = ?"
            args.append(_project_id(con, project))
        search_cols = {"wbs_budgets": (), "wbs_notes": ("wbs_memo",), "wbs_steps": ("step_name",)}[subject]
        if search_cols:
            extra_search, more = _search(con, table, "t", search_cols, search)
            where += extra_search
            args += more
        order = _order(con, table, "t", ("wbs_id", "rowid"))
        return _page_query(con, subject, "t.*" + (", " + ", ".join(extras) if extras else ""),
                           f"FROM {table} t" + joins, where, args, order, offset, limit)
    raise ValueError(_t("Unknown enterprise catalog subject: {subject}.", subject=subject))


def activity_context(subject: str, project: Optional[str] = None, search: Optional[str] = None,
                     offset: int = 0, limit: int = 100) -> dict[str, Any]:
    con = _connect()
    if subject == "documents":
        if not _table_exists(con, "DOCUMENT"):
            return _empty(subject, "DOCUMENT", offset, limit)
        joins, extras = "", []
        if _has(con, "DOCUMENT", "proj_id") and _has(con, "PROJECT", "proj_id"):
            joins += " LEFT JOIN PROJECT p ON p.proj_id = d.proj_id" + _alive(con, "PROJECT", "p")
            extras.append("p.proj_short_name AS project")
        if _has(con, "TASKDOC", "doc_id") and _has(con, "TASKDOC", "task_id") and _has(con, "TASK", "task_id"):
            joins += (" LEFT JOIN TASKDOC td ON td.doc_id = d.doc_id" + _alive(con, "TASKDOC", "td")
                      + " LEFT JOIN TASK tk ON tk.task_id = td.task_id" + _alive(con, "TASK", "tk"))
            extras += ["td.task_id AS linked_task_id", "tk.task_code AS linked_task_code", "tk.task_name AS linked_task_name"]
        where = "1=1" + _alive(con, "DOCUMENT", "d")
        args: list[Any] = []
        if project and _has(con, "DOCUMENT", "proj_id"):
            where += " AND d.proj_id = ?"
            args.append(_project_id(con, project))
        extra_search, more = _search(con, "DOCUMENT", "d", ("doc_name", "doc_short_name", "author_name"), search)
        where += extra_search
        args += more
        select = "d.*" + (", " + ", ".join(extras) if extras else "")
        if "doc_content" in _cols(con, "DOCUMENT"):
            select = select.replace("d.*", "d.*")
        return _page_query(con, subject, select, "FROM DOCUMENT d" + joins, where, args,
                           _order(con, "DOCUMENT", "d", ("doc_name", "doc_id")), offset, limit)
    if subject == "feedback":
        if not _table_exists(con, "TASKFDBK"):
            return _empty(subject, "TASKFDBK", offset, limit)
        joins, extras = "", []
        if _has(con, "TASKFDBK", "task_id") and _has(con, "TASK", "task_id"):
            joins += " LEFT JOIN TASK tk ON tk.task_id = f.task_id" + _alive(con, "TASK", "tk")
            extras += ["tk.task_code AS task_code", "tk.task_name AS task_name"]
        if _has(con, "TASKFDBK", "proj_id") and _has(con, "PROJECT", "proj_id"):
            joins += " LEFT JOIN PROJECT p ON p.proj_id = f.proj_id" + _alive(con, "PROJECT", "p")
            extras.append("p.proj_short_name AS project")
        where = "1=1" + _alive(con, "TASKFDBK", "f")
        args: list[Any] = []
        if project and _has(con, "TASKFDBK", "proj_id"):
            where += " AND f.proj_id = ?"
            args.append(_project_id(con, project))
        extra_search, more = _search(con, "TASKFDBK", "f", ("task_fdbk",), search)
        where += extra_search
        args += more
        return _page_query(con, subject, "f.*" + (", " + ", ".join(extras) if extras else ""),
                           "FROM TASKFDBK f" + joins, where, args,
                           _order(con, "TASKFDBK", "f", ("task_id", "rowid")), offset, limit)
    if subject == "constraints":
        if not _table_exists(con, "TASK"):
            return _empty(subject, "TASK", offset, limit)
        joins, extras = "", []
        if _has(con, "TASK", "proj_id") and _has(con, "PROJECT", "proj_id"):
            joins += " LEFT JOIN PROJECT p ON p.proj_id = t.proj_id" + _alive(con, "PROJECT", "p")
            extras += ["p.proj_short_name AS project", "p.last_recalc_date AS project_data_date"]
        if _has(con, "TASK", "wbs_id") and _has(con, "PROJWBS", "wbs_id"):
            joins += " LEFT JOIN PROJWBS w ON w.wbs_id = t.wbs_id" + _alive(con, "PROJWBS", "w")
            extras += ["w.wbs_short_name AS wbs_short_name", "w.wbs_name AS wbs_name"]
        cols = _cols(con, "TASK")
        where = "1=1" + _alive(con, "TASK", "t")
        if "cstr_type" in cols:
            where += " AND COALESCE(t.cstr_type, '') NOT IN ('', 'CS_ALSO', 'CS_ALAP')"
        args: list[Any] = []
        if project and "proj_id" in cols:
            where += " AND t.proj_id = ?"
            args.append(_project_id(con, project))
        search_cols = tuple(c for c in ("task_code", "task_name") if c in cols)
        extra_search, more = _search(con, "TASK", "t", search_cols, search)
        where += extra_search
        args += more
        order = _order(con, "TASK", "t", ("cstr_date", "task_code", "task_id"))
        result = _page_query(con, subject, "t.*" + (", " + ", ".join(extras) if extras else ""),
                             "FROM TASK t" + joins, where, args, order, offset, limit)
        rows = []
        for row in result["rows"]:
            ctype = row.get("cstr_type")
            cdate = row.get("cstr_date")
            data_date = row.get("project_data_date")
            row["constraint_label"] = _constraint_label(ctype)
            row["hard"] = ctype in HARD_CSTR_SET
            row["soft"] = bool(ctype) and ctype not in HARD_CSTR_SET
            row["secondary_constraint_label"] = _constraint_label(row.get("cstr_type2"))
            stale = False
            if cdate and data_date and row.get("status_code") != "TK_Complete":
                try:
                    stale = _parse_dt(str(cdate), "cstr_date")[0] < _parse_dt(str(data_date), "last_recalc_date")[0]
                except ValueError:
                    stale = False
            row["stale_before_data_date"] = stale
            row["before_data_date"] = stale
            rows.append(row)
        result["rows"] = rows
        return result
    raise ValueError(_t("Unknown activity context subject: {subject}.", subject=subject))


def _constraint_label(code: Optional[str]) -> Optional[str]:
    return {
        "CS_MSO": "Start On", "CS_MSOA": "Start On or After", "CS_MSOB": "Start On or Before",
        "CS_MEO": "Finish On", "CS_MEOA": "Finish On or After", "CS_MEOB": "Finish On or Before",
        "CS_MANDSTART": "Mandatory Start", "CS_MANDFIN": "Mandatory Finish",
        "CS_ALAP": "As Late As Possible",
    }.get(code or "", code)
