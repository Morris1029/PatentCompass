"use client";
import { patentCitation } from "@/lib/patent-citation";
import { useState } from "react";
import { useApi, type Json } from "@/lib/api";
import { historicalEvidence, patentEvidencePath, patentReferenceBody, type DraftPatent, type PatentReference } from "@/lib/patent-evidence";
import { DataTable, ErrorNotice, Modal, Readable } from "./shared";

export default function PatentEvidenceDialog({ projectId, currentDatasetId, currentScopeId, reference, close, add }: {
  projectId: string; currentDatasetId?: string; currentScopeId?: string; reference: PatentReference;
  close: () => void; add: (item: DraftPatent) => void | Promise<void>;
}) {
  const { data, error } = useApi<Json>(patentEvidencePath(projectId, reference));
  const [actionError, setActionError] = useState<unknown>();
  const addReference = async () => {
    if (!data) return;
    const { application_number, dataset_version_id, scope_version_id, dataset_name, title } = data;
    try {
      await add({ ...patentReferenceBody(reference), application_number, dataset_version_id, scope_version_id, dataset_name, title });
    } catch (e) { setActionError(e); }
  };
  const historical = data && historicalEvidence(data, currentDatasetId, currentScopeId);
  return <Modal title="专利详情" close={close}>
    <div className="patent-detail">
    <ErrorNotice error={error || actionError} />
    {!data && !error && <p role="status">正在读取专利原文…</p>}
    {data && <>
      {historical && <p className="notice">这条证据来自历史研究口径。引用时保留其原始数据版本和来源。</p>}
      <h3>{data.title}</h3>
      <DataTable headings={["字段", "记录"]} rows={[
        ["申请号", data.application_number], ["申请日", data.application_date],
        ["申请人", data.applicants?.join("；")], ["IPC", data.ipc_codes?.join("；")],
        ["公开号", data.publications?.map((item: Json) => item.publication_number).join("；") || "—"],
        ["数据版本", <span key="version">{data.dataset_name} · {data.dataset_created_at?.slice(0, 10)}<br />
          <span className="patent-version-id">{data.dataset_version_id}</span></span>],
        ["来源", data.sources?.length ? data.sources.map((item: Json, index: number) =>
          <div key={index}>{[item.file_name, item.sheet, item.row ? `第 ${item.row} 行` : null].filter(Boolean).join(" · ")}</div>) : "—"],
      ]} />
      {data.quote && <blockquote className="message-reference"><span className="label">引用片段</span><p>{data.quote}</p></blockquote>}
      <h3>原始摘要</h3><p className="whitespace">{data.abstract || "当前记录缺少摘要"}</p>
      <details className="compact-details"><summary>引文、原始字段与来源</summary><p className="patent-citation">{patentCitation(data,1)}</p><Readable value={data.raw_record} /></details>
      <div className="actions"><button type="button" className="btn primary" onClick={addReference}>带入对话草稿</button></div>
    </>}
    </div>
  </Modal>;
}
