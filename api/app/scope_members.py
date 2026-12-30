"""Resolve confirmed application sets independently of the searchable database."""

import hashlib
from uuid import UUID

from sqlalchemy import func, select

from app.errors import AppError
from app.models import Dataset, DatasetVersion, Evidence, PatentApplication, Project, ScopeVersion, SemanticMembership


def selection_hash(ids):
    return hashlib.sha256("\n".join(sorted(str(value) for value in ids)).encode()).hexdigest()


def _confirmed_ids(session, project_id, scope_id, dataset_ids):
    from app.data_service import _count_matches, _filtered_statement

    scope = session.get(ScopeVersion, scope_id) if scope_id else None
    if not scope or scope.project_id != project_id or not scope.confirmed or len(dataset_ids) != 1:
        return
    fixed = scope.content.get("fixed_selection")
    if not isinstance(fixed, dict) or fixed.get("version") != dataset_ids[0]:
        return
    try:
        identifier = str(UUID(str(fixed.get("id"))))
    except ValueError:
        return
    row = session.execute(select(Evidence.content["ids"], Evidence.content["version"].astext).where(
        Evidence.id == identifier, Evidence.project_id == project_id, Evidence.kind == "explore_set")).first()
    if not row or row[1] != dataset_ids[0]:
        return
    ids = row[0]
    if (not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids)
            or len(ids) != fixed.get("count") or len(set(ids)) != len(ids)):
        return
    if "selection_sha256" in fixed and fixed["selection_sha256"] != selection_hash(ids):
        return
    total = session.scalar(select(func.count(PatentApplication.id)).join(
        DatasetVersion, DatasetVersion.id == PatentApplication.dataset_version_id).join(Dataset).where(
        DatasetVersion.id == dataset_ids[0], DatasetVersion.status == "ready",
        Dataset.owner_id == select(Project.owner_id).where(Project.id == project_id).scalar_subquery()))
    # Even a legacy fixed selection cannot silently become a full-database analysis.
    if len(ids) > total or (len(ids) == total) != (fixed.get("full_dataset") is True):
        return
    # Replay legacy filters as well: adopting all of the old IDs could expand the effective scope.
    if _count_matches(session, _filtered_statement(dataset_ids, scope.content)) == len(ids):
        return set(ids)


def scope_ids(session, project_id, scope_id, dataset_ids, *, required=True):
    ids = _confirmed_ids(session, project_id, scope_id, dataset_ids)
    if not ids and required:
        raise AppError(409, "SCOPE_REQUIRED", "研究范围待确定或固定清单已失效，请重新检索并确认纳入的专利")
    return ids or set()


def require_analysis_scope(session, project_id, scope_id, dataset_ids, analysis, *, selection_id=None):
    """Validate overall results, or an explicitly requested subset, before reuse or publication."""
    expected = scope_ids(session, project_id, scope_id, dataset_ids)
    total = len(expected)
    if selection_id:
        from app.exploration import frozen, require_current
        group = frozen(session, project_id, selection_id)
        require_current(group, dataset_ids[0], scope_id)
        selected = set(group["ids"])
        if not selected or len(selected) != len(group["ids"]) or not selected <= expected:
            raise AppError(409, "OUTSIDE_RESEARCH_SCOPE", "专题选集必须属于当前已确认的研究范围")
        expected = selected
    if (not analysis or analysis.project_id != project_id or analysis.scope_version_id != scope_id
            or (analysis.summary.get("subset_id") and analysis.summary["subset_id"] != selection_id)
            or analysis.dataset_version_ids != dataset_ids or len(analysis.patent_ids) != len(expected)
            or set(analysis.patent_ids) != expected or analysis.summary.get("application_count") != len(expected)):
        raise AppError(409, "ANALYSIS_SNAPSHOT_MISMATCH", "分析与已确认的申请清单不一致，请按当前研究范围重新分析")
    views = analysis.views or {}
    technology = views.get("technology", {}).get("data") or {}
    marker = technology.get("_normalized_memberships")
    if marker is not None:
        members = session.scalars(select(SemanticMembership.application_id).where(
            SemanticMembership.analysis_id == analysis.id))
        if len(marker) != len(expected) or set(marker) != expected or set(members) != expected:
            raise AppError(409, "ANALYSIS_MEMBERSHIP_INCOMPLETE", "分类归属与已确认的申请清单不一致")
    elif technology.get("classification") == "semantic":
        members = [row["application_id"] for row in technology.get("memberships", [])]
        if len(members) != len(expected) or set(members) != expected:
            raise AppError(409, "ANALYSIS_MEMBERSHIP_INCOMPLETE", "分类归属与已确认的申请清单不一致")
    for name in ("opportunities", "roadmap"):
        data = views.get(name, {}).get("data") or {}
        for item in data.get("items", []):
            cited = set(item.get("supporting_application_ids", []))
            cited.update(row["application_id"] for row in item.get("counterexample_search", {}).get("results", []))
            if not cited <= expected:
                raise AppError(409, "ANALYSIS_SNAPSHOT_MISMATCH", "技术方向或路线含研究清单外的申请")
    return total
