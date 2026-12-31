import type { Json } from "./api";
import type { StreamTool } from "./message-stream";

export const toolLabels: Record<string, string> = {
  load_agent_skill: "加载研究技能", read_agent_reference: "读取研究方法", prepare_agent_action: "确认本轮任务与范围",
  get_agent_context: "读取项目上下文", list_datasets: "查看可用数据", search_patents: "检索本地专利",
  search_materials: "检索项目资料", search_web_sources: "检索联网资料", read_web_source: "读取来源原文",
  get_patent: "核对专利原文", get_evidence: "读取原文证据", read_analysis: "读取分析结果", compute_statistics: "计算样本统计",
  start_agent_task: "执行研究任务", get_run: "核对任务结果", get_run_events: "读取执行记录",
  start_semantic_analysis: "开始语义分析", get_semantic_batch: "读取分析批次", submit_semantic_batch: "保存批次分析",
  get_semantic_taxonomy: "读取技术标签", submit_semantic_taxonomy: "保存技术分类", finish_semantic_analysis: "完成语义分析",
  start_report_draft: "建立报告草稿", submit_report_outline: "保存报告大纲", get_report_section: "读取章节依据",
  submit_report_section: "保存报告章节", finish_report_draft: "发布完整报告", get_report_version: "核对报告版本",
  generate_report_image: "生成报告插画", save_research_strategy: "保存研究路线", retry_run: "恢复执行任务",
  finish_execution: "完成执行核对",
};

export type TurnProgress = {
  label: string; title?: string; detail?: string; compact?: boolean;
  count?: number; total?: number; prefix?: string; unit?: string; activityId?: string;
};

export const activityLabels: Record<string, string> = {
  strategy: "保存布局计划", search_patents: "检索本地专利", search_materials: "检索项目资料",
  analyze: "分析专利样本", generate_report: "生成导航报告", revise_report: "修改报告", revise_chart: "修改图表", export: "导出 Word",
};

export function searchDetail(activity: Json) {
  if (Array.isArray(activity.details) && activity.details.length) return activity.details.join(" · ");
  const queries = Array.isArray(activity.queries) ? activity.queries : activity.query ? [activity.query] : [];
  return queries.length ? `检索词：${queries.join(" / ")}` : "";
}

export function turnProgress(run: Json, tools: StreamTool[], events: Json[], hasAnswer = false): TurnProgress {
  const { status } = run;
  if (status === "waiting_input") return { label: "等你确认" };
  if (status === "cancelling") return { label: "正在停止", title: "正在停止本轮任务", compact: true };
  if (status === "queued") return { label: "排队中", title: run.recovery_count ? "等待恢复任务" : "正在排队，等待执行", compact: true };
  if (status === "succeeded" || status === "cancelled") return { label: "" };

  if (hasAnswer && status === "running") return { label: "回复中" };
  const recent = events.filter(event => event.seq > (run.event_seq || 0));
  const phase = recent.findLast(event => event.event_type === "agent.phase.changed")?.payload.phase || run.phase;
  const latest = recent.findLast(event => event.event_type === "report.progress")?.payload;
  const writing = run.report_progress?.run_id && !latest?.run_id ? run.report_progress : latest || run.report_progress;
  const activities: Json[] = run.activities || [];
  const current = activities.findLast(item => item.status === "running");
  const tool = tools.findLast(item => item.status === "running")?.name;
  const published = activities.some(item => item.report_version_id && item.status === "succeeded");
  const saving = ["saving", "publishing"].includes(writing?.phase);
  const chapters = { count: writing?.completed_count, total: writing?.total_count, prefix: saving ? "已保存" : "已写完", unit: saving ? "章" : "节" };
  if (status === "failed") return writing && !published
    ? { label: "", title: "报告生成中断，已保留进度", ...chapters } : { label: "" };
  if (phase === "routing") return { label: "思考中", title: "正在理解你的问题", compact: true };
  if (phase === "answering" || phase === "completed") return { label: "回复中", title: "正在整理回答", compact: true };

  const kind = current?.kind || tool;
  if (kind === "export") return { label: "导出中", title: "正在导出 Word 文件", activityId: current?.id };
  if (writing && !published) {
    const scope = run.scope_adopted?.new_count;
    const analyzed = activities.some(item => item.kind === "analyze" && item.status === "succeeded");
    const strategy = activities.some(item => item.kind === "strategy" && item.status === "succeeded");
    const detail = analyzed && scope ? `根据 ${scope} 件申请的分析结果${strategy ? "和已保存的布局计划" : ""}整理报告。` : undefined;
    const section = writing.next_section_title;
    if (writing.phase === "review") return { label: "复核中", title: writing.title || "正在复核报告", ...chapters };
    if (writing.phase === "publishing") return { label: "发布中", title: "正在发布完整报告", ...chapters };
    const title = writing.phase === "saving" ? section ? `正在保存「${section}」` : "正在保存报告"
      : writing.phase === "writing" && writing.title ? `正在撰写「${writing.title}」` : writing.title || "正在整理报告大纲";
    return { label: "撰写中", title, detail, ...chapters, activityId: current?.kind === "generate_report" ? current.id : undefined };
  }
  const analysis = recent.findLast(event => ["analysis.progress", "semantic.progress"].includes(event.event_type))?.payload;
  if (kind === "analyze" || (!current && analysis)) {
    const p = { ...current, ...analysis };
    const stages: Record<string, string> = { extract: "识别专利中的技术特征", taxonomy: "归纳技术主题", statistics: "计算样本统计", persist: "保存分析结果" };
    const stage = analysis?.phase || stages[p.stage] || p.phase || "分析专利样本";
    const dimensions = p.stage === "taxonomy" || (p.completed_dimensions != null && p.stage == null);
    const detail = p.stage === "extract" ? "从原文中提取技术要素，便于比较不同专利采用的方案。" : undefined;
    return { label: "分析中", title: `正在${stage}`, detail, activityId: current?.id,
      count: dimensions ? p.completed_dimensions : p.processed_count, total: dimensions ? p.total_dimensions : p.total_count,
      prefix: dimensions ? "已归纳" : "已处理", unit: dimensions ? "个技术维度" : "件" };
  }
  if (kind?.startsWith("search_")) return { label: "检索中", title: `正在${toolLabels[kind] || "检索资料"}`, detail: current && searchDetail(current), activityId: current?.id };
  if (kind === "load_agent_skill" || kind === "read_agent_reference") return { label: "研究中", title: "正在查阅本轮研究所需的方法" };
  if (kind === "get_agent_context") return { label: "研究中", title: "正在核对项目范围和已有成果" };
  if (kind === "finish_execution") return { label: "核对中", title: "正在核对本轮研究成果" };
  if (kind) return { label: kind.includes("report") ? "撰写中" : "研究中",
    title: `正在${activityLabels[kind] || toolLabels[kind] || "执行研究任务"}`, activityId: current?.id };
  if (phase === "executing") return { label: "研究中", title: activities.length || tools.length ? "正在整理研究结果" : "正在准备本轮研究" };
  return { label: "回复中", title: "正在回复", compact: true };
}
