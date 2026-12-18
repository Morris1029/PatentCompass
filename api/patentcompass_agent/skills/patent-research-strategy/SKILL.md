---
name: patent-research-strategy
description: 基于当前检索专利、研究目标和范围直接生成候选方向、布局建议、风险、阶段交付物和验收条件，保存到工作台；完整语义分析为可选操作。
---

# 候选方向与布局路线

用于“生成／完善候选方向、布局与路线图、保存研究方案”等请求。沿用已确认的范围、数据和用户当前关注点，用检索原文形成研究建议，不把缺少法律状态等同于无法提出核查计划。

1. 内置宿主通过 `prepare_agent_action` 选择 action=`analyze`、analysis_mode=`strategy`、semantic_mode=`off`、answer_context=`working`、research_intent=`continue`，完成原系统确认。不调用全量语义分类。
2. 读取 `get_agent_context`，记录 scope 中的 goal、need、focus，以及当前 research_id、analysis_id、context.revision。没有 analysis_id 时，用 `start_agent_task` action=`analyze` 建立快速统计底稿，等待 succeeded 后重新读取上下文；已有分析则直接复用。用 `read_analysis` 查看已有统计和方案，不因某视图 unavailable 而停止。
3. 若有 current_directions，先根据标题、支持申请与对照申请逐项核对，延续或解释调整既有方向的理由，区分原组合统计件数与本次实际引用数。优先利用内置宿主 `recent_patents` 中的当前检索原文，结合用户本轮关注点和研究目标；需要补证时先加载 `patent-evidence-qa`，用 `search_patents` 在固定 dataset_version_ids 和 scope 内检索，必要时 `get_patent`。每次只读少量记录，多种方法／场景分开检索，不把样本支持数当成全行业结论。
4. 依照 [strategy.md](references/strategy.md) 组织 2–4 个互有区别的方向。每项说明与研究目标和需求的关系，包括标题、研究假设、逐字 evidence（真实 application_id 与 quote）、风险、推进条件，以及至少两阶段的 actions、deliverable、acceptance。路线图的布局建议和阶段任务应针对该方向，不使用无关的通用模板。
   如 recent_patents 提供 quotes，evidence 和 comparisons 的 quote 字段优先填对应申请的一个 ref- 片段编号，系统按申请核对并回填原句。不能借用另一申请的编号，也不能把编号写入正文。没有编号时才复制连续原文。
   对每个真实方向填写 goal_fit，逐项对照用户明确给出的目标，未提供的约束写入 evidence_gaps。优先从同一研究集合选取不同申请人的相近方案，填写 comparisons（application_id 与逐字 quote），不能与本方向 evidence 重复。technical_difference 比较双方具体部件、控制方式或应用条件，写出对应申请号和待验证的差异假设。没有可核验对照时明确缺口，不推断竞品身份或技术空白。阶段验收列明比较基线、观测项和停止条件。未提供实测值或企业阈值时写明待测、待确认，不自行填入示例参数。若有对照申请，technical_difference 至少逐项比较一件支持申请和一件对照申请，使用实际申请号，区分原文披露与拟验证的假设。
5. 调用 `save_research_strategy`，传 project_id、research_id、expected_revision、analysis_id、当前宿主模型名 agent_model 和 directions。真实方向 basis=`evidence`；缺少材料时可以提出待验证假设。仅用户明确允许模拟时传 allow_mock=true，模拟项 basis=`mock` 且 evidence=[]，明确称为模拟方案；不能伪造专利、指标或检索结果。
6. 跟踪返回的 run_id 至 succeeded，确认新的 analysis_id。工作台会展示候选方向和阶段路线。这个流程不声称已完成全量技术分类；不要覆盖原标题、统计或报告历史。
7. 仅用户要求完善／生成报告时，继续使用报告技能，以新的 analysis_id 生成新报告版本并实际导出。报告冻结方案、风险与引用，模拟内容保留标识。
