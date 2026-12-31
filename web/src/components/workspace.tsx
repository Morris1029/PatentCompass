"use client";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { mutate } from "swr";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { api, Json, Page, post, refresh, revalidate, listenForRefresh, useApi, useReportVersion } from "@/lib/api";
import { noticeInterval, projectInterval } from "@/lib/polling";
import { useStore } from "@/lib/store";
import { withResearchContext } from "@/lib/research";
import { Empty, ErrorNotice, Modal } from "./shared";
import Chat from "./chat";
import Workbench from "./workbench";
import Report from "./report";
import WorkspaceIcon from "./workspace-icon";
import { ArrowLeft, BookOpen, ChartNoAxesColumn, ChartSpline, Check, ChevronDown, Database, Files, FileText, Folder, FolderOpen, Folders,
  Globe, History, Layers, LayoutDashboard, Maximize2, Menu, MessagesSquare, Network, PanelLeft, PanelRight, Plus, Search, X } from "lucide-react";
import { CompassMark, ProjectArt, ProjectCovers } from "./project-art";
import type { CoverProject } from "@/lib/project-covers";
import ProjectLibrary from "./project-library";
import Management, { UserMenu } from "./management";
import { managementQuery } from "@/lib/management";
import ConversationNotifications, { type ConversationNoticeFeed } from "./conversation-notifications";

export type Navigate = (changes: Record<string, string | null>) => void;
const sections = [
  { tab: "overview", label: "研究概览", icon: LayoutDashboard, group: "项目" },
  { tab: "search", label: "专利检索", icon: Search },
  { tab: "data", label: "数据与范围", icon: Database },
  { tab: "topic", label: "主题分析", icon: Layers, group: "分析探索" },
  { tab: "evolution", label: "技术演化", icon: ChartSpline },
  { tab: "subjects", label: "竞争与地域", icon: Globe },
  { tab: "analysis", label: "态势分析", icon: ChartNoAxesColumn },
  { tab: "layout", label: "布局计划", icon: Network, group: "研究成果" },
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

function scopeLabel(scope?: Json) {
  return scope?.application_count ? `范围 V${scope.number} · ${scope.application_count.toLocaleString("zh-CN")} 件` : "范围待确定";
}

function ResearchSwitcher({ project, research, selected, onSelect }: {
  project: Json; research?: Json; selected?: string; onSelect: (id: string | null) => void;
}) {
  const menu = useRef<HTMLDetailsElement>(null);
  const [open, setOpen] = useState(false);
  const [cursors, setCursors] = useState<string[]>([]);
  const cursor = cursors.at(-1);
  const { data, error, mutate: retry } = useApi<Page>(open
    ? `/api/reports/${project.report_id}/research-versions${cursor ? "?cursor=" + encodeURIComponent(cursor) : ""}` : null);
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (menu.current && !menu.current.contains(event.target as Node)) menu.current.open = false;
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  const close = () => {
    if (menu.current) { menu.current.open = false; menu.current.querySelector("summary")?.focus(); }
  };
  const choose = (id: string | null) => { close(); onSelect(id); };
  const label = research?.number ? `研究 V${research.number}` : research?.status === "draft" ? "草稿研究" : selected ? "研究版本" : "项目范围";
  return <details ref={menu} className="pc-research-switch" onToggle={event => {
    setOpen(event.currentTarget.open);
    if (!event.currentTarget.open) setCursors([]);
  }} onKeyDown={event => { if (event.key === "Escape") close(); }}
    onBlur={event => { if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false; }}>
    <summary aria-label={`切换研究版本，正在查看${label}`} title="切换研究版本">{label}<ChevronDown size={14} /></summary>
    {open && <div className="pc-research-menu">
      <strong>研究版本</strong><small>切换版本不会替换项目已采用的报告。</small>
      <div className="pc-research-options">
        {data?.items.map(item => <button key={item.id} title={item.title} aria-current={item.id === selected ? "true" : undefined}
          onClick={() => choose(item.id)}>
          <span>研究 V{item.number}<small>{item.id === project.current_research_id ? "当前采用" : "历史研究"}</small></span>
          <small>{scopeLabel(item.context?.scope)}{item.title && ` · ${item.title}`}</small>
          {item.id === selected && <Check size={17} />}
        </button>)}
        {!data && (error ? <button className="text-button" onClick={() => retry()}>读取失败，点击重试</button> : <p>正在读取研究版本…</p>)}
        {data && !data.items.length && <p>暂无已发布的研究版本</p>}
      </div>
      {(cursor || data?.next_cursor) && <div className="pc-research-pages">
        {cursor && <button onClick={() => setCursors(cursors.slice(0, -1))}>上一页</button>}
        {data?.next_cursor && <button onClick={() => setCursors([...cursors, data.next_cursor!])}>下一页</button>}
      </div>}
      <button aria-current={!selected ? "true" : undefined} onClick={() => choose(null)}>
        <span>{selected ? "返回项目范围" : "项目范围"}</span><small>{scopeLabel(project.scope)}</small>
        {!selected && <Check size={17} />}
      </button>
    </div>}
  </details>;
}

function RecentHome({ projects, navigate, library, markRead }: {
  projects: Json[]; navigate: Navigate; library: () => void; markRead: (ids: string[]) => void;
}) {
  // The directory response has no scope. Only fetch details for the three visible cards.
  const url = (i: number) => projects[i] ? `/api/projects/${projects[i].id}` : null;
  const details = [useApi(url(0)).data, useApi(url(1)).data, useApi(url(2)).data];
  return <Chat projects={projects.slice(0, 3).map((item, i) => details[i] || item)}
    onLibrary={library} navigate={navigate} conversationId={null} notices={[]} markNoticesRead={markRead} />;
}

type AssistantTarget = { project: string; research?: string; conversation: string | null };
function ResearchAssistant({ target, project, navigate, close, openHistory, notices, markRead, ask }: {
  target: AssistantTarget; project: Json; navigate: Navigate; close: () => void; openHistory: () => void;
  notices: ConversationNoticeFeed["items"]; markRead: (ids: string[]) => void; ask: (id: string | null) => void;
}) {
  const id = target.conversation;
  const { data: thread, error } = useApi(id ? `/api/conversations/${id}` : null);
  const pane = useRef<HTMLElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    pane.current?.querySelector<HTMLButtonElement>("[aria-label='关闭研究助手']")?.focus({ preventScroll: true });
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented && !document.querySelector("dialog[open]")) close();
    };
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("keydown", escape);
      previous?.focus({ preventScroll: true });
    };
  }, []);
  const expand = () => navigate({ view: "chat", conversation: id, research: thread?.research_id || null, message: null, version: null, diff: null, anchor: null });
  const chatNavigate: Navigate = changes => {
    if (!id && changes.view === "chat" && changes.project === project.id && changes.conversation) ask(changes.conversation);
    else navigate({ conversation: id, research: thread?.research_id || null, ...changes });
  };
  return <aside ref={pane} aria-label="研究助手" className="pc-assistant">
    <header><CompassMark size={24} /><strong>研究助手</strong>
      <button title="历史对话" aria-label="历史对话" onClick={openHistory}><History size={18} /></button>
      <button title="在完整对话中打开" aria-label="在完整对话中打开" onClick={expand}><Maximize2 size={17} /></button>
      <button title="关闭研究助手" aria-label="关闭研究助手" onClick={close}><X size={19} /></button>
    </header>
    <div className="companion-body"><ErrorNotice error={error} />
      {!error && (id && !thread ? <p className="small muted">正在读取对话…</p>
        : thread && (thread.project_id !== project.id || (target.research && thread.research_id !== target.research))
          ? <Empty title="此对话不属于当前研究" />
        : <Chat companion key={id || "draft"} project={withResearchContext(project, thread?.research, thread?.context)}
          conversationId={id} conversation={thread} notices={notices.filter(n => n.conversation_id === id)}
          markNoticesRead={markRead} navigate={chatNavigate} />)}
    </div>
  </aside>;
}


function revealCurrentThread(container: HTMLElement | null) {
  container?.querySelector(".pc-thread[aria-current]")?.scrollIntoView({ block: "nearest" });
}

function HistoryList({ projectId, page, error, currentId, collapsed, renderThread }: {
  projectId: string; page?: Page; error?: unknown; currentId: string | null; collapsed: boolean; renderThread: (item: Json) => React.ReactNode;
}) {
  const [search, setSearch] = useState("");
  const [older, setOlder] = useState<Page>();
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const list = useRef<HTMLElement>(null);
  const cursor = (older || page)?.next_cursor;
  const loadOlder = async () => {
    if (!cursor || loading) return;
    setLoading(true); setFailed(false);
    try {
      const next = await api<Page>(`/api/projects/${projectId}/conversations?limit=200&cursor=${encodeURIComponent(cursor)}`);
      setOlder({ ...next, items: [...(older?.items || []), ...next.items] });
    } catch { setFailed(true); } finally { setLoading(false); }
  };
  const term = search.trim().toLowerCase();
  useEffect(() => { if (!currentId) setSearch(""); }, [currentId]);
  useEffect(() => {
    if (!collapsed && !term) revealCurrentThread(list.current);
  }, [currentId, collapsed, term, page?.items.length]);
  if (collapsed) return null;

  const groups = new Map<string, Json[]>();
  const now = new Date();
  const midnight = (daysAgo: number) => new Date(now.getFullYear(), now.getMonth(), now.getDate() - daysAgo).getTime();
  const today = midnight(0), yesterday = midnight(1), week = midnight(6);
  for (const item of [...(page?.items || []), ...(older?.items || [])]) {
    if (!(item.title || "未命名对话").toLowerCase().includes(term)) continue;
    const created = Date.parse(item.created_at);
    const label = created >= today ? "今天" : created >= yesterday ? "昨天" : created >= week ? "近 7 天" : "更早";
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label)!.push(item);
  }
  return <>
    <label className="pc-library-search"><Search size={17} />
      <input type="search" aria-label="搜索本项目对话" placeholder="搜索对话" value={search} onChange={e => setSearch(e.target.value)} />
    </label>
    <nav ref={list} className="pc-rail-nav" aria-label="本项目对话">
      {Array.from(groups, ([label, threads]) => <section key={label}><h2>{label}</h2>{threads.map(renderThread)}</section>)}
      {!page && <p className="small muted">{error ? "读取对话失败" : "正在读取对话…"}</p>}
      {page && !groups.size && <p className="small muted">{term ? "没有匹配的对话" : "暂无历史对话"}</p>}
      {cursor && <button className="text-button" disabled={loading} onClick={loadOlder}>
        {loading ? "正在读取…" : failed ? "读取失败，点击重试" : "加载更早的对话"}
      </button>}
    </nav>
  </>;
}

export default function Workspace() {
  const query = useSearchParams(); const router = useRouter(); const pathname = usePathname();
  const projectId = query.get("project"); const conversationId = query.get("conversation"); const view = query.get("view") || "chat";
  const management = query.has("management");
  const { data: projects, error: projectsError } = useApi<Page<Json & CoverProject>>("/api/projects?limit=200");
  const { data: project, error: projectError } = useApi<Json>(projectId ? `/api/projects/${projectId}` : null, projectInterval);
  const { data: conversations, error: historyError } = useApi<Page>(projectId ? `/api/projects/${projectId}/conversations?limit=200` : null);
  const { data: conversation, error: conversationError } = useApi(conversationId ? `/api/conversations/${conversationId}` : null);
  const { data: noticeFeed, error: noticeError } = useApi<ConversationNoticeFeed>("/api/conversation-notifications", noticeInterval);
  const { data: selectedRevision } = useReportVersion(project?.report_id, view === "report" ? query.get("version") : null);
  const currentTab = query.get("tab") || "overview";
  const requestedResearch = view === "chat" ? (conversationId ? conversation?.research_id : undefined)
    : view === "report" ? selectedRevision?.research_id || query.get("research") || project?.current_research_id
    : query.get("research") || undefined;
  // Only result pages may inherit the adopted research. Project edits and linked snapshots keep their own scope.
  const autoResearch = view === "workbench" && !requestedResearch && !project?.current_analysis_id && query.get("scope") !== "project"
    && ["overview", "analysis", "layout", "topic", "evolution", "subjects"].includes(currentTab)
    && !["analysis_id", "classId", "set", "job", "exploratory"].some(key => query.get(key))
    ? project?.current_research_id : undefined;
  const lookupId = requestedResearch || autoResearch;
  const { data: loadedResearch, error: researchError } = useApi(lookupId ? `/api/research-versions/${lookupId}` : null);
  const researchContext = loadedResearch?.context;
  const differentDataset = project && researchContext && researchContext.dataset_version_id !== project.dataset_version_id;
  const differentScope = project && researchContext && (differentDataset || researchContext.scope_version_id !== project.scope_version_id);
  const researchId = requestedResearch || (researchContext?.current_analysis_id && !differentScope ? autoResearch : undefined);
  const research = researchId ? loadedResearch : undefined;
  const context = research?.context || (conversation?.research_id === researchId ? conversation?.context : undefined);
  const scopedProject = project && withResearchContext(project, research || (conversation?.research_id === researchId ? conversation?.research : undefined), context);
  const contextLoading = (!!conversationId && !conversation) || (!!researchId && !context) || (!!autoResearch && !loadedResearch && !researchError);
  const collapsed = useStore(s => s.collapsed); const collapse = useStore(s => s.collapse);
  const historyCollapsed = useStore(s => s.historyCollapsed);
  const toggleHistory = useStore(s => s.toggleHistory);
  const [narrow, setNarrow] = useState(false);
  const historyDrawer = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const screen = window.matchMedia("(max-width: 980px)");
    const update = () => setNarrow(screen.matches);
    update(); screen.addEventListener("change", update);
    return () => screen.removeEventListener("change", update);
  }, []);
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
  const previousFeed = useRef<ConversationNoticeFeed | undefined>(undefined);
  const previousProject = useRef<{ id: string; signature: string } | undefined>(undefined);
  useEffect(() => { useStore.persist.rehydrate(); }, []);
  useEffect(listenForRefresh, []);
  useEffect(() => {
    if (!noticeFeed) return;
    useStore.getState().initializeNotices(noticeFeed.observed_at);
    const previous = previousFeed.current;
    previousFeed.current = noticeFeed;
    if (!previous) return;
    const previousIds = new Set(previous.items.map(item => item.id));
    const currentIds = new Set(noticeFeed.items.map(item => item.id));
    const changed = new Set([
      ...noticeFeed.items.filter(item => !previousIds.has(item.id)).map(item => item.conversation_id),
      ...previous.items.filter(item => !currentIds.has(item.id)).map(item => item.conversation_id),
      ...noticeFeed.running_conversation_ids.filter(id => !previous.running_conversation_ids.includes(id)),
      ...previous.running_conversation_ids.filter(id => !noticeFeed.running_conversation_ids.includes(id)),
    ]);
    if (!changed.size) return;
    const paths = [...changed].map(id => `/api/conversations/${id}`);
    paths.push("/api/projects?limit=200");
    if (projectId) paths.push(`/api/projects/${projectId}`);
    if (researchId) paths.push(`/api/research-versions/${researchId}`);
    if (project?.report_id) paths.push(`/api/reports/${project.report_id}`);
    void revalidate(paths);
  }, [noticeFeed, projectId, researchId, project?.report_id]);
  useEffect(() => {
    if (!project) return;
    const state = { id: project.id, signature: JSON.stringify([project.revision, project.scope_version_id, project.dataset_version_id,
      project.current_analysis_id, project.current_report_version_id, project.current_research_id, project.last_conversation_id, project.active_runs]) };
    const previous = previousProject.current;
    previousProject.current = state;
    if (!previous || previous.id !== state.id || previous.signature === state.signature) return;
    const paths = ["/api/projects?limit=200", `/api/projects/${project.id}/conversations`, `/api/projects/${project.id}/analysis`,
      `/api/projects/${project.id}/explore`, `/api/projects/${project.id}/materials`, "/api/datasets", "/api/exploration/versions"];
    if (conversationId) paths.push(`/api/conversations/${conversationId}`);
    if (researchId) paths.push(`/api/research-versions/${researchId}`);
    if (project.report_id) paths.push(`/api/reports/${project.report_id}`);
    void revalidate(paths);
  }, [project, conversationId, researchId]);
  useEffect(() => {
    if (!mobile) return;
    const previous = document.activeElement as HTMLElement;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const desktop = window.matchMedia("(min-width: 861px)");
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
    if (changes.project !== undefined || changes.research || (changes.view && changes.view !== "workbench")) next.delete("scope");
    const changingResearch = changes.scope !== undefined || (changes.research !== undefined && changes.research !== query.get("research"));
    if (autoResearch && researchId && !changingResearch && changes.project === undefined && !changes.view &&
        (changes.analysis_id || changes.classId || changes.set || changes.job)) next.set("research", researchId);
    if (changes.project !== undefined && changes.project !== projectId) {
      for (const key of ["conversation", "research", "message", "version", "diff", "anchor", "analysis_id", "patent", "chart_id", "tab", "analysis"]) next.delete(key);
    }
    if (changes.conversation !== undefined && changes.conversation !== conversationId) { next.delete("message"); if (changes.research === undefined) next.delete("research"); }
    if (changingResearch) for (const key of ["version", "diff", "anchor", "message", "analysis_id", "patent", "chart_id", "analysis"]) next.delete(key);
    if (changes.view !== undefined && changes.view !== view) { next.delete("message"); next.delete("anchor"); }
    if ((changes.project !== undefined && changes.project !== projectId) || changingResearch ||
        (changes.tab && !["search", "topic", "evolution", "subjects"].includes(changes.tab))) {
      for (const key of ["set", "classId", "dim", "group", "year", "within", "pg", "job", "focusId", "sourceTab", "searchScope", "searchDataset", "exploratory"]) next.delete(key);
    }
    Object.entries(changes).forEach(([key, val]) => val === null ? next.delete(key) : next.set(key, val));
    if (switcher.current) switcher.current.open = false;
    historyDrawer.current?.close();
    setPanel(undefined);
    if (changes.view !== undefined || changes.project !== undefined) setAssistant(undefined);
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
    try { const result = await post("/api/projects", { name: name.trim(), scope: {} }); await refresh("/api/projects?limit=200"); setCreating(false); setName(""); navigate({ project: result.id, conversation: null, view: "chat", version: null, anchor: null }); }
    catch (e) { setError(e); } finally { setBusy(false); }
  };
  const switchResearch = (id: string | null) => navigate({ research: id, scope: id ? null : "project", conversation: null });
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
    if(tab==="search"){
      navigate({view:"workbench",research:requestedResearch||null,tab,analysis:null,analysis_id:null,version:null,diff:null,
        set:null,classId:null,dim:null,group:null,year:null,within:null,pg:null,job:null,focusId:null,sourceTab:null,searchScope:"dataset",searchDataset:null,exploratory:null});
      return;
    }
    if(["topic","evolution","subjects"].includes(tab)&&(query.get("tab")==="search"||query.get("exploratory")==="1")){
      navigate({view:"workbench",research:researchId||null,tab,analysis:null,analysis_id:null,version:null,diff:null,
        set:null,classId:null,dim:null,group:null,year:null,within:null,pg:null,job:null,focusId:null,sourceTab:null,searchScope:null,searchDataset:null,exploratory:null});
      return;
    }
    const subjectChange = (tab === "subjects") !== ["applicants", "countries", "provinces", "cities", "offices"].includes(query.get("dim") || "");
    const resetGroup: Record<string,string|null> = subjectChange ? { dim: null, group: null, year: null } : {};
    if (view !== "workbench") navigate({ view: "workbench", research: researchId || null, tab, analysis: null, version: null, diff: null,
      ...(view === "chat" ? {set:null,classId:null,analysis_id:null,group:null,year:null,within:null,pg:null,job:null} : {}) });
    else if (["analysis", "layout"].includes(tab) && query.get("classId")) navigate({tab, analysis_id:query.get("classId"), analysis:"technology"});
    else if (["topic", "evolution", "subjects"].includes(tab)) navigate({ tab, within: null, pg: null, focusId: null, ...resetGroup });
    else navigate({ tab });
  };
  const items = projects?.items || [];
  const [panel, setPanel] = useState<"search" | "history">();
  const [filter, setFilter] = useState("");
  const [assistant, setAssistant] = useState<AssistantTarget>();
  const [openingThread, setOpeningThread] = useState(false);
  const [threadError, setThreadError] = useState<unknown>();
  const switcher = useRef<HTMLDetailsElement>(null);
  const show = (name: typeof panel) => { setFilter(""); setMobile(false); setPanel(name); };
  const ask = (id: string | null) => {
    if (projectId) setAssistant({ project: projectId, research: researchId, conversation: id });
  };
  const inProject = !!projectId && !["projects", "reports"].includes(view);
  const side = !management && view !== "chat" && assistant?.project === projectId && assistant?.research === researchId ? assistant : undefined;
  const linkedConversation = researchId ? scopedProject?.main_conversation_id
    : conversationId && !conversation?.research_id ? conversationId : conversations?.items.find(item => !item.research_id)?.id || null;
  const goHome = () => navigate({ project: null, conversation: null, view: "chat", research: null, tab: null });
  const library = (reports = false) => navigate({ project: null, conversation: null, research: null, view: reports ? "reports" : "projects", tab: null });
  const openProject = (item: Json) => navigate({ project: item.id, conversation: null, research: null, view: "workbench", tab: "overview", version: null, diff: null, anchor: null });
  const openChat = (id: string | null, owner = projectId) => navigate({ project: owner, conversation: id, research: null,
    view: "chat", version: null, diff: null, anchor: null, message: null });
  const resume = async (inPane: boolean) => {
    if (inPane && side) { setAssistant(undefined); return; }
    if (openingThread || contextLoading) return;
    const destination = window.location.href;
    setThreadError(undefined);
    try {
      let id = side ? side.conversation : linkedConversation;
      if (!id && researchId) {
        setOpeningThread(true);
        id = (await post(`/api/research-versions/${researchId}/conversation`)).conversation_id;
        if (window.location.href !== destination) return;
        void mutate(`/api/research-versions/${researchId}`);
        void mutate(`/api/projects/${projectId}/conversations?limit=200`);
      }
      if (inPane) ask(id); else openChat(id);
    } catch (failure) { if (window.location.href === destination) setThreadError(failure); }
    finally { setOpeningThread(false); }
  };
  const openThread = (item: Json) => {
    show(undefined);
    if (side && (item.research_id || null) === (researchId || null) && item.project_id === projectId) ask(item.id);
    else openChat(item.id, item.project_id);
  };
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k" && !document.querySelector("dialog[open]")) {
        event.preventDefault(); show("search");
      }
      if (event.key === "Escape" && switcher.current?.open) {
        switcher.current.open = false; switcher.current.querySelector("summary")?.focus();
      }
    };
    const outside = (event: PointerEvent) => {
      if (switcher.current?.open && !switcher.current.contains(event.target as Node) && !(event.target as HTMLElement).closest(".project-menu"))
        switcher.current.open = false;
    };
    document.addEventListener("keydown", key); document.addEventListener("pointerdown", outside);
    return () => { document.removeEventListener("keydown", key); document.removeEventListener("pointerdown", outside); };
  }, []);
  useEffect(() => { setAssistant(undefined); setThreadError(undefined); }, [projectId, researchId, view]);
  const recent = [...new Map(notices.slice().reverse().map(n => [n.conversation_id, {
    id: n.conversation_id, title: n.conversation_title, project_id: n.project_id, project_name: n.project_name, created_at: n.created_at
  }])).values()].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const history = conversations?.items || [];
  const term = filter.trim().toLowerCase();
  const filteredItems = items.filter(item => item.name.toLowerCase().includes(term));
  const filteredThreads = (panel === "history" ? history : [...new Map([...recent, ...history].map(t => [t.id, t])).values()])
    .filter(t => (t.title || "").toLowerCase().includes(term));
  const threadButton = (item: Json) => <button className="pc-thread" key={item.id} title={item.title || "未命名对话"}
    aria-current={item.id === (side?.conversation || conversationId) ? "page" : undefined} onClick={() => openThread(item)}>
    <span>{item.title || "未命名对话"}</span>
    {running.has(item.id) && <i className="conversation-running" role="img" aria-label="正在运行" />}
    {unreadConversations.has(item.id) && <i className="conversation-unread" role="img" aria-label="未读" />}
    {item.is_main && <small>{item.research_number ? `V${item.research_number}` : "新研究"}</small>}
  </button>;
  const projectEntry = (item: Json) => <div key={item.id} className="project-heading">
    <button className="pc-project-name" title={item.name} aria-current={item.id === projectId ? "true" : undefined} onClick={() => openProject(item)}>
      <Folder size={17} /><span>{item.name}</span>
    </button><ProjectMenu project={item} onDelete={requestDelete} />
  </div>;
  const chatSection = <div className="pc-chat-entry">
    <button className="pc-nav" aria-current={view === "chat" && !management ? "page" : undefined}
      title="研究对话" disabled={!project || contextLoading || openingThread} onClick={() => resume(false)}>
      <MessagesSquare size={19} /><span>研究对话</span>
    </button>
    <button title="新建对话" aria-label="新建对话" onClick={draft}><Plus size={17} /></button>
  </div>;
  const datasetId = researchId ? context?.dataset_version_id : project?.dataset_version_id;
  const scope = scopedProject?.scope;
  const { data: databases } = useApi<Page>(datasetId ? "/api/exploration/versions" : null);
  const database = databases?.items.find(item => item.id === datasetId);
  const compact = !narrow && historyCollapsed;
  const historyToggle = compact ? "展开对话历史" : "收起对话历史";
  const historyRail = projectId && view === "chat" && !management && <aside className="pc-chat-history" aria-label="历史对话" data-collapsed={compact}>
    <div className="pc-brand">
      {!compact && <strong>历史对话</strong>}
      {narrow ? <button aria-label="关闭对话历史" onClick={() => historyDrawer.current?.close()}><X size={20} /></button>
        : <button aria-label={historyToggle} title={historyToggle} aria-expanded={!compact} onClick={toggleHistory}><PanelRight size={18} /></button>}
    </div>
    <button className="pc-nav pc-new" aria-label="新对话" title="新对话" onClick={draft}><Plus size={20} />{!compact && <span>新对话</span>}</button>
    <HistoryList key={`${projectId}:${conversations?.next_cursor || ""}`} projectId={projectId} page={conversations} error={historyError}
      currentId={conversationId} collapsed={compact} renderThread={threadButton} />
  </aside>;
  return <div className={`pc-v2 ${collapsed ? "sidebar-is-collapsed" : ""} ${mobile ? "mobile-sidebar-open" : ""} ${side ? "assistant-open" : ""} workspace-view-${management ? "management" : view}`}>
    <button className="pc-mobile-nav" onClick={() => setMobile(true)} aria-label="打开项目导航" aria-expanded={mobile}>
      <Menu size={21} />{!inProject && !management && <strong>专利导航</strong>}
      {unread.size > 0 && <span className="conversation-unread" aria-label="有未读通知" />}
    </button>
    {mobile && <button className="sidebar-backdrop" onClick={() => setMobile(false)} aria-label="关闭项目导航" />}
    <aside ref={sidebar} className="pc-rail" aria-label="工作台导航" onKeyDown={e => {
      if (e.key === "Escape") setMobile(false);
      if (mobile && e.key === "Tab") {
        const buttons = Array.from(sidebar.current?.querySelectorAll<HTMLElement>("button,a") || []).filter(item => item.offsetParent !== null);
        const first = buttons[0], last = buttons.at(-1);
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); }
      }
    }}>
      <div className="pc-brand">
        <a href="/" aria-label="专利导航首页"><CompassMark /><strong>专利导航</strong></a>
        <button className="pc-collapse" onClick={collapse} title={collapsed ? "展开侧栏" : "收起侧栏"} aria-label={collapsed ? "展开侧栏" : "收起侧栏"} aria-expanded={!collapsed}><PanelLeft size={18} /></button>
        <button className="mobile-close" onClick={() => setMobile(false)} aria-label="关闭导航"><X size={20} /></button>
      </div>
      <nav className="pc-rail-nav" aria-label={inProject ? "项目导航" : "研究工作台"}>
        {!inProject ? <>
          <button className="pc-nav pc-new" title="新建研究" onClick={() => {
            if (view === "chat" && !management) { setMobile(false); document.querySelector<HTMLTextAreaElement>(".chat-home textarea")?.focus(); }
            else goHome();
          }}><Plus size={20} /><span>新建研究</span></button>
          <button className="pc-nav" title="搜索" onClick={() => show("search")}><Search size={19} /><span>搜索</span><kbd>Ctrl K</kbd></button>
          <button className="pc-nav" title="我的项目" aria-current={view === "projects" ? "page" : undefined} onClick={() => library()}><Folders size={19} /><span>我的项目</span></button>
          <button className="pc-nav" title="报告库" aria-current={view === "reports" ? "page" : undefined} onClick={() => library(true)}><Files size={19} /><span>报告库</span></button>
          {!!items.length && <div className="pc-recent"><hr /><h2>近期项目</h2>{items.slice(0, 3).map(projectEntry)}</div>}
          {!!recent.length && <div className="pc-recent"><h2>最近对话</h2>{recent.slice(0, 8).map(threadButton)}</div>}
        </> : <>
          <button className="pc-nav pc-back" title="返回工作台" onClick={goHome}><ArrowLeft size={19} /><span>返回工作台</span></button>
          <hr />
          {sections.map(({ tab, label, icon: Icon, group }) => <div key={tab}>
            {group && <h2>{group}</h2>}
            <button className="pc-nav" title={label} disabled={!project || contextLoading} aria-label={label}
              aria-current={!management && view === "workbench" && (currentTab === tab || tab === "data" && currentTab === "scope") ? "page" : undefined}
              onClick={() => openSection(tab)}><Icon size={19} /><span>{label}</span></button>
            {tab === "overview" && chatSection}
          </div>)}
          <button className="pc-nav" title="导航报告" aria-label="导航报告" disabled={!project}
            aria-current={!management && view === "report" ? "page" : undefined}
            onClick={() => navigate({ view: "report", research: view === "workbench" ? researchId || null : null, conversation: null, version: null, diff: null, anchor: null, message: null })}>
            <FileText size={19} /><span>导航报告</span>
          </button>
        </>}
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
    <main className="workspace-main">
      {management && <Management search={new URLSearchParams(query.toString())} go={manage} projects={projects} />}
      <div className="workspace-business" hidden={management}>
        <header className={`pc-topbar ${inProject ? "" : "pc-home-header"}`}>
          {!inProject ? <a className="pc-help" href="/guide" target="_blank" rel="noopener" title="在新标签页打开使用指南"><BookOpen size={17} />使用指南</a> : <>
            <details className="pc-switch" ref={switcher}>
              <summary title={project?.name || "切换项目"}><FolderOpen size={18} /><span>{project?.name || "读取项目中…"}</span><ChevronDown size={15} /></summary>
              <div className="pc-switch-menu">
                <button onClick={() => { if (switcher.current) switcher.current.open = false; show("search"); }}><Search size={17} />搜索项目与对话</button>
                <div>{items.map(projectEntry)}</div>
                <button onClick={() => library()}><Folders size={17} />全部项目</button>
              </div>
            </details>
            {view === "workbench" && project?.report_id && (project.current_research_id || researchId)
              ? <ResearchSwitcher key={project.report_id} project={project} research={research} selected={researchId} onSelect={switchResearch} />
              : research?.number && <span className="pc-version">研究 V{research.number}</span>}
            <span className="pc-spacer" />
            {!contextLoading && project && <span className="pc-version" title={datasetId ? [database?.name, datasetId].filter(Boolean).join(" · ") : undefined}>
              {database ? `检索库 ${database.total.toLocaleString("zh-CN")} 件` : datasetId ? "检索库 " + String(datasetId).slice(0, 8) : "待选检索库"}
            </span>}
              {view !== "report" && <button className="btn secondary pc-report-entry" disabled={!project || contextLoading}
                title={researchId ? "查看本研究的导航报告" : "查看项目导航报告"} aria-label="查看导航报告"
                onClick={() => navigate({ view: "report", research: researchId || null, conversation: null, version: null, diff: null, anchor: null, message: null, tab: null })}>
                <FileText size={16} /><span>查看报告</span>
              </button>}
              <button className="pc-scope" title="范围与目标" disabled={!project || contextLoading} onClick={() => openSection("scope")}>
              <Database size={16} />{requestedResearch ? "本研究范围" : "项目范围"} · {contextLoading || !project ? "读取中" :
                scope?.application_count ? `V${scope.number} · ${scope.status === "all" ? "全库 " : ""}${scope.application_count.toLocaleString("zh-CN")} 件` : "待确定"}
            </button>
            {view === "chat" ? narrow && <button className="pc-history-trigger" aria-label="展开对话历史" title="展开对话历史" aria-haspopup="dialog"
              onClick={() => { historyDrawer.current?.showModal(); revealCurrentThread(historyDrawer.current); }}><PanelRight size={19} /></button>
              : <button className="btn pc-ask" disabled={!project || contextLoading || openingThread} aria-expanded={!!side}
              onClick={() => resume(true)}><MessagesSquare size={17} />问助手</button>}
          </>}
        </header>
        <ErrorNotice error={projectsError || projectError || conversationError || (view !== "report" && researchError) || threadError} />
        {view === "workbench" && differentScope && loadedResearch?.number && <div className="pc-scope-difference">
          <span>{researchId ? "正在查看" : "已采用的"}研究 V{loadedResearch.number}（{scopeLabel(researchContext.scope)}）与当前项目（{scopeLabel(project.scope)}）的{differentDataset ? "数据版本" : "研究范围"}不同。</span>
          {researchId ? <button onClick={() => switchResearch(null)}>返回项目范围</button>
            : <button onClick={() => switchResearch(loadedResearch.id)}>查看研究 V{loadedResearch.number} 成果</button>}
        </div>}
        <ProjectCovers projects={items}>
          {view === "projects" || view === "reports" ? <ProjectLibrary key={view} items={items} reports={view === "reports"} navigate={navigate}
            create={() => setCreating(true)} actions={item => <ProjectMenu project={item} onDelete={requestDelete} />} />
            : !project && projectId ? <Empty title="正在读取项目" />
            : conversation?.project_id && conversation.project_id !== projectId ? <Empty title="此对话不属于当前项目"><button className="btn secondary" onClick={draft}>返回项目对话</button></Empty>
            : view === "report" ? project ? <Report key={project.id} project={project} navigate={navigate} ask={ask} /> : <Empty title="先创建或选择一个项目" />
            : contextLoading ? <Empty title={conversationError || researchError ? "无法读取研究上下文" : "正在读取研究上下文"}>{(conversationError || researchError) && <button className="text-button" onClick={() => refresh()}>重试</button>}</Empty>
            : view === "workbench" ? scopedProject ? <Workbench key={`${project.id}:${researchId || "project"}`} project={scopedProject}
              scopeTarget={requestedResearch ? scopedProject : project}
              overviewArt={<ProjectArt id={project.id} name={project.name} />} ask={ask} navigate={navigate} /> : <Empty title="先创建或选择一个项目" />
            : !project ? <RecentHome projects={items} navigate={navigate} library={library} markRead={markNoticesRead} />
            : <Chat key={`${project.id}:${conversationId || "draft"}`} project={scopedProject} conversationId={conversationId} conversation={conversation}
              notices={management ? [] : notices.filter(item => unread.has(item.id) && item.conversation_id === conversationId)} markNoticesRead={markNoticesRead} navigate={navigate} />}
        </ProjectCovers>
        {narrow && historyRail ? <dialog className="pc-history-drawer" aria-label="历史对话" ref={historyDrawer}
          onClick={event => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
          {historyRail}
        </dialog> : historyRail}
      </div>
      {side && project && <ResearchAssistant target={side} project={project} close={() => setAssistant(undefined)} ask={ask}
        navigate={navigate} openHistory={() => show("history")} notices={notices.filter(n => unread.has(n.id))} markRead={markNoticesRead} />}
    </main>
    {(panel === "search" || panel === "history") && <Modal title={panel === "history" ? "历史对话" : "搜索项目与最近对话"} close={() => show(undefined)}>
      <label className="pc-library-search"><Search size={18} /><input type="search" autoFocus placeholder={panel === "history" ? "查找本项目的对话" : "输入项目名或对话关键词"}
        value={filter} onChange={e => setFilter(e.target.value)} /></label>
      <div className="pc-matches">
        {panel === "search" && <><h3>项目</h3>{filteredItems.map(item => <button key={item.id} onClick={() => openProject(item)}><Folder size={17} /><span>{item.name}</span></button>)}</>}
        <h3>{panel === "history" ? "项目对话" : "最近对话"}</h3>
        {filteredThreads.length ? filteredThreads.map(threadButton) : <p className="small muted">暂无匹配的对话</p>}
      </div>
      {panel === "history" && <button className="btn primary" onClick={draft}><Plus size={16} />新建对话</button>}
    </Modal>}
    {noticesOpen && <ConversationNotifications items={notices} unread={unread} error={noticeError}
      loading={!noticeFeed} close={() => setNoticesOpen(false)} navigate={navigate} markRead={markNoticesRead} />}
    {deleteTarget && <Modal title="删除项目？" close={() => { if (!deleting) setDeleteTarget(undefined); }}><p>将永久删除项目 <strong>{deleteTarget.name}</strong> 及其全部历史对话、研究与报告版本、分析图表和项目资料。</p><p className="small muted">此操作无法恢复。共享专利数据集会保留，不影响其他项目。</p><ErrorNotice error={deleteError} /><div className="actions project-delete-actions"><button className="btn secondary" disabled={deleting} onClick={() => setDeleteTarget(undefined)}>取消</button><button className="btn danger" disabled={deleting} onClick={deleteProject}>{deleting ? "正在删除…" : "删除项目及全部成果"}</button></div></Modal>}
    {creating && <Modal title="新建研究项目" close={() => setCreating(false)}><form onSubmit={create}><label className="form-field">项目名称<input autoFocus value={name} maxLength={300} onChange={e => setName(e.target.value)} placeholder="例如：无人机技术导航研究" required /></label><p className="small muted">项目共享数据和资料，各轮研究分别保留范围、分析与报告。</p><ErrorNotice error={error} /><div className="actions"><button className="btn primary" disabled={busy}>创建项目</button><button type="button" className="btn secondary" onClick={() => setCreating(false)}>取消</button></div></form></Modal>}
  </div>;
}
