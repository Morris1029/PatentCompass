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
  let hooks=[], cursor=0;
  export function reset(){hooks=[];cursor=0;}
  export function beginRender(){cursor=0;}
  export function useEffect(){}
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
  export function reset(){requests.length=0;writes.length=0;}
  export function useApi(path){
    if(!path)return {};
    requests.push(path);
    if(path==="/api/exploration/versions")
      return {data:{items:[{id:"version",name:"全球专利分层样本",total:20000,indexed:20000}]}};
    const query=new URL(path,"http://localhost").searchParams;
    const saved=query.has("selection_id"), dataset=query.get("search_scope")==="dataset"||saved;
    const count=saved?60:dataset?20000:229, offset=Number(query.get("offset")||0);
    const limit=query.has("limit")?Number(query.get("limit")):count;
    const items=Array.from({length:Math.min(limit,count-offset)},(_,i)=>{
      const n=offset+i+1;
      return {id:"p"+n,number:"CN"+n,title:"专利 "+n,date:"2024-01-01",applicants:[],ipc:["G06V"],countries:[],in_research:!dataset};
    });
    return {data:{items,version:"version",scope:"scope",dataset_count:20000,research_count:229,total_count:count,
      research_overlap_count:dataset?0:229,scope_application_count:229,search_scope:dataset?"dataset":"research",
      label:saved?"检索结果":undefined,confirmed:true,historical:false,choices:[],taxonomy:{},mode:saved?"keywords":"field"}};
  }
  export async function post(path,body){
    writes.push({path,body});
    if(path.endsWith("/scope")){
      return {count:2,previous_count:229,new_count:231,scope_version_id:body.preview?"scope":"scope-new",research_id:"research"};
    }
    return {id:"new-set",count:body.ids?.length||60};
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
const { beginRender, reset: resetHooks } = await import(reactUrl);
const { configure } = await import(navigationUrl);
const { requests, writes, reset: resetApi } = await import(apiUrl);
const destinations = [];
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node?.props ? [node,...nodes(node.props.children)] : [];
const text = node => Array.isArray(node) ? node.map(text).join("") : node?.props ? text(node.props.children) : typeof node==="string"||typeof node==="number" ? String(node) : "";
function render(query,tab="search",fresh=true){
  if(fresh){resetHooks();resetApi();destinations.length=0;}
  configure(query);
  beginRender();
  return nodes(Explorer({project:{id:"project",research_id:"research",scope_version_id:"scope"},tab,navigate:change=>destinations.push(change)}));
}
const button = (tree,pattern) => tree.find(node=>node.type==="button"&&pattern.test(text(node)));
const select = (tree,n) => tree.find(node=>node.props["aria-label"]==="选择 CN"+n).props.onChange({target:{checked:true}});
const listRequest = () => new URL(requests.findLast(path=>path.includes("/explore?")),"http://localhost").searchParams;

test("opening ordinary search reads one page of the dataset and separates research counts",()=>{
  const tree=render("pg=2");
  assert.equal(listRequest().get("search_scope"),"dataset");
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
