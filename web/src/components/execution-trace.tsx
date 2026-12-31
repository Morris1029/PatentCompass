"use client";
import { Check, ChevronDown } from "lucide-react";
import type { ReactNode } from "react";
import type { Json } from "@/lib/api";
import type { MessageStream } from "@/lib/message-stream";
import { activityLabels, searchDetail, toolLabels, type TurnProgress } from "@/lib/turn-progress";
import MessageMarkdown from "./message-markdown";
import "./execution-trace.css";

function Progress({ current, failed }: { current: TurnProgress; failed: boolean }) {
  const { title, detail, count, total, unit } = current;
  if (!title) return null;
  const dotted = <>{title}{!failed && <span className="turn-dots" aria-hidden="true"><i /><i /><i /></span>}</>;
  if (current.compact) return <p className="turn-hint" role="status">{dotted}</p>;
  return <div className={`turn-progress${failed ? " failed" : ""}`} role="status">
    <div><strong>{dotted}</strong>{count != null && <small>{current.prefix} <b>{count}</b>{!!total && ` / ${total}`} {unit}</small>}</div>
    {detail && <p>{detail}</p>}
    {count != null && !!total && <progress max={total} value={count} aria-label={title} />}
  </div>;
}

export default function ExecutionTrace({ stream, status, current, adopted, activities, analysisLink, expanded }: {
  stream: MessageStream; status: string; current: TurnProgress; adopted?: Json; activities: Json[];
  analysisLink: (item: Json) => ReactNode; expanded: boolean;
}) {
  const entries = [
    ...(stream.segments || []).filter(segment => segment.content && (segment.channel === "execution" ||
      (!segment.channel && ["phase_completed", "revised", "interrupted"].includes(segment.status))))
      .map(segment => ({ key: segment.stream_id, seq: segment.start_seq || segment.seq, segment, tool: undefined })),
    ...(stream.tools || []).map(tool => ({ key: tool.call_id, seq: tool.start_seq, tool, segment: undefined })),
  ].sort((a, b) => a.seq - b.seq);
  const done = status === "succeeded", waiting = status === "waiting_input";
  const closed = done || waiting || status === "cancelled";
  const rows = activities.filter(item => !current.activityId || item.id !== current.activityId);
  const scope = adopted && `${adopted.research_id ? "独立研究" : "项目"}范围 V${adopted.number} · ${adopted.full_dataset ? "全库 " : ""}${adopted.new_count.toLocaleString("zh-CN")} 件`;
  const phase = entries.at(-1)?.segment;
  const live = !closed && status === "running" && phase?.status === "streaming" && phase;
  const lastTool = entries.at(-1)?.tool;
  const recent = !closed && !rows.length && lastTool?.status === "succeeded" && lastTool;
  const history = adopted || rows.length || entries.length;
  return <>
    <Progress current={current} failed={status === "failed"} />
    {live && <div className="execution-phase" data-output-channel="execution"><MessageMarkdown content={live.content} /></div>}
    {!!history && <details className="turn-history" key={closed ? "closed" : "active"} open={!closed || expanded} data-output-channel="execution">
      <summary>{done && <Check size={15} aria-hidden />}{closed ? "研究过程" : "研究记录"}{closed && scope && <span>{scope}</span>}<ChevronDown size={14} aria-hidden /></summary>
      <div className="turn-timeline">
        {scope && <div className="turn-action succeeded"><span className="turn-action-mark" aria-hidden="true">✓</span>
          <div className="turn-action-copy">已采用{scope}{adopted?.dataset_name && <p className="turn-action-detail">{adopted.dataset_name}</p>}</div>
        </div>}
        {rows.map(item => {
          const search = item.kind.startsWith("search_") && searchDetail(item);
          const count = item.count_kind === "ranked_candidates" ? `排序候选 ${item.matched_count} 条 · 返回 ${item.returned_count} 条`
            : item.matched_count != null ? `命中 ${item.matched_count} 条` : "";
          const success = item.status === "succeeded";
          return <div className={`turn-action ${item.status}`} key={item.id}>
            <span className="turn-action-mark" aria-hidden="true">{success ? "✓" : item.status === "failed" ? "!" : "·"}</span>
            <div className="turn-action-copy">{activityLabels[item.kind] || "研究任务"}
              {success ? count && <small>{count}</small> : item.status === "failed" ? "失败" : item.status === "cancelled" ? "已停止" : waiting ? " · 等待确认" : " · 执行中"}
              {search && <p className="turn-action-detail">{search}</p>}
            </div>
            {!done && success && analysisLink(item)}
          </div>;
        })}
        {recent && <div className="turn-action succeeded"><span className="turn-action-mark" aria-hidden="true">✓</span>{toolLabels[recent.name] || "执行研究工具"}</div>}
      </div>
      {!!entries.length && <details className="execution-trace"><summary>执行明细 · {entries.length} 条记录<ChevronDown size={14} aria-hidden /></summary>
        <ol>{entries.map(entry => <li key={entry.key}>
          {entry.segment ? <div className="execution-phase"><span className="small muted">{entry.segment.status === "revised" ? "阶段说明 · 结果待继续校验" : entry.segment.status === "interrupted" ? "阶段说明 · 中断前已接收" : "阶段说明"}</span><MessageMarkdown content={entry.segment.content} /></div>
            : entry.tool && <div className={`execution-tool ${entry.tool.status}`}>
              <span aria-hidden="true">{entry.tool.status === "succeeded" ? "✓" : entry.tool.status === "failed" ? "!" : "·"}</span>
              <span>{toolLabels[entry.tool.name] || "执行研究工具"}</span>
              <span className="small muted">{entry.tool.status === "succeeded" ? "已完成" : entry.tool.status === "failed" ? "未完成" : waiting ? "等待确认" : status === "cancelled" ? "已停止" : status === "failed" || done ? "未收到结果" : "执行中"}</span>
            </div>}
        </li>)}</ol>
      </details>}
    </details>}
  </>;
}
