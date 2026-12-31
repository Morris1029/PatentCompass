"use client";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { DraftPatent } from "./patent-evidence";
export type DraftAttachment = { localId: string; name: string; materialId?: string; runId?: string; status: string; error?: string };
const patentReferenceLimit = 10;
type Draft = { selection?: { id: string; label: string; count: number }; content: string; projectName?: string; reference?: { report_version_id: string; block_id?: string; block_ids?: string[]; text: string }; attachments?: DraftAttachment[]; patents?: DraftPatent[]; submissionKey?: string; submissionRevision?: number };
type State = {
  collapsed: boolean; drafts: Record<string, Draft>; runs: Record<string, string[]>; cursors: Record<string, number>;
  historyCollapsed: boolean; toggleHistory: () => void;
  noticeBaseline?: string; readNotices: string[];
  initializeNotices: (observedAt: string) => void; markNoticesRead: (ids: string[]) => void;
  addPatent: (key: string, item: DraftPatent) => void;
  collapse: () => void; draft: (key: string, patch: Partial<Draft>) => void; track: (project: string, run: string) => void; cursor: (run: string, seq: number) => void;
  forgetProject: (project: string) => void;
};
export const useStore = create<State>()(persist((set, get) => ({
  collapsed: false, historyCollapsed: false, drafts: {}, runs: {}, cursors: {}, readNotices: [],
  initializeNotices: observedAt => set(s => s.noticeBaseline ? s : { noticeBaseline: observedAt }),
  markNoticesRead: ids => set(s => ids.every(id => s.readNotices.includes(id)) ? s :
    { readNotices: [...new Set([...s.readNotices, ...ids])].slice(-400) }),
  addPatent: (key, item) => {
    const items = get().drafts[key]?.patents || [];
    if (items.some(entry => entry.application_id === item.application_id)) return;
    if (items.length >= patentReferenceLimit) throw new Error(`草稿最多可引用 ${patentReferenceLimit} 条专利证据`);
    get().draft(key, { patents: [...items, item], submissionKey: undefined });
  },
  collapse: () => set(s => ({ collapsed: !s.collapsed })),
  toggleHistory: () => set(s => ({ historyCollapsed: !s.historyCollapsed })),
  draft: (key, patch) => set(s => {
    const previous = s.drafts[key];
    const changed = (patch.content !== undefined && patch.content !== previous?.content) || ("reference" in patch && JSON.stringify(patch.reference) !== JSON.stringify(previous?.reference));
    return { drafts: { ...s.drafts, [key]: { ...previous, content: previous?.content || "", ...patch, ...(changed && !("submissionKey" in patch) ? { submissionKey: undefined } : {}) } } };
  }),
  track: (project, run) => set(s => ({ runs: { ...s.runs, [project]: [...new Set([run, ...(s.runs[project] || [])])].slice(0, 30) } })),
  cursor: (run, seq) => set(s => ({ cursors: { ...s.cursors, [run]: Math.max(seq, s.cursors[run] || 0) } })),
  forgetProject: project => set(s => {
    const runIds = new Set(s.runs[project] || []);
    return {
      drafts: Object.fromEntries(Object.entries(s.drafts).filter(([key]) => !key.startsWith(`${project}:`))),
      runs: Object.fromEntries(Object.entries(s.runs).filter(([key]) => key !== project)),
      cursors: Object.fromEntries(Object.entries(s.cursors).filter(([key]) => !runIds.has(key))),
    };
  }),
}), { name: "patentcompass-ui-v1", skipHydration: true }));
