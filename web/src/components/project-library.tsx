import { useState } from "react";
import { ArrowUpRight, Check, ChevronLeft, ChevronRight, Database, FileText, Plus, Search } from "lucide-react";
import { Json } from "@/lib/api";
import { Empty } from "./shared";
import { ProjectArt } from "./project-art";
import type { Navigate } from "./workspace";

type ProjectListProps = {
  items: Json[]; reports: boolean; navigate: Navigate;
  create: () => void; actions: (item: Json) => React.ReactNode;
};

function ReportCard({ project, navigate }: { project: Json; navigate: Navigate }) {
  return <button className="library-report" title={project.name} onClick={() => navigate({ project: project.id, view: "report", conversation: null })}>
    <span className="library-report-icon"><FileText size={23} /></span>
    <span><strong>{project.name}</strong><small>导航报告 · 当前采用版本</small></span>
    <ArrowUpRight size={17} />
  </button>;
}

export default function ProjectLibrary({ items, reports, navigate, create, actions }: ProjectListProps) {
  const [search, setSearch] = useState("");
  const [requestedPage, setPage] = useState(1);
  const pageSize = reports ? 9 : 12;
  const term = search.toLowerCase().trim();
  const filtered = items.filter(item => (!reports || item.current_report_version_id) && item.name.toLowerCase().includes(term));
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize));
  const page = Math.min(requestedPage, pageCount);
  const start = (page - 1) * pageSize;
  const pageItems = filtered.slice(start, start + pageSize);
  const changePage = (next: number) => { setPage(next); window.scrollTo(0, 0); };
  return <section className="pc-project-library">
    <header><h1>{reports ? "报告库" : "我的项目"}</h1>
      <div className="library-header-actions">
        <label className="pc-library-search"><Search size={18} /><input type="search" value={search} placeholder="按项目名称查找" aria-label="按项目名称查找"
          onChange={e => { setSearch(e.target.value); setPage(1); }} /></label>
        {!reports && <button className="btn primary" onClick={create}><Plus size={17} />新建项目</button>}
      </div>
    </header>
    {!filtered.length ? <Empty title={reports ? (term ? "没有匹配的报告" : "还没有已采用的报告") : (term ? "没有匹配的项目" : "还没有项目")} /> : reports ? <div className="library-reports">
      {pageItems.map(item => <ReportCard key={item.id} project={item} navigate={navigate} />)}
    </div> : <div className="library-projects">
      {pageItems.map(item => <div key={item.id} className="library-project">
        <button title={item.name} onClick={() => navigate({ project: item.id, view: "workbench", tab: "overview", conversation: null })}>
          <ProjectArt id={item.id} name={item.name} /><strong>{item.name}</strong>
        </button>
        <div className="library-project-footer">
          <span className={item.current_report_version_id || item.current_analysis_id ? "library-has-result" : undefined}>
            {item.current_report_version_id ? <><FileText size={14} />已生成报告</>
              : item.current_analysis_id ? <><Check size={15} />已有分析</>
              : item.dataset_version_id ? <><Database size={14} />已选数据</> : "待选数据"}
          </span>
          <button className="library-compose" title="在项目内开始新对话" onClick={() => navigate({ project: item.id, view: "chat", conversation: null })}>新对话</button>
          {actions(item)}
        </div>
      </div>)}
    </div>}
    {!!filtered.length && <nav className="library-pagination" aria-label={reports ? "报告分页" : "项目分页"}>
      <span role="status">第 {start + 1}–{start + pageItems.length} 项，共 {filtered.length} {reports ? "份报告" : "个项目"}</span>
      {pageCount > 1 && <div>
        <button className="btn secondary" disabled={page === 1} onClick={() => changePage(page - 1)}><ChevronLeft size={16} />上一页</button>
        <span>第 {page} / {pageCount} 页</span>
        <button className="btn secondary" disabled={page === pageCount} onClick={() => changePage(page + 1)}>下一页<ChevronRight size={16} /></button>
      </div>}
    </nav>}
  </section>;
}
