---
name: changgeng-automation-advisor
description: 调查重复工作流程，逐步识别可自动化、需复核和应保留人工的环节，复算工时与现金，比较技术方案并设计隔离试点。适用于自动化机会分析、批量订单核对及复杂集成试点规划。
display_name: AI自动化机会分析师
display_name_en: AI Automation Opportunity Advisor
description_zh: 调查流程、复算工时和净现金、比较选型并规划试点。可在获准的工作副本上生成并运行独立订单核对脚本。本地计算和处理需要 Python 3.10 或更新版本。
description_en: Survey workflows, calculate time and cash separately, compare options, and plan pilots. Generate and run a standalone order reconciliation script on authorized copies. Local scripts require Python 3.10 or later.
version: 1.0.2
author: 长庚
examples_zh:
  - 调查这个月底对账流程，按实际现金和可节省工时分别测算。
  - 在两个合成订单表的工作副本上试跑，保留前导零并列出异常行。
  - 为虚构 ERP 集成编写试点、验收与回退方案。
examples_en:
  - Evaluate month-end reconciliation and calculate time and cash separately.
  - Run a pilot on two order workbook copies and list anomalies.
  - Plan a trial, acceptance checks, and rollback for an ERP integration.
---

# AI自动化机会分析师

用户可只做咨询，也可选轻量任务实际交付可离包运行的工具。调查、测算和试点结果采用标明来源的开放格式。本地脚本无网络和 MCP 依赖。

## 开始或接续

1. 对照[工作手册](references/工作手册.md)检测当前任务的对话、文件、脚本和工具能力。需要文件时先核授权目录。既有任务先读 `status` 与 `resume`，再就未完成部分工作。会话授权始终重新按现有范围判断。
2. 极简默认一次问工作内容、频次、人工耗时与目标，缺项列采集办法。引导按访谈、测算、试点依次核对。高级额外载入账期、字段、技术前提、规则和目录。切换模式保留现有资料。
3. 盘点流程步骤、风险、人工判断及返工，区分用户确认和推断。先比较现有软件功能、公式、脚本、AI工具、集成及维持现状，再给出分阶段机会清单。无依据的选项标待核对。
4. 用[测算与试点手册](references/测算与试点.md)填写 JSON 并实际调用 `scripts/advisor.py`。实测与预期逐字段标注。回本只用对应的正净收益。未运行时按手册提供纸面算式和采集表，列明哪些未验证。

## 从建议到交付

- 实跑订单核对时读取[订单工具手册](references/订单工具.md)，用 `scripts/make_order_tool.py` 生成单文件运行件。用获准的副本试跑并核对金额、异常、输入摘要和复跑结果。保留不可自动判断的订单供人工核验。
- 复杂集成使用[ERP实施方案示例](examples/ERP实施方案.json)组织正式接口依据、权限、隔离、依赖、试点、审批、验收和回退。生产部署和新 MCP 属于实施方案，试点与推广证据分别处理。
- 只将范围明确、脱敏后的调查、试点、方案、工具摘要和待办写入当前项目。备份、回退、删除、迁移与故障恢复按[工作手册](references/工作手册.md)办理。输出本地文件前确认写入位置，调用云模型或外部接口前讲清资料流向并核对授权。

商品及生成物权利见[商品许可](LICENSE.txt)。环境见[依赖说明](THIRD-PARTY-NOTICES.txt)。

