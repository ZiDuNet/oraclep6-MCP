"""Database-free P6 metadata and field-explanation tools."""

from __future__ import annotations

from typing import Optional

from p6mcp.core import metadata
from p6mcp.registry import _tool


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_explain_field(table: str, field: str) -> dict:
    """Explain a P6 table column in plain language.

    Returns the curated or inferred description, parsed type, units and enum values when
    applicable.  Unknown fields are marked inferred=true.  No database is required."""
    return metadata.explain_field(table, field)


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_enum_values(enum_name: Optional[str] = None) -> dict:
    """Return P6 enum codes and human labels, or every known vocabulary when enum_name is omitted.

    Examples: task_type, status_code, cstr_type, pred_type, rsrc_type, duration_type,
    complete_pct_type, critical_path_type, clndr_type, wbs_status, ev_compute_type,
    udf_data_type."""
    return metadata.enum_values(enum_name)


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_data_dictionary() -> dict:
    """Return the curated P6 data dictionary: table purposes, field meanings, enums and naming conventions.

    This is a database-free reference for interpreting raw P6 tables and XER columns."""
    return metadata.dictionary()
