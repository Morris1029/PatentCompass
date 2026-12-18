export type PatentReference = {
  application_id: string;
  source_kind: "project" | "research" | "analysis" | "message";
  source_id: string;
  direction_id?: string | null;
};

export type DraftPatent = PatentReference & {
  application_number: string;
  dataset_version_id: string;
  scope_version_id?: string;
  dataset_name: string;
  title: string;
};

export function historicalEvidence(reference: { dataset_version_id?: string; scope_version_id?: string },
  datasetId?: string, scopeId?: string) {
  return (!!reference.dataset_version_id && reference.dataset_version_id !== datasetId) ||
    (!!scopeId && !!reference.scope_version_id && reference.scope_version_id !== scopeId);
}

export function patentReferenceBody({ application_id, source_kind, source_id, direction_id }: PatentReference): PatentReference {
  return { application_id, source_kind, source_id, ...(direction_id ? { direction_id } : {}) };
}

export function patentEvidencePath(projectId: string, reference: PatentReference) {
  const query = new URLSearchParams({ source_kind: reference.source_kind, source_id: reference.source_id });
  if (reference.direction_id) query.set("direction_id", reference.direction_id);
  return `/api/projects/${projectId}/patents/${reference.application_id}/evidence?${query}`;
}
