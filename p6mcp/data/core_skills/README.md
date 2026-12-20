# PrimaPilot 核心技能与完整技能源码目录

本目录在原有核心技能资源旁，收录 PrimaPilot 源码工程中的全部 29 个不同技能；完整技能文件夹与便携版 `PrimaPilot-v1.0\skills` 的内容逐文件一致。

- 28 个程序配置中的技能，包含便携版自带的全部 18 个核心技能。核心技能与当前配置中的对应内容一致，按名称去重保存。
- 1 个本工程的中文计划编制技能 `p6-plan-cn`。

目录中包含两类内容。

- 原有的 `<技能名>.json` 和 `core.json`：原项目随程序携带的 18 个核心技能数据，由程序运行时读取并用于离线打包。
- `p6-*` 文件夹、`manifest.json` 和本说明：完整可读的 Agent Skills 副本。18 个核心技能在这里以文件夹形式提供 `SKILL.md` 和参考文件，便于开发、浏览与版本管理。

每个技能文件夹中的 `SKILL.md` 是供 AI 客户端读取的入口。`reference/` 等子目录是技能所需的参考文件，应随技能一起复制。28 个程序技能另附 `p6mcp.json`，可通过 PrimaPilot 设置中的技能导入功能重新导入。`p6-plan-cn` 按工程原始 Agent Skill 格式完整复制，包含 `agents/openai.yaml`。

将需要的技能文件夹复制到目标客户端支持的技能目录，或在客户端支持的情况下选择本目录。客户端需要连接 PrimaPilot 才能调用技能引用的 P6 工具。

程序运行时读取 `%APPDATA%\PrimaPilot\config.json` 中的已安装技能，离线首次启动读取本目录原有并随程序打包的 18 个核心技能 JSON。新增的 `p6-*` 文件夹不会自动安装或更新已安装配置、MCP 提示或便携版。发布变更时，需要同步对应的程序配置或打包数据，并重新构建安装包。

商店和核心技能沿用项目 Apache-2.0 许可，许可和归属信息见工程根目录的 `LICENSE` 与 `NOTICE`。`manifest.json` 记录每个技能的来源、文件列表和 SHA-256 校验值；更新技能文件后应同步更新校验值。

| 技能文件夹 | 名称 | 来源 |
| --- | --- | --- |
| `p6-activity-logic-trace` | Activity logic trace | 程序配置 / 技能商店 |
| `p6-baseline-variance` | Baseline variance | 程序核心技能 |
| `p6-calendar-review` | Calendar review | 程序配置 / 技能商店 |
| `p6-coding-and-wbs-restructure` | Coding and WBS restructure | 程序配置 / 技能商店 |
| `p6-delay-whatif` | Delay what-if | 程序核心技能 |
| `p6-edit-audit-trail` | Edit audit trail | 程序配置 / 技能商店 |
| `p6-export-dashboard` | Excel dashboard | 程序核心技能 |
| `p6-export-html-dashboard` | HTML dashboard | 程序配置 / 技能商店 |
| `p6-float-near-critical` | Float and near-critical | 程序核心技能 |
| `p6-fragnet-insert` | Fragnet insert | 程序配置 / 技能商店 |
| `p6-list` | List projects by EPS | 程序核心技能 |
| `p6-logic-date-integrity` | Logic and date integrity | 程序核心技能 |
| `p6-lookahead-brief` | Look-ahead brief | 程序核心技能 |
| `p6-lookahead-export` | Look-ahead workbook | 程序配置 / 技能商店 |
| `p6-milestone-tracker` | Milestone tracker | 程序核心技能 |
| `p6-monthly-progress-report` | Monthly progress report | 程序配置 / 技能商店 |
| `p6-portfolio-review` | Portfolio review | 程序配置 / 技能商店 |
| `p6-progress-earned-value` | Progress and earned value | 程序核心技能 |
| `p6-resource-loading-review` | Resource loading review | 程序核心技能 |
| `p6-resource-wbs-summary` | Resource and WBS summary | 程序核心技能 |
| `p6-schedule-fix-apply` | Schedule fix apply | 程序配置 / 技能商店 |
| `p6-schedule-quality-audit` | Schedule quality audit | 程序核心技能 |
| `p6-schedule-risk` | Schedule risk (Monte Carlo) | 程序核心技能 |
| `p6-time-impact-analysis` | Time impact analysis (fragnet) | 程序核心技能 |
| `p6-trend-report` | Trend across updates | 程序核心技能 |
| `p6-update-import-safely` | Update import (safe) | 程序核心技能 |
| `p6-update-integrity-audit` | Update integrity audit | 程序核心技能 |
| `p6-weekly-update-review` | Weekly update review | 程序核心技能 |
| `p6-plan-cn` | 编制中文施工计划 | 本工程中文计划编制技能 |
