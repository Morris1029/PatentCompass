"""CNIPA spreadsheet ingestion, reproducible retrieval and statistical analysis."""

import base64
import hashlib
import heapq
import json
from datetime import date, datetime
from tempfile import TemporaryFile
from uuid import UUID

from sqlalchemy import Text, any_, case, cast, exists, func, insert, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import ARRAY

from app.config import get_settings
from app.db import session_scope
from app.errors import AppError
from app.files import resolve_file
from app.ingest_checkpoint import restore_parse_checkpoint
from app.model_provider import embed
from app.scope_members import require_analysis_scope
from app.models import (AnalysisResult, Chart, DatasetVersion, Evidence, PatentApplication,
                        PatentEmbedding, PatentPublication, Project, ResearchRun, ScopeVersion, StoredFile, new_id)


from patentcompass_core.parsing import HEADERS, REQUIRED, _date, _priorities, _text, parse_workbook, split_values
from patentcompass_core.charts import build_chart_options
from patentcompass_core.statistics import COUNTING_METHOD, compute_statistics, geography_view
from patentcompass_core.retrieval import (KEYWORD_EXPANSIONS, keyword_groups as _keyword_groups,
                                        fallback_query, keyword_score, reciprocal_rank_fusion, resolve_search,
                                        text_hash as _text_hash)


def validate_scope(content, *, inherited=None):
    if inherited and "fixed_selection" in inherited:
        content.setdefault("fixed_selection", inherited["fixed_selection"])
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

    def save():
        with session_scope() as session:
            version = session.get(DatasetVersion, version_id)
            if version.status == "ready":
                return {"dataset_version_id": version_id, **version.quality}
        # Stage decoded rows on disk. Until quality succeeds, no application is
        # visible in the dataset and no full-workbook JSON checkpoint is needed.
        with TemporaryFile(mode="w+t", encoding="utf-8") as staged:
            staged_count = 0

            def stage(application):
                nonlocal staged_count
                staged.write(json.dumps(application, ensure_ascii=False) + "\n")
                staged_count += 1
                if staged_count % 250 == 0:
                    ctx.check_cancelled()

            legacy = restore_parse_checkpoint(ctx, "parse_workbook", "applications", {"quality": "object"}, stage)
            if legacy is not None:
                quality = legacy["quality"]
            else:
                with session_scope() as session:
                    version = session.get(DatasetVersion, version_id)
                    source = session.get(StoredFile, version.source_file_id)
                    path, expected_digest = resolve_file(source.key), source.sha256
                with path.open("rb") as original:
                    if hashlib.file_digest(original, "sha256").hexdigest() != expected_digest:
                        raise AppError(409, "SOURCE_FILE_CHANGED", "原始文件校验失败")
                quality = parse_workbook(path, on_application=stage)["quality"]
            ctx.check_cancelled()
            staged.seek(0)
            with session_scope() as session:
                version = session.scalar(select(DatasetVersion).where(DatasetVersion.id == version_id).with_for_update())
                if version.status == "ready":
                    return {"dataset_version_id": version_id, **version.quality}
                if quality["status"] == "ready":
                    applications, publications = [], []

                    def flush_batch():
                        ctx.check_cancelled()
                        session.execute(insert(PatentApplication), applications)
                        session.execute(insert(PatentPublication), publications)
                        applications.clear()
                        publications.clear()

                    for line in staged:
                        row = json.loads(line)
                        public_rows = row.pop("publications")
                        application_id = new_id()
                        applications.append({**row, "id": application_id, "dataset_version_id": version_id,
                                             "application_date": _date(row["application_date"])})
                        publications.extend({**publication, "application_id": application_id, "dataset_version_id": version_id,
                                             "publication_date": _date(publication["publication_date"])}
                                            for publication in public_rows)
                        if len(applications) >= 250:
                            flush_batch()
                    if applications:
                        flush_batch()
                version.quality = quality
                version.status = quality["status"]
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


def _filtered_statement(dataset_ids: list[str], filters: dict, *, statement=None):
    if statement is None:
        statement = select(PatentApplication).where(PatentApplication.dataset_version_id.in_(dataset_ids))
    if fixed := filters.get("fixed_selection"):
        if dataset_ids != [fixed["version"]]:
            raise AppError(409, "SELECTION_CHANGED", "当前集合属于其他数据版本，请在范围与目标中解除固定后重新检索")
        members = select(func.jsonb_array_elements_text(Evidence.content["ids"])).where(
            Evidence.id == fixed["id"], Evidence.kind == "explore_set")
        statement = statement.where(cast(PatentApplication.id, Text).in_(members))
    if "application_ids" in filters:
        statement = statement.where(PatentApplication.id == any_(cast(filters["application_ids"], ARRAY(PatentApplication.id.type))))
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


def _search_scope(session, project, filters, scope_filters=None):
    scope_id = filters.pop("scope_version_id", project.scope_version_id if project else None)
    scope = session.get(ScopeVersion, scope_id) if scope_id else None
    dataset_ids = filters.pop("dataset_version_ids", [project.dataset_version_id] if project and project.dataset_version_id else [])
    if scope and (not project or scope.project_id != project.id):
        raise AppError(409, "SCOPE_PROJECT_MISMATCH", "范围不属于该项目")
    return dataset_ids, _filtered_statement(dataset_ids, dict(scope.content) if scope else scope_filters or {})


def patent_search_statement(session, project, filters=None):
    """The exact field/keyword match set, independently of reading or counting it."""
    filters = dict(filters or {})
    dataset_ids, statement = _search_scope(session, project, filters)
    return _filtered_statement(dataset_ids, filters, statement=statement)


def _count_matches(session, statement):
    return session.scalar(select(func.count()).select_from(statement.with_only_columns(PatentApplication.id).subquery()))


def embedding_index_condition():
    return (PatentEmbedding.model == get_settings().embedding_model) & (
        PatentEmbedding.text_sha256 == PatentApplication.search_text_sha256
    ) & (PatentEmbedding.dimension == func.vector_dims(PatentEmbedding.embedding)) & (func.vector_norm(PatentEmbedding.embedding) > 0)


def _ranked_ids(session, dataset_ids, statement, match_count, query, mode, candidate_limit, embed_callable=None):
    indexed = (statement.with_only_columns(PatentEmbedding.id, PatentEmbedding.dimension)
               .select_from(PatentApplication).join(PatentEmbedding, PatentEmbedding.application_id == PatentApplication.id)
               .where(embedding_index_condition()))
    # Read only validated index IDs and dimensions, once. Repeating the original
    # text and norm validation during ranking scans the large vector corpus twice.
    index_ids, dimensions = [], set()
    for identifier, dimension in session.execute(indexed.execution_options(yield_per=1000)):
        index_ids.append(identifier)
        dimensions.add(dimension)
    if len(index_ids) != match_count:
        raise AppError(409, "EMBEDDING_INDEX_NOT_READY", "当前数据版本的语义索引尚未就绪，请先创建索引任务")
    vector = (embed_callable or embed)([query])[0]
    if dimensions and dimensions != {len(vector)}:
        raise AppError(409, "EMBEDDING_DIMENSION_MISMATCH", "模型维度已变化，请使用新的模型标识重建索引")
    distance = PatentEmbedding.embedding.cosine_distance(vector)
    result = session.execute(select(PatentEmbedding.application_id, distance.label("distance"))
        .where(PatentEmbedding.id == any_(cast(index_ids, ARRAY(PatentEmbedding.id.type))))
        .order_by(distance, PatentEmbedding.application_id).limit(candidate_limit)).all()
    ids = [row.application_id for row in result]
    scores = {row.application_id: 1 - float(row.distance) for row in result}
    if mode == "hybrid":
        keyword_statement = _filtered_statement(dataset_ids, {"q": query}, statement=statement).with_only_columns(
            PatentApplication.id, PatentApplication.title, PatentApplication.abstract)
        # RRF uses only the leading ranks. Stream just text and retain at most that many candidates.
        keywords = session.execute(keyword_statement.execution_options(yield_per=256)).mappings()
        keyword_ids = [row["id"] for row in heapq.nsmallest(candidate_limit, keywords,
                       key=lambda row: (-keyword_score(row, query), row["id"]))]
        ids, scores = reciprocal_rank_fusion([ids, keyword_ids], candidate_limit)
    return ids, scores


def _cursor_data(cursor, message):
    try:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, TypeError, UnicodeDecodeError):
        raise AppError(422, "INVALID_CURSOR", message)


def _next_cursor(value):
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode()


def _field_page(session, statement, limit, cursor, ids_only):
    if cursor:
        point = _cursor_data(cursor, "分页游标无效")
        try:
            when, identifier = datetime.fromisoformat(point["created_at"]), str(UUID(point["id"]))
            if when.tzinfo is None:
                raise ValueError("cursor timestamp must include a timezone")
        except (KeyError, ValueError, TypeError, AttributeError):
            raise AppError(422, "INVALID_CURSOR", "分页游标无效")
        statement = statement.where(tuple_(PatentApplication.created_at, PatentApplication.id) > (when, identifier))
    if ids_only:
        statement = statement.with_only_columns(PatentApplication.id, PatentApplication.created_at)
    statement = statement.order_by(PatentApplication.created_at, PatentApplication.id).limit(limit + 1)
    rows = (session.execute(statement).all() if ids_only else session.scalars(statement).all())
    selected = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = selected[-1]
        next_cursor = _next_cursor({"created_at": last.created_at.isoformat(), "id": last.id})
    return ([row.id for row in selected] if ids_only else selected), next_cursor


def _ranked_page(ids, scores, limit, cursor):
    ranked = sorted(ids, key=lambda identifier: (-scores[identifier], identifier))
    if cursor:
        point = _cursor_data(cursor, "语义检索分页游标无效")
        try:
            rank = (-float(point["score"]), str(UUID(point["id"])))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise AppError(422, "INVALID_CURSOR", "语义检索分页游标无效")
        ranked = [identifier for identifier in ranked if (-scores[identifier], identifier) > rank]
    selected = ranked[:limit]
    next_cursor = None
    if len(ranked) > limit:
        last = selected[-1]
        next_cursor = _next_cursor({"score": scores[last], "id": last})
    return selected, next_cursor


def search_patents(session, project: Project | None, filters: dict | None = None, *, ids_only=False,
                   page_size=None, cursor=None, scope_filters=None, embed_callable=None) -> dict:
    filters = dict(filters or {})
    if filters.get("mode") == "auto":
        _, mode, active = resolve_search(filters)
        try:
            result = search_patents(session, project, {**active, "mode": mode}, ids_only=ids_only,
                                    page_size=page_size, cursor=cursor, scope_filters=scope_filters, embed_callable=embed_callable)
            return {**result, "requested_mode": "auto"}
        except AppError as error:
            if mode != "hybrid" or error.code not in {"MODEL_NOT_CONFIGURED", "EMBEDDING_INDEX_NOT_READY",
                                                      "EMBEDDING_DIMENSION_MISMATCH", "MODEL_REQUEST_FAILED"}:
                raise
            result = search_patents(session, project, {**active, "mode": "keywords", "q": fallback_query(active.get("q", ""))},
                                    ids_only=ids_only, page_size=page_size, cursor=cursor, scope_filters=scope_filters,
                                    embed_callable=embed_callable)
            dataset_ids = active.get("dataset_version_ids", [project.dataset_version_id] if project and project.dataset_version_id else [])
            index_id = (schedule_embedding_index(session, project, dataset_ids)
                        if get_settings().embedding_enabled and error.code == "EMBEDDING_INDEX_NOT_READY" else None)
            return {**result, "requested_mode": "auto", "fallback_reason": error.code, "index_run_id": index_id}
    dataset_ids, statement = _search_scope(session, project, filters, scope_filters)
    mode = filters.pop("mode", "keywords" if filters.get("q") else "field")
    if mode not in {"field", "keywords", "semantic", "hybrid"}:
        raise AppError(422, "INVALID_SEARCH_MODE", "无效检索模式")
    total = _count_matches(session, statement)
    scope_statement = statement
    # Explicit query filters add to the frozen project scope; they never replace it.
    query = filters.get("q", "")
    active_filters = dict(filters)
    if mode in {"semantic", "hybrid"}:
        active_filters.pop("q", None)
    statement = _filtered_statement(dataset_ids, active_filters, statement=statement)
    scores = {}
    page = {}
    if mode in {"semantic", "hybrid"}:
        if not get_settings().embedding_enabled:
            raise AppError(503, "MODEL_NOT_CONFIGURED", "尚未配置向量模型")
        if not query.strip():
            raise AppError(422, "SEMANTIC_QUERY_REQUIRED", "语义检索需要输入检索内容")
        candidate_limit = max(1, min(int(filters.get("candidate_limit", 500)), 500))
        match_count = total if statement is scope_statement else _count_matches(session, statement)
        ids, scores = _ranked_ids(session, dataset_ids, statement, match_count, query, mode, candidate_limit, embed_callable)
        candidate_count = len(ids)
        if page_size is not None:
            ids, next_cursor = _ranked_page(ids, scores, page_size, cursor)
            page = {"total": None, "next_cursor": next_cursor}
        if ids_only:
            items = ids
        else:
            by_id = {row.id: row for row in session.scalars(select(PatentApplication).where(PatentApplication.id.in_(ids)))}
            items = [by_id[identifier] for identifier in ids]
    elif page_size is not None:
        candidate_count = total if statement is scope_statement else _count_matches(session, statement)
        items, next_cursor = _field_page(session, statement, page_size, cursor, ids_only)
        page = {"total": candidate_count, "next_cursor": next_cursor}
    else:
        if ids_only:
            statement = statement.with_only_columns(PatentApplication.id)
        items = list(session.scalars(statement.order_by(PatentApplication.application_date.desc(), PatentApplication.id)))
        candidate_count = len(items)
    return {"items": items, "scores": scores, "mode": mode, "requested_mode": mode,
            "fallback_reason": None, "candidate_count": candidate_count, "scope_application_count": total, **page}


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
    model = settings.embedding_model
    batch_size = settings.embedding_batch_size
    # Checkpoints must not be reused for different model or batch boundaries.
    model_key = hashlib.sha256(model.encode()).hexdigest()[:12]
    after_id, offset = None, 0
    while True:
        with session_scope() as session:
            statement = select(PatentApplication.id, PatentApplication.title, PatentApplication.abstract).where(
                PatentApplication.dataset_version_id.in_(ctx.dataset_version_ids))
            if after_id is not None:
                statement = statement.where(PatentApplication.id > after_id)
            batch = session.execute(statement.order_by(PatentApplication.id).limit(batch_size)).all()
        if not batch:
            break

        def persist():
            texts = {p.id: f"{p.title}\n{p.abstract}" for p in batch}
            hashes = {identifier: hashlib.sha256(value.encode()).hexdigest() for identifier, value in texts.items()}
            with session_scope() as session:
                indexed = set(session.execute(select(PatentEmbedding.application_id, PatentEmbedding.text_sha256).where(
                    PatentEmbedding.application_id.in_(texts), PatentEmbedding.model == model)))
            pending = [p for p in batch if (p.id, hashes[p.id]) not in indexed]
            vectors = embed([texts[p.id] for p in pending]) if pending else []
            with session_scope() as session:
                for patent, vector in zip(pending, vectors):
                    session.add(PatentEmbedding(application_id=patent.id, model=model, dimension=len(vector),
                                                text_sha256=hashes[patent.id], embedding=vector))
                ctx.guard(session)
            return {"count": len(batch), "model": model}

        ctx.check_cancelled()
        ctx.step(f"embedding_batch_{model_key}_{batch_size}_{offset}", persist)
        after_id = batch[-1].id
        offset += len(batch)
    return {"indexed_count": offset, "model": model, "dataset_version_ids": ctx.dataset_version_ids}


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


def compute_database_statistics(session, statement, versions, *, order_by=None):
    """Compute exact counts and ordered memberships with bounded application reads."""
    if order_by is None:
        order_by = (PatentApplication.application_date.desc(), PatentApplication.id)
    statement = statement.order_by(None).order_by(*order_by)
    representative = session.execute(statement.with_only_columns(
        PatentApplication.id, PatentApplication.application_number, PatentApplication.title, PatentApplication.abstract,
        PatentApplication.source_sheet, PatentApplication.source_row, PatentApplication.dataset_version_id).limit(10)).mappings().all()
    representatives_by_id = {row["id"]: row for row in representative}
    publication_count = session.scalar(select(func.count(PatentPublication.id)).where(
        PatentPublication.application_id.in_(statement.order_by(None).with_only_columns(PatentApplication.id))))
    publication_rows = session.execute(select(PatentPublication.application_id, PatentPublication.publication_number).where(
        PatentPublication.application_id.in_(representatives_by_id))).mappings().all()
    # The complete application text and raw workbook columns are only needed by
    # the representative evidence. Stream groups and ids, which are retained in charts.
    projection = statement.with_only_columns(
        PatentApplication.id, PatentApplication.application_date, PatentApplication.applicants,
        PatentApplication.ipc_codes, PatentApplication.countries, PatentApplication.raw_record["_geo"].label("geo"),
        case((PatentApplication.abstract != "", "1"), else_="").label("abstract"))

    def records():
        for row in session.execute(projection.execution_options(yield_per=500)).mappings():
            item = dict(row)
            item["raw_record"] = {"_geo": item.pop("geo") or {}}
            if item["id"] in representatives_by_id:
                item.update(representatives_by_id[item["id"]])
            yield item

    return compute_statistics(records(), publication_rows, versions, publication_count=publication_count)


def analyze(ctx) -> dict:
    def calculate():
        with session_scope() as session:
            project = session.get(Project, ctx.project_id)
            from app.exploration import task_filters
            statement = patent_search_statement(session, project, task_filters(session, ctx))
            versions = list(session.scalars(select(DatasetVersion).where(DatasetVersion.id.in_(ctx.dataset_version_ids))))
            return compute_database_statistics(session, statement, versions)

    calculated = ctx.step("calculate_statistics_v2_country", calculate)
    ctx.check_cancelled()

    def persist():
        with session_scope() as session:
            run = session.get(ResearchRun, ctx.run_id)
            run_ids = [ctx.run_id] + ([run.retry_of_id] if run and run.retry_of_id else [])
            existing = session.scalar(select(AnalysisResult).where(AnalysisResult.run_id.in_(run_ids)))
            if existing:
                require_analysis_scope(session, ctx.project_id, ctx.scope_version_id, ctx.dataset_version_ids,
                                       existing, selection_id=ctx.payload.get("explore_set_id"))
                return _analysis_result(session, existing)
            summary = calculated["summary"]
            analysis = AnalysisResult(id=new_id(), project_id=ctx.project_id, run_id=ctx.run_id,
                                      scope_version_id=ctx.scope_version_id, dataset_version_ids=ctx.dataset_version_ids,
                                      patent_ids=calculated["patent_ids"], summary=summary)
            total = require_analysis_scope(session, ctx.project_id, ctx.scope_version_id, ctx.dataset_version_ids,
                                           analysis, selection_id=ctx.payload.get("explore_set_id"))
            if ctx.payload.get("explore_set_id"):
                summary.update(subset_id=ctx.payload["explore_set_id"], scope_application_count=total)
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
                if summary.get("subset_id"):
                    title += f"（专题 {len(analysis.patent_ids)} / {total} 件）"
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
