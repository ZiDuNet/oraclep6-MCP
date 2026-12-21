"""Calendar arithmetic tools beyond the calendar list and quality check."""

from __future__ import annotations

from typing import Union

from p6mcp.core import calendar as _calendar
from p6mcp.core.db import _connect
from p6mcp.registry import DateStr, _tool


CalendarRef = Union[int, str]


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_calendar_workdays(calendar: CalendarRef, start: DateStr, end: DateStr) -> dict:
    """Count working days and hours on a P6 calendar between two dates, inclusive.

    calendar accepts a clndr_id or an exact calendar name.  Both endpoints are included, and
    holidays, inherited exceptions and partial shifts are honoured.  Use p6_list_calendars to
    discover calendar names and ids."""
    con = _connect()
    try:
        return _calendar.calendar_workdays(con, calendar, start, end)
    finally:
        con.close()


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_calendar_add_workdays(calendar: CalendarRef, start: DateStr, days: int) -> dict:
    """Return the date reached after consuming working days on a P6 calendar.

    P6 convention: one working day starting on a working day finishes on that same day.  A
    non-working start advances to the first working day.  days=0 returns the start date.
    The reply includes the result date, elapsed calendar days and whether the start worked."""
    con = _connect()
    try:
        return _calendar.calendar_add_workdays(con, calendar, start, days)
    finally:
        con.close()


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_calendar_is_working_day(calendar: CalendarRef, date: DateStr) -> dict:
    """Check whether a date is a working day and show its shifts, hours and plain reason.

    calendar accepts a clndr_id or exact name.  Exception dates inherited from a base calendar
    are identified separately from ordinary non-working weekdays."""
    con = _connect()
    try:
        return _calendar.calendar_is_working_day(con, calendar, date)
    finally:
        con.close()


@_tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def p6_compare_calendars(calendar_a: CalendarRef, calendar_b: CalendarRef) -> dict:
    """Compare two P6 calendars' work weeks, hours and exception dates.

    Returns workweek differences, exceptions unique to each calendar, shared exceptions whose
    hours differ, and whether the calendars are identical.  Either argument may be a clndr_id
    or an exact calendar name."""
    con = _connect()
    try:
        return _calendar.compare_calendars(con, calendar_a, calendar_b)
    finally:
        con.close()
