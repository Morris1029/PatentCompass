"""CNIPA spreadsheet ingestion, reproducible retrieval and statistical analysis."""

import hashlib
from datetime import date

from sqlalchemy import Text, cast, exists, func, or_, select, text

from app.config import get_settings
from app.db import session_scope
from app.errors import AppError
from app.files import resolve_file
from app.model_provider import embed
from app.models import (AnalysisResult, Chart, DatasetVersion, Evidence, PatentApplication,
                        PatentEmbedding, PatentPublication, Project, ResearchRun, ScopeVersion, StoredFile, new_id)


from patentcompass_core.parsing import HEADERS, REQUIRED, _date, _priorities, _text, parse_workbook, split_values
from patentcompass_core.charts import build_chart_options
from patentcompass_core.statistics import COUNTING_METHOD, compute_statistics, geography_view
from patentcompass_core.retrieval import (KEYWORD_EXPANSIONS, keyword_groups as _keyword_groups,
                                        fallback_query, keyword_score, reciprocal_rank_fusion, resolve_search,
                                        text_hash as _text_hash)


def validate_scope(content, *, inherited=None):
    if "fixed_selection" in content:
        fixed = content.pop("fixed_selection")
        if fixed is not None:
            if fixed != (inherited or {}).get("fixed_selection"):
                raise AppError(422, "INVALID_SCOPE_FIELD", "请在对话中选择并确认研究集合")
            content["fixed_selection"] = fixed
    allowed = {"fixed_selection", "industry", "goal", "need", "focus", "start", "end", "type", "patent_type", "q", "applicant", "ipc",
               "application_start", "application_end", "source_region", "coverage"}
    if set(content) - allowed:
        raise AppError(422, "INVALID_SCOPE_FIELD", "研究范围含不支持的字段", sorted(set(content) - allowed))
    if content.get("type") or content.get("patent_type"):
        raise AppError(422, "PATENT_TYPE_UNAVAILABLE", "当前数据未提供可核验的专利类型字段，暂时不能按发明或实用新型筛选")
    for key in ("q", "applicant", "ipc"):
        value = content.get(key)
        if value is not None and (not isinstance(value, str) or len(value) > 1000):
            raise AppError(422, "INVALID_SCOPE_FILTER", "检索条件必须是长度不超过 1000 的文本", {"field": key})
    for key in ("start", "end"):
        value = content.get(key)
        if value not in (None, ""):
            try:
                content[key] = int(value)
            except (TypeError, ValueError):
                raise AppError(422, "INVALID_YEAR", "年份必须为整数")
            if not 1800 <= content[key] <= 2200:
                raise AppError(422, "INVALID_YEAR", "年份超出支持范围")
    if content.get("start") and content.get("end") and content["start"] > content["end"]:
        raise AppError(422, "INVALID_DATE_RANGE", "开始年份不能晚于结束年份")
    for key in ("application_start", "application_end"):
        if content.get(key):
            try:
                content[key] = date.fromisoformat(str(content[key])).isoformat()
            except ValueError:
                raise AppError(422, "INVALID_DATE", "日期需要使用 YYYY-MM-DD")
    if content.get("application_start") and content.get("application_end") and content["application_start"] > content["application_end"]:
        raise AppError(422, "INVALID_DATE_RANGE", "申请开始日期不能晚于结束日期")
    return content


def import_dataset(ctx) -> dict:
    version_id = ctx.payload["dataset_version_id"]

    def parse():
        with session_scope() as session:
            version = session.get(DatasetVersion, version_id)
            source = session.get(StoredFile, version.source_file_id)
            path = resolve_file(source.key)
            if hashlib.sha256(path.read_bytes()).hexdigest() != source.sha256:
                raise AppError(409, "SOURCE_FILE_CHANGED", "原始文件校验失败")
        return parse_workbook(path)

    parsed = ctx.step("parse_workbook", parse)
    ctx.check_cancelled()

    def save():
        with session_scope() as session:
            version = session.scalar(select(DatasetVersion).where(DatasetVersion.id == version_id).with_for_update())
            if version.status == "ready":
                return {"dataset_version_id": version_id, **version.quality}
            version.quality = parsed["quality"]
            version.status = parsed["quality"]["status"]
            if version.status == "ready":
                for parsed_row in parsed["applications"]:
                    ctx.check_cancelled()
                    row = dict(parsed_row)
                    publications = row.pop("publications")
                    row["application_date"] = _date(row["application_date"])
                    application = PatentApplication(id=new_id(), dataset_version_id=version_id, **row)
                    session.add(application)
                    session.flush()
                    for publication in publications:
                        session.add(PatentPublication(application_id=application.id, dataset_version_id=version_id,
                                                      **{**publication, "publication_date": _date(publication["publication_date"])}))
            ctx.guard(session)
            return {"dataset_version_id": version_id, **version.quality}

    result = ctx.step("save_dataset", save)
    if result["status"] != "ready":
        raise AppError(422, "DATASET_QUALITY_FAILED", "导入数据包含异常，请查看质量说明", result)
    ctx.emit("dataset.ready", {"dataset_version_id": version_id, "application_count": result["application_count"]})
    if get_settings().embedding_enabled:
        with session_scope() as session:
            ctx.guard(session)
            schedule_embedding_index(session, session.get(Project, ctx.project_id) if ctx.project_id else None, [version_id])
    return result


def _filtered_statement(dataset_ids: list[str], filters: dict):
    statement = select(PatentApplication).where(PatentApplication.dataset_version_id.in_(dataset_ids))
    if fixed := filters.get("fixed_selection"):
        if dataset_ids != [fixed["version"]]:
            raise AppError(409, "SELECTION_CHANGED", "当前集合属于其他数据版本，请在范围与目标中解除固定后重新检索")
        members = select(func.jsonb_array_elements_text(Evidence.content["ids"])).where(
            Evidence.id == fixed["id"], Evidence.kind == "explore_set")
        statement = statement.where(cast(PatentApplication.id, Text).in_(members))
    if "application_ids" in filters:
        statement = statement.where(PatentApplication.id.in_(filters["application_ids"]))
    if filters.get("start"):
        statement = statement.where(PatentApplication.application_date >= date(int(filters["start"]), 1, 1))
    if filters.get("end"):
        statement = statement.where(PatentApplication.application_date <= date(int(filters["end"]), 12, 31))
    if filters.get("application_start"):
        statement = statement.where(PatentApplication.application_date >= _date(filters["application_start"]))
    if filters.get("application_end"):
        statement = statement.where(PatentApplication.application_date <= _date(filters["application_end"]))
    for name, column in (("applicant", PatentApplication.applicants), ("ipc", PatentApplication.ipc_codes)):
        if filters.get(name):
            if name == "ipc" and filters.get("ipc_exact"):
                code = "".join(filters[name].upper().split())
                statement = statement.where(column.contains([code]))
            else:
                statement = statement.where(cast(column, Text).ilike(f"%{filters[name]}%"))
    if filters.get("application_number"):
        statement = statement.where(PatentApplication.application_number.ilike(f"%{filters['application_number']}%"))
    if filters.get("publication_number"):
        statement = statement.where(exists(select(PatentPublication.id).where(
            PatentPublication.application_id == PatentApplication.id,
            PatentPublication.publication_number.ilike(f"%{filters['publication_number']}%"))))
    if filters.get("q"):
        for variants in _keyword_groups(filters["q"]):
            statement = statement.where(or_(*[or_(PatentApplication.title.ilike(f"%{term}%"),
                                                   PatentApplication.abstract.ilike(f"%{term}%")) for term in variants]))
    return statement


def search_patents(session, project: Project, filters: dict | None = None) -> dict:
    filters = dict(filters or {})
    if filters.get("mode") == "auto":
        _, mode, active = resolve_search(filters)
        try:
            result = search_patents(session, project, {**active, "mode": mode})
            return {**result, "requested_mode": "auto"}
        except AppError as error:
            if mode != "hybrid" or error.code not in {"MODEL_NOT_CONFIGURED", "EMBEDDING_INDEX_NOT_READY",
                                                      "EMBEDDING_DIMENSION_MISMATCH", "MODEL_REQUEST_FAILED"}:
                raise
            result = search_patents(session, project, {**active, "mode": "keywords", "q": fallback_query(active.get("q", ""))})
            dataset_ids = active.get("dataset_version_ids", [project.dataset_version_id] if project.dataset_version_id else [])
            index_id = (schedule_embedding_index(session, project, dataset_ids)
                        if get_settings().embedding_enabled and error.code == "EMBEDDING_INDEX_NOT_READY" else None)
            return {**result, "requested_mode": "auto", "fallback_reason": error.code, "index_run_id": index_id}
    scope_id = filters.pop("scope_version_id", project.scope_version_id)
    scope = session.get(ScopeVersion, scope_id) if scope_id else None
    dataset_ids = filters.pop("dataset_version_ids", [project.dataset_version_id] if project.dataset_version_id else [])
    if scope and scope.project_id != project.id:
        raise AppError(409, "SCOPE_PROJECT_MISMATCH", "范围不属于该项目")
    mode = filters.pop("mode", "keywords" if filters.get("q") else "field")
    if mode not in {"field", "keywords", "semantic", "hybrid"}:
        raise AppError(422, "INVALID_SEARCH_MODE", "无效检索模式")
    scope_filters = dict(scope.content) if scope else {}
    statement = _filtered_statement(dataset_ids, scope_filters)
    total = session.scalar(select(func.count()).select_from(statement.subquery()))
    # Explicit query filters add to the frozen project scope; they never replace it.
    query = filters.get("q", "")
    active_filters = dict(filters)
    if mode in {"semantic", "hybrid"}:
        active_filters.pop("q", None)
    matching = _filtered_statement(dataset_ids, active_filters)
    statement = statement.where(PatentApplication.id.in_(matching.with_only_columns(PatentApplication.id)))
    scores = {}
    if mode in {"semantic", "hybrid"}:
        if not get_settings().embedding_enabled:
            raise AppError(503, "MODEL_NOT_CONFIGURED", "尚未配置向量模型")
        if not query.strip():
            raise AppError(422, "SEMANTIC_QUERY_REQUIRED", "语义检索需要输入检索内容")
        candidates = list(session.scalars(statement))
        model = get_settings().embedding_model
        hashes = {p.id: _text_hash(p) for p in candidates}
        # Ranking stays in pgvector. Only transfer metadata for hash and dimension checks.
        indexed = {row.application_id: row for row in session.execute(select(
            PatentEmbedding.id, PatentEmbedding.application_id, PatentEmbedding.text_sha256, PatentEmbedding.dimension).where(
            PatentEmbedding.application_id.in_(hashes), PatentEmbedding.model == model,
            PatentEmbedding.dimension == func.vector_dims(PatentEmbedding.embedding),
            func.vector_norm(PatentEmbedding.embedding) > 0))
            if row.text_sha256 == hashes[row.application_id]}
        if len(indexed) != len(hashes):
            raise AppError(409, "EMBEDDING_INDEX_NOT_READY", "当前数据版本的语义索引尚未就绪，请先创建索引任务")
        vector = embed([query])[0]
        if any(e.dimension != len(vector) for e in indexed.values()):
            raise AppError(409, "EMBEDDING_DIMENSION_MISMATCH", "模型维度已变化，请使用新的模型标识重建索引")
        distance = PatentEmbedding.embedding.cosine_distance(vector)
        candidate_limit = max(1, min(int(filters.get("candidate_limit", 500)), 500))
        result = session.execute(select(PatentEmbedding.application_id, distance.label("distance")).where(
            PatentEmbedding.id.in_([row.id for row in indexed.values()])).order_by(distance,
            PatentEmbedding.application_id).limit(candidate_limit)).all()
        by_id = {p.id: p for p in candidates}
        items = [by_id[row.application_id] for row in result]
        scores = {row.application_id: 1 - float(row.distance) for row in result}
        if mode == "hybrid":
            keyword_statement = _filtered_statement(dataset_ids, {**active_filters, "q": query})
            keyword_ids = set(session.scalars(keyword_statement.with_only_columns(PatentApplication.id)))
            keyword_items = sorted((p for p in candidates if p.id in keyword_ids), key=lambda p: (-keyword_score(p, query), p.id))
            ordered, scores = reciprocal_rank_fusion([[p.id for p in items], [p.id for p in keyword_items]], candidate_limit)
            items = [by_id[patent_id] for patent_id in ordered]
    else:
        items = list(session.scalars(statement.order_by(PatentApplication.application_date.desc(), PatentApplication.id)))
    return {"items": items, "scores": scores, "mode": mode, "requested_mode": mode,
            "fallback_reason": None, "candidate_count": len(items), "scope_application_count": total}


def schedule_embedding_index(session, project, dataset_ids):
    settings = get_settings()
    dataset_ids = sorted(str(value) for value in dataset_ids)
    if not settings.embedding_enabled or not dataset_ids:
        return None
    key = "embedding-index:" + settings.dev_owner_id + ":" + settings.embedding_model + ":" + ":".join(dataset_ids)
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})
    existing = session.scalar(select(ResearchRun).where(ResearchRun.kind == "index",
        ResearchRun.owner_id == settings.dev_owner_id, ResearchRun.dataset_version_ids == dataset_ids,
        ResearchRun.payload["index_model"].astext == settings.embedding_model,
        ResearchRun.status.in_(["queued", "running", "waiting_input"])).order_by(ResearchRun.created_at.desc()))
    if existing:
        return existing.id
    from app.jobs import create_run
    run = create_run(session, "index", project, {"index_model": settings.embedding_model, "automatic": True})
    run.dataset_version_ids = dataset_ids
    return run.id


def build_embeddings(ctx) -> dict:
    settings = get_settings()
    if not settings.embedding_enabled:
        raise AppError(503, "MODEL_NOT_CONFIGURED", "尚未配置向量模型")
    if ctx.payload.get("index_model", settings.embedding_model) != settings.embedding_model:
        raise AppError(409, "EMBEDDING_MODEL_CHANGED", "索引任务的模型配置已变化，请使用当前模型重新建立索引")
    with session_scope() as session:
        patents = list(session.scalars(select(PatentApplication).where(
            PatentApplication.dataset_version_id.in_(ctx.dataset_version_ids)).order_by(PatentApplication.id)))
    model = settings.embedding_model
    batch_size = settings.embedding_batch_size
    # Checkpoints must not be reused for different model or batch boundaries.
    model_key = hashlib.sha256(model.encode()).hexdigest()[:12]
    for offset in range(0, len(patents), batch_size):
        batch = patents[offset:offset + batch_size]

        def persist():
            with session_scope() as session:
                pending = [p for p in batch if not session.scalar(select(PatentEmbedding.id).where(
                    PatentEmbedding.application_id == p.id, PatentEmbedding.model == model, PatentEmbedding.text_sha256 == _text_hash(p)))]
            vectors = embed([f"{p.title}\n{p.abstract}" for p in pending])
            with session_scope() as session:
                for patent, vector in zip(pending, vectors):
                    session.add(PatentEmbedding(application_id=patent.id, model=model, dimension=len(vector),
                                                text_sha256=_text_hash(patent), embedding=vector))
                ctx.guard(session)
            return {"count": len(batch), "model": model}

        ctx.check_cancelled()
        ctx.step(f"embedding_batch_{model_key}_{batch_size}_{offset}", persist)
    return {"indexed_count": len(patents), "model": model, "dataset_version_ids": ctx.dataset_version_ids}


def _chart_option(title: str, rows: list[dict], kind: str) -> dict:
    return build_chart_options({"title": title, "rows": rows, "kind": kind})


def _update_analysis_context(session, ctx, analysis, expected_analysis_id=None):
    research_id = ctx.payload.get("research_id")
    if research_id:
        from app import research_service
        from app.models import Report, ResearchVersion
        research = session.scalar(select(ResearchVersion).join(Report, ResearchVersion.report_id == Report.id).where(
            ResearchVersion.id == research_id, Report.project_id == ctx.project_id).with_for_update(of=ResearchVersion))
        if not research:
            raise AppError(404, "RESEARCH_NOT_FOUND", "研究版本不存在")
        current = research_service.context_for(session, research)
        if expected_analysis_id is not None and current.get("analysis_id") != expected_analysis_id:
            raise AppError(409, "ANALYSIS_VERSION_CONFLICT", "当前分析已变化，分类纠正未覆盖最新分析",
                           {"current_analysis_id": current.get("analysis_id")})
        if current["scope_version_id"] == ctx.scope_version_id and current["dataset_version_ids"] == ctx.dataset_version_ids:
            research_service.set_context(session, research, analysis_id=analysis.id)
        return
    project = session.scalar(select(Project).where(Project.id == ctx.project_id).with_for_update())
    if expected_analysis_id is not None and project.current_analysis_id != expected_analysis_id:
        raise AppError(409, "ANALYSIS_VERSION_CONFLICT", "当前分析已变化，分类纠正未覆盖最新分析",
                       {"current_analysis_id": project.current_analysis_id})
    if project.scope_version_id == ctx.scope_version_id and ctx.dataset_version_ids == [project.dataset_version_id]:
        project.current_analysis_id = analysis.id


def analyze(ctx) -> dict:
    def calculate():
        with session_scope() as session:
            project = session.get(Project, ctx.project_id)
            from app.exploration import task_filters
            result = search_patents(session, project, task_filters(session, ctx))
            patents = result["items"]
            ids = [patent.id for patent in patents]
            publications = list(session.scalars(select(PatentPublication).where(PatentPublication.application_id.in_(ids))))
            versions = list(session.scalars(select(DatasetVersion).where(DatasetVersion.id.in_(ctx.dataset_version_ids))))
            return compute_statistics(patents, publications, versions)

    calculated = ctx.step("calculate_statistics_v2_country", calculate)
    ctx.check_cancelled()

    def persist():
        with session_scope() as session:
            run = session.get(ResearchRun, ctx.run_id)
            run_ids = [ctx.run_id] + ([run.retry_of_id] if run and run.retry_of_id else [])
            existing = session.scalar(select(AnalysisResult).where(AnalysisResult.run_id.in_(run_ids)))
            if existing:
                return _analysis_result(session, existing)
            summary = calculated["summary"]
            analysis = AnalysisResult(id=new_id(), project_id=ctx.project_id, run_id=ctx.run_id,
                                      scope_version_id=ctx.scope_version_id, dataset_version_ids=ctx.dataset_version_ids,
                                      patent_ids=calculated["patent_ids"], summary=summary)
            session.add(analysis)
            session.flush()
            charts, evidence_ids = {}, []
            for kind, dimension, title, key in (("yearly", "year", "年度申请分布", "year"),
                                                ("applicants", "applicant", "主要申请人", "name"),
                                                ("ipc", "ipc", "IPC 技术分类", "code"),
                                                ("country", "country", "申请人来源国家", "country")):
                # Summary keeps every group; the rendered ranking shows the leading 15.
                rows = [{"value": str(row[key]), "label": str(row[key]), "count": row["count"]} for row in summary[kind]]
                displayed = rows if kind == "yearly" else rows[:15]
                chart = Chart(id=new_id(), project_id=ctx.project_id, analysis_id=analysis.id, kind=kind,
                              option=_chart_option(title, displayed, kind),
                              data={"title": title, "dimension": dimension, "rows": displayed, "all_rows": rows, "unit": "件申请"},
                              provenance={"scope_version_id": ctx.scope_version_id, "dataset_version_ids": ctx.dataset_version_ids,
                                          "application_ids": calculated["patent_ids"], "counting_method": COUNTING_METHOD},
                              selections={"dimension": dimension, "values": calculated["selections"][kind]})
                evidence = Evidence(id=new_id(), project_id=ctx.project_id, analysis_id=analysis.id, kind="statistic",
                                    content={"metric": kind, "rows": rows, "chart_id": chart.id,
                                             "application_count": summary["application_count"], "counting_method": COUNTING_METHOD,
                                             "dataset_version_ids": ctx.dataset_version_ids, "scope_version_id": ctx.scope_version_id})
                session.add_all([chart, evidence])
                charts[kind] = chart.id
                evidence_ids.append(evidence.id)
            for patent in calculated["representative"]:
                evidence = Evidence(id=new_id(), project_id=ctx.project_id, analysis_id=analysis.id,
                                    application_id=patent["application_id"], kind="patent", content=patent)
                session.add(evidence)
                evidence_ids.append(evidence.id)
            ready = lambda data, kinds: {"status": "ready", "data": data, "chart_ids": [charts[k] for k in kinds], "evidence_ids": evidence_ids}
            unavailable = lambda reason: {"status": "unavailable", "data": None, "chart_ids": [], "evidence_ids": [], "reason": reason}
            analysis.views = {
                "overview": ready(summary, list(charts)),
                "landscape": ready({"yearly": summary["yearly"], "applicants": summary["applicants"]}, ["yearly", "applicants"]),
                "technology": ready({"classification": "IPC", "ipc": summary["ipc"]}, ["ipc"]),
                "opportunities": unavailable("尚未生成候选方向；可基于检索专利、研究目标和范围直接生成并保存，无需完整语义分析"),
                "roadmap": unavailable("尚未生成布局与路线图；可基于检索专利、研究目标和范围直接生成并保存，无需完整语义分析"),
                "geography": ready(geography_view(summary), ["country"]),
            }
            if not ctx.payload.get("explore_set_id"):
                _update_analysis_context(session, ctx, analysis)
            ctx.guard(session)
            session.flush()
            return _analysis_result(session, analysis)

    result = ctx.step("persist_analysis", persist)
    ctx.emit("analysis.ready", result)
    return result


def _analysis_result(session, analysis) -> dict:
    return {"analysis_id": analysis.id, "chart_ids": list(session.scalars(select(Chart.id).where(Chart.analysis_id == analysis.id))),
            "evidence_ids": list(session.scalars(select(Evidence.id).where(Evidence.analysis_id == analysis.id))),
            "application_count": analysis.summary["application_count"], "publication_count": analysis.summary["publication_count"]}
