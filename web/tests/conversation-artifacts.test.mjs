import test from "node:test";
import assert from "node:assert/strict";
import { analysisDestination, completedStudyPreview, conversationArtifacts } from "../src/lib/conversation-artifacts.ts";

test("quick statistics keep inspectable samples for their own scope when no source card was saved", () => {
  const preview = { total: 14, records: [{ application_number: "EX1", dataset_version_id: "data" }] };
  const run = { id: "task", status: "succeeded", plan: { action: "chat" }, study_preview: preview, scope_version_id: "scope" };
  const reply = { run_id: "task", reference: { dataset_version_ids: ["data"], scope_version_id: "scope", citations: [] } };
  for (const action of ["chat", "analyze", "scope"]) {
    assert.equal(completedStudyPreview({ ...run, plan: { action } }, reply), preview);
  }
  for (const update of [{ status: "failed" }, { id: "other" }, { scope_version_id: "new" },
    { plan: { action: "generate_report" } }, { study_preview: { total: 0, records: [] } }]) {
    assert.equal(completedStudyPreview({ ...run, ...update }, reply), undefined);
  }
  for (const reference of [{ citations: [{ id: "already-shown" }] }, { dataset_version_ids: ["other"] }]) {
    assert.equal(completedStudyPreview(run, { ...reply, reference: { ...reply.reference, ...reference } }), undefined);
  }
});

test("repeated completion events produce one card per actual report version", () => {
  const activities = [
    { id: "child", status: "succeeded", report_version_id: "v1", report_id: "report" },
    { id: "poll", status: "succeeded", report_version_id: "v1" },
    { id: "generate_report", status: "succeeded", report_version_id: "v1" },
    { id: "revision", status: "succeeded", report_version_id: "v2" },
  ];
  const result = conversationArtifacts(activities, [{ type: "artifact", report_version_id: "v1" }]);
  assert.equal(result.reports.length, 2);
  assert.deepEqual(result.reports.map(item => item.report_version_id), ["v1", "v2"]);
  assert.equal(result.reports[0].report_id, "report");
});

test("a saved export link is retained when its report version already has an activity", () => {
  const result = conversationArtifacts([{ status: "succeeded", report_version_id: "v1" }], [
    { type: "artifact", report_version_id: "v1", file_id: "word", download_url: "/api/files/word" },
    { type: "task", run_id: "task" },
  ]);
  assert.equal(result.fallback.length, 1);
  assert.equal(result.reports.length, 1);
  assert.equal(result.reports[0].file_id, "word");
  assert.equal(result.reports[0].download_url, "/api/files/word");
  assert.deepEqual(result.downloads, ["word"]);
  const complete = conversationArtifacts([{ status: "succeeded", report_version_id: "v1", file_id: "word" }], [
    { type: "artifact", report_version_id: "v1", file_id: "word" },
  ]);
  assert.deepEqual(complete.downloads, []);
});

test("one export is not shown as a second publication, even for an older run", () => {
  const { actions, reports } = conversationArtifacts([
    { status: "succeeded", kind: "export", file_id: "word", report_version_id: "v2" },
    { status: "succeeded", kind: "generate_report", file_id: "word", report_version_id: "v2" },
  ], []);
  assert.deepEqual(actions.map(action => action.kind), ["export"]);
  assert.equal(reports.length, 0);
});

test("the revision and its export remain distinct, with only one change card", () => {
  const result = conversationArtifacts([
    { status: "succeeded", kind: "revise_report", change_kind: "edit", report_version_id: "v2" },
    { status: "succeeded", kind: "generate_report", change_kind: "edit", report_version_id: "v2" },
    { status: "succeeded", kind: "export", file_id: "word", report_version_id: "v2" },
  ], []);
  assert.deepEqual(result.actions.map(action => action.kind), ["revise_report", "export"]);
  assert.equal(result.reports.length, 1);
});

test("saved analysis and strategy links target the actual workbench version", () => {
  const target = analysisDestination({ kind: "strategy", analysis_id: "plan", research_id: "old" }, "current");
  assert.equal(target.tab, "layout");
  assert.equal(target.analysis_id, "plan");
  assert.equal(target.research, "old");
  const statistics = analysisDestination({ kind: "analyze", analysis_id: "stats" }, "main");
  assert.equal(statistics.tab, "analysis");
  assert.equal(statistics.analysis, "technology");
  assert.equal(statistics.research, "main");
});

test("Word links stay with their own published version and unmatched exports remain accessible", () => {
  const result = conversationArtifacts([
    { status: "succeeded", report_version_id: "v1" },
    { status: "succeeded", report_version_id: "v2" },
    { status: "succeeded", report_version_id: "v2", file_id: "second" },
    { status: "succeeded", report_version_id: "older", file_id: "other" },
    { status: "failed", report_version_id: "v2", file_id: "failed" },
  ], [{ report_version_id: "v1", file_id: "first" }, { report_version_id: "v2", file_id: "second" }]);
  assert.deepEqual(result.reportFiles.get("v1"), ["first"]);
  assert.deepEqual(result.reportFiles.get("v2"), ["second"]);
  assert.deepEqual(result.separateFiles, ["other"]);
});
