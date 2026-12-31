import test from "node:test";
import assert from "node:assert/strict";
import { turnProgress } from "../src/lib/turn-progress.ts";

const run = { status: "running", phase: "executing", event_seq: 10 };
const tools = [{ name: "search_patents", status: "running" }];
const report = { ...run, report_progress: { phase: "writing", completed_count: 3, total_count: 6, title: "技术路线" } };

test("show the active operation without treating received calls as the total work", () => {
  const current = turnProgress(run, tools, []);
  assert.equal(current.label, "检索中");
  assert.match(current.title, /专利/);
  assert.equal(current.total, undefined);
  assert.equal(turnProgress({ ...run, phase: "routing" }, [], []).label, "思考中");
  assert.equal(turnProgress({ ...run, phase: "answering" }, tools, []).label, "回复中");
});

test("waiting, stopping and terminal states override ongoing work", () => {
  const state = status => turnProgress({ ...report, status }, tools, []);
  assert.equal(state("waiting_input").label, "等你确认");
  assert.equal(state("cancelling").label, "正在停止");
  assert.equal(state("queued").label, "排队中");
  for (const status of ["succeeded", "failed", "cancelled"]) assert.equal(state(status).label, "");
  assert.equal(state("failed").count, 3);
});

test("use real chapter progress and drop it when exporting or answering", () => {
  const p = turnProgress(report, [], []);
  assert.deepEqual([p.label, p.count, p.total], ["撰写中", 3, 6]);
  assert.match(p.title, /技术路线/);
  const event = { seq: 11, event_type: "report.progress", payload: { phase: "review", title: "核对证据" } };
  assert.equal(turnProgress(report, [], [event]).label, "复核中");
  assert.deepEqual(turnProgress(report, [], [event], true), { label: "回复中" });
  assert.equal(turnProgress(report, [], [{ ...event, seq: 9 }]).count, 3);
  const exporting = { ...report, activities: [{ kind: "export", status: "running" }] };
  assert.equal(turnProgress(exporting, [], []).label, "导出中");
  assert.equal(turnProgress({ ...report, phase: "answering" }, [], []).label, "回复中");
});

test("analysis switches from patent counts to dimensions and respects fresher snapshots", () => {
  const analysis = { ...run, activities: [{ kind: "analyze", status: "running", stage: "extract", processed_count: 18, total_count: 28 }] };
  const event = { seq: 11, event_type: "analysis.progress", payload: { stage: "taxonomy", completed_dimensions: 1, total_dimensions: 3 } };
  const current = turnProgress(analysis, [], [event]);
  assert.deepEqual([current.count, current.total], [1, 3]);
  assert.equal(turnProgress({ ...analysis, event_seq: 12 }, [], [event]).count, 18);
});
