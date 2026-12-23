<!-- mcp-name: io.github.nizarhamza/p6-mcp -->
![PrimaPilot](assets/brand/png/p6mcp-banner.png)

# PrimaPilot

![版本](https://img.shields.io/badge/version-4.7.0-176b9d)
![许可](https://img.shields.io/badge/license-Apache--2.0-blue)
![平台](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-142c40)

**PrimaPilot 是面向 Oracle Primavera P6 的一体化 AI 工具套件。** 打通通用 AI 客户端与 P6 软件，支持 WorkBuddy、豆包工作、Codex、Claude 等各类 Agent 直接交互。无需熟悉 P6 复杂接口与操作，依靠自然语言即可编制计划、分析指标；查询项目、作业、WBS、资源、基线，同时支持计划变更、进度更新、资源调配、进度风险诊断、产出汇报材料等操作。

PrimaPilot 由一个本机 MCP 服务（`p6mcp-server`）和一个桌面客户端「PrimaPilot 设置中心」（`p6mcp-settings`）组成：设置中心负责登录授权、数据源配置、AI 客户端一键接入、技能管理、远程访问和自动更新；MCP 服务负责真正的计算与读写，所有计划数据都留在你自己的电脑上。

- 官网与下载：<https://p6c.pagep.cn/download>
- 源码仓库：<https://github.com/ZiDuNet/oraclep6-MCP>（分支 `commercialization`）
- 当前版本：**4.7.0**，更新记录见 [CHANGELOG.md](CHANGELOG.md)

> PrimaPilot 是独立项目，不隶属于 Oracle，也未经 Oracle 认可或赞助。Oracle、Primavera 与 P6 是 Oracle 和/或其关联公司的商标。

**目录：** [核心能力](#capabilities) · [支持的数据源](#sources) · [安装与授权](#install) · [连接 AI 客户端](#clients) · [内置技能](#skills) · [远程访问](#remote) · [写保护与安全](#safety) · [工具清单](#tools) · [版本与验证范围](#tested) · [开发与构建](#development) · [许可](#license)

<a id="capabilities"></a>
## 核心能力

- **计划编制与修改**：新增与更新作业、逻辑关系、资源分配，调整日历、步骤、记事、费用、UDF、作业编码，移动 WBS，创建与分配基线；批量工具支持 `where` 过滤。写入默认关闭，每次修改都先预览、再确认、先备份、全程留痕。
- **关键路径与浮时**：总浮时或最长路径两种口径的关键路径、驱动路径、浮时路径、浮时来源追溯、浮时分布、近期窗口（look-ahead）与里程碑跟踪。
- **计划质量检查**：DCMA 14 项检查（按项目自身的 P6 阈值）、逻辑密度与加权评分、开式端点、冗余逻辑、日历检查、资源平衡检查、逆序作业（out-of-sequence）及修复建议、更新完整性审查。
- **对比与趋势**：两个版本之间或与基线逐作业、逐逻辑对比，给出偏差原因与浮时侵蚀；多次更新的趋势报告；EPS / 多项目组合视图。
- **What-if 与风险**：内置 CPM 引擎（`p6_cpm_validate` 与 P6 最近一次 F9 对照并解释差异）；内存中的 What-if（增删逻辑、修改工期或约束、插入 fragnet）；蒙特卡洛进度风险（完工概率、关键度指数、风险事件排序）。所有推演只在内存中进行，不会写回项目。
- **进度与报告**：S 曲线与挣值（EVM）、资源与费用汇总、按状态 / WBS / 编码分组、Excel 仪表板、Word 报告、可离线打开的交互式 HTML 仪表板、可打印的 Excel 滚动计划，以及把对话中生成的报告导出为 Word。
- **目录、字典与图表**：资源目录、费用目录、企业目录、作业上下文、字段说明、枚举值、数据字典，以及 Mermaid / Graphviz / iCalendar 进度图。
- **XER 文件**：只读分析与导入 / 导出；可编辑工作区支持打开副本、校验、编辑作业与逻辑、写回新文件，以及合并、过滤、拆分（源文件永不被修改）。
- **P6 EPPM 服务器**：通过官方 REST API 把项目与基线拉取到本地工作副本，在本地用全部工具编辑，经冲突检查后推送，并可在服务器上用 P6 自己的排程器计算（F9）。
- **SQL Server / Oracle 上的 P6 数据库**：把选定项目与基线以只读方式复制到本地副本后分析，所有查询只用 SELECT。
- **技能（Skill）与工作流**：内置 33 个中文技能，覆盖进度复盘、计划质量审计、延误推演、挣值分析、周计划与月报等典型场景；同时提供云端技能商店。
- **远程访问与自动更新**：本地 HTTP MCP、内置 NPC 内网穿透客户端、统一访问令牌；自动检查并安装经过签名校验的更新。

<a id="sources"></a>
## 支持的数据源

| 数据源 | 说明 | 写入 |
|---|---|---|
| P6 Professional 本地数据库（SQLite） | 直接读取单机版 P6 的数据库文件；写入时需先关闭 P6 桌面端（SQLite 文件锁） | 支持，默认关闭 |
| XER 文件 | 只读分析任意 `.xer`（P6 单机版导出）；或打开可编辑工作区，写回新的 XER 文件 | 写回新 XER |
| P6 EPPM 服务器 | 官方 REST API（Release 25 / 26）；把项目与基线拉取到本地工作副本，在本地编辑后推送 | 本地工作副本 + 推送 |
| SQL Server / Oracle 上的 P6 Professional 数据库 | 将选定项目与基线以只读方式复制到本地副本 | 只读 |

> 单机版 SQLite 数据库被 P6 桌面端独占，因此本地数据库与 P6 桌面界面不能同时写入；修改后重新在 P6 中打开项目即可看到结果。EPPM 模式支持在服务器上直接排程（F9）。

<a id="install"></a>
## 安装与授权

系统要求：Windows 10 / 11（x64）。安装包已内置运行环境，无需单独安装 Python。

1. 打开官网下载页 <https://p6c.pagep.cn/download>，下载最新版 `PrimaPilot-Setup-<版本>.exe`，并核对页面上的 SHA-256。
2. 运行安装包。安装到当前 Windows 用户（无需管理员权限），默认目录为 `%LOCALAPPDATA%\Programs\PrimaPilot`（路径不含空格）；完成后桌面与开始菜单会出现 PrimaPilot 图标。
3. 首次启动会先进入**授权窗口**：使用管理员开通的账号登录，并在浏览器中确认本机授权（每个账号有设备席位，可在「账号与订阅」页面查看）。授权信息保存在本机，之后启动自动进入。
4. 在「MCP 客户端」页面选择你使用的 AI 客户端一键安装；在「数据库 / XER / EPPM」页面配置数据源后即可使用。

关于更新与隐私：

- 托盘程序通过 `https://p6c.pagep.cn` 获取带签名的更新清单，下载后校验 SHA-256 与 Ed25519 签名再安装；可在设置中关闭自动更新。
- 除更新检查、技能商店（以及你自行开启的远程访问）外，程序不会把计划数据上传到任何服务器。
- 界面固定为日间浅色模式，不随 Windows 深色主题变化（Windows 高对比度主题除外，属无障碍支持）。

<a id="clients"></a>
## 连接 AI 客户端

设置中心的「MCP 客户端」页面会扫描本机已安装的客户端（默认只列出本机已有的，可展开查看全部 **45 个**并可按名称搜索），支持**一键安装**（同时写入 MCP 配置并同步技能）：

WorkBuddy、豆包工作、Claude Desktop、Claude Code、Cursor、VS Code、VS Code Insiders、LM Studio、Cline、Devin（Windsurf）、Zed、Continue、Gemini CLI、Codex、Qwen Code、Kimi Code、Droid、Qoder / Qoder CN、GitHub Copilot CLI、Antigravity、Kiro CLI、AtomCode、Pi、Alma、OpenCode、CodeBuddy、Crush、ZCode、MiniMax Code、Command Code、Grok Build、TRAE CN、OpenClaw、Juggler、omp、OmO、mu、Feynman、oi、Ante、DeepTutor、LiveAgent、Bub、fx。

- 每个客户端的配置文件位置、条目格式与技能目录均逐项对照 yetone/magpie 的源码核对；写入只改 PrimaPilot 自己的条目，保留用户原有条目与格式，并在写入前备份。
- 4.6.1 及更早版本安装在 `...\Programs\P6 MCP`（路径含空格），并借助目录联接 `C:\P6MCP` 让客户端用不带空格的路径启动。从 4.6.2 起安装目录改为不含空格的 `%LOCALAPPDATA%\Programs\PrimaPilot`；升级时会自动迁移：`C:\P6MCP` 联接改指向新目录，配置里直接写了旧目录路径的客户端条目改写为新路径，开机启动项同步更正，旧目录随后删除。`C:\P6MCP` 联接继续保留，供旧条目使用。
- 技能会同步到客户端自己的技能目录；没有技能目录的客户端（如 Claude Desktop）直接通过本服务的 MCP Prompts 提供。
- 「其他客户端」页面给出本地 HTTP 与远程访问的配置片段，可复制到任意支持 Streamable HTTP 的 MCP 客户端。
- MCP 服务默认以 stdio 方式由客户端拉起；也可在设置中心开启本地 HTTP 服务（默认端口 `39217`），两者可同时使用。

<a id="skills"></a>
## 内置技能

安装包内置 **33 个技能**（28 个核心技能 + 5 个本地技能），与云端技能商店保持一致；首次启动自动全部安装，作者均为**武硕**。技能可在「技能」菜单中启用、停用或删除，在「技能商店」中浏览云端目录并查看本机是否已安装。

| 名称 | 中文名称 | 说明 | 类型 |
|---|---|---|---|
| `activity-logic-trace` | 作业逻辑追溯 | 从指定作业向前追查驱动关系，向后检查晚日期约束，解释开完工日期与总浮时的来源。 | 核心 |
| `baseline-variance` | 基线偏差分析 | 对比当前计划与基线或另一版项目，定位完工偏差、延误作业及其影响。 | 核心 |
| `calendar-review` | 项目日历复核 | 检查作业日历的工时、节假日与例外安排，识别可能影响工期的日历差异。 | 核心 |
| `coding-and-wbs-restructure` | 作业编码与 WBS 重组 | 核对当前编码及工作分解结构，预览调整范围，再按确认结果执行变更。 | 核心 |
| `delay-whatif` | 延误情景推演 | 模拟指定作业延误，比较关键日期和项目完工时间，评估延误传导范围。 | 核心 |
| `edit-audit-trail` | 计划修改记录审计 | 回顾按项目和时间记录的修改，追查执行结果与相关作业，辅助变更复核。 | 核心 |
| `export-dashboard` | 导出项目仪表板 | 汇总项目关键进度指标并导出仪表板，便于项目例会和管理层审阅。 | 核心 |
| `export-html-dashboard` | 导出 HTML 仪表板 | 生成可用浏览器打开的交互式进度仪表板，方便跨团队查阅。 | 核心 |
| `float-near-critical` | 浮时与次关键作业 | 按总浮时分层筛选关键、次关键和负浮时作业，定位容易转入关键路径的工作。 | 核心 |
| `fragnet-insert` | 插入工作片段 | 为新增工作建立作业和逻辑关系，检查前后接口，预览后插入目标计划。 | 核心 |
| `list` | 按 EPS 浏览项目 | 按企业项目结构列出项目、状态、数据日期及完工日期，排除基线和模板项目。 | 核心 |
| `logic-date-integrity` | 逻辑与日期一致性检查 | 检查作业关系和日期记录，定位缺失链接、异常日期和进度逻辑冲突。 | 核心 |
| `lookahead-brief` | 近期施工安排简报 | 按指定时间窗口整理即将开始、正在进行和应完成的作业，标出近期风险。 | 核心 |
| `lookahead-export` | 导出滚动计划 | 将近期作业清单和计划日期导出为滚动计划，供现场协调和跟踪。 | 核心 |
| `milestone-tracker` | 里程碑追踪 | 对照目标日期检查已完成、临近和逾期的里程碑，汇总需要跟进的节点。 | 核心 |
| `monthly-progress-report` | 月度进展报告 | 整理当月完成情况、关键日期、计划偏差和下月重点工作，生成项目月报。 | 核心 |
| `portfolio-review` | 多项目进展评审 | 对比多个项目的进度与完工预测，识别需要优先协调的项目和共性风险。 | 核心 |
| `progress-earned-value` | 挣值与进展分析 | 对照计划值、挣值和实际成本，核查进度与成本绩效及其偏差。 | 核心 |
| `resource-loading-review` | 资源负荷审查 | 按资源和时段检查需求分布、负荷峰值及可能的资源冲突。 | 核心 |
| `resource-wbs-summary` | 按 WBS 汇总资源 | 按工作分解结构汇总资源工时和用量，核查各工作包的资源投入。 | 核心 |
| `schedule-fix-apply` | 计划问题修复 | 将审查发现整理为具体修复项，核实变更范围，在确认后应用并复查。 | 核心 |
| `schedule-quality-audit` | 进度计划质量审计 | 检查逻辑完整性、约束、工期和浮时等指标，列出异常作业与处理优先级。 | 核心 |
| `schedule-risk` | 工期风险分析 | 评估工期不确定性对完工日期的影响，分析关键风险来源及完工概率。 | 核心 |
| `time-impact-analysis` | 时间影响分析（TIA） | 对比事件插入前后的进度预测，量化变更或延误事件对完工时间的影响。 | 核心 |
| `trend-report` | 项目趋势报告 | 对照多个进度快照，追踪完工日期、浮时和项目绩效的变化。 | 核心 |
| `update-import-safely` | 进度更新导入 | 检查待导入的进度数据，预览作业变化和异常项，经确认后应用更新。 | 核心 |
| `update-integrity-audit` | 进度更新完整性检查 | 对比前后两版进度计划，核查实际日期、完成情况和逻辑变化。 | 核心 |
| `weekly-update-review` | 周进度复盘 | 整理本周完成情况、未兑现工作和下周任务，筛选需在例会上协调的事项。 | 核心 |
| `change-closeout` | 计划变更闭环复核 | 复核已经批准的 P6 计划变更，分别验证落库、EPPM 推送、P6 排程和回读证据，形成未完成事项清单。 | 本地 |
| `plan-cn` | 中文施工计划编制 | 从合同、工程量和施工方案提取工作包，生成中文作业、工期、日历及逻辑关系草案。 | 本地 |
| `portfolio-actions` | 多项目行动例会 | 基于 P6 组合视图和重点项目短期窗口生成多项目例会材料，集中呈现完工偏差、排程过期、跨项目接口与待落实行动。 | 本地 |
| `weekly-constraints` | 周计划就绪与约束清单 | 从 P6 短期计划生成周计划准备清单，核对逻辑、进度、日历与资源事实，并将图纸、材料、工作面、许可和班组列为待现场责任人确认的约束。 | 本地 |
| `xer-handover` | XER 交接验收 | 只读检查 P6 XER 交接文件的结构、编码、项目范围、导入预检和排程选项，并给出隔离环境回读验收步骤。 | 本地 |

技能的本质是写给 AI 的工作流指令：它指导模型按固定步骤调用上面的工具，产出稳定、可复核的结果。你可以在技能详情中查看提示词与参数，也可以自己编写自定义技能。

<a id="remote"></a>
## 远程访问

远程访问让浏览器里的 AI（如 claude.ai、ChatGPT）或另一台设备上的客户端也能连接你本机的 MCP 服务：

- 在设置中心「远程访问」页面粘贴 NPS 快捷指令即可完成内网穿透（内置 NPC 客户端，默认 NPS 服务地址 `https://nps.bj.pagep.cn/`）；也可以只开本地 HTTP，供本机或局域网客户端使用。
- 全局只使用**一个访问令牌**，本地 HTTP 与远程访问共用；令牌可在设置中心查看与重置。
- 「允许远程写入」「允许文件上传与下载」默认关闭，按需在远程访问页面单独开启；远程调用同样受写保护流程约束。
- 反向代理、HTTPS 证书与 Basic 认证在 NPS 服务端与你的反向代理上配置。

<a id="safety"></a>
## 写保护与安全

- **默认只读**：写入功能默认关闭，需在设置中心明确开启；工具档位分为 `basic`（默认，精选只读工具）、`review`（只读与报告类）、`full`（全部工具）。
- **两步确认**：所有写工具第一次调用只做 `dry_run` 预览变更，带上确认参数再次调用才会真正执行。
- **先备份**：写库前自动备份数据库；备份列表与恢复都在工具中可查。
- **编辑日志**：每一次成功写入都记录参数、修改前后的值，可通过 `p6_edit_log` 查询。
- **EPPM 冲突检查**：推送前逐个对象实时回读比对，只有在服务器未被他人改动时才推送；`push` 是破坏性操作，需要两步确认与确认文本。
- **EPPM 写保护**：每台 EPPM 服务器可单独设置写范围（`plan` 默认 / `extended` / `admin`）、是否允许推送删除（默认关闭）、单次推送调用上限（默认 200）与可推送项目白名单；删除类推送的确认文本为 `PUSH TO <服务器> AND DELETE <n>`；每次推送前自动快照工作副本；服务器排程（F9）不对远程客户端开放。
- **XER 工作区**：编辑操作在副本上进行，源 XER 文件永不被修改。

<a id="tools"></a>
## 工具清单

MCP 服务提供 107 个工具，下面的表格由 `tools/gen_docs.py` 根据代码生成（含每个工具的访问类型与所在档位），请勿手工编辑。

<!-- tools:start -->
107 tools: 61 read-only (11 of them in the Basic profile), 8 that write a file, 36 write tools (off by default; a dry run, then your confirmation; a backup first) and 2 that changes the app's own settings. The Review profile offers 54 of them: the read and report tools and the Excel report exports. Generated from the code by `tools/gen_docs.py`.

**Projects and structure**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_list_projects` | Projects with data date, start, finish, status, baseline and EPS; filter by EPS | Read | yes | yes |
| `p6_list_eps` | EPS tree with depth, path and project counts | Read |  | yes |
| `p6_project_summary` | One-call overview: dates, activity counts, critical counts, % complete by units, physical and duration, baseline variance and SPI | Read | yes | yes |
| `p6_portfolio` | Portfolio view of an EPS or a list of projects: one row per project with finish variance, float, critical count, % complete, SPI, CPI, stale flag, cross-project links and optional DCMA score, with totals | Read |  | yes |
| `p6_list_wbs` | WBS tree in P6 order with roll-ups: activities, dates, float, units % and baseline planned % | Read | yes | yes |
| `p6_list_calendars` | Calendars with work week, hours per day and holiday exceptions | Read |  | yes |
| `p6_calendar_check` | Checks the calendars a project uses: holidays one calendar works and another does not, years without holidays, stale hours per day or week, unreadable or missing calendars | Read |  | yes |
| `p6_list_udfs` | User defined fields (UDF columns) with how much each one is used | Read |  | yes |
| `p6_schedule_options` | Schedule options of a project, of an XER file, or both side by side | Read |  | yes |
| `p6_calendar_workdays` | Count working days and hours on a P6 calendar between two dates | Read |  | yes |
| `p6_calendar_add_workdays` | Add working days on a P6 calendar and return the resulting date | Read |  | yes |
| `p6_calendar_is_working_day` | Check whether a date works on a calendar, with shifts and the reason | Read |  | yes |
| `p6_compare_calendars` | Compare two calendars: work week, hours and exception dates | Read |  | yes |

**Catalogs, dictionaries and diagrams**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_resource_catalog` | Browse resource dictionaries: resources, roles, rates, curves, codes, limits and shifts | Read |  | yes |
| `p6_cost_catalog` | Browse cost accounts, financial periods, stored actuals and cost by account | Read |  | yes |
| `p6_enterprise_catalog` | Browse currencies, units, OBS, project codes and WBS budgets, notes and steps | Read |  | yes |
| `p6_activity_context` | Documents, feedback and constraints attached to activities, with hard/stale flags | Read |  | yes |
| `p6_explain_field` | Explain a P6 table column in plain language, with type and units | Read |  | yes |
| `p6_enum_values` | P6 enum codes and labels, or every known vocabulary when no name is given | Read |  | yes |
| `p6_data_dictionary` | Curated P6 data dictionary: table purposes, field meanings and enums | Read |  | yes |
| `p6_render_diagram` | Render Mermaid Gantt, Graphviz DOT or iCalendar from the dates P6 stored | Read |  | yes |
| `p6_export_diagram` | Write a Mermaid .mmd, Graphviz .dot or iCalendar .ics diagram to a file | Writes a file |  | yes |

**Activities and relationships**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_query_activities` | Search activities by name, Activity ID, WBS, status, total float, dates, activity code or UDF, with chosen columns | Read | yes | yes |
| `p6_get_activity` | Everything about one activity: dates, durations, float, constraints, logic, resources, codes, UDFs, notebooks, steps and expenses | Read | yes | yes |
| `p6_get_relationships` | Predecessors and successors of an activity, lags in hours and days | Read | yes | yes |
| `p6_lookahead` | What starts, finishes or is in progress in the next weeks, critical work flagged | Read | yes | yes |
| `p6_milestones` | Milestones against the baseline: variance in working and calendar days, float, critical | Read |  | yes |

**Critical path and float**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_critical_path` | Critical activities as the project defines them (total float or longest path) | Read | yes | yes |
| `p6_driving_path` | The chain of driving predecessors behind an activity's dates, back to its root cause | Read |  | yes |
| `p6_float_paths` | Float paths of the last P6 schedule run, in P6 order | Read |  | yes |
| `p6_float_origin` | Where an activity's total float comes from: the successor chain that sets its late dates | Read |  | yes |
| `p6_float_analysis` | Total and free float distribution by range | Read | yes | yes |

**Schedule quality**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_health_check` | DCMA 14-point check (the project's own P6 thresholds when set), critical path test, CPLI, BEI and a weighted score | Read | yes | yes |
| `p6_dangling` | Open starts and open finishes, each with a suggested link to close it | Read |  | yes |
| `p6_redundant_links` | Links that are candidates for removal (transitive, duplicate, to completed work) | Read |  | yes |
| `p6_progress_check` | Out-of-sequence progress and status inconsistencies | Read |  | yes |
| `p6_out_of_sequence` | Out-of-sequence links with fix proposals and the effect of retained logic, progress override and actual dates on the finish and float (read only) | Read |  | yes |
| `p6_leveling_check` | Whether a project was resource leveled, the activities leveling moved and by how much, the leveled finish, priorities, options and the over-allocation left | Read |  | yes |

**Progress and reporting**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_progress_curve` | S-curve by month or week (units or cost) over working time and resource curves, against the baseline, earned value at the data date | Read |  | yes |
| `p6_group_summary` | Activities, units and dates grouped by status, type, WBS level or activity code | Read |  | yes |
| `p6_resource_summary` | Units and costs per resource, and activities per status | Read |  | yes |
| `p6_resource_loading` | Units per resource and month or week against max units: over-allocated periods and peaks | Read |  | yes |
| `p6_list_expenses` | Activity expenses of a project: budgeted, actual and remaining cost and units, accrual, with totals by expense category | Read |  | yes |
| `p6_export_dashboard` | Project controls dashboard: Excel (one A3 page with charts, plus detail sheets) or Word (an A4 report with native charts, optionally on your own template) | Writes a file |  | yes |
| `p6_export_lookahead` | Printable Excel look-ahead: activities by WBS with a day or week bar chart, critical work in red, data date marked | Writes a file |  | yes |
| `p6_export_report` | A report written in Markdown (a skill's report, a review, minutes) as a Word document, optionally on your own template | Writes a file |  | yes |
| `p6_export_html_dashboard` | Interactive performance dashboard as one HTML page that opens offline: S-curves, schedule, WBS, codes, cost, resources, critical path, light and dark themes | Writes a file |  | yes |

**Comparison, what-if and risk**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_compare_projects` | Two updates or a baseline compared activity by activity and link by link, with slip causes and float erosion | Read |  | yes |
| `p6_update_integrity` | Review of an update against the previous one: changes a reviewer should question | Read |  | yes |
| `p6_trend` | Trend across a series of updates: finish, variances, progress, SPI, critical counts, float, DCMA score, milestone slips and what changed between updates | Read |  | yes |
| `p6_cpm_validate` | Runs the built-in CPM engine against P6's last F9 and explains each difference: changed since the F9, bad input, an engine rule or unknown | Read |  | yes |
| `p6_schedule_whatif` | What-if in memory: add or remove links, change durations or constraints, insert a fragnet of new activities, see the new finish and what a reviewer would question | Read |  | yes |
| `p6_schedule_risk` | Monte Carlo schedule risk in memory: finish percentiles, on-time probability, criticality index, correlated durations and ranked risk events | Read |  | yes |

**XER files**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_inspect_xer` | Reads an XER file without importing it and runs the import pre-flight checks | Read |  |  |
| `p6_import_xer` | Imports an XER as a new project, a baseline or an update of an existing project | Write |  |  |
| `p6_export_xer` | Exports a project to an XER file, schedule options included | Writes a file |  |  |
| `p6_xer_open` | Open an XER in an editable workspace; the source file is copied and never changed | Read |  |  |
| `p6_xer_tables` | List the tables of an XER workspace, or page raw rows from one table | Read |  |  |
| `p6_xer_validate` | Validate an XER workspace: structure, duplicate primary keys and import pre-flight | Read |  |  |
| `p6_xer_close` | Close an editable XER workspace and remove its private copy | Read |  |  |
| `p6_xer_edit` | Edit activities, links and assignments in an XER workspace, all or nothing | Write |  |  |
| `p6_xer_write` | Write an editable XER workspace to a new .xer file after validation | Write |  |  |
| `p6_xer_transform` | Merge, filter or split XER files without importing them | Write |  |  |

**P6 EPPM server**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_eppm_projects` | Lists the projects the P6 user can read on the P6 EPPM server | Read |  |  |
| `p6_eppm_pull` | Copies projects and their baselines from the P6 EPPM server into the local working copy | Writes a file |  |  |
| `p6_eppm_status` | Working copy of the P6 EPPM server: projects, pull time, pending local changes, changes on the server since | Read |  |  |
| `p6_eppm_discard` | Drops pending local changes of the P6 EPPM working copy, one by one or all, without a new pull | Write |  |  |
| `p6_eppm_push` | Sends the pending local changes to the P6 EPPM server after a conflict check and your yes | Delete or replace |  |  |
| `p6_eppm_schedule` | Schedules projects on the P6 EPPM server (P6's own F9), returns its log, then pulls them again | Write |  |  |

**P6 Professional on SQL Server or Oracle**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_pmdb_refresh` | Copies the chosen projects and their baselines again from the SQL Server or Oracle database into the local read-only copy (the server is only read) | Writes a file |  |  |

**Edits (off by default)**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_update_activities` | Edits one or many activities in one all-or-nothing change: name, durations, constraint, actual dates, physical % complete (a progress update) | Write |  |  |
| `p6_import_progress` | Progress update from a CSV or Excel file (actual dates, remaining duration, physical %), columns matched automatically or mapped, the mapping remembered per project | Write |  |  |
| `p6_add_activities` | Creates activities with their relationships in one all-or-nothing change (F9 afterwards) | Write |  |  |
| `p6_update_assignments` | Sets budgeted, actual or remaining units of resource assignments, or swaps their resource or role, in one all-or-nothing change | Write |  |  |
| `p6_add_assignments` | Assigns resources or roles to activities in one change, with P6's units, prices and primary resource | Write |  |  |
| `p6_delete_assignments` | Removes resource or role assignments in one change, as P6 does | Write |  |  |
| `p6_create_resource` | Creates a resource (labor, nonlabor or material) with its calendar and price | Write |  |  |
| `p6_update_calendar` | Edits one calendar: holidays and other exceptions, work week, hours per period, holidays copied from another calendar | Write |  |  |
| `p6_update_steps` | Adds, changes or deletes activity steps, with the physical % P6 derives from them | Write |  |  |
| `p6_update_notebooks` | Writes, appends to or deletes activity notebook topics from plain text | Write |  |  |
| `p6_update_expenses` | Adds, changes or deletes activity expenses (costs, units, category, account, vendor) | Write |  |  |
| `p6_fix_out_of_sequence` | Applies chosen out-of-sequence fixes in one transaction, with the engine's effect on the finish | Write |  |  |
| `p6_update_udfs` | Sets or clears one or many activity UDF values in one change | Write |  |  |
| `p6_update_activity_codes` | Assigns, replaces or clears activity code values of many activities in one change | Write |  |  |
| `p6_move_activities` | Moves activities to another WBS of their project in one change | Write |  |  |
| `p6_add_relationships` | Adds one or many relationships (FS, SS, FF, SF, with lag) in one all-or-nothing change | Write |  |  |
| `p6_update_relationships` | Changes the type or lag of one or many relationships in one change | Write |  |  |
| `p6_delete_relationships` | Deletes one or many relationships in one change | Write |  |  |
| `p6_set_schedule_options` | Writes a project's schedule options, or copies them from an XER file | Write |  |  |
| `p6_create_eps` | Creates an EPS node | Write |  |  |
| `p6_create_baseline` | Saves a copy of a project as a new baseline, as P6 does, optionally assigned as its project or user baseline | Write |  |  |
| `p6_set_baseline` | Assigns the project baseline and the primary user baseline of a project | Write |  |  |
| `p6_delete_activity` | Deletes an activity and everything attached to it, as P6 does | Delete or replace |  |  |
| `p6_delete_project` | Deletes one or more projects, as P6 does | Delete or replace |  |  |
| `p6_create_wbs` | Adds WBS nodes (parents before children; under the project node or another node) in one all-or-nothing change | Write |  |  |
| `p6_update_wbs` | Renames, recodes, reorders or moves WBS nodes (with their subtree) in one all-or-nothing change | Write |  |  |
| `p6_delete_wbs` | Deletes one empty WBS node (no child node, no activity, nothing else naming it), as P6 does | Delete or replace |  |  |

**Backups, log and diagnostics**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_backup_database` | Takes a backup of the P6 database now | Write |  |  |
| `p6_list_backups` | Lists the backups, automatic (before writes) and manual | Read |  |  |
| `p6_restore_backup` | Puts a backup back in place, after a safety backup of the current database | Delete or replace |  |  |
| `p6_edit_log` | Every confirmed write, with its parameters, before and after values | Read |  |  |
| `p6_diagnose` | Configuration, database, P6 version and P6 running state at a glance | Read | yes | yes |
| `p6_use_database` | Switches this server to another database, XER set, P6 EPPM or SQL Server / Oracle copy already confirmed in Settings, for this session only (never saved), after your confirmation | App settings |  |  |
| `p6_sql_select` | Read-only SQL on the P6 database, as a last resort | Read |  |  |

**Skill shop**

| Tool | What it does | Access | Basic | Review |
|---|---|---|---|---|
| `p6_shop_search` | Searches the skill shop (ready-made P6 workflows shared on GitHub) | Read |  |  |
| `p6_shop_get` | Shows one skill of the shop in full | Read |  |  |
| `p6_shop_install` | Installs or updates a skill from the shop, after your confirmation | App settings |  |  |
<!-- tools:end -->

<a id="tested"></a>
## 版本与验证范围

- **当前版本**：4.7.0（见 `p6mcp/__init__.py` 与 [CHANGELOG.md](CHANGELOG.md)）。
- **EPPM**：已在 P6 EPPM 25.12（SQL Server 2022 + WebLogic）实机联调；Release 25 / 26 的官方 OpenAPI 已对照核查；Release 26 与 OCI / OAuth 尚未实机验证。代理仅支持 Basic 代理与自定义 CA，不支持 PAC。
- **EPPM 推送范围**：push 支持 WBS 节点、作业、逻辑关系、资源分配的编辑，作业明细（步骤、记事本、费用）的新增 / 修改 / 删除，作业 UDF 值（文本、整数、小数、费用、日期、指示器四种颜色）与作业代码（分配 / 替换 / 清除），项目排程选项（排程选项 `PROJPROP scheduling`：总浮时类型、滞后日历、顺序规则（保留逻辑 / 进度优先 / 实际日期）、多浮时路径与关键作业、资源平衡参数等，需 `extended` 写范围），顺序倒置修复（`p6_fix_out_of_sequence`，需 `extended` 写范围），以及服务器排程；预览会按 `risk.low / medium / high` 汇总风险并给出 `reschedule_needed`。`FT_CODE` 类型的 UDF 与 `UDF_G0` 图标不支持；拉取只带回已被分配的代码，工作副本里没有的代码无法选择（先在 EPPM 中分配一次再拉取）。排程选项中 REST 没有字段的项（`limit_multiple_longest_path_calc`、`sched_setplantoforecast`、平衡优先级列表）与 Check Schedule 阈值不会推送（后者仅保存在工作副本）；修改日历 / EPS、导入 XER、创建与分配基线等，请在 EPPM 中完成后重新拉取。
- **本地能力**：本地 SQLite、XER 只读与可编辑工作区、EPPM 本地工作副本等功能由 `tests/` 下的 pytest 用例覆盖。

<a id="development"></a>
## 开发与构建

```
p6mcp/                 MCP 服务源码（工具、策略、计算引擎、技能、远程访问）
p6mcp/settings_app/    桌面设置中心（PySide6）
p6mcp/data/            内置技能（core_skills / local_skills）与 since.json
commerce-service/      技能商店、账号订阅与程序更新服务端（FastAPI）
packaging/             PyInstaller 与 Inno Setup 打包脚本
tools/                 站点、文档、技能与服务器注册信息的生成脚本
site/  site-src/       官网落地页（生成产物与源文件）
tests/                 pytest 测试
```

```powershell
pip install -e .[dev]
pytest                      # 全量测试
ruff check .                # 代码检查
python tools/gen_docs.py --check    # README 工具表与 site/llms.txt 是否最新
python tools/build_site.py --check  # 官网页面是否最新

# 打包商业版（需要 PyInstaller 与 Inno Setup 6）
$env:P6MCP_CLOUD_URL = "https://p6c.pagep.cn"
$env:P6MCP_CLOUD_PUBLIC_KEY = "<服务中心 Ed25519 公钥 PEM>"
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Commercial
```

产物输出到 `packaging\dist\`：`PrimaPilot-Setup-<版本>.exe`（安装版）、`PrimaPilot-<版本>-portable.zip`（便携版）、`p6mcp-<版本>.mcpb`（MCP 客户端一键包）与 `SHA256SUMS.txt`。

服务端 `commerce-service/` 负责账号登录、设备席位、订阅与套餐、支付（易支付）、技能商店、版本发布与自动更新；部署方式见 [commerce-service/README.md](commerce-service/README.md)。

<a id="license"></a>
## 许可

- 本项目基于 Apache License 2.0 发布，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)；上游版权归 Nizar Hamza 所有。
- 安装包内置 Python、Qt for Python（PySide6）及其他第三方组件，各自遵循其许可；内网穿透客户端 NPC 来自 [ZiDuNet/nps](https://github.com/ZiDuNet/nps)（GPL-3.0），其许可文本随安装包附带。
- Primavera、P6 是 Oracle 的商标；本项目与 Oracle 无关。
