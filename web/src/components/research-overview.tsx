"use client";
import { useId, useState, type ReactNode } from "react";
import type { Json } from "@/lib/api";
import WorkspaceIcon from "./workspace-icon";
import type { Navigate } from "./workspace";

type AnnualCount = { year: number; count: number };

export function AnnualTrend({ rows, select }: { rows: AnnualCount[]; select?: (year: string) => void }) {
  const gradient = useId();
  if (!rows.length) return null;
  const peak = Math.max(1, ...rows.map(row => row.count));
  const width = Math.max(500, rows.length * 55);
  const interval = (width - 64) / Math.max(1, rows.length - 1);
  const points = rows.map(({ year, count }, index) => ({
    year, count, x: rows.length === 1 ? width / 2 : 32 + interval * index, y: 166 - 129 * count / peak,
  }));
  const path = points.map(({ x, y }, i) => (i ? "L" : "M") + x + " " + y).join(" ");
  return <div className="annual-scroll">
    <svg className="annual-plot" viewBox={`0 0 ${width} 210`} style={{ minWidth: rows.length * 36 }} aria-label="各年度申请量，单位为件">
      <defs><linearGradient id={gradient} x1="0" y1="0" x2="0" y2="1">
        <stop stopColor="#58c8b0" stopOpacity=".35" /><stop offset="1" stopColor="#58c8b0" stopOpacity=".025" />
      </linearGradient></defs>
      {[0,1,2,3,4].map(i => <path key={i} d={`M20 ${166 - i * 34}h${width - 40}`} stroke="#e4eceb" strokeDasharray="4 4" />)}
      {points.length > 1 && <>
        <path fill={`url(#${gradient})`} d={`${path} V166 H32Z`} />
        <path fill="none" stroke="#129987" strokeWidth="2.7" strokeLinejoin="round" d={path} />
      </>}
      {points.map(({ year, count, x, y }) => <g key={year} role={select ? "button" : undefined}
        tabIndex={select ? 0 : undefined} aria-label={`${year} 年 ${count} 件`}
        onClick={() => select?.(String(year))} onKeyDown={e => {
          if (select && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); select(String(year)); }
        }}>
        <title>{year} 年 · {count} 件</title>
        <circle cx={x} cy={y} r="4" fill="white" stroke="#0a9380" strokeWidth="2" />
        <text x={x} y={y - 13} fill="#186b63" fontWeight="600">{count}</text>
        <text x={x} y="193" fill="#68777b">{year}</text>
        <rect x={x - Math.min(28, interval / 2)} width={Math.min(56, interval)} height="204" fill="transparent" />
      </g>)}
    </svg>
  </div>;
}

function InsightText({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false);
  const long = text.length > 96;
  return <p>{long && !expanded ? text.slice(0, 96) + "…" : text}
    {long && <button type="button" className="pc-link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      {expanded ? "收起全文" : "展开全文"}
    </button>}
  </p>;
}

type OverviewProps = {
  project: Json; analysis?: Json; navigate: Navigate; actions: ReactNode; children: ReactNode;
  art?: ReactNode; choice?: Json; ask?: (text: string) => void; openPatent?: (id: string, direction: string) => void;
};

export default function ResearchOverview({ project, analysis, navigate, actions, children, art, choice, ask, openPatent }: OverviewProps) {
  const data = analysis?.data?.data;
  const summary = analysis?.summary || data;
  const steps = [
    { title: "数据准备", done: !!project.dataset_version_id, status: project.dataset_version_id ? "已选择数据" : "待准备" },
    { title: "研究范围", done: !!project.scope?.application_count, status: project.scope?.application_count ? `V${project.scope.number} · ${project.scope.application_count} 件` : "待确定" },
    { title: "分析与图表", done: !!analysis?.analysis_id, status: analysis?.analysis_id ? "已有分析结果" : "待生成" },
    { title: "导航报告", done: !!project.current_report_version_id, status: project.current_report_version_id ? "已生成" : "待生成" },
  ];
  const available = analysis?.analysis_id && analysis?.data?.status !== "unavailable";
  const years: AnnualCount[] = available ? summary?.yearly || [] : [];
  const directions: Json[] = data?.directions || [];
  const first = directions[0];
  const mock = first?.basis === "mock" || first?.provenance?.kind === "mock";
  const evidence = new Map<string, Json>();
  for (const direction of directions) {
    if (!direction.id || direction.basis === "mock" || direction.provenance?.kind === "mock") continue;
    for (const item of direction.evidence || []) {
      if (item.application_id && !evidence.has(item.application_id))
        evidence.set(item.application_id, { ...item, direction: direction.id });
    }
  }
  const samples = Array.from(evidence.values()).slice(0, 3);
  const methods = (data?.findings || []).filter((f: Json) => f.theme_id && f.application_ids?.length && f.text);
  const groups: { key: string; label: string; count: number }[] = methods.length
    ? methods.map((f: Json) => ({ key: f.theme_id, label: f.text.split("：")[0], count: f.application_ids.length }))
    : (summary?.ipc || []).slice(0, 5).map((r: Json) => ({ key: r.code, label: r.code, count: r.count }));
  const peak = Math.max(1, ...groups.map(row => row.count));
  const semantic = summary?.semantic;
  const dim = methods.length ? "methods" : "ipc";
  const inspect = (tab: string, group?: string, year?: string) => navigate({
    tab, dim, set: choice?.selection_id || null, classId: choice?.semantic ? choice.id : null, group: group || null,
    year: year || null, within: group ? "1" : null, sourceTab: group ? "overview" : null, focusId: null, pg: null, job: null, searchScope: "research",
  });
  const scope = project.scope?.content;
  const range = [summary?.application_count != null && summary.application_count + " 件申请",
    years.length > 0 && (years.length === 1 ? years[0].year : years[0].year + " – " + years.at(-1)!.year) + " 年",
    analysis?.snapshot_status !== "stale" && scope?.ipc && "IPC " + scope.ipc].filter(Boolean).join(" · ");
  return <div className="research-overview">
    <div className="pc-head">
      <h1>研究概览</h1>
      <div className="pc-actions">
        {available && <details className="wb-run"><summary>更多分析</summary><div className="pc-box">{actions}</div></details>}
        {project.current_report_version_id && <button className="btn primary" onClick={() => navigate({
          view: "report", version: project.current_report_version_id, diff: null, anchor: null, message: null,
        })}><WorkspaceIcon name="report" size={17} />查看导航报告</button>}
      </div>
    </div>
    <section className="study-insight">
      {art}
      <div className="study-kicker"><WorkspaceIcon name="compass" size={17} />{first ? mock ? "模拟方案" : "研究建议" : "研究目标"}</div>
      <h2>{first?.title || first?.direction || project.name}</h2>
      <InsightText key={analysis?.analysis_id} text={first?.description || scope?.goal || (project.scope?.application_count ? "可基于已确认的申请清单开展分析。" : "在对话中描述研发问题，助手会检索专利，供你确认研究范围。")} />
      <div className="pc-actions">
        {available ? <>
          {first ? <button className="btn secondary" onClick={() => navigate({ tab: "layout", analysis: null, analysis_id: analysis?.analysis_id })}>查看布局计划 →</button>
            : <button className="btn secondary" onClick={() => navigate({ tab: "analysis", analysis: null })}>查看态势分析 →</button>}
          <button className="pc-link" onClick={() => ask?.(first ? `请核对「${first.title || first.direction}」的专利依据和适用条件。` : "请说明本次统计的主要发现和数据边界。")}>追问依据</button>
        </> : project.dataset_version_id ? actions : <button className="btn secondary" onClick={() => navigate({ tab: "data" })}>选择专利数据 →</button>}
      </div>
    </section>
    {available && <>
      <div className="study-meta">
        <button onClick={() => navigate({ tab: "scope" })}><WorkspaceIcon name="scope" size={16} />{range || "范围与目标"}<WorkspaceIcon name="chevron" size={14} /></button>
        {semantic && <button disabled={!choice} onClick={() => inspect("topic")}>{semantic.classified_count} 件已归类 · {semantic.review_count} 件待复核</button>}
      </div>
      <div className="study-panels">
        {!!years.length && <section className="pc-box">
          <div className="pc-between"><h2>年度申请量</h2>{choice && <button className="pc-link" onClick={() => inspect("evolution")}>技术演化 ↗</button>}</div>
          <AnnualTrend rows={years} select={choice ? year => inspect("search", "*", year) : undefined} />
          <small>按申请年统计，末年数据可能尚未收全。</small>
        </section>}
        {!!groups.length && <section className="pc-box">
          <div className="pc-between"><h2>{methods.length ? "主要技术方法" : "主要 IPC 分类"}</h2>
            {choice && <button className="pc-link" onClick={() => inspect("topic")}>主题分析 ↗</button>}</div>
          <div className="pc-bars">{groups.map((row, i) => <button key={row.key} disabled={!choice} title={row.label}
            onClick={() => inspect("search", row.key)}>
            <span>{row.label}</span><i><i style={{ width: 100 * row.count / peak + "%", opacity: 1 - i * .12 }} /></i><b>{row.count}</b>
          </button>)}</div>
          <small>按申请计数，同一申请可涉及多项。</small>
        </section>}
      </div>
      {!!samples.length && <section className="pc-box study-patents">
        <div className="pc-between"><h2>代表专利</h2>{choice && <button className="pc-link" onClick={() => inspect("search")}>全部申请 ↗</button>}</div>
        {samples.map(item => <button key={item.application_id} onClick={() => openPatent?.(item.application_id, item.direction)}>
          <WorkspaceIcon name="report" size={19} /><span>{item.title || item.application_number}
            <small>{[item.publication_number || item.application_number, item.applicants?.join("、")].filter(Boolean).join(" · ")}</small></span>
          <WorkspaceIcon name="chevron" size={16} /></button>)}
      </section>}
    </>}
    <details className="pc-box study-progress" open={!available}>
      <summary>研究进展与统计口径</summary>
      {scope?.goal && <p>{scope.goal}</p>}
      <ol>{steps.map(step => <li key={step.title}>{step.done && <WorkspaceIcon name="check" size={16} />}{step.title} · {step.status}</li>)}</ol>
      <div className="pc-actions">{[
        ["入选申请", summary?.application_count ?? project.scope?.application_count], ["公开标识", summary?.publication_count], ["行级摘要", summary?.abstract_count],
      ].map(([label, value]) => <span key={label}>{label} <strong>{value ?? "—"}</strong></span>)}</div>
    </details>
    {children}
  </div>;
}
