"use client";
import { patentCitation } from "@/lib/patent-citation";
import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Extension, Node as TiptapNode, mergeAttributes, type Editor, type JSONContent } from "@tiptap/core";
import { EditorContent, NodeViewWrapper, ReactNodeViewRenderer, useEditor, type NodeViewProps } from "@tiptap/react";
import { Plugin } from "@tiptap/pm/state";
import { Decoration, DecorationSet } from "@tiptap/pm/view";
import StarterKit from "@tiptap/starter-kit";
import Placeholder from "@tiptap/extension-placeholder";
import { Table, TableRow, TableCell, TableHeader } from "@tiptap/extension-table";
import { api, Json, post, useApi } from "@/lib/api";
import { useStore } from "@/lib/store";
import { documentText, reportDraftKey, reportNodeTypes, reportOutline, sourceGroups, type DocumentNode } from "@/lib/report-document";
import { EChart } from "./charts";
import { ErrorNotice, Modal, TaskCard } from "./shared";
import { History, List, SquarePen } from "lucide-react";
import "./report-editor.css";

type Selection = { ids: string[]; text: string };
type Diagram = { kind: "tree" | "flow" | "roadmap"; title: string; nodes: { id: string; label: string; text: string }[]; edges: { source: string; target: string; label?: string }[] };
type Figures = { assets: Json; editDiagram?: (spec: Diagram, position: number) => void; enlarge?: (chart: Json) => void };
const FigureContext = createContext<Figures>({ assets: {} });

const ReportDocument = TiptapNode.create({ name: "doc", topNode: true, content: "reportTitle block+" });
const ReportTitle = TiptapNode.create({ name: "reportTitle", content: "inline*", defining: true,
  parseHTML: () => [{ tag: "h1.report-document-title" }],
  renderHTML: ({ HTMLAttributes }) => ["h1", mergeAttributes(HTMLAttributes, { class: "report-document-title" }), 0] });
const Citation = TiptapNode.create({ name: "citation", inline: true, group: "inline", atom: true,
  addAttributes: () => ({ kind: { default: "material" }, source_id: { default: "" }, label: { default: "[来源]" } }),
  parseHTML: () => [{ tag: "sup[data-source-id]", getAttrs: element => ({ source_id: (element as HTMLElement).dataset.sourceId }) }],
  renderHTML: ({ node }) => ["sup", { "data-source-id": node.attrs.source_id, class: "report-citation",
    role: "button", tabindex: "0", "aria-haspopup": "dialog", "aria-label": `查看来源 ${node.attrs.label}` }, node.attrs.label] });
const StableIds = Extension.create({ name: "reportStableIds",
  addGlobalAttributes: () => [{ types: reportNodeTypes, attributes: { id: { default: null,
    parseHTML: element => element.getAttribute("data-report-block"),
    renderHTML: attrs => attrs.id ? { "data-report-block": attrs.id, id: `report-${attrs.id}` } : {} } } }],
  addProseMirrorPlugins() { return [new Plugin({ props: { decorations(state) {
    const outline = new Map(reportOutline(state.doc.toJSON()).map(item => [item.id, item.number]));
    const decorations: Decoration[] = [];
    state.doc.forEach((node, position) => {
      const number = node.type.name === "heading" && outline.get(node.attrs.id);
      if (number) decorations.push(Decoration.node(position, position + node.nodeSize, { "data-report-number": number }));
    });
    return DecorationSet.create(state.doc, decorations);
  } }, appendTransaction: (_transactions, _old, state) => {
    const seen = new Set<string>(); const transaction = state.tr;
    state.doc.descendants((node, position) => {
      if (!reportNodeTypes.includes(node.type.name)) return;
      let id = node.attrs.id;
      if (!id || seen.has(id)) { id = crypto.randomUUID(); transaction.setNodeMarkup(position, undefined, { ...node.attrs, id }); }
      seen.add(id);
    });
    return transaction.docChanged ? transaction : null;
  } })]; },
});

function FigureView({ node, selected, editor, updateAttributes, getPos }: NodeViewProps) {
  const context = useContext(FigureContext); const attrs = node.attrs;
  const asset = context.assets[attrs.asset_id] || context.assets[`${attrs.chart_id}:${attrs.chart_version_id}`];
  const diagram = node.type.name === "reportDiagram";
  const url = asset?.download_url || (attrs.file_id ? `/api/files/${encodeURIComponent(attrs.file_id)}` : undefined);
  return <NodeViewWrapper as="figure" className={`report-editor-figure ${selected ? "is-selected" : ""}`} contentEditable={false}
    style={{ width: `${attrs.width_percent || 100}%`, marginLeft: attrs.alignment === "left" ? 0 : "auto", marginRight: attrs.alignment === "right" ? 0 : "auto" }}>
    {node.type.name === "reportChart" ? asset?.option ? <div className="report-inline-chart"><EChart option={asset.option} /></div> : <p className="notice">正在准备图表快照，保存后可查看。</p> :
      url ? <img src={url} alt={attrs.caption || (diagram ? "研究结构图" : "AI 生成示意图")} /> :
      <div className="report-diagram-preview">{(attrs.spec?.nodes || []).map((item: Json) => <div key={item.id}><strong>{item.label}</strong><p>{item.text}</p></div>)}</div>}
    <figcaption>{attrs.caption || (diagram ? attrs.spec?.title : "")}
      {node.type.name === "reportChart" && asset?.option && <button className="text-button" type="button" aria-haspopup="dialog"
        onClick={() => context.enlarge?.(asset)}>放大图表</button>}
    </figcaption>
    {node.type.name === "reportImage" && <p className="small muted">AI 生成示意图</p>}
    {selected && editor.isEditable && <div className="report-figure-controls" aria-label="图形设置">
      <label>图题<input aria-label="图题" value={attrs.caption || ""} onChange={event => updateAttributes({ caption: event.target.value })} /></label>
      <label>宽度<select aria-label="图形宽度" value={attrs.width_percent || 100} onChange={event => updateAttributes({ width_percent: Number(event.target.value) })}><option value={100}>整行</option><option value={50}>半行</option></select></label>
      <label>对齐<select aria-label="图形对齐" value={attrs.alignment || "center"} onChange={event => updateAttributes({ alignment: event.target.value })}><option value="left">左</option><option value="center">中</option><option value="right">右</option></select></label>
      {diagram && <button type="button" className="text-button" onClick={() => { const position = getPos(); if (typeof position === "number") context.editDiagram?.(attrs.spec, position); }}>编辑节点与连线</button>}
      <button type="button" className="text-button" onClick={() => editor.commands.deleteSelection()}>移除图形</button>
    </div>}
  </NodeViewWrapper>;
}

function figureNode(name: string) {
  return TiptapNode.create({ name, group: "block", atom: true, draggable: true,
    addAttributes: () => Object.fromEntries(["asset_id", "chart_id", "chart_version_id", "file_id", "spec", "caption", "width_percent", "alignment"].map(key => [key, { default: key === "width_percent" ? 100 : key === "alignment" ? "center" : null }])),
    parseHTML: () => [{ tag: `figure[data-figure-kind="${name}"]` }],
    renderHTML: ({ HTMLAttributes }) => ["figure", mergeAttributes(HTMLAttributes, { "data-figure-kind": name })],
    addNodeView: () => ReactNodeViewRenderer(FigureView),
  });
}
const extensions = [ReportDocument, ReportTitle, StarterKit.configure({ document: false }), StableIds,
  Placeholder.configure({ placeholder: "直接输入正文，或从工具栏插入标题、表格和图形…" }),
  Table.configure({ resizable: true }), TableRow, TableHeader, TableCell, Citation,
  figureNode("reportChart"), figureNode("reportDiagram"), figureNode("reportImage")];

function selectionFromEditor(editor: Editor): Selection | undefined {
  const { from, to, empty } = editor.state.selection;
  if (empty) return;
  const ids: string[] = [], parts: string[] = [];
  editor.state.doc.nodesBetween(from, to, (node, position, parent) => {
    if (parent?.type.name !== "doc") return;
    if (node.type.name === "reportTitle" || node.isAtom) return false;
    if (node.attrs.id) {
      const start = Math.max(0, from - position - 1), end = Math.min(node.content.size, to - position - 1);
      const text = end > start ? node.textBetween(start, end, "\n", leaf => leaf.type.name === "citation" ? leaf.attrs.label : "") : "";
      if (text.trim()) { ids.push(node.attrs.id); parts.push(text); }
    }
    return false;
  });
  return parts.length ? { ids, text: parts.join("\n\n").slice(0, 20000) } : undefined;
}

function insertFigure(editor: Editor | null, figure: JSONContent) {
  if (!editor) return;
  const { $from } = editor.state.selection;
  if ($from.depth > 1) editor.chain().focus().insertContentAt($from.after(1), figure).run();
  else editor.chain().focus().insertContent(figure).run();
}

function jump(id: string) {
  document.getElementById("report-" + id)?.scrollIntoView({ block: "start", behavior: "instant" });
}

function ReportOutline({ outline, sources, onHistory }: {
  outline: ReturnType<typeof reportOutline>; sources: boolean; onHistory: () => void;
}) {
  const ref = useRef<HTMLElement>(null);
  const [active, setActive] = useState("");
  useEffect(() => {
    const nav = ref.current!;
    const sections = Array.from(nav.querySelectorAll("button[aria-controls]"), button =>
      document.getElementById(button.getAttribute("aria-controls")!)).filter((node): node is HTMLElement => !!node);
    const update = () => {
      const top = nav.getBoundingClientRect().top + 10;
      const current = sections.findLast(section => section.getBoundingClientRect().top <= top) || sections[0];
      setActive(current?.id || "");
    };
    update();
    window.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => { window.removeEventListener("scroll", update); window.removeEventListener("resize", update); };
  }, [outline, sources]);
  useEffect(() => {
    const nav = ref.current!;
    const button = nav.querySelector<HTMLElement>("[aria-current]");
    if (!button) return;
    if (button.offsetTop < nav.scrollTop || button.offsetTop + button.offsetHeight > nav.scrollTop + nav.clientHeight)
      nav.scrollTop = button.offsetTop - nav.clientHeight / 2;
  }, [active]);
  return <aside className="report-document-outline" aria-label="报告目录" ref={ref}>
    <strong>报告目录</strong>
    {outline.map(item => <button key={item.id} type="button" className={item.level === 1 ? "chapter" : ""}
      style={{ paddingLeft: `${10 + (item.level - 1) * 12}px` }} aria-controls={`report-${item.id}`}
      aria-current={active === "report-" + item.id ? "location" : undefined} onClick={() => jump(item.id)}>
      <span>{item.level === 1 && item.title.startsWith("附录") ? "" : item.number}</span>{item.title}
    </button>)}
    {sources && <button type="button" aria-controls="report-sources" aria-current={active === "report-sources" ? "location" : undefined} onClick={() => jump("sources")}>参考来源</button>}
    <button type="button" className="outline-history" onClick={onHistory}><History size={16} />修改记录</button>
  </aside>;
}

export default function ReportEditor({ project, version, currentId, editable, onDirty, onSaved, onReference, chartIds = [], tools, onHistory }: {
  project: Json; version: Json; currentId: string; editable: boolean; onDirty: (dirty: boolean) => void;
  tools: HTMLElement | null; onHistory: () => void;
  onSaved: (result: Json) => void; onReference: (selection: Selection, instruction?: string) => void; chartIds?: string[];
}) {
  const key = reportDraftKey(project.id, version.research_id || "legacy", version.id);
  const [unmergedDraft, setUnmergedDraft] = useState("");
  const [showDraft, setShowDraft] = useState(false);
  const [sourceId, setSourceId] = useState<string>();
  const [enlarged, setEnlarged] = useState<Json>();
  const [editing, setEditing] = useState(false);
  const references: Json[] = version.content.source_references || [];
  const groups = sourceGroups(references);
  const source = references.find(item => item.source_id === sourceId);
  const snapshot = source?.evidence?.content;
  const excerptOnly = snapshot?.direction_id && snapshot.quote && snapshot.abstract === snapshot.quote;
  const { data: patent } = useApi(excerptOnly && version.analysis_id && source?.evidence?.application_id
    ? `/api/projects/${project.id}/patents/${source.evidence.application_id}?analysis_id=${version.analysis_id}` : null);
  const expanded = excerptOnly && patent?.application_number === snapshot.application_number
    && patent?.dataset_version_id === snapshot.dataset_version_id && patent?.abstract?.includes(snapshot.quote);
  const original = expanded && patent ? { ...snapshot, abstract: patent.abstract, applicants: patent.applicants } : snapshot;
  const showSource = (event: React.MouseEvent | React.KeyboardEvent) => {
    const target = (event.target as HTMLElement).closest<HTMLElement>("[data-source-id]");
    if (!target?.dataset.sourceId) return;
    event.preventDefault(); event.stopPropagation();
    target.focus({ preventScroll: true });
    setSourceId(target.dataset.sourceId);
  };
  const storeDraft = useStore(state => state.draft); const restored = useRef(false);
  const initial = useRef<JSONContent>(version.content.document);
  const [doc, setDoc] = useState<JSONContent>(initial.current); const [selection, setSelection] = useState<Selection>();
  const [, refreshSelection] = useState(0);
  const [error, setError] = useState<unknown>(); const [pending, setPending] = useState(false); const [run, setRun] = useState<string>();
  const [recovered, setRecovered] = useState(false); const [mode, setMode] = useState<"chart" | "diagram" | "image" | "ai">();
  const [initialized, setInitialized] = useState(false);
  const [chartChoice, setChartChoice] = useState(""); const [assets, setAssets] = useState<Json>(version.content.assets || {});
  const [diagram, setDiagram] = useState<{ spec: Diagram; position?: number }>(); const [prompt, setPrompt] = useState("");
  const [imageRun, setImageRun] = useState<string>(); const [imageBusy, setImageBusy] = useState(false); const [instruction, setInstruction] = useState("");
  const { data: task } = useApi(run ? `/api/runs/${run}` : null, value => ["succeeded", "failed", "cancelled"].includes(value?.status) ? 0 : 1500);
  const { data: imageTask } = useApi(imageRun ? `/api/runs/${imageRun}` : null, value => ["succeeded", "failed", "cancelled"].includes(value?.status) ? 0 : 1500);
  const dirty = JSON.stringify(doc) !== JSON.stringify(initial.current);
  const latest = useRef({ doc, dirty }); latest.current = { doc, dirty };
  const editor = useEditor({ extensions, content: initial.current, immediatelyRender: false,
    editable: false, editorProps: { attributes: { class: "report-rich-document", "aria-label": "报告正文" } },
    onUpdate: ({ editor: value }) => setDoc(value.getJSON()), onSelectionUpdate: ({ editor: value }) => { setSelection(selectionFromEditor(value)); refreshSelection(value => value + 1); },
  });
  useEffect(() => { editor?.setEditable(editable && editing && !pending, false); }, [editor, editing, editable, pending]);
  useEffect(() => {
    if (!editor || restored.current) return;
    restored.current = true;
    initial.current = editor.getJSON(); setDoc(initial.current);
    // A successful save in a different tab can clear the shared draft while this tab loses a conflict.
    const saved = sessionStorage.getItem(key) || useStore.getState().drafts[key]?.content;
    if (saved) {
      try {
        const value = JSON.parse(saved);
        if (value.type === "doc" && editable) {
          editor.commands.setContent(value, { emitUpdate: false }); setDoc(value); setRecovered(true); setEditing(true);
        } else if (value.type === "doc") {
          setUnmergedDraft(documentText(value));
        }
      } catch { /* An invalid local draft cannot replace the saved report. */ }
    }
    setInitialized(true);
  }, [editor, key, editable]);
  useEffect(() => { onDirty(dirty); }, [dirty, onDirty]);
  useEffect(() => {
    if (!initialized || !editable) return;
    if (!dirty) { sessionStorage.removeItem(key); storeDraft(key, { content: "" }); return; }
    const timer = window.setTimeout(() => {
      const content = JSON.stringify(doc);
      storeDraft(key, { content });
      if (sessionStorage.getItem(key)) sessionStorage.setItem(key, content);
    }, 600);
    return () => window.clearTimeout(timer);
  }, [doc, dirty, editable, key, storeDraft, initialized]);
  useEffect(() => {
    const preserve = () => {
      if (!latest.current.dirty) return;
      const content = JSON.stringify(latest.current.doc);
      storeDraft(key, { content });
      if (sessionStorage.getItem(key)) sessionStorage.setItem(key, content);
    };
    const warn = (event: BeforeUnloadEvent) => { if (latest.current.dirty) { preserve(); event.preventDefault(); } };
    window.addEventListener("beforeunload", warn);
    return () => { preserve(); window.removeEventListener("beforeunload", warn); };
  }, [key, storeDraft]);
  useEffect(() => { if (task && ["failed", "cancelled"].includes(task.status)) setPending(false); }, [task]);
  useEffect(() => { if (imageTask && ["failed", "cancelled"].includes(imageTask.status)) setImageBusy(false); }, [imageTask]);
  const save = async () => {
    if (!editor || !dirty) return;
    setPending(true); setError(undefined);
    try {
      sessionStorage.setItem(key, JSON.stringify(editor.getJSON()));
      const value = await post(`/api/reports/${version.report_id}/revisions`, { research_id: version.research_id,
      base_version_id: version.id, expected_current_version_id: currentId, document: editor.getJSON() }); setRun(value.run_id); }
    catch (failure) { setError(failure); setPending(false); }
  };
  const saved = (result: Json) => { initial.current = editor?.getJSON() || doc; latest.current = { doc: initial.current, dirty: false };
    sessionStorage.removeItem(key);
    setDoc(initial.current); setPending(false); storeDraft(key, { content: "" }); onDirty(false); onSaved(result); };
  const reference = (request?: string) => { if (dirty) { setError(new Error("请先保存正文修改，再将选中文字交给 Agent。")); return; } if (selection) { onReference(selection, request); setSelection(undefined); setMode(undefined); } };
  const insertChart = async () => {
    try { const chart = await api(`/api/charts/${chartChoice}`); const assetId = `${chart.id}:${chart.version_id}`;
      setAssets(previous => ({ ...previous, [assetId]: chart })); insertFigure(editor, { type: "reportChart", attrs: {
        chart_id: chart.id, chart_version_id: chart.version_id, asset_id: assetId, caption: chart.data?.title || "样本统计" } }); setMode(undefined);
    } catch (failure) { setError(failure); }
  };
  const beginImage = async () => {
    setImageBusy(true); setError(undefined);
    try { const value = await post("/api/capabilities/generate_report_image/invoke", { project_id: project.id, prompt }); setImageRun(value.run_id); }
    catch (failure) { setError(failure); setImageBusy(false); }
  };
  const finishImage = (result: Json) => { if (!result.file_id) return;
    queueMicrotask(() => insertFigure(editor, { type: "reportImage", attrs: { file_id: result.file_id, caption: "AI 生成应用场景示意图" } }));
    setMode(undefined); setImageRun(undefined); setImageBusy(false); };
  const startDiagram = () => { setDiagram({ spec: { kind: "roadmap", title: "研究验证与布局路线", nodes: [
    { id: "stage-1", label: "证据核验", text: "明确范围，核对原文与现有分析" }, { id: "stage-2", label: "验证与布局", text: "开展验证，形成交付物及验收条件" }], edges: [{ source: "stage-1", target: "stage-2" }] } }); setMode("diagram"); };
  const editDiagram = (spec: Diagram, position: number) => { setDiagram({ spec: structuredClone(spec), position }); setMode("diagram"); };
  const applyDiagram = (spec: Diagram) => {
    if (!editor || !diagram) return;
    if (diagram.position !== undefined) editor.chain().focus().setNodeSelection(diagram.position).updateAttributes("reportDiagram", { spec, asset_id: null, caption: spec.title }).run();
    else insertFigure(editor, { type: "reportDiagram", attrs: { spec, caption: spec.title } });
    setMode(undefined);
  };
  const outline = useMemo(() => reportOutline(doc as DocumentNode), [doc]);
  const title = doc.content?.[0];
  const lead = doc.content?.find(node => node.attrs?.id === "body-decision-1");
  if (!editor) return <p className="notice" role="status">正在准备全文编辑器…</p>;
  const button = (label: string, action: () => void, active = false, disabled = false) => <button type="button" key={label} className={active ? "active" : ""} title={label} aria-label={label} aria-pressed={active} disabled={!editable || pending || disabled} onMouseDown={event => event.preventDefault()} onClick={action}>{label}</button>;
  return <div className="report-editor">
    {tools && createPortal(<>
      <label className="reader-jump"><List size={16} />目录
        <select aria-label="跳转到章节" value="" onChange={event => jump(event.target.value)}>
          <option value="" disabled>目录 · {outline.length} 节</option>
          {outline.map(item => <option key={item.id} value={item.id}>{item.number}　{item.title}</option>)}
          {!!groups.length && <option value="sources">参考来源</option>}
        </select>
      </label>
      {editing ? <button type="button" className="btn secondary" disabled={dirty || pending} onClick={() => setEditing(false)}>返回阅读</button>
        : editable ? <button className="btn secondary" aria-label="编辑正文" onClick={() => setEditing(true)}><SquarePen size={16} />编辑</button> : <span className="small muted">只读</span>}
    </>, tools)}
    {editing && <div className="report-rich-toolbar" role="toolbar" aria-label="报告编辑工具">
      <select aria-label="文字样式" disabled={!editable || pending} value={editor.isActive("heading") ? String(editor.getAttributes("heading").level) : "paragraph"}
        onChange={event => event.target.value === "paragraph" ? editor.chain().focus().setParagraph().run() : editor.chain().focus().setHeading({ level: Number(event.target.value) as 1 | 2 | 3 }).run()}>
        <option value="paragraph">正文</option><option value="1">一级标题</option><option value="2">二级标题</option><option value="3">三级标题</option>
      </select>
      {button("加粗", () => editor.chain().focus().toggleBold().run(), editor.isActive("bold"))}
      {button("斜体", () => editor.chain().focus().toggleItalic().run(), editor.isActive("italic"))}
      {button("下划线", () => editor.chain().focus().toggleUnderline().run(), editor.isActive("underline"))}
      {button("列表", () => editor.chain().focus().toggleBulletList().run(), editor.isActive("bulletList"))}
      {button("编号", () => editor.chain().focus().toggleOrderedList().run(), editor.isActive("orderedList"))}
      {button("引用", () => editor.chain().focus().toggleBlockquote().run(), editor.isActive("blockquote"))}
      {button("表格", () => editor.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run())}
      {editor.isActive("table") && <>{button("加行", () => editor.chain().focus().addRowAfter().run())}{button("加列", () => editor.chain().focus().addColumnAfter().run())}{button("删行", () => editor.chain().focus().deleteRow().run())}{button("删列", () => editor.chain().focus().deleteColumn().run())}{button("移除表格", () => editor.chain().focus().deleteTable().run())}</>}
      {button("数据图", () => setMode("chart"))}{button("路线 / 结构图", startDiagram)}{button("生成插画", () => setMode("image"))}
      {button("撤销", () => editor.chain().focus().undo().run(), false, !editor.can().undo())}{button("重做", () => editor.chain().focus().redo().run(), false, !editor.can().redo())}
      <button type="button" className="btn primary" disabled={!editable || !dirty || pending} onClick={save}>{pending ? "正在保存…" : "保存修改"}</button>
      <span className="small muted" role="status">{dirty ? "未保存 · 草稿已保留在本机" : editable ? "可直接编辑全文" : "历史版本 · 只读"}</span>
    </div>}
    {enlarged && <Modal wide title={enlarged.option.title?.text || "报告图表"} close={() => setEnlarged(undefined)}>
      <div className="report-chart-zoom" role="region" tabIndex={0} aria-label="图表详情，可横向滚动"><EChart option={enlarged.option} large /></div>
    </Modal>}
    {recovered && <p className="notice">已恢复本机未保存的草稿。<button type="button" className="text-button" onClick={() => { editor.commands.setContent(initial.current); storeDraft(key, { content: "" }); setRecovered(false); }}>放弃草稿</button></p>}
    {unmergedDraft && <p className="notice">此版本在本机有尚未合并的修改。<button type="button" className="text-button" onClick={() => setShowDraft(true)}>找回本机草稿</button></p>}
    {showDraft && <Modal title="未合并的本机草稿" close={() => setShowDraft(false)} wide>
      <p>下方是草稿文字。可复制需要的段落，回到最新版本核对后再编辑。历史正文保持原样。</p>
      <textarea aria-label="本机草稿文字" style={{ width: "100%" }} rows={14} readOnly value={unmergedDraft} onFocus={e => e.currentTarget.select()} />
    </Modal>}
    <ErrorNotice error={error} />
    {run && <TaskCard id={run} project={project} onResult={saved} />}
    {selection && <div className="report-selection-toolbar" role="toolbar" aria-label="所选文字操作"><span className="small">已选择 {selection.text.length} 字</span><button type="button" className="text-button" disabled={!editable || dirty} onMouseDown={event => event.preventDefault()} onClick={() => { setInstruction(""); setMode("ai"); }}>让 Agent 修改</button><button type="button" className="text-button" disabled={dirty} onMouseDown={event => event.preventDefault()} onClick={() => reference()}>引用到主对话</button>{dirty && <span className="small muted">请先保存修改</span>}</div>}
    <div className="report-document-layout">
      <ReportOutline outline={outline} sources={!!groups.length} onHistory={onHistory} />
      <article className="report-paper report-continuous-paper" data-report-version={version.id} data-template={version.content.layout?.template_version}
        onMouseDownCapture={e => { if ((e.target as HTMLElement).closest("[data-source-id]")) e.preventDefault(); }}
        onClickCapture={showSource} onKeyDownCapture={e => { if (e.key === "Enter" || e.key === " ") showSource(e); }}>
        {!editing && title?.type === "reportTitle" && <header className="reader-cover">
          <span>专利导航报告</span>
          <h1>{documentText(title as DocumentNode)}</h1>
          <div className="report-cover-meta">{project.research_number && `研究 V${project.research_number}　·　`}{outline.length} 节{groups.length > 0 && `　·　${groups.length} 份引用来源`}<span>选中文字可追问</span></div>
          {lead && <div className="report-lead">
            <strong>评审要点</strong>
            <p onMouseUp={event => {
              const range = window.getSelection();
              setSelection(range && !range.isCollapsed && event.currentTarget.contains(range.anchorNode) && event.currentTarget.contains(range.focusNode)
                ? { ids: ["body-decision-1"], text: range.toString().slice(0, 20000) } : undefined);
            }}>{lead.content?.filter(node => node.type !== "citation").map(node => documentText(node as DocumentNode))}</p>
            {lead.content?.filter(node => node.type === "citation").map((node, index) =>
              <button key={index} className="report-citation" data-source-id={node.attrs?.source_id} aria-label={`查看来源 ${node.attrs?.label}`}>{node.attrs?.label}</button>)}
            <button type="button" className="text-button" onClick={() => jump("body-decision-1")}>定位原文 →</button>
          </div>}
        </header>}
        <FigureContext.Provider value={{ assets, editDiagram, enlarge: setEnlarged }}><EditorContent editor={editor} /></FigureContext.Provider>
        {!!groups.length && <section className="report-source-list" id="report-sources"><h2>参考来源</h2>
          <p className="muted">{groups.length} 份来源 · {references.length} 条原文记录。同一来源的不同段落可分别查看。</p>
          {groups.map(group => <p key={group[0].source_id}>
            {group.map(item => <button key={item.source_id} type="button" className="text-button" data-source-id={item.source_id}
              id={`source-${item.source_id}`} aria-label={`查看来源 [${item.number}]`}>[{item.number}]</button>)}{" "}
            {group[0].kind === "patent" ? patentCitation(group[0].evidence.content) : group[0].source_metadata?.title || group[0].source_metadata?.url || "项目研究资料"}
            {group[0].source_metadata?.published_at && ` · ${group[0].source_metadata.published_at}`}
          </p>)}
        </section>}
        <footer className="report-footnote">证据、资料来源和图形版本随报告保存。研究结论受样本覆盖与字段完整性限制。</footer>
      </article></div>
    {sourceId && <Modal title={source ? `来源 [${source.number}] · 第 ${version.number} 版` : "来源暂不可用"} close={() => setSourceId(undefined)}>
      <div className="source-original" data-original-source={sourceId}>
        {original ? <><div className="source-locator">{original.application_number} · {original.source_sheet} 第 {original.source_row} 行</div>
          <p className="patent-citation">{patentCitation(original, source?.number)}</p>
          <strong>{excerptOnly && !expanded ? "引文片段" : "摘要原文"}</strong><p>{original.abstract || "本条记录未提供摘要，当前只能核对标题。"}</p></> :
          source?.text ? <><h3>{source.source_metadata?.title || "项目研究资料"}</h3><p>{source.text}</p>
            {source.source_metadata?.url && <a target="_blank" rel="noopener noreferrer" href={source.source_metadata.url}>打开原始网页 ↗</a>}</> :
          <p role="alert">该版本没有可读取的原文。请查看报告来源清单或核对数据版本。</p>}
        <button type="button" className="btn secondary" onClick={() => setSourceId(undefined)}>返回引用段落</button>
      </div>
    </Modal>}
    {mode === "ai" && selection && <Modal title="修改选中文字" close={() => setMode(undefined)}><blockquote className="quote">{selection.text.slice(0, 600)}</blockquote><label className="form-field">修改要求<textarea autoFocus rows={4} value={instruction} onChange={event => setInstruction(event.target.value)} placeholder="说明修改目标及需要保留的事实" /></label><button type="button" className="btn primary" disabled={!instruction.trim()} onClick={() => reference(instruction)}>带入主对话</button></Modal>}
    {mode === "chart" && <Modal title="插入数据图" close={() => setMode(undefined)}><p className="small muted">数据图采用统计结果，保存后固定本次图表版本。</p><label className="form-field">图表<select value={chartChoice} onChange={event => setChartChoice(event.target.value)}><option value="">选择图表</option>{chartIds.map(id => <ChartChoice key={id} id={id} />)}</select></label><button type="button" className="btn primary" disabled={!chartChoice} onClick={insertChart}>插入选定图表</button><ErrorNotice error={error} /></Modal>}
    {mode === "diagram" && diagram && <DiagramDialog initial={diagram.spec} close={() => setMode(undefined)} apply={applyDiagram} />}
    {mode === "image" && <Modal title="生成报告插画" close={() => setMode(undefined)}><p className="small muted">用于封面和应用场景示意。数据图、技术树和路线图请使用程序图形。</p><label className="form-field">图片描述<textarea autoFocus rows={5} value={prompt} onChange={event => setPrompt(event.target.value)} placeholder="描述场景、主体、风格及画面比例" /></label><button type="button" className="btn primary" disabled={!prompt.trim() || imageBusy} onClick={beginImage}>{imageBusy ? "正在生成…" : "生成并插入"}</button>{imageRun && <TaskCard id={imageRun} project={project} onResult={finishImage} />}<ErrorNotice error={error} /></Modal>}
  </div>;
}

function ChartChoice({ id }: { id: string }) { const { data } = useApi(`/api/charts/${id}`); return <option value={id}>{data?.data?.title || data?.option?.title?.text || "正在读取图表…"}</option>; }

function DiagramDialog({ initial, close, apply }: { initial: Diagram; close: () => void; apply: (spec: Diagram) => void }) {
  const [spec, setSpec] = useState(initial);
  const updateNode = (id: string, patch: Json) => setSpec(value => ({ ...value, nodes: value.nodes.map(node => node.id === id ? { ...node, ...patch } : node) }));
  return <Modal title="编辑结构图" close={close} wide><div className="form-grid"><label className="form-field">图名<input value={spec.title} onChange={event => setSpec(value => ({ ...value, title: event.target.value }))} /></label><label className="form-field">类型<select value={spec.kind} onChange={event => setSpec(value => ({ ...value, kind: event.target.value as Diagram["kind"] }))}><option value="roadmap">阶段路线</option><option value="tree">技术树</option><option value="flow">产业链 / 流程</option></select></label></div>
    <h3>节点与文字</h3>{spec.nodes.map((node, index) => <div className="report-diagram-node-form" key={node.id}><label className="form-field">节点 {index + 1}<input value={node.label} onChange={event => updateNode(node.id, { label: event.target.value })} /></label><label className="form-field">说明<textarea rows={2} value={node.text} onChange={event => updateNode(node.id, { text: event.target.value })} /></label><button type="button" className="text-button" disabled={spec.nodes.length < 2} onClick={() => setSpec(value => ({ ...value, nodes: value.nodes.filter(item => item.id !== node.id), edges: value.edges.filter(edge => edge.source !== node.id && edge.target !== node.id) }))}>移除节点</button></div>)}
    <button type="button" className="btn secondary" onClick={() => setSpec(value => ({ ...value, nodes: [...value.nodes, { id: crypto.randomUUID(), label: "新节点", text: "" }] }))}>添加节点</button>
    <h3>连线</h3>{spec.edges.map((edge, index) => <div className="report-diagram-edge-form" key={index}>{(["source", "target"] as const).map(field => <label key={field}>{field === "source" ? "从" : "到"}<select value={edge[field]} onChange={event => setSpec(value => ({ ...value, edges: value.edges.map((item, i) => i === index ? { ...item, [field]: event.target.value } : item) }))}>{spec.nodes.map(node => <option key={node.id} value={node.id}>{node.label}</option>)}</select></label>)}<label>说明<input value={edge.label || ""} onChange={event => setSpec(value => ({ ...value, edges: value.edges.map((item, i) => i === index ? { ...item, label: event.target.value } : item) }))} /></label><button type="button" className="text-button" onClick={() => setSpec(value => ({ ...value, edges: value.edges.filter((_, i) => i !== index) }))}>移除</button></div>)}
    <div className="actions"><button type="button" className="btn secondary" disabled={spec.nodes.length < 2} onClick={() => setSpec(value => ({ ...value, edges: [...value.edges, { source: value.nodes[0].id, target: value.nodes[1].id }] }))}>添加连线</button><button type="button" className="btn primary" disabled={spec.nodes.some(node => !node.label.trim()) || spec.edges.some(edge => edge.source === edge.target)} onClick={() => apply(spec)}>应用到报告</button></div>
  </Modal>;
}
