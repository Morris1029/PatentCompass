import test from "node:test";
import assert from "node:assert/strict";
import { chapters, searchGuide, tasks } from "../src/app/guide/chapters.ts";

test("guide tasks, related steps and navigation all point to distinct chapters", () => {
  const ids = new Set(chapters.map(chapter => chapter.id));
  assert.equal(ids.size, chapters.length);
  for (const [, target] of tasks) assert.ok(ids.has(target), target);
  for (const { id, label, steps } of chapters) {
    assert.equal(searchGuide(label)[0].href, "#" + id);
    for (const [, , target] of steps) if (target) assert.ok(ids.has(target), target);
  }
});

test("common user questions lead to the right guide section or FAQ", () => {
  assert.equal(searchGuide("如何检索专利？")[0].chapter.id, "search");
  assert.equal(searchGuide("上传 EXCEL")[0].chapter.id, "data");
  assert.equal(searchGuide("找回报告")[0].chapter.id, "library");
  assert.equal(searchGuide("报告下载")[0].chapter.id, "report");
  assert.equal(searchGuide("导出按钮")[0].href, "#report/faq/1");
  assert.deepEqual(searchGuide("   "), []);
  assert.deepEqual(searchGuide("xxxx-未命中-xxxx"), []);
});
