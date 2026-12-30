"""Immutable, project-scoped sets shared by search, exploration, tasks and citations."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Text, cast, false, func, select

from app.config import get_settings
from app.data_service import _filtered_statement, embedding_index_condition as index_condition, search_patents, validate_scope
from app.errors import AppError
from app.models import (AnalysisResult, Dataset, DatasetVersion, Evidence, PatentApplication as Patent,
                        PatentEmbedding as Vector, PatentPublication, ResearchRun, ScopeVersion, SemanticMembership)
from app.resource_service import owned, record
from app.scope_members import scope_ids, selection_hash
from app.schemas import ClassificationCorrection
from patentcompass_core.retrieval import resolve_search
from patentcompass_core.semantics import BATCH_SIZE, DIMENSION_LABELS, REVIEW_LABELS


class ChartSource(BaseModel):
    tab: Literal["topic", "evolution", "subjects"]
    dimension: Literal["topic", "ipc", "methods", "elements", "scenarios", "applicants", "countries",
                       "provinces", "cities", "offices"]
    group: str
    year: str = Field("", pattern=r"^(\d{4})?$")


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    research_id: UUID | None = None
    version: UUID
    scope: UUID
    search_scope: Literal["dataset", "research", "selection"] | None = None
    parent: UUID | None = None
    analysis_id: UUID | None = None
    chart: ChartSource | None = None
    ids: list[UUID] | None = Field(None, min_length=1)
    label: str = Field("", max_length=300)
    q: str = Field("", max_length=500)
    ipc: str = Field("", max_length=80)
    ipc_exact: bool = True
    applicant: str = Field("", max_length=300)
    application_number: str = Field("", max_length=100)
    publication_number: str = Field("", max_length=100)
    start: int | None = Field(None, ge=1, le=9999)
    end: int | None = Field(None, ge=1, le=9999)
    mode: Literal["auto", "keywords", "semantic", "hybrid", "field"] = "auto"


class Action(BaseModel):
    selection_id: UUID
    research_id: UUID | None = None
    action: Literal["classify", "report", "correct"]
    corrections: list[ClassificationCorrection] = Field(default_factory=list, max_length=5200)
    expected_version: UUID | None = None
    section: str = Field("", max_length=160)
    after_id: str | None = Field(None, max_length=150)


def context(project, research):
    if research:
        return (research.dataset_version_ids or [None])[0], research.scope_version_id
    return project.dataset_version_id, project.scope_version_id


def default_dataset_version(session, owner_id):
    configured = get_settings().default_dataset_version_id
    if configured:
        return session.scalar(select(DatasetVersion.id).join(Dataset).where(
            DatasetVersion.id == str(configured), DatasetVersion.status == "ready", Dataset.owner_id == owner_id))
    return None


def search_version(session, project, current, search_scope, requested):
    if search_scope == "dataset":
        return str(requested) if requested else current or default_dataset_version(session, project.owner_id)
    return current


def frozen(session, project_id, identifier):
    row = session.get(Evidence, str(identifier))
    if not row or row.project_id != project_id or row.kind != "explore_set":
        raise AppError(404, "SET_NOT_FOUND", "无法访问该专利集合，请返回原研究核对范围")
    if "selection_sha256" in row.content and row.content["selection_sha256"] != selection_hash(row.content["ids"]):
        raise AppError(409, "SELECTION_CHANGED", "冻结清单已变化，请重新检索")
    return row.content


def require_current(selection, version, scope):
    if selection["version"] != version or selection["scope"] != scope:
        raise AppError(409, "SELECTION_CHANGED", "数据或研究范围已切换。仍可回看原集合，请在当前范围重新检索后执行。")


def selection_research_version(selection):
    return selection.get("research_version", selection["version"])


def require_selection_context(selection, version, scope):
    if selection_research_version(selection) != version or selection["scope"] != scope:
        raise AppError(409, "SELECTION_CHANGED", "数据或研究范围已切换。仍可回看原集合，请在当前范围重新检索后执行。")


def require_dataset_binding_scope(session, scope, version):
    fixed = session.get(ScopeVersion, scope).content.get("fixed_selection")
    if fixed and fixed["version"] != version:
        raise AppError(409, "CROSS_DATASET_ADOPTION_REQUIRED", "请先解除固定研究集合，或从检索结果中确认采用新数据库的研究范围")


def research_scope_statement(session, project_id, version, scope):
    row = session.get(ScopeVersion, scope)
    if not row or row.project_id != project_id:
        raise AppError(404, "SCOPE_NOT_FOUND", "原研究范围不可用")
    if not research_member_ids(session, project_id, version, scope):
        return select(Patent).where(false())
    return _filtered_statement([version], row.content)


def research_member_ids(session, project_id, version, scope):
    return scope_ids(session, project_id, scope, [version] if version else [], required=False)


def scope_record(session, row, version):
    members = research_member_ids(session, row.project_id, version, row.id)
    fixed = row.content.get("fixed_selection") or {}
    status = ("all" if fixed.get("full_dataset") else "selection") if members else "pending"
    return {**record(row), "confirmed": bool(members), "status": status,
            "application_count": len(members) or None, "number": fixed.get("number", 1) if members else 0}


def require_research_members(session, project_id, selection):
    if selection_research_version(selection) != selection["version"]:
        raise AppError(409, "OUTSIDE_RESEARCH_SCOPE", "所选集合来自其他数据库，请先更新研究范围")
    requested = set(selection["ids"])
    statement = research_scope_statement(session, project_id, selection["version"], selection["scope"])
    members = _filtered_statement([selection["version"]], {"application_ids": list(requested)}, statement=statement)
    count = session.scalar(select(func.count()).select_from(members.with_only_columns(Patent.id).subquery()))
    if count != len(requested):
        raise AppError(409, "OUTSIDE_RESEARCH_SCOPE", "所选集合含研究范围外的申请，请先更新研究范围")


def selection_search_scope(selection):
    return selection.get("search_scope") or ("selection" if selection.get("parent") else "research")


def analysis_for(session, project_id, identifier, version, scope):
    row = session.get(AnalysisResult, str(identifier))
    if not row or row.project_id != project_id or row.dataset_version_ids != [version] or row.scope_version_id != scope:
        raise AppError(404, "ANALYSIS_NOT_FOUND", "分类版本不属于当前研究范围")
    return row


def create_selection(session, project, research, body):
    current, scope = context(project, research)
    args = body.model_dump(mode="json")
    version = args["version"]
    parent = frozen(session, project.id, body.parent) if body.parent else None
    search_scope = body.search_scope or ("selection" if parent else "research")
    if (search_scope == "selection") != bool(parent):
        raise AppError(422, "INVALID_SEARCH_SCOPE", "在当前结果内检索需要指定原集合，其他检索范围不能指定原集合")
    if args["scope"] != scope or (search_scope == "research" and version != current):
        raise AppError(409, "SELECTION_CHANGED", "数据或研究范围已切换，请在当前范围重新检索")
    if parent:
        require_selection_context(parent, current, scope)
        require_current(parent, version, scope)
    if owned(session, DatasetVersion, version).status != "ready":
        raise AppError(409, "DATASET_NOT_READY", "请选择就绪的数据版本")
    filters = {k: args[k] for k in ("q", "mode", "applicant", "application_number", "publication_number",
                                    "start", "end", "ipc", "ipc_exact") if args[k] is not None}
    validate_scope({"start": body.start, "end": body.end})
    research_statement = research_scope_statement(session, project.id, current, scope)
    research_count = session.scalar(select(func.count()).select_from(research_statement.subquery())) or None
    if search_scope == "research" and not research_count:
        raise AppError(409, "SCOPE_REQUIRED", "研究范围待确定，请先从检索库选择专利")
    if parent:
        filters["application_ids"] = parent["ids"]
        base = _filtered_statement([version], {"application_ids": parent["ids"]})
        base_count = len(parent["ids"])
    elif search_scope == "dataset":
        base = _filtered_statement([version], {})
        base_count = session.scalar(select(func.count()).select_from(base.subquery()))
    else:
        base, base_count = research_statement, research_count
    if body.ids:
        filters["application_ids"] = list(dict.fromkeys(args["ids"]))
        if parent and not set(filters["application_ids"]).issubset(parent["ids"]):
            raise AppError(409, "OUTSIDE_SELECTION", "所选记录超出原集合")
    if body.analysis_id:
        analysis_for(session, project.id, body.analysis_id, version, scope)
    search = filters
    if body.mode == "field" and body.q:
        _, mode, fields = resolve_search({**filters, "mode": "auto"})
        if mode != "field":
            raise AppError(422, "FIELD_REQUIRED", "请输入申请号、公开号或 IPC，其他条件可在高级筛选中填写")
        search = {**fields, "mode": mode}
    if body.ids and body.mode in ("auto", "field") and not any((
        body.q, body.applicant, body.application_number, body.publication_number, body.ipc, body.start, body.end
    )):
        # Explicit selections need membership and ordering, not full patent documents.
        statement = _filtered_statement([version], {"application_ids": filters["application_ids"]},
                                        statement=base).with_only_columns(Patent.id)
        ids = list(session.scalars(statement.order_by(Patent.application_date.desc(), Patent.id)))
        result = {"mode": "field", "requested_mode": body.mode}
    else:
        result = search_patents(session, project, {**search, "scope_version_id": scope if search_scope == "research" else None,
                                                   "dataset_version_ids": [version]}, ids_only=True)
        ids = result["items"]
    if body.ids:
        chosen = set(ids)
        if chosen != set(filters["application_ids"]):
            raise AppError(409, "OUTSIDE_SELECTION", "所选记录不在当前检索范围内")
        if parent:
            ids = [v for v in parent["ids"] if v in chosen]
    meta = {k: result.get(k) for k in ("mode", "requested_mode", "fallback_reason")}
    if body.ids and parent:
        meta.update({k: parent[k] for k in ("mode", "requested_mode", "fallback_reason")})
    content = {**meta, "version": version, "scope": scope, "ids": ids, "parent": args["parent"],
               "scope_application_count": research_count, "search_scope": search_scope, "base_count": base_count,
               "selection_sha256": selection_hash(ids),
               "analysis_id": args["analysis_id"], "filters": {k: v for k, v in filters.items() if k != "application_ids"},
               "label": body.label or body.q[:200] or body.ipc or "筛选结果"}
    if version != current:
        content["research_version"] = current
    if research:
        content["research_id"] = research.id
    if body.chart:
        content["chart"] = args["chart"]
    existing = session.scalar(select(Evidence.id).where(
        Evidence.project_id == project.id, Evidence.kind == "explore_set", Evidence.content == content).limit(1))
    if existing:
        return {"id": existing, "count": len(ids)}
    entry = Evidence(project_id=project.id, kind="explore_set", content=content)
    session.add(entry)
    session.flush()
    return {"id": entry.id, "count": len(ids)}


def versions(session):
    default = default_dataset_version(session, get_settings().dev_owner_id)
    rows = session.execute(select(DatasetVersion.id, Dataset.name, DatasetVersion.source_metadata, func.count(Patent.id),
                                  func.count(Vector.id), func.min(Patent.application_date),
                                  func.max(Patent.application_date))
        .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
        .join(Patent, Patent.dataset_version_id == DatasetVersion.id)
        .outerjoin(Vector, (Vector.application_id == Patent.id) & index_condition())
        .where(Dataset.owner_id == get_settings().dev_owner_id, DatasetVersion.status == "ready")
        .group_by(DatasetVersion.id, Dataset.name).order_by(DatasetVersion.created_at, DatasetVersion.id))
    result = [dict(id=v, name=n, total=t, indexed=i, start=a, end=b, default=v == default,
                   source=meta.get("source"), license=meta.get("license")) for v,n,meta,t,i,a,b in rows]
    return sorted(result, key=lambda row: not row["default"])


def analysis_choices(session, project, research):
    version, scope = context(project, research)
    scope_row = session.get(ScopeVersion, scope) if scope else None
    if not version or not scope_row or scope_row.project_id != project.id:
        return {"choices": [], "scope_application_count": None}
    total = len(research_member_ids(session, project.id, version, scope)) or None
    rows = session.execute(select(
        AnalysisResult.id, AnalysisResult.created_at, func.jsonb_array_length(AnalysisResult.patent_ids),
        AnalysisResult.summary["semantic"], ResearchRun.payload["explore_set_id"].astext,
        AnalysisResult.revision_of_id, ResearchRun.kind, ResearchRun.payload["parent_run_id"].astext,
        func.jsonb_array_length(AnalysisResult.views["roadmap"]["data"]["items"]),
        func.jsonb_array_length(AnalysisResult.views["opportunities"]["data"]["items"]))
        .join(ResearchRun, ResearchRun.id == AnalysisResult.run_id)
        .where(AnalysisResult.project_id == project.id, AnalysisResult.scope_version_id == scope,
               AnalysisResult.dataset_version_ids == [version])
        .order_by(AnalysisResult.created_at.desc(), AnalysisResult.id)).all()
    # Only fold a base created by the same agent task, never a prior research result.
    parents = {key: parent for key, _, _, _, _, _, _, parent, _, _ in rows}
    adopted = research.analysis_id if research else project.current_analysis_id
    intermediate = {base for _, _, _, _, _, base, kind, parent, _, _ in rows
                    if kind == "agent_strategy" and parent and parents.get(base) == parent and base != adopted}
    choices = []
    number = len(rows) - len(intermediate)
    for key, dt, count, stats, selection, revision, kind, _, plans, directions in rows:
        stage = "strategy" if kind == "agent_strategy" else "correction" if revision else "semantic" if stats else "statistics"
        choices.append(dict(id=key, date=dt, count=count, semantic=stats, selection_id=selection if not revision else None,
                            plan_count=plans or 0, direction_count=directions or 0, stage=stage,
                            result_version=None if key in intermediate else number))
        if key not in intermediate:
            number -= 1
    return {"choices": choices, "scope_application_count": total}


def list_metadata(source):
    return source.with_only_columns(
        Patent.id, Patent.application_number.label("number"), Patent.title, Patent.application_date.label("date"),
        Patent.applicants, Patent.ipc_codes.label("ipc"), Patent.countries,
        Patent.raw_record["_geo"]["provinces"].label("provinces"),
        Patent.raw_record["_geo"]["cities"].label("cities"),
        Patent.raw_record["_geo"]["offices"].label("offices"),
        Patent.raw_record["演示主题"].astext.label("topic"))


def explore(session, project, research, identifier=None, analysis_id=None, search_scope="research", offset=0, limit=None,
            search_dataset_version_id=None):
    current, current_scope = context(project, research)
    saved = frozen(session, project.id, identifier) if identifier else {}
    version = saved["version"] if saved else search_version(session, project, current, search_scope, search_dataset_version_id)
    scope = saved["scope"] if saved else current_scope
    snapshot_version = selection_research_version(saved) if saved else current
    historical = bool(saved and (snapshot_version, scope) != (current, current_scope))
    if not version:
        return {"items": [], "version": None, "search_scope": search_scope, "total_count": 0,
                "base_count": 0, "dataset_count": 0, "research_count": None, "research_overlap_count": 0,
                "scope_application_count": None, "research_version": current, "cross_dataset": False}
    ready = owned(session, DatasetVersion, version)
    if ready.status != "ready":
        raise AppError(409, "DATASET_NOT_READY", "此数据版本不可用")
    scope_row = session.get(ScopeVersion, scope)
    if not scope_row or scope_row.project_id != project.id:
        raise AppError(404, "SCOPE_NOT_FOUND", "原研究范围不可用")
    dataset = _filtered_statement([version], {})
    dataset_count = session.scalar(select(func.count()).select_from(dataset.with_only_columns(Patent.id).subquery()))
    research_source = research_scope_statement(session, project.id, snapshot_version, scope)
    research_ids = research_source.with_only_columns(Patent.id)
    research_count = session.scalar(select(func.count()).select_from(research_ids.subquery()))
    if saved:
        search_scope = selection_search_scope(saved)
        saved_members = select(func.jsonb_array_elements_text(Evidence.content["ids"])).where(
            Evidence.id == str(identifier), Evidence.kind == "explore_set")
        members = dataset.where(cast(Patent.id, Text).in_(saved_members)).with_only_columns(Patent.id)
        total_count = session.scalar(select(func.count()).select_from(members.subquery()))
        if total_count != len(saved["ids"]):
            raise AppError(409, "INCOMPLETE_SELECTION", "原集合存在不可访问记录，不能使用其他版本代替")
        base_count = saved.get("base_count")
        if base_count is None:
            base_count = (len(frozen(session, project.id, saved["parent"])["ids"])
                          if saved.get("parent") else research_count)
        page_ids = saved["ids"][offset:offset + limit if limit is not None else None]
        source = _filtered_statement([version], {"application_ids": page_ids})
        research_overlap_count = session.scalar(select(func.count()).select_from(
            research_ids.where(Patent.id.in_(members)).subquery()))
    elif search_scope == "dataset":
        members = None
        source = dataset
        total_count = base_count = dataset_count
        research_overlap_count = research_count if version == snapshot_version else 0
    else:
        members = research_ids
        source = research_source
        total_count = base_count = research_count
        research_overlap_count = research_count
    # Fetch list metadata only. Narrative text is loaded on opening a record.
    statement = list_metadata(source)
    if saved:
        rank = {v: i for i, v in enumerate(page_ids)}
        items = [dict(r) for r in session.execute(statement).mappings()]
        items.sort(key=lambda x: rank[x["id"]])
    else:
        statement = statement.order_by(Patent.application_date.desc(), Patent.id).offset(offset).limit(limit)
        items = [dict(r) for r in session.execute(statement).mappings()]
    page_ids = [item["id"] for item in items]
    page_research_ids = set(session.scalars(research_ids.where(Patent.id.in_(page_ids))))
    for item in items:
        item["in_research"] = item["id"] in page_research_ids
    from app.patent_bibliography import add_publications
    add_publications(session, items)
    member_id = func.jsonb_array_elements_text(AnalysisResult.patent_ids).column_valued("member_id")
    intersection = select(func.count(func.distinct(member_id))).correlate(AnalysisResult)
    if members is not None:
        intersection = intersection.where(member_id.in_(members.with_only_columns(cast(Patent.id, Text))))
    histories = session.execute(select(AnalysisResult.id, AnalysisResult.created_at,
        func.jsonb_array_length(AnalysisResult.patent_ids), intersection.scalar_subquery(),
        AnalysisResult.summary["semantic"]["review_count"])
        .where(AnalysisResult.project_id == project.id, AnalysisResult.scope_version_id == scope,
               AnalysisResult.dataset_version_ids == [version], AnalysisResult.summary["semantic"].isnot(None))
        .order_by(AnalysisResult.created_at.desc()))
    choices = []
    for key, dt, member_count, count, review_count in histories:
        if count:
            exact = count == total_count == member_count
            choices.append({"id": key, "date": dt, "count": count, "same_set": exact,
                            "review_count": review_count if exact else None})
    active = analysis_id or saved.get("analysis_id")
    if not active and not saved and choices:
        exact = [choice["id"] for choice in choices if choice["same_set"]]
        current_id = research.analysis_id if research else project.current_analysis_id
        active = current_id if current_id in exact else next(iter(exact), None)
    taxonomy = {}
    classification_counts = None
    if active:
        row = analysis_for(session, project.id, active, version, scope)
        taxonomy = (row.views.get("technology", {}).get("data") or {}).get("taxonomy", {})
        coverage = select(SemanticMembership.status, func.count()).where(SemanticMembership.analysis_id == row.id)
        if members is not None:
            coverage = coverage.where(SemanticMembership.application_id.in_(members))
        counts = dict(session.execute(coverage.group_by(SemanticMembership.status)).all())
        classification_counts = {"classified": counts.get("classified", 0), "review": counts.get("review", 0),
                                 "unprocessed": total_count - counts.get("classified", 0) - counts.get("review", 0)}
        members = {m.application_id: m for m in session.scalars(select(SemanticMembership)
                   .where(SemanticMembership.analysis_id == row.id, SemanticMembership.application_id.in_(page_ids)))}
        for item in items:
            member = members.get(item["id"])
            if member:
                item.update(status=member.status, labels={k: member.assignment.get(k, []) for k in taxonomy})
    return {**{k:v for k,v in saved.items() if k != "ids"}, "items": items, "version": version, "scope": scope,
            "confirmed": bool(research_count), "historical": historical,
            "research_version": current, "cross_dataset": version != current,
            "analysis_id": active, "taxonomy": taxonomy, "choices": choices, "batch_size": BATCH_SIZE,
            "classification_counts": classification_counts,
            "matched_panel": ready.source_metadata.get("matched_panel"),
            "geography_note": ready.source_metadata.get("geography_note"),
            "search_scope": search_scope, "total_count": total_count, "base_count": base_count,
            "dataset_count": dataset_count, "research_count": research_count or None, "research_overlap_count": research_overlap_count,
            "scope_application_count": research_count or None}


def detail(session, project, research, patent_id, identifier, analysis_id, search_scope="research", search_dataset_version_id=None):
    saved = frozen(session, project.id, identifier) if identifier else None
    current, current_scope = context(project, research)
    version = saved["version"] if saved else search_version(session, project, current, search_scope, search_dataset_version_id)
    scope = saved["scope"] if saved else current_scope
    snapshot_version = selection_research_version(saved) if saved else current
    if not version or owned(session, DatasetVersion, version).status != "ready":
        raise AppError(404, "DATASET_UNAVAILABLE", "此数据版本不可用")
    research_statement = research_scope_statement(session, project.id, snapshot_version, scope)
    if saved:
        source = _filtered_statement([version], {"application_ids": saved["ids"]})
    elif search_scope == "dataset":
        source = _filtered_statement([version], {})
    else:
        source = research_statement
    row = session.scalar(source.where(Patent.id == str(patent_id)))
    if not row:
        raise AppError(404, "PATENT_NOT_FOUND", "申请不属于该集合")
    in_research = session.scalar(research_statement.with_only_columns(Patent.id).where(Patent.id == row.id)) is not None
    item = dict(session.execute(list_metadata(select(Patent).where(Patent.id == row.id))).mappings().one())
    item["in_research"] = in_research
    from app.patent_bibliography import add_publications
    add_publications(session, [item])
    assignment = {}
    active = analysis_id or (saved and saved.get("analysis_id"))
    if active:
        analysis = analysis_for(session, project.id, active, version, scope)
        member = session.scalar(select(SemanticMembership).where(
            SemanticMembership.analysis_id == analysis.id, SemanticMembership.application_id == row.id))
        if member:
            assignment = member.assignment
            taxonomy = (analysis.views.get("technology", {}).get("data") or {}).get("taxonomy", {})
            item.update(status=member.status, labels={k: assignment.get(k, []) for k in taxonomy})
    valid = select(Vector).join(Patent, Vector.application_id == Patent.id).where(index_condition())
    seed = session.scalar(valid.where(Patent.id == row.id))
    neighbors = []
    if seed:
        distance = Vector.embedding.cosine_distance(seed.embedding)
        # Evaluate the scoped ID list once instead of probing it for every vector in the index.
        members = source.with_only_columns(Patent.id).cte().prefix_with("MATERIALIZED")
        results = session.execute(valid.with_only_columns(Patent.id, Patent.application_number, Patent.title, distance.label("distance"))
            .where(Patent.id.in_(select(members.c.id)), Patent.id != row.id,
                   Vector.dimension == seed.dimension).order_by(distance, Patent.application_number).limit(5))
        neighbors = [{"id": key, "number": number, "title": title, "score": 1 - value}
                     for key, number, title, value in results]
    publications = session.scalars(select(PatentPublication.publication_number).where(
        PatentPublication.application_id == row.id).order_by(PatentPublication.publication_date))
    reasons = []
    for reason in assignment.get("review_reasons", []):
        parts = reason.split(":")
        reasons.append(" · ".join(filter(None, (DIMENSION_LABELS.get(parts[0]), REVIEW_LABELS.get(parts[-1], "需要复核")))))
    return {"abstract": row.abstract, "sheet": row.source_sheet, "row": row.source_row, "reasons": reasons,
            "publications": list(publications), "assignment": assignment, "indexed": seed is not None,
            "similar": neighbors, "geography": row.raw_record.get("_geo"), "in_research": in_research, "item": item}


def execute(session, project, research, body):
    from app.jobs import create_run
    from app.models import Report, ReportVersion

    selected = frozen(session, project.id, body.selection_id)
    require_current(selected, *context(project, research))
    if not selected["ids"]:
        raise AppError(422, "EMPTY_SELECTION", "所选集合没有申请")
    scope_ids(session, project.id, selected["scope"], [selected["version"]])
    require_research_members(session, project.id, selected)
    payload = {"explore_set_id": str(body.selection_id)}
    if research:
        payload["research_id"] = research.id
    if body.action == "correct":
        kind = "revise_analysis"
        targets = {(str(c.application_id), c.dimension) for c in body.corrections}
        if not selected.get("analysis_id") or not targets or len(targets) != len(body.corrections):
            raise AppError(422, "INVALID_CORRECTION", "请从原分类选择待复核记录")
        base = analysis_for(session, project.id, selected["analysis_id"], selected["version"], selected["scope"])
        allowed = set(base.patent_ids).intersection(selected["ids"])
        if any(key not in allowed for key, _ in targets):
            raise AppError(422, "INVALID_CORRECTION", "纠正记录必须属于所选集合及原分类版本")
        payload.update(base_analysis_id=base.id, expected_current_analysis_id=base.id,
                       corrections=[c.model_dump(mode="json") for c in body.corrections])
    elif body.action == "classify":
        if not get_settings().llm_enabled:
            raise AppError(503, "MODEL_NOT_CONFIGURED", "语义分类需要配置对话模型")
        kind = "analyze"
        payload["semantic_mode"] = "full"
    else:
        report = session.scalar(select(Report).where(Report.project_id == project.id).with_for_update())
        current = research.current_revision_id if research else report.current_version_id if report else None
        if current != (str(body.expected_version) if body.expected_version else None):
            raise AppError(409, "REPORT_VERSION_CONFLICT", "报告已更新，请核对新版后重新加入")
        section = body.section or "专题证据"
        line = f"{section}｜{selected['label']} · {len(selected['ids'])} 件申请（数据版本 {selected['version'][:8]}）"
        payload.update(selection_text=line, expected_current_version_id=current)
        if current:
            base = session.get(ReportVersion, current)
            if base.dataset_version_ids != [selected["version"]] or base.scope_version_id != selected["scope"]:
                raise AppError(409, "REPORT_CONTEXT_CHANGED", "报告和选组的版本或范围不同，请另建研究后再加入")
            kind = "revise_report"
            blocks = base.content.get("blocks", [])
            after = body.after_id or (blocks[-1]["id"] if blocks else None)
            if after and not any(b["id"] == after for b in blocks):
                raise AppError(409, "BLOCK_NOT_FOUND", "所选章节已变化，请重新选择")
            payload.update(base_version_id=current, report_id=base.report_id, instruction="加入专题证据",
                           operations=[{"op": "insert_block", "after_id": after,
                                        "block": {"type": "paragraph", "text": line}}])
        else:
            kind = "generate_report"
            payload.update(report_mode="statistical", semantic_mode="off")
    run = create_run(session, kind, project, payload)
    if run.dataset_version_ids != [selected["version"]] or run.scope_version_id != selected["scope"]:
        raise AppError(409, "MISMATCHED_CONTEXT", "研究上下文已更改，请刷新")
    if kind == "generate_report":
        run.payload = {k:v for k,v in run.payload.items() if k != "analysis_id"}
    return {"run_id": run.id, "status": run.status}


def task_filters(session, ctx):
    scope_ids(session, ctx.project_id, ctx.scope_version_id, ctx.dataset_version_ids)
    filters = {"scope_version_id": ctx.scope_version_id, "dataset_version_ids": ctx.dataset_version_ids}
    if identifier := ctx.payload.get("explore_set_id"):
        group = frozen(session, ctx.project_id, identifier)
        require_current(group, ctx.dataset_version_ids[0], ctx.scope_version_id)
        require_research_members(session, ctx.project_id, group)
        filters["application_ids"] = group["ids"]
    return filters


def message_selection(session, project, identifier):
    group = frozen(session, project.id, identifier)
    fields = [Patent.id, Patent.application_number, Patent.title]
    if len(group["ids"]) <= 30:
        fields.append(Patent.abstract)
    statement = _filtered_statement([group["version"]], {"application_ids": group["ids"]}).with_only_columns(*fields)
    rows = {p.id: p for p in session.execute(statement)}
    if not rows or len(rows) != len(group["ids"]):
        raise AppError(409, "INCOMPLETE_SELECTION", "所选证据为空或无法完整访问")
    return [{"selection_id": str(identifier), "application_id": p.id, "application_number": p.application_number,
             "title": p.title, "dataset_version_id": group["version"], "scope_version_id": group["scope"],
             **({"abstract": p.abstract[:1800]} if len(rows) <= 30 else {})} for p in (rows[key] for key in group["ids"])]
