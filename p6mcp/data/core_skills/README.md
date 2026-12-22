# PrimaPilot 随程序技能目录（共 33 个）

本目录（`p6mcp/data/core_skills/`）的 28 个核心技能 JSON，与 `p6mcp/data/local_skills/` 的 5 个本地扩展 JSON，
共同组成 PrimaPilot 安装包与便携版自带的全部 **33 个技能**，并与云端技能商店（`p6c.pagep.cn`）在售的 33 个技能逐项保持一致：
名称、版本、作者、标题、简介、模板与参考文件均相同。程序首次启动（或点击“恢复核心技能”）时默认安装这 33 个技能。

- **28 个核心技能 JSON**：本目录下的 `<技能名>.json` 与索引 `core.json`（原有 18 个核心技能，加上原本只在程序配置/商店中出现的 10 个技能）。
  `p6mcp/core_skills.py` 在运行时读取并随 exe / 便携包一起打包。
- **5 个本地扩展 JSON**：`p6mcp/data/local_skills/` 下的 `change-closeout.json`、`portfolio-actions.json`、`weekly-constraints.json`、
  `xer-handover.json`、`plan-cn.json`（中文施工计划编制），索引为 `local.json`，由 `p6mcp/local_skills.py` 读取并默认安装。
- **29 个 `p6-*` 文件夹**：供阅读、浏览和手动导入的 Agent Skills 副本（28 个核心技能 + `p6-plan-cn`），内含 `SKILL.md` 与参考文件；
  28 个核心技能文件夹另附 `p6mcp.json`，可通过设置页的“导入技能”直接导入。`p6-plan-cn` 为工程原始 Agent Skill 格式，含 `agents/openai.yaml`。
- **作者与中文元数据**：全部 33 个技能的 `author` 统一为 `武硕`；`title` 与 `description` 为中文（技能商店、技能列表与提示词说明使用中文）。
  模板与参考文件正文沿用上游英文原文（Apache-2.0），这样 AI 客户端的执行指令保持稳定、逐字可核对。
- **校验值**：`core.json` 记录 28 个核心技能 JSON 文件字节的 SHA-256；`local.json` 由 `tools/bundle_local_skills.py` 生成，
  记录 5 个本地技能 JSON 文件字节的 SHA-256；`manifest.json` 记录全部 33 个技能的来源包、版本、作者与文件校验值。
- **许可与归属**：核心技能源自 `nizarhamza/p6-mcp-shop`（Apache-2.0），许可与归属声明见工程根目录 `LICENSE` 与 `NOTICE`，请勿删除。
  服务端技能种子数据位于 `commerce-service/seed_skills/`，与本地 33 个技能同步维护。

## 目录与文件对照

| 技能名 | 标题 | 版本 | 作者 | 打包位置 | 可读文件夹 |
| --- | --- | --- | --- | --- | --- |
| `activity-logic-trace` | 作业逻辑追溯 | 5 | 武硕 | 核心（core） | `p6-activity-logic-trace` |
| `baseline-variance` | 基线偏差分析 | 6 | 武硕 | 核心（core） | `p6-baseline-variance` |
| `calendar-review` | 项目日历复核 | 5 | 武硕 | 核心（core） | `p6-calendar-review` |
| `change-closeout` | 计划变更闭环复核 | 2 | 武硕 | 本地扩展（local） | — |
| `coding-and-wbs-restructure` | 作业编码与 WBS 重组 | 3 | 武硕 | 核心（core） | `p6-coding-and-wbs-restructure` |
| `delay-whatif` | 延误情景推演 | 7 | 武硕 | 核心（core） | `p6-delay-whatif` |
| `edit-audit-trail` | 计划修改记录审计 | 5 | 武硕 | 核心（core） | `p6-edit-audit-trail` |
| `export-dashboard` | 导出项目仪表板 | 5 | 武硕 | 核心（core） | `p6-export-dashboard` |
| `export-html-dashboard` | 导出 HTML 仪表板 | 2 | 武硕 | 核心（core） | `p6-export-html-dashboard` |
| `float-near-critical` | 浮时与次关键作业 | 6 | 武硕 | 核心（core） | `p6-float-near-critical` |
| `fragnet-insert` | 插入工作片段 | 3 | 武硕 | 核心（core） | `p6-fragnet-insert` |
| `list` | 按 EPS 浏览项目 | 6 | 武硕 | 核心（core） | `p6-list` |
| `logic-date-integrity` | 逻辑与日期一致性检查 | 7 | 武硕 | 核心（core） | `p6-logic-date-integrity` |
| `lookahead-brief` | 近期施工安排简报 | 8 | 武硕 | 核心（core） | `p6-lookahead-brief` |
| `lookahead-export` | 导出滚动计划 | 4 | 武硕 | 核心（core） | `p6-lookahead-export` |
| `milestone-tracker` | 里程碑追踪 | 6 | 武硕 | 核心（core） | `p6-milestone-tracker` |
| `monthly-progress-report` | 月度进展报告 | 4 | 武硕 | 核心（core） | `p6-monthly-progress-report` |
| `plan-cn` | 中文施工计划编制 | 2 | 武硕 | 本地扩展（local） | `p6-plan-cn` |
| `portfolio-actions` | 多项目行动例会 | 2 | 武硕 | 本地扩展（local） | — |
| `portfolio-review` | 多项目进展评审 | 4 | 武硕 | 核心（core） | `p6-portfolio-review` |
| `progress-earned-value` | 挣值与进展分析 | 7 | 武硕 | 核心（core） | `p6-progress-earned-value` |
| `resource-loading-review` | 资源负荷审查 | 6 | 武硕 | 核心（core） | `p6-resource-loading-review` |
| `resource-wbs-summary` | 按 WBS 汇总资源 | 5 | 武硕 | 核心（core） | `p6-resource-wbs-summary` |
| `schedule-fix-apply` | 计划问题修复 | 3 | 武硕 | 核心（core） | `p6-schedule-fix-apply` |
| `schedule-quality-audit` | 进度计划质量审计 | 10 | 武硕 | 核心（core） | `p6-schedule-quality-audit` |
| `schedule-risk` | 工期风险分析 | 8 | 武硕 | 核心（core） | `p6-schedule-risk` |
| `time-impact-analysis` | 时间影响分析（TIA） | 6 | 武硕 | 核心（core） | `p6-time-impact-analysis` |
| `trend-report` | 项目趋势报告 | 5 | 武硕 | 核心（core） | `p6-trend-report` |
| `update-import-safely` | 进度更新导入 | 6 | 武硕 | 核心（core） | `p6-update-import-safely` |
| `update-integrity-audit` | 进度更新完整性检查 | 8 | 武硕 | 核心（core） | `p6-update-integrity-audit` |
| `weekly-constraints` | 周计划就绪与约束清单 | 2 | 武硕 | 本地扩展（local） | — |
| `weekly-update-review` | 周进度复盘 | 8 | 武硕 | 核心（core） | `p6-weekly-update-review` |
| `xer-handover` | XER 交接验收 | 2 | 武硕 | 本地扩展（local） | — |
