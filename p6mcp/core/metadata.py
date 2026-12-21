"""Plain-language P6 data dictionary, enum vocabularies and field explanations.

The curated content follows Oracle Primavera P6 naming and the XER field
conventions used by this project.  Lookups never require a database.  Unknown
fields receive a conservative naming-convention description and are marked
``inferred: true`` so callers can distinguish an inference from documented
knowledge.
"""

from __future__ import annotations

from typing import Any, Optional

from p6mcp.messages import _t


TABLES: dict[str, str] = {
    "PROJECT": "One row per project; baseline copies have project_flag='N'.",
    "PROJWBS": "Work breakdown structure nodes; the project root has proj_node_flag='Y'.",
    "TASK": "Activities, the core schedule records.",
    "TASKPRED": "Predecessor relationships with type and lag.",
    "TASKRSRC": "Resource and role assignments with quantities, dates and costs.",
    "RSRC": "The resource pool: labor, material and nonlabor equipment.",
    "ROLES": "Role dictionary used for role-based planning.",
    "RSRCRATE": "Resource price and availability rates by effective date.",
    "ROLERATE": "Role price and availability rates by effective date.",
    "RSRCCURV": "Resource distribution curves.",
    "RCATTYPE": "Resource code type definitions.",
    "RCATVAL": "Resource code values.",
    "ROLECATTYPE": "Role code type definitions.",
    "ROLECATVAL": "Role code values.",
    "ROLELIMIT": "Role availability limits over time.",
    "SHIFT": "Resource shift definitions.",
    "SHIFTPER": "Periods within a resource shift.",
    "CALENDAR": "Calendars; clndr_data holds the work week, shifts and exceptions.",
    "ACCOUNT": "Cost account breakdown structure.",
    "PROJCOST": "Project expenses and non-resource costs.",
    "FINTMPL": "Financial period template.",
    "FINDATES": "Financial period calendar.",
    "TASKFIN": "Stored past-period actuals at activity level.",
    "TRSRCFIN": "Stored past-period actuals at assignment level.",
    "CURRTYPE": "Currency definitions and display formats.",
    "UMEASURE": "Units of measure for material resources.",
    "OBS": "Organizational breakdown structure used for WBS ownership.",
    "POBS": "Project organization breakdown structure.",
    "PCATTYPE": "Project code type definitions.",
    "PCATVAL": "Project code values.",
    "PROJPCAT": "Assignments of project codes to projects.",
    "WBSBUDG": "WBS spending and benefit budgets by date.",
    "WBSMEMO": "Notebook entries attached to WBS nodes.",
    "WBSSTEP": "WBS milestones used for weighted percent complete.",
    "WBSRSRC": "Resource or role assignments attached to WBS nodes.",
    "DOCUMENT": "Work products and documents.",
    "TASKDOC": "Links between documents and activities.",
    "TASKFDBK": "Activity feedback notes.",
    "TASKNOTE": "General activity notes.",
    "TASKMEMO": "Notebook entries on activities.",
    "TASKPROC": "Activity steps with weights and completion percentages.",
    "PROJRISK": "Project risks.",
    "TASKRISK": "Links between risks and activities.",
    "ACTVTYPE": "Activity code type definitions.",
    "ACTVCODE": "Activity code values.",
    "TASKACTV": "Activity code assignments.",
    "UDFTYPE": "User-defined field definitions.",
    "UDFVALUE": "User-defined field values per entity.",
    "SCHEDOPTIONS": "Per-project scheduling options (the XER representation of PROJPROP scheduling options).",
    "MEMOTYPE": "Notebook topic definitions.",
    "COSTTYPE": "Expense category definitions.",
    "RISKTYPE": "Risk category definitions.",
}

FIELDS: dict[str, str] = {
    "task_code": "Activity ID as shown in P6; unique within a project.",
    "task_name": "Activity description.",
    "proj_short_name": "Project ID as shown in P6.",
    "wbs_short_name": "WBS code segment; the full path joins segments with a separator.",
    "guid": "Globally unique identifier, stable across exports.",
    "status_code": "Activity status: TK_NotStart, TK_Active, TK_Complete.",
    "task_type": "Activity type: task dependent, resource dependent, milestone, LOE or WBS summary.",
    "duration_type": "How P6 rebalances duration, units and units per time.",
    "complete_pct_type": "Which percent complete drives the activity: duration, units or physical.",
    "phys_complete_pct": "Physical percent complete entered by the planner.",
    "target_drtn_hr_cnt": "Original planned duration in hours.",
    "remain_drtn_hr_cnt": "Remaining duration in hours; drives forecast finish.",
    "total_float_hr_cnt": "Total float in hours before the project finish slips.",
    "free_float_hr_cnt": "Free float in hours before a successor moves.",
    "act_start_date": "Actual start; present once work has begun.",
    "act_end_date": "Actual finish; present only when the activity is complete.",
    "early_start_date": "Earliest start from the forward pass.",
    "early_end_date": "Earliest finish from the forward pass.",
    "late_start_date": "Latest start that preserves the project finish.",
    "late_end_date": "Latest finish that preserves the project finish.",
    "target_start_date": "Planned start.",
    "target_end_date": "Planned finish.",
    "expect_end_date": "Expected finish entered by a resource.",
    "suspend_date": "Date work was suspended.",
    "resume_date": "Date suspended work resumed.",
    "restart_date": "Remaining-work start for an in-progress activity.",
    "reend_date": "Remaining-work finish for an in-progress activity.",
    "last_recalc_date": "Project data date, the as-of moment of the schedule.",
    "next_data_date": "Planned data date of the next update.",
    "plan_start_date": "Project planned start.",
    "plan_end_date": "Project planned finish.",
    "scd_end_date": "Must-finish-by date for the project.",
    "cstr_type": "Primary constraint type (see the cstr_type enum).",
    "cstr_date": "Date the primary constraint applies to.",
    "cstr_type2": "Secondary constraint type.",
    "cstr_date2": "Date the secondary constraint applies to.",
    "driving_path_flag": "Y when the last schedule run put the activity on the longest path.",
    "float_path": "Float path number when multiple float paths were calculated.",
    "float_path_order": "Position within the float path.",
    "critical_drtn_hr_cnt": "Float threshold at or below which the activity is critical.",
    "critical_path_type": "Whether criticality uses total float or longest path.",
    "pred_type": "Relationship type: PR_FS, PR_SS, PR_FF, PR_SF.",
    "lag_hr_cnt": "Lag in hours; negative values are leads.",
    "pred_task_id": "task_id of the predecessor.",
    "rsrc_type": "Resource type: RT_Labor, RT_Mat, RT_Equip.",
    "target_qty": "Budgeted units on the assignment.",
    "remain_qty": "Remaining units on the assignment.",
    "act_reg_qty": "Actual regular units.",
    "act_ot_qty": "Actual overtime units.",
    "target_cost": "Budgeted cost.",
    "act_reg_cost": "Actual regular cost.",
    "act_ot_cost": "Actual overtime cost.",
    "remain_cost": "Remaining cost.",
    "cost_per_qty": "Price per unit used for the assignment.",
    "max_qty_per_hr": "Maximum resource availability per hour; drives over-allocation.",
    "curv_id": "Resource curve controlling how units spread over the activity.",
    "target_qty_per_hr": "Budgeted units per time unit.",
    "clndr_data": "Encoded work week, shifts and holiday exceptions.",
    "day_hr_cnt": "Hours per working day; divisor for hours-to-days conversion.",
    "week_hr_cnt": "Hours per working week.",
    "clndr_type": "Calendar scope: global, project or resource.",
    "base_clndr_id": "Calendar this one inherits from.",
    "project_flag": "Y for a live project, N for a baseline copy.",
    "orig_proj_id": "For a baseline, the project it was copied from.",
    "sum_base_proj_id": "Baseline compared against by a live project.",
    "ev_compute_type": "How earned value percent complete is derived for a WBS node.",
    "proj_node_flag": "Y when the WBS row is the project root node.",
    "parent_wbs_id": "Parent WBS node; null at the root.",
    "acct_short_name": "Cost account code.",
    "acct_name": "Cost account name.",
    "wbs_name": "WBS node description.",
}

ENUMS: dict[str, dict[str, str]] = {
    "task_type": {
        "TT_Task": "Task Dependent", "TT_Rsrc": "Resource Dependent", "TT_Mile": "Start Milestone",
        "TT_FinMile": "Finish Milestone", "TT_LOE": "Level of Effort", "TT_WBS": "WBS Summary",
    },
    "status_code": {"TK_NotStart": "Not Started", "TK_Active": "In Progress", "TK_Complete": "Completed"},
    "cstr_type": {
        "CS_ALAP": "As Late As Possible", "CS_MEO": "Finish On", "CS_MEOA": "Finish On or After",
        "CS_MEOB": "Finish On or Before", "CS_MANDFIN": "Mandatory Finish",
        "CS_MANDSTART": "Mandatory Start", "CS_MSO": "Start On", "CS_MSOA": "Start On or After",
        "CS_MSOB": "Start On or Before",
    },
    "pred_type": {"PR_FS": "Finish to Start", "PR_SS": "Start to Start", "PR_FF": "Finish to Finish",
                  "PR_SF": "Start to Finish"},
    "rsrc_type": {"RT_Labor": "Labor", "RT_Mat": "Material", "RT_Equip": "Nonlabor (Equipment)"},
    "duration_type": {
        "DT_FixedDrtn": "Fixed Duration & Units/Time", "DT_FixedQty": "Fixed Units",
        "DT_FixedDUR2": "Fixed Duration & Units", "DT_FixedRate": "Fixed Units/Time",
    },
    "complete_pct_type": {"CP_Phys": "Physical", "CP_Drtn": "Duration", "CP_Units": "Units"},
    "critical_path_type": {"CT_TotFloat": "Total Float", "CT_DrivPath": "Longest Path"},
    "clndr_type": {"CA_Base": "Global", "CA_Project": "Project", "CA_Rsrc": "Resource"},
    "wbs_status": {"WS_Open": "Active", "WS_Closed": "Inactive", "WS_Planned": "Planned",
                   "WS_NotStarted": "What-If", "WS_Template": "Template"},
    "ev_compute_type": {
        "EC_Cmp_pct": "Activity Percent Complete", "EC_Milestone_pct": "WBS Milestones Percent Complete",
        "EC_Zero_pct": "0/100 Percent Complete", "EC_Fifty_pct": "50/50 Percent Complete",
        "EC_Custom_pct": "Custom Percent Complete", "EC_Eff": "Planned Value with Planned Dates",
    },
    "udf_data_type": {
        "FT_TEXT": "Text", "FT_FLOAT": "Number", "FT_INT": "Integer", "FT_MONEY": "Cost",
        "FT_START_DATE": "Start Date", "FT_END_DATE": "Finish Date", "FT_STATICTYPE": "Indicator",
        "FT_FLOAT_2_DECIMALS": "Number (2 decimals)", "FT_CODE": "Activity Code",
    },
}


def _field_type(field: str) -> str:
    f = field.lower()
    if f == "guid" or f.endswith("_guid") or f == "clndr_data":
        return "str"
    if f.endswith("_date"):
        return "date"
    if f.endswith("_flag"):
        return "bool"
    if f.endswith(("_id", "_num", "_level", "_type_id")):
        return "int"
    if f.endswith(("_cnt", "_qty", "_cost", "_pct", "_factor", "_rate", "_wt", "_value", "_amount", "_per_hr")):
        return "float"
    return "str"


def _infer(field: str, parsed_as: str) -> str:
    hints = {"date": "A date value.", "bool": "A Y/N flag.", "int": "An identifier or whole number.",
             "float": "A numeric quantity.", "str": "A text value."}
    base = hints.get(parsed_as, "A field value.")
    if field.endswith("_id"):
        base = "A foreign key or identifier."
    elif field.endswith("_hr_cnt"):
        base = "A duration or float in hours."
    elif field.endswith("_cost"):
        base = "A monetary amount in the project currency."
    elif field.endswith("_qty"):
        base = "A quantity or units value."
    elif field.endswith("_pct"):
        base = "A percentage."
    return f"{base} This description is inferred from P6 naming conventions; no curated entry exists yet."


def explain_field(table: str, field: str) -> dict[str, Any]:
    """Explain a P6 table column, with units, enum values and an inferred flag for unknown fields."""
    table_u = (table or "").strip().upper()
    field_l = (field or "").strip().lower()
    if not table_u or not field_l:
        raise ValueError(_t("table and field must not be empty"))
    parsed = _field_type(field_l)
    description = FIELDS.get(field_l)
    inferred = description is None
    if inferred:
        description = _infer(field_l, parsed)
    out: dict[str, Any] = {
        "table": table_u,
        "field": field_l,
        "table_description": TABLES.get(table_u, "Not one of the tables in the curated P6 dictionary."),
        "description": description,
        "parsed_as": parsed,
        "inferred": inferred,
    }
    enum_key = {
        "status_code": "status_code", "task_type": "task_type", "cstr_type": "cstr_type",
        "cstr_type2": "cstr_type", "pred_type": "pred_type", "rsrc_type": "rsrc_type",
        "duration_type": "duration_type", "complete_pct_type": "complete_pct_type",
        "critical_path_type": "critical_path_type", "clndr_type": "clndr_type",
        "ev_compute_type": "ev_compute_type", "wbs_status": "wbs_status",
        "logical_data_type": "udf_data_type",
    }.get(field_l)
    if enum_key:
        out["values"] = ENUMS[enum_key]
    if field_l.endswith("_hr_cnt"):
        out["units"] = "hours"
    elif field_l.endswith("_cost"):
        out["units"] = "project currency"
    elif field_l.endswith("_qty"):
        out["units"] = "units (hours for labor/nonlabor, material units for RT_Mat)"
    elif field_l.endswith("_pct"):
        out["units"] = "percent (0-100)"
    return out


def enum_values(name: Optional[str] = None) -> dict[str, Any]:
    """Return one enum vocabulary or all known vocabularies."""
    if name is None:
        return {"enums": ENUMS}
    key = name.strip().lower()
    if key not in ENUMS:
        raise ValueError(_t("Unknown enum {name!r}. Known enums: {enums}", name=name, enums=sorted(ENUMS)))
    return {"enum": key, "values": ENUMS[key]}


def dictionary() -> dict[str, Any]:
    """The full curated data dictionary and naming conventions."""
    return {
        "tables": TABLES,
        "fields": FIELDS,
        "enums": ENUMS,
        "conventions": {
            "_hr_cnt": "duration or float in hours",
            "_qty": "units (hours for labor, material units otherwise)",
            "_cost": "money in the project currency",
            "_flag": "Y/N boolean",
            "_date": "P6 date-time, normally YYYY-MM-DD HH:MM",
            "_id": "identifier or foreign key",
            "_pct": "percentage 0-100",
        },
    }
