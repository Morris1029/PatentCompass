import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const require = createRequire(import.meta.url);
const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
const reactUrl = pathToFileURL(require.resolve("react")).href;
const apiUrl = moduleUrl(`
  let analysis;
  export const requests = [];
  export const reads = [];
  export function configure(value) { analysis = value; requests.length = reads.length = 0; }
  export function useApi(path) { reads.push(path); return { data: analysis }; }
  export async function post(path, body) { requests.push({ path, body }); return { run_id: "run", conversation_id: "conversation" }; }
  export function refresh() {}
  export function api() {} export function describe() {} export function patch() {} export function put() {} export function terminal() {}
`);
const navigationUrl = moduleUrl(`
  let query;
  export function configure(value) { query = value; }
  export function useSearchParams() { return new URLSearchParams(query); }
`);
const mockReact = moduleUrl(`
  let page;
  export function setReviewPage(value) { page = value; }
  export function useEffect() {}
  export function useRef(value) { return { current: value }; }
  export function useState(value) { return [page ?? value, next => { if (page !== undefined) page = typeof next === "function" ? next(page) : next; }]; }
`);
const imports = {
  react: mockReact,
  "next/navigation": navigationUrl,
  "@/lib/api": apiUrl,
  "@/lib/polling": pathToFileURL(require.resolve("../src/lib/polling.ts")).href,
  "@/lib/patent-citation": pathToFileURL(require.resolve("../src/lib/patent-citation.ts")).href,
  "@/lib/analysis-conversation": pathToFileURL(require.resolve("../src/lib/analysis-conversation.ts")).href,
  "@/lib/store": moduleUrl(`export function useStore(select) { return select({ track() {}, draft() {} }); }`),
  "./explorer": moduleUrl("export default function Explorer() { return null; }"),
  "./charts": moduleUrl(`export function ChartCard() { return null; }`),
  "./shared": moduleUrl(`
    import { createElement as h } from "${reactUrl}";
    export function Empty({ title, children }) { return h("section", null, h("h3", null, title), children); }
    export function ErrorNotice() { return null; } export function Modal() { return null; }
    export function DataTable() { return null; } export function Readable() { return null; } export function TaskCard() { return null; }
  `),
  "./research-overview": moduleUrl(`export default function Overview({ children }) { return children; }`),
  "./research-strategy": moduleUrl(`import { createElement as h } from "${reactUrl}"; export default function Strategy({ item }) { return h("article", null, item.title); }`),
  "./patent-evidence-dialog": moduleUrl("export default function PatentEvidenceDialog() { return null; }"),
};
const { outputText } = ts.transpileModule(readFileSync(new URL("../src/components/workbench.tsx", import.meta.url), "utf8"), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext },
});
const { default: Workbench } = await import(moduleUrl(outputText.replace(/from ["']([^"']+)["']/g,
  (_, name) => `from "${imports[name] || pathToFileURL(require.resolve(name)).href}"`)));
const { configure: response, requests, reads } = await import(apiUrl);
const { configure: query } = await import(navigationUrl);
const { setReviewPage } = await import(mockReact);
const project = { id: "project", dataset_version_id: "dataset", scope: { confirmed: true } };
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node?.props ? [node, ...nodes(node.props.children)] : [];
const text = node => Array.isArray(node) ? node.map(text).join("") : node?.props ? text(node.props.children) : typeof node === "string" ? node : "";

test("inherited results keep project-level analysis actions while explicit research uses its main conversation", async () => {
  const research = { ...project, research_id: "r", main_conversation_id: "main", current_analysis_id: "a" };
  for (const scopeTarget of [project, research]) {
    query("tab=layout"); response(null);
    const tree = nodes(Workbench({ project: research, scopeTarget, navigate() {} }));
    assert.ok(reads.some(path => path?.includes("analysis_id=a&research_id=r")));
    await tree.find(node => node.type === "button" && text(node) === "生成布局计划").props.onClick();
    assert.equal(requests[0].path, scopeTarget === project ? "/api/projects/project/conversations" : "/api/conversations/main/messages");
    assert.equal((requests[0].body.initial_message || requests[0].body).research_id, scopeTarget.research_id);
  }
});

for (const tab of ["tab=layout", "tab=analysis&analysis=opportunity"]) {
  for (const analysis of [null, { analysis_id: "statistics", data: { status: "unavailable", reason: "尚未执行语义路线分析" } },
    { analysis_id: "empty", data: { status: "ready", data: { items: [] } } }]) {
    test(`${tab} can generate strategies from ${analysis ? "legacy statistics" : "no analysis"}`, async () => {
      query(tab); response(analysis);
      const html = renderToStaticMarkup(createElement(Workbench, { project, navigate() {} }));
      assert.doesNotMatch(html, /此分析视角暂不可用|尚未执行语义路线分析/);
      assert.match(html, /研究目标/);
      assert.match(html, /完整语义分析（可选）/);
      const destinations = [];
      const buttons = nodes(Workbench({ project, navigate(value) { destinations.push(value); } })).filter(node => node.type === "button");
      const generate = buttons.find(node => text(node) === "生成布局计划");
      assert.ok(generate && !generate.props.disabled);
      await generate.props.onClick();
      assert.equal(requests.length, 1);
      assert.equal(requests[0].body.initial_message.semantic_mode, "off");
      assert.match(requests[0].body.initial_message.content, /当前检索.*研究目标.*范围/);
      assert.equal(destinations[0].analysis_id, null);
    });
  }

  test(`${tab} displays saved strategies`, () => {
    query(tab); response({ analysis_id: "strategy", data: { status: "ready", data: { items: [
      { id: "direction", title: "面向移动平台的着陆布局方案", description: "围绕行业进入目标验证视觉着陆。" },
    ] } } });
    const html = renderToStaticMarkup(createElement(Workbench, { project, navigate() {} }));
    assert.match(html, /面向移动平台的着陆布局方案/);
    assert.doesNotMatch(html, /此分析视角暂不可用/);
  });
}

test("layout direction switcher shows short names and keeps the selected proposal details", () => {
  query("tab=layout");
  const items = [
    { id: "d1", priority: "P1", support_count: 1, title: "方向一：排气前升温时序（EP21172457.0，验证顺序第 1 位）" },
    { stable_id: "d2", priority: "P2", support_count: 1, title: "方向二：热泵回风（EP19859438.4，验证顺序第 2 位）" },
    { id: "d3", priority: "P3", support_count: 4, title: "方向三：硬件型申请的边界与证据缺口（不列入先行验证）" },
    { id: "d4", direction: "P4: 智能温控（PID）" },
  ];
  response({ analysis_id: "strategy", data: { status: "ready", data: { items } } });
  const render = () => nodes(Workbench({ project, navigate() {} }));
  const directions = tree => nodes(tree.find(node => node.props["aria-label"] === "候选方向"))
    .filter(node => node.type === "button");
  const selected = tree => tree.find(node => node.type?.name === "Strategy").props.item;
  setReviewPage("");
  try {
    const first = render();
    const buttons = directions(first);
    assert.deepEqual(buttons.map(text), ["排气前升温时序", "热泵回风", "硬件型申请的边界与证据缺口", "智能温控（PID）"]);
    assert.deepEqual(buttons.map(button => button.props["aria-pressed"]), [true, false, false, false]);
    assert.equal(selected(first), items[0]);
    buttons[1].props.onClick();
    const second = render();
    assert.deepEqual(directions(second).map(button => button.props["aria-pressed"]), [false, true, false, false]);
    assert.equal(selected(second), items[1]);
    assert.equal(requests.length, 0);
  } finally { setReviewPage(undefined); }
});

test("layout offers a saved plan rather than a newer classification with no plans", () => {
  query("tab=layout&analysis_id=stats");
  response({ analysis_id: "stats", data: { status: "unavailable" }, choices: [
    { id: "latest", semantic: {}, count: 40, plan_count: 0 },
    { id: "ready", count: 118, plan_count: 3 },
  ] });
  const targets = [];
  const props = { project, navigate: value => targets.push(value) };
  const button = nodes(Workbench(props)).find(node => node.type === "button" && text(node).includes("查看其他版本"));
  button.props.onClick();
  assert.deepEqual(targets, [{ analysis_id: "ready" }]);
  assert.equal(requests.length, 0);
});

test("cross analysis keeps candidate directions in the layout only", () => {
  query("tab=analysis"); response({ analysis_id: null });
  const html = renderToStaticMarkup(createElement(Workbench, { project, navigate() {} }));
  for (const title of ["年度 × 方法", "方法 × 场景", "主体 × 方法"]) assert.ok(html.includes(title));
  assert.doesNotMatch(html, /候选方向/);
});

test("technology analysis omits unused memberships and exposes every review record in pages of 100", () => {
  query("tab=analysis&analysis=branches");
  const records = Array.from({ length: 205 }, (_, index) => ({
    application_id: `application-${index + 1}`, application_number: `number-${index + 1}`, descriptions: ["缺少技术方法"]
  }));
  response({ analysis_id: "saved", data: { status: "ready", data: { review_records: records } } });
  const tree = nodes(Workbench({ project, navigate() {} }));
  assert.equal(reads[0], "/api/projects/project/analysis?view=technology&include_memberships=false");
  const review = tree.find(node => node.type?.name === "ReviewRecords");
  const opened = [];
  const renderPage = () => nodes(review.type({ ...review.props, open: id => opened.push(id) }));
  const table = page => page.find(node => node.props.headings?.[0] === "申请号");
  const button = (page, label) => page.find(node => node.type === "button" && text(node) === label);
  setReviewPage(0);
  try {
    const first = renderPage();
    assert.equal(first.find(node => node.type === "summary").props.children.join(""), "待复核记录 · 205 件");
    assert.equal(table(first).props.rows.length, 100);
    assert.equal(button(first, "上一页").props.disabled, true);
    button(first, "下一页").props.onClick();
    const second = renderPage();
    assert.equal(table(second).props.rows.length, 100);
    assert.equal(text(table(second).props.rows[0][0]), "number-101");
    second.find(node => node.type === "select").props.onChange({ target: { value: "2" } });
    const last = renderPage();
    assert.equal(table(last).props.rows.length, 5);
    assert.equal(text(table(last).props.rows[4][0]), "number-205");
    assert.equal(button(last, "下一页").props.disabled, true);
    table(last).props.rows[4][0].props.onClick();
    assert.deepEqual(opened, ["application-205"]);
  } finally { setReviewPage(undefined); }
});

test("analysis offers statistics directly when data is ready", async () => {
  query("tab=analysis"); response({ analysis_id: null });
  const tree = nodes(Workbench({ project, navigate() {} }));
  await tree.find(node => node.type === "button" && text(node) === "生成态势分析").props.onClick();
  assert.equal(requests[0].body.initial_message.action, "analyze");
  assert.equal(requests[0].body.initial_message.semantic_mode, "off");
});

test("saved full-scope plans link to the matching analysis and subsets keep their own selection", () => {
  query("tab=analysis&analysis=geography");
  const open = (count, selection_id) => {
    response({ analysis_id: "saved", data: {status: "ready", data: {}}, scope_application_count: 155,
      choices: [{id: "saved", count, semantic: {}, selection_id}] });
    const targets = [];
    const tree = nodes(Workbench({ project, navigate: value => targets.push(value) }));
    tree.find(node => node.type === "button" && text(node).includes("比较主体与地域"))?.props.onClick();
    return targets[0];
  };
  const route = open(155, null);
  assert.equal(route.tab, "subjects");
  assert.equal(route.dim, "countries");
  assert.equal(route.classId, "saved");
  assert.equal(route.set, null);
  assert.equal(open(14, null), undefined);
  assert.equal(open(14, "fixed").set, "fixed");
});

test("one study shows the adopted result and keeps its preliminary analysis in collapsed history", () => {
  const semantic = { classified_count: 338, review_count: 97 };
  const choices = [
    { id: "e5e4a6b1", count: 435, semantic, plan_count: 2, stage: "strategy", result_version: 1 },
    { id: "29dec3a1", count: 435, semantic, plan_count: 3, stage: "semantic", result_version: null },
  ];
  const targets = [];
  const props = { project: { ...project, current_analysis_id: choices[0].id }, navigate: v => targets.push(v) };
  query("tab=analysis");
  response({ analysis_id: choices[0].id, choices });
  const html = renderToStaticMarkup(createElement(Workbench, props));
  assert.match(html, /当前研究成果 V1.*435 件专利 · 2 项布局计划.*完整归类 338 · 待复核 97/);
  assert.match(html, /<details class="wb-history"><summary>查看历史版本.*当前采用.*初步分析.*中间成果/);
  assert.doesNotMatch(html, /e5e4a6b1|29dec3a1/);
  nodes(Workbench(props)).find(n => n.type === "button" && text(n).includes("初步分析")).props.onClick();
  query("tab=layout&analysis_id=29dec3a1");
  response({ analysis_id: choices[1].id, choices });
  nodes(Workbench(props)).find(n => n.type === "button" && text(n) === "返回当前成果").props.onClick();
  assert.deepEqual(targets, [{ analysis_id: choices[1].id }, { analysis_id: null }]);
});
