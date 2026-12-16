---
name: p6-plan-cn
description: 根据合同、工程量或施工方案，在 Primavera P6 项目中新编或增补中文施工进度计划，生成作业、工期和逻辑关系草案。单纯查询和进度报告使用已有分析工具。
---

# 编制中文施工计划

先用 `p6_diagnose` 确认当前数据源和权限。用 `p6_list_projects`、`p6_list_wbs`、`p6_list_calendars` 和 `p6_query_activities` 核实目标项目、日历、已有编码和接口作业。对 XER 先用 `p6_inspect_xer` 并设置 `db_preview=false`，检查中文、版本和表清单。只有 WBS 的文件可作为分解起点。缺少工具或目标 WBS 时交付待映射的草案。

提取合同里程碑、施工区域、专业、工作量和交付条件。按区域和工序分解，列出作业编码、名称、WBS、日历、工期、紧前编码、关系类型、时滞和依据。记录工期估算所用工程量、班组日产量和班组数。关键资料缺失时标注假设与待确认项。

检查编码重复、缺失紧前引用、逻辑环路、开口作业和跨专业交接。区分计算日期与合同目标。按目标数据源处理草案。

- 本地可写 SQLite 用 `p6_add_activities(project=项目编码, items=作业列表, dry_run=true)` 预览。每项含 `task_code`、`task_name`、`wbs`，普通作业填 `original_days`，完工里程碑填 `type=finish_milestone` 并省略工期。用 `predecessors` 列出 `task_code`、`rel_type` 和 `lag_days`。同一关系只声明一次。每批最多 500 条，跨批引用的前序作业须已存在。
- 核对 `would_refuse`、`loops`、`items` 和 `would_do`。向用户展示目标项目、批次范围、变更明细和问题。仅要求预览时到此结束。获得用户对该批次的确认后，沿用同一会话和原参数，传 `dry_run=false` 和 `confirmation_token`。若返回 `confirmation_text_required`，按工具要求取得用户确认文字并传 `confirmation_text`。参数变化或令牌过期时重新预览。以 `applied` 和回读结果核对提交；普通 P6 本地数据库中，在 P6 执行 F9 后再复核浮时和完工日期。EPPM 变更必须先经 `p6_eppm_push` 提交，再按需通过 `p6_eppm_schedule` 排程。
- 对只读库和 XER 文件模式，交付待导入的作业与关系草案。EPPM 本地镜像目前不支持新增作业的推送，也不支持所有其他写入类型；只在工具明确允许的范围内修改，并通过 `p6_eppm_push` 的预览和确认流程提交。把模拟结果标为预测，注明实际落库或排程状态。
