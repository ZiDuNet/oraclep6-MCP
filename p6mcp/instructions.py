"""Server instructions: the text every MCP client receives when it connects (serverInfo instructions).

Built-in lines ship with the app; the user can turn them off (except the locked write rule) and add their own
lines in the Settings app (Instructions page): config keys `instructions_disabled` (built-in ids) and
`custom_instructions` ([{text, enabled}]). The server builds the text once at startup, so a change takes
effect when the MCP client restarts the server.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

HEADER = "Primavera P6 Professional database (standalone SQLite)."
EPPM_HEADER = "Primavera P6 EPPM server, read through a local working copy of the pulled projects."
PMDB_HEADER = "Primavera P6 Professional on SQL Server or Oracle (local read-only copy)."
CUSTOM_HEADER = "User instructions (follow them in every answer):"
MAX_CUSTOM = 30          # custom lines kept in the config
MAX_CUSTOM_CHARS = 1000  # characters of one custom line


@dataclass(frozen=True)
class Line:
    id: str
    text: str
    locked: bool = False  # always sent: the two-step write rule protects the database
    eppm: Optional[str] = None  # the text sent instead on a P6 EPPM server (P6 Professional is not involved)


BUILTIN: tuple[Line, ...] = (
    Line("names", "Name projects by Project ID (p6_list_projects) and activities by Activity ID."),
    Line("days", "Durations and float are in days of each activity's calendar."),
    Line("lag", "Lag days use the project's lag calendar option (see lag_rule)."),
    Line("f9", "Dates and float come from the last P6 schedule run (F9); edits do not reschedule.",
         eppm="Dates and float come from the last schedule run on the server; edits do not reschedule."),
    Line("writes", "Writes take two calls: dry_run=true (default) returns the plan and a confirmation_token; after "
                   "the user's explicit yes, repeat the call with dry_run=false and that token (and confirmation_text "
                   "if asked). P6 must be closed. Then ask the user to press F9 in P6.", locked=True,
         eppm="Writes take two calls: dry_run=true (default) returns the plan and a confirmation_token; after "
              "the user's explicit yes, repeat the call with dry_run=false and that token (and confirmation_text "
              "if asked)."),
    Line("diagnose", "p6_diagnose explains configuration errors."),
    Line("planned", "Planned dates are never written; new activities come from p6_add_activities or p6_import_xer.",
         eppm="Planned dates are never written; new activities are added in P6 EPPM, then pulled."),
    Line("paging", "List tools return {total, offset, returned, next_offset, rows}: pass offset=next_offset for the "
                   "next page (null = last). Rows leave null values out (an absent key means null): detail='full' "
                   "gives every key, fields= keeps the keys named."),
    Line("overview", "Overview first: p6_project_summary."),
    Line("sql", "Use p6_sql_select only when no other tool fits."),
)
BY_ID = {ln.id: ln for ln in BUILTIN}
# Added only when the data source is a P6 EPPM server (3.0.0), where the header and the lines with an eppm text
# change too: P6 Professional is neither open nor run there, and the skills say "press F9 in P6".
EPPM_LINE = ("P6 EPPM server mode: tools read a local working copy (p6_eppm_pull) and edits change only that copy. "
             "Send them with p6_eppm_push after the user's yes. Where a tool or skill says to press F9 in P6, use "
             "p6_eppm_schedule instead, with the user's yes.")

# The default build() stays English for compatibility. The Qt page and a server configured for
# Simplified Chinese request these translations explicitly. Tool names, parameters and result keys
# stay literal because clients pass them back to the tools.
ZH = {
    HEADER: "Primavera P6 Professional 数据库（单机版 SQLite）。",
    EPPM_HEADER: "Primavera P6 EPPM 服务器，通过已拉取项目的本地工作副本读取数据。",
    PMDB_HEADER: "SQL Server 或 Oracle 上的 Primavera P6 Professional（本地只读副本）。",
    CUSTOM_HEADER: "用户自定义指令（每次回答都要遵循）：",
    EPPM_LINE: "P6 EPPM 服务器模式：工具读取 p6_eppm_pull 创建的本地工作副本，编辑仅修改该副本。"
               "经用户明确同意后，使用 p6_eppm_push 推送更改。工具或技能要求在 P6 中按 F9 时，"
               "改为在用户明确同意后调用 p6_eppm_schedule。",
}
ZH.update({
    ln.text: text for ln, text in zip(BUILTIN, (
        "使用项目 ID 指代项目（p6_list_projects），使用作业 ID 指代作业。",
        "工期和浮时以各作业日历的天数表示。",
        "时滞天数采用项目的时滞日历选项（参见 lag_rule）。",
        "日期和浮时取自 P6 上次排程（F9）的结果，编辑不会自动重新排程。",
        "写入需要两次调用：dry_run=true（默认）返回变更计划和 confirmation_token。"
        "用户明确同意后，使用 dry_run=false 和该令牌再次调用，并在要求时提供 confirmation_text。"
        "必须关闭 P6，然后请用户在 P6 中按 F9 排程。",
        "p6_diagnose 用于解释配置错误。",
        "不得直接写入计划日期。新作业通过 p6_add_activities 或 p6_import_xer 创建。",
        "列表工具返回 {total, offset, returned, next_offset, rows}。传入 offset=next_offset 获取下一页，"
        "null 表示最后一页。数据行省略 null 值，缺少键即表示 null。detail='full' 返回所有键，"
        "fields= 仅保留指定键。",
        "先调用 p6_project_summary 查看项目概览。",
        "仅在没有其他合适工具时使用 p6_sql_select。",
    ), strict=True)
})
ZH.update({
    BUILTIN[3].eppm: "日期和浮时取自服务器上次排程的结果，编辑不会自动重新排程。",
    BUILTIN[4].eppm: "写入需要两次调用：dry_run=true（默认）返回变更计划和 confirmation_token。"
                      "用户明确同意后，使用 dry_run=false 和该令牌再次调用，并在要求时提供 confirmation_text。",
    BUILTIN[6].eppm: "不得直接写入计划日期。新作业在 P6 EPPM 中添加，然后重新拉取。",
})


def enabled(line: Line, cfg: Optional[dict]) -> bool:
    return line.locked or line.id not in set((cfg or {}).get("instructions_disabled") or [])


def custom_lines(cfg: Optional[dict]) -> list[str]:
    """The user's own lines that are on, in their order (blank ones skipped)."""
    out = []
    for item in (cfg or {}).get("custom_instructions") or []:
        text = " ".join(str(item.get("text", "")).split())  # one line each: the list stays readable
        if text and item.get("enabled", True):
            out.append(text)
    return out


def _text(text: str, lang: Optional[str]) -> str:
    return ZH.get(text, text) if lang == "zh" else text


def line_text(line: Line, cfg: Optional[dict] = None, lang: Optional[str] = None) -> str:
    """One built-in line for the settings page, including the P6 EPPM variant when it applies."""
    eppm = (cfg or {}).get("data_source") == "eppm"
    return _text(line.eppm if eppm and line.eppm else line.text, lang)


def build(cfg: Optional[dict] = None, lang: Optional[str] = None) -> str:
    """The instructions sent to clients under these settings (None: the built-in English text)."""
    eppm = (cfg or {}).get("data_source") == "eppm"
    head = EPPM_HEADER if eppm else PMDB_HEADER if (cfg or {}).get("data_source") == "pmdb" else HEADER
    lines = [_text(head, lang)] + ["- " + line_text(ln, cfg, lang) for ln in BUILTIN if enabled(ln, cfg)]
    if eppm:
        lines.append("- " + _text(EPPM_LINE, lang))
    mine = custom_lines(cfg)
    if mine:
        lines += [_text(CUSTOM_HEADER, lang)] + ["- " + t for t in mine]
    return "\n".join(lines)


def check(cfg: dict) -> list[str]:
    """Shape errors of the instruction keys of a config dict (used by config.validate)."""
    errs = []
    off = cfg.get("instructions_disabled", [])
    if not isinstance(off, list) or not all(isinstance(x, str) for x in off):
        errs.append("instructions_disabled must be a list of instruction ids")
    items = cfg.get("custom_instructions", [])
    if not isinstance(items, list):
        return errs + ["custom_instructions must be a list"]
    if len(items) > MAX_CUSTOM:
        errs.append(f"custom_instructions holds at most {MAX_CUSTOM} lines")
    for i, it in enumerate(items):
        if not isinstance(it, dict) or not isinstance(it.get("text"), str) or not it["text"].strip():
            errs.append(f"custom_instructions[{i}] must be an object with a non-empty text")
        elif len(it["text"]) > MAX_CUSTOM_CHARS:
            errs.append(f"custom_instructions[{i}].text is longer than {MAX_CUSTOM_CHARS} characters")
        elif not isinstance(it.get("enabled", True), bool):
            errs.append(f"custom_instructions[{i}].enabled must be true or false")
    return errs
