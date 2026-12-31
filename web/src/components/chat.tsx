"use client";
import { patentCitation } from "@/lib/patent-citation";
import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ArrowUp, Bot, ChevronDown, ChevronRight, Database, Drone, Folder, Plus, SlidersHorizontal, Sprout, Sun, Utensils } from "lucide-react";
import { CompassMark, ProjectArt, Wave } from "./project-art";
import { api, ApiError, Json, Page, post, refresh, statusLabel, useApi } from "@/lib/api";
import { researchLabel } from "@/lib/research";
import { useChatViewport } from "@/lib/chat-viewport";
import { DraftAttachment, useStore } from "@/lib/store";
import { historicalEvidence, patentReferenceBody, type PatentReference } from "@/lib/patent-evidence";
import { AnalysisLink, AssistantMark, ErrorNotice, Modal, TaskCard } from "./shared";
import MessageMarkdown from "./message-markdown";
import { AnswerActions, EditAnswerDialog, type AnswerEdit, type AnswerVersions } from "./chat-answer-actions";
import type { ConversationNotice } from "./conversation-notifications";
import PatentEvidenceDialog from "./patent-evidence-dialog";
import type { Navigate } from "./workspace";

type Attachment = DraftAttachment;
const EMPTY_ATTACHMENTS: Attachment[] = [];
// Keep reading positions in this tab only. A link to a specific message takes priority.
const readingPositions = new Map<string, number>();
const examples = [
  [Drone, "谁在研发无人机飞控？", "无人机领域有哪些主要申请人？他们在飞行控制和起降保障上分别解决了什么问题？请结合申请趋势和代表专利，生成完整专利导航报告并导出 Word。"],
  [Utensils, "洗碗机怎么洗得更净？", "帮我研究洗碗机整机与专用部件，比较不同的喷淋和烘干设计。怎样减少餐具的清洗死角和烘干后的残留水分？请结合代表专利生成完整专利导航报告并导出 Word。"],
  [Sun, "光伏板如何快速拆装？", "帮我研究光伏组件，比较几种支架和连接件的设计。屋顶光伏板要装得牢，检修时又方便拆换，有哪些专利方案值得参考？请结合代表专利生成完整专利导航报告并导出 Word。"],
  [Sprout, "农田该浇多少水？", "帮我研究灌溉技术，比较不同的节水方案。农田里怎样判断什么时候该浇水、一次浇多少？请结合代表专利和实际适用条件，生成完整专利导航报告并导出 Word。"],
  [Bot, "机械臂怎样定位更准？", "帮我研究机械臂，比较关节结构和运动控制方面的专利。机械臂反复取放零件时，哪些设计有助于减少定位误差？请给出值得验证的方案，生成完整专利导航报告并导出 Word。"],
] as const;

function projectStatus(project: Json) {
  const count = project.scope?.application_count;
  if (count) return `研究范围 · ${count.toLocaleString("zh-CN")} 件`;
  if (project.scope) return "研究范围 · 待确定";
  if (project.current_report_version_id) return "已有报告";
  if (project.current_analysis_id) return "已有分析";
  return project.dataset_version_id ? "已选数据" : "待选数据";
}

export default function Chat({ project, projects, companion = false, onLibrary, conversationId, conversation, notices, markNoticesRead, navigate }: {
  projects?: Json[]; companion?: boolean; onLibrary?: () => void;
  project?: Json; conversationId: string | null; conversation?: Json; notices: ConversationNotice[];
  markNoticesRead: (ids: string[]) => void; navigate: Navigate;
}) {
  const params = useSearchParams(); const targetMessage = companion ? null : params.get("message"); const located = useRef<string | undefined>(undefined);
  const key = `${project?.id || "welcome"}:${conversationId || "draft"}`;
  const home = !project && !conversationId;
  const [setup, setSetup] = useState<"data" | "word">();
  const draft = useStore(s => s.drafts[key]); const setDraft = useStore(s => s.draft); const track = useStore(s => s.track);
  const suggestedName = Array.from((draft?.content || "").trim().split(/[。！？!?\n]/, 1)[0]).slice(0, 32).join("") || "新研究";
  const attachments = draft?.attachments || EMPTY_ATTACHMENTS;
  const patents = draft?.patents || [];
  const [patentEvidence, setPatentEvidence] = useState<PatentReference>();
  const setAttachments = (update: Attachment[] | ((current: Attachment[]) => Attachment[])) => { const current = useStore.getState().drafts[key]?.attachments || EMPTY_ATTACHMENTS; const next = typeof update === "function" ? update(current) : update; const changed = current.map(item => item.materialId || item.localId).join() !== next.map(item => item.materialId || item.localId).join(); setDraft(key, { attachments: next, ...(changed ? { submissionKey: undefined } : {}) }); };
  const fileCache = useRef<Map<string, File>>(new Map());
  const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>();
  const [turnLabel, setTurnLabel] = useState("");
  const operation = useRef(false);
  const mounted = useRef(true);
  const versionRequest = useRef<{ signature: string; idempotencyKey: string } | undefined>(undefined);
  const [edit, setEdit] = useState<{ message: Json; revision: number }>();
  const [versionError, setVersionError] = useState<unknown>();
  const [atBottom, setAtBottom] = useState(!targetMessage);
  const [material, setMaterial] = useState<Json>(); const [older, setOlder] = useState<Json[]>([]);
  const fileInput = useRef<HTMLInputElement>(null);
  const chat = useRef<HTMLElement>(null); const scroll = useRef<HTMLDivElement>(null); const scrollContent = useRef<HTMLDivElement>(null); const textarea = useRef<HTMLTextAreaElement>(null); const followBottom = useRef(!targetMessage);
  useChatViewport(chat);
  const { data: messages, error: messagesError } = useApi<Page>(conversationId ? `/api/conversations/${conversationId}/messages?limit=200&latest=true` : null);
  const { data: messageContext, error: contextError } = useApi<Page & { target_message_id: string }>(conversationId && targetMessage ? `/api/conversations/${conversationId}/messages/${targetMessage}/context` : null);
  const target = messageContext?.target_message_id || targetMessage;
  const versionPath = conversationId ? `/api/conversations/${conversationId}/answer-versions` : null;
  const { data: versions, error: versionsError } = useApi<AnswerVersions>(versionPath, value => value?.active_run_id ? 3000 : 0);
  const conflictingSources = !!draft?.selection && (!!draft.reference || patents.length > 0);
  const blocked = busy || !!versions?.active_run_id || conflictingSources;
  const { data: materials } = useApi<Page>(project ? `/api/projects/${project.id}/materials?limit=200` : null, attachments.some(item => ["uploading", "pending", "parsing"].includes(item.status)) ? 2000 : 0);
  useEffect(() => {
    setOlder([]); setError(undefined); setEdit(undefined); setVersionError(undefined); setPatentEvidence(undefined);
    fileCache.current.clear(); versionRequest.current = undefined;
  }, [key]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    if (attachments.some(item => item.status === "uploading" && !item.materialId && !fileCache.current.has(item.localId))) setAttachments(current => current.map(item => item.status === "uploading" && !item.materialId && !fileCache.current.has(item.localId) ? { ...item, status: "failed", error: "上传未完成，请移除此附件后重新选择文件。" } : item));
  }, [key, draft?.attachments]);
  useEffect(() => {
    if (!materials) return;
    setAttachments(current => current.map(item => {
      const stored = materials.items.find(entry => entry.id === item.materialId);
      return stored && stored.status !== item.status ? { ...item, status: stored.status, error: stored.error?.message } : item;
    }));
  }, [materials]);
  const upload = async (attachment: Attachment) => {
    if (!project) return;
    try {
      let result: Json;
      if (attachment.runId && attachment.materialId) result = await post(`/api/runs/${attachment.runId}/retry`);
      else {
        const file = fileCache.current.get(attachment.localId);
        if (!file) throw new Error("原文件尚未上传成功，请移除此附件后重新选择文件。");
        const body = new FormData(); body.append("file", file);
        result = await post(`/api/projects/${project.id}/materials`, body);
      }
      setAttachments(current => current.map(item => item.localId === attachment.localId ? { ...item, materialId: result.material_id || result.id || item.materialId, runId: result.run_id, status: result.status === "ready" ? "ready" : "parsing", error: undefined } : item));
      if (result.run_id) track(project.id, result.run_id);
      await refresh(`/api/projects/${project.id}/materials`, `/api/projects/${project.id}`, "/api/management/runs");
    } catch (e) { setAttachments(current => current.map(item => item.localId === attachment.localId ? { ...item, status: "failed", error: e instanceof Error ? e.message : "上传失败" } : item)); }
  };
  const selectFiles = (files: FileList | null) => {
    if (!files) return;
    const accepted = Array.from(files).slice(0, 10 - attachments.length).map(file => { const localId = crypto.randomUUID(); return { localId, name: file.name, status: "uploading", file }; });
    accepted.forEach(item => { fileCache.current.set(item.localId, item.file); });
    setAttachments(current => [...current, ...accepted.map(({ file: _file, ...metadata }) => metadata)].slice(0, 10));
    accepted.forEach(upload);
    if (fileInput.current) fileInput.current.value = "";
  };
  // Attachments and dataset bindings belong to a project, even before its first message.
  const prepareProject = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get("name") || "").trim();
    if (!name || operation.current) return;
    operation.current = true; setBusy(true); setError(undefined);
    try {
      const created = await post("/api/projects", { name, scope: {} });
      if (draft?.content) setDraft(`${created.id}:draft`, { content: draft.content });
      setDraft(key, { content: "", projectName: undefined, submissionKey: undefined });
      await refresh();
      if (mounted.current) navigate({ project: created.id, conversation: null, view: setup === "data" ? "workbench" : "chat", tab: setup === "data" ? "data" : null });
    } catch (e) { setError(e); }
    finally { operation.current = false; setBusy(false); }
  };
  const suggest = (content: string) => {
    setDraft(key, { content, submissionKey: undefined });
    textarea.current?.focus();
  };
  const send = async (event?: React.FormEvent) => {
    event?.preventDefault();

    if (operation.current || blocked || (conversationId && !versions) ||
      attachments.some(item => item.status !== "ready") || (!draft?.content?.trim() && !attachments.length && !patents.length)) return;
    operation.current = true; setBusy(true); setError(undefined);
    try {
      const submissionKey = draft?.submissionKey || crypto.randomUUID();
      const submissionRevision = draft?.submissionKey ? draft.submissionRevision : versions?.revision;
      setDraft(key, { submissionKey, submissionRevision });
      const body = { content: draft?.content?.trim() || "", action: "auto", attachments: attachments.map(item => item.materialId),
        ...(draft?.reference ? { reference: draft.reference } : {}), patent_references: patents.map(patentReferenceBody), selection_id: draft?.selection?.id,
        report_mode: "ai", semantic_mode: "auto", expected_turn_revision: submissionRevision };
      const result = !project
        ? await post("/api/conversations", { project_name: draft?.projectName?.trim() || suggestedName, initial_message: body }, submissionKey)
        : conversationId ? await post(`/api/conversations/${conversationId}/messages`, body, submissionKey)
        : await post(`/api/projects/${project.id}/conversations`, { initial_message: body }, submissionKey);
      const projectId = project?.id || result.project_id;
      track(projectId, result.run_id);
      if (useStore.getState().drafts[key]?.submissionKey === submissionKey) {
        setDraft(key, { content: "", projectName: undefined, reference: undefined, attachments: [], patents: [], selection: undefined, submissionKey: undefined, submissionRevision: undefined });
      }
      if (mounted.current) jumpToLatest();
      await refresh();
      if (mounted.current && !conversationId) navigate({ project: projectId, conversation: result.conversation_id, research: result.research_id || null, message: null, view: "chat" });
    } catch (e) {
      if (mounted.current) setError(e);
      if (e instanceof ApiError && ["TURN_VERSION_CONFLICT", "ANSWER_VERSION_RUNNING"].includes(e.code)) {
        setDraft(key, { submissionKey: undefined, submissionRevision: undefined });
        await refresh();
      }
    } finally { operation.current = false; if (mounted.current) setBusy(false); }
  };
  const jumpToLatest = () => {
    readingPositions.delete(key);
    followBottom.current = true; setAtBottom(true);
    if (targetMessage) navigate({ message: null });
    if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  };
  const answerOperation = async (next?: { messageId: string; revision: number; value: AnswerEdit }, selected?: string) => {
    if (operation.current || blocked || !versions || !versionPath || !project) return;
    const messageId = selected || next?.messageId || versions.message_id;
    if (!messageId) return;
    operation.current = true; setBusy(true); setVersionError(undefined);
    const path = selected ? versionPath + "/select" : versionPath;
    const body = { message_id: messageId, expected_turn_revision: next?.revision ?? versions.revision, ...next?.value };
    const signature = path + JSON.stringify(body);
    if (versionRequest.current?.signature !== signature) {
      versionRequest.current = { signature, idempotencyKey: crypto.randomUUID() };
    }
    try {
      const result = await post(path, body, versionRequest.current.idempotencyKey);
      if (result.run_id) track(project.id, result.run_id);
      versionRequest.current = undefined;
      if (mounted.current) { setEdit(undefined); jumpToLatest(); }
      await refresh();
    } catch (e) {
      if (mounted.current) setVersionError(e);
      if (e instanceof ApiError && e.status === 409) await refresh();
    } finally { operation.current = false; if (mounted.current) setBusy(false); }
  };
  const hiddenVersionMessages = new Set(versions?.versions.filter(item => item.message_id !== versions.message_id)
    .flatMap(item => [item.message_id, item.reply_id]));
  const mergedMessages = new Map([...older, ...(messageContext?.items || []), ...(messages?.items || [])]
    .filter(message => !hiddenVersionMessages.has(message.id)).map(message => [message.id, message]));
  const allMessages = [...mergedMessages.values()].sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id));
  const hasConversation = !!conversationId || allMessages.length > 0;
  const resizeComposer = useCallback(() => {
    const field = textarea.current; if (!field) return;
    const scrollTop = field.scrollTop;
    field.style.height = "0px";
    const minimum = home ? 54 : Math.ceil(parseFloat(getComputedStyle(field).lineHeight) || 24);
    const height = Math.min(160, Math.max(minimum, field.value ? field.scrollHeight : 0));
    field.style.height = `${height}px`; field.style.overflowY = field.scrollHeight > height ? "auto" : "hidden"; field.scrollTop = scrollTop;
  }, [home]);
  useLayoutEffect(resizeComposer, [draft?.content, resizeComposer]);
  useEffect(() => {
    const field = textarea.current; if (!field) return;
    let width = field.clientWidth;
    const observer = new ResizeObserver(() => { if (field.clientWidth !== width) { width = field.clientWidth; resizeComposer(); } });
    observer.observe(field); return () => observer.disconnect();
  }, [resizeComposer]);
  const historyReady = !!messages;
  useLayoutEffect(() => {
    const area = scroll.current;
    if (!area || !historyReady) return;
    const position = readingPositions.get(key);
    followBottom.current = !targetMessage && position === undefined;
    setAtBottom(followBottom.current);
    if (!targetMessage) area.scrollTop = position ?? area.scrollHeight;
    return () => {
      if (!conversationId || targetMessage) return;
      if (followBottom.current) readingPositions.delete(key);
      else readingPositions.set(key, area.scrollTop);
    };
  }, [key, conversationId, targetMessage, historyReady]);
  useEffect(() => {
    const content = scrollContent.current; if (!content) return;
    const observer = new ResizeObserver(() => { if (followBottom.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight; });
    observer.observe(content); if (scroll.current) observer.observe(scroll.current); return () => observer.disconnect();
  }, [key]);
  useEffect(() => {
    const location = `${conversationId}:${target}`;
    if (!target) { located.current = undefined; return; }
    if (located.current === location || !allMessages.some(message => message.id === target)) return;
    const timer = setTimeout(() => { const element = document.getElementById(`message-${target}`); if (element) { element.scrollIntoView({ block: "center", behavior: "instant" }); element.focus({ preventScroll: true }); located.current = location; } }, 100);
    return () => clearTimeout(timer);
  }, [conversationId, target, messages, messageContext]);
  const openPatent = (applicationId: string, messageId: string) =>
    setPatentEvidence({ application_id: applicationId, source_kind: "message", source_id: messageId });
  const citations = (message?: Json) => message?.reference?.citations?.map((citation: Json, i: number) => {
    const applicationId = citation.application_id || citation.patent_id || citation.id;
    return <details key={`${applicationId || "reference"}:${i}`} className="compact-details"
      data-verified-fact={applicationId && (citation.abstract || citation.quote) ? citation.application_number : undefined}>
      <summary>{citation.application_number ? patentCitation(citation, i+1) : "原文依据 " + (i+1) + " · " + (citation.title || "资料")}</summary>
      <p className="small whitespace">{citation.quote || citation.text || citation.abstract}</p>
      {(citation.material_id || applicationId) && <button type="button" className="text-button" onClick={async () => {
        try {
          if (citation.material_id) setMaterial(await api(`/api/materials/${citation.material_id}`));
          else openPatent(applicationId, message.id);
        } catch (e) { setError(e); }
      }}>{citation.material_id ? "定位资料" : "查看专利证据"}</button>}
    </details>;
  });
  const replies = new Map(allMessages.filter(message => message.run_id && message.role === "assistant").map(message => [message.run_id, message]));
  const taskOwners = new Map<string, string>();
  for (const message of [...allMessages.filter(message => message.role === "user"), ...allMessages]) if (message.run_id && !taskOwners.has(message.run_id)) taskOwners.set(message.run_id, message.id);
  const latest = messages?.items.filter(message => message.role === "user").at(-1);
  useEffect(() => {
    const markVisible = () => {
      if (!atBottom || targetMessage || document.visibilityState !== "visible" || !latest) return;
      const read = notices.filter(notice => {
        if (notice.status === "succeeded") return notice.run_id === latest.run_id &&
          !!notice.message_id && !!document.getElementById(`message-${notice.message_id}`);
        if (notice.run_id !== latest.run_id && notice.run_id !== versions?.failed_run?.run_id) return false;
        return !!chat.current?.querySelector(`[data-run-id="${notice.run_id}"][data-run-status="${notice.status}"]`);
      }).map(notice => notice.id);
      if (read.length) markNoticesRead(read);
    };
    markVisible();
    document.addEventListener("visibilitychange", markVisible);
    return () => document.removeEventListener("visibilitychange", markVisible);
  }, [atBottom, targetMessage, latest, notices, versions?.failed_run?.run_id, markNoticesRead]);
  const replyActions = (reply?: Json) => reply?.content && <AnswerActions content={reply.content}
    versions={versions?.versions.some(option => option.reply_id === reply.id && option.message_id === versions.message_id) ? versions : undefined}
    busy={blocked} reanswer={() => answerOperation()} select={messageId => answerOperation(undefined, messageId)} />;
  const focusedRun = versions?.active_run_id || latest?.run_id;
  const sendDisabled = blocked || (!!conversationId && !versions) || attachments.some(item => item.status !== "ready") || (!draft?.content?.trim() && !attachments.length && !patents.length);
  const status = busy ? "正在发送消息" : turnLabel;
  const spinning = !!status && status !== "等你确认";
  const composer = <form className="agent-composer" onSubmit={send} aria-busy={spinning}>
      <div className="composer-context">
      {!!project?.scope?.application_count && !conversation?.research?.current_revision_id && !conversation?.research?.current_version_id && !project?.current_report_version_id && !project.active_runs?.some((run:Json)=>run.id===latest?.run_id) && !draft?.content && !draft?.selection && !draft?.reference && !patents.length && !attachments.length && !blocked &&
        <div className="composer-attachments">{["完成语义分类","生成态势分析","生成布局计划","生成完整导航报告"].map(command=>
          <button type="button" className="text-button" key={command} onClick={()=>{setDraft(key,{content:command,submissionKey:undefined});textarea.current?.focus();}}>{command}</button>)}</div>}
      {draft?.reference && <div className="composer-quote"><div><span className="label">引用到对话 · 固定报告版本</span><p>{draft.reference.text.slice(0, 240)}</p></div><button type="button" className="icon-button" aria-label="移除报告引用" onClick={() => setDraft(key, { reference: undefined, submissionKey: undefined })}>×</button></div>}
      {draft?.selection && <div className="composer-attachments"><div className="attachment-chip">
        <button type="button" onClick={() => navigate({ view: "workbench", research: project?.research_id || null, tab: "search", set: draft.selection!.id, classId: null, group: null, year: null, pg: null, within: null })}>核对清单 · {draft.selection.label} · {draft.selection.count} 件 →</button>
        <button type="button" aria-label="移除固定集合" onClick={() => setDraft(key, { selection: undefined, submissionKey: undefined })}>×</button></div>
        <small>提问只在本轮引用。若要用于后续分析，请点击“核对清单”，选择“设为研究范围”并确认。</small>
        {draft.selection.count>30&&<small>智能体先预览前 30 件，按需在集合内检索，实际核查范围以回答中的引用为准。</small>}</div>}
      {patents.length > 0 && <div className="composer-attachments" aria-label="待发送的专利证据">
        {patents.map(item => <div key={item.application_id} className="attachment-chip">
          <button type="button" className="text-button" title={item.title} onClick={() => setPatentEvidence(item)}>
            {item.application_number} · {item.dataset_name}
            {historicalEvidence(item, project?.dataset_version_id, project?.scope_version_id) && " · 历史口径"}
          </button>
          <button type="button" className="icon-button" aria-label={`移除专利 ${item.application_number}`}
            onClick={() => setDraft(key, { patents: patents.filter(value => value.application_id !== item.application_id), submissionKey: undefined })}>×</button>
        </div>)}
      </div>}
      {attachments.length > 0 && <div className="composer-attachments">{attachments.map(item => <div className={`attachment-chip attachment-${item.status}`} key={item.localId}><span>▤ {item.name}<small>{statusLabel[item.status] || (item.status === "uploading" ? "上传中" : item.status)}</small>{item.error && <span className="attachment-error">{item.error}</span>}</span>{item.status === "failed" && <button type="button" className="text-button" onClick={() => upload(item)}>重试</button>}<button type="button" className="icon-button" aria-label={`移除 ${item.name}`} onClick={() => setAttachments(current => current.filter(entry => entry.localId !== item.localId))}>×</button></div>)}</div>}
      {attachments.some(item => item.status !== "ready") && <p className="attachment-note" role="status">资料解析完成后可发送，草稿会保留。解析失败时可移除或重试。</p>}
      </div>
      {conflictingSources && <p className="notice" role="alert">固定集合需单独提问。请移除集合，或先移除报告和单件专利引用。</p>}
      <label htmlFor="chat-message" className="visually-hidden">描述你的研究问题</label>
      <textarea ref={textarea} id="chat-message" rows={home ? 2 : 1}
        placeholder={home ? "描述你关注的技术、企业或研发问题…" : hasConversation ? "继续提问，或提出报告修改建议…" : "描述你希望解决的研究问题…"}
        value={draft?.content || ""} onChange={e => setDraft(key, { content: e.target.value, submissionKey: undefined })}
        onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229) { e.preventDefault(); send(); } }} />
      <div className="agent-composer-actions">
        <div className="composer-tools">
          <button type="button" className="composer-attach" aria-label="添加 Word 文档" title="添加 Word 文档"
            disabled={busy || attachments.length >= 10} onClick={() => home ? setSetup("word") : fileInput.current?.click()}>
            <Plus aria-hidden size={19} />
          </button>
          {home ? <>
            <button type="button" className="composer-context-link" disabled={busy} onClick={() => setSetup("data")}>
              <Database aria-hidden size={17} />选择数据<ChevronDown aria-hidden size={14} />
            </button>
            {(draft?.content?.trim() || draft?.projectName) && <label className="starter-name">项目名称
              <input aria-label="项目名称" maxLength={300} disabled={busy} value={draft?.projectName ?? ""} placeholder={suggestedName}
                onChange={event => setDraft(key, { projectName: event.target.value, submissionKey: undefined })} />
            </label>}
          </> : <button type="button" className="composer-context-link" onClick={() => navigate({
            view: "workbench", tab: "scope", research: conversation?.research_id || project?.research_id || null, message: null, version: null, diff: null, anchor: null,
          })}><SlidersHorizontal aria-hidden size={16} />研究范围</button>}
        </div>
        {status && <span role="status" className={home ? "visually-hidden" : "composer-status"}>{status}</span>}
        <button type="submit" className="composer-send" disabled={sendDisabled}
          aria-label={spinning && sendDisabled ? status : "发送消息"} title={spinning && sendDisabled ? status : "发送消息 · Enter"}>
          {spinning && <span className="composer-spinner" aria-hidden="true" />}
          {(!spinning || !sendDisabled) && <ArrowUp aria-hidden size={22} />}
        </button>
      </div>
      <input ref={fileInput} type="file" accept=".doc,.docx" multiple hidden onChange={e => selectFiles(e.target.files)} />
    </form>;
  if (home) return <section ref={chat} className="home-workbench chat-home" aria-label="新建研究">
    <div className="chat-landing">
      <div className="chat-intro">
        <Wave />
        <h1>今天想研究什么？</h1>
        <p>从一个问题开始，探索专利背后的技术与机会。</p>
      </div>
      {!setup && <ErrorNotice error={error} />}
      {composer}
      <div className="chat-ideas" role="group" aria-label="试试这样问">
        {examples.map(([Icon, label, question]) =>
          <button type="button" key={label} title={question} onClick={() => suggest(question)}><Icon size={17} aria-hidden />{label}</button>)}
      </div>
      {!!projects?.length && <section className="chat-recent">
        <div className="chat-recent-head"><h2>继续研究</h2>
          {onLibrary && <button type="button" onClick={onLibrary}>全部项目<ChevronRight size={15} aria-hidden /></button>}
        </div>
        <div className="chat-projects">{projects.slice(0, 3).map(item =>
          <button type="button" className="chat-project" key={item.id} title={item.name}
            onClick={() => navigate({ project: item.id, view: "workbench", tab: "overview", conversation: null })}>
            <ProjectArt id={item.id} name={item.name} />
            <span className="chat-project-caption">
              <strong>{item.name}</strong>
              <span><Folder size={14} aria-hidden />{projectStatus(item)}
                {item.created_at && <time dateTime={item.created_at}>·　{new Date(item.created_at).toLocaleDateString("zh-CN")}</time>}
              </span>
            </span>
          </button>)}</div>
      </section>}
    </div>
    {setup && <Modal title={setup === "data" ? "选择专利数据" : "添加 Word 资料"} close={() => { if (!busy) { setSetup(undefined); setError(undefined); } }}>
      <form className="chat-prepare" onSubmit={prepareProject}>
        <p>先为资料创建项目，当前问题会保留在新项目的对话草稿中。</p>
        <label className="form-field">项目名称<input name="name" defaultValue={draft?.projectName?.trim() || suggestedName} maxLength={300} required pattern=".*[^ ]+.*" /></label>
        <p className="small muted">{setup === "data" ? "接下来可以选择已有数据版本，或导入 Excel。" : "进入项目后，点击输入框左下角的加号选择 Word 文档。"}</p>
        <ErrorNotice error={error} />
        <div className="actions">
          <button className="btn secondary" type="button" disabled={busy} onClick={() => { setSetup(undefined); setError(undefined); }}>取消</button>
          <button className="btn primary" disabled={busy}>{busy ? "创建中…" : setup === "data" ? "创建并选择数据" : "创建并进入对话"}</button>
        </div>
      </form>
    </Modal>}
  </section>;
  return <section ref={chat} className={`home-workbench chat-room ${hasConversation ? "has-conversation" : ""} ${companion ? "chat-companion" : ""}`} aria-label="研究对话">
    <div ref={scroll} className="chat-scroll" role="region" aria-label="对话内容" tabIndex={0} onScroll={event => { const area = event.currentTarget; followBottom.current = area.scrollHeight - area.clientHeight - area.scrollTop < 80; setAtBottom(followBottom.current); }}><div ref={scrollContent} className="chat-scroll-content">
    {conversation?.research && <div className="research-conversation-banner"><div><strong>{conversation.research.number ? `V${conversation.research.number} · ${conversation.research.main_conversation_id === conversationId ? "研究主对话" : "关联研究"}` : "新研究 · 准备中"}</strong>{conversation.research.status === "draft" && <p>保存报告后分配版本号</p>}</div>{(conversation.research.current_revision_id || conversation.research.current_version_id) && <button className="text-button" onClick={() => navigate({ view: "report", research: conversation.research_id, version: null, diff: null, anchor: null, message: null })}>查看报告 →</button>}</div>}
    {!hasConversation && <section className="agent-welcome">
      <CompassMark size={38} /><h1>{project?.scope?.application_count ? "继续这项研究" : "确定研究范围"}</h1>
      <p>{project?.scope?.application_count
        ? `沿用${project.research_id ? "本研究" : "项目"}范围 V${project.scope.number} · ${project.scope.application_count.toLocaleString("zh-CN")} 件。需要扩大范围时，可直接提出补充检索。`
        : "研究范围待确定。描述想研究的对象和问题，助手将检索专利，供你核对清单。"}</p>
      <div className="welcome-questions" aria-label="试试这样问">
        {(project?.scope?.application_count ? ["有哪些值得关注的技术趋势？", "哪些申请人值得重点关注？", "先拟一份导航报告提纲。"] :
          ["分析洗碗机技术的发展趋势和主要申请人。", "研究无人机自主降落技术的发展趋势。", "生成视觉识别专利导航报告。"]).map(question =>
          <button type="button" key={question} onClick={() => suggest(question)}>{question}</button>)}
      </div>
    </section>}
    <ErrorNotice error={messagesError || contextError || versionsError || error || (!edit ? versionError : undefined)} />
    {allMessages.length > 0 && <div className="conversation-thread" aria-live="polite">{messages?.next_cursor && <button className="text-button" onClick={async () => { const result = await api<Page>(`/api/conversations/${conversationId}/messages?limit=200&latest=true&cursor=${messages.next_cursor}`); setOlder(current => [...current, ...result.items]); }}>加载更多消息</button>}
      {allMessages.filter(message => !message.run_id || message.role !== "assistant" || taskOwners.get(message.run_id) === message.id).map(message => <Fragment key={message.id}><article id={`message-${message.id}`} tabIndex={target === message.id ? -1 : undefined} className={`conversation-message ${message.role}${target === message.id ? " is-targeted" : ""}`} data-message-id={message.id}>{message.role !== "user" && <AssistantMark />}<div className={message.role === "user" ? "message-content" : "assistant-content"}>
        {message.reference?.text && <blockquote className="message-reference"><span className="label">引用报告历史版本</span><p>{message.reference.text}</p></blockquote>}
        {message.role === "user" ? <p className="message-text">{message.content || (message.attachments?.length ? "已提交项目资料" : "")}</p> : <MessageMarkdown content={message.content || ""} />}
        {message.attachments?.length > 0 && <div className="message-attachments">{message.attachments.map((id: string) => { const item = materials?.items.find(entry => entry.id === id); return <button key={id} className="attachment-chip" onClick={async () => setMaterial(await api(`/api/materials/${id}`))}>▤ {item?.file_name || item?.original_name || item?.name || "Word 资料"}</button>; })}</div>}
        {message.patent_references?.length > 0 && <div className="message-attachments" aria-label="引用的专利证据">
          {message.patent_references[0].selection_id ? <button type="button" className="attachment-chip" onClick={() => navigate({ view: "workbench", tab: "search", set: message.patent_references[0].selection_id, classId: null, group: null, year: null, pg: null, within: null })}>查看原集合 · {message.patent_references.length} 件 →</button> : message.patent_references.map((item: Json) => <button key={item.application_id} type="button"
            className="attachment-chip" onClick={() => openPatent(item.application_id, message.id)}>专利 · {item.application_number}</button>)}
        </div>}
        {citations(message)}
        {message.role === "user" ? <div className="message-actions" role="group" aria-label="消息操作">
          {message.content && <button type="button" className="text-button message-action" onClick={() => {
            const current = useStore.getState().drafts[key]?.content;
            setDraft(key, { content: [current, message.content].filter(Boolean).join("\n\n"), submissionKey: undefined });
            textarea.current?.focus();
          }}>复制到输入框</button>}
          {versions?.can_reanswer && versions.message_id === message.id && <button type="button"
            className="text-button message-action" disabled={blocked} onClick={() => {
              setVersionError(undefined); setEdit({ message, revision: versions.revision });
            }}>改写并重发</button>}
        </div> : replyActions(message)}
        {!message.run_id && (message.cards || []).filter((card: Json) => card.type !== "task").map((card: Json, i: number) => <div className="artifact-card" key={card.id || i}><strong>{card.report_version_id ? `导航报告${card.research_number ? ` · ${researchLabel(card)}` : ""}` : card.title || card.summary || (card.analysis_id ? "研究分析已完成" : card.chart_version_id ? "图表新版本" : "研究成果")}</strong><p className="small muted">{card.description}</p><div className="actions">{card.type === "forward" && card.conversation_id && <button className="text-button" onClick={() => navigate({ view: "chat", conversation: card.conversation_id, research: card.research_id || null, message: card.message_id || null, version: null, diff: null, anchor: null })}>前往报告主对话 →</button>}{(card.report_version_id || card.version_id) && <button className="text-button" onClick={() => navigate({ view: "report", research: card.research_id || null, version: card.report_version_id || card.version_id, diff: card.parent_id || "parent", anchor: card.block_id || null, message: null })}>查看改动 →</button>}{card.analysis_id && <AnalysisLink item={card} researchId={project?.research_id} navigate={navigate} />}</div></div>)}
        {message.role !== "user" && taskOwners.get(message.run_id) === message.id && <TaskCard id={message.run_id} project={project} presentation="chat" onProgress={focusedRun === message.run_id ? setTurnLabel : undefined} hasReply navigate={navigate} artifacts={message.cards || []} isAnswerVersion={versions?.active_run_id === message.run_id} />}
      </div></article>{message.role === "user" && taskOwners.get(message.run_id) === message.id && <TaskCard id={message.run_id} project={project} presentation="chat" onProgress={focusedRun === message.run_id ? setTurnLabel : undefined} navigate={navigate} historical={message.id !== latest?.id} reply={replies.get(message.run_id)} artifacts={replies.get(message.run_id)?.cards || []} replyExtras={<>{citations(replies.get(message.run_id))}{replyActions(replies.get(message.run_id))}</>} targetMessageId={target} isAnswerVersion={versions?.active_run_id === message.run_id} />}</Fragment>)}
      {versions?.active_run_id && !taskOwners.has(versions.active_run_id) && <TaskCard key={versions.active_run_id} id={versions.active_run_id}
        project={project} presentation="chat" onProgress={setTurnLabel} isAnswerVersion />}
      {versions?.failed_run && !versions.active_run_id && <p role="status" className="notice"
        data-run-id={versions.failed_run.run_id} data-run-status="failed">重新回答未完成：{versions.failed_run.message}</p>}
    </div>}
    </div></div>
    <div className="chat-composer-dock">{hasConversation && (!atBottom || targetMessage) &&
      <div className="chat-jump-latest"><button type="button" className="btn secondary" onClick={jumpToLatest}>回到最新消息 ↓</button></div>}{composer}</div>
    {edit && <EditAnswerDialog key={edit.message.id} content={edit.message.content || ""}
      hasReference={!!edit.message.reference || !!edit.message.patent_references?.length}
      hasPatentEvidence={!!edit.message.patent_references?.length} busy={busy} error={versionError}
      attachments={(edit.message.attachments || []).map((id: string) => {
        const item = materials?.items.find(entry => entry.id === id);
        return { id, name: item?.file_name || item?.original_name || "Word 资料" };
      })} close={() => setEdit(undefined)} submit={value => answerOperation({ messageId: edit.message.id, revision: edit.revision, value })} />}
    {patentEvidence && project && <PatentEvidenceDialog key={patentEvidence.application_id + patentEvidence.source_id}
      projectId={project.id} currentDatasetId={project.dataset_version_id} currentScopeId={project.scope_version_id} reference={patentEvidence}
      close={() => setPatentEvidence(undefined)} add={item => {
        useStore.getState().addPatent(key, item);
        setPatentEvidence(undefined);
        requestAnimationFrame(() => textarea.current?.focus());
      }} />}
    {material && <Modal title={material.file_name || material.original_name || material.name || "项目资料"} close={() => setMaterial(undefined)} wide><p className="small muted">定位基于段落、表格和单元格；不作为 Word 页码。</p>{material.file_id && <a href={`/api/files/${material.file_id}`} className="text-button">下载原文件</a>}{(material.blocks || []).map((block: Json) => <article key={block.id} className="material-block"><span className="label">{block.location ? Object.entries(block.location).map(([key, value]) => `${({ paragraph: "段落", table: "表格", row: "行", column: "列", cell: "单元格" } as Json)[key] || key} ${value}`).join(" · ") : block.kind}</span><p className="whitespace">{block.text}</p></article>)}</Modal>}
  </section>;
}
