"use client";
import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import { api, Json, Page, statusLabel, useApi } from "@/lib/api";
import { activeRunInterval, managementTabs, skillNames, taskName } from "@/lib/management";
import { Empty, ErrorNotice, Modal } from "./shared";
import WorkspaceIcon from "./workspace-icon";

type Go = (changes: Record<string, string | null>) => void;
const configurationPath = "/api/management/configuration";
const configOptions = { revalidateOnFocus: false, errorRetryCount: 1 };
const stamp = (value?: string) => value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "未记录";
const show = (value: unknown) => JSON.stringify(value, null, 2);

export function UserMenu({ openManagement }: { openManagement: () => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const item = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    item.current?.focus();
    const outside = (event: PointerEvent) => { if (!ref.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  return <div className="account-control" ref={ref} onKeyDown={event => {
    if (event.key === "Escape") { event.stopPropagation(); setOpen(false); trigger.current?.focus(); }
    if (open && ["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) { event.preventDefault(); item.current?.focus(); }
    if (event.key === "Tab") setOpen(false);
  }}>
    <button ref={trigger} className="account-trigger" aria-label="测试账号菜单" aria-haspopup="menu" aria-expanded={open}
      title="测试账号" onClick={() => setOpen(value => !value)} onKeyDown={event => {
        if (["ArrowUp", "ArrowDown"].includes(event.key)) { event.preventDefault(); setOpen(true); }
      }}>
      <span className="account-avatar" aria-hidden="true"><WorkspaceIcon name="user" size={20} /></span>
      <span className="account-label">测试账号</span>
      <span className="account-chevron"><WorkspaceIcon name="chevron" size={15} /></span>
    </button>
    {open && <div className="account-menu" role="menu" aria-label="用户菜单">
      <button ref={item} role="menuitem" onClick={() => { setOpen(false); openManagement(); }}>
        <WorkspaceIcon name="activity" size={18} />查看运行状况<WorkspaceIcon name="chevron" size={15} />
      </button>
    </div>}
  </div>;
}

function DocumentView({ title, value }: { title: string; value?: Json | null }) {
  const [copied, setCopied] = useState("");
  useEffect(() => {
    if (!copied) return;
    const timeout = setTimeout(() => setCopied(""), 2400);
    return () => clearTimeout(timeout);
  }, [copied]);
  return <section className="management-card document-card"><div className="management-card-heading"><h3>{title}</h3>{value && <button className="pc-link" aria-live="polite" onClick={async () => { try { await navigator.clipboard.writeText(value.content); setCopied("已复制"); } catch { setCopied("复制失败，请选择原文复制"); } }}>{copied || "复制原文"}</button>}</div>{value ? <><details className="document-origin"><summary>来源与校验信息</summary><p className="management-source">{value.source}</p><p className="management-hash">SHA-256 {value.sha256}</p></details><pre className="management-code" tabIndex={0}>{value.content}</pre></> : <p className="muted">未记录</p>}</section>;
}

function Tools({ configuration, scope, go }: { configuration: Json; scope: string; go: Go }) {
  const [search, setSearch] = useState("");
  const native = configuration.agent.tools.map((tool: Json) => tool.function);
  const shared: Json[] = configuration.mcp.tools;
  const hostOnly = native.filter((tool: Json) => !shared.some((item: Json) => item.name === tool.name));
  const tools = [...shared, ...hostOnly.map((tool: Json) => ({ ...tool, group: "runtime", native: true, host_only: true }))];
  const term = search.trim().toLowerCase();
  const scoped = scope === "native" ? tools.filter(tool => tool.native) : scope === "mcp" ? shared : tools;
  const visible = scoped.filter((tool: Json) => `${tool.name} ${tool.description}`.toLowerCase().includes(term));
  return <>
    <section className="management-card">
      <div className="management-card-heading"><h2>{configuration.mcp.name}</h2><span className="management-badge">{configuration.mcp.transport} · {configuration.mcp.endpoint}</span></div>
      <p>MCP 注册 {shared.length} 项，内置智能体可调用 {native.length} 项，其中宿主专用 {hostOnly.length} 项。客户端连通性需单独验证。</p>
    </section>
    <div className="pc-between management-search">
      <label><WorkspaceIcon name="search" size={17} />
        <input type="search" aria-label="搜索工具" value={search} onChange={event => setSearch(event.target.value)} placeholder="搜索工具名称或用途" />
      </label>
      <select aria-label="工具范围" value={scope} onChange={event => go({ management_tools: event.target.value || null })}>
        <option value="">全部工具</option>
        <option value="mcp">MCP 工具</option>
        <option value="native">内置工具</option>
      </select>
      <small aria-live="polite">显示 {visible.length} / {scoped.length} 项工具</small>
    </div>
    <div className="management-tool-list">{visible.map(tool =>
      <details className="management-card tool-card" key={tool.name}>
        <summary><span><strong>{tool.name}</strong><small>{tool.description}</small></span>
          <span className="management-badge">{tool.host_only ? "宿主专用" : tool.native ? "MCP · 内置智能体" : "仅 MCP"}</span>
          <WorkspaceIcon name="chevron" size={16} />
        </summary>
        <p>分组 {tool.group} · {tool.host_only ? "宿主确认适配器" : tool.read_only ? "只读工具" : "业务操作工具"}</p>
        <pre className="management-code" tabIndex={0}>{show(tool.parameters)}</pre>
      </details>)}</div>
    {!visible.length && <Empty title="没有匹配的工具" />}
  </>;
}

function Skills({ configuration, search, go }: { configuration: Json; search: URLSearchParams; go: Go }) {
  const name = search.get("management_skill") || configuration.skills[0]?.name;
  const reference = search.get("management_reference");
  const { data, error } = useApi(name ? `/api/management/skills/${encodeURIComponent(name)}${reference ? `?reference=${encodeURIComponent(reference)}` : ""}` : null);
  return <div className="management-split"><nav className="management-selection" aria-label="技能目录">{configuration.skills.map((skill: Json) => <button key={skill.name} aria-current={name === skill.name ? "true" : undefined} onClick={() => go({ management_skill: skill.name, management_reference: null })}><strong title={skill.name}>{skillNames[skill.name] || skill.name}</strong><small>{skill.description}</small></button>)}</nav><div className="management-detail"><ErrorNotice error={error} />{data ? <><div className="management-reference-nav"><button aria-pressed={!reference} className={`btn ${!reference ? "primary" : "secondary"}`} onClick={() => go({ management_reference: null })}>SKILL.md</button>{data.references.map((path: string) => <button aria-pressed={reference === path} className={`btn ${reference === path ? "primary" : "secondary"}`} key={path} onClick={() => go({ management_reference: path })}>{path.replace("references/", "")}</button>)}</div><DocumentView key={`${name}:${reference}`} title={`${name} / ${data.resource}`} value={data} /></> : !error && <Empty title="正在读取技能" />}</div></div>;
}

function ArtifactLinks({ run, go }: { run: Json; go: Go }) {
  const value = run.artifacts || {};
  return <div className="management-artifacts">{run.project_id && run.conversation_id && <button className="text-button" onClick={() => go({ management: null, project: run.project_id, conversation: run.conversation_id, research: null, view: "chat", version: null, diff: null, anchor: null, message: null, analysis_id: null, patent: null, chart_id: null })}>打开原对话</button>}{value.analysis_id && <button className="text-button" onClick={() => go({ management: null, project: run.project_id, conversation: null, view: "workbench", tab: "analysis", analysis_id: value.analysis_id, research: value.research_id || null, version: null, diff: null, anchor: null, patent: null, chart_id: null })}>查看分析</button>}{value.report_version_id && <button className="text-button" onClick={() => go({ management: null, project: run.project_id, conversation: null, view: "report", version: value.report_version_id, diff: null, anchor: null, research: null })}>查看报告版本</button>}{value.file_id && <a className="text-button" href={value.download_url}>下载导出文件</a>}</div>;
}

function Timeline({ id, active }: { id: string; active: boolean }) {
  const [after, setAfter] = useState(0);
  const [items, setItems] = useState<Json[]>([]);
  const path = `/api/management/runs/${id}/events?after=${after}`;
  const { data, error, mutate } = useApi(path, active ? 5000 : 0);
  useEffect(() => { if (!active) void mutate(); }, [active, mutate]);
  useEffect(() => {
    if (!data) return;
    setItems(previous => [...new Map([...previous, ...data.items].map(item => [item.seq, item])).values()]);
    if (data.has_more) setAfter(data.after);
  }, [data]);
  const labels: Record<string, string> = { "agent.started": "智能体启动", "agent.skill.loaded": "加载技能", "agent.tool.called": "调用工具", "agent.tool.completed": "工具回执", "input.required": "等待用户确认", "input.received": "收到确认", "plan.ready": "执行计划", "activity.updated": "业务任务状态", "artifact.ready": "生成产物", "run.completed": "任务完成", "run.failed": "任务失败", "run.cancelled": "任务取消", "step.updated": "执行步骤" };
  return <section className="management-card"><h3>调用时间线</h3><p className="small muted">工具回执记录调用结果，任务完成情况请结合最终状态和产物核对。</p><ErrorNotice error={error} /><ol className="management-timeline">{items.map(event => <li key={event.seq}><time>{stamp(event.created_at)}</time><div><strong>{labels[event.event_type] || event.event_type}</strong><span className="management-event-name">{event.payload.name || taskName(event.payload.kind || event.payload.action || "")}</span><small>{event.payload.outcome === "returned" ? "已返回" : event.payload.outcome === "error" ? `工具错误：${event.payload.error_code}` : statusLabel[event.payload.status] || event.payload.status || ""}</small><details><summary>事件详情 · #{event.seq}</summary><pre className="management-code" tabIndex={0}>{show(event.payload)}</pre></details></div></li>)}</ol>{!items.length && <p className="muted">{data ? "没有可展示的运行事件" : "正在读取事件…"}</p>}</section>;
}

function RunDetail({ id, go }: { id: string; go: Go }) {
  const { data: run, error } = useApi<Json>(`/api/management/runs/${id}`, activeRunInterval);
  if (!run) return <><ErrorNotice error={error} />{!error && <Empty title="正在读取运行详情" />}</>;
  const snapshot = run.snapshot;
  return <div className="management-run-detail" key={id}><ErrorNotice error={error} /><div className="management-card"><div className="management-card-heading"><h3>{run.project_name || "后台任务"}</h3><RunStatus status={run.status} /></div><p className="management-source">{run.id}</p><p>执行意图：{taskName(run.action || run.kind)} · 启动时模型：{snapshot.model_name || "未记录"}</p><p className="small muted">创建于 {stamp(run.created_at)} · 更新于 {stamp(run.updated_at)}</p>{run.waiting_input && <p className="notice">等待用户确认：{run.waiting_input.title || run.waiting_input.kind}。请前往原对话处理。</p>}{run.error && <p className="notice error-notice">{run.error.code}：{run.error.message}</p>}<ArtifactLinks run={run} go={go} /><details><summary>执行计划</summary><pre className="management-code">{show(run.plan)}</pre></details></div><details className="management-card"><summary>任务当时使用的配置快照 · 已加载 {snapshot.skills.length} 项技能</summary><p className="small muted">快照仅展示任务执行时保存的内容，缺失字段显示“未记录”。</p><DocumentView title="主提示词快照" value={snapshot.system_prompt} /><DocumentView title="宿主适配提示词快照" value={snapshot.adapter_prompt} /><h3>工具清单快照</h3><p className="management-hash">{snapshot.tools_sha256 || "未记录"}</p>{snapshot.tools ? <pre className="management-code" tabIndex={0}>{show(snapshot.tools)}</pre> : <p className="muted">未记录</p>}{snapshot.skills.map((skill: Json) => <div key={skill.name}><DocumentView title={skill.name} value={skill} />{skill.references.map((reference: Json) => <DocumentView key={reference.name} title={reference.name} value={reference} />)}</div>)}</details>{run.children.length > 0 && <section className="management-card"><h3>业务子任务</h3>{run.children.map((child: Json) => <div className="management-child" key={child.id}><button className="text-button" onClick={() => go({ management_run: child.id })}>{taskName(child.action || child.kind)} · {statusLabel[child.status] || child.status}</button><small className="management-source">{child.id}</small>{child.error && <p className="error-notice">{child.error.message}</p>}<ArtifactLinks run={child} go={go} /></div>)}</section>}<Timeline key={id} id={id} active={!!activeRunInterval(run)} /></div>;
}

const states = ["succeeded", "running", "queued", "waiting_input", "failed", "cancelling", "cancelled"];

function RunStatus({ status }: { status: string }) {
  return <span className="management-status" data-status={status}>{statusLabel[status] || status}</span>;
}

function RunSummary({ items, go }: { items: Json[]; go: Go }) {
  const groups = states.map(status => ({ status, count: items.filter(run => run.status === status).length }))
    .filter(group => group.count);
  return <section className="management-card run-summary">
    <div className="management-card-heading"><h2>近期运行分布</h2><small>全部项目 · 最近 {items.length} 条</small></div>
    {items.length ? <>
      <div className="run-strip" aria-hidden="true">
        {groups.map(g => <span key={g.status} data-status={g.status} style={{ flex: g.count }} />)}
      </div>
      <div className="run-summary-links">{groups.map(g =>
        <button key={g.status} title="查看该状态的全部运行记录" onClick={() => go({ management: "runs",
          management_project: null, management_status: g.status, management_cursor: null, management_run: null })}>
          <RunStatus status={g.status}/><strong>{g.count}</strong><WorkspaceIcon name="chevron" size={14} />
        </button>)}</div>
    </> : <p className="muted">有运行记录后，将在这里显示任务分布。</p>}
  </section>;
}

function Configuration({ data, go }: { data: Json; go: Go }) {
  return <section className="management-card runtime-config">
    <div className="management-card-heading"><h2>当前运行配置</h2>
      <button className="pc-link" onClick={() => go({ management: "agent" })}>智能体配置 →</button>
    </div>
    <div className="runtime-models">
      <div><small>生成模型</small><strong>{data.model.name || "未配置"}</strong>
        {data.model.name && <span>{data.model.configured ? "已配置" : "配置不完整"}</span>}</div>
      <div><small>向量模型</small><strong>{data.model.embedding_name || "未配置"}</strong>
        {data.model.embedding_name && <span>{data.model.embedding_configured ? "已配置" : "配置不完整"}</span>}</div>
    </div>
    <div className="config-links">
      <button onClick={() => go({ management: "skills" })}><span>技能</span><strong>{data.skills.length}</strong></button>
      <button onClick={() => go({ management: "mcp", management_tools: "mcp" })}><span>MCP 工具</span><strong>{data.mcp.tools.length}</strong></button>
      <button onClick={() => go({ management: "mcp", management_tools: "native" })}><span>内置工具</span><strong>{data.agent.tools.length}</strong></button>
    </div>
    <small>已配置表示参数齐全，不代表模型或 MCP 客户端连通性已经验证。</small>
  </section>;
}

function Runs({ projects, search, go, overview }: { projects?: Page; search: URLSearchParams; go: Go; overview?: Json }) {
  const project = overview ? "" : search.get("management_project") || "";
  const status = overview ? "" : search.get("management_status") || "";
  const cursor = overview ? "" : search.get("management_cursor") || "";
  const id = search.get("management_run");
  const params = new URLSearchParams({ limit: "20" });
  if (project) params.set("project_id", project);
  if (status) params.set("status", status);
  if (cursor) params.set("cursor", cursor);
  const { data, error, mutate, isValidating } = useSWR<Page>(`/api/management/runs?${params}`, api, {
    refreshInterval: data => cursor ? 0 : data?.items.some(item => ["queued", "running", "cancelling"].includes(item.status)) ? 5000 : 30000,
  });
  const rows = overview ? data?.items.slice(0, 5) : data?.items;
  function filter(projectId: string, state: string) {
    go({ management: "runs", management_project: projectId || null, management_status: state || null,
      management_cursor: null, management_run: null });
  }
  return <>
    {overview && <div className="management-overview">
      {data ? <RunSummary items={data.items} go={go}/> : <div className="management-card" role="status">{error ? "无法读取近期运行分布" : "正在读取运行记录…"}</div>}
      <Configuration data={overview} go={go}/>
    </div>}
    <section className="management-card run-list">
      <div className="management-card-heading">
        <h2>{overview ? "最近运行" : "运行记录"}</h2>
        <div className="pc-actions">
          <button className="pc-link" disabled={isValidating} onClick={() => mutate()}>
            <WorkspaceIcon name="refresh" size={15}/>{isValidating ? "刷新中…" : "刷新记录"}
          </button>
          {overview && <button className="pc-link" onClick={() => filter("", "")}>查看全部 →</button>}
        </div>
      </div>
      {!overview && <div className="management-filters">
        <label>项目<select value={project} onChange={event => filter(event.target.value,status)}>
          <option value="">全部项目</option>
          {projects?.items.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        <label>状态<select value={status} onChange={event => filter(project,event.target.value)}>
          <option value="">全部状态</option>
          {states.map(value => <option value={value} key={value}>{statusLabel[value]}</option>)}
        </select></label>
        {(project || status) && <button className="pc-link" onClick={() => filter("","")}>清空筛选</button>}
      </div>}
      <ErrorNotice error={error} />
      {rows && rows.length > 0 && <div className="management-runs">
        <div className="run-columns" aria-hidden="true"><span>项目</span><span>任务</span><span>状态</span><span>创建时间</span></div>
        {rows.map(run => <button key={run.id} aria-haspopup="dialog" className={id === run.id ? "selected" : ""}
          onClick={() => go({ management_run: run.id })}>
          <span className="run-project"><strong>{run.project_name || "后台任务"}</strong>
            <small>{run.runtime === "agent" ? "内置智能体" : "业务任务"} · {run.id.slice(0,8)}</small></span>
          <span className="run-action" title={run.action || run.kind}>{taskName(run.action || run.kind)}</span>
          <RunStatus status={run.status} />
          <time dateTime={run.created_at}>{stamp(run.created_at)}</time>
          <WorkspaceIcon name="chevron" size={16}/>
        </button>)}
      </div>}
      {!data && !error && <Empty title="正在读取运行记录" />}
      {data && !rows?.length && <Empty title="暂无符合条件的运行记录" />}
      {!overview && (cursor || data?.next_cursor) && <div className="pc-actions run-paging">
        {cursor && <button className="btn secondary" onClick={() => go({ management_cursor: null })}>返回最新</button>}
        {data?.next_cursor && <button className="btn secondary" onClick={() => go({ management_cursor: data.next_cursor || null })}>更早记录</button>}
      </div>}
    </section>
    {id && <Modal title="运行详情" close={() => go({ management_run: null })}>
      <RunDetail key={id} id={id} go={go} />
    </Modal>}
  </>;
}

export default function Management({ search, go, projects }: { search: URLSearchParams; go: Go; projects?: Page }) {
  const tab = managementTabs.find(item => item.id === search.get("management"))?.id || "overview";
  const { data, error, mutate, isValidating } = useSWR<Json>(configurationPath, api, configOptions);
  return <section className="management-page pc" aria-label="智能体监控中台">
    <header className="pc-head management-heading">
      <div><h1>智能体监控中台</h1><p>查看各项目的运行状态、调用记录与智能体配置。</p></div>
      <div className="pc-actions">
        <button className="btn secondary" disabled={isValidating} onClick={() => mutate()}>
          <WorkspaceIcon name="refresh" size={16}/>{isValidating ? "读取中…" : "刷新配置"}
        </button>
        <button className="btn primary" onClick={() => go({ management: null })}>
          <WorkspaceIcon name="back" size={16}/>返回工作台
        </button>
      </div>
    </header>
    <nav className="management-tabs" aria-label="管理分类">{managementTabs.map(item =>
      <button key={item.id} aria-current={tab === item.id ? "page" : undefined} onClick={() => go({ management: item.id, management_run: null, management_tools: null })}>
        <WorkspaceIcon name={item.icon} size={17}/>{item.label}
      </button>)}</nav>
    <ErrorNotice error={error} />
    {!data && !error && tab !== "runs" && <Empty title="正在读取运行配置" />}
    {tab === "runs" && <Runs projects={projects} search={search} go={go} />}
    {data && tab === "overview" && <Runs overview={data} projects={projects} search={search} go={go} />}
    {data && tab === "agent" && <>
      <div className="management-card"><div className="management-card-heading"><h2>{data.agent.name}</h2>
        <span className="management-badge">运行层 V{data.agent.runtime_version}</span></div>
        <p>内置智能体可调用 {data.agent.tools.length} 项工具，按需加载 {data.skills.length} 项技能。历史配置可在运行详情中查看。</p>
      </div>
      <DocumentView title="主智能体提示词" value={data.agent.system_prompt} />
      <DocumentView title="宿主适配提示词" value={data.agent.adapter_prompt} />
    </>}
    {data && tab === "mcp" && <Tools configuration={data} scope={search.get("management_tools") || ""} go={go} />}
    {data && tab === "skills" && <Skills configuration={data} search={search} go={go} />}
  </section>;
}
