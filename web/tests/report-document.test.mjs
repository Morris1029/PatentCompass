import test from "node:test";
import assert from "node:assert/strict";
import { documentText, reportDraftKey, reportOutline, sourceGroups, stableDocumentIds } from "../src/lib/report-document.ts";

test("citations keep paragraph ids without inflating the number of sources", () => {
  const material = { kind: "material", source_metadata: { url: "https://example.test/announcement" } };
  const references = [{ ...material, source_id: "a" }, { ...material, source_id: "b" },
    { kind: "patent", source_id: "c", evidence: { content: { application_number: "CN1" } } },
    { kind: "material", source_id: "d", sha256: "different" }];
  assert.deepEqual(sourceGroups(references).map(group => group.map(r => r.source_id)), [["a", "b"], ["c"], ["d"]]);
});

test("document identities survive typing and split nodes receive distinct identities", () => {
  const original = { type: "doc", content: [
    { type: "reportTitle", attrs: { id: "title" }, content: [{ type: "text", text: "研究报告" }] },
    { type: "paragraph", attrs: { id: "body" }, content: [{ type: "text", text: "第一段" }] },
    { type: "paragraph", attrs: { id: "body" }, content: [{ type: "text", text: "拆分后的段落" }] },
  ] };
  let next = 0;
  const normalized = stableDocumentIds(original, () => `new-${++next}`);
  assert.equal(normalized.content[1].attrs.id, "body");
  assert.equal(normalized.content[2].attrs.id, "new-1");
  assert.equal(original.content[2].attrs.id, "body");
  assert.deepEqual(stableDocumentIds(normalized, () => assert.fail("Existing IDs must remain stable")), normalized);
});

test("outline numbering follows freely renamed and reordered heading levels", () => {
  const outline = reportOutline({ type: "doc", content: [
    { type: "heading", attrs: { id: "a", level: 1 }, content: [{ type: "text", text: "研究概况" }] },
    { type: "heading", attrs: { id: "b", level: 2 }, content: [{ type: "text", text: "检索策略" }] },
    { type: "heading", attrs: { id: "c", level: 1 }, content: [{ type: "text", text: "技术布局路线" }] },
  ] });
  assert.deepEqual(outline.map(item => [item.number, item.title]), [["1", "研究概况"], ["1.1", "检索策略"], ["2", "技术布局路线"]]);
});

test("rich selections retain Chinese, emoji, citation labels and table boundaries", () => {
  const text = documentText({ type: "table", content: [{ type: "tableRow", content: [
    { type: "tableCell", content: [{ type: "paragraph", content: [{ type: "text", text: "科研👩🏽‍🔬" }] }] },
    { type: "tableCell", content: [{ type: "paragraph", content: [{ type: "text", text: "原文" }, { type: "citation", attrs: { label: "[1]" } }] }] },
  ] }] });
  assert.equal(text, "科研👩🏽‍🔬\n原文[1]");
});

test("recovery drafts are isolated by project, research and base version", () => {
  assert.notEqual(reportDraftKey("p", "r", "v1"), reportDraftKey("p", "r", "v2"));
  assert.notEqual(reportDraftKey("p", "r", "v1"), reportDraftKey("p", "r2", "v1"));
  assert.ok(reportDraftKey("p", "r", "v1").startsWith("p:"));
});
