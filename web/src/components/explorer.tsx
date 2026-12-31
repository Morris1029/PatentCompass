"use client";

import { patentCitation } from "@/lib/patent-citation";
import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Json, post, refresh, terminal, useApi, useReportVersion } from "@/lib/api";
import { useStore } from "@/lib/store";
import { Applicant, Dimension, dimensions, distribution, labelsFor, percent, reviewQueues, subset, Theme } from "@/lib/exploration";
import { ErrorNotice, Modal } from "./shared";
import type { Navigate } from "./workspace";
import WorkspaceIcon from "./workspace-icon";
import { AnnualTrend } from "./research-overview";

const clear = { pg: null, within: null, group: null, year: null, focusId: null, sourceTab: null };
const reset = { ...clear, dim: null, classId: null, set: null, job: null, searchScope: null, searchDataset: null, exploratory: null };
const names: Record<string, string> = {search: "专利检索", topic: "主题分析", evolution: "技术演化", subjects: "竞争与地域"};
const modes: Record<string, string> = { auto: "自动", field: "字段", keywords: "关键词", semantic: "语义", hybrid: "混合" };
const semantics: Dimension[] = ["methods", "elements", "scenarios"];
const empty: Applicant[] = [];
const format = (n: number) => n.toLocaleString("zh-CN");
type Correction = {application_id:string; dimension:Dimension; theme_ids:string[]};
type Action = { kind: "classify" | "correct" | "report"; rows: Applicant[]; label: string; corrections?: Correction[]; version?:string; whole?:boolean };
type ScopeAction = { operation: "add" | "replace" | "new"; selection_id: string; research_id?: string; expected_scope_version_id:string; expected_revision?:number; preview:Json; confirm_all?:boolean };
type Props = {project: Json; scopeTarget?: Json; tab: string; navigate: Navigate; ask?: (conversationId: string | null) => void};
type Library = {id: string; name: string; total: number; indexed: number; start: string; end: string; source?:string; license?:string; default?:boolean};
const pageSize = 25;
const fieldLabels = {applicant:"申请人", ipc:"IPC 分类号", application_number:"申请号", publication_number:"公开号", start:"起始申请年", end:"截止申请年"};

function Libraries({items, choose}: {items: Library[]; choose: (item:Library)=>void}) {
  return <section className="pc-box"><h2>选择检索数据库</h2><p>选择后浏览该库全部专利，确认采用结果时再更新研究范围。</p>
    {items.map(item => <div className="pc-library" key={item.id}>
      <div><b>{item.name}{item.default&&<span className="pc-chip">默认</span>}</b><p>{item.id.slice(0,8)}{item.start&&item.end&&" · 申请年 "+item.start.slice(0,4)+"–"+item.end.slice(0,4)}</p>
        {item.source&&<small>{item.source}</small>}{item.license&&<small>{item.license}</small>}</div>
      <div><strong>{format(item.total)} 件</strong><p>向量 {format(item.indexed)} / {format(item.total)} · {percent(item.indexed,item.total)}</p></div>
      <button className="btn secondary" onClick={()=>choose(item)}>切换至此库</button>
    </div>)}</section>;
}

export default function Explorer({project, scopeTarget = project, tab, navigate, ask: openChat}: Props) {
  const params = useSearchParams();
  const [pending, setPending] = useState<URLSearchParams>();
  const query = pending || params, selection = query.get("set"), analysis = query.get("classId"), job = query.get("job");
  const paramsKey = params.toString(), queryKey = query.toString();
  const within = query.get("within") === "1";
  const paged = tab === "search" && !within;
  const pendingScope = project.scope?.status==="pending";
  const browseScope = !pendingScope && (tab!=="search" || within || query.get("searchScope")==="research" || (analysis&&!selection&&!query.get("searchScope")))
    ? "research" : "dataset";
  const requestedPage = Math.max(1, Number.parseInt(query.get("pg")||"1",10)||1);
  const base = "/api/projects/" + project.id;
  const {data: libraries, error: libraryError} = useApi<{items: Library[]}>("/api/exploration/versions");
  const datasetBrowse = tab==="search"&&!selection&&browseScope==="dataset";
  const searchDataset = query.get("searchDataset") || libraries?.items.find(item=>item.default)?.id || project.dataset_version_id;
  const context = new URLSearchParams();
  if (project.research_id) context.set("research_id", project.research_id);
  if (selection) context.set("selection_id", selection);
  else if (tab==="search") context.set("search_scope",browseScope);
  if (datasetBrowse&&searchDataset) context.set("search_dataset_version_id",searchDataset);
  if (analysis) context.set("analysis_id", analysis);
  const pageContext = new URLSearchParams(context);
  if(paged){
    pageContext.set("offset",String((requestedPage-1)*pageSize));
    pageContext.set("limit",String(pageSize));
  }
  const needsScope = pendingScope && !selection && tab!=="search";
  const {data, error, mutate} = useApi(needsScope || datasetBrowse&&!query.get("searchDataset")&&!libraries&&!libraryError ? null : base + "/explore?" + pageContext);
  const {data: task, error: taskError} = useApi(job ? "/api/runs/" + job + "?view=progress" : null, d => terminal(d?.status) ? 0 : 2500);
  const items: Applicant[] = data?.items || empty;
  const [busy, setBusy] = useState(false), [problem, setProblem] = useState<unknown>();
  const [menu, showMenu] = useState(false);
  const [checked, setChecked] = useState<Applicant[]>([]);
  const [allChecked, setAllChecked] = useState(false);
  const [drawer, setDrawer] = useState<string[]>([]);
  const [action, setAction] = useState<Action>(), [section, setSection] = useState("专题证据");
  const [scopeAction,setScopeAction] = useState<ScopeAction>();
  const [share, setShare] = useState(false), [filter, setFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const [advanced, setAdvanced] = useState(false);
  const heat = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const lock = useRef(0);
  const focus = query.get("focusId");
  const current = drawer.at(-1) || focus;
  const detailContext = new URLSearchParams(context);
  if (data?.analysis_id) detailContext.set("analysis_id",data.analysis_id);
  const {data: detail, error: detailError} = useApi(data?.version&&current ? base + "/explore/" + current + "?" + detailContext : null);
  const patent:Applicant|undefined = items.find(d=>d.id===current) || (detail?.item?.id===current?detail.item:undefined);
  const latestSameSet = data?.choices?.find((c:Json)=>c.same_set);
  const version = libraries?.items.find(v=>v.id === data?.version);
  const researchVersionId = data?.research_version ?? project.dataset_version_id;
  const researchVersion = libraries?.items.find(v=>v.id===researchVersionId);
  const crossDataset = !!data?.cross_dataset || !!(data?.version&&researchVersionId&&data.version!==researchVersionId);
  const requestedDim = query.get("dim") as Dimension;
  const options: Dimension[] = tab === "subjects" ? ["applicants","countries"] : data?.analysis_id ? [...semantics,"ipc","topic"] : ["topic","ipc",...semantics];
  const enriched = tab === "subjects" && items.some(row => row.offices?.length);
  const panel = enriched && data?.matched_panel;
  const matched = panel ? items.filter(row=>row.offices?.some(code=>panel.offices.includes(code))) : [];
  if (enriched) options.push("provinces","cities","offices");
  const dim: Dimension = (tab === "search" && Object.hasOwn(dimensions, requestedDim)) || options.includes(requestedDim) ? requestedDim : options[0];
  const graph = useMemo(()=> distribution(items, dim, data?.taxonomy?.[dim] || []), [items,dim,data]);
  const {groups, list, totals, years} = graph;
  const offices = useMemo(()=>tab==="evolution" ? distribution(items,"offices",[]).list.filter(g=>g.rows[0]?.offices?.length) : [],[items,tab]);
  const methods:Theme[] = data?.taxonomy?.methods || [];
  const year = query.get("year") || "";
  const chosen = query.get("group");
  const selected = chosen === "*" ? undefined : chosen ? groups.get(chosen) : list[0];
  const segment = subset(chosen && chosen!=="*" && !groups.has(chosen) ? empty : selected?.rows || items, year);
  const label = [selected?.label || "全部分组", year && year + " 年"].filter(Boolean).join(" · ");
  const rows = within ? segment : items;
  const collectionCount = data?.total_count??items.length;
  const resultCount = within?rows.length:collectionCount;
  const datasetCount = data?.dataset_count??version?.total??0;
  const researchCount = data?.confirmed ? data.research_count ?? data.scope_application_count : null;
  const hasScope = !pendingScope && !!researchCount;
  const overlapCount = hasScope ? data?.research_overlap_count ?? resultCount : 0;
  const page = Math.min(requestedPage,Math.max(1,Math.ceil(resultCount/pageSize)));
  const visibleRows = paged?rows:rows.slice((page-1)*pageSize,page*pageSize);
  const marked = allChecked?empty:checked;
  const target = marked.length ? marked : rows;
  const wholeTarget = paged&&!marked.length;
  const targetCount = marked.length?marked.length:resultCount;
  const explicitTarget = !!targetCount && (!paged || !!selection || browseScope==="research" || !!marked.length || allChecked);
  const targetInResearch = hasScope&&!crossDataset&&(marked.length ? marked.every(d=>d.in_research!==false) : within
    ? rows.every(d=>d.in_research!==false) : overlapCount===resultCount);
  const scopeLabel = marked.length ? "手动选择" : within ? label : data?.label || (browseScope==="dataset"?"全部专利":"当前研究范围");
  const classified = items.filter(x=>x.status==="classified").length;
  const {gaps,candidates:toCheck} = reviewQueues(items);
  const reviews = gaps.length + toCheck.length;
  const semantic = semantics.includes(dim);
  const matches = filter ? list.filter(x=>x.label.toLowerCase().includes(filter.toLowerCase())) : list;
  const shown = matches.slice(offset, offset+12);
  const barMax = Math.max(list[0]?.rows.length || 1, groups.get("未提供")?.rows.length || 0);
  if (selected && !shown.includes(selected) && !filter && !offset) shown.unshift(selected);
  const peak = Math.max(1,...shown.flatMap(g=>Array.from(g.years.entries()).map(([y,n])=>share ? n/totals.get(y)!*100 : n)));
  const yearPeak = Math.max(1,...totals.values());
  const position = years.indexOf(year), previous = years[position-1];
  const completed = task?.status === "succeeded" && task.result;
  const title = data?.label || "研究范围";
  const filters = data?.filters || {};
  const latest = action?.version;
  const [after, setAfter] = useState("");
  const {data: report} = useReportVersion(project.report_id, action?.kind==="report" ? latest : null);
  const invalidGroup = data && chosen && chosen!=="*" && !groups.has(chosen);
  const candidates = ["hybrid","semantic"].includes(data?.mode);
  const groupContext = paged?"":[dim,chosen,year].join(":");

  useEffect(()=>{setPending(undefined);},[paramsKey]);
  const inProgress = !!job && !!task && !terminal(task.status);
  const batches = task?.steps?.filter((s:Json)=>s.key.startsWith("semantic_extract_")&&s.status==="succeeded").length;

  useEffect(()=>{setChecked([]);setAllChecked(false);setOffset(0);setFilter("");setDrawer([]);setProblem(undefined);setAfter("");setScopeAction(undefined);},
    [selection,groupContext,tab,within,analysis,browseScope,searchDataset,project.dataset_version_id,project.scope_version_id]);
  useEffect(()=>{ if (completed) { void mutate(); void refresh(); } },[completed?.analysis_id,completed?.report_version_id,mutate]);
  useEffect(()=>{ ++lock.current; setBusy(false); },[queryKey]);
  useEffect(()=>{if(paged&&data&&requestedPage!==page) update({pg:String(page)});},[paged,data,requestedPage,page]);
  useEffect(()=>{
    const wrap=heat.current, cell=wrap?.querySelector<HTMLElement>(".pc-cell[aria-pressed=true]");
    if(!wrap || !cell) return;
    const reveal=()=>{
      const left=cell.getBoundingClientRect().left-wrap.getBoundingClientRect().left;
      if(left<128 || left+cell.offsetWidth>wrap.clientWidth) wrap.scrollLeft+=left-wrap.clientWidth*.6;
    };
    reveal();
    const observer=new ResizeObserver(reveal);
    observer.observe(wrap);
    return ()=>observer.disconnect();
  },[year,dim,data,tab,chosen,share]);
  function update(values: Record<string,string|null>) {
    const url = new URL(location.href);
    Object.entries(values).forEach(([key,v])=>v===null?url.searchParams.delete(key):url.searchParams.set(key,v));
    setPending(url.searchParams);
    window.history.replaceState(null,"",url);
  }
  function go(values: Record<string,string|null>) {
    setDrawer([]);setAction(undefined);navigate({pg:null,focusId:null,within:null,...values});
  }
  async function run(fn: (valid:()=>boolean)=>Promise<void>) {
    const step=++lock.current;
    const valid=()=>step===lock.current;
    setBusy(true);setProblem(undefined);
    try { await fn(valid); } catch(e) { if(valid())setProblem(e); }
    finally { if(valid())setBusy(false); }
  }
  const source = {version:data?.version,scope:data?.scope,research_id:project.research_id,analysis_id:data?.analysis_id};
  const fromOverview = query.get("sourceTab") === "overview";
  const freeze = (members:Applicant[],name:string,whole=false,target=project) => whole&&selection
    ? Promise.resolve({id:selection,count:resultCount}) : post(base+"/explore",{
    ...source,research_id:target.research_id,parent:selection,search_scope:selection?"selection":browseScope,
    ...(whole?{}:{ids:members.map(d=>d.id)}),label:name.slice(0,300),
    chart: !whole && selection && name===label && (within||tab!=="search") ? {
      tab:fromOverview ? (year ? "evolution" : "topic") : within ? query.get("sourceTab") || "evolution" : tab,dimension:dim,group:selected?.key||"*",year,
    } : undefined,
  });
  function analyze(members:Applicant[],name:string,next:string,whole=false) {
    void run(async valid=>{
      const fixed=await freeze(members,name,whole);
      const inResearch=hasScope&&!crossDataset&&(whole?overlapCount===resultCount:members.every(d=>d.in_research!==false));
      if(valid())go({...clear,tab:next,set:fixed.id,searchScope:null,exploratory:inResearch?null:"1",
        dim:next==="subjects"?"countries":null,classId:data?.analysis_id||null,job:null});
    });
  }
  function submit(event:React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form=new FormData(event.currentTarget);
    const values: Json = Object.fromEntries(form);
    for (const key of ["start","end"]) values[key]=values[key]?Number(values[key]):null;
    values.ipc_exact=values.ipc_exact!=="contains";
    void run(async valid=>{
      const search_scope=values.region||browseScope;
      let parent=null;
      if(search_scope==="selection") parent=within?(await freeze(rows,label)).id:selection;
      delete values.region;
      const researchSearch=search_scope==="research";
      const fixed=await post(base+"/explore",{...source,...values,parent,search_scope,
        version:researchSearch?researchVersionId:source.version,
        analysis_id:search_scope==="selection"||researchSearch&&!crossDataset?data?.analysis_id||null:null});
      if(valid())go({...clear,tab:"search",set:fixed.id,searchScope:null,dim:null,
        searchDataset:researchSearch?null:data?.version||null,
        classId:search_scope==="dataset"||researchSearch&&crossDataset?null:data?.analysis_id||null,job:null});
    });
  }
  function ask(members:Applicant[],name:string,whole=false) {
    void run(async valid=>{
      const fixed=await freeze(members,name,whole);
      if(!valid())return;
      const conversation = project.main_conversation_id || (project.research_id
        ? (await post("/api/research-versions/"+project.research_id+"/conversation",{})).conversation_id : null);
      if(!valid())return;
      const key=project.id+":"+(conversation||"draft"), store=useStore.getState();
      const draft=store.drafts[key];
      if(draft?.reference || draft?.patents?.length || draft?.selection) throw Error("当前对话草稿已有引用，请先处理原草稿后再加入这组证据。");
      store.draft(key,{content:[draft?.content,"请核查「"+name+"」的 "+fixed.count+" 件申请，比较技术方法与应用场景，列出实际核查的申请号和原文依据。"].filter(Boolean).join("\n\n"),selection:{id:fixed.id,label:name,count:fixed.count},submissionKey:undefined});
      if (openChat) {
        if (patent) { setDrawer([]); update({focusId:null}); }
        openChat(conversation);
      } else navigate({view:"chat",conversation,research:project.research_id||null,version:null,anchor:null,message:null});
    });
  }
  function execute(step:Action) {
    void run(async valid=>{
      const fixed = await freeze(step.rows,step.label,step.whole);
      if(!valid())return;
      const reply=await post(base+"/explore/actions",{selection_id:fixed.id,action:step.kind,research_id:project.research_id,corrections:step.corrections,section,after_id:after||null,expected_version:latest||null});
      useStore.getState().track(project.id,reply.run_id);
      if(valid())go({job:reply.run_id,tab:step.kind==="report"?tab:"topic",set:step.kind==="classify"?fixed.id:selection,group:null,year:null,dim:step.kind==="report"?dim:"methods"});
    });
  }
  function adopt(members:Applicant[],name:string,operation:ScopeAction["operation"],whole=false) {
    void run(async valid=>{
      const fixed=await freeze(members,name,whole,scopeTarget);
      if(!valid())return;
      const request={selection_id:fixed.id,research_id:scopeTarget.research_id,expected_scope_version_id:data?.scope,expected_revision:scopeTarget.revision,operation};
      const preview=await post(base+"/explore/scope",{...request,preview:true});
      if(valid())setScopeAction({...request,preview});
    });
  }
  function confirmScope(change:ScopeAction){
    void run(async valid=>{
      const result=await post(base+"/explore/scope",{
        selection_id:change.selection_id,research_id:change.research_id,expected_scope_version_id:change.expected_scope_version_id,
        expected_revision:change.expected_revision,operation:change.operation,confirmed:true,confirm_all:!!change.confirm_all,
      });
      if(!valid())return;
      setScopeAction(undefined);
      await refresh();
      if(valid())go({...reset,tab:"search",searchScope:"research",...(change.operation==="new"?{research:result.research_id,conversation:null}:{})});
    });
  }
  function showPatent(row:Applicant){
    trigger.current=document.activeElement as HTMLElement;
    setDrawer([row.id]);update({focusId:row.id});
  }
  function closePatent(){
    setDrawer([]);
    update({focusId:null});
    requestAnimationFrame(()=>trigger.current?.focus({preventScroll:true}));
  }
  function drill(key=selected?.key||"*", y=year, kind=dim){
    go({tab:"search",group:key,year:y||null,dim:kind,within:"1",sourceTab:tab,searchScope:"research"});
  }
  function pick(key:string,y=""){update({dim,group:key,year:y||null});}
  const evidenceButtons=(members:Applicant[],name:string,whole=false,enabled=!!members.length,
    inResearch=members.every(d=>d.in_research!==false)&&(tab==="search"||overlapCount===collectionCount))=><div className="pc-actions">
    <button className="btn primary" disabled={!enabled||busy||data?.historical} onClick={()=>ask(members,name,whole)}>带入对话</button>
    <button className="btn secondary" disabled={!enabled||!hasScope||!inResearch||crossDataset||busy||data?.historical} onClick={()=>setAction({kind:"report",rows:members,label:name,version:project.current_report_version_id||undefined,whole})}>加入报告</button>
  </div>;
  const scopeButtons=(members:Applicant[],name:string,whole=false,enabled=!!members.length,inResearch=members.every(d=>d.in_research!==false))=><div className="pc-actions">
    {hasScope&&<button className="btn secondary" disabled={!enabled||inResearch||crossDataset||busy||data?.historical} title={crossDataset?"跨库采用请选择设为研究范围或创建新研究":undefined} onClick={()=>adopt(members,name,"add",whole)}>加入研究范围</button>}
    <button className="btn secondary" disabled={!enabled||busy||data?.historical} onClick={()=>adopt(members,name,"replace",whole)}>设为研究范围</button>
    {hasScope&&<button className="btn secondary" disabled={!enabled||busy||data?.historical} onClick={()=>adopt(members,name,"new",whole)}>创建新研究</button>}
  </div>;
  const preview=(row:Applicant,index:number)=><button key={row.id} className="pc-patent" onClick={()=>showPatent(row)}>
    <small>申请号 {row.number}</small><span>{patentCitation(row,index+1)}</span></button>;
  function switchVersion(choice:Library){
    ++lock.current;setBusy(false);setProblem(undefined);setChecked([]);setAllChecked(false);setScopeAction(undefined);
    showMenu(false);
    go({...reset,tab:"search",searchScope:"dataset",searchDataset:choice.id});
  }
  return <section className="pc" aria-label={names[tab]}>
    <div className="pc-head"><div><h1>{names[tab]}</h1></div>
    {data?.version&&<div className="pc-actions"><button className="pc-link" onClick={()=>go({tab:"search",within:null,group:null,year:null,
      searchScope:tab==="search"?browseScope:"research"})}>当前集合 {format(collectionCount)} 件</button>
      <button className="btn secondary" disabled={busy||!explicitTarget||!targetInResearch||data.historical||inProgress}
        onClick={()=>setAction({kind:"classify",rows:target,label:scopeLabel,whole:wholeTarget})}>语义分类{explicitTarget?" · "+format(targetCount)+" 件":""}</button></div>}</div>
    <ErrorNotice error={error||taskError||libraryError||problem}/>
    {error&&<button className="pc-link" onClick={()=>go({...reset,tab:"search",searchScope:pendingScope?"dataset":"research"})}>返回检索</button>}
    {needsScope ? <div className="pc-box"><h2>研究范围待确定</h2>
      <p>在对话中描述研究对象，助手会检索专利并给出建议清单。也可以自行挑选申请。</p>
      <div className="pc-actions"><button className="btn primary" onClick={()=>openChat ? openChat(project.main_conversation_id || null) : navigate({view:"chat",conversation:project.main_conversation_id || null})}>描述研究需求</button>
        <button className="btn secondary" onClick={()=>go({...reset,tab:"search",searchScope:"dataset"})}>前往专利检索</button></div>
    </div> : !data&&!error&&<p className="pc-note" role="status">正在核对数据版本与范围…</p>}
    {data?.version&&<div className="pc-context">
      <strong title={version?.name}>{tab==="search"?"检索数据库 ":"数据版本 "}{version?.name||data.version.slice(0,8)}</strong>
      <span>全部专利 {format(datasetCount)} 件</span>
      <span>当前研究数据 {researchVersion?.name||(researchVersionId?String(researchVersionId).slice(0,8):"未绑定")}</span>
      <span>{data.historical?"历史研究范围":"当前研究范围"} {researchCount ? format(researchCount)+" 件" : "待确定"}</span>
      {version&&<span>向量 {version.indexed===version.total?"100%":version.indexed+" / "+version.total}</span>}
      {!paged&&<span>完整归类 {classified}　{reviews&&!data.historical?<button className="pc-link" disabled={busy} onClick={()=>analyze(items.filter(x=>x.status==="review"),"待复核","search")}>待复核 {reviews} →</button>:"待复核 "+reviews}　未处理 {items.length-classified-reviews}</span>}
      {paged&&data.classification_counts&&<span>完整归类 {format(data.classification_counts.classified)}　{data.classification_counts.review&&!data.historical?<button className="pc-link" disabled={busy} onClick={()=>go({...clear,tab:"topic",set:selection,classId:data.analysis_id,dim:"methods",exploratory:overlapCount<collectionCount?"1":null})}>待复核 {format(data.classification_counts.review)} →</button>:"待复核 "+format(data.classification_counts.review)}　未处理 {format(data.classification_counts.unprocessed)}</span>}
      {tab==="search"&&(selection||within||browseScope==="dataset")&&<button className="pc-link" disabled={!researchVersionId||!hasScope} onClick={()=>go({...reset,tab:"search",searchScope:"research"})}>查看当前研究范围</button>}
      {tab==="search"&&(selection||within||browseScope==="research")&&<button className="pc-link" onClick={()=>go({...reset,tab:"search",searchScope:"dataset",searchDataset:data.version})}>浏览全部专利</button>}
      <button className="pc-link" onClick={()=>showMenu(!menu)}>{menu?"收起":"切换检索库"}</button>
    </div>}
    {(data&&!data.version||menu||error)&&<Libraries items={libraries?.items||[]} choose={switchVersion}/>}
    {data?.historical&&<p className="pc-note">正在回看历史集合。<button className="pc-link" onClick={()=>go({...reset,tab:"search",searchScope:"research"})}>回到当前研究范围 →</button></p>}
    {data?.version&&tab!=="search"&&overlapCount<collectionCount&&<p className="pc-note">探索性统计 · {format(collectionCount)} 件 · 研究范围 {hasScope?format(researchCount)+" 件 · 交集 "+format(overlapCount)+" 件":"待确定"}。纳入研究并确认后可进行正式语义分类与报告生成。</p>}
    {data?.version&&tab!=="search"&&overlapCount===collectionCount&&collectionCount<researchCount&&<p className="pc-note">专题子集 · {format(collectionCount)} 件 / 研究范围 {format(researchCount)} 件。不会改变研究范围。</p>}
    {job&&task&&<aside className="pc-note" role="status">
      {completed?"任务已完成":task.error?.message|| (inProgress?"任务执行中 · "+(batches?"已抽取 "+batches+" 批":"进度自动更新"):"任务已停止")}
      {completed?.report_version_id?<button className="pc-link" onClick={()=>navigate({view:"report",version:completed.report_version_id,research:completed.research_id||null,job:null})}>查看报告及引用 →</button>:completed?.analysis_id?<button className="pc-link" onClick={()=>go({...clear,tab:"topic",dim:"methods",job:null,classId:completed.analysis_id})}>打开本次分类 · {completed.application_count} 件 →</button>:null}
      <button className="pc-link" onClick={()=>update({job:null})}>收起</button></aside>}
    {busy&&<div className="pc-progress" role="status">处理中…</div>}
    {invalidGroup&&<p className="pc-note">当前版本中找不到原分组，请核对分类版本。<button className="pc-link" onClick={()=>update({...clear})}>重选分组</button></p>}
    {current&&data?.version&&!patent&&<p className="pc-note" role="status">{detailError?"无法读取原申请。":"正在读取申请…"}<button className="pc-link" onClick={closePatent}>返回集合</button></p>}
    {data?.version&&tab==="search"&&<>
      <form className="pc-box pc-form" key={data.version+":"+(selection||browseScope)+":"+within} onSubmit={submit} onChange={()=>{
        if(busy){++lock.current;setBusy(false);}
      }}>
        <fieldset className="pc-search-scopes" disabled={data.historical}><legend>检索范围（点击检索后生效）</legend>
          {[["dataset","全部专利",datasetCount],["research","当前研究范围",researchCount],["selection","当前结果内",selection||within?resultCount:undefined]].map(([value,label,count])=>
            <label key={value} className="pc-search-scope"><input type="radio" name="region" value={value}
              disabled={value==="research"&&(!researchVersionId||!hasScope)||value==="selection"&&(!(selection||within)||!resultCount)}
              defaultChecked={value===(within?(resultCount?"selection":"research"):selection?(data.search_scope==="selection"&&!resultCount?"dataset":data.search_scope||"research"):browseScope)}/>
              <span>{label}</span>{count!=null?<small>{format(Number(count))} 件</small>:value==="research"&&<small>待确定</small>}</label>)}
        </fieldset>
        <div className="pc-find">
          <select name="mode" defaultValue={filters.mode||"auto"} aria-label="检索模式">{Object.entries(modes).map(([k,v])=><option value={k} key={k}>{v}检索</option>)}</select>
          <input type="search" name="q" defaultValue={filters.q||""} placeholder="输入技术描述、申请号、公开号或完整 IPC" aria-label="检索内容"/>
          <button className="btn primary" disabled={busy||data.historical}><WorkspaceIcon name="search" size={16}/>检索</button>
          <button type="button" className="pc-link" aria-expanded={advanced} onClick={()=>setAdvanced(!advanced)}>{advanced?"收起条件":"高级筛选"}</button>
        </div>
        <div className="pc-fields" hidden={!advanced}>{Object.entries(fieldLabels).map(([k,v])=>
          <label key={k}>{v}<input type={k==="start"||k==="end"?"number":"text"} name={k} defaultValue={filters[k]||""}/></label>)}</div>
        <div className="pc-line">
          <label>IPC 匹配 <select name="ipc_exact" defaultValue={filters.ipc_exact===false?"contains":"exact"}><option value="exact">完整分类号</option><option value="contains">文本包含</option></select></label>
          {selection&&<span>本次从{data.search_scope==="dataset"?"全部专利":data.search_scope==="selection"?"上次结果":"研究范围"}
            {data.base_count!=null?"（"+format(data.base_count)+" 件）":""}使用{modes[data.mode]}检索 · {title}</span>}
          {Object.entries({...fieldLabels,q:"检索词"}).map(([k,v])=>filters[k]&&<button className="pc-chip" type="button" key={k} disabled={busy||data.historical} onClick={e=>{
            const form=e.currentTarget.form!;
            (form.elements.namedItem(k) as HTMLInputElement).value="";
            if(k==="q")(form.elements.namedItem("mode") as HTMLSelectElement).value="auto";
            form.requestSubmit();
          }}>{v} {filters[k]}　×</button>)}
          {data.chart&&data.parent&&<button type="button" className="pc-link" onClick={()=>go({...clear,tab:data.chart.tab,dim:data.chart.dimension,
            set:data.parent,group:data.chart.group,year:data.chart.year||null,classId:data.analysis_id||null})}>回到原图 →</button>}
          {within&&<button className="pc-chip" type="button" onClick={()=>go({...clear})}>{label}　×</button>}
          {within&&<button type="button" className="pc-link" onClick={()=>go({tab:query.get("sourceTab")||"evolution"})}>{fromOverview ? "返回研究概览" : "返回分析图"} →</button>}
        </div>
        {data.fallback_reason&&<p className="pc-alert">自动检索已回退到关键词 · {data.fallback_reason}。可保留原条件重试。</p>}
        {candidates&&<p className="pc-alert">当前结果为相关度排序候选，最多 500 件。二次检索在该候选集合内进行。</p>}
        {!!problem&&<button type="button" className="pc-link" onClick={e=>{
          const form=e.currentTarget.form!;
          (form.elements.namedItem("mode") as HTMLSelectElement).value="keywords";
          form.requestSubmit();
        }}>保留条件，改用关键词检索</button>}
      </form>
      <div className="pc-box pc-results"><div className="pc-between">
        <div><h2>{within?"当前分组":selection?"检索结果":browseScope==="dataset"?"全部专利":"当前研究范围"} · {format(resultCount)} 件</h2>
          <p>{allChecked?"已全选 "+format(resultCount)+" 件":marked.length?"已勾选 "+format(marked.length)+" 件，可跨页选择":resultCount?"本页 "+visibleRows.length+" 件 · 点击标题查看单件":"可调整检索条件或范围"}
            {!!resultCount&&hasScope&&" · "+format(within?rows.filter(d=>d.in_research!==false).length:overlapCount)+" 件属于研究范围"}</p></div>
        {!!resultCount&&<div className="pc-actions"><button className="btn primary" disabled={!explicitTarget||busy||data.historical}
          onClick={()=>analyze(target,scopeLabel,"topic",wholeTarget)}>{targetInResearch?"分析":"临时统计"}{marked.length?"已选":"这"} {format(targetCount)} 件{candidates&&!marked.length?"候选":""}</button>
          {marked.length>1&&marked.every(r=>r.status)&&<button className="btn secondary" disabled={busy||!targetInResearch||data.historical||inProgress}
            onClick={()=>setAction({kind:"correct",rows:marked,label:"批量复核",corrections:[]})}>复核已选 {marked.length} 件</button>}
          <button className="btn secondary" disabled={!explicitTarget||busy||data.historical} onClick={()=>analyze(target,scopeLabel,"evolution",wholeTarget)}>{targetInResearch?"看年度分布":"临时年度分布"}</button>
          {evidenceButtons(target,scopeLabel,wholeTarget,explicitTarget,targetInResearch)}</div>}</div>
        {!!resultCount&&<div className="pc-between pc-result-actions">
          <div className="pc-actions">
            <button className="pc-link" disabled={allChecked||!visibleRows.length} onClick={()=>setChecked([...checked,...visibleRows.filter(row=>!checked.some(d=>d.id===row.id))])}>选择本页</button>
            <button className="pc-link" disabled={allChecked} onClick={()=>{setChecked([]);setAllChecked(true)}}>全选 {format(resultCount)} 件</button>
            {(allChecked||marked.length>0)&&<button className="pc-link" onClick={()=>{setChecked([]);setAllChecked(false)}}>取消勾选</button>}
          </div>
          {scopeButtons(target,scopeLabel,wholeTarget,explicitTarget,targetInResearch)}
        </div>}
        {explicitTarget&&!targetInResearch&&!data.historical&&<p className="pc-note">{!hasScope?"当前研究范围待确定。点击“设为研究范围”并确认选定的申请，才会用于后续分析和报告。":crossDataset?"跨库采用请选择设为研究范围或创建新研究。":"所选专利含研究范围外的申请，可临时统计或带入对话。确认纳入后可进行语义分类或加入报告。"}</p>}
        {!explicitTarget&&!!resultCount&&<p className="pc-note">勾选申请或完成一次检索后，可使用结果进行研究操作。</p>}
        {!!resultCount&&<><div className="pc-table"><div className="pc-row pc-thead"><span/><span>申请标题 / 申请号</span><span>申请人</span><span>来源主题</span><span>申请日</span></div>
          {visibleRows.map(row=><div className="pc-row" key={row.id}>
            <input type="checkbox" checked={allChecked||checked.some(d=>d.id===row.id)} disabled={allChecked} aria-label={"选择 "+row.number} onChange={e=>setChecked(e.target.checked?[...checked,row]:checked.filter(v=>v.id!==row.id))}/>
            <button className="pc-row-title" onClick={()=>showPatent(row)}><b>{row.title}</b><small>申请号 {row.number}　{row.ipc[0]} {row.ipc.length>1?" +"+(row.ipc.length-1):""}</small>
              {row.publication_number&&<small>公开（公告）号 {row.publication_number}　{row.publication_date}</small>}
              {hasScope&&<small className={row.in_research===false?"pc-outside-scope":"pc-in-scope"}>{row.in_research===false?"研究范围外":"已在研究范围"}</small>}</button>
            <span>{row.applicants.join("、")||"未提供"}</span><span>{row.topic||"未提供"}</span><time>{row.date}</time>
          </div>)}</div>
          <div className="pc-between pc-pager"><span>第 {(page-1)*pageSize+1}–{Math.min(page*pageSize,resultCount)} 件，共 {format(resultCount)} 件</span>
          <div className="pc-actions">
            <button className="btn secondary" disabled={page===1} onClick={()=>{update({pg:String(page-1)});window.scrollTo(0,0)}}>上一页</button>
            <button className="btn secondary" disabled={page*pageSize>=resultCount} onClick={()=>{update({pg:String(page+1)});window.scrollTo(0,0)}}>下一页</button></div></div></>}
      </div>
    </>}
    {data?.version&&tab!=="search"&&<>
      {tab==="subjects"&&items.length>0&&<div className="pc-subject-summary" aria-label="竞争与地域概况">
        {(["applicants","countries","offices"] as const).filter(k=>options.includes(k)).map(k=>{
          const covered=items.filter(row=>labelsFor(row,k).length);
          const count=new Set(covered.flatMap(row=>labelsFor(row,k))).size;
          return <button key={k} aria-pressed={dim===k} onClick={()=>update({...clear,dim:k})}>
            <span>{k==="applicants"?"申请人署名":dimensions[k]}</span><strong>{format(count)}</strong>
            <small>{k==="applicants"?"同名合并，联合申请分别计入":k==="offices"?"公开记录来源，含国际公布":"按申请人所在地统计"} · 覆盖 {covered.length}/{items.length} 件</small></button>;
        })}
      </div>}
      <div className="pc-between pc-options"><div role="group" className="pc-tabs" aria-label="分析维度">{options.map(v=>
        <button aria-pressed={v===dim} key={v} onClick={()=>update({...clear,dim:v})}>{dimensions[v]}</button>)}</div>
        {!!data.choices.length&&<label>语义版本 <select aria-label="选择语义版本" value={data.analysis_id||""} onChange={e=>update({...clear,classId:e.target.value})}>
          {!data.analysis_id&&<option value="">尚未选择</option>}{data.choices.map((c:Json,i:number)=><option key={c.id} value={c.id}>{c.id.slice(0,8)} · 覆盖 {c.count} 件{c.review_count!=null?" · 待复核 "+c.review_count:""}{i===0?"（最近）":""}</option>)}</select></label>}</div>
      {latestSameSet&&latestSameSet.id!==data.analysis_id&&<div className="pc-note">
        <button className="pc-link" onClick={()=>update({...clear,classId:latestSameSet.id})}>查看同一批 {items.length} 件的最新分类 →</button>
      </div>}
      {tab==="topic"&&data.analysis_id&&items.length>0&&<div className="pc-quality">
        <div><span>三维完整归类</span><b>{classified} / {items.length}</b><small>{percent(classified,items.length)}</small></div>
        {semantics.map(k=>{
          const covered=items.filter(row=>labelsFor(row,k).length>0).length;
          return <button key={k} aria-pressed={dim===k} onClick={()=>update({...clear,dim:k})}>
            <span>{dimensions[k]}有标签</span><b>{covered} / {items.length}</b><small>{percent(covered,items.length)}</small></button>;
        })}
      </div>}
      {tab==="topic"&&reviews>0&&<div className="pc-between pc-review-queues">
        <span>待复核 {reviews} 件</span>
        <button className="pc-link" disabled={!gaps.length||busy||data.historical} onClick={()=>analyze(gaps,"缺少维度归属","search")}>缺少维度归属 {gaps.length} 件 →</button>
        <button className="pc-link" disabled={!toCheck.length||busy||data.historical} onClick={()=>analyze(toCheck,"三维已有归属，仍需核对候选","search")}>已有归属待核对 {toCheck.length} 件 →</button>
      </div>}
      {semantic&&classified+reviews<items.length&&<div className="pc-note">当前版本已处理 {classified+reviews} / {items.length} 件。待分类与待复核分开统计，部分覆盖时请勿据此推断技术趋势。{!data.analysis_id&&data.choices.length>0?" 请选择上方已完成的分类版本。":""}</div>}
      {tab==="evolution" && years.length > 0 && <section className="pc-box annual-summary">
        <div className="pc-between"><h2>年度申请量</h2><small>点击年份查看申请</small></div>
        <AnnualTrend rows={years.filter(y => totals.has(y)).map(y => ({year:+y, count:totals.get(y)!}))} select={y=>drill("*",y)} />
      </section>}
      {offices.length>1&&<p className="pc-note">
        {offices.map(g=>{const dates=[...g.years.keys()].sort();return g.label+" · "+dates[0]+"–"+dates.at(-1)+" 年 · "+g.rows.length+" 件"}).join("　")}
        {!years.some(y=>offices.every(g=>g.years.has(y)))&&"　各公开局没有共同覆盖的申请年，年度变化可能来自样本来源变化。"}
      </p>}
      {panel&&matched.length===panel.count&&items.length>matched.length&&<div className="pc-between pc-note">
        <span>{panel.description}</span>
        <button className="pc-link" disabled={busy||data.historical}
          onClick={()=>analyze(matched,"四组可比样本","subjects")}>仅看四组可比样本 · {format(matched.length)} 件 →</button>
      </div>}
      {enriched&&dim!=="applicants"&&<p className="pc-note">
        {dimensions[dim]}有记录 {format(items.filter(row=>labelsFor(row,dim).length).length)} / {format(items.length)} 件。
        {data.geography_note||"中国样本按申请记录地址，美国样本按机构申请人地址。城市栏可能包含地区。公开局与申请人来源分别统计，样本占比不能推算全球份额。"}
      </p>}
      {dim==="countries"&&items.every(d=>!d.countries.length)?<div className="pc-box pc-empty">本组 {items.length} 件均缺少申请人来源地，无法绘制地域排名。<button className="pc-link" onClick={()=>update({...clear,dim:"applicants"})}>改看申请人</button></div>:
      !items.length?<div className="pc-box pc-empty">当前集合没有申请，请调整筛选。</div>:
      <div className="pc-grid">
        <div className="pc-stack"><section className="pc-box">
          <div className="pc-between"><h2>{dimensions[dim]}{tab==="evolution"?" × 申请年":"分布"}</h2>
            {tab==="evolution"?<div className="pc-tabs"><button aria-pressed={!share} onClick={()=>setShare(false)}>件数</button><button aria-pressed={share} onClick={()=>setShare(true)}>年内占比</button></div>:<span className="pc-chip">按申请去重</span>}</div>
          {list.length>12&&<div className="pc-between pc-filter"><input type="search" placeholder={"查找"+dimensions[dim]} aria-label="查找分组" value={filter} onChange={e=>{setFilter(e.target.value);setOffset(0)}}/>
            <small>共 {matches.length} 组 · 第 {Math.floor(offset/12)+1} 页</small><button className="pc-link" disabled={!offset} onClick={()=>setOffset(offset-12)}>上一页</button><button className="pc-link" disabled={offset+12>=matches.length} onClick={()=>setOffset(offset+12)}>下一页</button></div>}
          {tab==="evolution"?<>
            <div className="pc-heat-wrap" ref={heat}><div className="pc-heat" style={{gridTemplateColumns:"minmax(126px,1.8fr) repeat("+years.length+", minmax("+(share?60:39)+"px, 1fr))"}}>
              <small>年度总量</small>
              {years.map(y=><button key={y} className="pc-column" disabled={!totals.has(y)} aria-label={y+"年全部申请"} onClick={()=>pick("*",y)}>{totals.get(y)||"—"}<i style={{height:40*(totals.get(y)||0)/yearPeak}}/></button>)}
              <small>分组 / 合计</small>{years.map(y=><strong className={year===y?"hot":""} key={y}>{y}</strong>)}
              {shown.map(g=><div className="pc-band" key={g.key}>
                <button className={"pc-group "+(g===selected?"hot":"")} onClick={()=>pick(g.key)}><span>{g.label}</span><small>{g.rows.length}</small></button>
                {years.map(y=>{
                  const n=g.years.get(y)||0, total=totals.get(y)||0;
                  const value=share?percent(n,total):!total?"—":n;
                  const intensity=total?Math.ceil((share?n/total*100:n)*5/peak):0;
                  return <button key={y} className={"pc-cell tone"+intensity} aria-pressed={g===selected&&y===year} disabled={!n} title={g.label+" · "+y+" 年 · "+n+" 件"} aria-label={g.label+" "+y+" 年 "+n+" 件"} onClick={()=>pick(g.key,y)}>{value}</button>;
                })}</div>)}
            </div></div>
            <div className="pc-between pc-summary"><small>浅 → 深　{share?"年内占比":"申请件数"}　·　— 无样本</small><button className="pc-link" onClick={()=>go({tab:"topic",year:null})}>查看全部年份 · {selected?.rows.length??items.length} 件 →</button></div>
            <details><summary>查看等价表格</summary><div className="pc-overflow"><table><thead><tr><th>分组</th>{years.map(y=><th key={y}>{y}</th>)}</tr></thead><tbody>{shown.map(g=><tr key={g.key}><th>{g.label}</th>{years.map(y=><td key={y}><button disabled={!g.years.has(y)} onClick={()=>drill(g.key,y)}>{totals.has(y)?g.years.get(y)||0:"—"}</button></td>)}</tr>)}</tbody></table></div></details>
          </>:<div className="pc-bars">{shown.map(g=><button key={g.key} aria-pressed={selected===g} onClick={()=>pick(g.key)}><span>{g.label}</span><i><i style={{width:100*g.rows.length/barMax+"%"}}/></i><b>{format(g.rows.length)} 件</b></button>)}</div>}
          {!shown.length&&<p>未找到匹配的分组。</p>}
          {tab!=="evolution"&&<div className="pc-between pc-summary"><strong>{selected?.label}</strong>
            {tab==="topic"?<button className="btn primary" onClick={()=>go({tab:"evolution",dim,group:selected?.key||null,year:year||null})}>看年度演化 →</button>:<button className="btn secondary" disabled={busy||data.historical||!segment.length} onClick={()=>analyze(segment,label,"topic")}>分析主体技术 →</button>}</div>}
        </section>
        {tab==="evolution"&&selected&&previous&&<section className="pc-box">
          <div className="pc-between"><h2>{selected.label} · 两年对照</h2><small>按申请年统计</small></div>
          <div className="pc-pair">{[previous,year].map(y=><button disabled={!selected.years.has(y)} key={y} onClick={()=>drill(selected.key,y)}>
            <span>{y} 年</span><b>{selected.years.get(y)||0} 件</b><p>当年 {totals.get(y)||0} 件 · 占 {percent(selected.years.get(y)||0,totals.get(y)||0)}</p>
            <small>{subset(selected.rows,y)[0]?.number}</small></button>)}</div>
        </section>}
        {dim==="applicants"&&methods.length>0&&<details className="pc-box">
          <summary>按申请人筛选技术方法</summary>

          <div className="pc-overflow"><table className="pc-matrix"><thead><tr><th>申请人</th>{methods.map(m=><th key={m.id}>{m.label}</th>)}</tr></thead>
            <tbody>{shown.map(g=><tr key={g.key}><th>{g.label}</th>{methods.map(m=>{
              const members=g.rows.filter(row=>labelsFor(row,"methods").includes(m.id));
              const name=g.label+" · "+m.label;
              return <td key={m.id}><button className="pc-cell" aria-label={name+" "+members.length+" 件"} disabled={!members.length||busy||data.historical}
                onClick={()=>analyze(members,name,"search")}>{members.length}</button></td>;
            })}</tr>)}</tbody></table></div>
        </details>}
        <p className="pc-note">{dim==="topic"?"来源主题取自导入表。":"按申请去重，同一申请可计入多组。"}{tab==="evolution"&&years.length>0&&"申请年 "+years[0]+"–"+years.at(-1)+"，末年可能未收全。"}</p>
        {tab==="evolution"&&<details className="pc-box"><summary>引证关系</summary><p>当前数据没有可核查的引用方向、两端标识及出处，仅提供年度分布和单件向量相似项。</p></details>}</div>
        <aside className="pc-box pc-proof">
          <small>当前选择</small><h2>{label}</h2><div className="pc-count">{format(segment.length)} <span>件申请</span></div>
          <p>{year?"占 "+year+" 年 "+(totals.get(year)||0)+" 件申请的 "+percent(segment.length,totals.get(year)||0):"占当前集合 "+percent(segment.length,items.length)}</p>
          {dim==="offices"&&selected&&<button className="pc-link" disabled={busy||data.historical}
            onClick={()=>analyze(segment,label,"subjects")}>查看这组申请人的来源地 →</button>}
          {segment.slice(0,3).map(preview)}
          <button className="pc-link pc-all" disabled={!segment.length} onClick={()=>drill()}>查看全部 {format(segment.length)} 件 →</button>
          {evidenceButtons(segment,label)}
          {overlapCount<collectionCount&&scopeButtons(segment,label)}
          {semantic&&<button className="pc-link pc-all" onClick={()=>go({tab:"search",dim,within:"1",group:selected?.key||"*",year:year||null,sourceTab:tab})}>逐件核验标签</button>}
        </aside>
      </div>}
    </>}
    {scopeAction&&<Modal title={scopeAction.operation==="new"?"创建新研究":scopeAction.operation==="add"?"加入研究范围":"设为研究范围"} close={()=>setScopeAction(undefined)}>
      <div className="pc-confirm">
        <p>本次选定 {format(scopeAction.preview.count)} 件申请，{scopeAction.operation==="new"?"用于独立研究":scopeAction.research_id?"更新本研究范围":"更新项目研究范围"}。</p>
        {scopeAction.preview.cross_dataset&&<p>当前研究数据 {researchVersion?.name||scopeAction.preview.previous_version||"未绑定"} → 新研究数据 {libraries?.items.find(v=>v.id===scopeAction.preview.new_version)?.name||scopeAction.preview.new_version}</p>}
        <div className="pc-scope-change"><div><small>当前研究范围</small><strong>{scopeAction.preview.previous_count ? format(scopeAction.preview.previous_count)+" 件":"待确定"}</strong></div>
          <span>→</span><div><small>{scopeAction.operation==="new"?"新研究范围":"更新后的研究范围"}</small><strong>{format(scopeAction.preview.new_count)} 件</strong></div></div>
        <p>{scopeAction.operation==="new"?"将按所选专利创建独立研究，可进一步完善研究目标与范围。":"确认后将生成研究范围的新版本，已有分析与报告可按原口径回查。"}</p>
        {scopeAction.operation==="add"&&<p>其中重合 {format(scopeAction.preview.count+scopeAction.preview.previous_count-scopeAction.preview.new_count)} 件，新增 {format(scopeAction.preview.new_count-scopeAction.preview.previous_count)} 件。</p>}
        {scopeAction.preview.full_dataset&&<label className="radio-choice"><input type="checkbox" disabled={busy} checked={!!scopeAction.confirm_all} onChange={e=>setScopeAction({...scopeAction,confirm_all:e.target.checked})} />
          确认分析「{version?.name || scopeAction.preview.new_version}」全部 {format(scopeAction.preview.new_count)} 件，若开展全量分类需逐件处理。</label>}
        <ErrorNotice error={problem}/>
        <div className="pc-actions"><button className="btn secondary" disabled={busy} onClick={()=>setScopeAction(undefined)}>取消</button>
          <button className="btn primary" disabled={busy||!!scopeAction.preview.full_dataset&&!scopeAction.confirm_all} onClick={()=>confirmScope(scopeAction)}>{busy?"正在提交…":"确认"+(scopeAction.operation==="new"?"创建":"更新")}</button></div>
      </div>
    </Modal>}
    {patent&&!action&&!scopeAction&&<Single key={patent.id} row={patent} detail={detail} error={detailError||problem} data={data!}
      close={closePatent}
      expand={selection&&!data?.historical?()=>go({...reset,tab:"search",focusId:patent.id,
        searchScope:patent.in_research===false?"dataset":"research",searchDataset:patent.in_research===false?data?.version||null:null,classId:patent.in_research===false?null:data?.analysis_id||null}):undefined}
      previous={drawer.length>1?()=>setDrawer(drawer.slice(0,-1)):undefined}
      open={id=>setDrawer([...drawer,id])}
      group={selection||overlapCount===collectionCount?(kind,key,evolution)=>go({tab:evolution?"evolution":"topic",dim:kind,group:key,
        year:evolution?patent.date.slice(0,4):null,exploratory:overlapCount===collectionCount?null:"1"}):undefined}
      allowFormal={hasScope&&!crossDataset&&patent.in_research!==false&&(tab==="search"||overlapCount===collectionCount)}
      revise={(dimension,theme_ids)=>setAction({kind:"correct",rows:[patent],label:patent.number,corrections:[{application_id:patent.id,dimension,theme_ids}]})}
      actions={<>{evidenceButtons([patent],patent.number)}{scopeButtons([patent],patent.number)}</>}/>}
    {action&&<Modal title={action.kind==="report"?"加入导航报告":action.kind==="correct"?"保存分类修订":"运行语义分类"} wide={action.kind==="correct"&&action.rows.length>1} close={()=>setAction(undefined)}>
      <div className="pc-confirm"><h3>{action.label} · {format(action.whole?resultCount:action.rows.length)} 件申请</h3>
        <p>数据 {data?.version.slice(0,8)}　{action.rows.slice(0,3).map(d=>d.number).join("、")}{(action.whole?resultCount:action.rows.length)>3?" 等":""}</p>
        {action.kind==="report"?<><label>证据段落标题<input value={section} maxLength={160} onChange={e=>setSection(e.target.value)}/></label>
          <details><summary>{action.whole&&action.rows.length<resultCount?"查看本页 "+action.rows.length+" 件引用":"核对全部 "+action.rows.length+" 件引用"}</summary><div className="pc-editbox">{action.rows.map((d,i)=><p key={d.id}>{patentCitation(d,i+1)}</p>)}</div></details>
          {latest&&<label>插入位置<select value={after} onChange={e=>setAfter(e.target.value)}><option value="">报告末尾</option>
            {(report?.content?.blocks||[]).filter((b:Json)=>b.type==="heading").map((b:Json)=><option key={b.id} value={b.id}>{b.text} · 标题下方</option>)}</select></label>}
          <p>{latest?"将专题证据附加至所选位置，生成新修订，旧版可回查。":"将按所选集合生成首份统计报告，保留全部申请作为该版依据。"}</p>
          {latest!==(project.current_report_version_id||undefined)&&<p role="alert">报告已更新。请关闭并重新选择新版本中的位置，输入的段落标题已保留。</p>}</>:
          <p>{action.kind==="correct"?"更改将产生独立的分类版本，原版本可继续查阅。":"仅处理以上集合，按每批最多 "+data?.batch_size+" 件抽取技术方法、基础要素和应用场景。会调用已配置模型，已缓存内容可复用。"}</p>}
        {action.kind==="correct"&&action.rows.length>1&&<BatchReview rows={action.rows} changes={action.corrections||[]}
          onChange={corrections=>setAction({...action,corrections})} data={data!} url={id=>base+"/explore/"+id+"?"+context}/>}
        <ErrorNotice error={problem}/>
        {!data?.confirmed?<button className="btn primary" onClick={()=>go({tab:"scope"})}>先确认研究范围 →</button>:
        <button className="btn primary" disabled={busy||(action.kind==="correct"&&!action.corrections?.length)||(action.kind==="report"&&latest!==(project.current_report_version_id||undefined))} onClick={()=>execute(action)}>{busy?"正在提交…":action.kind==="report"?"确认写入新版本":action.kind==="correct"?"确认保存":"开始分类"}</button>}
      </div></Modal>}
  </section>;
}

function BatchReview({rows, changes, onChange, data, url}: {
  rows: Applicant[]; changes: Correction[]; onChange:(changes:Correction[])=>void; data:Json; url:(id:string)=>string;
}) {
  const [index,setIndex]=useState(0);
  const [dim,setDim]=useState<Dimension>("methods");
  const row=rows[index], {data:detail,error}=useApi(url(row.id));
  const matches=(c:Correction)=>c.application_id===row.id&&c.dimension===dim;
  const original=labelsFor(row,dim), labels=changes.find(matches)?.theme_ids||original;
  function change(ids:string[]) {
    const rest=changes.filter(c=>!matches(c));
    if(ids.length!==original.length||ids.some(id=>!original.includes(id)))rest.push({application_id:row.id,dimension:dim,theme_ids:ids});
    onChange(rest);
  }
  return <div className="pc-review">
    <div className="pc-between"><button className="pc-link" disabled={!index} onClick={()=>setIndex(index-1)}>上一件</button>
      <strong>{index+1} / {rows.length}　{row.number}</strong>
      <button className="pc-link" disabled={index===rows.length-1} onClick={()=>setIndex(index+1)}>下一件</button></div>
    <h3>{row.title}</h3><ErrorNotice error={error}/>
    <p key={row.id} className="pc-review-text">{detail?.abstract||(!detail?"正在加载摘要…":"缺少摘要")}</p>
    {detail?.reasons?.map((reason:string,i:number)=><p key={i}>{reason}</p>)}
    <div className="pc-line">{semantics.map(k=><button key={k} aria-pressed={dim===k} onClick={()=>setDim(k)}>{dimensions[k]}</button>)}</div>
    <div className="pc-editbox">{(data.taxonomy[dim]||[]).map((t:Theme)=><label key={t.id}><input type="checkbox"
      checked={labels.includes(t.id)} disabled={!detail} onChange={e=>change(e.target.checked?[...labels,t.id]:labels.filter(id=>id!==t.id))}/>{t.label}</label>)}</div>
    <details><summary>待保存 {changes.length} 项改动 · 未改动的标签保持原样</summary>
      {changes.map(c=><p key={c.application_id+c.dimension}>{rows.find(r=>r.id===c.application_id)?.number} · {dimensions[c.dimension]} → {
        c.theme_ids.map(id=>data.taxonomy[c.dimension].find((t:Theme)=>t.id===id)?.label).join("、")||"未归类"}</p>)}</details>
  </div>;
}

type SingleProps = {row: Applicant; detail?: Json; data: Json; error: unknown; close: ()=>void; expand?:()=>void; previous?:()=>void;allowFormal:boolean;
  open:(id:string)=>void; group?:(kind:Dimension,key:string,evolution?:boolean)=>void;
  revise:(dimension:Dimension,keys:string[])=>void;actions:React.ReactNode};
function Single({row,detail,data,error,close,expand,previous,open,group,revise,actions,allowFormal}:SingleProps) {
  const dialog=useRef<HTMLDialogElement>(null);
  useEffect(()=>{const element=dialog.current!;element.showModal();return ()=>element.close();},[]);
  const items:Applicant[]=data.items;
  const collectionCount=data.total_count??items.length;
  const [editing, setEditing]=useState<Dimension>();
  const [tags, setTags]=useState<string[]>([]);
  const quotes:Json[]=detail?.assignment?.evidence||[];
  const reviewed=semantics.filter(dim=>detail?.assignment?.review_history?.[dim]);
  const peers=Object.keys(detail?.assignment?.neighbours||{});
  const geo=detail?.geography;
  const intervals=quotes.map(q=>({start:detail?.abstract.indexOf(q.quote),length:q.quote?.length||0}))
    .filter(p=>p.start>=0&&p.length>0).sort((a,b)=>a.start-b.start);
  let end=0;
  const text=intervals.map((p,i)=>{
    if(p.start<end)return null;
    const before=detail?.abstract.slice(end,p.start);end=p.start+p.length;
    return <span key={i}>{before}<mark>{detail?.abstract.slice(p.start,end)}</mark></span>;
  });
  return <dialog className="pc-drawer" aria-label="单件探索" ref={dialog} onCancel={close} onClick={e=>{if(e.target===e.currentTarget)close();}}>
    <div><header className="pc-between">{previous?<button className="pc-link" onClick={previous}>← 上一件</button>:<b>单件探索</b>}<button className="pc-link" aria-label="关闭单件" onClick={close}>关闭 ×</button></header>
    <div className="pc-body">
      <small>申请号 {row.number} · 申请日 {row.date}</small><h2>{row.title}</h2>
      <span className="pc-chip">{row.in_research===false?"研究范围外":"已在研究范围"}</span>
      <section><h3>引用此专利</h3><p className="patent-citation">{patentCitation(row,1)}</p>
        {detail&&detail.publications.length>1&&<small>全部公开记录　{detail.publications.join("、")}</small>}</section>
      {geo&&<section>
        <h3>{geo.location_scope}</h3>
        {geo.locations.map((loc:Json,i:number)=><p key={i}>{loc.applicant&&loc.applicant+" · "}
          {Array.from(new Set([loc.country,loc.province,loc.city].filter(Boolean))).join(" · ")}
          {loc.review&&<small>（{loc.review}）</small>}</p>)}
        {!geo.locations.length&&<p>未核实申请人来源地</p>}
        {geo.other_publication_clues?.map((hint:Json)=><p key={hint.name}>
          同名线索　{hint.name} 在其他 {hint.families} 个同族的记录中列为{hint.country}，未计入地域统计。
        </p>)}
        {!!geo.pct_numbers?.length&&<p>PCT 申请号　{geo.pct_numbers.join("、")}</p>}
        {geo.grant_number&&<p>授权公告　{geo.grant_number} · {geo.grant_date}</p>}
        {geo.offices?.includes("WO")&&<p>PCT 国际公布，各国家或地区阶段的授权情况需分别核查。</p>}
        {!!geo.national_grants?.length&&<details><summary>已匹配国家或地区阶段授权公告 {geo.national_grants.length} 条</summary>
          {geo.national_grants.map((p:Json)=><p key={p.publication}>{p.publication}　{p.date}</p>)}
        </details>}
        {geo.family_id&&<details><summary>同族编号　{geo.family_id} · 已关联 {geo.family_publications.length} 条公开文献</summary>
          {geo.family_review&&<p>{geo.family_review}。另一编号为 {geo.alternate_family_id}。</p>}
          {geo.family_publications.map((p:Json)=><p key={p.publication}>{p.publication}　{p.date}</p>)}
        </details>}
        {geo.lapse_date&&<p>维持费失效事件　{geo.lapse_date}</p>}
        <small>同族与历史事件仅部分收录，当前法律状态需另行核验。</small>
      </section>}
      <div className="pc-line">{row.ipc.map(code=>group?<button key={code} className="pc-chip" onClick={()=>group("ipc",code)}>{code} ↗</button>:<span key={code} className="pc-chip">{code}</span>)}</div>
      {group&&<div className="pc-line">{row.topic&&<button className="pc-link" onClick={()=>group("topic",row.topic!)}>同主题 · {row.topic}{items.length===collectionCount?" "+items.filter(r=>r.topic===row.topic).length+" 件":""} →</button>}
      {(row.topic||row.ipc[0])&&<button className="btn secondary" onClick={()=>group(row.topic?"topic":"ipc",row.topic||row.ipc[0],true)}>看本年演化</button>}</div>}
      <div className="pc-line"><small>在当前 {format(collectionCount)} 件内探索</small>{expand&&<button className="pc-link" onClick={expand}>扩大至{row.in_research===false?"全部专利":"研究范围"} ↗</button>}</div>
      <ErrorNotice error={error}/>
      <section><div className="pc-between"><h3>语义分类依据</h3><span className="pc-chip">{row.status==="classified"?"完整归类":row.status==="review"?"待复核":"待分类"}</span></div>
        {semantics.map(key=>{
          const themes:Theme[]=data.taxonomy[key]||[], labels=labelsFor(row,key);
          return <div className="pc-line" key={key}><strong>{dimensions[key]}</strong>
            {labels.map(v=>group?<button className="pc-link" key={v} onClick={()=>group(key,v)}>{themes.find(t=>t.id===v)?.label||v} ↗</button>:<span key={v}>{themes.find(t=>t.id===v)?.label||v}</span>)}
            {!labels.length&&<span>{row.status?"未归类":"尚无结果"}</span>}
            {row.status&&!data.historical&&allowFormal&&<button className="pc-edit" onClick={()=>{setEditing(key);setTags(labels)}}>校正</button>}
          </div>;
        })}
        {editing&&<div className="pc-editbox"><b>校正{dimensions[editing]}</b>
          {data.taxonomy[editing]?.map((t:Theme)=><label key={t.id}><input type="checkbox" checked={tags.includes(t.id)} onChange={e=>setTags(e.target.checked?[...tags,t.id]:tags.filter(v=>v!==t.id))}/>{t.label}</label>)}
          <button className="btn secondary" onClick={()=>revise(editing,tags)}>保存为新版本</button></div>}
        {reviewed.length>0&&<details><summary>混合复核 · {reviewed.map(k=>dimensions[k]).join("、")}</summary>
          {reviewed.map(dim=>{
            const prior=detail!.assignment.review_history[dim];
            const name=(e:Json)=>{
              const parent=data.taxonomy[dim]?.find((t:Theme)=>t.id===e.theme_id);
              return e.label+(parent?"（"+parent.label+"）":"");
            };
            const before=[...new Set<string>([...prior.evidence,...prior.unmapped].map(name))];
            const now=quotes.filter(q=>q.dimension===dim).map(name);
            return <p key={dim}><b>{dimensions[dim]}</b>　{before.join("、")||"缺少归属"} → {now.join("、")||"待复核"}</p>;
          })}
          {peers.length>0&&<small>向量与 IPC 匹配 {peers.length} 件相近申请，分类依据见本件原文。</small>}
        </details>}
        {detail?.assignment?.unmapped_evidence?.map((item:Json,i:number)=><blockquote key={i}>
          <strong>待核对标签 · {item.label}</strong><p>{item.quote}</p><small>尚未计入主题统计</small>
        </blockquote>)}
        {detail?.reasons?.map((reason:string,i:number)=><p className="pc-reason" key={i}>{reason}</p>)}
        {quotes.length>0&&<details><summary>查看 {quotes.length} 条分类依据</summary>{quotes.map((q,i)=><p key={i}><b>{q.label}</b>　{q.quote}</p>)}</details>}
      </section>
      <section><h3>摘要原文</h3><small>{detail?data.version.slice(0,8)+" · "+detail.sheet+" 第 "+detail.row+" 行":"加载中…"}</small>
        <p className="pc-abstract">{text}{detail?.abstract.slice(end)||(!detail?.abstract&&detail?"缺少摘要":"")}</p>{actions}
      </section>
      <section><h3>集合内相似申请</h3><small>按向量余弦相似度取前 5 件</small>
        {detail?.indexed===false&&<p>当前申请的向量暂不可用。</p>}
        {detail?.indexed&&!detail.similar.length&&<p>当前集合没有其他可比申请。</p>}
        {detail?.similar.map((neighbor:Json)=>{
          const other=items.find(d=>d.id===neighbor.id)||neighbor;
          return other&&<button className="pc-patent" key={other.id} onClick={()=>open(other.id)}><small>{other.number}　相似度 {neighbor.score.toFixed(3)}{peers.includes(other.id)?" · IPC 匹配":""}</small><b>{other.title}</b></button>;
        })}
      </section>
    </div></div>
  </dialog>;
}
