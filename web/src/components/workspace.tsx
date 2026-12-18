"use client";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { mutate } from "swr";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { api, Json, Page, post, refresh, useApi, useReportVersion } from "@/lib/api";
import { useStore } from "@/lib/store";
import { withResearchContext } from "@/lib/research";
import { Empty, ErrorNotice, Modal } from "./shared";
import Chat from "./chat";
import Workbench from "./workbench";
import Report from "./report";
import WorkspaceIcon, { type WorkspaceIconName } from "./workspace-icon";
import Management, { UserMenu } from "./management";
import { managementQuery } from "@/lib/management";
import ConversationNotifications, { type ConversationNoticeFeed } from "./conversation-notifications";

export type Navigate = (changes: Record<string, string | null>) => void;
const sections: { tab: string; label: string; compact: string; icon: WorkspaceIconName }[] = [
  { tab: "overview", label: "研究概览", compact: "概览", icon: "overview" },
  { tab: "search", label: "专利检索", compact: "检索", icon: "search" },
  { tab: "topic", label: "主题分析", compact: "主题", icon: "layers" },
  { tab: "evolution", label: "技术演化", compact: "演化", icon: "trend" },
  { tab: "subjects", label: "竞争与地域", compact: "竞争", icon: "globe" },
  { tab: "analysis", label: "态势分析", compact: "分析", icon: "analysis" },
  { tab: "layout", label: "布局计划", compact: "布局", icon: "layout" },
  { tab: "data", label: "数据与范围", compact: "数据", icon: "data" },
];

function ProjectMenu({ project, onDelete }: { project: Json; onDelete: (project: Json) => void }) {
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  const trigger = useRef<HTMLButtonElement>(null); const menu = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!position) return;
    menu.current?.querySelector<HTMLButtonElement>("button")?.focus();
    const outside = (event: PointerEvent) => { if (!menu.current?.contains(event.target as Node) && !trigger.current?.contains(event.target as Node)) setPosition(null); };
    const close = () => setPosition(null);
    document.addEventListener("pointerdown", outside);
    document.addEventListener("scroll", close, true); window.addEventListener("resize", close);
    return () => { document.removeEventListener("pointerdown", outside); document.removeEventListener("scroll", close, true); window.removeEventListener("resize", close); };
  }, [position]);
  return <><button ref={trigger} className="project-more" aria-label={`${project.name} 的更多操作`} title="更多操作" aria-haspopup="menu" aria-expanded={!!position} onClick={() => {
    if (position) { setPosition(null); return; }
    const rect = trigger.current!.getBoundingClientRect();
    setPosition({ left: Math.max(8, Math.min(rect.right - 184, window.innerWidth - 192)), top: Math.max(8, Math.min(rect.bottom + 5, window.innerHeight - 100)) });
  }}><WorkspaceIcon name="more" size={18} /></button>{position && createPortal(<div ref={menu} className="project-menu" role="menu" aria-label={`${project.name} 的项目操作`} style={position} onKeyDown={event => {
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setPosition(null); trigger.current?.focus(); }
    if (event.key === "Tab") { event.preventDefault(); setPosition(null); trigger.current?.focus(); }
    if (["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) { event.preventDefault(); menu.current?.querySelector<HTMLButtonElement>("button")?.focus(); }
  }}><p title={project.name}>{project.name}</p><button role="menuitem" onClick={() => { setPosition(null); onDelete(project); }}><WorkspaceIcon name="trash" size={17} />删除项目</button></div>, document.body)}</>;
}

export default function Workspace() {
  const query = useSearchParams(); const router = useRouter(); const pathname = usePathname();
  const projectId = query.get("project"); const conversationId = query.get("conversation"); const view = query.get("view") || "chat";
  const management = query.has("management");
  const { data: projects, error: projectsError } = useApi<Page>("/api/projects?limit=200");
  const { data: project, error: projectError } = useApi(projectId ? `/api/projects/${projectId}` : null, 20000);
  const { data: conversations } = useApi<Page>(projectId ? `/api/projects/${projectId}/conversations?limit=200` : null, 20000);
  const { data: conversation, error: conversationError } = useApi(conversationId ? `/api/conversations/${conversationId}` : null, 20000);
  const { data: noticeFeed, error: noticeError } = useApi<ConversationNoticeFeed>("/api/conversation-notifications", 5000);
  const { data: selectedRevision } = useReportVersion(project?.report_id, view === "report" ? query.get("version") : null);
  const researchId = view === "chat" ? (conversationId ? conversation?.research_id : undefined) : (view === "report" ? selectedRevision?.research_id : null) || query.get("research") || project?.current_research_id;
  const { data: research, error: researchError } = useApi(researchId ? `/api/research-versions/${researchId}` : null, view === "report" ? 0 : 20000);
  const context = research?.context || (conversation?.research_id === researchId ? conversation?.context : undefined);
  const scopedProject = project && withResearchContext(project, research || (conversation?.research_id === researchId ? conversation?.research : undefined), context);
  const contextLoading = (!!conversationId && !conversation) || (!!researchId && !context);
  const collapsed = useStore(s => s.collapsed); const collapse = useStore(s => s.collapse);
  const noticeBaseline = useStore(s => s.noticeBaseline);
  const readNoticeIds = useStore(s => s.readNotices);
  const markNoticesRead = useStore(s => s.markNoticesRead);
  const [noticesOpen, setNoticesOpen] = useState(false);
  const notices = noticeFeed?.items || [];
  const unread = new Set(notices.filter(item => !readNoticeIds.includes(item.id) &&
    (item.status === "waiting_input" || (noticeBaseline && Date.parse(item.created_at) > Date.parse(noticeBaseline))))
    .map(item => item.id));
  const running = new Set(noticeFeed?.running_conversation_ids || []);
  const unreadConversations = new Set(notices.filter(item => unread.has(item.id)).map(item => item.conversation_id));
  const [mobile, setMobile] = useState(false); const [creating, setCreating] = useState(false); const [name, setName] = useState(""); const [error, setError] = useState<unknown>(); const [busy, setBusy] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Json>(); const [deleteError, setDeleteError] = useState<unknown>(); const [deleting, setDeleting] = useState(false);
  const deleteKey = useRef<string | undefined>(undefined);
  const sidebar = useRef<HTMLElement>(null);
  useEffect(() => { useStore.persist.rehydrate(); }, []);
  useEffect(() => {
    if (noticeFeed) useStore.getState().initializeNotices(noticeFeed.observed_at);
  }, [noticeFeed]);
  useEffect(() => {
    if (!mobile) return;
    const previous = document.activeElement as HTMLElement;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const desktop = window.matchMedia("(min-width: 721px)");
    const closeOnResize = () => { if (desktop.matches) setMobile(false); };
    desktop.addEventListener("change", closeOnResize);
    sidebar.current?.querySelector<HTMLButtonElement>(".mobile-close")?.focus();
    return () => {
      desktop.removeEventListener("change", closeOnResize);
      document.body.style.overflow = previousOverflow;
      previous?.focus();
    };
  }, [mobile]);
  const navigate: Navigate = changes => {
    const next = new URLSearchParams(managementQuery(query.toString(), { management: null }));
    if (changes.project !== undefined && changes.project !== projectId) {
      for (const key of ["conversation", "research", "message", "version", "diff", "anchor", "analysis_id", "patent", "chart_id", "tab", "analysis"]) next.delete(key);
    }
    if (changes.conversation !== undefined && changes.conversation !== conversationId) { next.delete("message"); if (changes.research === undefined) next.delete("research"); }
    if (changes.research !== undefined && changes.research !== query.get("research")) for (const key of ["version", "diff", "anchor", "message", "analysis_id", "patent", "chart_id", "analysis"]) next.delete(key);
    if (changes.view !== undefined && changes.view !== view) { next.delete("message"); next.delete("anchor"); }
    if ((changes.project !== undefined && changes.project !== projectId) || (changes.research !== undefined && changes.research !== query.get("research")) ||
        (changes.tab && !["search", "topic", "evolution", "subjects"].includes(changes.tab))) {
      for (const key of ["set", "classId", "dim", "group", "year", "within", "pg", "job", "focusId", "sourceTab"]) next.delete(key);
    }
    Object.entries(changes).forEach(([key, val]) => val === null ? next.delete(key) : next.set(key, val));
    router.push(`${pathname}?${next}`); setMobile(false);
  };
  const returnPosition = useRef<{ query: string; top: number } | null>(null);
  useEffect(() => {
    if (management || !returnPosition.current) return;
    if (query.toString() === returnPosition.current.query) {
      window.scrollTo({ top: returnPosition.current.top, behavior: "instant" });
    }
    returnPosition.current = null;
  }, [management, query]);
  const manage: Navigate = changes => {
    if (changes.management === null && changes.view) return navigate(changes);
    if (!management) returnPosition.current = { query: query.toString(), top: window.scrollY };
    router.push(`${pathname}?${managementQuery(query.toString(), changes)}`, { scroll: !!changes.management || changes.management_cursor !== undefined });
    setMobile(false);
  };
  const create = async (event: React.FormEvent) => {
    event.preventDefault(); if (!name.trim()) return; setBusy(true); setError(undefined);
    try { const result = await post("/api/projects", { name: name.trim(), scope: {} }); await refresh(); setCreating(false); setName(""); navigate({ project: result.id, conversation: null, view: "chat", version: null, anchor: null }); }
    catch (e) { setError(e); } finally { setBusy(false); }
  };
  const draft = () => navigate({ conversation: null, research: null, message: null, view: "chat", version: null, diff: null, anchor: null });
  const requestDelete = (item: Json) => { deleteKey.current = crypto.randomUUID(); setDeleteTarget(item); setDeleteError(undefined); };
  const deleteProject = async () => {
    if (!deleteTarget || deleting) return;
    setDeleting(true); setDeleteError(undefined);
    try {
      await api(`/api/projects/${deleteTarget.id}`, { method: "DELETE", headers: { "Idempotency-Key": deleteKey.current! } });
      const projectPath = `/api/projects/${deleteTarget.id}`;
      await mutate(key => typeof key === "string" && (key === projectPath || key.startsWith(`${projectPath}/`) || key.startsWith(`${projectPath}?`)), undefined, { revalidate: false });
      useStore.getState().forgetProject(deleteTarget.id); setDeleteTarget(undefined);
      if (deleteTarget.id === projectId) navigate({ project: null, conversation: null, research: null, view: "chat", version: null, diff: null, anchor: null });
      await refresh();
    } catch (e) { setDeleteError(e); } finally { setDeleting(false); }
  };
  const openSection = (tab: string) => {
    const subjectChange = (tab === "subjects") !== ["applicants", "countries", "provinces", "cities", "offices"].includes(query.get("dim") || "");
    const resetGroup: Record<string,string|null> = subjectChange ? { dim: null, group: null, year: null } : {};
    if (view !== "workbench") navigate({ view: "workbench", research: researchId || null, tab, analysis: null, version: null, diff: null,
      ...(view === "chat" && scopedProject?.scope?.content?.fixed_selection ? {set:null,classId:null,analysis_id:null,group:null,year:null,within:null,pg:null,job:null} : {}) });
    else if (["analysis", "layout"].includes(tab) && query.get("classId")) navigate({tab, analysis_id:query.get("classId"), analysis:"technology"});
    else if (["topic", "evolution", "subjects"].includes(tab)) navigate({ tab, within: null, pg: null, focusId: null, ...resetGroup });
    else navigate({ tab });
  };
  const currentTab = query.get("tab") || "overview";
  useEffect(() => {
    const active = document.querySelector<HTMLElement>(".workspace-primary-sections [aria-current=page]");
    const bar = active?.parentElement;
    if (active && bar && bar.scrollWidth > bar.clientWidth) {
      bar.scrollLeft += active.getBoundingClientRect().left - bar.getBoundingClientRect().left - (bar.clientWidth - active.clientWidth) / 2;
    }
  }, [currentTab, management, view, collapsed]);
  const currentTitle = view === "workbench" ? sections.find(section => section.tab === currentTab)?.label || "范围与目标" : view === "report" ? "导航报告" : conversation?.title || "新对话";
  return <div className={`${collapsed ? "sidebar-is-collapsed" : ""} ${mobile ? "mobile-sidebar-open" : ""} workspace-view-${management ? "management" : view}`}>
    <button className="mobile-nav-toggle icon-button" onClick={() => setMobile(true)} aria-label="打开项目导航" aria-expanded={mobile}>
      <WorkspaceIcon name="menu" size={20} />
      {unread.size > 0 && <span className="conversation-unread" aria-label="有未读通知" />}
    </button>
    {mobile && <button className="sidebar-backdrop" onClick={() => setMobile(false)} aria-label="关闭项目导航" />}
    {/* Leave room for the framework's bottom-left development indicator. */}
    <aside ref={sidebar} style={process.env.NODE_ENV === "development" ? { paddingBottom: 66 } : undefined}
      className={`workspace-sidebar ${collapsed ? "is-collapsed" : ""}`} aria-label="工作台导航" onKeyDown={e => { if (e.key === "Escape") setMobile(false); if (mobile && e.key === "Tab") { const items = Array.from(sidebar.current?.querySelectorAll<HTMLElement>("button,a") || []).filter(item => item.offsetParent !== null); const first = items[0]; const last = items.at(-1); if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); } else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); } } }}>
      <div className="sidebar-head"><a className="sidebar-brand" href="/" aria-label="专利导航首页"><span className="sidebar-brand-mark" aria-hidden="true"><WorkspaceIcon name="compass" size={27} /></span><strong>专利导航</strong></a><button className="sidebar-collapse" onClick={collapse} title={collapsed ? "展开侧栏" : "收起侧栏"} aria-label={collapsed ? "展开侧栏" : "收起侧栏"} aria-expanded={!collapsed}><WorkspaceIcon name={collapsed ? "panel-open" : "panel-close"} size={21} /></button><button className="mobile-close icon-button" onClick={() => setMobile(false)} aria-label="关闭导航">×</button></div>
      <nav className="sidebar-nav" aria-label="项目导航"><button className="sidebar-link sidebar-new" onClick={() => setCreating(true)} title="新建项目"><span className="sidebar-icon">＋</span><span className="sidebar-text">新建项目</span></button><span className="sidebar-caption">我的项目{projects ? `（${projects.items.length}）` : ""}</span>
        <div className="research-list">{projects?.items.map(item => <div className={`project-group ${projectId === item.id ? "is-active" : ""}`} key={item.id}>
          <div className="project-heading"><button className="project-name" title={item.name} aria-current={projectId === item.id ? "true" : undefined} onClick={() => navigate({ project: item.id, conversation: null, view: "chat", version: null, anchor: null })}><span className="sidebar-icon"><WorkspaceIcon name={projectId === item.id ? "folder-open" : "folder"} size={19} /></span><span className="sidebar-text">{item.name}</span></button><button className="project-add" aria-label={`在 ${item.name} 新建对话`} onClick={() => { if (item.id === projectId) draft(); else navigate({ project: item.id, conversation: null, view: "chat" }); }}><WorkspaceIcon name="compose" size={17} /></button><ProjectMenu project={item} onDelete={requestDelete} /></div>
          {projectId === item.id && <div className="project-children"><button className="sidebar-link sidebar-new-conversation" onClick={draft} title="新建对话"><span className="sidebar-icon"><WorkspaceIcon name="compose" size={18} /></span><span className="sidebar-text">新建对话</span></button><span className="sidebar-caption">对话历史</span>{conversations?.items.map(conversation => <button key={conversation.id} className={`sidebar-link conversation-link ${conversationId === conversation.id && view === "chat" ? "active" : ""}`} onClick={() => navigate({ conversation: conversation.id, research: conversation.research_id || null, view: "chat", version: null, diff: null, anchor: null, message: null })} title={conversation.title} aria-current={conversationId === conversation.id && view === "chat" ? "page" : undefined}><span className="sidebar-icon"><WorkspaceIcon name="chat" size={17} /></span><span className="sidebar-text">{conversation.title}</span>{running.has(conversation.id) && <span className="conversation-running" role="img" aria-label="正在运行" />}{unreadConversations.has(conversation.id) && <span className="conversation-unread" role="img" aria-label="未读" />}{conversation.is_main && <small className="conversation-research-tag">{conversation.research_number ? `V${conversation.research_number}` : "新研究"}</small>}</button>)}{!conversations?.items.length && <p className="small muted sidebar-text">首次发送后保存</p>}</div>}
        </div>)}{!projects?.items.length && <p className="research-list-empty">还没有项目</p>}</div>
      </nav>
      <div className="sidebar-account">
        <UserMenu openManagement={() => manage({ management: "overview", management_run: null })} />
        <button type="button" className="workspace-notice-button" title="对话通知" aria-haspopup="dialog"
          aria-label={unread.size ? `对话通知，${unread.size} 条未读` : "对话通知"} onClick={() => setNoticesOpen(true)}>
          <WorkspaceIcon name="bell" size={21} />
          {unread.size > 0 && <span className="conversation-unread" />}
        </button>
      </div>
    </aside>
    <main className="workspace-main">{management && <Management search={new URLSearchParams(query.toString())} go={manage} projects={projects} />}<div className="workspace-business" hidden={management}><header className="workspace-header"><nav className="workspace-primary-nav" aria-label="功能导航"><div className="workspace-primary-sections pc-primary">{sections.map(section => <button key={section.tab} aria-label={section.label} disabled={!project || contextLoading} aria-current={view === "workbench" && currentTab === section.tab ? "page" : undefined} onClick={() => openSection(section.tab)}><WorkspaceIcon name={section.icon} /><span data-compact={section.compact}><span>{section.label}</span></span></button>)}</div><button className="workspace-report-link" aria-label="导航报告" disabled={!project} aria-current={view === "report" ? "page" : undefined} onClick={() => navigate({ view: "report", research: null, version: null, diff: null, anchor: null, message: null })}><WorkspaceIcon name="report" /><span data-compact="报告"><span>导航报告</span></span></button></nav><div className="workspace-topline conversation-context"><div className="workspace-project-title"><span className="project-context-icon"><WorkspaceIcon name="layout" /></span><div><span className="project-context-label">{project ? "当前项目" : "研究工作台"}</span><strong title={project?.name}>{project?.name || (projectId ? "正在读取项目…" : "新对话")}</strong></div></div>{project && <><span className="context-status">{scopedProject?.scope?.content?.fixed_selection && `固定集合 · ${scopedProject.scope.content.fixed_selection.count} 件 · `}{research?.number ? `研究 V${research.number}` : research?.status === "draft" ? "新研究 · 未编号" : scopedProject?.dataset_version_id ? "已绑定专利数据" : "尚未选择数据"}</span><span className="context-view-title" title={currentTitle}>{currentTitle}</span><button className={`workspace-scope-link ${view === "workbench" && currentTab === "scope" ? "active" : ""}`} disabled={contextLoading} aria-current={view === "workbench" && currentTab === "scope" ? "page" : undefined} onClick={() => openSection("scope")}><WorkspaceIcon name="scope" size={17} /><span>范围与目标</span></button></>}</div></header>
      <ErrorNotice error={projectsError || projectError || conversationError || researchError} />
      {!project && projectId ? <Empty title="正在读取项目" /> : view === "report" ? project ? <Report key={project.id} project={project} navigate={navigate} /> : <Empty title="先创建或选择一个项目" /> : contextLoading ? <Empty title={conversationError || researchError ? "无法读取研究上下文" : "正在读取研究上下文"}>{(conversationError || researchError) && <button className="text-button" onClick={() => refresh()}>重试</button>}</Empty> : view === "workbench" ? scopedProject ? <Workbench key={`${project.id}:${researchId || "project"}`} project={scopedProject} navigate={navigate} /> : <Empty title="先创建或选择一个项目" /> : <Chat key={`${scopedProject?.id || "welcome"}:${conversationId || "draft"}`} project={scopedProject} conversationId={conversationId} conversation={conversation} notices={management ? [] : notices.filter(item => unread.has(item.id) && item.conversation_id === conversationId)} markNoticesRead={markNoticesRead} navigate={navigate} />}
    </div></main>
    {noticesOpen && <ConversationNotifications items={notices} unread={unread} error={noticeError}
      loading={!noticeFeed} close={() => setNoticesOpen(false)} navigate={navigate} markRead={markNoticesRead} />}
    {deleteTarget && <Modal title="删除项目？" close={() => { if (!deleting) setDeleteTarget(undefined); }}><p>将永久删除项目 <strong>{deleteTarget.name}</strong> 及其全部历史对话、研究与报告版本、分析图表和项目资料。</p><p className="small muted">此操作无法恢复。共享专利数据集会保留，不影响其他项目。</p><ErrorNotice error={deleteError} /><div className="actions project-delete-actions"><button className="btn secondary" disabled={deleting} onClick={() => setDeleteTarget(undefined)}>取消</button><button className="btn danger" disabled={deleting} onClick={deleteProject}>{deleting ? "正在删除…" : "删除项目及全部成果"}</button></div></Modal>}
    {creating && <Modal title="新建研究项目" close={() => setCreating(false)}><form onSubmit={create}><label className="form-field">项目名称<input autoFocus value={name} maxLength={300} onChange={e => setName(e.target.value)} placeholder="例如：无人机技术导航研究" required /></label><p className="small muted">项目共享数据和资料，各轮研究分别保留范围、分析与报告。</p><ErrorNotice error={error} /><div className="actions"><button className="btn primary" disabled={busy}>创建项目</button><button type="button" className="btn secondary" onClick={() => setCreating(false)}>取消</button></div></form></Modal>}
  </div>;
}
