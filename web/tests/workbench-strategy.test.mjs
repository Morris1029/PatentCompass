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
  export function configure(value) { analysis = value; requests.length = 0; }
  export function useApi() { return { data: analysis }; }
  export async function post(path, body) { requests.push({ path, body }); return { run_id: "run", conversation_id: "conversation" }; }
  export function refresh() {}
  export function api() {} export function describe() {} export function patch() {} export function put() {} export function terminal() {}
`);
const navigationUrl = moduleUrl(`
  let query;
  export function configure(value) { query = value; }
  export function useSearchParams() { return new URLSearchParams(query); }
`);
const imports = {
  react: moduleUrl(`export function useEffect() {} export function useRef(value) { return { current: value }; } export function useState(value) { return [value, () => {}]; }`),
  "next/navigation": navigationUrl,
  "@/lib/api": apiUrl,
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
const { configure: response, requests } = await import(apiUrl);
const { configure: query } = await import(navigationUrl);
const project = { id: "project", dataset_version_id: "dataset", scope: { confirmed: true } };
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node?.props ? [node, ...nodes(node.props.children)] : [];
const text = node => Array.isArray(node) ? node.map(text).join("") : node?.props ? text(node.props.children) : typeof node === "string" ? node : "";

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

test("analysis offers statistics directly when data is ready", async () => {
  query("tab=analysis"); response({ analysis_id: null });
  const tree = nodes(Workbench({ project, navigate() {} }));
  await tree.find(node => node.type === "button" && text(node) === "生成态势分析").props.onClick();
  assert.equal(requests[0].body.initial_message.action, "analyze");
  assert.equal(requests[0].body.initial_message.semantic_mode, "off");
});
