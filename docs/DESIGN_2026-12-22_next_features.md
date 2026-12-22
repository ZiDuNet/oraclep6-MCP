# 设计说明：下一阶段三项能力（待审核，尚未实现）

- 日期：2026-12-22
- 仓库：`ZiDuNet/oraclep6-MCP`，分支 `commercialization`，基线提交 `6a5c2b3`
- 依据：`research/repo-review-2026-12-22/` 下 6 个开源仓库的实际代码/文档（totalfloat、horizun-msproject-mcp、open-planner-studio、awesome-aeco/p6xer-mcp-server、FTDWW/p6xer-cpm-mcp、caiyuze-cpu/p6-schedule-toolkit）
- 状态：**设计稿已审核（2026-12-22），5 个待确认点的答复见 §7.3；按 M1 → M5 实施，尚未开始实现**。本文只描述改什么、加什么工具、怎么测，不含实现。

## 0. 总览

| 编号 | 能力 | 借鉴来源（只借思路，不复制代码） | 新增工具 | 新/改模块 |
|---|---|---|---|---|
| A（P0） | 历史工期/逻辑库 + 计划起草 | Horizun `schedule_learn` / `schedule_generate` / `schedule_sequence` | `p6_library_learn`、`p6_library_show`、`p6_library_draft`（3 个） | 新 `p6mcp/core/library.py`、新 `p6mcp/tools/library.py`、新 Skill |
| B1（P1） | Earned Schedule（ES / SPI(t) / EAC(t)） | Horizun `EarnedValue.cs` 的 earned schedule；totalfloat `evm` crate、TF-041 | `p6_earned_schedule`（1 个） | `p6mcp/core/reporting.py`、`p6mcp/tools/reporting.py` |
| B2（P1） | 完工移动归因（哪些改动移动了完工、各多少） | totalfloat `attribute`（TF-044）；awesome-aeco `compare_xer_files` 的 slip drivers | `p6_finish_attribution`（1 个） | 新 `p6mcp/core/attribution.py`，复用 `p6_schedule_whatif` 的内存试算 |
| C1（P2） | XER 脱敏导出（anonymize） | totalfloat `anonymize`（docs/ANONYMIZATION.md） | `p6_xer_anonymize`（1 个） | 新 `p6mcp/core/anonymize.py`；`p6mcp/tools/xer_workspace.py` 加 1 个工具 |
| C2（P2） | 编号规则手册（每条算法一条规则、带出处/实现/测试） | totalfloat `docs/rules/TF-001..TF-044` 的结构 | 无新工具 | 新 `docs/rules/`、新 `tests/test_rules_docs.py` |

新增工具合计 **6 个**，工具总数 **104 → 110**。

建议实施顺序：**C2 规则手册（先把现有引擎写成规则，后面 B1/B2/A 的新规则顺手并入）→ B1 → B2 → C1 → A**。每个里程碑单独提交，前一个全绿再开下一个。

---

## 1. 新工具必须同步改的地方（每个工具都适用）

本仓库有几条会被测试卡住的硬约定，实施时逐项勾掉：

1. **装饰器**：`p6mcp/tools/<family>.py` 顶层函数 `def p6_xxx(...)`，`@_tool(annotations={...})` 必须是**字面量 dict、四个 bool、顺序固定** `readOnlyHint, destructiveHint, idempotentHint, openWorldHint`（`tests/test_policy.py::test_hints_are_literal_in_the_source`）。
2. **`p6mcp/policy.py`**：`TOOL_KIND[name]` 必须登记；不需要数据库的工具加入 `NO_DB_TOOLS`；`p6_earned_schedule`、`p6_finish_attribution`、`p6_library_show`、`p6_library_draft` 为 `READ`（自动进入 Review 档）；`p6_library_learn` 为 `FILE`（与 `p6_export_*` 同档，只在 Full 档列出，不需 `allow_writes`）；`p6_xer_anonymize` 为 `WRITE`（与 `p6_xer_write` / `p6_xer_transform` 一致，走 `_plan_gate` 两步确认，`confirm=True` 才写文件）。
3. **消息中文化**：新增 `_t("...")` 文案要在 `p6mcp/locales/tools/zh.json`、`fr.json` 补全（`python tools/tool_messages.py --check`；`tests/test_tool_messages.py` 校验完整）。
4. **清单类文件重新生成**：
   - `python tools/gen_since.py`（写 `p6mcp/data/since.json`，新工具/新参数标为 `next`，`tests/test_since.py` 校验）；
   - `python tools/gen_docs.py --check` 通过（`tests/test_registry.py` 校验 README 工具表）；
   - `python tools/build_site.py`（`tests/test_site.py` 校验 `site/` 不过期），并把 `tests/test_site.py:35` 的 `len(tools) == 104` 改成 110（按实际新增数），注释补上版本说明。
5. **测试**：每个能力一个 `tests/test_<feature>.py`，用 `p6` / `server` fixture 和 `tests/fixtures/make_db.py` 的合成库（可参照 `tests/test_earned_value.py` 的 `enrich` 方式加列/加行，改完 `p6.s._cols_cache.clear()`）。
6. **只读与 EPPM 边界**：A、B1、B2 都是只读（不写数据库，只在内存/文件里算），本地 SQLite、只读库、XER 模式、EPPM 工作副本下都能用；C1 只碰 XER 文件，不碰数据库。

---

## 2. A（P0）：历史工期/逻辑库 + 计划起草

### 2.1 目标

把"已完工项目里每类工序**实际干了多久**、**通常接在谁后面**"沉淀成本地可复用的库（JSON），再按用户给的工程范围生成一份**带依据的草案**；草案的 `items` 直接就是 `p6_add_activities(items=...)` 的形状，落库仍走已有的 `dry_run → confirmation_token → 确认文字` 流程。工具本身不写数据库、不调 LLM（确定性统计），由 Skill 串流程。

对应 Horizun 的思路：`schedule_learn`（挖掘实际工期与常规前置）、`schedule_generate`（据库起草），以及它的诚实性指标（"多少工序学到了前置、多少没有依据"）。

### 2.2 `p6_library_learn`（kind = `FILE`，需要数据库）

签名：

```
p6_library_learn(projects: Optional[list[str]] = None, group_by: Optional[list[str]] = None,
                 name: Optional[str] = None, output: Optional[str] = None,
                 min_samples: int = 3, include_unfinished: bool = False,
                 overwrite: bool = False) -> dict
```

- `projects`：Project ID 列表；缺省 = 当前库全部非模板活动项目（`PROJECT.project_flag <> 'N'`，沿用 `p6_list_projects` 的口径）。
- `group_by`：分组键，v1 支持三种记号，按顺序拼成一个组键（用 ` | ` 连接）：
  - `actv:<作业代码类型名>`：该作业在该代码类型下的代码值（`TASKACTV → ACTVTYPE / ACTVCODE`）；
  - `wbs_level:<n>`：从根往下第 n 级的 WBS 名称（`PROJWBS.wbs_name`）；
  - `udf:<UDF 标签>`：`UDFVALUE.udf_text / udf_code_id` 对应的文本（通过 `UDFTYPE` 解析）。
  - 缺省：`["actv:<PROJECT 里 seq_num 最小的代码类型>"]`，没有作业代码类型就退到 `wbs_level:2`，再没有就 `wbs_level:1`。
- `output`：库文件路径；缺省 `%LOCALAPPDATA%\P6MCP\libraries\<name 或 library>.json`（目录不存在则创建；已存在且 `overwrite=False` 拒绝）。这是一个 `FILE` 类工具：只写这个库文件，不写数据库、不写备份。
- 返回：各表的计数（读取项目数、作业数、入样作业数、被排除的原因计数）、每个组的 `n / mean / p10 / p50 / p90 / min / max`、`usable`（`n >= min_samples`）、写入路径、`warnings`（样本不足的组、被排除的作业类型、时区/日历缺失等）。

**取样口径（写进规则手册 P6R-021）：**

- 只取 `status_code = 'TK_Complete'`、`task_type = 'TT_Task'`（资源相关作业默认排除，可加选项）、`target_drtn_hr_cnt > 0`、有 `act_start_date` 与 `act_end_date` 的作业；`include_unfinished=True` 时对未开工/在途作业取 `target_drtn_hr_cnt`（在结果里标明 `basis = "planned"`）。
- 工期单位：**实际工作日** = `act_start_date → act_end_date` 在该作业挂的日历上按工作时段折算的天数（复用 `p6mcp/core/calendar.py` 的 `_Cal.work_days`，与引擎同一口径）；同时记录 `target_drtn_hr_cnt` 折算的计划天数，统计默认用实际值。
- 分位数方法固定为**线性插值**（同 Excel `PERCENTILE.INC` / NumPy 默认），在规则文档里写明公式；`p50` 即中位数。
- 小样本组（`n < min_samples`）照样记录但 `usable = false`，起草时**不会**被当成依据。

**逻辑（前置关系）学习口径：**

- 取同项目内 `TASKPRED`，两端都在入样作业集合里（跨项目关系、指向 LOE/WBS 汇总/里程碑的关系跳过并计数）。
- 对每个有序组对 `(前序组, 后续组)` 记录：`count`（关系条数）、`succ_activities`（涉及的后续作业数）、`share = count / succ_activities`（同组后续作业里有多大比例真的有这条前置）、各 `pred_type` 的数量、`lag_d_median / lag_d_p90`（`lag_hr_cnt` 按后续作业日历折算成天）。

**库文件结构（`schema_version: 1`）：**

```json
{
  "schema_version": 1,
  "library_id": "lib-20261222-xxxx",
  "name": "ethylene-epc",
  "created_at": "2026-12-22T10:00:00",
  "group_by": ["actv:Discipline", "wbs_level:2"],
  "source": {"projects": [{"project": "DEMO-A", "name": "...", "data_date": "2026-..-.."}],
             "min_samples": 3, "include_unfinished": false,
             "counts": {"activities": 0, "sampled": 0, "excluded": {"not_complete": 0, "loe": 0, "...": 0}}},
  "durations": {"<group>": {"n": 12, "basis": "actual_working_days", "mean": 8.3, "p10": 5.0,
                            "p50": 8.0, "p90": 12.0, "min": 4.0, "max": 15.0, "usable": true,
                            "samples": [{"project": "DEMO-A", "task_code": "A1010", "d": 8.0}]}},
  "logic": {"<from_group>|<to_group>": {"count": 9, "succ_activities": 10, "share": 0.9,
                                        "rel_types": {"FS": 9}, "lag_d_median": 0.0, "lag_d_p90": 0.0}},
  "warnings": []
}
```

`samples` 每组最多保留 200 条（防止大项目库文件膨胀），只用于给用户看依据，不参与统计。

### 2.3 `p6_library_show`（kind = `READ`，无数据库）

```
p6_library_show(library: Optional[str] = None, group: Optional[str] = None,
                offset: int = 0, limit: int = 50) -> dict
```

- `library=None`：列出默认目录（`%LOCALAPPDATA%\P6MCP\libraries`）下所有库文件的摘要（名称、创建时间、来源项目数、组数、入样作业数）。
- 给 `library`（路径或默认目录下的名字）：返回概要 + 分页的组列表（`group, n, p50, p10, p90, usable`）。
- 给 `group`：该组的完整统计 + 被学到的前置组排名（`from_group, share, count, rel_types, lag_d_median`）+ 至多 50 条样本。

### 2.4 `p6_library_draft`（kind = `READ`，无数据库）

```
p6_library_draft(library: str, scope: list[dict], stat: Literal["p50", "p80", "mean"] = "p50",
                 code_prefix: str = "A", start_number: int = 1000, wbs: Optional[str] = None,
                 min_share: float = 0.5, max_predecessors: int = 3,
                 lag: Literal["median", "none"] = "median") -> dict
```

- `scope`：`[{"name": "1#裂解炉基础开挖", "group": "土木", "wbs": "WBS-01", "qty": 1200}, ...]`；`group` 省略时 `name` 原样用作组键尝试匹配；`qty` 目前只回显、v1 不做生产率换算（见 2.7 待确认）。
- 每个条目产出（字段与 `p6_add_activities` 的 `items` 完全对齐）：

```json
{"task_code": "A1000", "task_name": "1#裂解炉基础开挖", "wbs": "WBS-01",
 "original_days": 8.0,
 "predecessors": [{"task_code": "A1001", "rel_type": "FS", "lag_days": 0.0}],
 "confidence": {"duration": {"source": "mined", "group": "土木", "n": 12, "stat": "p50", "spread_p10_p90": [5.0, 12.0]},
                "logic": [{"from_group": "测量放线", "share": 0.9, "count": 9}]}}
```
- 逻辑推导：对草案里每一对 `(i, j)`，查 `logic["<group_i>|<group_j>"]`，`share >= min_share` 且 `count >= min_samples` 才建立前置关系；同一后续作业最多取 `max_predecessors` 条（按 `share` 降序）。组键不唯一时（同一组键对应多个已学组）不猜，记入 `unresolved`。
- `stat="p80"`：在线性插值口径下取 80 分位（偏保守）；`mean` 取均值。
- 没有可用工期依据的条目：`original_days = null`，列入 `unresolved`，**不编造数字**。
- 返回还包含：`summary`（条目数、有工期依据数、有逻辑依据数、需人工补数数）、`library`（库名/路径/创建时间）、`assumptions`、`next_step`（把 `items` 原样传给 `p6_add_activities(project=..., items=<items>, dry_run=true)` 的提示）。
- 草案是纯 JSON，所以 XER-only 模式也能用：Skill 把 `items` 映射成 `p6_xer_edit` 的 `add_activity` 操作分批执行（`p6mcp/xer_workspace.py` 已有新增作业动作）。

### 2.5 配套 Skill（新增 `p6-history-draft`，中文/英文各一份）

流程固定为：

1. `p6_diagnose` 确认数据源与可写性。
2. 用户选历史项目 → `p6_library_learn(projects=[...], group_by=[...], name=...)`（`FILE`：只写库文件）。
3. `p6_library_show(library=...)` 给用户看样本数与分布，**样本不足的组要明说**。
4. 用户给范围/工程量 → `p6_library_draft(...)`。
5. 展示草案表（作业、工期、依据 n/p50、前置依据 share），列出 `unresolved` 与所有假设，等用户确认。
6. 可写本地库：`p6_add_activities(project=..., items=<items>, dry_run=true)` → 展示 `would_refuse / loops / would_do` → 用户确认后再 `dry_run=false` + `confirmation_token`；**每批 ≤ 500 条**，跨批前置按拓扑顺序拆批。XER 模式走 `p6_xer_edit`。EPPM 工作副本不写（`p6_add_activities` 在 EPPM 模式本来就被 `_eppm_refusal` 拒绝）。
7. 提醒：日期是预测，需在 P6 里 F9 后用 `p6_cpm_validate` 复核；`p6_edit_log` 可回滚。

Skill 的放置：仓库里既有从技能商店打包的核心技能（`p6mcp/data/core_skills/`，由 `tools/bundle_core_skills.py` 从商店目录生成），也有分发方本地扩展技能（`p6mcp/data/local_skills/`，`tools/bundle_local_skills.py` 校验）。本 Skill 属于我们自研分发内容，**放 `local_skills` 一套**（与 `p6-plan-cn` 同路径），不动 `core_skills` 的商店来源。

### 2.6 代码落点

| 文件 | 改动 |
|---|---|
| `p6mcp/core/library.py`（新，约 450 行） | SQL 抽取、组键解析、分位数/统计、逻辑对统计、库 JSON 读写（原子写）、草案生成；全部纯函数，便于单测 |
| `p6mcp/tools/library.py`（新，约 130 行） | 3 个 `@_tool` 包装 + 参数校验 + `_t` 消息 |
| `p6mcp/registry.py` | 需要时加 `LibraryStat = Literal["p50","p80","mean"]` 等类型别名（供签名用） |
| `p6mcp/policy.py` | `TOOL_KIND` 3 条；`NO_DB_TOOLS` 加 `p6_library_show`、`p6_library_draft` |
| `p6mcp/data/local_skills/p6-history-draft.json` + `tools/bundle_local_skills.py` | 新 Skill 与索引 |
| `p6mcp/locales/tools/zh.json`、`fr.json` | 新文案 |
| `p6mcp/data/since.json`、`README.md`、`site/` | 由 `gen_since.py` / `gen_docs.py` / `build_site.py` 重新生成 |

### 2.7 待确认 / v1 不做

- 数据源：按 §7.3 第 2 点，**本地 SQLite（含只读库、EPPM 工作副本的本地库）与 XER 工作区（`p6_xer_open` 打开的 `.xer`）都要支持**，不再要求先 `p6_import_xer` 入库；两种来源共用同一套取样口径（实际工作日折算、线性插值分位数、同样的排除计数与 warnings）。
- 生产率换算（`qty → 工期`，需要 UDF 提供工程量或单位换算）不做进 v1，只回显 `qty`；后续如有工程量 UDF 再加 `qty_udf`。

### 2.8 测试（`tests/test_library.py`）

1. `p6_library_learn` 在 enriched 合成库上：只统计 `TK_Complete` 的 `TT_Task`，排除 LOE/WBS 汇总/里程碑并给出排除计数；`n / p50 / p10 / p90` 与手算值一致（固定一组已知数字，线性插值）。
2. `min_samples`：`n=2` 的组 `usable=false`，草案不给工期并在 `unresolved` 出现。
3. 只看 `group_by=["actv:..."]`、`["wbs_level:2"]`、`["udf:..."]` 三种组键各自的结果；默认组键选择。
4. 逻辑学习：配对计数、share、rel_type、lag 中位数；跨项目/LOE 关系被排除并计数。
5. `p6_library_draft`：有依据的条目 `original_days` 等于所选分位；前置关系按 `min_share/max_predecessors` 选取；`p80 >= p50`；`stat="mean"`。
6. **闭环校验**：把草案 `items` 直接传给 `p6_add_activities(project=..., items=..., dry_run=True)`，断言 `would_refuse` 为空（字段形状真的兼容）。
7. `p6_library_show`：`library=None` 列目录、给 `group` 返回样本、分页。
8. 路径与安全：`overwrite=False` 时已存在拒绝；默认目录落在 `config.localdata_dir()/libraries`；只读库下 `p6_library_learn` 可用；`p6_library_draft` 在无数据库时也能调用（`NO_DB_TOOLS`）。
9. 空库/无作业代码类型时不崩，返回 `unresolved` + 说明。

---

## 3. B1（P1）：Earned Schedule

### 3.1 定义与公式（引用公开文献：Lipke 2003；PMI *Practice Standard for Earned Schedule*）

沿用 `p6_progress_curve` 的三块已有数据：基线计划曲线（`_measure_rows(bid)` + `_Spread` 时间分布 + `_curve_items`）、数据日期的 EV（`cur["earned"]`，预算 × 各 WBS 节点挣值技术下的绩效百分比）、以及 `_value_at(items, t)` 的分段线性取值。

- `PV(t)`：基线计划日期下的累计计划价值（`measure='units'` 取人工与非人工资源；`'cost'` 取全部资源）。
- `EV`：数据日期上的挣值。
- **ES（Earned Schedule）**：满足 `PV(ES) = EV` 的时刻，在基线计划起止区间内用分段线性插值求根（不是按整月四舍五入）。
- `AT`（实际时间）：基线计划开始 → 数据日期。
- `SPI(t) = ES / AT`；`SV(t) = ES − AT`（时间为单位）。
- `PD`（计划工期）：基线计划开始 → 基线计划完成。
- `EAC(t) = AT + (PD − ES) / SPI(t)`；`forecast_finish = 基线计划开始 + EAC(t)`。
- 时间单位：内部用**日历日**计算（与 `_value_at` 的时间轴一致）；同时用项目日历 `_Cal` 给出**工作日**口径的 `AT / PD / ES / EAC(t)`（仅换算展示，不改变公式）。

### 3.2 工具签名与返回

```
p6_earned_schedule(project: ProjectId, baseline: Optional[ProjectId] = None,
                   measure: Measure = "units", resource: Optional[str] = None,
                   include_series: bool = False, period: Period = "month") -> dict
```

返回骨架：

```json
{"project": "DEMO-A", "data_date": "2026-06-30",
 "measure": {"kind": "units", "budget": 1200.0},
 "baseline": {"project": "...", "source": "project baseline (PROJECT.sum_base_proj_id)", "data_date": "..."},
 "earned": {"value": 540.0, "pct_of_budget": 45.0},
 "actual_time": {"calendar_days": 120.0, "working_days": 86.0},
 "planned_duration": {"calendar_days": 300.0, "working_days": 214.0},
 "earned_schedule": {"date": "2026-05-11", "calendar_days": 101.5},
 "spi_t": 0.8458, "sv_t": {"calendar_days": -18.5, "working_days": -13.0},
 "eac_t": {"calendar_days": 354.8, "forecast_finish": "2027-05-21"},
 "series": [{"period": "2026-01", "pv_cum": 100.0, "pv_pct": 8.3}],
 "checks": {"ev_equals_pv_at_es": true, "clamped_es": false, "spread": {"trsrcfin": 0, "taskfin": 12}},
 "note": "..."}
```

边界情况（全部写进 `note` / `checks`，不静默）：

- 无基线或基线没有计划值：报错并提示（同 `p6_progress_curve` 的 “No baseline: pass baseline= or set a project baseline in P6.”）。
- `EV = 0`：`ES = 基线开始`，`SPI(t) = null`，`EAC(t) = null`，`note` 说明。
- `EV ≥ PV(基线完成)`：`ES = 基线完成`，`clamped_es = true`（`SPI(t)` 仍按 `ES/AT`）。
- `AT = 0`（数据日期 ≤ 基线开始）：`SPI(t) = null`。
- 基线分布数据有 `unspread`（未落到时间段上的计划量）：在 `checks.spread` 与 `note` 里报告，与 `p6_progress_curve` 同口径。

### 3.3 代码落点

- `p6mcp/core/reporting.py`：新增 `_earned_schedule(base_items, dd, ev, ...)` 纯函数（输入 `_curve_items` 的 `planned` 列表与 `ev`，输出 ES/AT/PD/SPI(t)/EAC(t)），不改 `p6_progress_curve` 现有输出结构（避免破坏已发布 schema）。
- `p6mcp/tools/reporting.py`：新增 `p6_earned_schedule`，复用 `_measure_rows`、`_Spread`、`_curve_items`、`_ev_map`、`_value_at`、`_project_id`、`_baseline_pid`。参数与 `p6_progress_curve` 同名同义（`measure`、`resource`、`period`）。
- `p6mcp/policy.py`：`TOOL_KIND["p6_earned_schedule"] = READ`。
- 可选：`p6_project_summary` / `p6_progress_curve` 的 `note` 里加一句“见 p6_earned_schedule”，不改字段。

### 3.4 测试（`tests/test_earned_schedule.py`）

1. 手算网：基线 4 个等值周期（PV 100/200/300/400），数据日期在第 2 期结束时 `EV=150` → `ES` 落在第 1.5 期、`SPI(t)=ES/AT`、`EAC(t)` 与手算一致（容差 0.01 天）。
2. `EV=0`、`EV=预算`、`EV>PV(基线完成)`（`clamped_es=true`）、`AT=0` 四个边界。
3. `measure="cost"` 与 `measure="units"`、`resource=` 过滤各一条。
4. 无基线报错信息含 `baseline=` 提示；基线存在但无计划值时报错。
5. 结果自洽：`checks.ev_equals_pv_at_es` 为真；`to_date` 的 EV 与 `p6_progress_curve(project).to_date.earned` 完全相同。
6. 回归：`p6_progress_curve` 现有输出键集合未变（用 `tests/test_earned_value.py` 现有断言即可）。

---

## 4. B2（P1）：完工移动归因 `p6_finish_attribution`

### 4.1 目标

回答“完工日期从 before 到 after 移动了 N 天，是哪些改动造成的、各贡献多少”。借鉴 totalfloat 的 `attribute`（**留一法重放 + 报告未支持差异 + 残差**），不改数据库。

两种模式，二选一：

```
p6_finish_attribution(project: ProjectId, edits: Optional[WhatIfEdits] = None,
                      other: Optional[ProjectId] = None, milestones: Optional[list[ActivityId]] = None,
                      max_edits: int = 50) -> dict
```

**模式 1 `edits=[...]`**（与 `p6_schedule_whatif` 同一套 `WhatIfEdit` 词汇）：

- `before` = 引擎在未改网络上的结果（`compare_to="engine"` 口径）；`combined` = 依次应用全部 edits 后的结果。
- 对每条 edit `i`：
  - `solo_delta` = 只应用 edit `i` 时的完工移动；
  - `marginal_delta` = `combined_delta − (去掉 edit i 后的完工移动)`（留一法，反映真实贡献，含替代关键路径的效应）。
- `interaction = combined_delta − Σ marginal_delta`（非线性/交互项）；`share_pct = marginal_delta / combined_delta`（`combined_delta = 0` 时为 `null`）。
- 输出 `drivers` 按 `|marginal_delta|` 降序，同时给 `on_critical_path`（改前/改后）与 `kind`（duration/constraint/add_link/…）。
- 引擎运行次数 `1 + 2n`（solo 与留一各 n 次；全部在内存，单次为毫秒级）；`n > max_edits` 直接报错并提示按活动合并 edits。

**模式 2 `other=<Project ID>`**（上次更新 / 基线 → 当前项目）：

- 用 `p6_compare_projects` 的匹配口径（按 Activity ID）对 `other → project` 求差，把**可重放的差异**翻译成 `WhatIfEdit`：
  - 作业工期：`remain_drtn_hr_cnt` / `target_drtn_hr_cnt`（起止都未完成的按原工期，已开始按剩余工期；实现时按 `p6_update_activities` 的字段语义对齐 `WhatIfEdit.duration` 的 `remaining_days / original_days / add_remaining_days`）；
  - 逻辑：新增/删除关系（`task_code`、`rel_type`、`lag_days`）；
  - 关系参数：`rel_type` 或 `lag_hr_cnt` 变化；
  - 约束：`cstr_type / cstr_date` 变化。
- 以 `other` 的现存网络为 before 快照（`_net_snapshot` / `_cpm_load` 读 `other`），重放这些 edits，得到的模拟完工与 `project` 的引擎完工之差即 `residual_cd`。
- **未支持 / 未重放**（逐条列进 `unsupported`，带 `kind / task_code / field / before / after / why`）：进度与状态变化（实际开始/完成、完成百分比、状态、剩余工期随进度变化）、新增与删除作业、日历变化、WBS 移动、跨项目链接、资源与费用。v1 不把进度变化折算进归因。
- 若 `project` 没有上一条更新可比、或 `other == project`，直接报错。

返回骨架：

```json
{"project": "DEMO-A", "mode": "edits",
 "finish": {"before": "2027-03-01", "after": "2027-04-10", "delta_cd": 40.0, "delta_wd": 28.0},
 "milestones": [{"task_code": "M100", "delta_cd": 40.0}],
 "drivers": [{"rank": 1, "kind": "duration", "edit_index": 2, "task_code": "A1040", "task_name": "...",
              "solo_delta_cd": 30.0, "marginal_delta_cd": 40.0, "marginal_delta_wd": 28.0,
              "share_pct": 100.0, "on_critical_path": {"before": true, "after": true}}],
 "interaction_cd": 0.0,
 "unsupported": [], "residual_cd": null,
 "limits": {"edits": 3, "max_edits": 50, "engine_runs": 7},
 "caveat": "..."}
```

### 4.2 代码落点

- **先做一次不改行为的抽取**：`p6mcp/tools/engine.py` 里 `p6_schedule_whatif` 的 trial 构造与 `_whatif_apply` / `_whatif_assumptions` / `_finish_ties` / `_cpm_compare` 移到 `p6mcp/core/whatif.py`（或 `core/engine.py` 末尾），`p6_schedule_whatif` 改为调用它。回归靠现有 `tests/test_fragnet_whatif.py`、`tests/test_whatif_calendar.py`、`tests/test_engine_rules.py` 全绿。
- 新 `p6mcp/core/attribution.py`（约 300 行）：`attribute_edits()`、`attribute_other()`、差异→edits 的转换（`_diff_to_edits`）。
- `p6mcp/tools/engine.py`：新增 `p6_finish_attribution`（`READ` 注解）。
- `p6mcp/policy.py`：`TOOL_KIND["p6_finish_attribution"] = READ`。

### 4.3 测试（`tests/test_attribution.py`）

1. 串行链 4 个作业：只把关键作业 +10 天 → `delta_cd=10`，该 edit `marginal=10`、`share_pct=100`、`interaction=0`。
2. 两条平行链同为主要路径：两条各 +10 → 各自 `solo=10`，`marginal` 一条 10、另一条 0（或按留一法手算值），`interaction` 等于手算值。
3. 非关键作业加时长不到浮时 → `marginal=0`，仍列在 `drivers`（带 `solo_delta_cd`）。
4. 新增逻辑 makespan 缩短、`add_activity` fragnet 延迟各一条。
5. `other=` 模式：基线 → 当前（工期 +10、新增一条 FS 关系、一个约束变化）→ 归因与手算一致，`residual_cd == 0`；再改一条实际完成日期 → 出现在 `unsupported`。
6. `edits` 与 `other` 都传或都不传报错；`len(edits) > max_edits` 报错；`other == project` 报错。
7. 只读断言：调用前后数据库文件指纹不变（`conftest.fingerprint`）。

---

## 5. C1（P2）：XER 脱敏导出 `p6_xer_anonymize`

### 5.1 目标与边界

把一份 XER 里的**人员、组织、项目、活动、资源、代码、自定义字段等可识别文本**替换成稳定的假名，**数值、日期、工期、逻辑、日历时段原样保留**，使脱敏后的文件仍能跑全部离线分析（CPM、DCMA、EVM、关键路径）并得到相同数字。只处理文本列与 GUID，不改任何参与计算的数值列。

签名：

```
p6_xer_anonymize(source: str, output: str, memos: Literal["redact", "token", "keep"] = "redact",
                 keep_codes: bool = False, guids: Literal["token", "keep"] = "token",
                 extra_fields: Optional[list[str]] = None, keep_fields: Optional[list[str]] = None,
                 mapping_output: Optional[str] = None, overwrite: bool = False,
                 confirm: bool = False) -> dict
```

- `source`：XER 路径或 `p6_xer_open` 的 workspace id（与 `p6_xer_transform` 同口径）。
- `output`：输出 `.xer` 路径；已存在且 `overwrite=False` 拒绝。
- 两步确认：`confirm=False` 只返回计划（每个表要替换的列与值数量、前 5 个示例 token、`would_do`），`confirm=True` 才写文件（`_plan_gate` 绑定 dry-run 摘要，与 `p6_xer_transform` 完全一致）。

### 5.2 默认脱敏规则（`TABLE.column → 假名族`）

| 表.列 | 默认 |
|---|---|
| `PROJECT.proj_short_name` | `PRJ-001` |
| 各表 `create_user / update_user`、`PROJECT.add_by_name / checkout_user` | `USER-001`（全文件共享一张映射） |
| `PROJECT.web_local_root_path / proj_url` | 清空为 `""` |
| `PROJWBS.wbs_short_name / wbs_name` | `WBS-001` / `WBS Name 001`（两个族，保持可读层级关系：按首次出现编号） |
| `TASK.task_code` | `A0001`（`keep_codes=True` 时保留原编码） |
| `TASK.task_name` | `Activity 0001` |
| `RSRC.rsrc_short_name / rsrc_name / rsrc_title_name` | `RSRC-001` / `Resource 001` / `Title 001` |
| `RSRC.email_addr` / `employee_code` / `office_phone` / `other_phone` | `user001@example.invalid` / `EMP-001` / 空 / 空 |
| `ROLES.role_name` | `ROLE-001` |
| `ACTVTYPE.actv_code_type`；`ACTVCODE.actv_code_name / short_name` | `CodeType 001`；`CODE-001` / `C001` |
| `UDFTYPE.udf_type_name / udf_type_label`；`UDFVALUE.udf_text` | `UDF-001` / `UDF Label 001`；`TXT-001` |
| `CALENDAR.clndr_name`；`OBS.obs_name`；`FINTMPL.fintmpl_name` | `CAL-001`；`OBS-001`；`FMT-001` |
| `COSTTYPE / MEMOTYPE / RISKTYPE` 的 `*_name` | `TYPE-001` 起按表分族 |
| 所有 `*.guid`、`tmpl_guid` | 由 `sha256(seed + 表 + 原值)` 生成稳定的**伪 GUID**（`guids="token"`，默认）；`"keep"` 则保留 |
| 自由文本（见下） | 按 `memos` 处理 |

**自由文本 / 备注列**（`memos` 参数控制；上表是"全量脱敏"时的规则，**默认值按 §7.3 第 3 点改为不脱敏**：`memos="keep"`、`keep_codes=True`、`guids="keep"`，需显式指定才替换）：
`TASKMEMO.task_memo`、`TASKPROC.proc_descr`、`PROJCOST.cost_descr`、`ROLES.role_descr`、`PROJRISK.risk_descr`、`RSRC.rsrc_notes`、`OBS.obs_descr`、`TASKPRED.comments`、`TASKPROC.proc_name`、`PROJCOST.cost_name`、`PROJRISK.risk_name`。

- 默认 `redact`：替换为 `[redacted]`。原因：备注是自由文本，里面常有人名/地名/单位名，做 token 化**不能防止**正文泄漏（totalfloat 的 `argparse` 式 token 化同样不处理散文）。`token` 把整段替换为 `MEMO-001`；`keep` 原样保留并在结果 `warnings` 里提示“未脱敏的自由文本列”。
- `extra_fields`：追加要脱敏的 `TABLE.column`；`keep_fields`：从默认规则里排除（例如保留 `TASK.task_code` 或 `CURRTYPE.curr_short_name`）。`CURRTYPE.curr_short_name / curr_symbol` 默认**保留**（币种不是个人信息）。
- 映射规则：同一列族内按“表内行顺序首次出现”递增编号（确定性：同一输入总得同一输出）；跨表共享的只有 `USER`、`GUID` 两族。
- `mapping_output`：可选 JSON 路径，写 `{"TABLE.column": {"原值": "假名"}}`，用于必要时反查；结果里明确警告该文件含原始信息、不可外发。缺省不落盘。

### 5.3 保真校验（写文件前自动跑，结果放在返回里）

1. `rows_same`：每个表的行数与原文件一致；表集合一致；`%T` 顺序一致。
2. `ids_same`：所有 `*_id`、`seq_num`、`proj_id` 等整数列逐格相同。
3. `numbers_same`：所有数值/日期/布尔列（浮点、`*_date`、`*_flag`、`*_cnt`、`*_qty`、`*_cost`、`*_pct`、`*_hr_cnt` 等）逐格相同。
4. `validation`：对脱敏后的文档复用 `xer_workspace.validate_document(doc, brief=True)` 通过；`no_original_names`：抽查默认脱敏列里不再出现原值（备注列 `keep` 模式除外）。
5. 任何一项失败：**不写文件**，返回 `applied: false` 与 `refuse_reasons`。

### 5.4 代码落点

- 新 `p6mcp/core/anonymize.py`（约 260 行）：`ANON_RULES` 规则表（表 → 列 → 族/动作）、`anonymize_document(doc, *, memos, keep_codes, guids, extra_fields, keep_fields) -> (new_doc, mapping, report)`、`verify(original, anonymized, ...) -> dict`。复用 `xer_workspace.XerDocument` 的 `copy`、`table()`、`raw/set`、`validate_document`、`write_document`。
- `p6mcp/tools/xer_workspace.py`：新增 `p6_xer_anonymize`，参数类型 `XerMemoMode = Literal["redact","token","keep"]`、`XerGuidMode` 加进 `p6mcp/registry.py`。
- `p6mcp/policy.py`：`TOOL_KIND["p6_xer_anonymize"] = WRITE`；`NO_DB_TOOLS` 加入。

### 5.5 测试（`tests/test_xer_anonymize.py`）

1. 用现有 `xer_file` fixture：确认 `task_name / task_code / wbs_name / rsrc_short_name / proj_short_name / create_user` 的原文不在输出文件里；`%T` 顺序、行数、全部 id/日期/数值列与源一致。
2. `validate_document` 通过；产物能被 `p6_xer_open` + `p6_xer_validate` 重新打开。
3. 确定性：同输入两次输出字节相同；`keep_codes=True` 保留 `task_code`；`guids="keep"` 保留 GUID，默认时 GUID 变了但同值同假名。
4. `memos` 三种模式：`redact` 原文消失、`token` 变成 `MEMO-nnn`、`keep` 保留且 `warnings` 有提示。
5. `extra_fields` / `keep_fields` 生效；`mapping_output` 写出的映射能把假名对回原名。
6. 两步确认：`confirm=False` 不写文件、返回计划；`confirm=True` 写入；`overwrite=False` 已存在拒绝；`output` 非 `.xer` 拒绝。
7. 中文/GB18030 历史样例（参照 `tests/test_xer_workspace.py::test_real_historical_xer_gb18030_euro_byte_and_filter` 的样例来源，若仓库内没有可用的中文 XER 就现场构造一个 UTF-8 中文名 fixture）在脱敏后仍能正确编码与回读。

---

## 6. C2（P2）：编号规则手册 `docs/rules/`

### 6.1 目的

把离线引擎与分析的每条计算口径写成**带编号、带出处、带实现锚点、带回归测试**的规则文档，作为商业化时回答“你们的 F9 计算凭什么可信”的底稿。结构仿 totalfloat `docs/rules/`（README 索引 + 每条规则一个 md + sources + template），**文本全部按本仓库代码现状重写**。

### 6.2 目录结构

```
docs/rules/
  README.md                  目的、状态图例、编号规则 P6R-NNN、按主题的索引表
  sources.md                 引用来源清单（Oracle P6 文档链接、公开 CPM 文献、本仓库实测记录）
  template.md                新规则模板
  P6R-001-calendar-work-time.md
  P6R-002-duration-minutes.md
  ...
```

每条规则字段（模板固定）：

```markdown
# P6R-014 与 P6 最后一次 F9 的对照判定
- 状态: measured-on-P6 | oracle-documented | convention | limitation
- 主题: 前推 / 后推 / 浮时 / 约束 / lag / 进度 / 资源平衡 / 挣值 / 质量检查 / 数据口径
- 规则: （用可验证的句子写清口径，含公式与阈值）
- 来源: Oracle 文档章节或公开文献；本仓库实测记录（如 docs/EPPM_PLAN.md 的段落）
- 实现: p6mcp/core/engine.py :: _Cpm（函数/方法名）
- 回归测试: tests/test_engine_parity.py :: test_xxx
- 已知差异/未验证: （没有就写“无”；有就如实写，例如“Release 26 未真机验证”）
```

### 6.3 首批规则清单（对应现有代码，落地时逐个核实行号与函数名）

| 编号 | 规则 | 实现锚点（现有） | 回归测试（现有） |
|---|---|---|---|
| P6R-001 | 工作日历与工作时段 | `p6mcp/core/calendar.py::_Cal` | `tests/test_calendar_check.py` |
| P6R-002 | 分钟精度、小时与天折算 | `p6mcp/core/engine.py::_h2m / _mins / _wm` | `tests/test_engine_rules.py` |
| P6R-003 | 前推（最早开始/完成） | `p6mcp/core/engine.py::_Cpm` | `tests/test_engine_parity.py` |
| P6R-004 | 后推（最晚日期与总浮时） | `p6mcp/core/engine.py::_Cpm` | `tests/test_engine_parity.py` |
| P6R-005 | 自由浮时 | `p6mcp/core/engine.py::_Cpm` | `tests/test_engine_parity.py` |
| P6R-006 | 关系类型与 lag 的解释日历 | `p6mcp/core/engine.py::_shift_lag / _lfb` | `tests/test_engine_rules.py` |
| P6R-007 | 约束类型与边界落位（`_fbo/_fbz/_sbo/_ends`） | `p6mcp/core/engine.py` | `tests/test_engine_rules.py` |
| P6R-008 | 保留逻辑、进度覆盖与脱序进度 | `p6mcp/core/engine.py::_Cpm` | `tests/test_out_of_sequence.py` |
| P6R-009 | 关键路径定义与多条浮时路径 | `p6mcp/core/engine.py::_cpm_out` | `tests/test_engine_rules.py` |
| P6R-010 | LOE、WBS 汇总作业、里程碑 | `p6mcp/core/engine.py::_Cpm` | `tests/fixtures/parity/activity-types/*` |
| P6R-011 | 资源相关作业（RD）与资源日历 | `p6mcp/core/engine.py::_Cpm` | `tests/fixtures/parity/activity-types/typ-rd-*.xer` |
| P6R-012 | 跨项目关系 | `p6mcp/core/engine.py::_Cpm` | `tests/test_engine_parity.py` |
| P6R-013 | 引擎与 P6 F9 对照的判定阈值（match_rate ≥ 0.99、1 分钟/3 分钟容差） | `p6mcp/tools/engine.py::p6_cpm_validate` | `tests/test_engine_parity.py` |
| P6R-014 | EVM 挣值技术与绩效百分比 | `p6mcp/core/reporting.py::_ev_map / _ev_pct / _perf_pct` | `tests/test_earned_value.py` |
| P6R-015 | DCMA 14 项与健康检查口径（含 CPLI、关键路径测试） | `p6mcp/core/analysis.py::_dcma / _hc_status / _cpli` | `tests/test_update_integrity.py`、`tests/test_portfolio.py` |
| P6R-016 | 进度更新完整性（脱序、实际日期、预测落在过去） | `p6mcp/core/analysis.py::_integrity` | `tests/test_update_integrity.py` |
| P6R-017 | 资源平衡的读取口径 | `p6mcp/core/leveling.py` | `tests/test_leveling_check.py` |
| P6R-018 | 项目对比与延误原因分类 | `p6mcp/core/analysis.py::_slip` | `tests/test_report_fields.py` |
| P6R-019 | 时间分布（`_Spread`）与未分布量处理 | `p6mcp/core/reporting.py::_Spread / _curve_items` | `tests/test_timephased.py` |
| P6R-020 | **新增** Earned Schedule 的插值口径与边界 | `p6mcp/core/reporting.py::_earned_schedule` | `tests/test_earned_schedule.py` |
| P6R-021 | **新增** 历史库取样、分位数与最小样本口径 | `p6mcp/core/library.py` | `tests/test_library.py` |
| P6R-022 | **新增** XER 脱敏的字段范围与保真约束 | `p6mcp/core/anonymize.py` | `tests/test_xer_anonymize.py` |
| P6R-023 | **新增** 完工移动归因的留一法口径与重放范围 | `p6mcp/core/attribution.py` | `tests/test_attribution.py` |

（P6R-001 的策略文字尽量引用 Oracle 文档与仓库已有实测记录；没有出处的写 `convention`，不编造“官方文档说”。）

### 6.4 自动校验 `tests/test_rules_docs.py`

- `docs/rules/README.md` 索引里的编号与目录下文件一一对应、无重复、无遗漏。
- 每个规则文件含固定小标题（状态/主题/规则/来源/实现/回归测试/已知差异）。
- “实现”里的 `文件 :: 符号`：文件存在，`ast` 能找到顶层函数/类/方法名。
- “回归测试”里的 `tests/xxx.py :: test_yyy`：文件存在且函数 `def test_yyy` 存在。
- `状态` 取值在图例内。

---

## 7. 里程碑、风险与需要你拍板的点

### 7.1 里程碑（每个都可独立提交、独立回滚）

| 里程碑 | 内容 | 预计改动量 | 验收 |
|---|---|---|---|
| M1 | C2 规则手册（19 条现有规则 P6R-001..019）+ `test_rules_docs.py` | 文档为主，约 1 天 | 全量 pytest 绿、ruff 绿 |
| M2 | B1 `p6_earned_schedule`（含 P6R-020） | 约 150 行代码 + 测试 | 新测试 + 现有 reporting 测试绿 |
| M3 | B2 `p6_finish_attribution`（含 whatif 抽取重构 + P6R-023） | 约 400 行 + 测试 | whatif 现有测试零改动通过 + 新测试绿 |
| M4 | C1 `p6_xer_anonymize`（含 P6R-022） | 约 350 行 + 测试 | 新测试 + `test_xer_workspace.py` 绿 |
| M5 | A 历史库 3 个工具 + Skill + P6R-021 | 约 600 行 + 测试 + Skill | 新测试 + `test_site.py`（110 个工具）、`tool_messages --check`、`gen_since`、`gen_docs --check`、`build_site.py` 全绿 |

每个里程碑结束统一跑：`pytest -q` 全量、`ruff check p6mcp tests commerce-service`、`python tools/tool_messages.py --check`、`python tools/gen_since.py --check`、`python tools/gen_docs.py --check`。

### 7.2 主要风险与缓解

| 风险 | 缓解 |
|---|---|
| ES 的基线 PV 曲线用时间段线性插值，与商业软件按日/按资源曲线展开的结果可能有小差 | 结果里带 `checks` 与 `note` 写明插值口径；规则 P6R-020 标 `convention`；不宣称“与 P6 官方 ES 一致” |
| `other=` 模式归因重放不完整（进度、日历、增删作业无法用 `WhatIfEdit` 表达），残差可能不为 0 | 输出 `unsupported` 与 `residual_cd`，绝不隐藏；规则里写明 v1 覆盖范围 |
| 归因留一法引擎调用次数随 edits 线性增长 | `max_edits=50` 硬上限并提示合并 edits；引擎在内存中运行，实测后再定上限 |
| 脱敏后备注等自由文本仍可能泄漏 | 默认 `redact`；`keep` 给出告警；不支持“对散文做 NER 脱敏”，文档写明 |
| 历史库样本偏差（项目类型、季节、团队差异） | `usable` 门槛 `min_samples`、`p10/p90` 一起给出、草案每条带依据与样本数；Skill 要求向用户展示依据 |
| 新工具破坏既有清单测试 | 第 1 节的 6 步同步清单；先跑 `test_policy` / `test_site` / `test_tool_messages` / `test_registry` |

### 7.3 需要你确认的 5 个点（已确认，2026-12-22）

1. **工具名**：接受（`p6_library_learn / p6_library_show / p6_library_draft / p6_earned_schedule / p6_finish_attribution / p6_xer_anonymize`）。**工具描述（description）与参数说明一律中文**，标识符、参数名保持英文。
2. **历史库数据来源**：你要“都有”——**本地 SQLite（含只读库、EPPM 工作副本）和 XER 工作区都要能作为 `p6_library_learn` 的来源**，不要求先导入本地库。实现时 XER 来源复用现有 XER 工作区读取层，两种来源同一套取样口径（实际工作日折算、线性插值分位数、同样的排除计数与 warnings），测试两种来源各跑一遍且结果可互相对照。
3. **脱敏默认值**：工具保留，但**默认不脱敏**——`memos="keep"`、`keep_codes=True`、`guids="keep"` 为默认值，要脱敏哪些列必须显式指定（如 `memos="redact"`、`keep_codes=False`、`guids="token"`，或 `extra_fields=[...]`）。待确认的一点：当所有开关都是默认值（等于什么都没脱敏）时，工具是直接拒绝并提示“至少指定一项脱敏范围”，还是照常输出一份仅做了保真校验的原样副本？我倾向前者，避免“以为脱敏了其实没脱”。
4. **归因 `other=` 模式**：你没看懂 `other=` 的含义，下面用白话重写，**待你确认后再按此实现**。

   `p6_finish_attribution` 回答的是：“完工日期从 3 月 1 日变成 4 月 10 日、晚了 40 天，是哪些改动造成的、各占多少天”。两种用法：

   - `edits=[...]`（自己列改动）：你告诉它“假如 A1040 延长 10 天、再加一条 A1030→A1050 的关系，完工会怎么动”，它把每条改动单独算一遍、再去掉这一条算一遍，得出每条改动各自“贡献”了多少天。**这个模式 v1 全支持。**
   - `other=<另一个项目>`（和旧版本对比）：你不想手动列改动，而是拿“上次更新前的项目（或基线）”和“现在的项目”比，让它自己找出两者之间的不同，把**能重放的差异**（工期、逻辑关系、关系类型/lag、约束——即 `other=` 模式只认这四类）逐条放回旧网络重算，看是哪几条把完工推后的。
   - **它重放不了的东西**：实际开始/完成日期、完成百分比、状态这类“进度更新”，以及新增/删除作业、日历变化、WBS 移动、跨项目链接、资源与费用。这些只列进 `unsupported` 清单如实告诉你，不折算成天数；重放完如果完工还差若干天（`residual_cd`），说明差额就来自这些没重放的差异。
   - 我建议 v1 就按这个范围做：`edits=` 完整支持，`other=` 只重放上述四类差异，其余如实列出、不硬算。若你希望 `other=` 连进度更新也折算进去，工作量明显变大且口径容易有争议，建议放到 v2。**请回复“按建议做”或提出你的口径。**
5. **规则手册语言**：**中文为主**（标识符、文件路径、函数名保留英文），不做中英双份。

确认后按 M1 → M5 顺序做，每个里程碑做完汇报一次（改了什么、跑了什么、哪些没验证）。
