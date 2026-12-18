import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import ts from "typescript";

const require = createRequire(import.meta.url);
Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
  getItem() { return null; }, setItem() {}, removeItem() {},
} });
const { outputText } = ts.transpileModule(readFileSync(new URL("../src/lib/store.ts", import.meta.url), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.ESNext },
});
const source = outputText.replace(/from ["']([^"']+)["']/g, (_, name) => `from "${pathToFileURL(require.resolve(name)).href}"`);
const { useStore } = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);

test("project deletion removes only that project's drafts, tasks and cursors", () => {
  useStore.setState({ collapsed: true, drafts: { "project:draft": { content: "删除" }, "project:conversation": { content: "删除" }, "project-other:draft": { content: "保留" } }, runs: { project: ["run1"], "project-other": ["run2"] }, cursors: { run1: 5, run2: 9 } });
  useStore.getState().forgetProject("project");
  assert.deepEqual(useStore.getState().drafts, { "project-other:draft": { content: "保留" } });
  assert.deepEqual(useStore.getState().runs, { "project-other": ["run2"] });
  assert.deepEqual(useStore.getState().cursors, { run2: 9 });
  assert.equal(useStore.getState().collapsed, true);
});
