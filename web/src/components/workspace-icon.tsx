export type WorkspaceIconName = "search" | "globe" | "layers" | "trend" | "overview" | "analysis" | "layout" | "data" | "report" | "scope" | "chat" | "check" | "folder" | "folder-open" | "compose" | "compass" | "panel-open" | "panel-close" | "more" | "trash"
  | "user" | "bell" | "activity" | "refresh" | "back" | "chevron" | "history" | "tool" | "menu";

export default function WorkspaceIcon({ name, size = 22 }: { name: WorkspaceIconName; size?: number }) {
  const paths = {
    user: <><circle cx="12" cy="8" r="4" /><path d="M4.5 21a7.5 7.5 0 0 1 15 0" /></>,
    bell: <path d="M18 9a6 6 0 0 0-12 0c0 5-2.5 5.5-2.5 8h17C20.5 14.5 18 14 18 9ZM10 20a2.3 2.3 0 0 0 4 0M12 2v1" />,
    activity: <path d="M2 12h5l3-9 4 18 3-9h5" />,
    refresh: <path d="M20 5v5h-5m5 0a8.3 8.3 0 1 0-.8 6" />,
    back: <path d="M20 12H4m7-7-7 7 7 7" />,
    chevron: <path d="m9 6 6 6-6 6" />,
    history: <path d="M3 4v5h5m-5 0a9 9 0 1 1 .5 7M12 7v5l3.5 2" />,
    tool: <path d="M21 5a6 6 0 0 1-7.6 7.8L6 20.2a2.3 2.3 0 0 1-3.2-3.3l7.4-7.4A6 6 0 0 1 18 2l-4 4 3 3Z" />,
    menu: <path d="M4 6h16M4 12h16M4 18h16" />,
    search: <><circle cx="10" cy="10" r="7.5"/><path d="m16 16 5.5 5.5"/></>,
    globe: <><circle cx="12" cy="12" r="9" /><ellipse cx="12" cy="12" rx="4" ry="9" /><path d="M3 12h18" /></>,
    layers: <path d="m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5"/>,
    trend: <path d="M3 3v18h18M6 15l5-6 4 3 6-8M16 4h5v5"/>,
    overview: <><path d="m3 10 9-7 9 7M5 9v12h14V9" /><path d="M9 21v-8h6v8" /></>,
    analysis: <><path d="M3 21h18M5 17v-5h4v5M11 17V8h4v9M17 17V3h4v14" /></>,
    layout: <><circle cx="12" cy="5" r="3" /><circle cx="5" cy="19" r="3" /><circle cx="19" cy="19" r="3" /><path d="M12 8v4m0 0-7 4m7-4 7 4" /></>,
    data: <><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3" /></>,
    report: <><path d="M14 3H5v18h14V8l-5-5Zm0 0v5h5M9 12h6m-6 4h6" /></>,
    scope: <><path d="M4 7h16M4 17h16" /><circle cx="9" cy="7" r="2" fill="currentColor" /><circle cx="15" cy="17" r="2" fill="currentColor" /></>,
    chat: <path d="M21 11a9 9 0 0 1-9 9H4l-2 2V11a9 9 0 0 1 19 0ZM7 9h10M7 13h7" />,
    check: <path d="m5 12 4 4L19 6" />,
    folder: <path d="M3 7V5a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Zm0 2h18" />,
    "folder-open": <><path d="M3 17V5a2 2 0 0 1 2-2h5l2 3h6a2 2 0 0 1 2 2v2" /><path d="M6 10h15l-3 10H3l3-10Z" /></>,
    compose: <><path d="M10 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-5" /><path d="m18 3 3 3-10 10-4 1 1-4L18 3Z" /></>,
    compass: <><circle cx="12" cy="12" r="8.5" /><path d="M12 1v2m0 18v2M1 12h2m18 0h2" strokeWidth="1.4" /><path d="m16.5 7.5-3 6-6 3 3-6 6-3Z" fill="currentColor" fillOpacity=".3" /><path d="m16.5 7.5-3 6-3-3 6-3Z" fill="currentColor" stroke="none" /></>,
    "panel-open": <><rect x="3" y="4" width="18" height="16" rx="3" /><path d="M9 4v16m4-11 3 3-3 3" /></>,
    "panel-close": <><rect x="3" y="4" width="18" height="16" rx="3" /><path d="M9 4v16m7-11-3 3 3 3" /></>,
    more: <><circle cx="5" cy="12" r="1" fill="currentColor" /><circle cx="12" cy="12" r="1" fill="currentColor" /><circle cx="19" cy="12" r="1" fill="currentColor" /></>,
    trash: <><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7" /></>,
  };
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>;
}
