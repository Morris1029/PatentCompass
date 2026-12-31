import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import ts from "typescript";

const require = createRequire(import.meta.url);
const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
const reactUrl = moduleUrl(`
  let hooks = [], cursor = 0;
  export function resetHooks() { hooks = []; cursor = 0; }
  export function beginRender() { cursor = 0; }
  export function useEffect() {}
  export function useRef(value) { const index = cursor++; if (!(index in hooks)) hooks[index] = { current: value }; return hooks[index]; }
  export function useState(value) { const index = cursor++; if (!(index in hooks)) hooks[index] = value; return [hooks[index], next => { hooks[index] = typeof next === "function" ? next(hooks[index]) : next; }]; }
`);
const apiUrl = moduleUrl(`
  let failure = false;
  export const deleteCalls = [];
  export function configureFailure(value) { failure = value; deleteCalls.length = 0; }
  export function useApi(path) {
    const published = { report_id: "report", current_research_id: "adopted", current_report_version_id: "report-v1",
      dataset_version_id: "data", scope_version_id: "scope" };
    const data = path === "/api/projects/example" ? { ...published, id: "example", current_analysis_id: null }
      : path === "/api/projects/independent" ? { ...published, id: "independent", current_analysis_id: "own-result" }
      : path === "/api/projects/changed" ? { ...published, id: "changed", scope_version_id: "new-scope" }
      : path === "/api/projects/rebound" ? { ...published, id: "rebound", dataset_version_id: "new-data" }
      : path === "/api/research-versions/adopted" ? { id: "adopted", number: 1, current_revision_id: "report-v1",
          context: { dataset_version_id: "data", scope_version_id: "scope", current_analysis_id: "published-result" } }
      : path?.includes("research-versions/") ? { id: path.split("/").at(-1), number: 2, context: { current_analysis_id: "old-result" } }
      : path === "/api/projects/project/conversations?limit=200" ? { items: [
          { id: "current", project_id: "project", title: "喷淋技术", created_at: new Date().toISOString() },
          { id: "older", project_id: "project", title: "干燥路径", created_at: "2020-01-01T00:00:00Z" },
        ] }
      : path === "/api/conversation-notifications" ? { items: [], running_conversation_ids: ["older"] }
      : path?.includes("conversations/") ? { research_id: "research" }
      : path === "/api/projects/project" ? { id: "project", current_research_id: "research" }
      : { items: [{ id: "project", name: "待删除项目" }] };
    return { data };
  }
  export function useReportVersion() { return {}; }
  export async function api(path, options) {
    if (path === "/api/projects/project/conversations?limit=200&cursor=next%3D") {
      return { items: [{ id: "first", project_id: "project", title: "最初的检索", created_at: "2019-01-01T00:00:00Z" }] };
    }
    deleteCalls.push({ path, options }); if (failure) throw new Error("项目仍有进行中任务"); return { deleted: true };
  }
  export function post() { throw new Error("Navigation must not start a task"); }
  export function refresh() {}
  export function revalidate() {}
  export function listenForRefresh() {}
`);
const storeUrl = moduleUrl(`
  export const forgotten = [];
  const store = { collapsed: false, collapse() {}, readNotices: [], historyCollapsed: false,
    toggleHistory() { store.historyCollapsed = !store.historyCollapsed; } };
  export function useStore(select) { return select(store); }
  useStore.getState = () => ({ forgetProject(id) { forgotten.push(id); } });
`);
const navigationUrl = moduleUrl(`
  let query = "";
  export const destinations = [];
  export function configure(value) { query = value; destinations.length = 0; }
  export function useSearchParams() { return new URLSearchParams(query); }
  export function usePathname() { return "/"; }
  export function useRouter() { return { push(url) { destinations.push(url); } }; }
`);
const emptyComponent = moduleUrl("export default function Component() { return null; }");
const imports = {
  react: reactUrl,
  "next/navigation": navigationUrl,
  "@/lib/api": apiUrl,
  "@/lib/store": storeUrl,
  "@/lib/research": pathToFileURL(require.resolve("../src/lib/research.ts")).href,
  "@/lib/polling": pathToFileURL(require.resolve("../src/lib/polling.ts")).href,
  "./shared": moduleUrl("export function Empty() {} export function ErrorNotice() {} export function Modal() {}"),
  "./project-art": moduleUrl("export function CompassMark() {} export function ProjectArt() {} export function ProjectCovers() {}"),
  "./project-library": emptyComponent,
  "./chat": emptyComponent, "./workbench": emptyComponent, "./report": emptyComponent, "./workspace-icon": emptyComponent,
  "./conversation-notifications": emptyComponent,
  "./management": moduleUrl("export default function Management() {} export function UserMenu() {}"),
  "@/lib/management": pathToFileURL(require.resolve("../src/lib/management.ts")).href,
};
const { outputText } = ts.transpileModule(readFileSync(new URL("../src/components/workspace.tsx", import.meta.url), "utf8"), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext },
});
const { default: Workspace } = await import(moduleUrl(outputText.replace(/from ["']([^"']+)["']/g, (_, name) => `from "${imports[name] || pathToFileURL(require.resolve(name)).href}"`)));
const { configure, destinations } = await import(navigationUrl);
const { beginRender, resetHooks } = await import(reactUrl);
const { deleteCalls, configureFailure } = await import(apiUrl);
const { forgotten } = await import(storeUrl);
const text = node => Array.isArray(node) ? node.map(text).join("") : node?.props ? text(node.props.children) : typeof node === "string" ? node : "";
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node?.props ? [node, ...nodes(node.props.children)] : [];
const renderWorkspace = () => { beginRender(); return Workspace(); };
function clickSection(query, label) {
  configure(query);
  resetHooks();
  const visit = node => {
    if (Array.isArray(node)) return node.flatMap(visit);
    if (!node?.props) return [];
    return [...(node.type === "button" && text(node) === label ? [node] : []), ...visit(node.props.children)];
  };
  const buttons = visit(renderWorkspace());
  assert.equal(buttons.length, 1);
  buttons[0].props.onClick();
  assert.equal(destinations.length, 1);
  return new URL(destinations[0], "http://localhost").searchParams;
}

test("only project chats show the history rail and collapsing it leaves new chat available", () => {
  const rail = () => nodes(renderWorkspace()).find(node => node.props.className === "pc-chat-history");
  for (const query of ["", "view=projects", "project=project&view=report", "project=project&view=workbench", "project=project&management=runs"]) {
    configure(query); resetHooks();
    assert.equal(rail(), undefined);
  }
  configure("project=project&view=chat&conversation=current&research=research&message=target");
  resetHooks();
  const header = nodes(renderWorkspace()).find(node => node.type === "header");
  assert.doesNotMatch(text(header), /历史对话|新对话/);
  const toggle = () => nodes(rail()).find(node => node.props["aria-expanded"] !== undefined);
  assert.equal(toggle().props["aria-expanded"], true);
  toggle().props.onClick();
  assert.equal(toggle().props["aria-expanded"], false);
  assert.equal(destinations.length, 0);
  nodes(rail()).find(node => node.props["aria-label"] === "新对话").props.onClick();
  assert.equal(destinations[0], "/?project=project&view=chat");
  toggle().props.onClick();
  assert.equal(toggle().props["aria-expanded"], true);
});

test("project history groups and filters conversations and opens a selection without stale research", () => {
  configure("project=project&conversation=current&view=chat&research=research&message=old");
  resetHooks();
  const list = nodes(renderWorkspace()).find(node => node.props.renderThread);
  const renderList = () => { beginRender(); return nodes(list.type(list.props)); };
  resetHooks();
  const history = renderList();
  assert.deepEqual(history.filter(node => node.type === "h2").map(text), ["今天", "更早"]);
  assert.equal(history.find(node => node.props.title === "喷淋技术").props["aria-current"], "page");
  assert.ok(history.some(node => node.props["aria-label"] === "正在运行"));
  const search = history.find(node => node.type === "input");
  search.props.onChange({ target: { value: "无匹配" } });
  assert.ok(renderList().some(node => text(node) === "没有匹配的对话"));
  search.props.onChange({ target: { value: "干燥" } });
  const results = renderList().filter(node => node.props.className === "pc-thread");
  assert.deepEqual(results.map(text), ["干燥路径"]);
  results[0].props.onClick();
  assert.equal(destinations[0], "/?project=project&conversation=older&view=chat");
});

test("collapsing history keeps earlier pages and the title filter", async () => {
  configure("project=project&view=chat&conversation=current");
  resetHooks();
  const list = nodes(renderWorkspace()).find(node => node.props.renderThread);
  const page = { ...list.props.page, next_cursor: "next=" };
  const renderList = (collapsed = false) => { beginRender(); return nodes(list.type({ ...list.props, page, collapsed })); };
  resetHooks();
  await renderList().find(node => text(node) === "加载更早的对话").props.onClick();
  assert.equal(renderList().filter(node => node.props.className === "pc-thread").length, 3);
  renderList().find(node => node.type === "input").props.onChange({ target: { value: "检索" } });
  assert.deepEqual(renderList(true), []);
  assert.deepEqual(renderList().filter(node => node.type === "button").map(text), ["最初的检索"]);
});

test("the notification trigger follows the account menu and opens without leaving the workspace", () => {
  configure("project=project&view=workbench&tab=topic");
  resetHooks();
  const tree = nodes(renderWorkspace());
  const account = tree.find(node => node.props.className === "sidebar-account");
  const bells = tree.filter(node => node.props.className === "workspace-notice-button");
  assert.equal(bells.length, 1);
  assert.equal(account.props.children[0].type.name, "UserMenu");
  assert.equal(account.props.children[1], bells[0]);
  assert.equal(bells[0].props["aria-haspopup"], "dialog");
  bells[0].props.onClick();
  const notices = nodes(renderWorkspace()).find(node => node.props.unread instanceof Set);
  assert.ok(notices);
  notices.props.close();
  assert.ok(!nodes(renderWorkspace()).some(node => node.props.unread instanceof Set));
  assert.equal(destinations.length, 0);
});

test("top navigation preserves an explicitly linked historical analysis within the workbench", () => {
  const query = clickSection("project=project&view=workbench&tab=overview&analysis_id=historical-analysis&patent=historical-patent", "态势分析");
  assert.equal(query.get("tab"), "analysis");
  assert.equal(query.get("analysis_id"), "historical-analysis");
  assert.equal(query.get("patent"), "historical-patent");
  assert.equal(query.get("research"), null);
});

const workbench = query => {
  configure("view=workbench&" + query);
  resetHooks();
  return nodes(renderWorkspace()).find(node => node.props.overviewArt);
};

test("result views inherit the adopted research only if the project lacks its own analysis", () => {
  for (const tab of ["overview", "analysis", "layout", "topic", "evolution", "subjects"]) {
    const { project, scopeTarget } = workbench("project=example&tab=" + tab).props;
    assert.equal(project.research_id, "adopted");
    assert.equal(scopeTarget.research_id, undefined);
    assert.equal(project.current_analysis_id, "published-result");
    assert.equal(project.current_report_version_id, "report-v1");
    assert.equal(destinations.length, 0);
  }
  const own = workbench("project=independent&tab=overview").props.project;
  assert.equal(own.current_analysis_id, "own-result");
  assert.equal(own.research_id, undefined);
  const explicit = workbench("project=independent&tab=analysis&research=older").props.project;
  assert.equal(explicit.research_id, "older");
  assert.equal(explicit.current_analysis_id, "old-result");
  assert.equal(workbench("project=example&tab=topic&research=adopted").props.scopeTarget.research_id, "adopted");
});

test("project edits, project mode, linked snapshots and new conversations keep project scope", () => {
  for (const target of ["tab=scope", "tab=data", "tab=search", "tab=layout&scope=project", "tab=overview&analysis_id=old",
      "tab=topic&set=tmp", "tab=subjects&classId=custom", "tab=evolution&job=task", "tab=topic&exploratory=1"]) {
    assert.equal(workbench("project=example&" + target).props.project.research_id, undefined, target);
  }
  for (const query of ["project=example&view=chat", "project=example&view=chat&research=adopted"]) {
    configure(query);
    resetHooks();
    const tree = nodes(renderWorkspace());
    assert.ok(tree.some(node => node.props.className === "pc-scope" && text(node).includes("项目范围 · 待确定")));
    assert.ok(tree.some(node => node.props.project?.id === "example" && node.props.project.current_research_id === "adopted"
      && !node.props.project.research_id && node.props.conversationId === null));
  }
});

test("different scope or dataset requires an explicit choice and identifies the research", () => {
  for (const id of ["changed", "rebound"]) {
    assert.equal(workbench("project=" + id).props.project.research_id, undefined);
    const notice = nodes(renderWorkspace()).find(node => node.props.className === "pc-scope-difference");
    nodes(notice).find(node => node.type === "button").props.onClick();
    const query = new URL(destinations[0], "http://localhost").searchParams;
    assert.equal(query.get("research"), "adopted");
    assert.equal(workbench("project=" + id + "&research=adopted").props.project.current_analysis_id, "published-result");
    assert.ok(nodes(renderWorkspace()).some(node => text(node) === "返回项目范围"));
  }
});

test("switching research resets stale links and returning to project stays explicit", () => {
  workbench("project=example&tab=topic&research=older&conversation=c&analysis_id=a&classId=c&set=s&group=g&version=v&job=j&searchDataset=d");
  const select = () => nodes(renderWorkspace()).find(node => node.props.onSelect && node.props.project).props.onSelect;
  select()("adopted");
  const query = new URL(destinations[0], "http://localhost").searchParams;
  assert.deepEqual(Object.fromEntries(query), { view: "workbench", project: "example", tab: "topic", research: "adopted" });
  workbench("project=example&tab=analysis");
  select()(null);
  const back = new URL(destinations[0], "http://localhost").searchParams;
  assert.equal(back.get("scope"), "project");
  assert.equal(back.get("research"), null);
  assert.equal(clickSection(back.toString(), "布局计划").get("scope"), "project");
  assert.equal(clickSection(back.toString(), "导航报告").get("scope"), null);
});

test("following an analysis or classification link preserves its inherited research", () => {
  for (const link of [{tab: "topic", classId: "source"}, {tab: "layout", analysis_id: "published-result"}]) {
    workbench("project=example").props.navigate(link);
    const query = new URL(destinations[0], "http://localhost").searchParams;
    assert.equal(query.get("research"), "adopted");
    assert.equal(query.get("tab"), link.tab);
  }
});

test("opening patent search from an analysis resets the exploratory context to all patents", () => {
  const query = clickSection("project=project&view=workbench&tab=topic&set=previous&classId=classification&group=method&pg=3&searchDataset=us", "专利检索");
  assert.equal(query.get("tab"), "search");
  assert.equal(query.get("searchScope"), "dataset");
  for (const key of ["set", "classId", "group", "pg", "searchDataset"]) assert.equal(query.get(key), null);
});

test("ordinary analysis navigation leaves a temporary exploration collection", () => {
  const query = clickSection("project=project&view=workbench&tab=topic&set=outside&exploratory=1&classId=classification&searchDataset=us", "技术演化");
  assert.equal(query.get("tab"), "evolution");
  for (const key of ["set", "classId", "exploratory", "searchScope", "searchDataset"]) assert.equal(query.get(key), null);
});

test("entering the workbench from a report retains its research and clears report-only selections", () => {
  const query = clickSection("project=project&view=report&research=research&version=revision&diff=previous&anchor=paragraph", "研究概览");
  assert.equal(query.get("view"), "workbench");
  assert.equal(query.get("research"), "research");
  for (const key of ["version", "diff", "anchor"]) assert.equal(query.get(key), null);
});

test("the header opens the active research report without stale comparison or conversation", () => {
  const query = clickSection("project=project&view=workbench&research=older&conversation=c&version=revision&diff=previous", "查看报告");
  assert.equal(query.get("view"), "report");
  assert.equal(query.get("research"), "older");
  for (const key of ["conversation", "version", "diff"]) assert.equal(query.get(key), null);
});

test("the report navigation follows the viewed research and still opens the adopted report from project mode", () => {
  const query = clickSection("project=project&view=workbench&research=older-research&version=revision&diff=previous", "导航报告");
  assert.equal(query.get("view"), "report");
  assert.equal(query.get("research"), "older-research");
  for (const key of ["version", "diff"]) assert.equal(query.get(key), null);
  assert.equal(clickSection("project=example&view=workbench&scope=project", "导航报告").get("research"), null);
});

test("asking about a report keeps the reader mounted and opens the referenced research thread", () => {
  configure("project=project&view=report&research=research&version=revision");
  resetHooks();
  const report = nodes(renderWorkspace()).find(node => node.props.ask && node.props.project);
  report.props.ask("main-conversation");
  const opened = nodes(renderWorkspace());
  const pane = opened.find(node => node.props.target?.conversation === "main-conversation");
  assert.deepEqual(pane.props.target, { project: "project", research: "research", conversation: "main-conversation" });
  assert.ok(opened.some(node => node.type === report.type && node.key === report.key));
  pane.props.close();
  assert.ok(!nodes(renderWorkspace()).some(node => node.props.target?.conversation));
  assert.deepEqual(destinations, []);
});

test("the guide opens independently and leaves the current workspace in place", () => {
  for (const query of ["", "view=projects", "view=reports"]) {
    configure(query);
    resetHooks();
    const guide = nodes(renderWorkspace()).find(node => text(node) === "使用指南" && node.type === "a");
    assert.equal(guide.props.href, "/guide");
    assert.equal(guide.props.target, "_blank");
    assert.equal(guide.props.rel, "noopener");
  }
});

test("the home workspace defers analysis navigation until a project is selected", () => {
  configure("");
  resetHooks();
  const tree = nodes(renderWorkspace());
  const labels = tree.filter(node => node.type === "button").map(text);
  assert.ok(labels.includes("新建研究"));
  assert.ok(labels.includes("我的项目"));
  assert.ok(labels.includes("报告库"));
  assert.ok(!labels.includes("态势分析"));
  tree.find(node => node.type === "button" && text(node) === "报告库").props.onClick();
  assert.equal(new URL(destinations[0], "http://localhost").searchParams.get("view"), "reports");
});

test("opening a business section exits management and preserves the historical analysis target", () => {
  const query = clickSection("project=project&view=workbench&tab=overview&analysis_id=historical-analysis&management=runs&management_run=task", "态势分析");
  assert.equal(query.get("management"), null);
  assert.equal(query.get("management_run"), null);
  assert.equal(query.get("analysis_id"), "historical-analysis");
});

test("deleting the selected project clears selection and local drafts only after API success", async () => {
  configure("project=project&view=report&conversation=history&research=research&version=revision&analysis_id=analysis");
  resetHooks(); configureFailure(false); forgotten.length = 0;
  const menu = nodes(renderWorkspace()).find(node => node.props.project?.id === "project" && node.props.onDelete);
  menu.props.onDelete({ id: "project", name: "待删除项目" });
  const button = nodes(renderWorkspace()).find(node => node.type === "button" && text(node) === "删除项目及全部成果");
  await button.props.onClick();
  assert.equal(deleteCalls[0].path, "/api/projects/project");
  assert.equal(deleteCalls[0].options.method, "DELETE");
  assert.ok(deleteCalls[0].options.headers["Idempotency-Key"]);
  assert.deepEqual(forgotten, ["project"]);
  const result = new URL(destinations[0], "http://localhost").searchParams;
  assert.equal(result.get("view"), "chat");
  for (const key of ["project", "conversation", "research", "version", "analysis_id"]) assert.equal(result.get(key), null);
  assert.ok(!nodes(renderWorkspace()).some(node => node.props.title === "删除项目？"));
});

test("a rejected deletion preserves the project, draft state and confirmation dialog", async () => {
  configure("project=project&view=chat&conversation=history");
  resetHooks(); configureFailure(true); forgotten.length = 0;
  nodes(renderWorkspace()).find(node => node.props.project?.id === "project" && node.props.onDelete).props.onDelete({ id: "project", name: "待删除项目" });
  await nodes(renderWorkspace()).find(node => node.type === "button" && text(node) === "删除项目及全部成果").props.onClick();
  assert.deepEqual(forgotten, []);
  assert.deepEqual(destinations, []);
  assert.ok(nodes(renderWorkspace()).some(node => node.props.title === "删除项目？"));
  assert.ok(nodes(renderWorkspace()).some(node => node.props.error?.message === "项目仍有进行中任务"));
});

test("deleting another project preserves the current workspace selection", async () => {
  configure("project=other&view=workbench&analysis_id=keep-analysis");
  resetHooks(); configureFailure(false); forgotten.length = 0;
  nodes(renderWorkspace()).find(node => node.props.project?.id === "project" && node.props.onDelete).props.onDelete({ id: "project", name: "待删除项目" });
  await nodes(renderWorkspace()).find(node => node.type === "button" && text(node) === "删除项目及全部成果").props.onClick();
  assert.deepEqual(forgotten, ["project"]);
  assert.deepEqual(destinations, []);
});
