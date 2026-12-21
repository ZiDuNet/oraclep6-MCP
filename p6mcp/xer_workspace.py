"""Editable XER workspaces.

This module works on the XER document itself instead of importing it into a P6
SQLite database.  Tables are kept in file order, rows retain their raw XER
strings, and unknown *tables* survive a read/edit/write cycle.  Malformed or
non-table records are counted and reported, then normalised when the document
is written; they are not silently claimed to be byte-for-byte lossless.
Workspaces live in a private folder below the PrimaPilot local data directory.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import tempfile
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable, Optional, Sequence

from p6mcp import config
from p6mcp.core.xer import (
    XER_ALIASES, XER_FK, XER_PK, XER_TABLES, _legacy_xer_text, _xer_decode,
    _xer_encode, _xer_preflight,
)
from p6mcp.messages import _t


WORKSPACE_VERSION = 1
WORKSPACE_RE = re.compile(r"^[a-f0-9]{16}$")
MAX_EDIT_OPERATIONS = 500

# Activity fields an editor may change directly.  Calculated F9 fields stay
# outside this list so a file edited here cannot silently claim stale dates.
ACTIVITY_EDITABLE = {
    "task_name", "task_type", "status_code", "duration_type", "complete_pct_type",
    "target_drtn_hr_cnt", "remain_drtn_hr_cnt", "phys_complete_pct",
    "target_start_date", "target_end_date", "act_start_date", "act_end_date",
    "expect_end_date", "restart_date", "reend_date", "suspend_date", "resume_date",
    "cstr_type", "cstr_date", "cstr_type2", "cstr_date2", "clndr_id", "wbs_id",
}
ASSIGNMENT_EDITABLE = {
    "target_qty", "remain_qty", "act_reg_qty", "act_ot_qty",
    "target_cost", "act_reg_cost", "act_ot_cost", "remain_cost",
    "target_start_date", "target_end_date", "act_start_date", "act_end_date",
    "restart_date", "reend_date",
}
_AUDIT_FIELDS = {
    "create_date", "create_user", "update_date", "update_user",
    "delete_session_id", "delete_date",
}
_DATE_FIELDS = ("_date",)
_BOOL_FIELDS = ("_flag",)
_INT_FIELDS = ("_id", "_num", "_level", "_type_id")
_FLOAT_SUFFIXES = ("_cnt", "_qty", "_cost", "_pct", "_factor", "_rate", "_wt", "_value",
                   "_qty_per_hr", "_per_qty", "_amount")


class XerWorkspaceError(ValueError):
    """A workspace or XER edit cannot be completed."""


@dataclass(slots=True)
class XerTable:
    """One XER table block.  Row values are the original tab-separated strings."""
    name: str
    fields: list[str]
    rows: list[list[str]] = field(default_factory=list)
    source_name: str = ""

    def __post_init__(self) -> None:
        self.name = XER_ALIASES.get(self.name.upper(), self.name.upper())
        self.source_name = self.source_name or self.name
        self.fields = [f.lower() for f in self.fields]

    def index(self, field_name: str) -> int:
        f = field_name.lower()
        try:
            return self.fields.index(f)
        except ValueError:
            raise XerWorkspaceError(_t("{table} has no field {field}.", table=self.name, field=f)) from None

    def has_field(self, field_name: str) -> bool:
        return field_name.lower() in self.fields

    def raw(self, row: Sequence[str], field_name: str) -> str:
        i = self.index(field_name)
        return row[i] if i < len(row) else ""

    def value(self, row: Sequence[str], field_name: str) -> Any:
        return _xer_decode(self.raw(row, field_name))

    def set(self, row: list[str], field_name: str, value: Any) -> None:
        i = self.index(field_name)
        row[i] = _coerce_for_field(field_name, value)

    def decoded_rows(self, fields: Optional[Iterable[str]] = None) -> list[dict[str, Any]]:
        wanted = list(fields) if fields is not None else self.fields
        for name in wanted:
            self.index(name)
        return [
            {name: _xer_decode(row[self.fields.index(name.lower())]) for name in wanted}
            for row in self.rows
        ]


@dataclass(slots=True)
class XerDocument:
    """A complete XER document with write-back formatting details."""
    header: list[str]
    tables: dict[str, XerTable]
    encoding: str = "utf-8"
    line_ending: str = "\r\n"
    ends_with_newline: bool = True
    unknown_records: int = 0
    source_path: str = ""
    field_count_mismatch: dict[str, int] = field(default_factory=dict)
    rows_before_fields: dict[str, int] = field(default_factory=dict)
    duplicate_table_blocks: list[str] = field(default_factory=list)
    has_end_marker: bool = True

    def table(self, name: str) -> XerTable:
        canonical = XER_ALIASES.get(name.upper(), name.upper())
        try:
            return self.tables[canonical]
        except KeyError:
            raise XerWorkspaceError(_t("XER has no table {table}.", table=canonical)) from None

    def has_table(self, name: str) -> bool:
        canonical = XER_ALIASES.get(name.upper(), name.upper())
        return canonical in self.tables

    def ensure_table(self, name: str, fields: Sequence[str]) -> XerTable:
        canonical = XER_ALIASES.get(name.upper(), name.upper())
        table = self.tables.get(canonical)
        if table is None:
            table = XerTable(canonical, list(fields))
            self.tables[canonical] = table
            return table
        for f in fields:
            if not table.has_field(f):
                table.fields.append(f.lower())
                for row in table.rows:
                    row.append("")
        return table

    def decoded_tables(self) -> dict[str, list[dict[str, Any]]]:
        return {name: table.decoded_rows() for name, table in self.tables.items()}

    def to_text(self) -> str:
        lines = ["\t".join(self.header)]
        for table in self.tables.values():
            lines.append("%T\t" + table.source_name)
            lines.append("%F\t" + "\t".join(table.fields))
            lines.extend("%R\t" + "\t".join(row) for row in table.rows)
        lines.append("%E")
        text = self.line_ending.join(lines)
        if self.ends_with_newline:
            text += self.line_ending
        return text

    def to_bytes(self, encoding: Optional[str] = None) -> tuple[bytes, str]:
        enc = encoding or self.encoding
        if enc == "auto":
            enc = self.encoding if _can_encode(self.to_text(), self.encoding) else "utf-8"
        text = self.to_text()
        try:
            return text.encode(enc), enc
        except (UnicodeEncodeError, LookupError) as e:
            raise XerWorkspaceError(_t("The XER cannot be encoded as {encoding}: {error}",
                                       encoding=enc, error=e)) from None


def _can_encode(text: str, encoding: str) -> bool:
    try:
        text.encode(encoding)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def _decode_bytes(raw: bytes, encoding: Optional[str]) -> tuple[str, str]:
    if encoding:
        try:
            return raw.decode(encoding), encoding
        except (UnicodeDecodeError, LookupError) as e:
            if encoding.lower() in ("gb18030", "gbk", "cp936"):
                # Legacy P6 exports can carry a standalone 0x80 (euro) byte
                # inside an otherwise CP936/GB18030 file; the importer repairs
                # it, so the editor must read the same bytes the same way.
                try:
                    text, used = _legacy_xer_text(raw)
                except UnicodeDecodeError:
                    pass
                else:
                    return text, used
            raise XerWorkspaceError(_t("Cannot decode the XER as {encoding}: {error}",
                                       encoding=encoding, error=e)) from None
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if raw.startswith(bom):
            try:
                return raw.decode(enc), enc
            except UnicodeDecodeError as e:
                raise XerWorkspaceError(_t("Cannot decode the XER: {error}", error=e)) from None
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        text, enc = _legacy_xer_text(raw)
        return text, enc


def read_document(path: str, encoding: Optional[str] = None) -> XerDocument:
    """Read without importing, retaining unknown tables and raw field strings.

    P6 XER files are line-oriented table blocks.  Rows with the wrong field
    count and records outside a table block are counted in ``unknown_records``
    (and the detailed metadata fields) so validation can report them.  The
    writer emits normalised table blocks and therefore does not preserve those
    malformed lines verbatim.
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as e:
        raise XerWorkspaceError(_t("Cannot read {path}: {error}", path=path, error=e)) from None
    text, enc = _decode_bytes(raw, encoding)
    line_ending = "\r\n" if "\r\n" in text else "\n"
    ends = text.endswith(("\r", "\n"))
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if ends:
        lines = lines[:-1]
    header: Optional[list[str]] = None
    tables: dict[str, XerTable] = {}
    current: Optional[XerTable] = None
    fields: Optional[list[str]] = None
    unknown = 0
    early: Counter[str] = Counter()
    mismatch: Counter[str] = Counter()
    blocks: Counter[str] = Counter()
    has_end = False
    for line in lines:
        if not line:
            continue
        parts = line.split("\t")
        kind = parts[0]
        if kind == "ERMHDR":
            header = parts
        elif kind == "%T":
            if len(parts) < 2 or not parts[1].strip():
                raise XerWorkspaceError(_t("The XER has an empty table declaration."))
            source = parts[1].strip()
            canonical = XER_ALIASES.get(source.upper(), source.upper())
            blocks[canonical] += 1
            table = tables.get(canonical)
            if table is None:
                table = XerTable(canonical, [], [], source)
                tables[canonical] = table
            elif source != table.source_name:
                table.source_name = source
            current, fields = table, None
        elif kind == "%F":
            if current is None:
                raise XerWorkspaceError(_t("The XER has fields before a table declaration."))
            fields = [f.lower() for f in parts[1:]]
            for f in fields:
                if not current.has_field(f):
                    current.fields.append(f)
                    for row in current.rows:
                        row.append("")
        elif kind == "%R":
            if current is None or fields is None:
                unknown += 1
                if current is not None:
                    early[current.name] += 1
                continue
            vals = parts[1:]
            if len(vals) != len(fields):
                unknown += 1
                mismatch[current.name] += 1
                vals = (vals + [""] * len(fields))[: len(fields)]
            current.rows.append(list(vals))
        elif kind == "%E":
            has_end = True
            break
        else:
            unknown += 1
    if not header:
        raise XerWorkspaceError(_t("{path} is not an XER file (no ERMHDR line).", path=path))
    return XerDocument(header, tables, enc, line_ending, ends, unknown, os.path.abspath(path),
                       dict(mismatch), dict(early), sorted(t for t, n in blocks.items() if n > 1), has_end)


def _field_kind(field_name: str) -> str:
    f = field_name.lower()
    if f == "guid" or f.endswith("_guid") or f == "clndr_data":
        return "str"
    if any(f.endswith(s) for s in _DATE_FIELDS):
        return "date"
    if any(f.endswith(s) for s in _BOOL_FIELDS):
        return "bool"
    if any(f.endswith(s) for s in _INT_FIELDS):
        return "int"
    if any(f.endswith(s) for s in _FLOAT_SUFFIXES):
        return "float"
    return "str"


def _parse_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d 00:00")
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
    raise XerWorkspaceError(_t("Date {value!r} is not YYYY-MM-DD or YYYY-MM-DD HH:MM.", value=value))


def _coerce_for_field(field_name: str, value: Any) -> str:
    kind = _field_kind(field_name)
    if value is None:
        return ""
    if kind == "date":
        return _parse_date(value)
    if kind == "bool":
        if isinstance(value, bool):
            return "Y" if value else "N"
        s = str(value).strip().upper()
        if s in ("Y", "YES", "TRUE", "1"):
            return "Y"
        if s in ("N", "NO", "FALSE", "0", ""):
            return "N" if s else ""
        raise XerWorkspaceError(_t("{field} expects Y or N.", field=field_name))
    if kind == "int":
        try:
            return str(int(float(value)))
        except (TypeError, ValueError) as e:
            raise XerWorkspaceError(_t("{field} expects a whole number.", field=field_name)) from e
    if kind == "float":
        try:
            number = float(value)
        except (TypeError, ValueError) as e:
            raise XerWorkspaceError(_t("{field} expects a number.", field=field_name)) from e
        if not math.isfinite(number):
            raise XerWorkspaceError(_t("{field} expects a finite number.", field=field_name))
        return _xer_encode(number)
    return _xer_encode(value)


def workspace_root() -> str:
    return os.path.join(config.localdata_dir(), "xer_workspaces")


def _workspace_dir(workspace_id: str) -> str:
    if not WORKSPACE_RE.fullmatch(workspace_id or ""):
        raise XerWorkspaceError(_t("XER workspace id {id!r} is invalid.", id=workspace_id))
    root = os.path.abspath(workspace_root())
    target = os.path.abspath(os.path.join(root, workspace_id))
    if os.path.commonpath([root, target]) != root or target == root:
        raise XerWorkspaceError(_t("XER workspace id {id!r} is invalid.", id=workspace_id))
    return target


def _atomic_copy(raw: bytes, target: str) -> None:
    folder = os.path.dirname(target)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".xer-", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def open_workspace(path: str, encoding: Optional[str] = None) -> dict[str, Any]:
    """Copy an XER into a private workspace and return its summary."""
    path = os.path.abspath(path)
    doc = read_document(path, encoding)
    wid = uuid.uuid4().hex[:16]
    folder = _workspace_dir(wid)
    os.makedirs(folder, exist_ok=False)
    source = os.path.join(folder, "working.xer")
    with open(path, "rb") as fh:
        raw = fh.read()
    _atomic_copy(raw, source)
    manifest = {
        "version": WORKSPACE_VERSION, "workspace_id": wid, "source_path": path,
        "source_sha256": hashlib.sha256(raw).hexdigest(), "created_at": datetime.now().isoformat(timespec="seconds"),
        "updated_at": datetime.now().isoformat(timespec="seconds"), "encoding": doc.encoding,
        "edits": [],
    }
    with open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    return {"workspace_id": wid, "source": path, "encoding": doc.encoding,
            "tables": {name: len(t.rows) for name, t in doc.tables.items()},
            "table_count": len(doc.tables), "unknown_records": doc.unknown_records,
            "validation": validate_document(doc, brief=True)}


def _manifest_path(workspace_id: str) -> str:
    return os.path.join(_workspace_dir(workspace_id), "manifest.json")


def _working_path(workspace_id: str) -> str:
    return os.path.join(_workspace_dir(workspace_id), "working.xer")


def load_manifest(workspace_id: str) -> dict[str, Any]:
    folder = _workspace_dir(workspace_id)
    try:
        with open(_manifest_path(workspace_id), encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError) as e:
        raise XerWorkspaceError(_t("XER workspace {id} is unavailable: {error}",
                                   id=workspace_id, error=e)) from None
    if manifest.get("version") != WORKSPACE_VERSION or not os.path.isfile(os.path.join(folder, "working.xer")):
        raise XerWorkspaceError(_t("XER workspace {id} is unavailable.", id=workspace_id))
    return manifest


def load_workspace(workspace_id: str) -> tuple[XerDocument, dict[str, Any]]:
    manifest = load_manifest(workspace_id)
    return read_document(_working_path(workspace_id), manifest.get("encoding")), manifest


def save_workspace(workspace_id: str, doc: XerDocument, manifest: dict[str, Any],
                   changes: Sequence[dict[str, Any]] = ()) -> None:
    raw, enc = doc.to_bytes(manifest.get("encoding") or "auto")
    _atomic_copy(raw, _working_path(workspace_id))
    manifest = dict(manifest)
    now = datetime.now().isoformat(timespec="seconds")
    manifest["encoding"] = enc
    manifest["updated_at"] = now
    history = list(manifest.get("edits") or [])
    history.extend({"at": now, **change} for change in changes)
    manifest["edits"] = history[-500:]
    with open(_manifest_path(workspace_id), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)


def close_workspace(workspace_id: str) -> dict[str, Any]:
    folder = _workspace_dir(workspace_id)
    if not os.path.isdir(folder):
        raise XerWorkspaceError(_t("XER workspace {id} is unavailable.", id=workspace_id))
    for name in ("working.xer", "manifest.json"):
        path = os.path.join(folder, name)
        if os.path.exists(path):
            os.remove(path)
    try:
        os.rmdir(folder)
    except OSError as e:
        raise XerWorkspaceError(_t("Cannot remove XER workspace {id}: {error}",
                                   id=workspace_id, error=e)) from None
    return {"workspace_id": workspace_id, "closed": True}


def table_inventory(doc: XerDocument) -> dict[str, Any]:
    items = [{
        "table": name, "source_name": table.source_name, "rows": len(table.rows),
        "fields": len(table.fields), "known": name in XER_TABLES or name == "SCHEDOPTIONS",
    } for name, table in doc.tables.items()]
    return {"table_count": len(items), "total_rows": sum(x["rows"] for x in items), "items": items}


def raw_table(doc: XerDocument, table_name: str, fields: Optional[Sequence[str]] = None,
              offset: int = 0, limit: int = 50) -> dict[str, Any]:
    table = doc.table(table_name)
    names = [f.lower() for f in fields] if fields else list(table.fields)
    for f in names:
        table.index(f)
    rows = []
    for row in table.rows[offset:offset + limit]:
        rows.append({f: _xer_decode(row[table.fields.index(f)]) for f in names})
    return {"table": table.name, "source_name": table.source_name, "fields": table.fields,
            "total": len(table.rows), "offset": offset, "returned": len(rows),
            "next_offset": offset + len(rows) if offset + len(rows) < len(table.rows) else None,
            "rows": rows}


def _primary_key(table: str) -> Optional[str]:
    return XER_PK.get(table)


def validate_document(doc: XerDocument, brief: bool = False) -> dict[str, Any]:
    """Structural and P6 import preflight checks with one consolidated verdict."""
    errors: Counter[str] = Counter()
    warnings: Counter[str] = Counter()
    samples: dict[str, list[Any]] = {}
    tables = doc.decoded_tables()
    projects = tables.get("PROJECT") or []
    preflight_meta = {
        "encoding": doc.encoding, "field_count_mismatch": doc.field_count_mismatch,
        "rows_before_fields": doc.rows_before_fields, "duplicate_table_blocks": doc.duplicate_table_blocks,
        "unknown_records": doc.unknown_records, "has_end_marker": doc.has_end_marker,
    }
    # These checks describe the file or its global dictionaries, not one
    # project.  Taking them only from the first project avoids multiplying a
    # file-level warning by the number of projects in a merged XER.
    file_checks = {
        "field_count_mismatch", "field_count_mismatch_not_imported", "rows_before_fields",
        "duplicate_table_blocks", "end_marker_missing", "undecodable_bytes", "tables_not_imported",
        "foreign_ids_cleared", "encoding",
    }
    first_project = True
    if projects:
        for project in projects:
            short = project.get("proj_short_name")
            if short is None:
                continue
            try:
                report = _xer_preflight(doc.header, tables, preflight_meta, str(short), None, False)
            except Exception as e:  # preflight is defensive in import; expose a useful error here
                errors["preflight_failed"] += 1
                samples.setdefault("preflight_failed", []).append(str(e))
                continue
            for item in report.get("errors") or []:
                if not first_project and item.get("check") in file_checks:
                    continue
                errors[item.get("check", "error")] += int(item.get("count") or 1)
                samples.setdefault(item.get("check", "error"), []).extend(item.get("sample") or [])
            for item in report.get("warnings") or []:
                if not first_project and item.get("check") in file_checks:
                    continue
                warnings[item.get("check", "warning")] += int(item.get("count") or 1)
                samples.setdefault(item.get("check", "warning"), []).extend(item.get("sample") or [])
            first_project = False
    else:
        errors["project_missing"] += 1
    # Primary-key uniqueness is checked for tables with a documented P6 key.
    for name, table in doc.tables.items():
        key = _primary_key(name)
        if not key or not table.has_field(key):
            continue
        values = [table.raw(row, key) for row in table.rows]
        dup = [value for value, count in Counter(values).items() if value and count > 1]
        if dup:
            errors[f"{name}_duplicate_key"] += len(dup)
            samples.setdefault(f"{name}_duplicate_key", []).extend(dup[:10])
    if not doc.header or doc.header[0] != "ERMHDR":
        errors["header_missing"] += 1
    if doc.unknown_records:
        warnings["unparsed_records"] += doc.unknown_records
    err_list = [{"check": k, "count": n, "sample": [] if brief else samples.get(k, [])[:15]}
                for k, n in sorted(errors.items())]
    warn_list = [{"check": k, "count": n, "sample": [] if brief else samples.get(k, [])[:15]}
                 for k, n in sorted(warnings.items())]
    return {"valid": not errors, "error_count": sum(errors.values()), "warning_count": sum(warnings.values()),
            "errors": err_list, "warnings": warn_list}


def _project_rows(doc: XerDocument) -> dict[str, list[str]]:
    table = doc.table("PROJECT")
    return {str(table.value(row, "proj_short_name")): row for row in table.rows
            if table.value(row, "proj_short_name") is not None}


def _task_row(doc: XerDocument, project: str, task_code: str) -> tuple[XerTable, list[str]]:
    projects = [row for row in doc.table("PROJECT").rows
                if doc.table("PROJECT").value(row, "proj_short_name") == project]
    if len(projects) != 1:
        if not projects:
            raise XerWorkspaceError(_t("Project {project!r} is not in the XER.", project=project))
        raise XerWorkspaceError(_t("Project {project!r} is duplicated in the XER.", project=project))
    project_row = projects[0]
    pt = doc.table("PROJECT")
    pid = pt.value(project_row, "proj_id")
    tasks = doc.table("TASK")
    found = [row for row in tasks.rows
             if str(tasks.value(row, "proj_id")) == str(pid)
             and tasks.value(row, "task_code") == task_code]
    if not found:
        raise XerWorkspaceError(_t("Activity {task_code!r} is not in project {project}.", task_code=task_code,
                                   project=project))
    if len(found) > 1:
        raise XerWorkspaceError(_t("Activity {task_code!r} is duplicated in project {project}.",
                                   task_code=task_code, project=project))
    return tasks, found[0]


def _next_id(table: XerTable, field_name: str) -> int:
    highest = 0
    if table.has_field(field_name):
        for row in table.rows:
            value = table.value(row, field_name)
            try:
                highest = max(highest, int(float(value)))
            except (TypeError, ValueError):
                pass
    return highest + 1


def _new_row(table: XerTable, values: dict[str, Any]) -> list[str]:
    row = [""] * len(table.fields)
    for key, value in values.items():
        if table.has_field(key):
            table.set(row, key, value)
    return row


def _wbs_id_for(doc: XerDocument, project: str, wbs_id: Optional[int], wbs: Optional[str]) -> int:
    wbs_table = doc.table("PROJWBS")
    project_row = doc.table("PROJECT").value(_project_rows(doc)[project], "proj_id")
    rows = [row for row in wbs_table.rows if str(wbs_table.value(row, "proj_id")) == str(project_row)]
    if wbs_id is not None:
        if any(str(wbs_table.value(row, "wbs_id")) == str(wbs_id) for row in rows):
            return int(wbs_id)
        raise XerWorkspaceError(_t("WBS id {wbs_id} is not in project {project}.", wbs_id=wbs_id, project=project))
    if not wbs:
        raise XerWorkspaceError(_t("add_activity needs wbs_id or wbs."))
    matches = [row for row in rows if str(wbs_table.value(row, "wbs_short_name") or "") == wbs]
    if len(matches) != 1:
        raise XerWorkspaceError(_t("WBS {wbs!r} matches {n} nodes in project {project}.",
                                   wbs=wbs, n=len(matches), project=project))
    return int(wbs_table.value(matches[0], "wbs_id"))


def _apply_one(doc: XerDocument, op: dict[str, Any]) -> dict[str, Any]:
    action = op.get("action")
    if not action:
        raise XerWorkspaceError(_t("Each XER edit needs an action."))
    if action == "update_activity":
        project, task_code = _required(op, "project", "task_code")
        changes = op.get("changes")
        if not isinstance(changes, dict) or not changes:
            raise XerWorkspaceError(_t("update_activity needs a non-empty changes object."))
        table, row = _task_row(doc, project, task_code)
        before, after = {}, {}
        for name, value in changes.items():
            name = name.lower()
            if name not in ACTIVITY_EDITABLE:
                raise XerWorkspaceError(_t("{field} cannot be edited in an XER activity by this tool.", field=name))
            table.index(name)
            before[name] = table.value(row, name)
            table.set(row, name, value)
            after[name] = table.value(row, name)
        return {"action": action, "target": f"{project}/{task_code}", "before": before, "after": after}
    if action == "set_progress":
        project, task_code = _required(op, "project", "task_code")
        allowed = ("status_code", "act_start_date", "act_end_date", "remain_drtn_hr_cnt", "phys_complete_pct")
        changes = {k: op[k] for k in allowed if k in op and op[k] is not None}
        if not changes:
            raise XerWorkspaceError(_t("set_progress needs at least one progress field."))
        # The same field checks as update_activity, expressed as one recorded change.
        rec = {"action": "update_activity", "project": project, "task_code": task_code, "changes": changes}
        result = _apply_one(doc, rec)
        result["action"] = action
        return result
    if action == "add_relationship":
        project, pred, succ = _required(op, "project", "predecessor", "successor")
        rel_type = str(op.get("rel_type") or "PR_FS").upper()
        if rel_type not in ("PR_FS", "PR_SS", "PR_FF", "PR_SF"):
            raise XerWorkspaceError(_t("rel_type must be PR_FS, PR_SS, PR_FF or PR_SF."))
        _, pred_row = _task_row(doc, project, pred)
        _, succ_row = _task_row(doc, project, succ)
        pred_id = doc.table("TASK").value(pred_row, "task_id")
        succ_id = doc.table("TASK").value(succ_row, "task_id")
        table = doc.table("TASKPRED")
        existing = [r for r in table.rows if str(table.value(r, "task_id")) == str(succ_id)
                    and str(table.value(r, "pred_task_id")) == str(pred_id)
                    and table.value(r, "pred_type") == rel_type]
        if existing:
            raise XerWorkspaceError(_t("Relationship {predecessor} -> {successor} ({type}) already exists.",
                                       predecessor=pred, successor=succ, type=rel_type))
        record = {"task_pred_id": _next_id(table, "task_pred_id"), "task_id": succ_id,
                  "pred_task_id": pred_id, "proj_id": succ_row[doc.table("TASK").index("proj_id")],
                  "pred_proj_id": pred_row[doc.table("TASK").index("proj_id")], "pred_type": rel_type,
                  "lag_hr_cnt": op.get("lag_hours", 0)}
        table.rows.append(_new_row(table, record))
        return {"action": action, "pred": pred, "succ": succ, "type": rel_type,
                "lag_hours": float(op.get("lag_hours", 0))}
    if action in ("update_relationship", "delete_relationship"):
        project, pred, succ = _required(op, "project", "predecessor", "successor")
        _, pred_row = _task_row(doc, project, pred)
        _, succ_row = _task_row(doc, project, succ)
        pred_id = doc.table("TASK").value(pred_row, "task_id")
        succ_id = doc.table("TASK").value(succ_row, "task_id")
        table = doc.table("TASKPRED")
        candidates = [r for r in table.rows if str(table.value(r, "task_id")) == str(succ_id)
                      and str(table.value(r, "pred_task_id")) == str(pred_id)]
        rel_type = op.get("rel_type")
        if rel_type and action == "update_relationship":
            candidates = [r for r in candidates if table.value(r, "pred_type") == str(rel_type).upper()]
        if len(candidates) != 1:
            raise XerWorkspaceError(_t("Relationship {predecessor} -> {successor} matches {n} rows; give rel_type.",
                                       predecessor=pred, successor=succ, n=len(candidates)))
        row = candidates[0]
        if action == "delete_relationship":
            table.rows.remove(row)
            return {"action": action, "pred": pred, "succ": succ}
        changes = {}
        if op.get("new_type") is not None:
            nt = str(op["new_type"]).upper()
            if nt not in ("PR_FS", "PR_SS", "PR_FF", "PR_SF"):
                raise XerWorkspaceError(_t("new_type must be PR_FS, PR_SS, PR_FF or PR_SF."))
            changes["pred_type"] = nt
        if op.get("lag_hours") is not None:
            changes["lag_hr_cnt"] = op["lag_hours"]
        if not changes:
            raise XerWorkspaceError(_t("update_relationship needs new_type or lag_hours."))
        for name, value in changes.items():
            table.set(row, name, value)
        return {"action": action, "pred": pred, "succ": succ, **changes}
    if action == "add_activity":
        project, task_code, task_name = _required(op, "project", "task_code", "task_name")
        tasks = doc.table("TASK")
        project_row = _project_rows(doc)[project]
        pid = doc.table("PROJECT").value(project_row, "proj_id")
        if any(str(tasks.value(r, "proj_id")) == str(pid) and tasks.value(r, "task_code") == task_code
               for r in tasks.rows):
            raise XerWorkspaceError(_t("Activity {task_code!r} already exists in project {project}.",
                                       task_code=task_code, project=project))
        wbs_id = _wbs_id_for(doc, project, op.get("wbs_id"), op.get("wbs"))
        project_cal = doc.table("PROJECT").value(project_row, "clndr_id")
        task_type = str(op.get("task_type") or "TT_Task")
        duration = float(op.get("duration_hours") or 0)
        if duration < 0:
            raise XerWorkspaceError(_t("duration_hours cannot be negative."))
        tid = _next_id(tasks, "task_id")
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        values = {
            "task_id": tid, "proj_id": pid, "wbs_id": wbs_id, "clndr_id": op.get("calendar_id") or project_cal,
            "task_code": task_code, "task_name": task_name, "task_type": task_type, "status_code": "TK_NotStart",
            "duration_type": "DT_FixedDrtn", "complete_pct_type": "CP_Drtn",
            "target_drtn_hr_cnt": duration, "remain_drtn_hr_cnt": duration, "phys_complete_pct": 0,
            "create_date": now, "create_user": "PrimaPilot XER",
        }
        tasks.rows.append(_new_row(tasks, values))
        return {"action": action, "task_code": task_code, "task_id": tid, "wbs_id": wbs_id,
                "duration_hours": duration}
    if action == "delete_activity":
        project, task_code = _required(op, "project", "task_code")
        tasks, task_row = _task_row(doc, project, task_code)
        tid = str(tasks.value(task_row, "task_id"))
        tasks.rows.remove(task_row)
        removed = {"TASK": 1}
        for name, fields in {
            "TASKPRED": ("task_id", "pred_task_id"), "TASKRSRC": ("task_id",), "PROJCOST": ("task_id",),
            "TASKACTV": ("task_id",), "TASKMEMO": ("task_id",), "TASKPROC": ("task_id",),
            "TASKRISK": ("task_id",), "TASKDOC": ("task_id",), "TASKFDBK": ("task_id",),
            "TASKNOTE": ("task_id",),
        }.items():
            table = doc.tables.get(name)
            if table is None:
                continue
            present = [f for f in fields if table.has_field(f)]
            if not present:
                continue
            before = len(table.rows)
            table.rows[:] = [r for r in table.rows
                             if not any(str(table.value(r, f)) == tid for f in present)]
            if before != len(table.rows):
                removed[name] = before - len(table.rows)
        return {"action": action, "task_code": task_code, "removed_rows": removed}
    if action == "update_assignment":
        project, task_code, resource = _required(op, "project", "task_code", "resource")
        changes = op.get("changes")
        if not isinstance(changes, dict) or not changes:
            raise XerWorkspaceError(_t("update_assignment needs a non-empty changes object."))
        table, row = _assignment_row(doc, project, task_code, resource)
        before, after = {}, {}
        for name, value in changes.items():
            name = name.lower()
            if name not in ASSIGNMENT_EDITABLE:
                raise XerWorkspaceError(_t("{field} cannot be edited in an XER assignment by this tool.", field=name))
            table.index(name)
            before[name] = table.value(row, name)
            table.set(row, name, value)
            after[name] = table.value(row, name)
        return {"action": action, "target": f"{project}/{task_code}/{resource}", "before": before, "after": after}
    if action == "delete_assignment":
        project, task_code, resource = _required(op, "project", "task_code", "resource")
        table, row = _assignment_row(doc, project, task_code, resource)
        table.rows.remove(row)
        return {"action": action, "target": f"{project}/{task_code}/{resource}"}
    raise XerWorkspaceError(_t("Unknown XER edit action {action}.", action=action))


def _assignment_row(doc: XerDocument, project: str, task_code: str, resource: str) -> tuple[XerTable, list[str]]:
    _, task_row = _task_row(doc, project, task_code)
    tid = str(doc.table("TASK").value(task_row, "task_id"))
    resources = doc.table("RSRC")
    matches = [r for r in resources.rows if resources.value(r, "rsrc_short_name") == resource]
    if len(matches) != 1:
        raise XerWorkspaceError(_t("Resource {resource!r} matches {n} rows.", resource=resource, n=len(matches)))
    rid = str(resources.value(matches[0], "rsrc_id"))
    table = doc.table("TASKRSRC")
    found = [r for r in table.rows if str(table.value(r, "task_id")) == tid
             and str(table.value(r, "rsrc_id")) == rid]
    if len(found) != 1:
        raise XerWorkspaceError(_t("Activity {task_code} has {n} assignments of resource {resource}.",
                                   task_code=task_code, n=len(found), resource=resource))
    return table, found[0]


def _required(op: dict[str, Any], *keys: str) -> list[Any]:
    missing = [k for k in keys if op.get(k) in (None, "")]
    if missing:
        raise XerWorkspaceError(_t("The XER edit is missing {missing}.", missing=", ".join(missing)))
    return [op[k] for k in keys]


def apply_edits(doc: XerDocument, operations: Sequence[dict[str, Any]]) -> tuple[XerDocument, list[dict[str, Any]]]:
    if not operations:
        raise XerWorkspaceError(_t("Give at least one XER edit operation."))
    if len(operations) > MAX_EDIT_OPERATIONS:
        raise XerWorkspaceError(_t("At most {max} XER edit operations are allowed in one call.",
                                   max=MAX_EDIT_OPERATIONS))
    out = copy.deepcopy(doc)
    changes = []
    for index, op in enumerate(operations, 1):
        try:
            changes.append(_apply_one(out, dict(op)))
        except XerWorkspaceError as e:
            raise XerWorkspaceError(_t("Edit {index} failed: {error}", index=index, error=e)) from None
    return out, changes


def _filter_project_ids(doc: XerDocument, projects: Sequence[str], include_baselines: bool = True) -> set[Any]:
    table = doc.table("PROJECT")
    selected_rows = [row for row in table.rows if str(table.value(row, "proj_short_name")) in set(projects)]
    selected_names = {str(table.value(row, "proj_short_name")) for row in selected_rows}
    missing = sorted(set(projects) - selected_names)
    if missing:
        raise XerWorkspaceError(_t("Projects not found in the XER: {projects}.", projects=", ".join(missing)))
    ids = {table.value(row, "proj_id") for row in selected_rows}
    if include_baselines and table.has_field("orig_proj_id"):
        changed = True
        while changed:
            changed = False
            for row in table.rows:
                pid = table.value(row, "proj_id")
                if pid in ids:
                    continue
                parent = table.value(row, "orig_proj_id")
                base = table.value(row, "sum_base_proj_id") if table.has_field("sum_base_proj_id") else None
                if parent in ids or base in ids:
                    ids.add(pid)
                    changed = True
    return ids


def filter_document(doc: XerDocument, projects: Sequence[str], wbs_ids: Sequence[int] = (),
                    include_baselines: bool = True) -> tuple[XerDocument, dict[str, Any]]:
    """Keep selected projects (and baselines), optionally limited to WBS subtrees.

    The project-root WBS row is always retained so the result remains a valid
    P6 import candidate.  Each requested WBS keeps its ancestors and all its
    descendants.  All project-scoped rows follow the selected project IDs, and
    task-scoped rows follow the retained task IDs even when their table has no
    ``proj_id`` column.
    """
    out = copy.deepcopy(doc)
    ids = _filter_project_ids(out, projects, include_baselines)
    before = {name: len(t.rows) for name, t in out.tables.items()}
    selected_ids = {str(x) for x in ids}
    project_table = out.tables.get("PROJECT")
    if project_table is not None and project_table.has_field("proj_id"):
        project_table.rows[:] = [r for r in project_table.rows
                                 if str(project_table.value(r, "proj_id")) in selected_ids]
    wbs_table = out.tables.get("PROJWBS")
    task_table = out.tables.get("TASK")
    keep_wbs: Optional[set[str]] = None
    keep_tasks: Optional[set[str]] = None
    if wbs_ids:
        if wbs_table is None or not wbs_table.has_field("wbs_id"):
            raise XerWorkspaceError(_t("The XER has no project WBS table."))
        scoped_rows = [r for r in wbs_table.rows
                       if str(wbs_table.value(r, "proj_id")) in selected_ids]
        known_ids = {str(wbs_table.value(r, "wbs_id")) for r in scoped_rows}
        roots = {str(x) for x in wbs_ids}
        missing = sorted(roots - known_ids)
        if missing:
            raise XerWorkspaceError(_t("WBS ids not in the selected projects: {ids}.", ids=", ".join(missing)))
        by_id = {str(wbs_table.value(r, "wbs_id")): r for r in scoped_rows}
        has_parent = wbs_table.has_field("parent_wbs_id")
        ancestors, descendants = set(roots), set(roots)
        for wid in roots:
            row, seen = by_id.get(wid), set()
            while row is not None and has_parent:
                parent = wbs_table.raw(row, "parent_wbs_id")
                if not parent or parent in seen:
                    break
                seen.add(parent)
                if parent in by_id:
                    ancestors.add(parent)
                row = by_id.get(parent)
        changed = True
        while changed and has_parent:
            changed = False
            for row in scoped_rows:
                wid = str(wbs_table.value(row, "wbs_id"))
                parent = str(wbs_table.value(row, "parent_wbs_id") or "")
                if parent in descendants and wid not in descendants:
                    descendants.add(wid)
                    changed = True
        keep_wbs = ancestors | descendants
        for row in scoped_rows:
            if str(wbs_table.value(row, "proj_node_flag") or "").upper() == "Y":
                keep_wbs.add(str(wbs_table.value(row, "wbs_id")))
        keep_tasks: set[str] = set()
        if task_table is not None and task_table.has_field("task_id"):
            for row in task_table.rows:
                if str(task_table.value(row, "proj_id")) not in selected_ids:
                    continue
                if str(task_table.value(row, "wbs_id")) in keep_wbs:
                    keep_tasks.add(str(task_table.value(row, "task_id")))
        wbs_table.rows[:] = [r for r in wbs_table.rows
                              if str(wbs_table.value(r, "proj_id")) in selected_ids
                              and str(wbs_table.value(r, "wbs_id")) in keep_wbs]
        for name in ("WBSBUDG", "WBSMEMO", "WBSSTEP", "WBSRSRC"):
            table = out.tables.get(name)
            if table is not None and table.has_field("wbs_id"):
                table.rows[:] = [r for r in table.rows
                                 if (not table.has_field("proj_id") or str(table.value(r, "proj_id")) in selected_ids)
                                 and str(table.value(r, "wbs_id")) in keep_wbs]
        # WBSRSRC_QTY has no wbs_id: it follows the WBSRSRC assignments that survived.
        wbs_rsrc = out.tables.get("WBSRSRC")
        qty = out.tables.get("WBSRSRC_QTY")
        if (wbs_rsrc is not None and qty is not None and qty.has_field("wbsrsrc_id")
                and wbs_rsrc.has_field("wbsrsrc_id")):
            kept_rsrc = {str(wbs_rsrc.value(r, "wbsrsrc_id")) for r in wbs_rsrc.rows}
            qty.rows[:] = [r for r in qty.rows if str(qty.value(r, "wbsrsrc_id")) in kept_rsrc]
        if task_table is not None and task_table.has_field("task_id"):
            task_table.rows[:] = [r for r in task_table.rows
                                  if (str(task_table.value(r, "proj_id")) not in selected_ids
                                      or str(task_table.value(r, "task_id")) in keep_tasks)]
        keep_members = (keep_tasks | {str(task_table.value(r, "task_id")) for r in task_table.rows}
                        if task_table else keep_tasks)
        for name in ("TASKPRED", "TASKRSRC", "TASKACTV", "TASKMEMO", "TASKPROC", "PROJCOST", "TASKRISK",
                     "TASKDOC", "TASKFDBK", "TASKNOTE", "TASKFIN", "TRSRCFIN"):
            table = out.tables.get(name)
            if table is None or not table.has_field("task_id"):
                continue
            if table.has_field("proj_id"):
                table.rows[:] = [r for r in table.rows
                                 if (str(table.value(r, "proj_id")) not in selected_ids
                                     or str(table.value(r, "task_id")) in keep_members)]
            else:
                table.rows[:] = [r for r in table.rows if str(table.value(r, "task_id")) in keep_members]
        preds = out.tables.get("TASKPRED")
        if preds is not None and preds.has_field("pred_task_id"):
            preds.rows[:] = [r for r in preds.rows
                             if str(preds.value(r, "task_id")) in keep_members
                             and str(preds.value(r, "pred_task_id")) in keep_members]
    # Project-scoped rows follow the selected project IDs.  When no WBS filter
    # was requested the WBS table is still limited to the selected projects.
    if not wbs_ids and wbs_table is not None and wbs_table.has_field("proj_id"):
        wbs_table.rows[:] = [r for r in wbs_table.rows
                             if str(wbs_table.value(r, "proj_id")) in selected_ids]
    for name, table in out.tables.items():
        if name in ("PROJECT", "PROJWBS"):
            continue
        if table.has_field("proj_id"):
            table.rows[:] = [r for r in table.rows if str(table.value(r, "proj_id")) in selected_ids]
    # UDF values use fk_id and the type table.  Keep all non-project/global
    # values, and only values whose referenced row survived for entity tables.
    udf_types = out.tables.get("UDFTYPE")
    udf_values = out.tables.get("UDFVALUE")
    if udf_types and udf_values and udf_values.has_field("fk_id") and udf_values.has_field("udf_type_id"):
        by_type = {str(udf_types.value(r, "udf_type_id")): str(udf_types.value(r, "table_name") or "").upper()
                   for r in udf_types.rows}
        tasks = out.tables.get("TASK")
        task_ids = {str(tasks.value(r, "task_id")) for r in tasks.rows} if tasks else set()
        wbs = out.tables.get("PROJWBS")
        kept_wbs = {str(wbs.value(r, "wbs_id")) for r in wbs.rows} if wbs else set()
        keep_ids = {"TASK": task_ids, "PROJWBS": kept_wbs, "PROJECT": selected_ids}
        kept = []
        for r in udf_values.rows:
            table_name = by_type.get(str(udf_values.value(r, "udf_type_id")), "")
            if table_name.startswith(("TASK", "PROJWBS", "PROJECT")):
                target = next((key for key in ("TASK", "PROJWBS", "PROJECT")
                               if table_name == key or table_name.startswith(key)), None)
                if target is None or str(udf_values.value(r, "fk_id")) not in keep_ids.get(target, set()):
                    continue
            kept.append(r)
        udf_values.rows[:] = kept
    after = {name: len(t.rows) for name, t in out.tables.items()}
    return out, {"projects": list(projects), "project_ids": sorted(selected_ids),
                 "wbs_ids": list(wbs_ids), "rows_before": before, "rows_after": after}


def merge_documents(docs: Sequence[XerDocument]) -> tuple[XerDocument, dict[str, Any]]:
    """Merge XER files, remapping colliding P6 IDs consistently.

    The first document's IDs win.  For every later document, colliding
    primary keys get fresh IDs (above the highest ID already present), and
    all known foreign-key references are rewritten with the same mapping.
    Unrelated tables without a documented primary key are deduplicated by
    exact row equality.  No colliding row is silently dropped.
    """
    if len(docs) < 2:
        raise XerWorkspaceError(_t("Merging needs at least two XER files."))
    out = copy.deepcopy(docs[0])
    report = {name: {"added": 0, "duplicates": 0, "remapped": 0} for name in out.tables}
    # Project short names are the user-facing key used by p6_import_xer and the
    # pre-flight checks.  Two files may legitimately contain the same Project
    # ID; the later copy gets a numbered suffix so the merged file stays valid.
    used_projects: set[str] = set()
    if out.has_table("PROJECT") and out.table("PROJECT").has_field("proj_short_name"):
        used_projects = {str(out.table("PROJECT").value(r, "proj_short_name") or "").casefold()
                         for r in out.table("PROJECT").rows}
    renamed_projects: list[dict[str, str]] = []
    for other in docs[1:]:
        # Build mappings table-by-table before appending any rows from this
        # document, so foreign keys that refer forward still resolve.
        maps: dict[str, dict[str, str]] = {}
        source_tables = {name: copy.deepcopy(table) for name, table in other.tables.items()}
        # Allocate fresh primary keys for every later document above the highest
        # ID in the merged output and in every source table of the same shape.
        # Keeping the whole block above that ceiling means a fresh key can never
        # collide with a key that a different table is also about to rewrite.
        ceilings: dict[str, int] = {}
        for name, source in source_tables.items():
            pk = _primary_key(name)
            if not (pk and source.has_field(pk)):
                continue
            highest = 0
            for candidate in (out.tables.get(name), source):
                if candidate is None or not candidate.has_field(pk):
                    continue
                for row in candidate.rows:
                    try:
                        highest = max(highest, int(float(candidate.raw(row, pk))))
                    except (TypeError, ValueError):
                        pass
            ceilings[name] = highest
        next_id = max(ceilings.values(), default=0) + 1
        for name, source in source_tables.items():
            pk = _primary_key(name)
            if not (pk and source.has_field(pk)):
                continue
            target = out.tables.get(name)
            used = set()
            if target is not None and target.has_field(pk):
                used = {str(target.value(r, pk)) for r in target.rows if target.raw(r, pk) != ""}
            mapping: dict[str, str] = {}
            for row in source.rows:
                old = source.raw(row, pk)
                if old == "":
                    continue
                if old in mapping:
                    raise XerWorkspaceError(_t(
                        "XER table {table} has duplicate primary keys; fix the source file first.", table=name))
                if old in used:
                    mapping[old] = str(next_id)
                    next_id += 1
                else:
                    mapping[old] = old
                    used.add(old)
            maps[name] = mapping
            # Rewrite the source primary key now; foreign keys find this
            # mapping when their target table is handled below.
            for row in source.rows:
                old = source.raw(row, pk)
                if old in mapping:
                    source.set(row, pk, mapping[old])
        if "PROJECT" in source_tables and "PROJECT" in maps and source_tables["PROJECT"].has_field("proj_short_name"):
            project_source = source_tables["PROJECT"]
            for row in project_source.rows:
                short = str(project_source.value(row, "proj_short_name") or "")
                if not short or short.casefold() not in used_projects:
                    if short:
                        used_projects.add(short.casefold())
                    continue
                candidate, n = f"{short}_{len(used_projects) + 1}", 2
                while candidate.casefold() in used_projects:
                    n += 1
                    candidate = f"{short}_{n}"
                project_source.set(row, "proj_short_name", candidate)
                used_projects.add(candidate.casefold())
                renamed_projects.append({"from": short, "to": candidate})
        # Remap all known foreign keys using the already computed mappings.
        for name, source in source_tables.items():
            pk = _primary_key(name)
            for field_name in source.fields:
                if field_name == pk:
                    continue
                if field_name in XER_FK:
                    fk_map = maps.get(XER_FK[field_name], {})
                    if fk_map:
                        for row in source.rows:
                            value = source.raw(row, field_name)
                            if value in fk_map:
                                source.set(row, field_name, fk_map[value])
                elif field_name == "fk_id":
                    type_col = _field_index(source, "udf_type_id")
                    ut = source_tables.get("UDFTYPE")
                    if type_col is None or ut is None:
                        continue
                    by_type = {str(ut.value(r, "udf_type_id")): str(ut.value(r, "table_name") or "").upper()
                               for r in ut.rows}
                    for row in source.rows:
                        table_name = by_type.get(str(source.raw(row, "udf_type_id")), "")
                        fk_map = maps.get(table_name, {})
                        value = source.raw(row, "fk_id")
                        if value in fk_map:
                            source.set(row, "fk_id", fk_map[value])
        for name, source in source_tables.items():
            target = out.tables.get(name)
            if target is None:
                target = XerTable(name, list(source.fields), [], source.source_name)
                out.tables[name] = target
                report[name] = {"added": 0, "duplicates": 0, "remapped": 0}
            for field_name in source.fields:
                if not target.has_field(field_name):
                    target.fields.append(field_name)
                    for row in target.rows:
                        row.append("")
            bucket = report.setdefault(name, {"added": 0, "duplicates": 0, "remapped": 0})
            pk = _primary_key(name)
            local_map = maps.get(name, {})
            original = other.tables[name]
            for row_number, source_row in enumerate(source.rows):
                mapped: list[str] = []
                for field_name in target.fields:
                    i = _field_index(source, field_name)
                    mapped.append(source_row[i] if i is not None else "")
                key = _primary_key(name)
                if key and target.has_field(key):
                    kval = target.raw(mapped, key)
                    duplicate = bool(kval) and any(target.raw(r, key) == kval for r in target.rows)
                else:
                    duplicate = any(r == mapped for r in target.rows)
                if duplicate:
                    bucket["duplicates"] += 1
                else:
                    target.rows.append(mapped)
                    bucket["added"] += 1
                    if pk and source.has_field(pk):
                        old_key = original.raw(original.rows[row_number], pk)
                        if old_key in local_map and local_map[old_key] != old_key:
                            bucket["remapped"] += 1
    return out, {"files": len(docs), "tables": report, "renamed_projects": renamed_projects}


def _field_index(table: XerTable, field_name: str) -> Optional[int]:
    try:
        return table.fields.index(field_name)
    except ValueError:
        return None


def write_document(doc: XerDocument, path: str, encoding: str = "auto", overwrite: bool = False) -> dict[str, Any]:
    target = os.path.abspath(path)
    if not target.lower().endswith(".xer"):
        raise XerWorkspaceError(_t("XER output path must end with .xer."))
    if not os.path.isdir(os.path.dirname(target)):
        raise XerWorkspaceError(_t("Folder not found: {folder}.", folder=os.path.dirname(target)))
    if os.path.exists(target) and not overwrite:
        raise XerWorkspaceError(_t("{path} already exists: pass overwrite=True to replace it.", path=target))
    raw, used = doc.to_bytes(encoding)
    _atomic_copy(raw, target)
    return {"path": target, "encoding": used, "bytes": len(raw),
            "tables": {name: len(t.rows) for name, t in doc.tables.items()},
            "validation": validate_document(doc, brief=True)}


def split_document(doc: XerDocument, output_dir: str, overwrite: bool = False,
                   include_baselines: bool = True) -> list[tuple[str, dict[str, Any]]]:
    folder = os.path.abspath(output_dir)
    os.makedirs(folder, exist_ok=True)
    table = doc.table("PROJECT")
    live = [str(table.value(r, "proj_short_name")) for r in table.rows
            if table.value(r, "project_flag") != "N"]
    if not live:
        raise XerWorkspaceError(_t("The XER has no live projects to split."))
    written = []
    used_names: set[str] = set()
    for name in live:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "project"
        candidate = safe
        if candidate.casefold() in used_names:
            candidate += "_" + str(len(used_names) + 1)
        used_names.add(candidate.casefold())
        path = os.path.join(folder, candidate + ".xer")
        if os.path.exists(path) and not overwrite:
            raise XerWorkspaceError(_t("{path} already exists: pass overwrite=True to replace it.", path=path))
        one, report = filter_document(doc, [name], include_baselines=include_baselines)
        info = write_document(one, path, encoding="auto", overwrite=overwrite)
        info.update(project=name, filter=report)
        written.append((path, info))
    return written
