import test from "node:test";
import assert from "node:assert/strict";
import { datasetInterval, materialInterval, noticeInterval, projectInterval, qualityInterval, matchesRefreshKey } from "../src/lib/polling.ts";

test("stable data and parsed attachments stop polling; pending operations still update", () => {
  assert.equal(datasetInterval({ items: [{ versions: [{ status: "ready" }, { status: "failed" }] }] }), 0);
  assert.equal(datasetInterval({ items: [{ versions: [{ status: "pending" }] }] }), 5000);
  assert.equal(qualityInterval({ status: "waiting_input" }), 5000);
  assert.equal(qualityInterval({ status: "ready" }), 0);
  assert.equal(materialInterval({ items: [{ status: "ready" }, { status: "cancelled" }] }), 0);
  assert.equal(materialInterval({ items: [{ status: "parsing" }] }), 2000);
});

test("idle workspace has only low-frequency cross-client project and notice checks", () => {
  assert.equal(projectInterval({ active_runs: [] }), 30000);
  assert.equal(noticeInterval({ running_conversation_ids: [] }), 15000);
  assert.equal(projectInterval({ active_runs: [{ status: "running" }] }), 5000);
  assert.equal(noticeInterval({ running_conversation_ids: ["conversation"] }), 5000);
  assert.equal(projectInterval({ active_runs: [{ status: "waiting_input" }] }), 30000);
});

test("targeted invalidation includes query and child routes and preserves frozen display versions", () => {
  assert.equal(matchesRefreshKey("/api/projects/a/analysis?view=overview", ["/api/projects/a"]), true);
  assert.equal(matchesRefreshKey("/api/projects/ab", ["/api/projects/a"]), false);
  assert.equal(matchesRefreshKey("/api/projects?limit=200", ["/api/projects/a"]), false);
  assert.equal(matchesRefreshKey("/api/reports/r/versions/v?view=display", ["/api/reports/r"]), false);
  assert.equal(matchesRefreshKey("/api/datasets?limit=200", ["/api/datasets"]), true);
});
