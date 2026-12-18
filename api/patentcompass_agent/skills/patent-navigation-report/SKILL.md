---
name: patent-navigation-report
description: 基于固定专利分析与联网来源，自由组织大纲、分节撰写可连续编辑的导航报告并导出 Word。
---

# 导航报告

1. 明确研究归属，读取 get_agent_context。外部宿主的新主题先 create_agent_research；内置宿主按 prepare_agent_action 的已解析归属继续。用户已明确要求生成时直接推进，不重复要求点击确认。
2. 固定研究范围和数据；没有分析时先完成用户要求的统计或语义分析。仅缺候选方向和阶段路线时用 patent-research-strategy，不重复全量分类。数字、排名及交叉结论来自统计和 read_analysis 的对应视图。
3. 完整导航报告用 start_report_draft，传 project_id、research_id、analysis_id、expected_revision、expected_current_version_id 和 expected_adopted_version_id。它固定事实与图表版本，不生成套话模板。
4. 由当前 Agent 生成自由报告标题和有序大纲，以 submit_report_outline 提交 title 与 sections（每项 id、title、level、purpose）。参考范式为研究概况与方法、产业现状及趋势、专利态势与技术分支、重点区域或主体、发展路径与建议；可按受众和证据增删、合并、重排，标题不固定，不为凑篇幅而重复。只要求大纲时在对话中交付大纲，不发布完整报告。
5. 循环 get_report_section → submit_report_section。每节由当前 Agent 撰写专业论证和小结，读取所需分析或证据；不能只把统计数串起来。节点 id 留给后端分配。提交前核实本节 source 和图表的固定版本，不要求用户逐节确认。
6. 联网政策、市场和企业背景先加载 patent-evidence-qa，用 search_web_sources 找来源，再 read_web_source 保存正文。搜索摘要不能当已读原文。缺少地域、法律状态、人才、运营等字段时说明缺口，不能从其他字段推断或复制参考报告中的事实。
7. 所有章节完成后 finish_report_draft，轮询 get_run(view="progress") 到 succeeded；get_report_version 核对真实报告版本。agent_report 属于内部等待当前 Agent 撰写，不是等待用户批准。失败保留已保存章节，取消后停止，不重复已成功提交的章节。
8. 导出仍用 start_agent_task action=export，指定真实 report_version_id 和最新 expected_revision，取得文件 download_url 后交付。start_agent_task action=generate_report 仅用于用户明确选择的快速统计简报，不能用它代替完整导航报告。

## 正文节点

submit_report_section 的 nodes 使用富文本节点数组，可直接采用以下形式（省略示例中不需要的项）：

- 段落：`{"type":"paragraph","content":[{"type":"text","text":"基于证据的论证。"}]}`。
- 二级标题：`{"type":"heading","attrs":{"level":2},"content":[{"type":"text","text":"竞争主体与技术布局"}]}`。
- 强调：文字节点附 `"marks":[{"type":"bold"}]`。
- 列表：`bulletList` 或 `orderedList`，包含 `listItem`，每项包含 `paragraph`。
- 表格：`table` → `tableRow` → `tableHeader` / `tableCell` → `paragraph` → `text`。
- 引用：段落中插入 `{"type":"citation","attrs":{"kind":"material","source_id":"read_web_source 返回的段落 id"}}`；专利依据用 kind=patent、source_id 为真实 Evidence id。后端编号并冻结引用。
- 数据图：`{"type":"reportChart","attrs":{"chart_id":"固定图表 id","chart_version_id":"固定版本 id","caption":"图题"}}`。不提供或改写统计 option 与数据。
- 结构图：`{"type":"reportDiagram","attrs":{"caption":"路线图","spec":{"kind":"roadmap","title":"验证与布局路线","nodes":[{"id":"a","label":"核验","text":"核对原文证据"},{"id":"b","label":"验证","text":"开展实验并形成验收记录"}],"edges":[{"source":"a","target":"b"}]}}}`。tree / flow / roadmap 均由程序绘制，可编辑节点、文字及连线；过密则拆图。
- 插画：仅在报告需要封面或应用场景时 generate_report_image，等待 succeeded 后用 `{"type":"reportImage","attrs":{"file_id":"真实图片 file_id","caption":"AI 生成应用场景示意图"}}`。数据图、技术树和路线图不调用生图模型。

每项写工具使用稳定 idempotency_key。不能把 run_id 当作完成凭据，不能给未生成图片编造链接。固定历史报告沿用其冻结依据；报告自由度不改变证据和统计口径。

同一句内的强调和引用放在同一个 paragraph.content 中，不能为加粗词或引文另起段落。产业共识、市场规模、政策和标准必须有实际来源；缺少来源时写为推断或待验证假设。路线图中的数字验收条件若由你提出，须明确标为建议目标，不能称为行业标准或已达到的性能。
