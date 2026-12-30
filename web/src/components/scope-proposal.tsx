"use client";

import { useState } from "react";
import { useApi, type Json } from "@/lib/api";

const labels = { include: "拟纳入", review: "待复核", exclude: "拟排除" };
type Status = keyof typeof labels;
const sourceLabels: Record<string, string> = { keywords: "关键词", related: "相邻表达", hybrid: "混合检索", ipc: "IPC", fields: "字段" };
const fields = { industry: "研究主题", goal: "研究目标", q: "关键词", exclude: "排除词（多项用 OR 分隔）", applicant: "申请人", ipc: "IPC 分类号", start: "起始申请年", end: "截止申请年" };
type Candidate = { id: string; application_number: string; application_date?: string; title: string; reason: string; branches?: string[]; sources: string[]; status: Status; in_research: boolean };
type Change = { initial: Status; status: Status; overlap: boolean };
const count = (n: number) => n.toLocaleString("zh-CN") + " 件";
const limit = 25;

export default function ScopeProposal({ runId, request, context, busy, submit, cancel }: {
  runId: string; request: Json; context: Json; busy: boolean; submit: (data: Json) => void; cancel: () => void;
}) {
  const [changes, setChanges] = useState<Record<string, Change>>({});
  const [operation, setOperation] = useState(request.operation);
  const [allConfirmed, setAllConfirmed] = useState(false);
  const [editing, setEditing] = useState(!!request.clarification || !request.candidate_count);
  const [scope, setScope] = useState<Json>(request.scope || {});
  const [dataset, setDataset] = useState(request.dataset_version_id);
  const [expanded, setExpanded] = useState(false);
  const [status, setStatus] = useState<Status | "">("");
  const [page, setPage] = useState(0);
  const params = new URLSearchParams({ input_request_id: request.id, offset: String(page * limit), limit: String(limit) });
  if (status) params.set("status", status);
  const { data, error, mutate } = useApi<{ items: Candidate[]; total_count: number }>(
    expanded && !editing ? `/api/runs/${runId}/scope-candidates?${params}` : null);
  const statuses = (Object.keys(labels) as Status[]).filter(key => key !== "review" || request.review_count > 0);
  const counts = { include: request.include_count, review: request.review_count, exclude: request.exclude_count };
  let overlap = request.overlap_count || 0;
  for (const change of Object.values(changes)) {
    counts[change.initial]--;
    counts[change.status]++;
    if (change.overlap) overlap += Number(change.status === "include") - Number(change.initial === "include");
  }
  const added = counts.include - overlap;
  const next = operation === "add" ? request.before_count + added : counts.include;
  const whole = next > 0 && next === request.dataset_count;
  const target = request.research_id ? "本研究" : "项目";
  const operations: string[] = request.allowed_operations || [request.operation];
  const stale = (context.scope_version_id && context.scope_version_id !== request.expected_scope_version_id)
    || (context.revision != null && context.revision !== request.expected_revision);
  const revise = (row: Candidate, value: Status) => {
    const updated = { ...changes };
    if (value === row.status) delete updated[row.id];
    else updated[row.id] = { initial: row.status, status: value, overlap: row.in_research };
    setChanges(updated);
    setAllConfirmed(false);
  };
  const requery = (event: React.FormEvent) => {
    event.preventDefault();
    const filters = Object.fromEntries(Object.keys(fields).map(key =>
      [key, key === "start" || key === "end" ? Number(scope[key]) || null : (scope[key] || "").trim()]));
    submit({ requery: true, scope: filters, dataset_version_id: dataset, expected_revision: context.revision });
  };
  const suggest = (topic: string) => submit({
    requery: true, scope: { industry: topic },
    dataset_version_id: request.dataset_version_id, expected_revision: request.expected_revision,
  });
  const confirm = () => submit({
    confirmed: true, operation, expected_revision: request.expected_revision, confirm_all: whole && allConfirmed,
    overrides: Object.fromEntries(Object.entries(changes).map(([id, value]) => [id, value.status])),
  });
  const cancelButton = <button type="button" className="text-button" disabled={busy} onClick={cancel}>取消本次研究</button>;
  return <section className="task-input scope-proposal" aria-label="研究范围确认">
    <h3>{request.clarification ? "补充检索条件" : operation === "new" ? "确认独立研究范围" : request.research_id ? "确认本研究的范围" : "确认项目研究范围"}</h3>
    {stale && <p className="notice">研究范围已有新版本，请重新检索并核对清单。</p>}
    {request.clarification && <p>{request.clarification}</p>}
    {!!request.dataset_name && !editing && <p className="small muted">检索数据库 · {request.dataset_name} · {count(request.dataset_count)}
      {request.within_scope && ` · 仅在已确认的 ${count(request.before_count)} 中筛选`}</p>}
    {(!editing || !request.candidate_count) && request.notes?.map((note: string) => <p key={note} className="small muted">{note}</p>)}
    {request.broadened && <p className="notice">
      「{request.original_topic}」未找到可直接纳入的专利，已扩大到「{request.scope.industry}」。
      确认后将按扩大后的范围统计，原问题仅作为专题分析。
    </p>}
    {request.attempts?.length > 1 && <details className="small muted">
      <summary>查看检索过程</summary>
      {request.attempts.map((step: Json) => <p key={step.stage}>
        {step.stage === "initial" ? "原主题" : step.stage === "synonyms" ? "同义补检" : "扩大主题"} · {step.strategy} · 拟纳入 {count(step.included)}
      </p>)}
    </details>}
    {!request.clarification && !request.candidate_count && !request.retry_search && <p className="notice">当前范围保持不变，可调整关键词、年份或检索库。</p>}
    {((!request.include_count && !request.clarification) || request.retry_search) &&
      <button type="button" className="btn primary" disabled={busy || !!stale} onClick={() => submit({ recover: true })}>
        {request.retry_search ? "重试检索与筛选" : "按原问题重新检索"}
      </button>}
    {!!request.suggestions?.length && <div className="proposal-actions">
      <span className="small muted">可选方向（按标题命中）</span>
      {request.suggestions.map((item: Json) => <button type="button" className="text-button" key={item.topic}
        disabled={busy || !!stale} onClick={() => suggest(item.topic)}>检索{item.topic} · {count(item.count)}</button>)}
    </div>}
    {editing ? <form onSubmit={requery}>
      <div className="form-grid">
        {request.versions?.length > 0 && <label className="form-field">检索数据库
          <select value={dataset || ""} onChange={e => setDataset(e.target.value)} disabled={busy} required>
            {!dataset && <option value="">选择检索数据库</option>}
            {request.versions.map((v: Json) => <option key={v.id} value={v.id}>{v.name}</option>)}
          </select>
        </label>}
        {Object.entries(fields).map(([key, label]) => <label key={key} className="form-field">{label}
          <input type={key === "start" || key === "end" ? "number" : "text"} value={scope[key] ?? ""} disabled={busy}
            onChange={e => setScope({ ...scope, [key]: e.target.value })} />
          {key === "q" && <small>同义词用 OR，不同必需条件用 AND。</small>}
        </label>)}
      </div>
      <p className="small muted">重新检索后请核对新清单，原有研究范围会保留到确认时。</p>
      <div className="proposal-actions">
        <button className="btn primary" disabled={busy || !dataset}>{busy ? "检索中…" : request.clarification ? "检索候选专利" : "重新检索"}</button>
        {cancelButton}
      </div>
    </form> : <>
      <dl className="proposal-details">
        {request.scope?.industry && <><dt>研究主题</dt><dd>{request.scope.industry}</dd></>}
        {request.scope?.goal && <><dt>研究目标</dt><dd>{request.scope.goal}</dd></>}
        {request.strategy && <><dt>检索策略</dt><dd>{request.strategy}</dd></>}
      </dl>
      <div className="proposal-counts">
        <div>去重候选<strong>{count(request.candidate_count)}</strong></div>
        {statuses.map(key => <div key={key} data-status={key}>{labels[key]}<strong>{count(counts[key])}</strong></div>)}
      </div>
      <div className="proposal-actions">
        <button className="text-button" disabled={busy} aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? "收起" : "查看"}专利清单</button>
        <button className="text-button" disabled={busy} onClick={() => setEditing(true)}>调整检索策略</button>
        {!!Object.keys(changes).length && <button className="text-button" disabled={busy} onClick={() => { setChanges({}); setAllConfirmed(false); }}>撤销全部手动调整</button>}
      </div>
      {expanded && <div className="proposal-list">
        <label>按初筛结果查看 <select disabled={busy} value={status} onChange={e => { setStatus(e.target.value as Status | ""); setPage(0); }}>
          <option value="">全部候选</option>
          {statuses.map(key => <option value={key} key={key}>{labels[key]} · {count(request[key + "_count"])}</option>)}
        </select></label>
        {error ? <p role="alert">{error.message} <button className="text-button" onClick={() => mutate()}>重试</button></p>
          : !data ? <p role="status">正在读取申请清单…</p> : !data.total_count ? <p>此类别暂无申请。</p> : <>
          <div className="proposal-scroll" key={params.toString()}>
            {data.items.map(row => <article key={row.id}>
              <div><strong>{row.title || "未提供标题"}</strong>
                <p className="small muted">{[row.application_number, row.application_date, ...(row.branches || []), row.sources.map(key => sourceLabels[key] || key).join("、"), row.in_research && "已在范围内"].filter(Boolean).join(" · ")}</p>
                <p>{row.reason}</p></div>
              <select aria-label={`复核 ${row.application_number}`} disabled={busy} value={changes[row.id]?.status || row.status} onChange={e => revise(row, e.target.value as Status)}>
                {statuses.map(key => <option key={key} value={key}>{labels[key]}</option>)}
              </select>
            </article>)}
          </div>
          {data.total_count > limit && <div className="proposal-actions">
            <button className="text-button" disabled={!page || busy} onClick={() => setPage(page - 1)}>上一页</button>
            <span>第 {page + 1} / {Math.ceil(data.total_count / limit)} 页</span>
            <button className="text-button" disabled={(page + 1) * limit >= data.total_count || busy} onClick={() => setPage(page + 1)}>下一页</button>
          </div>}
        </>}
      </div>}
      {operations.length > 1 && <label>采用方式 <select value={operation} disabled={busy} onChange={e => { setOperation(e.target.value); setAllConfirmed(false); }}>
        {operations.map(key => <option value={key} key={key}>{key === "new" ? "新建独立研究" : key === "add" ? `追加到${target}范围` : `替换${target}范围`}</option>)}
      </select></label>}
      {request.before_count != null && <p>当前范围 {count(request.before_count)}。{operation === "add" ? `重合 ${count(overlap)}，新增 ${count(added)}，去重后共 ${count(next)}。` : operation === "new" ? "新研究独立保存，原范围保持不变。" : `确认后替换为 ${count(next)}，旧报告保留原范围。`}</p>}
      {!counts.include ? <p className="notice">没有拟纳入的申请，研究范围保持不变。</p>
        : whole ? <label className="radio-choice"><input type="checkbox" disabled={busy} checked={allConfirmed} onChange={e => setAllConfirmed(e.target.checked)} />
          确认分析「{request.dataset_name}」全部 {count(next)}，全量分类将逐件处理。</label>
        : <p className="small muted">仅拟纳入的申请会用于后续统计、分类和报告。</p>}
      <div className="proposal-actions">
        {counts.include > 0 && <button className="btn primary" disabled={busy || !!stale || (operation === "add" && !added) || (whole && !allConfirmed)} onClick={confirm}>
          {busy ? "提交中…" : `确认${operation === "add" ? "追加 " + count(added) : (request.broadened ? "采用「" + request.scope.industry + "」" : "采用 ") + count(next)}并继续研究`}
        </button>}
        {cancelButton}
      </div>
    </>}
  </section>;
}
