"use client";
import type { MessageStream } from "@/lib/message-stream";
import MessageMarkdown from "./message-markdown";
import "./execution-trace.css";

const labels: Record<string, string> = {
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

export default function ExecutionTrace({ stream, waiting, phase, status }: { stream: MessageStream; waiting: boolean; phase?: string; status?: string }) {
  const entries = [
    ...(stream.segments || []).filter(segment => segment.content && (segment.channel === "execution" ||
      (!segment.channel && ["phase_completed", "revised", "interrupted"].includes(segment.status))))
      .map(segment => ({ key: segment.stream_id, seq: segment.start_seq || segment.seq, segment, tool: undefined })),
    ...(stream.tools || []).map(tool => ({ key: tool.call_id, seq: tool.start_seq, tool, segment: undefined })),
  ].sort((a, b) => a.seq - b.seq);
  if (!entries.length && phase !== "executing") return null;
  const tools = stream.tools || [], active = tools.findLast(tool => tool.status === "running");
  const completed = tools.filter(tool => tool.status === "succeeded").length;
  const current = waiting ? "等待确认" : status === "failed" ? "执行未完成" : status === "cancelled" ? "已停止" :
    ["answering", "completed"].includes(phase || "") || status === "succeeded" ? "执行结束" : active ? labels[active.name] || "正在执行" : "正在准备本轮任务";
  return <details className="execution-trace" data-output-channel="execution"><summary>执行链路 · {current}{tools.length > 0 && ` · 已完成 ${completed}/${tools.length} 步`}</summary><ol>{entries.map(entry => <li key={entry.key}>
    {entry.segment ? <div className="execution-phase"><span className="small muted">{entry.segment.status === "revised" ? "阶段说明 · 结果待继续校验" : entry.segment.status === "interrupted" ? "阶段说明 · 中断前已接收" : "阶段说明"}</span><MessageMarkdown content={entry.segment.content} /></div> : entry.tool && <div className={`execution-tool ${entry.tool.status}`}><span aria-hidden="true">{entry.tool.status === "succeeded" ? "✓" : entry.tool.status === "failed" ? "!" : "·"}</span><span>{labels[entry.tool.name] || "执行研究工具"}</span><span className="small muted">{entry.tool.status === "succeeded" ? "已完成" : entry.tool.status === "failed" ? "未完成" : waiting ? "等待确认" : "执行中"}</span></div>}
  </li>)}</ol></details>;
}
