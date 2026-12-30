import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import ts from "typescript";

const require = createRequire(import.meta.url);
const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
const hooks = moduleUrl(`
  let state = [], cursor = 0;
  export const requests = [];
  export function reset() { state = []; requests.length = 0; }
  export function begin() { cursor = 0; }
  export function useState(value) {
    const i = cursor++;
    if (!(i in state)) state[i] = value;
    return [state[i], next => state[i] = next];
  }
  export function useApi(path) {
    if (!path) return {};
    const params = new URL(path, "https://localhost").searchParams;
    requests.push(params);
    const second = params.get("offset") === "25";
    return { data: { total_count: 26, items: [
      { id: second ? "b" : "a", application_number: second ? "CN26" : "CN1", title: "标题", status: second ? "review" : "include",
        reason: "命中依据", sources: ["keywords"], in_research: !second }
    ] } };
  }
`);
const { outputText } = ts.transpileModule(readFileSync(new URL("../src/components/scope-proposal.tsx", import.meta.url), "utf8"), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext },
});
const { default: ScopeProposal } = await import(moduleUrl(outputText.replace(/from ["']([^"']+)["']/g, (_, name) =>
  `from "${name === "react" || name === "@/lib/api" ? hooks : pathToFileURL(require.resolve(name)).href}"`)));
const { reset, begin, requests } = await import(hooks);
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node?.props ? [node, ...nodes(node.props.children)] : [];
const text = node => Array.isArray(node) ? node.map(text).join("") : node?.props ? text(node.props.children) : typeof node === "string" ? node : "";
const button = (tree, pattern) => tree.find(n => n.type === "button" && pattern.test(text(n)));
function card(changes = {}) {
  reset();
  const submissions = [];
  const context = { scope_version_id: "base", revision: 7 };
  const request = { id: "preview", scope: { industry: "洗碗机", q: "洗碗机 OR dishwasher" },
    expected_scope_version_id: "base", expected_revision: 7, operation: "replace",
    dataset_version_id: "version", dataset_name: "检索库", dataset_count: 20000, candidate_count: 26,
    versions: [{ id: "version", name: "检索库" }, { id: "other", name: "其他库" }],
    include_count: 23, review_count: 2, exclude_count: 1, ...changes };
  const render = () => {
    begin();
    return nodes(ScopeProposal({ runId: "run", request, context, busy: false, submit: x => submissions.push(x), cancel() {} }));
  };
  return { render, submissions, context };
}

test("automatic screening needs one confirmation without opening the list", () => {
  const { render, submissions } = card({ review_count: 0, exclude_count: 3 });
  assert.equal(render().some(n => n.props["data-status"] === "review"), false);
  button(render(), /确认采用 23 件/).props.onClick();
  assert.equal(requests.length, 0);
  assert.equal(submissions.length, 1);
  assert.equal(submissions[0].confirmed, true);
});

test("candidate review is paged, keeps manual decisions by ID and submits the complete proposal once", () => {
  const { render, submissions } = card();
  assert.ok(button(render(), /确认采用 23 件/));
  assert.equal(requests.length, 0);
  button(render(), /查看专利清单/).props.onClick();
  render().find(n => n.props["aria-label"] === "复核 CN1").props.onChange({ target: { value: "exclude" } });
  assert.equal(requests[0].get("input_request_id"), "preview");
  assert.equal(requests[0].get("limit"), "25");
  assert.ok(button(render(), /确认采用 22 件/));
  button(render(), /下一页/).props.onClick();
  render().find(n => n.props["aria-label"] === "复核 CN26").props.onChange({ target: { value: "include" } });
  assert.equal(requests.at(-1).get("offset"), "25");
  assert.deepEqual(submissions, []);
  button(render(), /确认采用 23 件/).props.onClick();
  assert.deepEqual(submissions, [{ confirmed: true, operation: "replace", expected_revision: 7,
    confirm_all: false, overrides: { a: "exclude", b: "include" } }]);
});

test("switching libraries and editing conditions permits only a new preview", () => {
  const { render, submissions, context } = card();
  context.scope_version_id = "changed";
  assert.equal(button(render(), /确认采用/).props.disabled, true);
  button(render(), /调整检索策略/).props.onClick();
  render().find(n => n.type === "select").props.onChange({ target: { value: "other" } });
  render().find(n => n.type === "input" && n.props.value === "洗碗机").props.onChange({ target: { value: "无人机" } });
  assert.equal(button(render(), /确认采用/), undefined);
  render().find(n => n.type === "form").props.onSubmit({ preventDefault() {} });
  assert.equal(submissions[0].dataset_version_id, "other");
  assert.equal(submissions[0].scope.industry, "无人机");
  assert.equal(submissions[0].requery, true);
  assert.equal(submissions[0].confirmed, undefined);
});

test("zero candidates, no included applications and missing subject cannot be confirmed", () => {
  for (const request of [{ candidate_count: 0 }, { clarification: "请补充主题" }]) {
    const { render } = card(request);
    assert.equal(button(render(), /确认采用/), undefined);
    assert.ok(render().some(n => n.type === "form"));
  }
  const empty = card({ include_count: 0 });
  assert.equal(button(empty.render(), /确认采用/), undefined);
  button(empty.render(), /按原问题重新检索/).props.onClick();
  assert.equal(empty.submissions[0].recover, true);
  assert.equal(empty.submissions[0].confirmed, undefined);
});

test("a wider scope has a distinct confirmation and optional alternatives only start searches", () => {
  const { render, submissions } = card({ broadened: true, original_topic: "洗碗机烘干", suggestions: [{ topic: "烘干", count: 2 }] });
  assert.ok(button(render(), /确认采用「洗碗机」23 件/));
  button(render(), /检索烘干/).props.onClick();
  assert.equal(submissions[0].requery, true);
  assert.equal(submissions[0].confirmed, undefined);
  assert.equal(submissions[0].scope.industry, "烘干");
});

test("adding overlapping results to cover the database requires explicit full-library confirmation", () => {
  const { render, submissions } = card({ operation: "add", before_count: 19978, overlap_count: 1 });
  assert.equal(button(render(), /确认追加 22 件/).props.disabled, true);
  render().find(n => n.props.type === "checkbox").props.onChange({ target: { checked: true } });
  const confirm = button(render(), /确认追加 22 件/);
  assert.equal(confirm.props.disabled, false);
  confirm.props.onClick();
  assert.equal(submissions[0].confirm_all, true);
});
