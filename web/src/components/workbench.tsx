"use client";
import { patentCitation } from "@/lib/patent-citation";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "next/navigation";
import { api, describe, Json, Page, patch, post, put, refresh, terminal, useApi } from "@/lib/api";
import { datasetInterval, materialInterval, qualityInterval } from "@/lib/polling";
import { startAnalysisConversation } from "@/lib/analysis-conversation";
import { useStore } from "@/lib/store";
import type { PatentReference } from "@/lib/patent-evidence";
import { ChartCard } from "./charts";
import { DataTable, Empty, ErrorNotice, Modal, Readable, TaskCard } from "./shared";
import type { Navigate } from "./workspace";
import Explorer from "./explorer";
import ResearchOverview from "./research-overview";
import ResearchStrategy from "./research-strategy";
import PatentEvidenceDialog from "./patent-evidence-dialog";

const perspectives = [["technology", "年度 × 方法"], ["branches", "方法 × 场景"], ["competition", "主体 × 方法"]];

function directionLabel(title: string) {
  const label = title.replace(/^\s*(?:(?:候选)?方向\s*[一二三四五六七八九十百两\d]+|P\s*\d+)\s*[:：、.．—-]\s*/i, "")
    .replace(/[（(]([^()（）]*)[）)]/g, (part, note) =>
      /(?:\b(?:EP|CN|US|WO|JP|KR)\s*\d{5,}|验证顺序|验证优先级|先行验证)/i.test(note) ? "" : part)
    .trim();
  return label || title;
}

export default function Workbench({ project, scopeTarget = project, navigate, overviewArt, ask }: {
  project: Json; scopeTarget?: Json; navigate: Navigate; overviewArt?: ReactNode; ask?: (conversationId: string | null) => void;
}) {
  const params = useSearchParams(); const perspective = params.get("analysis") || "technology";
  const tab = params.get("tab") === "analysis" && perspective === "opportunity" ? "layout" : params.get("tab") || "overview";
  const analysisId = params.get("analysis_id") || project.current_analysis_id; const suffix = `${analysisId ? `&analysis_id=${analysisId}` : ""}${project.research_id ? `&research_id=${project.research_id}` : ""}`;
  const view = tab === "layout" ? "roadmap" : tab === "analysis" ? ({ branches: "technology", competition: "landscape", geography: "geography", technology: "landscape" } as Json)[perspective] || "technology" : "overview";
  const showResults = tab === "analysis" || tab === "layout";
  const { data: analysis, error, isLoading } = useApi(showResults || tab === "overview" ? `/api/projects/${project.id}/analysis?view=${view}${suffix}${view === "technology" ? "&include_memberships=false" : ""}` : null);
  const {data: history} = useApi(showResults||tab==="data"||tab==="overview"?`/api/projects/${project.id}/explore?summary_only=true${project.research_id?"&research_id="+project.research_id:""}`:null);
  const choices:Json[] = history?.choices||[];
  const current = choices.find(c=>c.id===analysis?.analysis_id);
  // Choices are subsets of the same project, data version and scope. Strategy revisions need no extra set.
  const canInspect = current && (current.selection_id || (current.count > 0 && current.count === history?.scope_application_count));
  const selected = choices.find(c => c.id === analysisId);
  const stages: Record<string, string> = { strategy: "智能体综合分析与布局计划", correction: "分类修订", semantic: "语义分类与统计分析", statistics: "统计分析" };
  const resultName = (c: Json) => c.result_version === null ? "初步分析" :
    c.result_version ? "研究成果 V" + c.result_version : "研究成果";
  const adopted = analysisId === project.current_analysis_id;
  const switchResult = (id: string) => {
    setDirection(""); setChartKey("");
    navigate({ analysis_id: id === project.current_analysis_id ? null : id });
  };
  const [direction,setDirection]=useState("");
  const [chartKey,setChartKey]=useState("");
  const [showCharts, setShowCharts] = useState(false);
  const technology = view==="technology"?analysis:undefined;
  const reviews:Json[] = technology?.data?.data?.review_records||[];
  const track = useStore(s => s.track); const setDraft = useStore(s => s.draft);
  const [selectedPatent, setSelectedPatent] = useState<PatentReference>();
  const linkedPatent = tab === "data" ? params.get("patent") : null;
  const sourceAnalysisId = params.get("analysis_id");
  const searchSource = {
    source_kind: sourceAnalysisId ? "analysis" : project.research_id ? "research" : "project",
    source_id: sourceAnalysisId || project.research_id || project.id,
  } as const;
  const activePatent = selectedPatent || (linkedPatent ? { application_id: linkedPatent, ...searchSource } : undefined);
  const openDirectionPatent = (applicationId: string, directionId: string) => {
    if (analysis?.analysis_id) setSelectedPatent({ application_id: applicationId, source_kind: "analysis",
      source_id: analysis.analysis_id, direction_id: directionId });
  };
  const [runError, setRunError] = useState<unknown>(); const [working, setWorking] = useState(false);
  const [statisticsRun, setStatisticsRun] = useState<string>();
  const submission = useRef<{ key: string; semantic: boolean | "strategy" | "statistics"; busy: boolean } | undefined>(undefined);
  const [correction, setCorrection] = useState(false);
  const [correctionRun, setCorrectionRun] = useState<string>(); const [correcting, setCorrecting] = useState(false);
  const { data: correctionTask, error: correctionTaskError } = useApi(correctionRun ? `/api/runs/${correctionRun}` : null, task => terminal(task?.status) ? 0 : 1500);
  const correctionPending = correcting || !!correctionRun;
  const [application, setApplication] = useState(""); const [dimension, setDimension] = useState("methods"); const [themes, setThemes] = useState<string[]>([]);
  const [correctionNumber, setCorrectionNumber] = useState("");
  const { data: correctionRecords } = useApi<Page>(correction ? `/api/projects/${project.id}/patents?analysis_id=${analysis?.analysis_id || project.current_analysis_id}&limit=200${correctionNumber ? `&application_number=${encodeURIComponent(correctionNumber)}` : ""}` : null);
  const wrapper = analysis?.data; const data = wrapper?.data;
  const selectedPlan = data?.items?.find((d:Json)=>(d.id||d.stable_id)===direction)||data?.items?.[0];
  const graphNames:Record<string,string> = {method_scene:"方法与场景",theme_profile:"主题分布",yearly:"年度申请",annual_theme:"年度与方法",methods:"技术方法",elements:"基础要素",scenarios:"应用场景",ipc:"IPC",applicants:"申请人",subject_matrix:"主体与方法",country:"来源地"};
  const kinds = wrapper?.charts_by_kind || {};
  const graphGroups:Record<string,string[]> = {
    technology:kinds.annual_theme?["annual_theme"]:["yearly"],
    branches:kinds.theme_profile?["method_scene","theme_profile"]:["methods","elements","scenarios","ipc"],
    competition:kinds.subject_matrix?["subject_matrix"]:["applicants"],geography:["country"]};
  const graphs = (graphGroups[perspective]||[]).filter(k=>wrapper?.charts_by_kind?.[k]);
  const graph = graphs.includes(chartKey)?chartKey:graphs[0];
  const inspect = (target:string) => navigate({tab:target,set:current?.selection_id||null,classId:current?.semantic?current.id:null,
    dim:target==="subjects"?(perspective==="geography"?"countries":"applicants"):current?.semantic?"methods":null,within:null,year:null,group:null,focusId:null,pg:null,job:null,sourceTab:null,searchScope:"research"});
  const start = async (semantic: boolean | "strategy" | "statistics" = false) => {
    if (submission.current?.busy) return;
    if (!submission.current || submission.current.semantic !== semantic) submission.current = { key: crypto.randomUUID(), semantic, busy: false };
    submission.current.busy = true;
    setWorking(true); setRunError(undefined);
    try {
      if (semantic === "statistics") {
        if (project.research_id || project.current_research_id) return;
        const task = await post("/api/projects/" + project.id + "/runs", { action: "analyze", semantic_mode: "off" }, submission.current.key);
        setStatisticsRun(task.run_id);
        track(project.id, task.run_id);
        submission.current = undefined;
        return;
      }
      const task = await startAnalysisConversation({ ...scopeTarget, id: project.id, conversation_id: params.get("conversation") }, semantic, submission.current.key, post);
      track(project.id, task.run_id); await refresh();
      navigate({ view: "chat", conversation: task.conversation_id, research: scopeTarget.research_id || null, message: task.message_id || null, version: null, diff: null, anchor: null, analysis_id: null, patent: null, chart_id: null });
      submission.current = undefined;
    }
    catch (e) { setRunError(e); } finally { if (submission.current) submission.current.busy = false; setWorking(false); }
  };
  const bring = async (text: string) => { try { const conversationId = project.main_conversation_id || (project.research_id ? (await post(`/api/research-versions/${project.research_id}/conversation`)).conversation_id : null); const key = `${project.id}:${conversationId || "draft"}`; setDraft(key, { content: [useStore.getState().drafts[key]?.content, text].filter(Boolean).join("\n\n") }); if (ask) ask(conversationId); else navigate({ view: "chat", research: project.research_id || null, conversation: conversationId, version: null, diff: null, anchor: null, message: null }); } catch (e) { setRunError(e); } };
  const continueConversation = () => navigate({ view: "chat", conversation: project.main_conversation_id || params.get("conversation"), research: project.research_id || null, version: null, diff: null, anchor: null, message: null });
  const scopeConfirmed = !!project.scope?.application_count;
  const strategyView = tab === "layout";
  const alternate = choices.find(c => c.id !== analysisId && c.result_version !== null && c.plan_count > 0);
  const projectOnly = !analysisId && !project.research_id && project.current_research_id;
  const emptyAnalysisTitle = projectOnly ? "项目范围尚未关联分析成果" : "研究结果尚未生成";
  const strategyEmpty = <Empty title={projectOnly ? "项目范围尚未关联布局计划" : "当前结果还没有布局计划"}>
    {!project.dataset_version_id ? <button className="btn secondary" onClick={() => navigate({ tab: "data" })}>选择专利数据</button> : <>
      <p>根据研究目标和当前专利生成阶段任务。</p>
      {alternate && <button className="btn secondary" onClick={() => navigate({ analysis_id: alternate.id })}>
        查看其他版本 · {alternate.count} 件 · {alternate.plan_count} 项计划 →
      </button>}
    </>}
  </Empty>;
  const taxonomy = technology?.data?.data?.taxonomy || {};
  useEffect(() => {
    if (!correctionRun || correctionTask?.id !== correctionRun || !terminal(correctionTask.status)) return;
    setCorrectionRun(undefined);
    if (correctionTask.status === "succeeded") { setCorrection(false); setRunError(undefined); refresh(); }
    else setRunError(new Error(correctionTask.error?.message || (correctionTask.status === "cancelled" ? "分类修订已停止，当前输入已保留。" : "分类修订失败，当前输入已保留。")));
  }, [correctionRun, correctionTask]);
  const correct = async () => {
    if (correctionPending) return;
    setCorrecting(true); setRunError(undefined);
    try { const result = await post(`/api/projects/${project.id}/analysis/revisions`, { base_analysis_id: analysis?.analysis_id, expected_current_analysis_id: project.current_analysis_id, ...(project.research_id ? { research_id: project.research_id } : {}), corrections: [{ application_id: application, dimension, theme_ids: themes }] }); if (result.run_id) { track(project.id, result.run_id); setCorrectionRun(result.run_id); } await refresh(); }
    catch (e) { setRunError(e); } finally { setCorrecting(false); }
  };
  if (["search", "topic", "evolution", "subjects"].includes(tab)) {
    return <Explorer project={project} scopeTarget={scopeTarget} ask={ask} tab={tab} navigate={navigate} />;
  }
  return <section className={tab==="overview"?"pc pc-work workbench-view":"pc pc-work"} aria-label="分析工作台">
    <div id={`panel-${tab}`} className="workbench-panel" aria-label={tab === "scope" ? "范围与目标" : tab === "data" ? "数据与范围" : tab === "layout" ? "布局计划" : tab === "analysis" ? "态势分析" : "研究概览"}>
      {tab === "scope" ? <><Scope project={project} navigate={navigate} start={() => start(false)} bring={bring} /><ErrorNotice error={runError} /></> : tab === "data" ? <Data key={project.id+project.research_id} project={project} navigate={navigate} /> : tab === "overview" ? <ResearchOverview project={project} analysis={analysis} navigate={navigate} art={overviewArt} choice={canInspect && analysis?.snapshot_status !== "stale" ? current : undefined} ask={bring} openPatent={openDirectionPatent} actions={<><button className="btn primary" disabled={working || !project.dataset_version_id} onClick={() => start("strategy")}>生成布局计划</button><button className="btn secondary" disabled={working || !project.dataset_version_id} onClick={() => start(false)}>统计分析</button><button className="btn secondary" disabled={working || !project.dataset_version_id} onClick={() => start(true)}>{working ? "提交中" : "完整语义分析（可选）"}</button></>}>
        <ErrorNotice error={error || runError || correctionTaskError} />
        {!scopeConfirmed && <p className="notice">研究范围待确定。发起研究后，助手将先检索专利，供你确认清单。<button className="text-button" onClick={() => navigate({ tab: "scope" })}>完善范围 →</button></p>}
        {analysisId && analysisId !== project.current_analysis_id && <p className="pc-note">正在查看其他版本。切换查看不会更改研究采用的结果或报告。新任务按当前研究范围执行{history?.scope_application_count != null ? "（" + history.scope_application_count + " 件）" : ""}。</p>}
        {analysis?.snapshot_status === "stale" && <p className="notice">当前分析基于历史范围或数据版本；修改后的项目条件需要重新计算。历史成果仍可查看。</p>}
        {!analysis ? error ? <button className="text-button" onClick={() => refresh()}>重新读取研究成果</button> : <p className="notice" role="status">正在读取研究成果…</p> : !analysis.analysis_id ? <Empty title={emptyAnalysisTitle}><p>在对话中明确研究目标，完成数据准备后开展分析。</p><div className="actions"><button className="btn primary" onClick={continueConversation}>继续研究对话</button><button className="btn secondary" onClick={() => navigate({ tab: "data" })}>准备专题数据</button></div></Empty> : wrapper?.status === "unavailable" ? <Empty title="研究概览暂不可用"><p>{wrapper.reason}</p></Empty> : <>
          {(data?.findings?.length || data?.risks?.length || data?.actions?.length) > 0 && <details className="pc-box study-notes">
            <summary>主要发现、风险与建议行动</summary>
            <Coverage value={data?.coverage || data?.semantic_coverage || data?.semantic} />
            {!!data?.findings?.length && <><h3>主要发现</h3><ul>{data.findings.map((f: Json, i: number) =>
              <li key={f.id || i}>{f.text || <Readable value={f} />}</li>)}</ul></>}
            {!!data?.risks?.length && <><h3>风险关注</h3><Readable value={data.risks} /></>}
            {!!data?.actions?.length && <><h3>建议行动</h3><Readable value={data.actions} />
              <button className="text-button" onClick={() => bring("请根据当前分析的行动建议，梳理下一阶段需要验证的问题和证据。")}>带入对话 →</button></>}
          </details>}
          {!!wrapper?.chart_ids?.length && <details className="pc-box study-charts" onToggle={e => setShowCharts(e.currentTarget.open)}>
            <summary>全部分析图表 · {wrapper.chart_ids.length} 张</summary>
            {showCharts && <div className="chart-grid">{wrapper.chart_ids.map((id: string) => <ChartCard key={id} id={id} projectId={project.id} />)}</div>}
          </details>}
          {(wrapper?.evidence_ids || []).length > 0 && <Evidence ids={wrapper.evidence_ids} />}
        </>}
      </ResearchOverview> : <>
        <div className="pc-head"><div><h1>{tab==="layout"?"布局计划":"态势分析"}</h1></div>
          <div className="pc-actions">
            {strategyView ?
              <button className="btn primary" disabled={working || !project.dataset_version_id} onClick={() => start("strategy")}>{analysisId&&analysisId!==project.current_analysis_id?"按研究范围生成布局计划":"生成布局计划"}</button> :
              <button className="btn primary" disabled={working || !project.dataset_version_id} onClick={() => start(false)}>{working ? "提交中…" : analysisId ? "重算统计" : "生成态势分析"}</button>}
            {!strategyView && scopeConfirmed && !project.research_id && !project.current_research_id && project.dataset_version_id &&
              <button className="btn secondary" disabled={working} onClick={() => start("statistics")}>仅统计（无需模型）</button>}
            <details className="wb-run"><summary>更多分析</summary><div className="pc-box">
              <p>当前研究范围 {scopeConfirmed ? project.scope.application_count + " 件" : "待确定"}。布局计划与语义分析通过研究对话发起。</p>
              {strategyView ? <button className="pc-link" disabled={working || !project.dataset_version_id} onClick={() => start(false)}>统计分析</button> :
                <button className="pc-link" disabled={working || !project.dataset_version_id} onClick={() => start("strategy")}>按研究范围生成布局计划</button>}
              <button className="pc-link" disabled={working || !project.dataset_version_id} onClick={() => start(true)}>{working ? "提交中" : "完整语义分析（可选）"}</button>
            </div></details>
          </div>
        </div>
        {statisticsRun && <TaskCard key={statisticsRun} id={statisticsRun} project={project}
          onResult={result => { if (result.analysis_id) switchResult(result.analysis_id); }} />}
        <div className="pc-context">
          {analysisId && <strong>{adopted ? "当前" : "正在查看 · "}{selected ? resultName(selected) : "研究成果"}</strong>}
          {selected && <span>{selected.count} 件专利 · {selected.plan_count} 项布局计划</span>}
          {!adopted && project.current_analysis_id && <button className="pc-link" onClick={() => switchResult(project.current_analysis_id)}>返回当前成果</button>}
          {analysis?.summary&&analysis.summary.publication_count!==analysis.summary.application_count&&<span>{analysis.summary.publication_count} 条公开记录</span>}
          {current?.semantic&&<span>完整归类 {current.semantic.classified_count} · 待复核 {current.semantic.review_count}</span>}
          {tab==="analysis"&&current?.semantic?.hybrid&&<span>{current.semantic.hybrid.clusters} 个相似群组 · {current.semantic.hybrid.clustered} 件</span>}
          {tab==="analysis"&&current&&current.plan_count>0&&<button className="pc-link" onClick={()=>navigate({tab:"layout",analysis_id:current.id})}>查看布局计划 · {current.plan_count} 项 →</button>}
          {canInspect&&<button className="pc-link" onClick={()=>inspect("search")}>查看原集合 →</button>}
          {choices.length > (selected ? 1 : 0) && <details key={analysisId} className="wb-history">
            <summary>查看历史版本</summary>
            <p>切换仅影响查看，不会更改研究采用的成果或报告。</p>
            {choices.map(c => <button type="button" key={c.id} disabled={c.id === analysisId}
              onClick={() => switchResult(c.id)}>
              <strong>{resultName(c)}</strong>
              <span>{stages[c.stage] || (c.semantic ? "语义分类" : "统计分析")}</span>
              <span>{c.count} 件专利 · {c.plan_count} 项布局计划</span>
              <span>{c.id === project.current_analysis_id ? "当前采用" : c.result_version === null ? "中间成果" : "历史成果"}{c.id === analysisId && " · 查看中"}</span>
            </button>)}
          </details>}
        </div>
        {!scopeConfirmed && <p className="notice">研究范围待确定。发起研究后，助手将先检索专利，供你确认清单。<button className="text-button" onClick={() => navigate({ tab: "scope" })}>完善范围 →</button></p>}
        {analysis?.snapshot_status === "stale" && <p className="notice">当前分析基于历史范围或数据版本；修改后的项目条件需要重新计算。历史成果仍可查看。</p>}
        <ErrorNotice error={error || runError || correctionTaskError} />
        {tab === "analysis" && <nav className="workbench-analysis-tabs workspace-nav" aria-label="分析视角">{perspectives.map(([value, label]) => <button key={value} className={perspective === value ? "active" : ""} onClick={() => navigate({ analysis: value })}>{label}</button>)}</nav>}
        {isLoading ? <p role="status">正在核对分析版本与样本范围…</p> : error&&!analysis ? null : !analysis?.analysis_id ? strategyView ? strategyEmpty : <Empty title={emptyAnalysisTitle}>{project.dataset_version_id ? <p>点击“生成态势分析”或在对话中发起分析。</p> : <button className="btn secondary" onClick={() => navigate({ tab: "data" })}>选择专利数据</button>}</Empty> : <>
          {wrapper?.status === "unavailable" ? strategyView ? strategyEmpty : <Empty title="此分析视角暂不可用"><p>{wrapper.reason}</p></Empty> : <>
            {strategyView ? !selectedPlan ? strategyEmpty : <div className="wb-plan">
              <nav className="wb-directions" aria-label="候选方向"><span>候选方向</span>
                <div className="wb-direction-options">{data.items.map((item:Json,i:number)=><button type="button" key={item.id||item.stable_id||i}
                  aria-pressed={selectedPlan===item} onClick={()=>setDirection(item.id||item.stable_id)}>
                  {directionLabel(item.title||item.direction||"候选方向")}</button>)}</div>
              </nav>
              <ResearchStrategy key={selectedPlan.id||selectedPlan.stable_id} item={selectedPlan}>
                <DirectionEvidence item={selectedPlan} open={openDirectionPatent} />
                <button className="btn secondary" onClick={()=>bring("请围绕候选方向「"+(selectedPlan.title||selectedPlan.direction)+"」进一步核查原文与阶段验收条件。")}>带入对话 →</button>
              </ResearchStrategy>
            </div>:<>
              {perspective==="branches"&&<div className="pc-between">
                {canInspect?<button className="pc-link" onClick={()=>inspect("topic")}>进入主题分析与复核 →</button>:
                  <button className="pc-link" onClick={()=>setCorrection(true)} disabled={!Object.keys(taxonomy).length||analysis.analysis_id!==project.current_analysis_id}>纠正分类归属</button>}
              </div>}
              {perspective!=="branches"&&<div className="pc-between">
                {perspective==="competition"&&<span>共同申请按各方分别计入</span>}
                {canInspect&&<button className="pc-link" onClick={()=>inspect(perspective==="technology"?"evolution":"subjects")}>
                  {perspective==="technology"?"查看技术演化":"比较主体与地域"} →</button>}
              </div>}
              {graphs.length>1&&<div className="pc-tabs wb-kinds" aria-label="图表指标">{graphs.map(k=><button key={k} aria-pressed={k===graph} onClick={()=>setChartKey(k)}>{graphNames[k]}</button>)}</div>}
              {perspective==="geography"&&!data?.country?.length?<p className="pc-box">当前样本缺少申请人来源信息，无法计算地域排名。</p>:
                graph?<ChartCard key={wrapper.charts_by_kind[graph]} id={wrapper.charts_by_kind[graph]} projectId={project.id} interactive/>:
                  <div className="chart-grid">{(wrapper?.chart_ids||[]).map((id:string)=><ChartCard key={id} id={id} projectId={project.id}/>)}</div>}
              {perspective==="geography"&&<p className="pc-note">地域统计以申请人来源为准。
                {data?.provinces_coverage!=null&&<>省州覆盖 {data.provinces_coverage} 件，城市或地区覆盖 {data.cities_coverage} 件，可在“竞争与地域”分组查看。</>}
                仅凭来源地无法判断有效保护地或完整同族布局。</p>}
              {perspective==="branches"&&reviews.length>0&&<ReviewRecords key={analysis.analysis_id} records={reviews}
                open={applicationId=>setSelectedPatent({application_id:applicationId,source_kind:"analysis",source_id:analysis.analysis_id})} />}
              {!!wrapper?.evidence_ids?.length&&<Evidence ids={wrapper.evidence_ids}/>}
            </>}
          </>}
        </>}
      </>}
    </div>
    {correction && <Modal title="纠正逐条分类归属" close={() => setCorrection(false)}><fieldset disabled={correctionPending}><label className="form-field">定位申请号<input value={correctionNumber} onChange={e => setCorrectionNumber(e.target.value)} placeholder="输入原申请号定位记录" /></label><label className="form-field">申请记录<select value={application} onChange={e => setApplication(e.target.value)}><option value="">选择记录</option>{(correctionRecords?.items || []).map((item: Json) => <option key={item.id} value={item.id}>{item.application_number} · {item.title?.slice(0, 60)}</option>)}</select></label><label className="form-field">维度<select value={dimension} onChange={e => { setDimension(e.target.value); setThemes([]); }}><option value="elements">基础要素</option><option value="methods">技术方法</option><option value="scenarios">应用场景</option></select></label>{(taxonomy[dimension] || []).map((theme: Json) => <label className="radio-choice" key={theme.id}><input type="checkbox" checked={themes.includes(theme.id)} onChange={e => setThemes(current => e.target.checked ? [...current, theme.id] : current.filter(id => id !== theme.id))} />{theme.label}</label>)}<p className="small muted">确认后产生新的分析版本，重新计算统计；历史报告保持原有快照。</p><button className="btn primary" onClick={correct} disabled={!application || correctionPending}>{correctionPending ? "正在保存…" : "保存分类修订"}</button></fieldset>{correctionPending && <p className="small muted" role="status">正在保存分类修订，完成后刷新分析结果。</p>}<ErrorNotice error={runError || correctionTaskError} /></Modal>}
    {activePatent && <PatentEvidenceDialog key={activePatent.application_id + activePatent.source_id}
      projectId={project.id} currentDatasetId={project.dataset_version_id} currentScopeId={project.scope_version_id} reference={activePatent}
      close={() => { setSelectedPatent(undefined); if (linkedPatent) navigate({ patent: null }); }}
      add={async item => {
        const conversationId = project.main_conversation_id || (project.research_id
          ? (await post(`/api/research-versions/${project.research_id}/conversation`)).conversation_id : null);
        useStore.getState().addPatent(`${project.id}:${conversationId || "draft"}`, item);
        setSelectedPatent(undefined);
        if (ask) {
          if (linkedPatent) navigate({ patent: null });
          ask(conversationId);
        } else navigate({ view: "chat", research: project.research_id || null, conversation: conversationId,
          patent: null, version: null, diff: null, anchor: null, message: null });
      }} />}
  </section>;
}
function ReviewRecords({ records, open }: { records: Json[]; open: (applicationId: string) => void }) {
  const pageSize = 100;
  const [page, setPage] = useState(0);
  const pageCount = Math.ceil(records.length / pageSize);
  const current = Math.min(page, pageCount - 1);
  return <details className="pc-box">
    <summary>待复核记录 · {records.length} 件</summary>
    <DataTable headings={["申请号", "待复核原因"]} rows={records.slice(current * pageSize, (current + 1) * pageSize).map(record => [
      <button className="pc-link" key={record.application_id} onClick={() => open(record.application_id)}>{record.application_number || "核对原文"}</button>,
      (record.descriptions || record.reasons || []).join("、")])} />
    {pageCount > 1 && <div className="pc-between pc-pager">
      <button className="pc-link" disabled={current === 0} onClick={() => setPage(current - 1)}>上一页</button>
      <label>第 <select aria-label="待复核记录页码" value={current} onChange={event => setPage(Number(event.target.value))}>
        {Array.from({ length: pageCount }, (_, index) => <option key={index} value={index}>{index + 1}</option>)}
      </select> / {pageCount} 页</label>
      <button className="pc-link" disabled={current + 1 === pageCount} onClick={() => setPage(current + 1)}>下一页</button>
    </div>}
  </details>;
}
function DirectionEvidence({ item, open }: { item: Json; open: (id: string, directionId: string) => void }) {
  if (!item.id || item.basis === "mock" || item.provenance?.kind === "mock") return null;
  const evidence = new Map<string, string>((item.evidence || []).filter((entry: Json) => entry.application_id)
    .map((entry: Json) => [entry.application_id, entry.application_number]));
  const ids = [...new Set<string>([...evidence.keys(), ...(item.supporting_application_ids || [])])];
  if (!ids.length) return null;
  return <div className="actions direction-evidence">{ids.map((id, index) => <button type="button" key={id}
    className="text-button" onClick={() => open(id, item.id)}>查看专利 {evidence.get(id) || index + 1}</button>)}</div>;
}
function Coverage({ value }: { value?: Json }) { return value ? <><div className="coverage-strip">{[["total_count", "入选"], ["processed_count", "已处理"], ["classified_count", "已归类"], ["review_count", "待复核"], ["cached_count", "缓存复用"]].map(([key, label]) => value[key] !== undefined && <span key={key}>{label} <strong>{value[key]}</strong></span>)}</div>{value.counting_note && <p className="small muted">{value.counting_note}</p>}</> : null; }
function Evidence({ ids }: { ids: string[] }) {
  const [detail, setDetail] = useState<Json>(); const [error, setError] = useState<unknown>();
  return <section className="section"><details className="compact-details"><summary>统计口径与原文证据（{ids.length}）</summary><div className="actions">{ids.map((id, i) => <button className="text-button" key={id} onClick={async () => { try { setDetail(await api(`/api/evidence/${id}`)); } catch (e) { setError(e); } }}>证据 {i + 1}</button>)}</div></details><ErrorNotice error={error} />{detail && <Modal title="统计与原文依据" close={() => setDetail(undefined)} wide><Readable value={detail.content} /></Modal>}</section>;
}
function Scope({ project, navigate, start, bring }: {
  project: Json; navigate: Navigate; start: () => Promise<void>; bring: (text: string) => void;
}) {
  const [values, setValues] = useState<Json>(project.scope?.content || {});
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [baseVersion, setBaseVersion] = useState(project.scope_version_id);
  const [saved, setSaved] = useState(false);
  const active = project.scope?.application_count;
  const stale = baseVersion !== project.scope_version_id;
  const scope = project.scope?.content || {};
  const method = scope.fixed_selection?.method;
  const save = async (preview: boolean) => {
    setBusy(true); setError(undefined);
    try {
      const result = await patch(`/api/projects/${project.id}/scope`, {
        expected_scope_version_id: baseVersion, changes: values, confirmed: false, research_id: project.research_id,
      });
      setBaseVersion(result.id);
      await refresh();
      setSaved(true);
      if (preview) await start();
    } catch (e) { setError(e); } finally { setBusy(false); }
  };
  const browse = (research: boolean) => navigate({
    tab: "search", set: null, classId: null, within: null, pg: null, group: null, year: null,
    searchScope: research ? "research" : "dataset", searchDataset: research ? null : project.dataset_version_id,
  });
  return <section className="analysis-surface scope-review">
    <div className="section-head">
      <h2>{project.research_id ? "本研究的范围与目标" : "项目研究范围"}</h2>
      <span className="status-chip">{active ? `范围 V${project.scope.number} · ${project.scope.status === "all" ? "已确认全库" : "已确认选集"}` : "待确定"}</span>
    </div>
    {active ? <>
      <p className="scope-review-note">已固定 {active.toLocaleString("zh-CN")} 件申请。后续分析沿用这份清单，历史报告保留生成时的范围。</p>
      <dl className="proposal-details">
        {scope.industry && <><dt>研究主题</dt><dd>{scope.industry}</dd></>}
        {scope.goal && <><dt>研究目标</dt><dd>{scope.goal}</dd></>}
        <dt>检索数据库</dt><dd>{method?.dataset_name || project.dataset_version_id}{method?.dataset_count && " · " + method.dataset_count.toLocaleString("zh-CN") + " 件"}</dd>
        {method?.strategy && <><dt>检索策略</dt><dd>{method.strategy}</dd></>}
        {method?.candidate_count != null && <><dt>本次候选</dt><dd>{method.candidate_count.toLocaleString("zh-CN")} 件</dd></>}
      </dl>
      <div className="actions">
        <button className="btn primary" onClick={() => browse(true)}>查看已确认清单</button>
        <button className="btn secondary" onClick={() => bring("请补充检索")}>补充检索</button>
        <button className="btn secondary" onClick={() => bring("请改做")}>更换研究主题</button>
      </div>
      <p className="small muted">在对话中补充要求，核对清单后再追加或替换。更换主题也可以新建独立研究。</p>
    </> : <>
      <p className="scope-review-note">填写研究需求后先预览候选申请，确认采用后才会开始统计。仅保存草稿不会改变研究范围。</p>
      {stale && <p className="notice">服务器范围已有新版本。当前输入已保留。<button className="text-button" onClick={() => { setValues(project.scope?.content || {}); setBaseVersion(project.scope_version_id); setError(undefined); setSaved(false); }}>载入最新范围并重新编辑</button></p>}
      <div className="form-grid">{[["industry", "研究主题"], ["goal", "研究目标"], ["need", "应用需求"], ["focus", "关注对象 / 排除条件"], ["source_region", "原始检索地区说明"], ["coverage", "覆盖说明"], ["q", "关键词"], ["applicant", "申请人"], ["ipc", "IPC 分类号"], ["start", "起始申请年"], ["end", "截止申请年"]].map(([key, label]) =>
        <label key={key} className="form-field">{label}<input type={key === "start" || key === "end" ? "number" : "text"} value={values[key] ?? ""} disabled={busy}
          onChange={e => { setSaved(false); setValues({ ...values, [key]: e.target.value }); }} /></label>)}</div>
      <p className="small muted">原始检索地区只记录数据来源，不自动限定公开机构或申请人国家。</p>
      {saved && <p role="status">检索草稿已保存，研究范围待确定。</p>}
      <div className="actions">
        <button className="btn primary" disabled={busy || stale || !project.dataset_version_id} onClick={() => save(true)}>检索并预览候选</button>
        <button className="btn secondary" disabled={busy || stale} onClick={() => save(false)}>保存草稿</button>
      </div>
    </>}
    <ErrorNotice error={error} />
    <div className="actions">
      <button className="text-button" onClick={() => browse(false)}>手动检索专利 →</button>
      <button className="text-button" onClick={() => navigate({ tab: "data" })}>数据与证据 →</button>
    </div>
  </section>;
}
function Data({ project, navigate }: { project: Json; navigate: Navigate }) {
  const {data:indexes,error:indexError} = useApi<Page>("/api/exploration/versions");
  const [confirm,setConfirm] = useState(false);
  const [view,setView] = useState(project.dataset_version_id ? "filter" : "versions");
  const { data: datasets } = useApi<Page>("/api/datasets?limit=200", datasetInterval); const { data: materials } = useApi<Page>(`/api/projects/${project.id}/materials?limit=200`, materialInterval);
  const [selection, setSelection] = useState(project.dataset_version_id || ""); const [error, setError] = useState<unknown>(); const [run, setRun] = useState<string>(); const [merge, setMerge] = useState(false); const fileInput = useRef<HTMLInputElement>(null); const track = useStore(s => s.track);
  const versions = (datasets?.items || []).flatMap(dataset => (dataset.versions || []).map((version: Json) => ({ ...version, dataset_id: dataset.id, dataset_name: dataset.name })));
  const selected = versions.find(version => version.id === selection); const { data: quality } = useApi<Json>(selected ? `/api/datasets/${selected.dataset_id}/quality?dataset_version_id=${selected.id}` : null, qualityInterval);
  const source = indexes?.items.find(v=>v.id===selection);
  const active = versions.find(v=>v.id===project.dataset_version_id);
  const info = quality?.quality||selected?.quality;
  const total = source?.total??info?.application_count;
  const pct = (n:number) => total&&n!=null?Math.round(1000*n/total)/10:null;
  const meters = [["摘要原文",info?.abstract_count],["有效向量",source?.indexed]];
  const scope = project.scope?.content || {};
  const activeCount = project.scope?.application_count;
  const requiresNewScope = !!activeCount && project.dataset_version_id !== selection;
  const scopeLabels: Record<string, string> = {
    goal: "研究目标", industry: "研究领域", need: "研究需求", focus: "关注重点", source_region: "来源地区", coverage: "覆盖说明",
    fixed_selection: "固定集合", q: "关键词", applicant: "申请人", ipc: "IPC 分类", start: "起始申请年", end: "截止申请年",
    application_start: "申请开始日期", application_end: "申请结束日期",
  };
  const filters = Object.entries(scopeLabels).filter(([key]) => (key !== "fixed_selection" || activeCount) && scope[key] != null && scope[key] !== "").map(([key, label]) => [
    label, key === "fixed_selection" ? `${activeCount.toLocaleString("zh-CN")} 件申请，按已确认的清单分析。` : scope[key],
  ]);
  const upload = async (file?: File) => { if (!file) return; try { setError(undefined); const body = new FormData(); body.append("file", file); body.append("name", file.name.replace(/\.xlsx$/i, "").trim().slice(0, 300) || "专利数据"); body.append("project_id", project.id); if (project.research_id) body.append("research_id", project.research_id); if (merge && project.dataset_version_id) body.append("base_dataset_version_id", project.dataset_version_id); const result = await post("/api/datasets/imports", body); if (result.run_id) { setRun(result.run_id); track(project.id, result.run_id); } if (result.dataset_version_id) setSelection(result.dataset_version_id); await refresh(); } catch (e) { setError(e); } finally { if (fileInput.current) fileInput.current.value = ""; } };
  const bind = async () => { try { await put(`/api/projects/${project.id}/datasets`, { expected_revision: project.revision, dataset_version_ids: [selection], ...(project.research_id ? { research_id: project.research_id } : {}) }); await refresh(); setConfirm(false); setError(undefined); } catch (e) { setError(e); } };
  const [material, setMaterial] = useState<Json>();
  return <>
    <div className="pc-head"><div><h1>数据与范围</h1><p>核对研究所用的数据版本、字段覆盖与筛选条件。</p></div>
      <button className="btn primary" disabled={!active} onClick={()=>navigate({tab:"search",set:null,classId:null,searchScope:activeCount?"research":"dataset",searchDataset:activeCount?null:project.dataset_version_id})}>{activeCount?"检索研究范围":"检索专利库"} →</button>
    </div>
    <div className="pc-context"><strong>检索数据库　{active?.dataset_name||"尚未选择数据"}{active?.quality?.application_count && " · "+active.quality.application_count.toLocaleString("zh-CN")+" 件"}</strong>
      {active&&<span>研究范围 · {activeCount?activeCount.toLocaleString("zh-CN")+" 件":"待确定"}</span>}
      <button className="pc-link" onClick={()=>navigate({tab:"scope"})}>编辑研究范围 →</button></div>
    <div className="pc-tabs wb-kinds">{[["filter","研究范围"],["versions","专利数据"],["material","项目资料"]].map(([key,title])=>
      <button key={key} aria-pressed={view===key} onClick={()=>setView(key)}>{title}</button>)}</div>
    {view==="versions"&&<>
      <div className="wb-datasets">
        <section className="pc-box wb-picks"><h2>数据版本 · {versions.length}</h2>
          {!versions.length&&<p>可在下方导入 Excel 专利数据。</p>}
          {versions.map(v=><button key={v.id} aria-pressed={selection===v.id} onClick={()=>setSelection(v.id)}>
            <small>{v.id===project.dataset_version_id?"当前采用":v.status==="ready"?"可预览":v.status}　{v.id.slice(0,8)}</small>
            <b>{v.dataset_name}</b>
            <small>{v.quality?.application_count?.toLocaleString()??"—"} 件 · {v.created_at?.slice(0,10)}</small>
          </button>)}</section>
        <section className="pc-box wb-info">{selected?<><div className="pc-between"><span className="pc-chip">{selection===project.dataset_version_id?"当前采用":"仅预览"}</span>
          {quality?.source_file_id&&<a className="pc-link" href={`/api/files/${quality.source_file_id}`}>下载原始文件 ↓</a>}</div>
          <h2>{selected.dataset_name}</h2>
          <p>版本 {selection.slice(0,8)}　{source&&"申请年 "+source.start.slice(0,4)+"–"+source.end.slice(0,4)}</p>
          <div className="wb-totals"><div><b>{total?.toLocaleString()??"—"}</b>件申请</div>
            <div><b>{info?.publication_count?.toLocaleString()??"—"}</b>条公开记录</div>
            <div><b>{info?.source_row_count?.toLocaleString()??"—"}</b>行源数据</div></div>
          <h3>数据覆盖</h3>
          <ErrorNotice error={indexError}/>
          {meters.map(([label,n])=><div className="wb-meter" key={label}><span>{label}</span>
            <progress aria-label={label} value={pct(n)??undefined} max={100}/><b>{pct(n)===null?(!indexes&&!indexError?"核对中…":"暂无数据"):n.toLocaleString()+" · "+pct(n)+"%"}</b></div>)}
          {source?.source&&<p>{source.source}</p>}{source?.license&&<p>{source.license}</p>}
          {quality&&<details><summary>质量检查与来源信息</summary><Readable value={quality.quality}/><Readable value={quality.source_metadata}/></details>}
          {selection!==project.dataset_version_id&&<button className="btn primary" disabled={selected.status!=="ready"} onClick={()=>setConfirm(true)}>采用此版本</button>}
        </>:<p>选择左侧版本查看质量与覆盖情况，预览不会改变研究范围。</p>}</section>
      </div>
      <section className="pc-box wb-import"><h2>导入专利</h2><div className="import-panel"><label className="radio-choice"><input type="checkbox" checked={merge} disabled={!project.dataset_version_id} onChange={e => setMerge(e.target.checked)} />在当前数据版本上补充合并</label><button className="btn secondary" onClick={() => fileInput.current?.click()}>{merge ? "导入补充 Excel" : "导入 Excel"}</button><input ref={fileInput} type="file" accept=".xlsx" hidden onChange={e => upload(e.target.files?.[0])} /></div><p className="small muted">保留原文件和行级来源；存在字段冲突时先确认差异，检查完成后再采用新版本。</p>{run && <TaskCard id={run} project={project} onResult={result => { if (result.dataset_version_id) setSelection(result.dataset_version_id); }} />}{(project.active_runs || []).filter((item: Json) => item.kind === "import" && item.id !== run).map((item: Json) => <TaskCard key={item.id} id={item.id} project={project} />)}<ErrorNotice error={error}/></section>
    </>}
    {view==="filter"&&<section className="pc-box"><div className="pc-between"><h2>当前研究范围</h2><span>{activeCount?"已确认":"待确定"}</span></div>
      {filters.length?<Readable value={Object.fromEntries(filters)}/>:<p>{active ? "当前数据库仅用于检索，确认实际申请清单后再开展研究。" : "请先选择专利数据。"}</p>}
      <button className="btn secondary" onClick={()=>navigate({tab:"scope"})}>修改范围与目标</button></section>}
    {view==="material"&&<section className="pc-box"><div className="section-head"><div><h2>项目资料</h2><p className="small muted">Word 正文与表格用于需求理解和证据检索，单独保存，不计入专利申请数。</p></div><button className="btn secondary" onClick={() => navigate({ view: "chat" })}>在对话中添加</button></div>{materials?.items.length ? <ul className="plain-list">{materials.items.map(item => <li key={item.id}><button className="text-button" onClick={async () => setMaterial(await api(`/api/materials/${item.id}`))}>▤ {item.file_name || item.name || "Word 资料"}</button><span className="small muted">{item.status === "ready" ? "可引用正文" : item.status} · V{item.version}</span></li>)}</ul> : <Empty title="尚未上传项目资料" />}</section>}
    {confirm&&<Modal title="确认采用数据版本" close={()=>setConfirm(false)}><div className="pc-confirm">
      <b>{selected?.dataset_name} · {total} 件</b>
      {requiresNewScope?<><p>当前研究已有固定专利集合。请先进入所选数据库检索，确认所选专利作为新的研究范围。</p><button className="btn primary" onClick={()=>{setConfirm(false);navigate({tab:"search",set:null,classId:null,searchScope:"dataset",searchDataset:selection});}}>前往所选数据库检索</button></>
        :<><p>该版本将用于检索，确认申请清单后才会开始研究。原会话、报告与证据保留原版本。</p><ErrorNotice error={error}/><button className="btn primary" onClick={bind}>确认采用</button></>}</div></Modal>}
    {material && <Modal title={material.file_name || "项目资料"} close={() => setMaterial(undefined)} wide><a className="text-button" href={material.download_url || `/api/files/${material.file_id}`}>下载原文件</a>{(material.blocks || []).map((block: Json) => <section key={block.id} className="material-block"><span className="label">{describe(block.location)}</span><p className="whitespace">{block.text}</p></section>)}</Modal>}
  </>;
}
