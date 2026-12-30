"use client";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import dynamic from "next/dynamic";
import { api, Json, Page, post, put, refresh, useApi, useReportVersion } from "@/lib/api";
import { useStore } from "@/lib/store";
import { researchLabel, revisionLabel } from "@/lib/research";
import { Empty, ErrorNotice, Modal, TaskCard } from "./shared";
import type { Navigate } from "./workspace";
import { ChevronDown, Download, Ellipsis, Maximize2, MessagesSquare, Minimize2 } from "lucide-react";

const ReportEditor = dynamic(() => import("./report-editor"), { loading: () => <p className="notice" role="status">正在准备全文编辑器…</p>, ssr: false });

const ReportComparison = dynamic(() => import("./report-comparison"), { loading: () => <p className="notice" role="status">正在准备版本对比…</p>, ssr: false });

export default function Report({ project, navigate, ask }: { project: Json; navigate: Navigate; ask?: (conversationId: string) => void }) {
  const params = useSearchParams(); const reportId = project.report_id;
  const { data: linkedVersion } = useReportVersion(reportId, params.get("version"));
  const researchId = linkedVersion?.research_id || params.get("research") || project.current_research_id;
  const { data: research, error: researchError, mutate: retryResearch } = useApi(researchId ? `/api/research-versions/${researchId}` : null);
  const [editingVersionId, setEditingVersionId] = useState<string>();
  const [moreOpen, setMoreOpen] = useState(false);
  const [editorTools, setEditorTools] = useState<HTMLDivElement | null>(null);
  const collapsed = useStore(s => s.collapsed);
  const collapse = useStore(s => s.collapse);
  const { data: researches, error: researchesError } = useApi<Page>(reportId ? `/api/reports/${reportId}/research-versions` : null);
  const [researchPages, setResearchPages] = useState<Page[]>([]); const [researchBusy, setResearchBusy] = useState(false);
  const researchDirectory = useRef(researches); researchDirectory.current = researches;
  useEffect(() => { setResearchPages([]); }, [researches]);
  const researchItems = Array.from(new Map([...(researches?.items || []), ...researchPages.flatMap(page => page.items), ...(research ? [research] : [])].map(item => [item.id, item])).values());
  const researchCursor = (researchPages.at(-1) || researches)?.next_cursor;
  const selectedVersion = params.get("version") || editingVersionId || research?.current_revision_id || research?.current_version_id || (!researchId ? project.current_report_version_id : undefined);
  const directoryPath = reportId && researchId ? `/api/reports/${reportId}/versions?summary=true&limit=50&research_id=${researchId}` : null;
  const { data: versions, error: versionsError } = useApi<Page>(directoryPath);
  const [versionPages, setVersionPages] = useState<Page[]>([]); const [directoryBusy, setDirectoryBusy] = useState(false);
  const directoryRef = useRef(versions); directoryRef.current = versions;
  useEffect(() => { setVersionPages([]); }, [directoryPath, versions]);
  const { data: version, error: versionError, mutate: retryVersion } = useReportVersion(reportId, selectedVersion);
  const compareSelection = params.get("diff"); const compareId = compareSelection === "parent" ? version?.parent_id : compareSelection;
  const { data: comparison, error: comparisonError } = useReportVersion(reportId, compareId);
  const versionItems = Array.from(new Map([...(versions?.items || []), ...versionPages.flatMap(page => page.items), ...[version, comparison].filter((item): item is Json => !!item && item.research_id === researchId)].map(item => [item.id, item])).values()).sort((a, b) => b.created_at.localeCompare(a.created_at));
  const nextVersionCursor = (versionPages.at(-1) || versions)?.next_cursor;
  const { data: analysis } = useApi(`/api/projects/${project.id}/analysis?view=overview${researchId ? `&research_id=${researchId}` : ""}${version?.analysis_id ? `&analysis_id=${version.analysis_id}` : ""}`);
  const [error, setError] = useState<unknown>(); const [run, setRun] = useState<string>(); const [busy, setBusy] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false); const [restoreTarget, setRestoreTarget] = useState<Json>(); const [adopting, setAdopting] = useState(false);
  const [transfer, setTransfer] = useState<{ conversationId: string; reference: Json; content?: string }>();
  const moreVersions = async () => {
    if (!directoryPath || !nextVersionCursor || directoryBusy) return;
    const directory = versions; setDirectoryBusy(true); setError(undefined);
    try { const page = await api<Page>(`${directoryPath}&cursor=${encodeURIComponent(nextVersionCursor)}`); if (directoryRef.current === directory) setVersionPages(pages => [...pages, page]); }
    catch (e) { setError(e); } finally { setDirectoryBusy(false); }
  };
  const moreResearches = async () => { if (!researchCursor || researchBusy) return; const directory = researches; setResearchBusy(true); try { const page = await api<Page>(`/api/reports/${reportId}/research-versions?cursor=${encodeURIComponent(researchCursor)}`); if (researchDirectory.current === directory) setResearchPages(pages => [...pages, page]); } catch (e) { setError(e); } finally { setResearchBusy(false); } };
  const [editorDirty, setEditorDirty] = useState(false);
  const track = useStore(s => s.track); const setDraft = useStore(s => s.draft);
  const currentId = research?.current_revision_id || research?.current_version_id || versions?.current_version_id || (!researchId ? project.current_report_version_id : undefined); const isCurrent = !!version && version.id === currentId;
  const contextProject = { ...project, ...research?.context, research_id: researchId, research_number: research?.number, current_report_version_id: currentId };
  useEffect(() => { setEditingVersionId(undefined); setEditorDirty(false); }, [researchId, params.get("version")]);
  useEffect(() => {
    const anchor = params.get("anchor");
    if (!anchor || !version) return;
    const timer = window.setTimeout(() => {
      const target = document.getElementById(`report-${anchor}`);
      const cover = target?.matches(".report-document-title") && document.querySelector(".reader-cover");
      (cover || target)?.scrollIntoView({ block: "center", behavior: "smooth" });
    }, 500);
    return () => window.clearTimeout(timer);
  }, [params, version]);
  const adopt = async () => { if (!researchId) return; setBusy(true); try { await put(`/api/research-versions/${researchId}/adopt`, { expected_current_version_id: project.current_report_version_id }); setAdopting(false); await refresh(); setError(undefined); } catch (e) { setError(e); } finally { setBusy(false); } };
  const restore = async () => { if (!restoreTarget || !researchId) return; setBusy(true); try { const task = await post(`/api/research-versions/${researchId}/restore`, { revision_id: restoreTarget.id, expected_current_version_id: currentId, expected_adopted_version_id: project.current_report_version_id }); setRun(task.run_id); track(project.id, task.run_id); setRestoreTarget(undefined); setHistoryOpen(false); await refresh(); } catch (e) { setError(e); } finally { setBusy(false); } };
  const newResearch = async () => { if (!reportId || busy) return; setBusy(true); try { const result = await post(`/api/reports/${reportId}/research-versions`, { base_revision_id: version?.id || project.current_report_version_id }); await refresh(); navigate({ view: "chat", conversation: result.conversation_id, research: result.research_id, version: null, diff: null, anchor: null, message: null }); } catch (e) { setError(e); } finally { setBusy(false); } };
  const showConversation = (conversationId: string) => {
    if (ask) ask(conversationId);
    else navigate({ view: "chat", research: researchId, conversation: conversationId, version: null, diff: null, anchor: null, message: null });
  };
  const openMain = async () => { if (!researchId) return; try { const conversationId = research?.main_conversation_id || version?.main_conversation_id || (await post(`/api/research-versions/${researchId}/conversation`)).conversation_id; showConversation(conversationId); } catch (e) { setError(e); } };
  const generate = async (ai: boolean) => {
    setBusy(true);
    try {
      if (ai) {
        const result = await post(`/api/projects/${project.id}/conversations`, { initial_message: {
          content: !project.scope?.application_count ? "请生成专利导航报告。" : "请基于当前数据和分析生成完整导航报告，按研究目标自由组织标题和大纲，分节撰写并保存完整报告。需要时检索联网资料并引用原文，数据图和路线结构图由程序绘制。", action: "generate_report", semantic_mode: "off" } });
        track(project.id, result.run_id); navigate({ view: "chat", conversation: result.conversation_id, research: null, version: null });
      } else {
        const task = await post(`/api/projects/${project.id}/runs`, { action: "generate_report", report_mode: "statistical", semantic_mode: "off", ...(project.current_analysis_id ? { analysis_id: project.current_analysis_id } : {}) });
        setRun(task.run_id); track(project.id, task.run_id); await refresh();
      }
    } catch (failure) { setError(failure); } finally { setBusy(false); }
  };
  const [exporting, setExporting] = useState(false);
  const exportWord = async () => {
    if (!version || exporting || editorDirty) return;
    setExporting(true); setError(undefined);
    try { const task = await post(`/api/reports/${reportId}/exports`, { report_version_id: version.id, format: "docx" }); setRun(task.run_id); track(project.id, task.run_id); }
    catch (e) { setError(e); } finally { setExporting(false); }
  };
  const enterMain = async (selected: { ids: string[]; text: string }, content?: string) => {
    if (!version || !researchId) return;
    if (editorDirty) { setError(new Error("请先保存正文修改，再引用到主对话。")); return; }
    try {
      const conversationId = version.main_conversation_id || research?.main_conversation_id || (await post(`/api/research-versions/${researchId}/conversation`)).conversation_id;
      const reference = { report_version_id: version.id, ...(selected.ids.length === 1 ? { block_id: selected.ids[0] } : { block_ids: selected.ids }), text: selected.text };
      const pending = { conversationId, reference, content };
      if (useStore.getState().drafts[`${project.id}:${conversationId}`]?.reference) setTransfer(pending); else applyTransfer(pending);
    } catch (e) { setError(e); }
  };
  const applyTransfer = (pending: { conversationId: string; reference: Json; content?: string }) => {
    const key = `${project.id}:${pending.conversationId}`; const existing = useStore.getState().drafts[key];
    setDraft(key, { reference: pending.reference as { report_version_id: string; text: string }, ...(pending.content ? { content: [existing?.content, pending.content].filter(Boolean).join("\n\n") } : {}) });
    setTransfer(undefined); showConversation(pending.conversationId);
  };
  const completed = (result: Json) => { if (result.report_version_id && !result.file_id) { setEditingVersionId(undefined); setEditorDirty(false); setRun(undefined); navigate({ research: result.research_id || researchId || null, version: null, diff: null, anchor: null }); refresh(); } };
  return <section className="page wide report-workspace" aria-label="导航报告">
    {version ? <div className="reader-heading">
      <button className="text-button reader-focus" onClick={collapse} title={collapsed ? "退出专注阅读" : "专注阅读"} aria-label="专注阅读" aria-pressed={collapsed}>
        {collapsed ? <Minimize2 size={17} /> : <Maximize2 size={17} />}
      </button>
      <button className="text-button reader-version" title="修改记录" aria-label={`第 ${version.number} 版，查看修改记录`} disabled={!currentId} onClick={() => setHistoryOpen(true)}>第 {version.number} 版<ChevronDown size={14} /></button>
      <button className="text-button reader-origin" disabled={!researchId} onClick={openMain} aria-label="来源对话" title="来源对话"><MessagesSquare size={17} /><span>来源对话</span></button>
      {compareSelection ? <button className="text-button" onClick={() => navigate({ diff: null })}>关闭比较</button> : <button className="text-button" aria-label="更多报告操作" title="研究版本、跨研究比较及其他操作" aria-expanded={moreOpen} aria-controls="report-options" onClick={() => setMoreOpen(!moreOpen)}><Ellipsis size={18} /></button>}
      <div className="reader-tools" ref={setEditorTools} />
      <button className="btn primary" disabled={editorDirty || busy || exporting} title={editorDirty ? "请先保存修改后导出" : undefined} onClick={exportWord}>
        <Download size={16} />{exporting ? "正在提交导出…" : "导出 Word"}
      </button>
    </div> : <div className="section-head report-page-head"><div><span className="label">{research?.number ? `研究 V${research.number}${researchId === project.current_research_id ? " · 当前采用" : ""}` : research?.status === "draft" ? "新研究 · 尚未生成报告" : "项目报告"}</span><h1>导航报告</h1></div><div className="actions">{reportId ? <><button className="btn secondary" disabled={busy || !researchId} onClick={openMain}>来源对话 →</button><button className="btn primary" disabled={busy} onClick={newResearch}>开启新一轮研究</button></> : <><button className="btn secondary" disabled={busy || !project.dataset_version_id} onClick={() => generate(false)}>生成统计简报</button><button className="btn primary" disabled={busy || !project.dataset_version_id} onClick={() => generate(true)}>生成 AI 导航报告</button></>}</div></div>}
    {version?.selection_id && <div className="pc-report-link">本次修订引用了固定的专利集合 <button type="button" onClick={() => navigate({view: "workbench", tab: "search", research: version.research_id, set: version.selection_id, classId: null, pg: null, within: null, group: null, year: null, version: null, diff: null})}>查看原始申请 →</button></div>}
    <ErrorNotice error={error || versionsError || versionError || researchError || researchesError} />
    {run && <TaskCard key={run} id={run} project={contextProject} navigate={navigate} onResult={completed} />}
    {reportId && <div id="report-options" hidden={!!version && !moreOpen}><div className="report-version-toolbar"><label>研究版本 <select value={researchId || ""} onChange={e => navigate({ research: e.target.value, version: null, diff: null, anchor: null, message: null })}>{researchItems.map(item => <option value={item.id} key={item.id}>{item.number ? `V${item.number}` : "新研究 · 未完成"}{item.title ? ` · ${item.title}` : ""}{item.id === project.current_research_id ? " · 当前采用" : ""}</option>)}</select></label>{!version && currentId && <button className="text-button" onClick={() => setHistoryOpen(true)}>修改记录</button>}{research?.status === "published" && researchId !== project.current_research_id && <button className="text-button" onClick={() => setAdopting(true)}>采用 V{research.number}</button>}{version && <><label>跨研究比较 <select value={comparison?.research_id !== researchId ? comparison?.research_id || "" : ""} onChange={e => { const item = researchItems.find(item => item.id === e.target.value); navigate({ diff: item?.current_revision_id || item?.current_version_id || null }); }}><option value="">选择另一研究版本</option>{researchItems.filter(item => item.status === "published" && item.id !== researchId).map(item => <option key={item.id} value={item.id}>V{item.number}{item.title ? ` · ${item.title}` : ""}{item.id === project.current_research_id ? " · 当前采用" : ""}</option>)}</select></label><button className="text-button" disabled={busy} onClick={newResearch}>开启新一轮研究</button></>}{researchCursor && <button className="text-button" disabled={researchBusy} onClick={moreResearches}>{researchBusy ? "正在读取…" : "更早研究版本"}</button>}</div>
      {version && <p className="small muted report-meta">{revisionLabel(version)} · {version.summary}{version.source_conversation_id && <button className="text-button" onClick={() => navigate({ view: "chat", conversation: version.source_conversation_id, research: researchId || null, message: version.source_message_id || null, version: null, diff: null, anchor: null })}>{version.source_message_id ? "来源消息 →" : "来源对话 →"}</button>}</p>}
    </div>}
    {!reportId ? <Empty title="项目尚无导航报告"><p>完成数据绑定并确认范围后，可生成导航报告，日常调整将保存在同一研究版本的修改记录中。</p></Empty> : research?.status === "draft" && !selectedVersion ? <Empty title="新研究尚未生成报告"><p>在研究主对话中完善目标与范围，成功生成报告后才会获得新的 V 编号。已有报告继续保留。</p><button className="btn primary" onClick={openMain}>继续新研究 →</button></Empty> : !version ? (versionError || researchError ? <Empty title="无法读取报告">
      <button className="btn secondary" onClick={() => { if (researchError) void retryResearch(); if (versionError) void retryVersion(); }}>重试读取</button>
      { (params.get("research") || params.get("version")) && <button className="text-button" onClick={() => navigate({ research: null, version: null, diff: null, anchor: null, conversation: null })}>查看当前采用的报告</button>}
    </Empty> : <p className="notice" role="status">正在读取报告…</p>) : <>
      {!isCurrent && <p className="notice">{editingVersionId && editorDirty ? "本研究已有新内容，你尚未保存的输入已保留。回到最新内容将放弃这些输入。" : "正在查看一条历史修改记录。"}<button className="text-button" onClick={() => { setEditingVersionId(undefined); navigate({ version: null, diff: null, anchor: null }); }}>回到 {researchLabel(version)} 最新内容</button><button className="text-button" onClick={() => setRestoreTarget(version)}>恢复此内容</button></p>}
      {isCurrent && researchId !== project.current_research_id && <p className="notice">正在查看 {researchLabel(version)}。在此修改仅更新该研究，不会替换当前采用的报告。</p>}
      {compareSelection && (comparisonError ? <ErrorNotice error={comparisonError} /> : comparison ? <ReportComparison key={`${comparison.id}:${version.id}`} current={version} previous={comparison} projectId={project.id} navigate={navigate} /> : compareId ? <p className="notice" role="status">正在读取比较版本…</p> : <p className="notice">此版本为首版，没有父版本可比较。</p>)}
      <ReportEditor key={version.id} project={contextProject} version={version} currentId={currentId}
        tools={editorTools} onHistory={() => setHistoryOpen(true)}
        editable={isCurrent || editingVersionId === version.id} chartIds={analysis?.data?.chart_ids || []}
        onDirty={dirty => { setEditorDirty(dirty); if (dirty) setEditingVersionId(version.id); }} onSaved={completed} onReference={enterMain} />
    </>}
    {historyOpen && <Modal title={`${research?.number ? `V${research.number}` : "研究"} · 修改记录`} close={() => setHistoryOpen(false)} wide><p className="small muted">日常修改保存在同一研究版本中。恢复会新增一条记录，并将所属研究设为当前采用。</p><div className="report-history-list">{versionItems.map(item => <article className="report-history-item" key={item.id}><div><strong>{item.number && `第 ${item.number} 版 · `}{new Date(item.created_at).toLocaleString("zh-CN")}{item.id === currentId ? " · 最新内容" : ""}</strong><p>{item.summary || "报告内容已保存"}</p><span className="small muted">{(item.change_kind === "restore" || item.restored_from_id) ? "恢复记录" : !item.parent_id ? "首次生成报告" : item.change_count !== undefined ? `改动 ${item.change_count} 处` : "修改记录"}{!item.source_conversation_id ? " · 报告页面保存" : ""}</span></div><div className="actions"><button className="text-button" onClick={() => { setHistoryOpen(false); navigate({ version: item.id, diff: null, anchor: null, message: null }); }}>查看内容</button>{item.parent_id && <button className="text-button" onClick={() => { setHistoryOpen(false); navigate({ version: item.id, diff: item.parent_id, anchor: null, message: null }); }}>查看改动</button>}{item.id !== currentId && <><button className="text-button" onClick={() => { setHistoryOpen(false); navigate({ version: currentId, diff: item.id, anchor: null, message: null }); }}>与最新比较</button><button className="text-button" disabled={busy} onClick={() => { setHistoryOpen(false); setRestoreTarget(item); }}>恢复此内容</button></>}{item.source_conversation_id && <button className="text-button" onClick={() => { setHistoryOpen(false); navigate({ view: "chat", conversation: item.source_conversation_id, research: researchId || null, message: item.source_message_id || null, version: null, diff: null, anchor: null }); }}>{item.source_message_id ? "来源消息 →" : "来源对话 →"}</button>}</div></article>)}</div>{nextVersionCursor && <button className="text-button" disabled={directoryBusy} onClick={moreVersions}>{directoryBusy ? "正在读取…" : "加载更早记录"}</button>}<ErrorNotice error={versionsError} /></Modal>}
    {restoreTarget && <Modal title="确认恢复报告内容" close={() => setRestoreTarget(undefined)}><p>将 {researchLabel(restoreTarget)} 恢复为 {new Date(restoreTarget.created_at).toLocaleString("zh-CN")} 的内容。</p><p className="small muted">恢复会在所属研究新增一条修改记录，并采用该报告。项目研究范围保持不变，其它研究版本及现有记录继续保留。</p><div className="actions"><button className="btn primary" disabled={busy} onClick={restore}>确认恢复并采用</button><button className="btn secondary" onClick={() => setRestoreTarget(undefined)}>取消</button></div><ErrorNotice error={error} /></Modal>}
    {adopting && <Modal title={`采用 V${research?.number}`} close={() => setAdopting(false)}><p>将 V{research?.number} 的最新报告设为当前采用，项目研究范围保持不变。原有研究及修改记录继续保留。</p><div className="actions"><button className="btn primary" disabled={busy} onClick={adopt}>确认采用</button><button className="btn secondary" onClick={() => setAdopting(false)}>取消</button></div><ErrorNotice error={error} /></Modal>}
    {transfer && <Modal title="主对话中已有报告引用" close={() => setTransfer(undefined)}><p>主对话的未发送草稿中已有一处报告引用。替换引用会保留原有文字和附件{transfer.content ? "，并追加这次修改要求" : ""}。</p><div className="actions"><button className="btn primary" onClick={() => applyTransfer(transfer)}>替换引用并继续</button><button className="btn secondary" onClick={() => setTransfer(undefined)}>取消</button></div></Modal>}

  </section>;
}
