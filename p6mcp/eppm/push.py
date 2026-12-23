"""Push of the pending changes of a working copy to the P6 EPPM server (docs/EPPM_PLAN.md section 4).

What is sent, as measured on P6 EPPM 25.12 and on the 25.x test server (docs/EPPM_PLAN.md section 14):
- WBS nodes: POST /wbs (a new node), PUT /wbs (edited Code, Name, SequenceNumber, or ParentObjectId for a move),
  DELETE /wbs?ObjectId= (an empty node: the server deletes a node's children with it, so the plan refuses while
  the server still has child nodes or activities in it that this push does not itself remove first; children are
  deleted before their parent);
- activities: PUT /activity (edited fields, a WBS move), POST /activity (a new activity), DELETE /activity
  (a deleted activity, with what P6 hangs on it);
- relationships: POST, PUT and DELETE /relationship;
- resource assignments: PUT /resourceAssignment (units, another resource or role), POST /resourceAssignment (a new
  assignment), DELETE /resourceAssignment (a deleted assignment);
- activity details, which P6 never reschedules from: steps (POST, PUT, DELETE /activityStep: Name, SequenceNumber,
  Weight, PercentComplete as a fraction 0..1 of the working copy's complete_pct 0..100, IsCompleted, Description),
  notebooks (POST, PUT, DELETE /activityNote: the topic's ObjectId and Note) and expenses (POST, PUT, DELETE
  /activityExpense: ExpenseItem, category, planned / actual / remaining cost and units, price per unit, unit,
  accrual, auto-compute actuals, vendor, document number, description);
- activity UDF values (POST, PUT /udfValue with UDFTypeObjectId, ForeignObjectId and the value field of the UDF's
  data type: Text, Double, Integer, Cost, StartDate, FinishDate or Indicator; a cleared value is DELETE /udfValue
  with a body of [{UDFTypeObjectId, ForeignObjectId}]) and activity code values (POST /activityCodeAssignment with
  ActivityObjectId and ActivityCodeObjectId; a replaced value is PUT with the code type's ObjectId as well; a
  cleared value is DELETE /activityCodeAssignment with a body of [{ActivityObjectId,
  ActivityCodeTypeObjectId}]). Neither entity has an ObjectId: the server answers a creation with the created
  object, and the working copy already keys them by (udf_type_id, fk_id) and (task_id, actv_code_type_id).
  docs/EPPM_PLAN.md section 18.
- project schedule options (PUT /scheduleOptions, the signed-in user's row of the project: array body with
  ProjectObjectId and UserObjectId (ints) and the changed fields only, a flag as a JSON boolean, a number as a
  number, a total float type / lag calendar / out-of-sequence rule as the text the GET answers, the key activity
  as its ObjectId with 0 = none; risk medium, reschedules the server dates on the next F9) and out-of-sequence
  fixes (ordinary relationship edits, PUT /relationship). docs/EPPM_PLAN.md section 19.
What P6 recalculates itself from those (costs of an assignment after a reprice, unit rollups of an activity) is not
sent. The server has no optimistic lock (a stale LastUpdateDate is accepted), so the conflict check is ours: each
object is read live just before the push and compared with the value pulled:
  live = pulled -> the call is sent; live = local -> already done (nothing sent); else -> conflict, and the whole
  push is refused until the user pulls again (or drops the local change).
REST has no transaction: the calls go in a fixed order (relationship and assignment deletes, WBS creations,
activity updates and creations, relationship creations and updates, assignment creations and updates, WBS
updates, activity deletes, WBS deletes), one object per call, and the first failure stops the push. A journal line
per call (`push_<stamp>.jsonl` beside the working copy)
records what reached the server; a new push sends the rest, since the pushed edits no longer count as pending.
An object added locally carries a local id (store.LOCAL_ID_BASE). The server answers its creation with the new
ObjectId; later calls of the same push that name it (a relationship or an assignment of the new activity) are sent
with the server's id (a WBS node of a new activity, the parent of a new child node or WBS move), and remap()
writes the server ids into the working copy once the push is done.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Optional

from p6mcp.eppm import mapping
from p6mcp.messages import _join, _t

# the order of the calls: deletes that free logic and units first, then edits, creations, the activity details
# (after the activities they belong to exist on the server), and activity deletes last
ORDER = (("TASKPRED", "delete"), ("TASKRSRC", "delete"), ("PROJWBS", "create"), ("TASK", "update"),
         ("TASK", "create"), ("TASKPROC", "create"), ("TASKPROC", "update"), ("TASKPROC", "delete"),
         ("TASKMEMO", "create"), ("TASKMEMO", "update"), ("TASKMEMO", "delete"),
         ("PROJCOST", "create"), ("PROJCOST", "update"), ("PROJCOST", "delete"),
         ("UDFVALUE", "update"), ("UDFVALUE", "delete"), ("TASKACTV", "update"), ("TASKACTV", "delete"),
         ("PROJPROP", "update"),
         ("TASKPRED", "create"), ("TASKPRED", "update"), ("TASKRSRC", "create"),
         ("TASKRSRC", "update"), ("PROJWBS", "update"), ("TASK", "delete"), ("PROJWBS", "delete"))
ENTITY = {"TASK": "activity", "TASKPRED": "relationship", "TASKRSRC": "resourceAssignment", "PROJWBS": "wbs",
          "TASKPROC": "activityStep", "TASKMEMO": "activityNote", "PROJCOST": "activityExpense",
          "UDFVALUE": "udfValue", "TASKACTV": "activityCodeAssignment", "PROJPROP": "scheduleOptions"}
# the entities whose objects have no ObjectId: keyed by their two ids instead, created with the created object as
# the answer, deleted with a body of keys (docs/EPPM_PLAN.md section 18)
KEYED = ("UDFVALUE", "TASKACTV")
# the entities read live by ObjectId (the others: _live_keyed)
OBJ_TABLES = ("TASK", "TASKPRED", "TASKRSRC", "PROJWBS", "TASKPROC", "TASKMEMO", "PROJCOST")
# Activity details: the REST fields and kinds of a step, a notebook note and an expense (the kinds the conflict
# check converts the server's text values with; as in mapping.ACTIVITY: REST field, column, kind)
STEP = (("ObjectId", "proc_id", "id"), ("ActivityObjectId", "task_id", "id"), ("Name", "proc_name", "text"),
        ("Description", "proc_descr", "text"), ("SequenceNumber", "seq_num", "int"), ("Weight", "proc_wt", "num"),
        ("PercentComplete", "complete_pct", "num"), ("IsCompleted", "complete_flag", "flag"))
NOTE = (("ObjectId", "memo_id", "id"), ("ActivityObjectId", "task_id", "id"),
        ("NotebookTopicObjectId", "memo_type_id", "id"), ("Note", "task_memo", "text"))
EXPENSE = (("ObjectId", "cost_item_id", "id"), ("ActivityObjectId", "task_id", "id"),
           ("ExpenseItem", "cost_name", "text"), ("ExpenseCategoryObjectId", "cost_type_id", "id"),
           ("PlannedCost", "target_cost", "num"), ("ActualCost", "act_cost", "num"),
           ("RemainingCost", "remain_cost", "num"), ("PlannedUnits", "target_qty", "num"),
           ("UnitOfMeasure", "qty_name", "text"), ("PricePerUnit", "cost_per_qty", "num"),
           ("AccrualType", "cost_load_type", "text"), ("AutoComputeActuals", "auto_compute_act_flag", "flag"),
           ("Vendor", "vendor_name", "text"), ("DocumentNumber", "po_number", "text"),
           ("ExpenseDescription", "cost_descr", "text"))
SPEC = {"TASK": mapping.ACTIVITY, "TASKPRED": mapping.RELATIONSHIP, "TASKRSRC": mapping.ASSIGNMENT,
        "PROJWBS": mapping.WBS, "TASKPROC": STEP, "TASKMEMO": NOTE, "PROJCOST": EXPENSE}
# activity detail tables: their calls never move a date (P6 does not reschedule from them)
DETAIL_TABLES = ("TASKPROC", "TASKMEMO", "PROJCOST")
# activity UDF values and activity code values: likewise no call moves a date
VALUE_TABLES = ("UDFVALUE", "TASKACTV")
# UDF values, measured on P6 EPPM 25.12 (docs/EPPM_PLAN.md section 18): the working copy's UDFTYPE.logical_data_type
# picks the REST value field and the UDFVALUE column that holds the value
UDF_VALUE = {"FT_TEXT": ("Text", "udf_text", "text"), "FT_STATICTYPE": ("Indicator", "udf_text", "indicator"),
             "FT_START_DATE": ("StartDate", "udf_date", "date"), "FT_END_DATE": ("FinishDate", "udf_date", "date"),
             "FT_INT": ("Integer", "udf_number", "int"), "FT_FLOAT_2_DECIMALS": ("Double", "udf_number", "num"),
             "FT_MONEY": ("Cost", "udf_number", "num")}
# the indicator icons: the working copy keeps UDF_G1..UDF_G4, the REST API its colour; 'None' is no icon (a pull
# gives the row's value NULL). Measured on the test server: Red -> UDF_G1, Yellow -> UDF_G2, Green -> UDF_G3,
# Blue -> UDF_G4; UDF_G0 has no REST value and is refused by the plan.
UDF_IND_REST = {"UDF_G1": "Red", "UDF_G2": "Yellow", "UDF_G3": "Green", "UDF_G4": "Blue"}
UDF_IND_LOCAL = {"red": "UDF_G1", "yellow": "UDF_G2", "green": "UDF_G3", "blue": "UDF_G4"}
# the udfValue fields the conflict check reads back (besides the UDF type and the activity)
UDF_FIELDS = ("UDFTypeObjectId", "ForeignObjectId", "ProjectObjectId", "Text", "Double", "Integer", "Cost",
              "StartDate", "FinishDate", "Indicator", "CodeValue")
# the activityCodeAssignment fields the conflict check reads back
ACTV_FIELDS = ("ActivityObjectId", "ActivityCodeTypeObjectId", "ActivityCodeObjectId", "ActivityCodeValue",
               "ActivityCodeTypeName")
# schedule options, measured on P6 EPPM 25.12 (docs/EPPM_PLAN.md section 19): the working copy's PROJPROP
# 'scheduling' options and what PUT /scheduleOptions takes for them. local option -> (REST field, kind).
SCHED_OPT = {
    "sched_open_critical_flag": ("MakeOpenEndedActivitiesCritical", "flag"),
    "sched_lag_early_start_flag": ("StartToStartLagCalculationType", "flag"),
    "sched_use_expect_end_flag": ("UseExpectedFinishDates", "flag"),
    "sched_use_project_end_date_for_float": ("CalculateFloatBasedOnFinishDate", "flag"),
    "enable_multiple_longest_path_calc": ("MultipleFloatPathsEnabled", "flag"),
    "use_total_float_multiple_longest_paths": ("MultipleFloatPathsUseTotalFloat", "flag"),
    "level_all_rsrc_flag": ("LevelAllResources", "flag"),
    "level_within_float_flag": ("LevelWithinFloat", "flag"),
    "level_keep_sched_date_flag": ("PreserveScheduledEarlyAndLateDates", "flag"),
    "level_outer_assign_flag": ("IncludeExternalResAss", "flag"),
    "max_multiple_longest_path": ("MaximumMultipleFloatPaths", "int"),
    "level_float_thrs_cnt": ("MinFloatToPreserve", "int"),
    "level_over_alloc_pct": ("OverAllocationPercentage", "num"),
    "level_outer_assign_priority": ("ExternalProjectPriorityLimit", "int"),
    "sched_outer_depend_type": ("IgnoreOtherProjectRelationships", "outer"),
    "sched_float_type": ("ComputeTotalFloatType", "float_type"),
    "sched_calendar_on_relationship_lag": ("RelationshipLagCalendar", "lag_cal"),
    "key_activity_for_multiple_longest_paths": ("MultipleFloatPathsEndingActivityObjectId", "key_activity"),
}
# the two local flags behind one REST field; (Y, N) retained logic, (N, Y) progress override, (N, N) actual dates.
# Both Y is a state P6 25.12 stores (parity case prg-oos-both) but REST takes none of the three texts for it.
SCHED_OOS = ("sched_retained_logic", "sched_progress_override")
SCHED_OOS_FIELD = "OutOfSequenceScheduleType"
SCHED_OOS_TEXT = {("Y", "N"): "Retained Logic", ("N", "Y"): "Progress Override", ("N", "N"): "Actual Dates"}
SCHED_OOS_PAIRS = {"retained logic": ("Y", "N"), "progress override": ("N", "Y"), "actual dates": ("N", "N")}
SCHED_FLOAT = {"FT_FF": "Finish Float = Late Finish - Early Finish", "FT_SS": "Start Float = Late Start - Early Start",
               "FT_Min": "Smallest of Start Float and Finish Float"}
SCHED_FLOAT_PREFIX = {"finish": "FT_FF", "start": "FT_SS", "smallest": "FT_Min"}
SCHED_LAG = {"rcal_Predecessor": "Predecessor Activity Calendar", "rcal_Successor": "Successor Activity Calendar",
             "rcal_24Hour": "24 Hour Calendar", "rcal_ProjDefault": "Project Default Calendar"}
SCHED_LAG_PREFIX = {"predecessor": "rcal_Predecessor", "successor": "rcal_Successor", "24": "rcal_24Hour",
                    "project": "rcal_ProjDefault"}
# the scheduleOptions fields the conflict check reads back (the row of the signed-in user: UserObjectId)
SCHED_READ = ["ProjectObjectId", "UserObjectId", SCHED_OOS_FIELD, "MultipleFloatPathsEndingActivityObjectId",
              "MakeOpenEndedActivitiesCritical", "StartToStartLagCalculationType", "UseExpectedFinishDates",
              "CalculateFloatBasedOnFinishDate", "MultipleFloatPathsEnabled", "MultipleFloatPathsUseTotalFloat",
              "LevelAllResources", "LevelWithinFloat", "PreserveScheduledEarlyAndLateDates", "IncludeExternalResAss",
              "MaximumMultipleFloatPaths", "MinFloatToPreserve", "OverAllocationPercentage",
              "ExternalProjectPriorityLimit", "IgnoreOtherProjectRelationships", "ComputeTotalFloatType",
              "RelationshipLagCalendar"]
# REST numbers kept in another unit than the working copy's column: PercentComplete of an activityStep is the
# fraction 0..1 of the working copy's complete_pct (percent 0..100, as the P6 table stores it)
SCALE = {("TASKPROC", "complete_pct"): 0.01}
# document columns (a step description, a notebook note, an expense description, kept as HTML text): the server's
# XER export drops the line breaks of a text (CR LF), so the working copy holds the document without them. The push
# compares the server's value in that form and sends it in that form: the server then holds what the copy holds.
DOC_COLS = {"TASKPROC": ("proc_descr",), "TASKMEMO": ("task_memo",), "PROJCOST": ("cost_descr",)}


def _doc(v: Any) -> Any:
    """A document text as the working copy holds it after a pull (the XER export drops line breaks)."""
    return None if v is None else str(v).replace("\r\n", "").replace("\r", "").replace("\n", "")


def _is_doc(table: str, col: str) -> bool:
    return col in DOC_COLS.get(table, ())
# local column -> REST field, for the columns the edit tools write (others are recomputed by P6: rollups, costs)
PUSHED = {
    "TASK": {"task_name": "Name", "target_drtn_hr_cnt": "PlannedDuration", "remain_drtn_hr_cnt": "RemainingDuration",
             "cstr_type": "PrimaryConstraintType", "cstr_date": "PrimaryConstraintDate",
             "act_start_date": "ActualStartDate", "act_end_date": "ActualFinishDate",
             "phys_complete_pct": "PhysicalPercentComplete", "status_code": "Status",
             "wbs_id": "WBSObjectId"},  # p6_move_activities
    "TASKPRED": {"pred_type": "Type", "lag_hr_cnt": "Lag"},
    "TASKRSRC": {"target_qty": "PlannedUnits", "act_reg_qty": "ActualRegularUnits", "remain_qty": "RemainingUnits",
                 "target_qty_per_hr": "PlannedUnitsPerTime", "remain_qty_per_hr": "RemainingUnitsPerTime",
                 "rsrc_id": "ResourceObjectId", "role_id": "RoleObjectId", "rsrc_type": "ResourceType"},
    "PROJWBS": {"wbs_short_name": "Code", "wbs_name": "Name", "parent_wbs_id": "ParentObjectId",
                "seq_num": "SequenceNumber"},
    "TASKPROC": {"proc_name": "Name", "proc_descr": "Description", "seq_num": "SequenceNumber", "proc_wt": "Weight",
                 "complete_pct": "PercentComplete", "complete_flag": "IsCompleted"},
    "TASKMEMO": {"task_memo": "Note"},
    "PROJCOST": {"cost_name": "ExpenseItem", "cost_type_id": "ExpenseCategoryObjectId", "target_qty": "PlannedUnits",
                 "qty_name": "UnitOfMeasure", "cost_per_qty": "PricePerUnit", "target_cost": "PlannedCost",
                 "act_cost": "ActualCost", "remain_cost": "RemainingCost", "cost_load_type": "AccrualType",
                 "auto_compute_act_flag": "AutoComputeActuals", "vendor_name": "Vendor",
                 "po_number": "DocumentNumber", "cost_descr": "ExpenseDescription"},
}
# local column -> REST field of the body that creates an object (POST /activity, POST /resourceAssignment). Values
# the local creation leaves empty are not sent: the server fills P6's defaults.
CREATE = {
    "TASK": (("task_code", "Id"), ("task_name", "Name"), ("task_type", "Type"), ("wbs_id", "WBSObjectId"),
             ("clndr_id", "CalendarObjectId"), ("target_drtn_hr_cnt", "PlannedDuration"),
             ("remain_drtn_hr_cnt", "RemainingDuration"), ("duration_type", "DurationType"),
             ("complete_pct_type", "PercentCompleteType"), ("cstr_type", "PrimaryConstraintType"),
             ("cstr_date", "PrimaryConstraintDate"), ("act_start_date", "ActualStartDate"),
             ("act_end_date", "ActualFinishDate"), ("phys_complete_pct", "PhysicalPercentComplete")),
    "TASKRSRC": (("rsrc_id", "ResourceObjectId"), ("role_id", "RoleObjectId"), ("rsrc_type", "ResourceType"),
                 ("target_qty", "PlannedUnits"), ("remain_qty", "RemainingUnits"),
                 ("act_reg_qty", "ActualRegularUnits"), ("target_qty_per_hr", "PlannedUnitsPerTime"),
                 ("remain_qty_per_hr", "RemainingUnitsPerTime")),
    "PROJWBS": (("wbs_short_name", "Code"), ("wbs_name", "Name"), ("parent_wbs_id", "ParentObjectId"),
                ("seq_num", "SequenceNumber")),
}
TEXT = {  # P6 code -> the REST text
    "pred_type": {"PR_FS": "Finish to Start", "PR_SS": "Start to Start", "PR_FF": "Finish to Finish",
                  "PR_SF": "Start to Finish"},
    "cstr_type": {"CS_MSO": "Start On", "CS_MSOB": "Start On or Before", "CS_MSOA": "Start On or After",
                  "CS_MEO": "Finish On", "CS_MEOB": "Finish On or Before", "CS_MEOA": "Finish On or After",
                  "CS_ALAP": "As Late As Possible", "CS_MANDSTART": "Mandatory Start",
                  "CS_MANDFIN": "Mandatory Finish"},
    "status_code": {"TK_NotStart": "Not Started", "TK_Active": "In Progress", "TK_Complete": "Completed"},
    "task_type": {"TT_Task": "Task Dependent", "TT_Rsrc": "Resource Dependent", "TT_LOE": "Level of Effort",
                  "TT_Mile": "Start Milestone", "TT_FinMile": "Finish Milestone", "TT_WBS": "WBS Summary"},
    "duration_type": {"DT_FixedDUR2": "Fixed Duration and Units/Time", "DT_FixedDrtn": "Fixed Duration and Units",
                      "DT_FixedQty": "Fixed Units", "DT_FixedRate": "Fixed Units/Time"},
    "complete_pct_type": {"CP_Phys": "Physical", "CP_Drtn": "Duration", "CP_Units": "Units"},
    "rsrc_type": {"RT_Labor": "Labor", "RT_Equip": "Nonlabor", "RT_Mat": "Material"},
    "cost_load_type": {"CL_Uniform": "Uniform Over Activity", "CL_Start": "Start of Activity",
                       "CL_End": "End of Activity"},
}
ID_FIELD = {"TASK": "ObjectId", "TASKPRED": "ObjectId", "TASKRSRC": "ObjectId", "PROJWBS": "ObjectId",
            "TASKPROC": "ObjectId", "TASKMEMO": "ObjectId", "PROJCOST": "ObjectId"}
# where the ObjectId the server gives a created object goes in the working copy: (table, column)
REMAP = {"TASK": (("TASK", "task_id"), ("TASKPRED", "task_id"), ("TASKPRED", "pred_task_id"),
                  ("TASKRSRC", "task_id"), ("TASKACTV", "task_id"), ("TASKMEMO", "task_id"),
                  ("TASKPROC", "task_id"), ("PROJCOST", "task_id")),
         "TASKPRED": (("TASKPRED", "task_pred_id"),),
         "TASKRSRC": (("TASKRSRC", "taskrsrc_id"), ("TRSRCFIN", "taskrsrc_id"), ("RSRCHOUR", "taskrsrc_id"),
                      ("ASGNMNTACAT", "taskrsrc_id")),
         "PROJWBS": (("PROJWBS", "wbs_id"), ("PROJWBS", "parent_wbs_id"), ("TASK", "wbs_id")),
         "TASKPROC": (("TASKPROC", "proc_id"),),
         "TASKMEMO": (("TASKMEMO", "memo_id"),),
         "PROJCOST": (("PROJCOST", "cost_item_id"),)}
# what a call does, for the risk summary of a push: low = an activity detail or value (step, notebook note, expense,
# UDF value, activity code: P6 does not reschedule from it, dates stay), medium = schedule data (WBS nodes,
# activities, relationships, assignments: the server dates are recalculated by the next schedule), high = deletes
# an activity or a WBS node (with what hangs on it)
RISK_LEVELS = ("low", "medium", "high")


def risk(table: str, action: str) -> str:
    if table in DETAIL_TABLES or table in VALUE_TABLES:
        return "low"
    if table in ("TASK", "PROJWBS") and action == "delete":
        return "high"
    return "medium"


class PushError(ValueError):
    """The push cannot be planned (an unsupported change); the message is meant for the user."""


def _kind(table: str, col: str) -> Any:
    return next((k for _f, c, k in SPEC[table] if c == col), "text")


def to_rest(table: str, col: str, v: Any) -> Any:
    """A working copy value -> what the REST API takes (text enums, ISO dates, numbers as numbers, a Y/N flag as a
    boolean, PercentComplete of a step as its 0..1 fraction)."""
    if v is None:
        return None
    if col in TEXT:
        return TEXT[col].get(v, v)
    k = _kind(table, col)
    if k == "flag":
        return str(v).strip().upper() in ("Y", "TRUE", "YES", "1")
    if k == "date":
        s = str(v).strip().replace(" ", "T")
        return s[:19] + (":00" if len(s) == 16 else "")
    if k in ("num", "int", "id"):
        x = float(v) if k == "num" else int(v)
        return round(x * SCALE[(table, col)], 6) if (table, col) in SCALE else x
    return _doc(v) if _is_doc(table, col) else v


def from_rest(table: str, col: str, v: Any) -> Any:
    """A REST value read back (already converted with mapping.value) in the working copy's unit."""
    if v is None or (table, col) not in SCALE:
        return v
    return round(float(v) / SCALE[(table, col)], 6)


def same(table: str, col: str, a: Any, b: Any) -> bool:
    """Equal as P6 stores them: dates to the minute (XER exports drop seconds), numbers within 1e-6."""
    if a is None or b is None:
        return a is None and b is None
    k = _kind(table, col)
    if k == "date":
        return str(a).replace("T", " ")[:16] == str(b).replace("T", " ")[:16]
    if k in ("num", "int", "id"):
        try:
            return abs(float(a) - float(b)) < 1e-6
        except (TypeError, ValueError):
            return False
    return str(a) == str(b)


def _label(c: dict) -> str:
    lb = c.get("labels") or {}
    if c["table"] == "TASK":
        return _t("activity {code}", code=lb.get("task_code", c["keys"]))
    if c["table"] == "TASKPRED":
        return _t("relationship {pred} -> {succ}", pred=lb.get("predecessor", "?"), succ=lb.get("successor", "?"))
    if c["table"] == "PROJWBS":
        code = lb.get("wbs_short_name") or c["keys"].get("wbs_id")
        return (_t("WBS {code} '{name}'", code=code, name=lb["wbs_name"]) if lb.get("wbs_name")
                else _t("WBS {code}", code=code))
    if c["table"] == "TASKPROC":
        name = lb.get("step") or c["keys"].get("proc_id")
        return _t("step {step} of activity {code}", step=name, code=lb.get("task_code", "?"))
    if c["table"] == "TASKMEMO":
        return _t("notebook {topic} of activity {code}", topic=lb.get("topic", "?"), code=lb.get("task_code", "?"))
    if c["table"] == "PROJCOST":
        return _t("expense {expense} of activity {code}", expense=lb.get("expense") or c["keys"].get("cost_item_id"),
                  code=lb.get("task_code", "?"))
    if c["table"] == "UDFVALUE":
        return _t("UDF {udf} of activity {code}", udf=lb.get("udf") or c["keys"].get("udf_type_id"),
                  code=lb.get("task_code", "?"))
    if c["table"] == "TASKACTV":
        return _t("activity code {type} of activity {code}", type=lb.get("code_type") or
                  c["keys"].get("actv_code_type_id"), code=lb.get("task_code", "?"))
    if c["table"] == "PROJPROP":
        return _t("schedule options of project {project}", project=c.get("project") or c["keys"].get("proj_id"))
    code, who = str(lb.get("task_code", "")).strip(), str(lb.get("resource") or lb.get("role") or "").strip()
    if code and who:
        return _t("assignment {code} {who}", code=code, who=who)
    return _t("assignment {code}", code=code or who) if code or who else _t("assignment")


def _create_body(table: str, c: dict) -> tuple[dict, list[str]]:
    """(the REST body that creates the object, the local columns no REST field takes)."""
    have = c.get("fields") or {}
    body: dict = {}
    for col, rest in CREATE[table]:
        if col not in have:
            continue
        v = to_rest(table, col, have[col]["local"])
        if v is None or v == "":
            continue
        body[rest] = v
    return body, sorted(set(have) - {col for col, _ in CREATE[table]})


def _plan_create(sess, table: str, c: dict, item: dict, calls: list, done: list, conflicts: list,
                 local_base: int) -> None:
    """One object added locally: the POST call that creates it, or what keeps it from being sent."""
    refs = c.get("refs") or {}
    if table == "TASKPRED":
        if not refs.get("task_id") or not refs.get("pred_task_id"):
            conflicts.append(dict(item, reason=_t("the activities of the new relationship are unknown")))
            return
        links = {col: f for col, f in PUSHED[table].items() if col in c["fields"]}
        body = {"PredecessorActivityObjectId": int(refs["pred_task_id"]),
                "SuccessorActivityObjectId": int(refs["task_id"])}
        body.update({f: to_rest(table, col, c["fields"][col]["local"]) for col, f in links.items()})
        existing = sess.read("relationship", ["ObjectId", "Type", "Lag"],
                             f"PredecessorActivityObjectId :eq: {body['PredecessorActivityObjectId']} :and: "
                             f"SuccessorActivityObjectId :eq: {body['SuccessorActivityObjectId']}")
        hit = next((r for r in existing if r.get("Type") == body.get("Type")), None)
        if hit:
            if same(table, "lag_hr_cnt", mapping.value(hit.get("Lag"), "num"),
                    c["fields"].get("lag_hr_cnt", {}).get("local", 0.0)):
                done.append(dict(item, server_id=int(hit["ObjectId"]),
                                 reason=_t("the same relationship exists on the server")))
            else:
                conflicts.append(dict(item, reason=_t("a relationship of this type already links these "
                                                      "activities on the server, with another lag")))
            return
        calls.append(dict(item, method="POST", path=f"/{ENTITY[table]}", body=[body]))
        return
    if table in DETAIL_TABLES:  # a new step, notebook note or expense of an activity
        _plan_create_detail(table, c, item, calls, conflicts)
        return
    body, unsent = _create_body(table, c)
    if unsent:
        item["not_sent"] = unsent
    if table == "PROJWBS":
        if c.get("proj_id") is None:
            conflicts.append(dict(item, reason=_t("the new WBS names no project")))
            return
        body["ProjectObjectId"] = int(c["proj_id"])
        missing = [f for f in ("ProjectObjectId", "ParentObjectId", "Code", "Name") if body.get(f) in (None, "")]
        if missing:
            conflicts.append(dict(item, reason=_t("the new WBS lacks {fields}", fields=", ".join(missing))))
            return
        code = str(body["Code"])
        if "'" not in code:  # a quote cannot be written in the filter of the duplicate check
            rows = sess.read("wbs", ["ObjectId", "Code", "ParentObjectId"],
                             f"ProjectObjectId :eq: {body['ProjectObjectId']} :and: Code :eq: '{code}'")
            hit = next((r for r in rows if r.get("Code") == code
                        and str(r.get("ParentObjectId")) == str(body["ParentObjectId"])), None)
            if hit:
                conflicts.append(dict(item, reason=_t("a WBS with code {code} already exists under the same parent on "
                                                      "the server (ObjectId {oid})", code=code,
                                                      oid=hit.get("ObjectId"))))
                return
        calls.append(dict(item, method="POST", path="/wbs", body=[body]))
        return
    if table == "TASK":
        if c.get("proj_id") is not None:
            body["ProjectObjectId"] = int(c["proj_id"])
        missing = [f for f in ("ProjectObjectId", "Id", "Name", "WBSObjectId") if body.get(f) in (None, "")]
        if missing:
            conflicts.append(dict(item, reason=_t("the new activity lacks {fields}", fields=", ".join(missing))))
            return
        code = str(body["Id"])
        if "'" not in code:  # a quote cannot be written in the filter of the duplicate check
            rows = sess.read("activity", ["ObjectId", "Id"],
                             f"ProjectObjectId :eq: {body['ProjectObjectId']} :and: Id :eq: '{code}'")
            hit = next((r for r in rows if r.get("Id") == code), None)
            if hit:
                conflicts.append(dict(item, reason=_t("an activity {code} already exists on the server (ObjectId "
                                                      "{oid})", code=code, oid=hit.get("ObjectId"))))
                return
        calls.append(dict(item, method="POST", path="/activity", body=[body]))
        return
    # TASKRSRC: a new assignment
    tid = refs.get("task_id")
    if tid is None:
        conflicts.append(dict(item, reason=_t("the activity of the new assignment is unknown")))
        return
    body["ActivityObjectId"] = int(tid)
    if body.get("ResourceObjectId") in (None, ""):
        conflicts.append(dict(item, reason=_t("the new assignment names no resource (ResourceObjectId)")))
        return
    if int(tid) < int(local_base):  # an activity the server has: is this resource and role already on it?
        rows = sess.read("resourceAssignment", ["ObjectId", "ResourceObjectId", "RoleObjectId"],
                         f"ActivityObjectId :eq: {int(tid)}")
        hit = next((r for r in rows if int(r.get("ResourceObjectId") or 0) == int(body["ResourceObjectId"])
                    and int(r.get("RoleObjectId") or 0) == int(body.get("RoleObjectId") or 0)), None)
        if hit:
            conflicts.append(dict(item, reason=_t("this resource and role are already assigned to the activity on "
                                                  "the server (ObjectId {oid})", oid=hit.get("ObjectId"))))
            return
    calls.append(dict(item, method="POST", path="/resourceAssignment", body=[body]))


def _plan_create_detail(table: str, c: dict, item: dict, calls: list, conflicts: list) -> None:
    """One step, notebook note or expense added locally: the POST call that creates it on the server. The activity
    is the one the change names (also one this push creates: its server ObjectId is put in when the call goes)."""
    refs = c.get("refs") or {}
    body: dict = {}
    for col, field in PUSHED[table].items():
        fc = (c.get("fields") or {}).get(col)
        if fc is None:
            continue
        v = to_rest(table, col, fc["local"])
        if v is None or v == "":
            continue
        body[field] = v
    tid = refs.get("task_id")
    if tid is None:
        conflicts.append(dict(item, reason=_t("the activity of the new {what} is unknown", what=_detail_kind(table))))
        return
    body["ActivityObjectId"] = int(tid)
    if table == "TASKPROC":
        if not body.get("Name"):
            conflicts.append(dict(item, reason=_t("the new step has no name")))
            return
    elif table == "TASKMEMO":
        if refs.get("memo_type_id") is None:
            conflicts.append(dict(item, reason=_t("the notebook topic of the new notebook note is unknown")))
            return
        body["NotebookTopicObjectId"] = int(refs["memo_type_id"])
    elif not body.get("ExpenseItem"):
        conflicts.append(dict(item, reason=_t("the new expense has no name")))
        return
    calls.append(dict(item, method="POST", path=f"/{ENTITY[table]}", body=[body]))


def _detail_kind(table: str) -> str:
    return {"TASKPROC": _t("step"), "TASKMEMO": _t("notebook note"), "PROJCOST": _t("expense")}[table]


# ---------------------------------------------------------------------------------------------------------------
# activity UDF values (udfValue) and activity code values (activityCodeAssignment): both have no ObjectId, so the
# conflict check reads them by their activity and matches the UDF type / code type (docs/EPPM_PLAN.md section 18)

def _live_keyed(sess, todo: list[dict], local_base: int, live: dict) -> None:
    """Read live the UDF values and code assignments the changes name, into live: ("UDFVALUE", udf_type_id, fk_id)
    and ("TASKACTV", task_id, actv_code_type_id). An activity the copy added (a local id) is on no server yet."""
    udf_tasks = sorted({int(c["keys"]["fk_id"]) for c in todo if c["table"] == "UDFVALUE"
                        and int(c["keys"]["fk_id"]) < int(local_base)})
    for i in range(0, len(udf_tasks), 100):
        chunk = udf_tasks[i:i + 100]
        for r in sess.read("udfValue", list(UDF_FIELDS), " :or: ".join(f"ForeignObjectId :eq: {x}" for x in chunk)):
            live[("UDFVALUE", int(r["UDFTypeObjectId"]), int(r["ForeignObjectId"]))] = r
    act_tasks = sorted({int(c["keys"]["task_id"]) for c in todo if c["table"] == "TASKACTV"
                        and int(c["keys"]["task_id"]) < int(local_base)})
    for i in range(0, len(act_tasks), 100):
        chunk = act_tasks[i:i + 100]
        for r in sess.read("activityCodeAssignment", list(ACTV_FIELDS),
                           " :or: ".join(f"ActivityObjectId :eq: {x}" for x in chunk)):
            live[("TASKACTV", int(r["ActivityObjectId"]), int(r["ActivityCodeTypeObjectId"]))] = r


def _udf_same(kind: str, a: Any, b: Any) -> bool:
    """Equal as the server keeps a UDF value: numbers within 1e-6, dates to the minute (REST sends the ISO form),
    text and indicator exact."""
    if kind in ("num", "int"):
        if a is None or b is None:
            return a is None and b is None
        try:
            return abs(float(a) - float(b)) < 1e-6
        except (TypeError, ValueError):
            return False
    if kind == "date":
        if a is None or b is None:
            return a is None and b is None
        return str(a).replace("T", " ")[:16] == str(b).replace("T", " ")[:16]
    return a == b


def udf_to_rest(ldt: str, v: Any) -> Any:
    """A working copy UDF value (the UDFVALUE column of its data type) -> what the REST API takes: text, a number,
    the ISO date, or the indicator's colour (Red / Yellow / Green / Blue for UDF_G1..UDF_G4)."""
    _field, _col, kind = UDF_VALUE[ldt]
    if v is None:
        return None
    if kind == "indicator":
        return UDF_IND_REST.get(str(v).strip().upper())
    if kind == "date":
        return str(v).strip().replace(" ", "T")[:19]
    if kind == "int":
        return int(float(v))
    if kind == "num":
        return float(v)
    return str(v)


def udf_from_rest(ldt: str, row: dict) -> Any:
    """A live udfValue object -> the working copy's value, as a pull writes it (indicator UDF_G1..UDF_G4, dates
    'YYYY-MM-DD HH:MM:SS', numbers; a 'None' indicator and an empty value are None)."""
    field, _col, kind = UDF_VALUE[ldt]
    v = row.get(field)
    if v is None or v == "":
        return None
    if kind == "indicator":
        s = str(v).strip().lower()
        return None if s == "none" else UDF_IND_LOCAL.get(s, str(v))
    if kind == "date":
        return mapping.value(v, "date")
    if kind == "int":
        return mapping.value(v, "int")
    if kind == "num":
        return mapping.value(v, "num")
    return str(v)


def _plan_udf(c: dict, item: dict, calls: list, done: list, conflicts: list, ctx: dict, live: dict) -> None:
    """One activity UDF value set, changed or cleared in the copy: the udfValue call (POST a new value, PUT a changed
    one, DELETE a cleared one with a body of its two ids), a conflict, or already done on the server."""
    keys = c["keys"]
    uid, fk, act = int(keys["udf_type_id"]), int(keys["fk_id"]), c["action"]
    ldt = (ctx.get("udf_types") or {}).get(uid)
    if ldt is None:
        conflicts.append(dict(item, reason=_t("the UDF type of this value (id {id}) is not in the working copy's "
                                              "UDFTYPE table: pull again, or discard the change", id=uid)))
        return
    if ldt == "FT_CODE":
        conflicts.append(dict(item, reason=_t("code UDF values (FT_CODE) are not supported by the push: P6 EPPM's "
                                              "REST API cannot set a code UDF on an activity. Change it in P6 EPPM, or "
                                              "discard the change")))
        return
    if ldt not in UDF_VALUE:
        conflicts.append(dict(item, reason=_t("the UDF data type {type} is not supported by the push", type=ldt)))
        return
    field, col, kind = UDF_VALUE[ldt]
    fc = (c.get("fields") or {}).get(col) or {}
    pulled, local = fc.get("pulled"), fc.get("local")
    row = live.get(("UDFVALUE", uid, fk))
    base = {"UDFTypeObjectId": uid, "ForeignObjectId": fk}

    def diff(now: Any):
        return dict(item, reason=_t("changed on the server since the pull: {diffs}", diffs=_t(
            "{field}: pulled {pulled!r}, now {now!r} on the server", field=field, pulled=pulled, now=now)))

    if act == "delete":
        if row is None:
            done.append(dict(item, reason=_t("already gone from the server")))
            return
        cur = udf_from_rest(ldt, row)
        if not _udf_same(kind, cur, pulled):
            conflicts.append(diff(cur))
            return
        if cur is None:
            done.append(dict(item, reason=_t("already gone from the server")))
            return
        calls.append(dict(item, method="DELETE", path="/udfValue", body=[base]))
        return
    if local is None:
        conflicts.append(dict(item, reason=_t("the UDF value to set is empty: discard the change")))
        return
    if kind == "indicator" and str(local).strip().upper() not in UDF_IND_REST:
        conflicts.append(dict(item, reason=_t("{value!r} has no P6 EPPM indicator: the server takes UDF_G1 (Red), "
                                              "UDF_G2 (Yellow), UDF_G3 (Green) or UDF_G4 (Blue)",
                                              value=str(local))))
        return
    rest = udf_to_rest(ldt, local)
    if row is None:
        if pulled is not None:  # the server held a value at the pull and has none now: someone cleared it
            conflicts.append(dict(item, reason=_t("no longer on the server (or not readable by this user)")))
            return
        body = {**base, field: rest}
        if c.get("proj_id") is not None:
            body["ProjectObjectId"] = int(c["proj_id"])
        calls.append(dict(item, method="POST", path="/udfValue", body=[body]))
        return
    cur = udf_from_rest(ldt, row)
    if not _udf_same(kind, cur, pulled):
        if _udf_same(kind, cur, local):
            done.append(dict(item, reason=_t("the server already holds the local values")))
        else:
            conflicts.append(diff(cur))
        return
    if _udf_same(kind, cur, local):
        done.append(dict(item, reason=_t("the server already holds the local values")))
        return
    calls.append(dict(item, method="PUT", path="/udfValue", body=[{**base, field: rest}]))


def _plan_actv(c: dict, item: dict, calls: list, done: list, conflicts: list, ctx: dict, live: dict) -> None:
    """One activity code value assigned, replaced or cleared in the copy: the activityCodeAssignment call (POST a
    new value, PUT a replaced one with the code type's ObjectId too, DELETE a cleared one with a body of the activity
    and the code type), a conflict, or already done on the server."""
    keys = c["keys"]
    tid, typ, act = int(keys["task_id"]), int(keys["actv_code_type_id"]), c["action"]
    fc = (c.get("fields") or {}).get("actv_code_id") or {}
    pulled, local = fc.get("pulled"), fc.get("local")
    codes = ctx.get("codes") or {}

    def name(cid: Any) -> Any:
        return None if cid is None else codes.get(int(cid), cid)

    row = live.get(("TASKACTV", tid, typ))
    cur = None if row is None else mapping.value(row.get("ActivityCodeObjectId"), "id")

    def diff(now: Any):
        return dict(item, reason=_t("changed on the server since the pull: {diffs}", diffs=_t(
            "code: pulled {pulled!r}, now {now!r} on the server", pulled=name(pulled), now=name(now))))

    if act == "delete":
        if cur is None:
            done.append(dict(item, reason=_t("already gone from the server")))
            return
        if cur != pulled:
            conflicts.append(diff(cur))
            return
        calls.append(dict(item, method="DELETE", path="/activityCodeAssignment",
                          body=[{"ActivityObjectId": tid, "ActivityCodeTypeObjectId": typ}]))
        return
    if local is None:
        conflicts.append(dict(item, reason=_t("the activity code value to assign is empty: discard the change")))
        return
    local = int(local)
    if cur is None:
        if pulled is not None:  # the server held a code at the pull and has none now: someone cleared it
            conflicts.append(dict(item, reason=_t("no longer on the server (or not readable by this user)")))
            return
        calls.append(dict(item, method="POST", path="/activityCodeAssignment",
                          body=[{"ActivityObjectId": tid, "ActivityCodeObjectId": local}]))
        return
    if cur != pulled:
        if cur == local:
            done.append(dict(item, reason=_t("the server already holds the local values")))
        else:
            conflicts.append(diff(cur))
        return
    if cur == local:
        done.append(dict(item, reason=_t("the server already holds the local values")))
        return
    calls.append(dict(item, method="PUT", path="/activityCodeAssignment",
                      body=[{"ActivityObjectId": tid, "ActivityCodeObjectId": local, "ActivityCodeTypeObjectId": typ}]))


class _SchedRefused(ValueError):
    """A scheduling option value that cannot be sent to the server; the message says why."""


def _yn(v: Any) -> Any:
    """A working copy Y/N flag ('true' / '1' too), None when it is none of them, None for None."""
    if v is None:
        return None
    s = str(v).strip().upper()
    return "Y" if s in ("Y", "TRUE", "YES", "1") else "N" if s in ("N", "FALSE", "NO", "0") else None


def _sched_send(opt: str, kind: str, v: Any, ctx: dict, local_base: int) -> Any:
    """A working copy value of one scheduling option -> what PUT /scheduleOptions takes (a JSON boolean, an int, a
    float or the enum text); _SchedRefused when the value cannot be sent."""
    if kind == "outer":
        s = str(v).strip()
        if s == "SD_None":
            return True  # IgnoreOtherProjectRelationships
        if s == "SD_Both":
            return False
        raise _SchedRefused(_t("schedule option {option}: {value!r} is not SD_Both or SD_None", option=opt, value=v))
    if kind == "flag":
        y = _yn(v)
        if y is None:
            raise _SchedRefused(_t("schedule option {option}: {value!r} is not Y or N", option=opt, value=v))
        return y == "Y"
    if kind == "int":
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = None
        if f is None or not f.is_integer():
            raise _SchedRefused(_t("schedule option {option}: {value!r} is not a whole number", option=opt, value=v))
        return int(f)
    if kind == "num":
        try:
            return float(v)
        except (TypeError, ValueError):
            raise _SchedRefused(_t("schedule option {option}: {value!r} is not a number", option=opt,
                                   value=v)) from None
    if kind == "float_type":
        if v in SCHED_FLOAT:
            return SCHED_FLOAT[v]
        raise _SchedRefused(_t("schedule option {option}: {value!r} is not one of the total float types P6 EPPM "
                               "takes ({known})", option=opt, value=v, known=", ".join(SCHED_FLOAT)))
    if kind == "lag_cal":
        if v in SCHED_LAG:
            return SCHED_LAG[v]
        raise _SchedRefused(_t("schedule option {option}: {value!r} is not one of the lag calendars P6 EPPM takes "
                               "({known})", option=opt, value=v, known=", ".join(SCHED_LAG)))
    # the key activity of the multiple float paths: an Activity ID (or '(none)' / '-99'), sent as its ObjectId;
    # 0 clears it (a JSON null is refused by the server, measured)
    s = "" if v is None else str(v).strip()
    if s in ("", "-99", "0", "(none)"):
        return 0
    tid = (ctx.get("task_ids") or {}).get(s, int(s) if s.isdigit() else None)
    if tid is None:
        raise _SchedRefused(_t("the key activity {code!r} of the multiple float paths is not in the working copy: "
                               "choose an activity of the project or (none)", code=s))
    if tid >= local_base:  # an activity added in the working copy: its server ObjectId (once pushed) is the id_map
        mapped = (ctx.get("id_map") or {}).get(f"TASK:{tid}")
        if mapped is None:
            raise _SchedRefused(_t("the key activity {code!r} of the multiple float paths was added in the working "
                                   "copy and is not on the server yet: push it first", code=s))
        return int(mapped)
    return int(tid)


def _sched_cur(kind: str, raw: Any) -> Any:
    """The server's scheduleOptions value read back, in the form _sched_send gives (bool, int, float, canonical
    enum text); None when it cannot be read."""
    if kind in ("flag", "outer"):
        y = _yn(raw)
        return None if y is None else y == "Y"
    if kind == "int":
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            return None
    if kind == "num":
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None
    if kind == "float_type":
        t = str(raw or "").strip().lower()
        return next((SCHED_FLOAT[v] for k, v in SCHED_FLOAT_PREFIX.items() if t.startswith(k)), None)
    if kind == "lag_cal":
        t = str(raw or "").strip().lower()
        return next((SCHED_LAG[v] for k, v in SCHED_LAG_PREFIX.items() if t.startswith(k)), None)
    # key activity: an ObjectId, empty (null) = none, sent as 0
    if raw in (None, "", 0, "0"):
        return 0
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return None


def _plan_sched(c: dict, item: dict, calls: list, done: list, conflicts: list, ctx: dict, live: dict,
                local_base: int) -> None:
    """One project's scheduling options changed in the copy (PROJPROP 'scheduling'): the PUT /scheduleOptions call
    that sets the changed fields after the conflict check field by field, a conflict, or already done on the
    server. The body names the project and the user row the server answered (UserObjectId); a flag goes as a JSON
    boolean, a number as a number, an enum as the text the GET answers."""
    pid = int(c["keys"]["proj_id"])
    row = live.get(("PROJPROP", pid))
    problems: list[dict] = []
    if row is None:
        conflicts.append(dict(item, reason=_t("no schedule options of this project are readable on the server")))
        return
    uid = mapping.value(row.get("UserObjectId"), "id")
    if uid is None:
        conflicts.append(dict(item, reason=_t("the schedule options this server answered name no user (UserObjectId)")))
        return
    fields = c.get("fields") or {}
    send: dict[str, Any] = {}
    diffs: list[str] = []
    no_rest: list[str] = []

    def diff(field: str, pulled: Any, now: Any) -> None:
        diffs.append(_t("{field}: pulled {pulled!r}, now {now!r} on the server", field=field, pulled=pulled, now=now))

    for opt, fc in fields.items():
        if opt in SCHED_OOS:
            continue  # the pair is one REST field (below)
        if opt not in SCHED_OPT:
            no_rest.append(opt)
            continue
        field, kind = SCHED_OPT[opt]
        try:
            tgt = _sched_send(opt, kind, fc.get("local"), ctx, local_base)
            pv = _sched_send(opt, kind, fc.get("pulled"), ctx, local_base) if fc.get("pulled") is not None else None
        except _SchedRefused as e:
            problems.append(dict(item, reason=str(e)))
            continue
        cur = _sched_cur(kind, row.get(field))
        if pv is None or cur == pv:
            if cur != tgt:
                send[field] = tgt
        elif cur == tgt:
            pass  # the server already holds the local value
        else:
            diff(field, pv, cur)
    if no_rest:
        problems.append(dict(item, reason=_t("schedule option(s) {options} cannot be sent to P6 EPPM (not among the "
                                             "scheduleOptions fields this push sends): discard the change, or set "
                                             "them in P6 EPPM", options=", ".join(sorted(no_rest)))))
    if any(o in fields for o in SCHED_OOS):  # retained logic + progress override -> OutOfSequenceScheduleType
        cur_pair = SCHED_OOS_PAIRS.get(str(row.get(SCHED_OOS_FIELD) or "").strip().lower())
        if cur_pair is None:
            problems.append(dict(item, reason=_t("{field}: the server's value {value!r} is not one this tool knows",
                                                 field=SCHED_OOS_FIELD, value=row.get(SCHED_OOS_FIELD))))
        else:
            tgt_pair, pulled_pair, bad = list(cur_pair), list(cur_pair), None
            for i, o in enumerate(SCHED_OOS):
                if o not in fields:
                    continue
                pv, lv = _yn(fields[o].get("pulled")), _yn(fields[o].get("local"))
                if lv is None:
                    bad = o
                    continue
                if pv is not None:
                    pulled_pair[i] = pv
                tgt_pair[i] = lv
            if bad is not None:
                problems.append(dict(item, reason=_t("schedule option {option}: {value!r} is not Y or N", option=bad,
                                                     value=fields[bad].get("local"))))
            else:
                tp, pp = tuple(tgt_pair), tuple(pulled_pair)
                if tp not in SCHED_OOS_TEXT:
                    problems.append(dict(item, reason=_t("schedule options: retained logic {r!r} with progress "
                                                         "override {p!r} is no combination P6 EPPM takes for "
                                                         "{field}", r=tp[0], p=tp[1], field=SCHED_OOS_FIELD)))
                elif tp == cur_pair:
                    pass  # the server already holds the local values
                elif pp == cur_pair:
                    send[SCHED_OOS_FIELD] = SCHED_OOS_TEXT[tp]
                else:
                    diff(SCHED_OOS_FIELD, SCHED_OOS_TEXT.get(pp, pp), str(row.get(SCHED_OOS_FIELD)))
    if diffs:
        problems.append(dict(item, reason=_t("changed on the server since the pull: {diffs}",
                                             diffs=_join("; ", diffs))))
    if problems:
        conflicts.extend(problems)
        return
    if not send:
        done.append(dict(item, reason=_t("the server already holds the local values")))
        return
    body = {"ProjectObjectId": pid, "UserObjectId": int(uid)}
    body.update(send)
    calls.append(dict(item, method="PUT", path="/scheduleOptions", body=[body]))


def plan(sess, changes: list[dict], local_base: int, ctx: Optional[dict] = None) -> dict:
    """Read the live objects and classify every change. Returns {calls, already_done, conflicts, unsupported, plan}
    (plan = the lines shown to the user; the confirmation token is bound to them). ctx: what the working copy knows
    about the UDF values and code values of the changes (p6_eppm_push reads it: udf_types, codes)."""
    ctx = ctx or {}
    unsupported = [c for c in changes if c["table"] not in ENTITY or (c["table"], c["action"]) not in ORDER]
    todo = [c for c in changes if c not in unsupported]
    live: dict[tuple, Optional[dict]] = {}
    for table in OBJ_TABLES:
        ids = sorted({int(c["keys"][list(c["keys"])[0]]) for c in todo if c["table"] == table
                      and c["action"] != "create"})
        if not ids:
            continue
        fields = ["ObjectId"] + sorted({f for f in PUSHED[table].values()})
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            for r in sess.read(ENTITY[table], fields, " :or: ".join(f"ObjectId :eq: {x}" for x in chunk)):
                live[(table, int(r["ObjectId"]))] = r
    _live_keyed(sess, todo, local_base, live)
    # the schedule options of the projects whose options changed (the signed-in user's row of each project)
    for pid in sorted({int(c["keys"]["proj_id"]) for c in todo if c["table"] == "PROJPROP"
                       and c["action"] == "update"}):
        rows = sess.read("scheduleOptions", SCHED_READ, f"ProjectObjectId :eq: {pid}")
        live[("PROJPROP", pid)] = rows[0] if rows else None
    # What this push itself takes out of a WBS node before the node's DELETE is sent (ORDER: assignment and
    # relationship deletes, WBS and activity creations, activity moves, WBS moves, then activity deletes, then WBS
    # deletes): a node whose children and activities are all removed by those earlier calls is empty on the server
    # by the time its own DELETE runs.
    gone_task = {int(c["keys"]["task_id"]) for c in todo if c["table"] == "TASK" and c["action"] == "delete"}
    left_task = {int(c["keys"]["task_id"]) for c in todo if c["table"] == "TASK" and c["action"] == "update"
                 and c["fields"].get("wbs_id", {}).get("local") is not None}
    gone_wbs = {int(c["keys"]["wbs_id"]) for c in todo if c["table"] == "PROJWBS" and c["action"] == "delete"}
    left_wbs = {int(c["keys"]["wbs_id"]) for c in todo if c["table"] == "PROJWBS" and c["action"] == "update"
                and c["fields"].get("parent_wbs_id", {}).get("local") is not None}
    # WBS deletes go children first: P6 EPPM removes a node's descendants together with the node, so a parent's
    # DELETE sent first would take the children's DELETEs with it. _depth counts the ancestors also being deleted.
    wbs_parent = {k[1]: int(r["ParentObjectId"]) for k, r in live.items()
                  if len(k) == 2 and k[0] == "PROJWBS" and k[1] in gone_wbs
                  and str(r.get("ParentObjectId") or "").isdigit()}

    def _depth(w: int) -> int:
        n, seen = 0, set()
        while w in wbs_parent and w not in seen:
            seen.add(w)
            w = wbs_parent[w]
            n += w in gone_wbs
        return n

    todo = sorted(todo, key=lambda c: -_depth(int(c["keys"]["wbs_id"]))
                  if c["table"] == "PROJWBS" and c["action"] == "delete" else 0)
    calls, done, conflicts = [], [], []
    for table, action in ORDER:
        for c in (c for c in todo if c["table"] == table and c["action"] == action):
            oid = int(c["keys"]["fk_id"] if table == "UDFVALUE" else c["keys"][list(c["keys"])[0]])
            item = {"table": table, "action": action, "object_id": oid, "label": _label(c), "project": c.get("project"),
                    "change": c, "risk": risk(table, action)}
            if table in KEYED:  # no ObjectId: UDF values and activity code assignments
                (_plan_udf if table == "UDFVALUE" else _plan_actv)(c, item, calls, done, conflicts, ctx, live)
                continue
            if table == "PROJPROP":  # schedule options: one row per project and user
                _plan_sched(c, item, calls, done, conflicts, ctx, live, local_base)
                continue
            if action == "create":
                _plan_create(sess, table, c, item, calls, done, conflicts, local_base)
                continue
            fields = {col: f for col, f in PUSHED[table].items() if col in c["fields"]}
            skipped = sorted(set(c["fields"]) - set(fields))
            if skipped:
                item["not_sent"] = skipped  # recomputed by P6 from what is sent
            if action == "update" and not fields:
                # only values P6 recalculates itself (the cost reprice of an assignment after another assignment of
                # its activity was added, deleted or swapped)
                done.append(dict(item, reason=_t("recalculated by P6 EPPM itself (nothing to send)")))
                continue
            row = live.get((table, oid))
            if row is None:
                if action == "delete":
                    done.append(dict(item, reason=_t("already gone from the server")))
                else:
                    conflicts.append(dict(item, reason=_t("no longer on the server (or not readable by this user)")))
                continue
            if action == "delete" and table == "PROJWBS":
                # P6 EPPM deletes a WBS node's children with it (measured on the test server): refuse while the
                # server still holds child nodes or activities in the node that the copy may not know of yet, or
                # that this push does not itself remove in an earlier call (children are deleted before their
                # parent, see the sort above; activities are moved or deleted before any WBS delete).
                kids = [r for r in sess.read("wbs", ["ObjectId"], f"ParentObjectId :eq: {oid}")
                        if int(r["ObjectId"]) not in gone_wbs and int(r["ObjectId"]) not in left_wbs]
                acts = [r for r in sess.read("activity", ["ObjectId"], f"WBSObjectId :eq: {oid}")
                        if int(r["ObjectId"]) not in gone_task and int(r["ObjectId"]) not in left_task]
                if kids or acts:
                    conflicts.append(dict(item, reason=_t("the WBS holds {n} child node(s) and {m} activities on the "
                                                          "server now: P6 EPPM would delete them with it", n=len(kids),
                                                          m=len(acts))))
                    continue
            diffs, already = [], True
            for col, f in (fields.items() if action != "delete" else PUSHED[table].items()):
                fc = c["fields"].get(col)
                if fc is None:
                    continue
                cur = mapping.value(row.get(f), _kind(table, col) if col not in TEXT else
                                    {v.lower(): k for k, v in TEXT[col].items()})
                cur = from_rest(table, col, cur)
                if _is_doc(table, col):
                    cur = _doc(cur)
                if not same(table, col, cur, fc["pulled"]):
                    if action != "delete" and same(table, col, cur, fc["local"]):
                        continue  # this field already holds the local value
                    diffs.append(_t("{field}: pulled {pulled!r}, now {now!r} on the server", field=f,
                                    pulled=fc["pulled"], now=cur))
                if action != "delete" and not same(table, col, cur, fc["local"]):
                    already = False
            if diffs:
                conflicts.append(dict(item, reason=_t("changed on the server since the pull: {diffs}",
                                                      diffs=_join("; ", diffs))))
            elif action == "delete":
                calls.append(dict(item, method="DELETE", path=f"/{ENTITY[table]}?ObjectId={oid}", body=None))
            elif already:
                done.append(dict(item, reason=_t("the server already holds the local values")))
            else:
                body = {ID_FIELD[table]: oid}
                body.update({f: to_rest(table, col, c["fields"][col]["local"]) for col, f in fields.items()})
                calls.append(dict(item, method="PUT", path=f"/{ENTITY[table]}", body=[body]))
    # the fields sent, without the ids that only say which object or activities are meant (the label names them)
    ids_only = ("ObjectId", "ProjectObjectId", "ActivityObjectId", "PredecessorActivityObjectId",
                "SuccessorActivityObjectId", "UDFTypeObjectId", "ForeignObjectId", "ActivityCodeObjectId",
                "ActivityCodeTypeObjectId", "UserObjectId")
    def shown(x: dict) -> str:
        """The fields of a call's body beside the ids that only say which object is meant ('' when none)."""
        fields = [f"{k} = {v!r}" for k, v in x["body"][0].items() if k not in ids_only] if x["body"] else []
        return ": " + ", ".join(fields) if fields else ""

    lines = [_t("{n}. {method} {label}{rest}", n=i + 1, method=x["method"], label=x["label"],
                rest=(f" ({x['project']})" if x.get("project") else "")
                + shown(x)) for i, x in enumerate(calls)]
    counts = {level: 0 for level in RISK_LEVELS}
    for x in calls:
        counts[x["risk"]] += 1
    return {"calls": calls, "already_done": done, "conflicts": conflicts, "unsupported": unsupported,
            "plan": lines or [_t("Nothing to send.")], "risk": counts,
            "reschedule_needed": counts["medium"] + counts["high"] > 0}


def _created_id(answer: Any) -> Optional[int]:
    """One object per call. Release 25 documents a string, 26 a string array."""
    if isinstance(answer, list):
        if len(answer) != 1:
            return None
        answer = answer[0]
    if isinstance(answer, str):
        text = answer.strip()
        if not (text.isascii() and text.isdecimal() and len(text) <= 10):
            return None
        answer = int(text)
    # ObjectId is int32. JSON true must never become ObjectId 1.
    if type(answer) is int and 0 < answer <= 2_147_483_647:
        return answer
    return None


def _resolve(body: Optional[list], created: dict) -> Optional[list]:
    """A call's body with the local ids of activities and WBS nodes created earlier in this push replaced by the
    server's."""
    if not body or not created:
        return body
    new_tasks = {local: server for (table, local), server in created.items() if table == "TASK"}
    new_wbs = {local: server for (table, local), server in created.items() if table == "PROJWBS"}
    if not new_tasks and not new_wbs:
        return body
    out = []
    for row in body:
        row = dict(row)
        for k in ("PredecessorActivityObjectId", "SuccessorActivityObjectId", "ActivityObjectId", "ForeignObjectId"):
            v = row.get(k)
            if type(v) is int and v in new_tasks:
                row[k] = new_tasks[v]
        for k in ("WBSObjectId", "ParentObjectId"):
            v = row.get(k)
            if type(v) is int and v in new_wbs:
                row[k] = new_wbs[v]
        out.append(row)
    return out


def apply(sess, calls: list[dict], journal: str) -> dict:
    """Send the calls in order, stop at the first failure. Every outcome is appended to the journal (JSON lines).
    Returns {sent: [...], failed: {...} or None, created: {(table, local id): server id}}."""
    sent, created = [], {}
    os.makedirs(os.path.dirname(journal), exist_ok=True)
    with open(journal, "a", encoding="utf-8") as fh:
        for x in calls:
            body = _resolve(x["body"], created)
            rec = {"ts": datetime.now().isoformat(timespec="milliseconds"), "method": x["method"],
                   "table": x["table"], "action": x["action"], "object_id": x["object_id"], "label": x["label"],
                   "body": body}
            server_id = None
            try:
                res = sess.call(x["method"], x["path"], body=body, name=f"push {x['label']}")
                if x["method"] == "POST":  # a creation (a UDF value or code value set: its action counts as update)
                    if x["table"] in KEYED:  # no ObjectId: the server answers the created object (or true)
                        if not res:
                            raise PushError(_t("the server did not confirm the new {label}: {answer!r}",
                                               label=x["label"], answer=res))
                    else:
                        server_id = _created_id(res)
                        if server_id is None:
                            raise PushError(_t("the server did not return the new ObjectId: {answer!r}", answer=res))
                        created[(x["table"], x["object_id"])] = server_id
                        rec["server_id"] = server_id
                elif res is not True:
                    raise PushError(_t("The server did not confirm {method} with true. Check the change in P6 EPPM.",
                                       method=x["method"]))
            except ValueError as e:
                rec.update(ok=False, error=str(e))
                fh.write(json.dumps(rec, default=str) + "\n")
                return {"sent": sent, "failed": dict(rec, label=x["label"]), "created": created}
            rec["ok"] = True
            fh.write(json.dumps(rec, default=str) + "\n")
            fh.flush()
            sent.append(dict(x, body=body, **({"server_id": server_id} if server_id is not None else {})))
    return {"sent": sent, "failed": None, "created": created}


def remap(con, table: str, local: int, server: int) -> None:
    """Give an object created on the server its ObjectId in the working copy: its row and what names it."""
    for t, col in REMAP.get(table, ()):
        have = {r[1].lower() for r in con.execute(f'PRAGMA table_info("{t}")')}
        if col in have:
            con.execute(f'UPDATE "{t}" SET {col} = ? WHERE {col} = ?', (server, local))
