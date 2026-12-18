import test from "node:test";
import assert from "node:assert/strict";
import { distribution, subset, percent, reviewQueues } from "../src/lib/exploration.ts";

const rows = [
  { id: "a", date: "2022-04-01", topic: "电池", ipc: ["A", "B", "B"], status: "classified", labels: { methods: ["m"] } },
  { id: "b", date: "2023-06-01", topic: "电池", ipc: ["B"], status: "review" },
  { id: "c", date: "2025-10-01", topic: "储能", ipc: ["A"] }
];

test("公开局和申请人来源分别分组，重复地址去重，缺失城市单列", () => {
  const sample = [{...rows[0], offices:["US"], countries:["日本"], provinces:["东京","东京"], cities:null}, rows[1]];
  assert.equal(distribution(sample,"offices",[]).groups.get("US").rows.length,1);
  assert.equal(distribution(sample,"provinces",[]).groups.get("东京").rows.length,1);
  assert.equal(distribution(sample,"cities",[]).groups.get("未提供").rows.length,2);
  assert.deepEqual(distribution(sample.slice(0,1),"countries",[]).list.map(g=>g.key),["日本"]);
});

test("复核按缺少归属和已有三维归属分队列，不混入已完成和未分类", () => {
  const extra = {id:"d",status:"review",labels:{methods:["m"],elements:["e"],scenarios:["s"]}};
  const partial = {...extra,id:"e",labels:{...extra.labels,methods:[]}};
  assert.deepEqual(reviewQueues([...rows, extra, partial]), {gaps:[rows[1],partial],candidates:[extra]});
});

test("年度计数不重复，多标签用稳定键下钻，不补造空年份记录", () => {
  const { groups, totals, years } = distribution(rows, "ipc", []);
  assert.deepEqual(years, ["2022", "2023", "2024", "2025"]);
  assert.equal(percent(0, totals.get("2024")), "无样本");
  assert.equal(percent(12, 22), "54.5%");
  assert.deepEqual(groups.get("B").rows.map(r => r.id), ["a","b"]);
  assert.deepEqual(subset(groups.get("B").rows, "2023").map(r => r.id), ["b"]);
  assert.equal(totals.get("2022"), 1);
});

test("语义主题、来源主题与待分类状态分开", () => {
  const methods = distribution(rows, "methods", [{id:"m", label:"均衡"}]);
  assert.equal(methods.groups.get("m").label, "均衡");
  assert.equal(methods.groups.get("未归类").rows[0].id, "b");
  assert.equal(methods.groups.get("待分类").rows[0].id, "c");
  assert.equal(distribution(rows, "topic", []).groups.get("电池").rows.length, 2);
});
