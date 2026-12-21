"""Schedule diagram tools: Mermaid Gantt, Graphviz DOT and an iCalendar milestone feed."""

from __future__ import annotations

from typing import Optional

from p6mcp.core import diagrams
from p6mcp.registry import ActivityIds, DiagramFormat, ProjectId, _tool


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_render_diagram(format: DiagramFormat, project: ProjectId, activities: Optional[ActivityIds] = None,
                      include_completed: bool = True, max_items: int = 100, group_by_wbs: bool = True) -> dict:
    """Render a schedule diagram from the dates P6 stored. Read only: it never runs F9.

    format: mermaid_gantt (a Gantt chart grouped by WBS), graphviz_dot (an activity-on-node network
    with the project relationships), or icalendar (an RFC 5545 feed of milestones).  project is a
    Project ID.  activities limits the chart to the named Activity IDs.  max_items caps the rows and
    the reply reports truncation.  The stored dates are shown as they are, without recomputing the
    schedule, and the text is escaped for the target syntax."""
    return diagrams.render(format, project, activities, include_completed, max_items, group_by_wbs)


@_tool(annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def p6_export_diagram(format: DiagramFormat, project: ProjectId, path: str,
                      activities: Optional[ActivityIds] = None, include_completed: bool = True,
                      max_items: int = 100, group_by_wbs: bool = True, overwrite: bool = False) -> dict:
    """Write a schedule diagram to a file: Mermaid .mmd, Graphviz .dot or iCalendar .ics.

    The file is written under the extension of the format; an existing file is refused unless
    overwrite=True.  The same renderer as p6_render_diagram is used and the reply reports the path,
    bytes, row counts and truncation."""
    return diagrams.export(format, project, path, activities, include_completed, max_items, group_by_wbs, overwrite)
