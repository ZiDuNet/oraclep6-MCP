"""Read-only resource, cost, enterprise and activity-context catalog tools."""

from __future__ import annotations

from typing import Optional

from p6mcp.core import catalog
from p6mcp.registry import (
    ActivityContextSubject, CostCatalogSubject, EnterpriseCatalogSubject, Limit, Offset, ProjectId,
    ResourceCatalogSubject, _tool,
)


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_resource_catalog(subject: ResourceCatalogSubject = "resources", search: Optional[str] = None,
                        rsrc_type: Optional[str] = None, active_only: bool = False,
                        offset: Offset = 0, limit: Limit = 100) -> dict:
    """Browse P6 resource dictionaries and their history.

    subject: resources (RSRC, including parent role and calendar), roles (ROLES),
    resource_rates (RSRCRATE), role_rates (ROLERATE), resource_curves (RSRCCURV / RSRCCURVDATA),
    resource_codes / role_codes (code types, values and assignment count), role_limits (ROLELIMIT),
    shifts (SHIFT with SHIFTPER periods).  search filters names; rsrc_type and active_only
    apply to resources.  Returns a paged envelope with subject and total.  Missing optional tables
    are reported as empty rather than failing a database; credential-like columns are never returned."""
    return catalog.resource_catalog(subject, search=search, rsrc_type=rsrc_type, active_only=active_only,
                                    offset=offset, limit=limit)


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_cost_catalog(subject: CostCatalogSubject = "cost_accounts", project: Optional[ProjectId] = None,
                    search: Optional[str] = None, offset: Offset = 0, limit: Limit = 100) -> dict:
    """Browse P6 cost structures and stored actuals.

    subject: cost_accounts (ACCOUNT tree), financial_periods (FINDATES), task_period_actuals (TASKFIN),
    assignment_period_actuals (TRSRCFIN), or cost_by_account (PROJCOST totals by account and project).
    project narrows project-scoped subjects; search filters codes, names and document text.  Results are
    paged and read-only; absent optional tables return an empty catalog with a note."""
    return catalog.cost_catalog(subject, project=project, search=search, offset=offset, limit=limit)


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_enterprise_catalog(subject: EnterpriseCatalogSubject = "currencies", project: Optional[ProjectId] = None,
                         search: Optional[str] = None, offset: Offset = 0, limit: Limit = 100) -> dict:
    """Browse P6 enterprise dictionaries.

    subject: currencies (CURRTYPE), units_of_measure (UMEASURE), obs (OBS), shifts (SHIFT),
    project_codes (PCATTYPE / PCATVAL), wbs_budgets (WBSBUDG), wbs_notes (WBSMEMO), or
    wbs_steps (WBSSTEP).  project filters WBS subjects.  Returns paged rows; optional missing tables
    yield an empty result with a note instead of a hard failure."""
    return catalog.enterprise_catalog(subject, project=project, search=search, offset=offset, limit=limit)


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_activity_context(subject: ActivityContextSubject = "documents", project: Optional[ProjectId] = None,
                        search: Optional[str] = None, offset: Offset = 0, limit: Limit = 100) -> dict:
    """Browse documents, feedback and constraints attached to activities.

    subject: documents (DOCUMENT and task links), feedback (TASKFDBK), or constraints (TASK primary and
    secondary constraints).  Constraint rows add a label, hard/soft classification and a
    stale_before_data_date flag.  project and search narrow the result; large text is capped and
    credential-like columns are omitted."""
    return catalog.activity_context(subject, project=project, search=search, offset=offset, limit=limit)
