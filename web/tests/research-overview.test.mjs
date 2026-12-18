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
function tsxModule(path, imports = {}) {
  const { outputText } = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext },
  });
  return moduleUrl(outputText.replace(/from ["']([^"']+)["']/g, (_, name) => `from "${imports[name] || pathToFileURL(require.resolve(name)).href}"`));
}
const { default: ResearchOverview } = await import(tsxModule("../src/components/research-overview.tsx", {
  "./workspace-icon": tsxModule("../src/components/workspace-icon.tsx"),
}));
const render = (project, analysis) => renderToStaticMarkup(createElement(ResearchOverview, {
  project, analysis, navigate() {}, actions: null,
}, createElement("p", null, "原有证据与风险内容")));

test("overview preserves zero counts, report progress and existing evidence without a report card", () => {
  const html = render({ report_id: "report", current_report_version_id: "v1-revision", research_id: "research-v1", research_number: 1, dataset_version_id: "dataset", scope: { confirmed: true } }, {
    analysis_id: "analysis-v1", summary: { application_count: 0, publication_count: 0, abstract_count: 0 },
  });
  assert.equal((html.match(/<strong>0<\/strong>/g) || []).length, 3);
  assert.match(html, /已生成/);
  assert.doesNotMatch(html, /<aside|overview-report|进入导航报告/);
  assert.match(html, /原有证据与风险内容/);
});

test("an unpublished research retains pending progress without fabricated results", () => {
  const html = render({ report_id: "report", current_report_version_id: null, research_id: "draft", research_number: null }, { analysis_id: null });
  assert.match(html, /待生成/);
  assert.doesNotMatch(html, /进入导航报告|已生成|已有分析结果|已确认|已选择数据/);
  assert.equal((html.match(/<strong>—<\/strong>/g) || []).length, 3);
});
