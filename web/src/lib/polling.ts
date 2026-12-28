type Run = { status?: string };
const activeRun = (run: Run) => ["queued", "running", "cancelling"].includes(run.status || "");

export const projectInterval = (project?: { active_runs?: Run[] }) => project?.active_runs?.some(activeRun) ? 5000 : 30000;
export const noticeInterval = (feed?: { running_conversation_ids?: string[] }) => feed?.running_conversation_ids?.length ? 5000 : 15000;
export const materialInterval = (page?: { items?: Run[] }) => page?.items?.some(item => ["pending", "parsing", "uploading"].includes(item.status || "")) ? 2000 : 0;
export const datasetInterval = (page?: { items?: { versions?: Run[] }[] }) => page?.items?.some(item => item.versions?.some(version => ["pending", "waiting_input"].includes(version.status || ""))) ? 5000 : 0;
export const qualityInterval = (version?: Run) => ["pending", "waiting_input"].includes(version?.status || "") ? 5000 : 0;

export function matchesRefreshKey(key: unknown, paths: string[]) {
  return typeof key === "string" && key.startsWith("/api/") &&
    !/^\/api\/reports\/[^/]+\/versions\/[^/?]+\?view=display$/.test(key) &&
    (!paths.length || paths.some(path => key === path || key.startsWith(`${path}/`) || key.startsWith(`${path}?`)));
}
