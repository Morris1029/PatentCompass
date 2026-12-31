import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { setImmediate } from "node:timers/promises";
import ts from "typescript";

const require = createRequire(import.meta.url);
const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
const reactUrl = moduleUrl(`
  let hooks=[], cursor=0, effectCursor=0, effects=[], pendingEffects=[], enabled=false;
  export function reset(){hooks=[];cursor=0;effects=[];pendingEffects=[];enabled=false;}
  export function beginRender(){cursor=0;effectCursor=0;}
  export function enableEffects(){enabled=true;}
  export function flushEffects(){while(pendingEffects.length)pendingEffects.shift()();}
  export function useEffect(fn,deps){
    const i=effectCursor++;
    if(!enabled)return;
    const prior=effects[i];
    if(prior&&deps&&deps.length===prior.deps?.length&&deps.every((value,index)=>Object.is(value,prior.deps[index])))return;
    effects[i]={deps};
    pendingEffects.push(()=>{prior?.cleanup?.();effects[i].cleanup=fn();});
  }
  export function useMemo(fn){return fn();}
  export function useRef(value){const i=cursor++;return hooks[i]??= {current:value};}
  export function useState(value){const i=cursor++;if(!(i in hooks))hooks[i]=value;return [hooks[i],next=>{hooks[i]=typeof next==="function"?next(hooks[i]):next;}];}
`);
const navigationUrl = moduleUrl(`
  let query="";
  export function configure(value){query=value;}
  export function useSearchParams(){return new URLSearchParams(query);}
`);
const apiUrl = moduleUrl(`
  export const requests=[], writes=[];
  let pending=false;
  export function setPending(value){pending=value;}
  let researchVersion="version";
  export function setResearchVersion(value){researchVersion=value;}
  export function reset(){requests.length=0;writes.length=0;researchVersion="version";}
  export function useApi(path){
    if(!path)return {};
    requests.push(path);
    if(path==="/api/exploration/versions")
      return {data:{items:[{id:"version",name:"全球专利分层样本",total:20000,indexed:20000,default:true},{id:"us",name:"美国多领域专利",total:1000,indexed:1000}]}};
    const query=new URL(path,"http://localhost").searchParams;
    const saved=query.has("selection_id"), dataset=query.get("search_scope")==="dataset"||saved;
    const version=saved?(query.get("selection_id").startsWith("us-")?"us":"version"):query.get("search_dataset_version_id")||researchVersion;
    const datasetCount=version==="us"?1000:20000, crossDataset=version!==researchVersion;
    const count=saved?60:dataset?datasetCount:229, offset=Number(query.get("offset")||0);
    const limit=query.has("limit")?Number(query.get("limit")):count;
    const items=Array.from({length:Math.min(limit,count-offset)},(_,i)=>{
      const n=offset+i+1;
      return {id:"p"+n,number:"CN"+n,title:"专利 "+n,date:"2024-01-01",applicants:[],ipc:["G06V"],countries:[],in_research:!dataset};
    });
    return {data:{items,version,research_version:researchVersion,cross_dataset:crossDataset,scope:"scope",dataset_count:datasetCount,research_count:pending?null:229,total_count:count,
      research_overlap_count:dataset?0:229,scope_application_count:pending?null:229,search_scope:dataset?"dataset":"research",
      label:saved?"检索结果":undefined,confirmed:!pending,historical:false,choices:[],taxonomy:{},mode:saved?"keywords":"field"}};
  }
  export async function post(path,body){
    writes.push({path,body});
    if(path.endsWith("/scope")){
      if(pending)return {count:20000,previous_count:null,new_count:20000,full_dataset:true};
      const crossDataset=body.selection_id.startsWith("us-");
      return {count:2,previous_count:229,new_count:crossDataset?2:231,scope_version_id:body.preview?"scope":"scope-new",research_id:body.operation==="new"?"new-research":"research",cross_dataset:crossDataset,previous_version:researchVersion,new_version:crossDataset?"us":"version"};
    }
    return {id:body.version==="us"?"us-set":"new-set",count:body.ids?.length||60};
  }
  export function put(){}
  export async function refresh(){}
  export function terminal(){return false;}
  export function useReportVersion(){return {};}
`);
const componentUrl = moduleUrl("export default function Component(){return null;}");
const imports = {
  react: reactUrl, "next/navigation": navigationUrl, "@/lib/api": apiUrl,
  "@/lib/store": moduleUrl("export function useStore(){}"),
  "@/lib/exploration": pathToFileURL(require.resolve("../src/lib/exploration.ts")).href,
  "@/lib/patent-citation": pathToFileURL(require.resolve("../src/lib/patent-citation.ts")).href,
  "./shared": moduleUrl("export function Modal(){} export function ErrorNotice(){}"),
  "./workspace-icon": componentUrl,
  "./research-overview": moduleUrl("export function AnnualTrend(){}"),
};
const { outputText } = ts.transpileModule(readFileSync(new URL("../src/components/explorer.tsx", import.meta.url), "utf8"), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext },
});
const { default: Explorer } = await import(moduleUrl(outputText.replace(/from ["']([^"']+)["']/g, (_, name) => `from "${imports[name] || pathToFileURL(require.resolve(name)).href}"`)));
const { beginRender, reset: resetHooks, enableEffects, flushEffects } = await import(reactUrl);
const { configure } = await import(navigationUrl);
const { requests, writes, reset: resetApi, setResearchVersion, setPending } = await import(apiUrl);
const destinations = [];
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node?.props ? [node,...nodes(node.props.children)] : [];
const text = node => Array.isArray(node) ? node.map(text).join("") : node?.props ? text(node.props.children) : typeof node==="string"||typeof node==="number" ? String(node) : "";
function render(query,tab="search",fresh=true,researchVersion="version",effects=false,pending=false,scopeTarget){
  if(fresh){resetHooks();resetApi();destinations.length=0;}
  if(effects)enableEffects();
  setResearchVersion(researchVersion);
  setPending(pending);
  configure(query);
  beginRender();
  const tree=nodes(Explorer({project:{id:"project",research_id:"research",scope:{status:pending?"pending":"selection"},scope_version_id:"scope",dataset_version_id:researchVersion,revision:7},scopeTarget,tab,navigate:change=>destinations.push(change)}));
  if(effects)flushEffects();
  return tree;
}
const button = (tree,pattern) => tree.find(node=>node.type==="button"&&pattern.test(text(node)));
const select = (tree,n) => tree.find(node=>node.props["aria-label"]==="选择 CN"+n).props.onChange({target:{checked:true}});
const listRequest = () => new URL(requests.findLast(path=>path.includes("/explore?")),"http://localhost").searchParams;

test("pending scope shows only first replacement and all records require explicit consent",async()=>{
  const view=(fresh=false)=>render("searchScope=research","search",fresh,"version",false,true);
  const tree=view(true);
  assert.equal(listRequest().get("search_scope"),"dataset");
  assert.ok(tree.some(n=>text(n)==="当前研究范围 待确定"));
  assert.equal(button(tree,/^加入研究范围$/),undefined);
  assert.equal(button(tree,/^创建新研究$/),undefined);
  assert.ok(button(tree,/查看当前研究范围/).props.disabled);
  assert.ok(tree.find(n=>n.props.name==="region"&&n.props.value==="research").props.disabled);
  button(tree,/全选 20,000 件/).props.onClick();
  button(view(),/^设为研究范围$/).props.onClick();
  await setImmediate();
  assert.ok(button(view(),/^确认更新$/).props.disabled);
  const confirm=view().find(n=>n.type==="label"&&text(n).includes("确认分析"));
  nodes(confirm).find(n=>n.props.type==="checkbox").props.onChange({target:{checked:true}});
  button(view(),/^确认更新$/).props.onClick();
  await setImmediate();
  assert.equal(writes.at(-1).body.confirm_all,true);
  assert.equal(writes.at(-1).body.operation,"replace");
});

test("opening ordinary search reads one page of the dataset and separates research counts",()=>{
  const tree=render("pg=2");
  assert.equal(listRequest().get("search_scope"),"dataset");
  assert.equal(listRequest().get("search_dataset_version_id"),"version");
  assert.equal(listRequest().get("offset"),"25");
  assert.equal(listRequest().get("limit"),"25");
  const radio=tree.filter(n=>n.type==="input"&&n.props.name==="region");
  assert.deepEqual(radio.map(n=>[n.props.value,n.props.defaultChecked]),[["dataset",true],["research",false],["selection",false]]);
  assert.ok(radio[2].props.disabled);
  assert.ok(tree.some(n=>n.type==="h2"&&text(n)==="全部专利 · 20,000 件"));
  assert.ok(tree.some(n=>text(n)==="当前研究范围 229 件"));
  assert.ok(button(tree,/临时统计这/).props.disabled);
  assert.ok(button(tree,/语义分类/).props.disabled);
});

test("ordinary search defaults to the configured global library even in a project bound to a specialist library",()=>{
  const tree=render("","search",true,"us");
  assert.equal(listRequest().get("search_dataset_version_id"),"version");
  assert.ok(tree.some(n=>text(n)==="检索数据库 全球专利分层样本"));
  assert.ok(tree.some(n=>text(n)==="当前研究数据 美国多领域专利"));
  assert.deepEqual(writes,[]);
});

test("cross-page marks are frozen together before opening temporary statistics",async()=>{
  select(render(""),1);
  select(render("pg=2","search",false),26);
  const tree=render("pg=2","search",false);
  button(tree,/临时统计已选 2 件/).props.onClick();
  await setImmediate();
  assert.deepEqual(writes[0].body.ids,["p1","p26"]);
  assert.equal(writes[0].body.search_scope,"dataset");
  assert.equal(destinations[0].exploratory,"1");
  assert.equal(destinations[0].set,"new-set");
  assert.ok(button(tree,/语义分类/).props.disabled);
  assert.ok(button(tree,/加入报告/).props.disabled);
});

test("the whole frozen search result is reused instead of freezing only the visible page",async()=>{
  const tree=render("set=frozen&pg=2");
  assert.equal(listRequest().get("selection_id"),"frozen");
  assert.equal(listRequest().get("offset"),"25");
  button(tree,/临时统计这 60 件/).props.onClick();
  await setImmediate();
  assert.deepEqual(writes,[]);
  assert.equal(destinations[0].set,"frozen");
  assert.equal(destinations[0].exploratory,"1");
});

test("searching within the current result supplies its exact frozen parent",async()=>{
  const tree=render("set=frozen");
  const form=tree.find(node=>node.type==="form");
  const previousFormData=globalThis.FormData;
  try {
    globalThis.FormData=class{*[Symbol.iterator](){yield ["region","selection"];yield ["q","目标检测"];yield ["mode","auto"];yield ["ipc_exact","exact"];}};
    form.props.onSubmit({preventDefault(){},currentTarget:{}});
    await setImmediate();
    assert.equal(writes[0].body.parent,"frozen");
    assert.equal(writes[0].body.search_scope,"selection");
    assert.equal(writes[0].body.q,"目标检测");
  } finally {globalThis.FormData=previousFormData;}
});

test("a temporary chart reads the complete frozen collection but keeps formal actions disabled",()=>{
  const tree=render("set=frozen&exploratory=1","topic");
  assert.equal(listRequest().get("limit"),null);
  assert.equal(listRequest().get("selection_id"),"frozen");
  assert.ok(tree.some(n=>n.type==="p"&&text(n).includes("探索性统计 · 60 件")));
  assert.ok(button(tree,/语义分类/).props.disabled);
  assert.ok(button(tree,/加入报告/).props.disabled);
});

test("scope selection, preview and confirmation share the project or explicit research target",async()=>{
  for(const target of [{id:"project",revision:4},{id:"project",research_id:"research",revision:7}]){
    const view=(fresh=false)=>render("searchScope=dataset","search",fresh,"version",false,false,target);
    select(view(true),1);
    button(view(),/^设为研究范围$/).props.onClick();
    await setImmediate();
    const confirmation=view();
    assert.ok(confirmation.some(node=>text(node).includes(target.research_id?"更新本研究范围":"更新项目研究范围")));
    button(confirmation,/^确认更新$/).props.onClick();
    await setImmediate();
    assert.equal(writes.length,3);
    for(const call of writes) assert.equal(call.body.research_id,target.research_id);
    for(const call of writes.slice(1)) assert.equal(call.body.expected_revision,target.revision);
  }
});

test("adopting a selection previews and confirms using the same snapshot",async()=>{
  const tree=render("set=frozen");
  select(tree,1);
  select(render("set=frozen","search",false),2);
  button(render("set=frozen","search",false),/^加入研究范围$/).props.onClick();
  await setImmediate();
  const confirmation=render("set=frozen","search",false);
  const preview=writes.find(call=>call.path.endsWith("/scope")&&call.body.preview);
  assert.equal(preview.body.expected_scope_version_id,"scope");
  assert.equal(preview.body.selection_id,"new-set");
  button(confirmation,/^确认更新$/).props.onClick();
  await setImmediate();
  const commit=writes.find(call=>call.path.endsWith("/scope")&&!call.body.preview);
  assert.equal(commit.body.selection_id,preview.body.selection_id);
  assert.equal(commit.body.expected_scope_version_id,preview.body.expected_scope_version_id);
  assert.equal(commit.body.operation,"add");
  assert.equal(destinations.at(-1).searchScope,"research");
});

test("switching libraries clears the old context without writing research data",()=>{
  const query="set=frozen&pg=2&classId=old&searchDataset=version";
  button(render(query),/^切换检索库$/).props.onClick();
  const directory=render(query,"search",false).find(node=>node.props.choose);
  directory.props.choose(directory.props.items.find(item=>item.id==="us"));
  assert.deepEqual(writes,[]);
  const change=destinations.at(-1);
  assert.equal(change.searchDataset,"us");
  assert.equal(change.searchScope,"dataset");
  for(const key of ["set","pg","classId","focusId","group"]) assert.equal(change[key],null);
});

test("a selected search library is independent of research and is used for pagination and detail",()=>{
  const tree=render("searchDataset=us&pg=2&focusId=p26");
  assert.equal(listRequest().get("search_dataset_version_id"),"us");
  assert.equal(listRequest().get("offset"),"25");
  const detailRequest=new URL(requests.find(path=>path.includes("/explore/p26?")),"http://localhost");
  assert.equal(detailRequest.searchParams.get("search_dataset_version_id"),"us");
  assert.ok(tree.some(n=>text(n)==="检索数据库 美国多领域专利"));
  assert.ok(tree.some(n=>text(n)==="当前研究数据 全球专利分层样本"));
  assert.ok(tree.some(n=>n.type==="h2"&&text(n)==="全部专利 · 1,000 件"));
  button(tree,/^查看当前研究范围$/).props.onClick();
  assert.equal(destinations.at(-1).searchScope,"research");
  assert.equal(destinations.at(-1).searchDataset,null);
  assert.deepEqual(writes,[]);
  render("searchDataset=us&searchScope=research");
  assert.equal(listRequest().get("search_dataset_version_id"),null);
  assert.equal(listRequest().get("search_scope"),"research");
});

test("a frozen result retains its own data version regardless of the search target",()=>{
  const tree=render("set=us-frozen&searchDataset=version");
  assert.equal(listRequest().get("selection_id"),"us-frozen");
  assert.equal(listRequest().get("search_dataset_version_id"),null);
  assert.ok(tree.some(n=>text(n)==="检索数据库 美国多领域专利"));
  assert.ok(tree.some(n=>text(n)==="当前研究数据 全球专利分层样本"));
  assert.ok(button(tree,/^加入研究范围$/).props.disabled);
});

test("research scope searches from another library submit the bound dataset version",async()=>{
  const tree=render("searchDataset=us");
  const form=tree.find(node=>node.type==="form");
  const previousFormData=globalThis.FormData;
  try {
    globalThis.FormData=class{*[Symbol.iterator](){yield ["region","research"];yield ["q","目标检测"];yield ["mode","auto"];yield ["ipc_exact","exact"];}};
    form.props.onSubmit({preventDefault(){},currentTarget:{}});
    await setImmediate();
    assert.equal(writes[0].body.version,"version");
    assert.equal(writes[0].body.search_scope,"research");
    assert.equal(destinations.at(-1).searchDataset,null);
  } finally {globalThis.FormData=previousFormData;}
});

test("a pending search survives a rerender of the same URL and is superseded only by a changed URL",async()=>{
  const previousFormData=globalThis.FormData;
  try {
    globalThis.FormData=class{*[Symbol.iterator](){yield ["region","dataset"];yield ["q","目标检测"];yield ["mode","auto"];yield ["ipc_exact","exact"];}};
    for(const next of ["searchDataset=us","searchDataset=version"]){
      const tree=render("searchDataset=us","search",true,"version",true);
      const form=tree.find(node=>node.type==="form");
      form.props.onSubmit({preventDefault(){},currentTarget:{}});
      render(next,"search",false,"version",true);
      await setImmediate();
      assert.equal(writes[0].body.version,"us");
      assert.deepEqual(destinations.map(change=>change.set),next==="searchDataset=us"?["us-set"]:[]);
    }
  } finally {globalThis.FormData=previousFormData;}
});

test("adopting across libraries requires explicit replacement with the previewed revision",async()=>{
  const tree=render("searchDataset=us");
  select(tree,1);
  select(render("searchDataset=us","search",false),2);
  const selected=render("searchDataset=us","search",false);
  assert.ok(button(selected,/^加入研究范围$/).props.disabled);
  assert.ok(button(selected,/语义分类/).props.disabled);
  assert.ok(button(selected,/加入报告/).props.disabled);
  button(selected,/^设为研究范围$/).props.onClick();
  await setImmediate();
  const confirmation=render("searchDataset=us","search",false);
  const preview=writes.find(call=>call.path.endsWith("/scope")&&call.body.preview);
  assert.equal(writes[0].body.version,"us");
  assert.equal(preview.body.expected_revision,7);
  assert.equal(preview.body.selection_id,"us-set");
  assert.ok(confirmation.some(n=>text(n).includes("新研究数据 美国多领域专利")));
  button(confirmation,/^确认更新$/).props.onClick();
  await setImmediate();
  const commit=writes.find(call=>call.path.endsWith("/scope")&&!call.body.preview);
  assert.equal(commit.body.operation,"replace");
  assert.equal(commit.body.expected_revision,preview.body.expected_revision);
  assert.equal(commit.body.selection_id,preview.body.selection_id);
  assert.equal(commit.body.confirmed,true);
  assert.equal(destinations.at(-1).searchScope,"research");
  assert.equal(destinations.at(-1).searchDataset,null);
});

test("creating a study from another library confirms the selected set and opens the new study",async()=>{
  select(render("searchDataset=us"),1);
  button(render("searchDataset=us","search",false),/^创建新研究$/).props.onClick();
  await setImmediate();
  const confirmation=render("searchDataset=us","search",false);
  button(confirmation,/^确认创建$/).props.onClick();
  await setImmediate();
  const commit=writes.find(call=>call.path.endsWith("/scope")&&!call.body.preview);
  assert.equal(commit.body.operation,"new");
  assert.equal(commit.body.confirmed,true);
  assert.equal(destinations.at(-1).research,"new-research");
  assert.equal(destinations.at(-1).searchScope,"research");
  assert.equal(destinations.at(-1).searchDataset,null);
});
