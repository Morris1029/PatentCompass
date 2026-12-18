export type DocumentNode = { type: string; attrs?: Record<string, any>; text?: string; content?: DocumentNode[]; marks?: Record<string, any>[] };

export function sourceGroups(entries: Record<string, any>[]) {
  const groups = new Map<string, Record<string, any>[]>();
  for (const item of entries) {
    const identity = item.kind === "material" ? item.source_metadata?.url || item.sha256 || item.material_id
      : item.evidence?.content?.application_number || item.evidence?.application_id;
    const key = `${item.kind}:${identity || item.source_id}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(item);
  }
  return [...groups.values()];
}

export const reportNodeTypes = ["reportTitle", "heading", "paragraph", "bulletList", "orderedList", "listItem", "blockquote", "table", "tableRow", "tableCell", "tableHeader", "reportChart", "reportDiagram", "reportImage", "horizontalRule", "codeBlock"];

export function documentText(node: DocumentNode): string {
  if (node.type === "text") return node.text || "";
  if (node.type === "hardBreak") return "\n";
  if (node.type === "citation") return node.attrs?.label || "[来源]";
  return (node.content || []).map(documentText).join(["doc", "table", "tableRow", "tableCell", "listItem", "bulletList", "orderedList", "blockquote"].includes(node.type) ? "\n" : "");
}

export function reportOutline(document: DocumentNode) {
  const counters = [0, 0, 0, 0, 0, 0];
  return (document.content || []).filter(node => node.type === "heading").map(node => {
    const level = Math.min(6, Math.max(1, node.attrs?.level || 1));
    counters[level - 1]++; counters.fill(0, level);
    return { id: String(node.attrs?.id || ""), title: documentText(node), level, number: counters.slice(0, level).join(".") };
  });
}

export function stableDocumentIds(document: DocumentNode, createId: () => string): DocumentNode {
  const used = new Set<string>();
  const visit = (node: DocumentNode): DocumentNode => {
    const next = { ...node, ...(node.attrs ? { attrs: { ...node.attrs } } : {}) };
    if (reportNodeTypes.includes(node.type)) {
      let id = next.attrs?.id;
      if (typeof id !== "string" || !id || used.has(id)) id = createId();
      used.add(id); next.attrs = { ...next.attrs, id };
    }
    if (node.content) next.content = node.content.map(visit);
    return next;
  };
  return visit(document);
}

export function reportDraftKey(projectId: string, researchId: string, versionId: string) {
  return `${projectId}:report:${researchId}:${versionId}`;
}
