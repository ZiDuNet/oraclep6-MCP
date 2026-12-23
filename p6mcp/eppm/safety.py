"""Write safety of a P6 EPPM server profile (docs/EPPM_PLAN.md section 17).

Every server profile carries a write scope and three limits. They are optional keys of the entry in
`eppm_profiles`; an entry without them (every profile saved before they existed) gets the defaults below. They are
checked twice: when an edit tool is called on the working copy (the scope of that tool) and again when
`p6_eppm_push` plans its calls (scope, deletions, number of calls and projects), so a limit lowered after the
edits were made still holds at the push.

  write_scope            plan (default), extended or admin:
    plan       WBS nodes, activities, relationships, resource assignments, activity details (steps, notebook
               notes, expenses) and the server schedule.
    extended   also user defined fields, activity codes, schedule options, calendars, baselines and the
               out-of-sequence fix.
    admin      also enterprise resources, EPS nodes, deleting a project and an XER import that replaces data.
  allow_delete           False (default): a push that deletes an activity or a WBS node (the high risk of its
                         risk summary) is refused.
  max_changes_per_push   200 (default): the most REST calls one push may send.
  allowed_projects       [] (default = every pulled project): Project IDs a push may touch.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from p6mcp.messages import Msg, _t

SCOPES = ("plan", "extended", "admin")
DEFAULT_SCOPE = "plan"
DEFAULT_MAX_CHANGES = 200
MAX_CHANGES_LIMIT = 10000
# settings of a server profile that are not connection settings (changing one keeps the tested connection)
SAFETY_KEYS = ("write_scope", "allow_delete", "max_changes_per_push", "allowed_projects")
# tools that need more than the plan scope on a P6 EPPM working copy (p6mcp.registry._before_call refuses them)
TOOL_SCOPE = {
    "p6_update_udfs": "extended",
    "p6_update_activity_codes": "extended",
    "p6_set_schedule_options": "extended",
    "p6_fix_out_of_sequence": "extended",
    "p6_update_calendar": "extended",
    "p6_create_baseline": "extended",
    "p6_set_baseline": "extended",
    "p6_create_resource": "admin",
    "p6_create_eps": "admin",
    "p6_delete_project": "admin",
    "p6_import_xer": "admin",
}
# the scope a changed table needs (a change carries the tools that made it as well: need_of takes the higher)
TABLE_SCOPE = {"UDFVALUE": "extended", "TASKACTV": "extended", "CALENDAR": "extended", "BASELINE": "extended",
               "PROJPROP": "extended", "RSRC": "admin", "EPS": "admin", "PROJECT": "admin"}


def rank(scope: str) -> int:
    return SCOPES.index(scope) if scope in SCOPES else 0


def higher(a: str, b: str) -> str:
    return a if rank(a) >= rank(b) else b


def scope_of(profile: dict) -> str:
    s = profile.get("write_scope", DEFAULT_SCOPE)
    return s if s in SCOPES else DEFAULT_SCOPE


def limits(profile: dict) -> dict[str, Any]:
    """The effective write safety of a server profile (the defaults for keys the entry does not have)."""
    mx = profile.get("max_changes_per_push", DEFAULT_MAX_CHANGES)
    if not isinstance(mx, int) or isinstance(mx, bool) or mx < 1:
        mx = DEFAULT_MAX_CHANGES
    proj = [str(x) for x in profile.get("allowed_projects") or [] if str(x).strip()]
    return {"write_scope": scope_of(profile), "allow_delete": profile.get("allow_delete") is True,
            "max_changes_per_push": mx, "allowed_projects": proj}


def need_of(change: dict) -> str:
    """The write scope one planned call needs: the higher of its table's and the tools that made the change."""
    need = TABLE_SCOPE.get(str(change.get("table") or ""), DEFAULT_SCOPE)
    for t in change.get("tools") or ():
        need = higher(need, TOOL_SCOPE.get(str(t), DEFAULT_SCOPE))
    return need


def deletes(calls: Iterable[dict]) -> list[dict]:
    """The calls of a planned push that delete an object (the high risk of its risk summary)."""
    return [x for x in calls if x.get("risk") == "high"]


def confirm_suffix(calls: Iterable[dict]) -> str:
    """What a push that deletes objects adds to its confirmation text: ' AND DELETE <n>' (else '')."""
    n = len(deletes(calls))
    return f" AND DELETE {n}" if n else ""


def _examples(labels: list[str], most: int = 3) -> str:
    shown = ", ".join(labels[:most])
    return shown + (f" ... (+{len(labels) - most})" if len(labels) > most else "")


def edit_refusal(profile: dict, tool: str) -> Optional[Msg]:
    """Why this edit tool may not run on the working copy of this server (None: it may)."""
    need = TOOL_SCOPE.get(tool)
    if need is None:
        return None
    have = limits(profile)["write_scope"]
    if rank(need) <= rank(have):
        return None
    return _t("{tool} needs the {need} write scope on this P6 EPPM server, which is set to {have}. In PrimaPilot "
              "Settings (Database) raise the write scope of the server, or make this change in P6 EPPM and pull "
              "again.", tool=tool, need=need, have=have)


def push_refusals(profile: dict, calls: list[dict], projects: Iterable[str] = ()) -> list:
    """Why the planned calls of a push may not be sent to this server (empty: they may)."""
    lim = limits(profile)
    have = lim["write_scope"]
    out = []
    above: dict[str, list[str]] = {}
    for x in calls:
        need = need_of(x["change"])
        if rank(need) > rank(have):
            above.setdefault(need, []).append(x.get("label") or x["table"])
    for need in SCOPES:
        if need in above:
            labels = above[need]
            out.append(_t("{n} change(s) need the {need} write scope, which this server is set to {have}: {examples}. "
                          "Raise the write scope of the server in PrimaPilot Settings (Database), or discard them.",
                          n=len(labels), need=need, have=have, examples=_examples(labels)))
    gone = deletes(calls)
    if gone and not lim["allow_delete"]:
        out.append(_t("the push deletes {n} object(s) ({examples}) and deleting is turned off for this server "
                      "(allow_delete is false): turn it on in PrimaPilot Settings (Database) if these deletions are "
                      "intended, or discard them.", n=len(gone),
                      examples=_examples([str(x.get("label") or x["table"]) for x in gone])))
    if len(calls) > lim["max_changes_per_push"]:
        out.append(_t("the push has {n} calls and this server allows at most {max} per push (max_changes_per_push): "
                      "push in smaller batches (edit, push, edit, push) or raise the limit in PrimaPilot Settings "
                      "(Database).", n=len(calls), max=lim["max_changes_per_push"]))
    allowed = {x.lower() for x in lim["allowed_projects"]}
    if allowed:
        bad = [p for p in projects if str(p).lower() not in allowed]
        if bad:
            out.append(_t("this server pushes only the projects in allowed_projects, and {names} is not one of them: "
                          "add the Project ID in PrimaPilot Settings (Database), or discard the changes.",
                          names=", ".join(bad)))
    return out


def report(profile: dict, calls: list[dict]) -> dict[str, Any]:
    """The write safety of a server and what the planned calls would need, for the push dry run."""
    lim = limits(profile)
    need = DEFAULT_SCOPE
    for x in calls:
        need = higher(need, need_of(x["change"]))
    return {"write_scope": lim["write_scope"], "needed_scope": need, "allow_delete": lim["allow_delete"],
            "max_changes_per_push": lim["max_changes_per_push"], "allowed_projects": lim["allowed_projects"],
            "deletes": len(deletes(calls))}
