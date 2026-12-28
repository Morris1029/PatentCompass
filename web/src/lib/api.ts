"use client";
import useSWR, { mutate } from "swr";
import useSWRImmutable from "swr/immutable";
import { useRef } from "react";
import { matchesRefreshKey } from "./polling";

export type Json = Record<string, any>;
export type Page<T = Json> = { items: T[]; next_cursor?: string | null; total?: number; returned_count?: number; current_version_id?: string | null };
export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) { super(message); }
}
type Snapshot<T> = { tag: string; data: T };
export async function api<T = Json>(path: string, init?: RequestInit, cache?: { current: Snapshot<T> | null }): Promise<T> {
  const headers = new Headers(init?.headers);
  if (cache?.current) headers.set("If-None-Match", cache.current.tag);
  if (init?.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...init, headers, cache: "no-store" });
  if (response.status === 304 && cache?.current) return cache.current.data;
  if (!response.ok) {
    const error = await response.json().catch(() => ({ message: `请求失败（${response.status}）` }));
    throw new ApiError(response.status, error.code || "HTTP_ERROR", error.message, error.details);
  }
  const data = await response.json();
  const tag = response.headers.get("ETag");
  if (cache && tag) cache.current = { tag, data };
  return data;
}
export const post = <T = Json>(path: string, body: unknown = {}, idempotencyKey?: string) => api<T>(path, { method: "POST", body: body instanceof FormData ? body : JSON.stringify(body), headers: { "Idempotency-Key": idempotencyKey || crypto.randomUUID() } });
export const put = <T = Json>(path: string, body: unknown) => api<T>(path, { method: "PUT", body: JSON.stringify(body), headers: { "Idempotency-Key": crypto.randomUUID() } });
export const patch = <T = Json>(path: string, body: unknown) => api<T>(path, { method: "PATCH", body: JSON.stringify(body), headers: { "Idempotency-Key": crypto.randomUUID() } });
export function useApi<T = Json>(path: string | null, interval: number | ((data?: T) => number) = 0) {
  const feed = useRef<Snapshot<T> | null>(null);
  const fetcher = path === "/api/conversation-notifications" ? () => api<T>(path, undefined, feed) : api<T>;
  return useSWR<T>(path, fetcher, { refreshInterval: interval, revalidateOnFocus: true, errorRetryCount: 2 });
}
export function useReportVersion(reportId?: string, versionId?: string | null) {
  return useSWRImmutable<Json>(reportId && versionId ? `/api/reports/${reportId}/versions/${versionId}?view=display` : null, api<Json>, { errorRetryCount: 2 });
}
export function revalidate(paths: string[]) { return mutate(key => matchesRefreshKey(key, paths)); }
const refreshStorageKey = "patentcompass-refresh";
export function listenForRefresh() {
  const listener = (event: StorageEvent) => {
    if (event.key !== refreshStorageKey || !event.newValue) return;
    try {
      const { paths } = JSON.parse(event.newValue);
      if (Array.isArray(paths) && paths.every(path => typeof path === "string" && path.startsWith("/api/"))) void revalidate(paths);
    } catch { /* Ignore malformed invalidation messages. */ }
  };
  window.addEventListener("storage", listener);
  return () => window.removeEventListener("storage", listener);
}
export function refresh(...paths: string[]) {
  if (typeof window !== "undefined") {
    try { window.localStorage.setItem(refreshStorageKey, JSON.stringify({ paths, at: Date.now() })); } catch { /* Local refresh still works without storage. */ }
  }
  return revalidate(paths);
}
export function describe(value: unknown): string {
  if (value === null || value === undefined) return "待确认";
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (Array.isArray(value)) return value.map(describe).join("；");
  if (typeof value === "object") return Object.entries(value).map(([key, val]) => `${key}：${describe(val)}`).join("\n");
  return String(value);
}
export const statusLabel: Record<string, string> = { queued: "等待执行", running: "正在执行", waiting_input: "等待确认", cancelling: "正在停止", cancelled: "已停止", succeeded: "已完成", failed: "执行失败", ready: "就绪", parsing: "解析中", pending: "待处理", interrupted: "中断后恢复" };
export const terminal = (status?: string) => ["succeeded", "failed", "cancelled"].includes(status || "");
