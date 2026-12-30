"use client";
import { describe, Json } from "@/lib/api";

const fields: Record<string, { label: string; type?: string }> = {
  industry: { label: "研究领域" }, goal: { label: "研究目标" }, need: { label: "研究需求" }, focus: { label: "关注重点" },
  q: { label: "关键词" }, applicant: { label: "申请人" }, ipc: { label: "IPC 分类" }, source_region: { label: "来源地区" },
  coverage: { label: "覆盖范围" }, start: { label: "开始年份", type: "number" }, end: { label: "结束年份", type: "number" },
  application_start: { label: "申请开始日期", type: "date" }, application_end: { label: "申请结束日期", type: "date" },
};
export default function ScopeEditor({ value }: { value: Json }) {
  const fixed = value.fixed_selection;
  const visible = Object.keys(fields).filter(key => value[key] !== undefined || ["industry", "goal"].includes(key));
  return <div className="scope-editor">
    <div className="scope-editor-caption"><strong>研究范围</strong><span>
      {fixed ? `范围 V${fixed.number || 1} · ${fixed.full_dataset ? "全库 " : ""}${fixed.count.toLocaleString("zh-CN")} 件` : "固定版本范围"}
    </span></div>
    <dl>{visible.map(key => <div className="scope-edit-row" key={key}>
      <dt>{fields[key].label}</dt>
      <dd className="scope-readonly-value">{value[key] != null && value[key] !== "" ? describe(value[key]) : "未限定"}</dd>
    </div>)}</dl>
  </div>;
}
