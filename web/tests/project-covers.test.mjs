import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allocateProjectCovers, matchIndustry, singleProjectCover } from "../src/lib/project-covers.ts";

const samples = {
  robot: "协作机器人末端夹爪", satellite: "低轨卫星通信天线", battery: "固态电池界面材料",
  biotech: "基因检测与核酸诊断", solar: "钙钛矿光伏电池", medical: "医疗影像识别",
  ev: "新能源汽车充电桩", compute: "大模型推理与算力", rail: "高速列车制动系统",
  hydrogen: "氢燃料电池", chemical: "精馏塔节能", drone: "无人机视觉识别",
  material: "石墨烯复合材料", farm: "智慧农业灌溉", printer: "３Ｄ 打印机喷头",
  rocket: "火箭回收", water: "海水淡化", building: "装配式建筑",
  grid: "智能电网", ship: "船舶动力", optics: "光学镜头", circuit: "人工智能芯片",
  turbine: "海上风力发电",
};

test("industry names resolve to the 20 new and 3 existing SVGs", () => {
  for (const [theme, name] of Object.entries(samples)) {
    assert.equal(matchIndustry(name)?.theme, theme, name);
    const source = readFileSync(new URL(`../public/illustrations/${theme}.svg`, import.meta.url), "utf8");
    assert.match(source, /viewBox="0 0 320 128"/);
  }
  assert.equal(matchIndustry("AI accelerator")?.theme, "compute");
  assert.equal(matchIndustry("Wind Turbine")?.theme, "turbine");
  assert.equal(matchIndustry("wafer")?.theme, "circuit");
  assert.equal(matchIndustry("Review of daily projects"), undefined);
});

const project = (i, name = "未命名项目") => ({
  id: `p${i}`, name, created_at: new Date(Date.UTC(2025, 0, 1, 0, i)).toISOString(),
});

test("fallback projects reuse all covers before a new round, without reordering the input", () => {
  const items = Array.from({ length: 69 }, (_, i) => project(i));
  const newestFirst = [...items].reverse();
  const covers = allocateProjectCovers(newestFirst);
  assert.deepEqual(newestFirst, [...items].reverse());
  assert.deepEqual(covers, allocateProjectCovers(items));
  for (let i = 0; i < items.length; i += 23) {
    const themes = items.slice(i, i + 23).map(item => covers.get(item.id).art.theme);
    assert.deepEqual(new Set(themes), new Set(Object.keys(samples)));
  }
  const partial = allocateProjectCovers(items.slice(0, 31));
  for (const [id, cover] of partial) assert.deepEqual(covers.get(id), cover);
});

test("repeated industries rotate tones, and direct project links have deterministic covers", () => {
  const same = [0, 1, 2, 3].map(i => project(i, "光伏发电"));
  const covers = allocateProjectCovers([...same, project(4)]);
  assert.deepEqual(same.map(({ id }) => covers.get(id).tone), [0, 22, -24, 0]);
  assert.ok(same.every(({ id }) => covers.get(id).art.theme === "solar"));
  assert.notEqual(covers.get("p4").art.theme, "solar");
  const link = project(9);
  assert.deepEqual(singleProjectCover(link.id, link.name), allocateProjectCovers([link]).get(link.id));
  const tied = [project(1), { ...project(1), id: "p2" }];
  assert.deepEqual(allocateProjectCovers(tied), allocateProjectCovers([...tied].reverse()));
});
