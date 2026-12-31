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
  export function useState(value) {
    const index = cursor++;
    if (!(index in hooks)) hooks[index] = value;
    return [hooks[index], next => { hooks[index] = next; }];
  }
`);
const imports = {
  react: reactUrl,
  "./shared": moduleUrl("export function Empty() {}"),
  "./project-art": moduleUrl("export function ProjectArt() {}"),
};
const { outputText } = ts.transpileModule(readFileSync(new URL("../src/components/project-library.tsx", import.meta.url), "utf8"), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext },
});
const { default: ProjectLibrary } = await import(moduleUrl(outputText.replace(/from ["']([^"']+)["']/g,
  (_, name) => `from "${imports[name] || pathToFileURL(require.resolve(name)).href}"`)));
const { resetHooks, beginRender } = await import(reactUrl);
globalThis.window = { scrollTo() {} };

const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node?.props ? [node, ...nodes(node.props.children)] : [];
const text = node => Array.isArray(node) ? node.map(text).join("") : node?.props ? text(node.props.children) : typeof node === "string" || typeof node === "number" ? String(node) : "";
const projects = Array.from({ length: 25 }, (_, i) => ({ id: `p${i}`, name: `Project ${i}`, current_report_version_id: i % 2 ? `r${i}` : null }));
const props = { items: projects, reports: false, navigate() {}, create() {}, actions: () => null };
const render = overrides => { beginRender(); return nodes(ProjectLibrary({ ...props, ...overrides })); };
const button = (tree, label) => tree.find(node => node.type === "button" && text(node) === label);
const cards = tree => tree.filter(node => node.props.className === "library-project").map(node => node.key);
const reportCards = tree => tree.filter(node => node.type.name === "ReportCard");
const search = (tree, value) => tree.find(node => node.type === "input").props.onChange({ target: { value } });

test("project cards show the furthest completed stage, including a report with research-only analysis", () => {
  resetHooks();
  const items = [
    {}, { dataset_version_id: "db" }, { dataset_version_id: "db", current_analysis_id: "a" },
    { dataset_version_id: "db", current_analysis_id: null, current_report_version_id: "report" },
    { dataset_version_id: "db", current_analysis_id: "a", current_report_version_id: "report" },
  ].map((item, index) => ({ ...projects[index], current_report_version_id: null, ...item }));
  const tree = render({ items });
  assert.deepEqual(tree.filter(node => node.props.className === "library-project-footer").map(node => text(node.props.children[0])),
    ["待选数据", "已选数据", "已有分析", "已生成报告", "已生成报告"]);
});

test("project pages stay at twelve items, support navigation, and reset for search", () => {
  resetHooks();
  let tree = render();
  assert.deepEqual(cards(tree), projects.slice(0, 12).map(item => item.id));
  assert.equal(button(tree, "上一页").props.disabled, true);
  button(tree, "下一页").props.onClick();
  tree = render();
  assert.deepEqual(cards(tree), projects.slice(12, 24).map(item => item.id));
  button(tree, "下一页").props.onClick();
  tree = render();
  assert.deepEqual(cards(tree), ["p24"]);
  assert.equal(button(tree, "下一页").props.disabled, true);
  button(tree, "上一页").props.onClick();
  tree = render();
  search(tree, "Project 1");
  tree = render();
  assert.deepEqual(cards(tree), projects.filter(item => item.name.includes("Project 1")).map(item => item.id));
});

test("report pages count only adopted reports and search can reach later project names", () => {
  resetHooks();
  const destinations = [];
  const reportProps = { reports: true, navigate: destination => destinations.push(destination) };
  const adopted = projects.filter(item => item.current_report_version_id);
  let tree = render(reportProps);
  assert.deepEqual(reportCards(tree).map(node => node.key), adopted.slice(0, 9).map(item => item.id));
  button(tree, "下一页").props.onClick();
  tree = render(reportProps);
  assert.deepEqual(reportCards(tree).map(node => node.key), adopted.slice(9).map(item => item.id));
  assert.equal(button(tree, "下一页").props.disabled, true);
  search(tree, "Project 23");
  tree = render(reportProps);
  const [card] = reportCards(tree);
  assert.equal(card.key, "p23");
  card.type(card.props).props.onClick();
  assert.deepEqual(destinations, [{ project: "p23", view: "report", conversation: null }]);
  search(tree, "Project 24");
  tree = render(reportProps);
  assert.equal(reportCards(tree).length, 0);
  assert.ok(tree.some(node => node.props.title === "没有匹配的报告"));
});
