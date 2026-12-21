"""Editable XER workspace tools.

The tools in this module operate on XER documents directly.  They do not
import data into a P6 database, and every confirmed edit is written to a
private workspace first.  A separate write produces the final XER.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Optional

from p6mcp import xer_workspace
from p6mcp.registry import Limit, Offset, RowFields, XerEdits, XerEncoding, XerTransformMode, XerWorkspaceId, _plan_gate, _tool
from p6mcp.messages import _join, _t



def _invalid_text(report: dict) -> str:
    return _t("XER validation failed ({n} errors): {checks}.",
              n=report["error_count"], checks=_join(", ", [f"{x['check']} {x['count']}" for x in report["errors"]]))


def _source_documents(sources: list[str]) -> tuple[list[xer_workspace.XerDocument], list[str]]:
    docs, digests = [], []
    for source in sources:
        if xer_workspace.WORKSPACE_RE.fullmatch(source):
            doc, manifest = xer_workspace.load_workspace(source)
            raw, _ = doc.to_bytes(manifest.get("encoding"))
            digests.append("workspace:" + hashlib.sha256(raw).hexdigest())
        else:
            path = os.path.abspath(source)
            doc = xer_workspace.read_document(path)
            with open(path, "rb") as fh:
                digests.append(hashlib.sha256(fh.read()).hexdigest())
        docs.append(doc)
    return docs, digests


def _safe_project_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "project"


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_xer_open(path: str, encoding: Optional[XerEncoding] = None) -> dict:
    """Open an XER in an editable workspace and return a reusable workspace_id.

    The source file is copied, never changed.  The reply includes encoding, table row counts, unknown-record count and
    a brief structural validation.  Use p6_xer_tables to inspect raw rows, p6_xer_edit to change the workspace, and
    p6_xer_write to create a new XER.  Workspaces persist across restarts until p6_xer_close."""
    return xer_workspace.open_workspace(path, None if encoding in (None, "auto") else encoding)


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_xer_tables(workspace_id: XerWorkspaceId, table: Optional[str] = None, fields: Optional[RowFields] = None,
                  offset: Offset = 0, limit: Limit = 50) -> dict:
    """List the tables of an editable XER, or page raw rows from one table.

    Without table: table name, source name, row count and field count.  With table: fields and decoded rows.  Unknown
    and future P6 tables are available exactly like known tables.  fields= keeps only the named columns."""
    doc, manifest = xer_workspace.load_workspace(workspace_id)
    if not table:
        return {"workspace_id": workspace_id, "source": manifest.get("source_path"),
                **xer_workspace.table_inventory(doc)}
    return {"workspace_id": workspace_id, **xer_workspace.raw_table(doc, table, fields, offset, limit)}


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_xer_validate(workspace_id: XerWorkspaceId) -> dict:
    """Run structural validation on an editable XER workspace.

    Reports missing project headers, malformed records, duplicate P6 primary keys, and the import pre-flight checks
    for each project.  A valid file has error_count 0.  Warnings describe unusual but importable data."""
    doc, manifest = xer_workspace.load_workspace(workspace_id)
    return {"workspace_id": workspace_id, "source": manifest.get("source_path"),
            "encoding": manifest.get("encoding"), **xer_workspace.validate_document(doc)}


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_xer_close(workspace_id: XerWorkspaceId) -> dict:
    """Close and remove a private editable XER workspace.  The source XER and existing output files stay unchanged."""
    return xer_workspace.close_workspace(workspace_id)


@_tool(annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def p6_xer_edit(workspace_id: XerWorkspaceId, operations: XerEdits, confirm: bool = False) -> dict:
    """Edit activities, links and assignments inside an XER workspace.

    operations are applied in order and all or nothing.  Actions:
    update_activity {project, task_code, changes}: user-editable activity fields;
    set_progress {project, task_code, status_code, act_start_date, act_end_date, remain_drtn_hr_cnt, phys_complete_pct};
    add_activity {project, task_code, task_name, wbs or wbs_id, duration_hours, task_type, calendar_id};
    delete_activity {project, task_code}: deletes the activity and related rows;
    add_relationship {project, predecessor, successor, rel_type, lag_hours};
    update_relationship {project, predecessor, successor, rel_type, new_type, lag_hours};
    delete_relationship {project, predecessor, successor, rel_type};
    update_assignment {project, task_code, resource, changes} or delete_assignment {project, task_code, resource}.

    The dry run validates the complete result but leaves the workspace unchanged.  A confirmed call saves the validated
    workspace and records the before/after changes.  The source XER is never modified; call p6_xer_write afterwards."""
    doc, manifest = xer_workspace.load_workspace(workspace_id)
    edited, changes = xer_workspace.apply_edits(doc, operations)
    validation = xer_workspace.validate_document(edited)
    plan = [{"workspace_id": workspace_id, "source": manifest.get("source_path"), "changes": changes}]
    mismatch = _plan_gate(plan, confirm)
    base = {"workspace_id": workspace_id, "changes": changes, "validation": validation}
    if not validation["valid"]:
        return {**base, "dry_run": not confirm, "applied": False, "would_refuse": True,
                "refuse_reasons": [_invalid_text(validation)]}
    if not confirm:
        return {**base, "dry_run": True, "would_do": [_t(
            "Apply {n} XER edits to workspace {workspace_id}", n=len(changes), workspace_id=workspace_id)]}
    if mismatch:
        return {**base, "applied": False, "error": mismatch}
    xer_workspace.save_workspace(workspace_id, edited, manifest, changes)
    return {**base, "applied": True}


@_tool(annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def p6_xer_write(workspace_id: XerWorkspaceId, path: str, encoding: XerEncoding = "auto",
                 overwrite: bool = False, confirm: bool = False) -> dict:
    """Write an editable XER workspace to a new .xer file.

    Validation must pass.  encoding='auto' keeps the source encoding when all text fits, otherwise writes UTF-8.
    An existing output is refused unless overwrite=True.  The dry run reports the destination and row counts."""
    doc, manifest = xer_workspace.load_workspace(workspace_id)
    validation = xer_workspace.validate_document(doc)
    target = os.path.abspath(path)
    exists = os.path.exists(target)
    reasons = []
    if not validation["valid"]:
        reasons.append(_invalid_text(validation))
    if exists and not overwrite:
        reasons.append(_t("{path} already exists: pass overwrite=True to replace it.", path=target))
    plan = [{"workspace_id": workspace_id, "output": target, "encoding": encoding, "overwrite": overwrite,
             "rows": {name: len(t.rows) for name, t in doc.tables.items()}}]
    mismatch = _plan_gate(plan, confirm)
    base = {"workspace_id": workspace_id, "path": target, "validation": validation,
            "rows": {name: len(t.rows) for name, t in doc.tables.items()}}
    if reasons:
        return {**base, "dry_run": not confirm, "applied": False, "would_refuse": True, "refuse_reasons": reasons}
    if not confirm:
        return {**base, "dry_run": True, "would_do": [_t(
            "Write workspace {workspace_id} to {path}", workspace_id=workspace_id, path=target)]}
    if mismatch:
        return {**base, "applied": False, "error": mismatch}
    written = xer_workspace.write_document(doc, target, encoding, overwrite)
    return {**base, **written, "applied": True}


@_tool(annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def p6_xer_transform(sources: list[str], mode: XerTransformMode, output: str,
                     projects: Optional[list[str]] = None, wbs_ids: Optional[list[int]] = None,
                     include_baselines: bool = True, overwrite: bool = False, confirm: bool = False) -> dict:
    """Merge, filter or split XER files without importing them.

    sources: XER paths or editable workspace ids.  mode='merge' combines two or more files; colliding P6 primary keys
    are remapped together with their foreign keys, and the report lists added, duplicate and remapped rows.
    mode='filter' writes the projects named in projects,
    optionally with only the WBS subtrees named by numeric wbs_ids.  mode='split' writes one XER per live project under
    the output folder.  Baselines of selected projects follow when include_baselines=True.  All outputs are validated
    before any file is written; an existing output is refused unless overwrite=True."""
    docs, digests = _source_documents(sources)
    outputs: list[tuple[str, xer_workspace.XerDocument, dict]] = []
    common: dict = {"sources": sources, "source_digests": digests, "mode": mode}
    if mode == "merge":
        merged, report = xer_workspace.merge_documents(docs)
        outputs.append((os.path.abspath(output), merged, report))
    elif mode == "filter":
        if len(docs) != 1:
            raise xer_workspace.XerWorkspaceError(_t("Filtering needs exactly one XER source."))
        if not projects:
            raise xer_workspace.XerWorkspaceError(_t("Filtering needs at least one Project ID in projects."))
        filtered, report = xer_workspace.filter_document(docs[0], projects, wbs_ids or (), include_baselines)
        outputs.append((os.path.abspath(output), filtered, report))
    else:
        if len(docs) != 1:
            raise xer_workspace.XerWorkspaceError(_t("Splitting needs exactly one XER source."))
        table = docs[0].table("PROJECT")
        live = [str(table.value(r, "proj_short_name")) for r in table.rows
                if table.value(r, "project_flag") != "N"]
        if not live:
            raise xer_workspace.XerWorkspaceError(_t("The XER has no live projects to split."))
        folder = os.path.abspath(output)
        used: set[str] = set()
        for name in live:
            base = _safe_project_name(name)
            candidate = base
            if candidate.casefold() in used:
                candidate += "_" + str(len(used) + 1)
            used.add(candidate.casefold())
            one, report = xer_workspace.filter_document(docs[0], [name], include_baselines=include_baselines)
            report["project"] = name
            outputs.append((os.path.join(folder, candidate + ".xer"), one, report))
    reasons = []
    plans = []
    for target, doc, _report in outputs:
        validation = xer_workspace.validate_document(doc)
        report["validation"] = validation
        if not validation["valid"]:
            reasons.append(_t("{path}: {reason}", path=target, reason=_invalid_text(validation)))
        if os.path.exists(target) and not overwrite:
            reasons.append(_t("{path} already exists: pass overwrite=True to replace it.", path=target))
        plans.append({"output": target, "rows": {name: len(t.rows) for name, t in doc.tables.items()},
                      "report": report})
    plan = [{**common, "outputs": plans}]
    mismatch = _plan_gate(plan, confirm)
    result = {**common, "outputs": [{"path": target, **report} for target, _doc, report in outputs],
              "validation": {"valid": not reasons, "errors": reasons}}
    if reasons:
        return {**result, "dry_run": not confirm, "applied": False, "would_refuse": True, "refuse_reasons": reasons}
    if not confirm:
        return {**result, "dry_run": True, "would_do": [_t(
            "Write {n} XER file(s) with mode {mode}", n=len(outputs), mode=mode)]}
    if mismatch:
        return {**result, "applied": False, "error": mismatch}
    written = []
    for target, doc, _report in outputs:
        if mode == "split":
            folder = os.path.dirname(target)
            os.makedirs(folder, exist_ok=True)
        written.append(xer_workspace.write_document(doc, target, "auto", overwrite))
    return {**result, "written": written, "applied": True}
