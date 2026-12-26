import type { Metadata, Viewport } from "next";
import "./globals.css";
import "@/components/management.css";
import "@/components/explorer.css";
import "@/components/workbench.css";
import "@/components/workspace-v2.css";
import "@/components/chat-v2.css";
import "@/components/analysis-v2.css";
import "@/components/report-v2.css";
export const metadata: Metadata = { title: "专利导航 · 研究工作台", description: "以真实数据和原文证据推进专利导航研究" };
export const viewport: Viewport = { width: "device-width", initialScale: 1, interactiveWidget: "resizes-content" };
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="zh-CN" data-scroll-behavior="smooth"><body className="draft ai-home workspace-shell">{children}</body></html>;
}
