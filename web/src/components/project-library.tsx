import { useState } from "react";
import { ArrowUpRight, Check, FileText, Plus, Search } from "lucide-react";
import { Json, useApi } from "@/lib/api";
import { ErrorNotice, Empty } from "./shared";
import { ProjectArt } from "./project-art";
import type { Navigate } from "./workspace";

type ProjectListProps = {
  items: Json[]; reports: boolean; navigate: Navigate;
  create: () => void; actions: (item: Json) => React.ReactNode;
};

function ReportRow({ project, navigate }: { project: Json; navigate: Navigate }) {
  const { data, error } = useApi(`/api/projects/${project.id}`);
  if (error) return <ErrorNotice error={error} />;
  if (!data) return <span className="library-pending">正在核对「{project.name}」的报告…</span>;
  if (!data.current_report_version_id) return null;
  return <button className="library-report" onClick={() => navigate({ project: project.id, view: "report", conversation: null })}>
    <FileText size={23} /><span><strong>{project.name}</strong><small>导航报告 · 当前采用版本</small></span><ArrowUpRight size={17} />
  </button>;
}

export default function ProjectLibrary({ items, reports, navigate, create, actions }: ProjectListProps) {
  const [search, setSearch] = useState("");
  const [visible, setVisible] = useState(12);
  const filtered = items.filter(item => item.name.toLowerCase().includes(search.toLowerCase().trim()));
  return <section className="pc-library">
    <header><h1>{reports ? "报告库" : "我的项目"}</h1>
      {!reports && <button className="btn primary" onClick={create}><Plus size={17} />新建项目</button>}
    </header>
    <label className="pc-library-search"><Search size={18} /><input type="search" value={search} placeholder="按项目名称查找" aria-label="按项目名称查找"
      onChange={e => { setSearch(e.target.value); setVisible(12); }} /></label>
    {reports ? <div className="library-reports">
      {filtered.slice(0, visible).map(item => <ReportRow key={item.id} project={item} navigate={navigate} />)}
      <div className="library-empty">已查看的项目中没有已采用的报告</div>
    </div> : filtered.length ? <div className="library-projects">
      {filtered.slice(0, visible).map(item => <div key={item.id} className="library-project">
        <button title={item.name} onClick={() => navigate({ project: item.id, view: "workbench", tab: "overview", conversation: null })}>
          <ProjectArt id={item.id} name={item.name} /><strong>{item.name}</strong>
        </button>
        <div className="project-heading">
          <span>{item.current_analysis_id ? <><Check size={14} /> 已有分析</> : item.dataset_version_id ? "已选数据" : "待选数据"}</span>
          <button className="library-compose" title="在项目内开始新对话" onClick={() => navigate({ project: item.id, view: "chat", conversation: null })}>新对话</button>
          {actions(item)}
        </div>
      </div>)}
    </div> : <Empty title={search ? "没有匹配的项目" : "还没有项目"} />}
    {filtered.length > visible && <button className="btn secondary library-more" onClick={() => setVisible(count => count + 12)}>
      {reports ? "继续查找报告" : "显示更多项目"}（{visible} / {filtered.length} 个项目）
    </button>}
  </section>;
}
