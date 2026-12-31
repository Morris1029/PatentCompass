type Artifact = Record<string, any>;
const resourceKeys = ["report_version_id", "analysis_id", "chart_version_id", "file_id"];

export function analysisDestination(item: Artifact, researchId?: string) {
  const layout = item.kind === "strategy" || item.kind === "agent_strategy" || item.analysis_mode === "strategy";
  return { view: "workbench", tab: layout ? "layout" : "analysis", analysis: "technology",
    analysis_id: item.analysis_id, research: item.research_id || researchId || null, patent: null, chart_id: null };
}

export function completedStudyPreview(run: Artifact, reply?: Artifact) {
  const preview = run.study_preview;
  const reference = reply?.reference;
  if (run.status !== "succeeded" || !["chat", "analyze", "scope"].includes(run.plan?.action) ||
      run.id !== reply?.run_id || !preview?.records?.length || reference?.citations?.length ||
      reference?.scope_version_id !== run.scope_version_id) return;
  if (preview.records.every((row: Artifact) => reference?.dataset_version_ids?.includes(row.dataset_version_id))) return preview;
}

export function conversationArtifacts(activities: Artifact[], cards: Artifact[]) {
  const fallback = cards.filter(card => card.type !== "task" && resourceKeys.some(key => card[key]) &&
    !resourceKeys.filter(key => card[key]).every(key => activities.some(activity => activity[key] === card[key])));
  const reports = new Map<string, Artifact>();
  const actions: Artifact[] = [];
  const files = new Set<string>();
  for (const item of activities) {
    if (item.status === "succeeded" && item.file_id) {
      if (!files.has(item.file_id)) actions.push({ ...item, kind: "export" });
      files.add(item.file_id);
    } else if (item.status === "succeeded" && item.report_version_id) {
      const version = item.report_version_id;
      const revise = ["edit", "restore"].includes(item.change_kind) || item.kind === "revise_report";
      if (!reports.has(version)) actions.push({ ...item, kind: revise ? "revise_report" : "generate_report" });
      reports.set(version, { ...reports.get(version), ...item });
    } else actions.push(item);
  }
  for (const item of fallback) {
    if (item.report_version_id && (!item.file_id || reports.has(item.report_version_id))) {
      reports.set(item.report_version_id, { ...reports.get(item.report_version_id), ...item });
    }
  }
  const downloads = [...new Set<string>(fallback.filter(card => card.file_id && !files.has(card.file_id)).map(card => card.file_id))];
  // A single turn can publish multiple revisions or export an older one.
  const reportFiles = new Map<string, string[]>();
  const separateFiles = new Set([...files, ...downloads]);
  for (const { file_id, report_version_id } of [...actions, ...cards]) {
    if (!reports.has(report_version_id) || !separateFiles.delete(file_id)) continue;
    reportFiles.set(report_version_id, [...(reportFiles.get(report_version_id) || []), file_id]);
  }
  return { actions, fallback, reports: [...reports.values()], downloads, reportFiles, separateFiles: [...separateFiles] };
}
