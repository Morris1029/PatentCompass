export const managementTabs = [
  { id: "overview", label: "运行总览", icon: "activity" },
  { id: "runs", label: "运行记录", icon: "history" },
  { id: "agent", label: "智能体", icon: "layout" },
  { id: "skills", label: "技能库", icon: "layers" },
  { id: "mcp", label: "MCP 工具", icon: "tool" },
] as const;

export const skillNames: Record<string, string> = {
  "patent-evidence-qa": "专利证据问答", "patent-navigation-report": "导航报告撰写",
  "patent-research-planning": "研究规划", "patent-research-strategy": "专利布局规划",
  "patent-result-revision": "成果修订", "patent-semantic-analysis": "语义分类与分析",
};

const taskNames: Record<string, string> = {
  auto: "自动研究", chat: "研究对话", search: "专利检索", analyze: "专利分析", revise_analysis: "分类修订",
  generate_report: "生成报告", revise_report: "修订报告", export_report: "导出报告", export: "文件导出",
  import: "导入数据", index: "生成向量", parse: "解析文件", generate_strategy: "生成布局计划",
};

export function taskName(key: string) {
  return taskNames[key] || key;
}

export function managementQuery(search: string, changes: Record<string, string | null>) {
  const next = new URLSearchParams(search);
  if (changes.management === null) for (const key of [...next.keys()]) if (key === "management" || key.startsWith("management_")) next.delete(key);
  for (const [key, value] of Object.entries(changes)) value === null ? next.delete(key) : next.set(key, value);
  return next.toString();
}

export const activeRunInterval = (data?: { status?: string }) => data && ["queued", "running", "cancelling", "waiting_input"].includes(data.status || "") ? 5000 : 0;
