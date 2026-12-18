type AnalysisTarget = { id: string; research_id?: string | null; main_conversation_id?: string | null; conversation_id?: string | null };
type Submit = (path: string, body: unknown, key: string) => Promise<Record<string, any>>;

export async function startAnalysisConversation(project: AnalysisTarget, semantic: boolean | "strategy", key: string, submit: Submit) {
  let conversationId = project.research_id ? project.main_conversation_id : semantic === "strategy" ? project.conversation_id : null;
  if (project.research_id && !conversationId) {
    conversationId = (await submit(`/api/research-versions/${project.research_id}/conversation`, {}, key)).conversation_id;
  }
  const message = {
    content: semantic === "strategy" ? "请基于当前检索到的专利、研究目标和范围，生成候选方向、文本形式的布局计划，说明目标匹配、原文依据、风险、阶段行动、交付物和验收条件，并保存到候选方向和布局计划页面。用分阶段的文字与清单呈现，不生成路线图图片。复用已有分析和真实统计；没有分析时先建立快速统计底稿。不生成报告，不执行全量语义分类；不伪造原始证据或统计。" : semantic ? "请基于当前研究范围和数据完成完整语义分析。" : "请基于当前研究范围和数据完成统计分析，不做语义分类。",
    action: semantic === "strategy" ? "auto" : "analyze", semantic_mode: semantic === true ? "full" : "off",
    ...(project.research_id ? { research_id: project.research_id } : {}),
  };
  if (conversationId) {
    return { ...await submit(`/api/conversations/${conversationId}/messages`, message, key), conversation_id: conversationId };
  }
  return submit(`/api/projects/${project.id}/conversations`, { initial_message: message }, key);
}
