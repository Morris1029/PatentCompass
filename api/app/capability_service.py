"""One application entrypoint for standalone HTTP and MCP capabilities."""

from patentcompass_agent import prompt_version, read_prompt

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy import func, select

from app import capability_contracts as inputs
from app import model_provider
from app.config import get_settings
from app.db import session_scope
from app.errors import AppError
from app.files import file_sha256, resolve_file, store_bytes, store_path
from app.models import (AnalysisResult, DatasetVersion, Evidence, Material, MaterialBlock,
                        PatentApplication, PatentEmbedding, PatentPublication, Project,
                        ReportVersion, RunStep, StoredFile)
from app.resource_service import idempotent, owned, public_value, record
from patentcompass_core.contracts import PatentRecord


@dataclass(frozen=True)
class Capability:
    input_model: type[inputs.Input]
    description: str
    asynchronous: bool = False


CAPABILITIES = {
    "generate_report_image": Capability(inputs.ImageInput, "按需生成封面或场景插画，保存真实图片及模型参数；不生成数据图", True),
    "parse_patent_workbook": Capability(inputs.FileInput, "解析上传的专利工作簿，保留原始行和质量说明", True),
    "parse_document": Capability(inputs.FileInput, "解析 Word 正文和表格，返回原文位置", True),
    "search_patents": Capability(inputs.SearchInput, "在明确的数据和范围中检索专利，返回原文与版本依据"),
    "get_patent": Capability(inputs.PatentReadInput, "读取已授权专利及公开记录"),
    "search_materials": Capability(inputs.MaterialsInput, "检索项目已解析资料，返回段落和表格定位"),
    "read_analysis": Capability(inputs.AnalysisInput, "读取明确分析版本的一个工作台视图"),
    "get_evidence": Capability(inputs.EvidenceInput, "读取明确版本的统计或原文证据"),
    "get_report_version": Capability(inputs.ReportVersionInput, "读取不可变报告快照"),
    "compute_statistics": Capability(inputs.PatentInput, "计算申请、公开、年度、申请人、IPC和来源国家统计"),
    "classify_patents": Capability(inputs.PatentInput, "逐条语义标注、核验原文并归并主题", True),
    "build_embeddings": Capability(inputs.PatentInput, "为输入专利生成向量，数据引用输入同时更新对应索引", True),
    "build_report": Capability(inputs.ReportBuildInput, "从明确的专利和分析依据构建独立报告内容，不发布项目版本", True),
    "revise_report_content": Capability(inputs.ReportReviseInput, "修改独立报告内容，不修改项目版本", True),
    "build_chart_options": Capability(inputs.ChartInput, "由明确的统计行构建 ECharts 配置"),
    "render_chart": Capability(inputs.RenderInput, "将图表配置渲染成 PNG 文件", True),
    "export_docx": Capability(inputs.ExportInput, "将给定报告快照导出为 Word 文件", True),
}


def catalogue():
    return {"version": "1", "items": [{"name": name, "description": spec.description,
        "execution": "task" if spec.asynchronous else "inline", "input_schema": spec.input_model.model_json_schema(),
        "output": "run_id/status" if spec.asynchronous else "structured_result"} for name, spec in CAPABILITIES.items()]}


def validate(name, payload):
    spec = CAPABILITIES.get(name)
    if not spec:
        raise AppError(404, "CAPABILITY_NOT_FOUND", "能力不存在")
    try:
        return spec.input_model.model_validate(payload)
    except ValidationError as error:
        raise AppError(422, "VALIDATION_ERROR", "能力参数无效", json.loads(error.json(include_url=False))) from error


SOURCE_BATCH_SIZE = 200
SOURCE_STEP_PREFIX = "capability_input_"


def _source_ids(session, request):
    versions = [owned(session, DatasetVersion, value) for value in request.dataset_version_ids]
    if any(version.status != "ready" for version in versions):
        raise AppError(409, "DATASET_NOT_READY", "数据版本尚未就绪")
    return [row.id for row in versions if not request.scope.get("dataset_version_ids")
            or row.id in request.scope["dataset_version_ids"]]


def _database_filters(filters):
    # The detached contract matches IDs as strings. Invalid or non-canonical
    # strings must remain non-matches rather than database UUID cast failures.
    normalized = dict(filters)
    if "application_ids" in normalized:
        identifiers = []
        for value in normalized["application_ids"]:
            try:
                if value == str(UUID(value)):
                    identifiers.append(value)
            except ValueError:
                continue
        normalized["application_ids"] = identifiers
    return normalized


def _requires_detached_filter(filters):
    return any(isinstance(value, str) and "\\" in value for value in filters.values())


def _dataset_batches(session, request):
    """Resolve the same authorized source and filters in bounded record batches."""
    from patentcompass_core.retrieval import filter_records
    statement = select(PatentApplication).where(PatentApplication.dataset_version_id.in_(_source_ids(session, request)))
    after = None
    while True:
        page = statement if after is None else statement.where(PatentApplication.id > after)
        rows = session.scalars(page.order_by(PatentApplication.id).limit(SOURCE_BATCH_SIZE)).all()
        if not rows:
            return
        after = rows[-1].id
        publications = {}
        for publication in session.scalars(select(PatentPublication).where(
                PatentPublication.application_id.in_([row.id for row in rows])).order_by(
                    PatentPublication.created_at, PatentPublication.id)):
            publications.setdefault(publication.application_id, []).append(record(publication))
        patents = [PatentRecord.model_validate({**record(row), "publications": publications.get(row.id, [])}) for row in rows]
        selected = filter_records(patents, request.scope)
        if selected:
            yield selected


def _iter_patents(session, request):
    from patentcompass_core.retrieval import filter_records
    if request.records is not None:
        yield from filter_records(request.records, request.scope)
        return
    for batch in _dataset_batches(session, request):
        yield from batch


def _patents(session, request):
    return list(_iter_patents(session, request))


def _save_source_snapshot(session, run, request):
    """Keep the original frozen values atomically in bounded private checkpoints."""
    count = chunks = 0
    for patents in _dataset_batches(session, request):
        records = [patent.model_dump(mode="json") for patent in patents]
        digest = hashlib.sha256(json.dumps(records, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        session.add(RunStep(run_id=run.id, key=f"{SOURCE_STEP_PREFIX}{chunks:08d}",
                            status="succeeded", fingerprint=digest, result={"records": records}))
        session.flush()
        count += len(records)
        chunks += 1
    if not count:
        raise AppError(422, "NO_SELECTED_PATENTS", "当前范围没有可处理的申请")
    run.payload = {**run.payload, "source_snapshot": {"run_id": run.id, "count": count, "chunks": chunks}}


def _snapshot_patents(snapshot):
    count = 0
    for index in range(snapshot["chunks"]):
        with session_scope() as session:
            step = session.execute(select(RunStep.result, RunStep.fingerprint).where(RunStep.run_id == snapshot["run_id"],
                RunStep.key == f"{SOURCE_STEP_PREFIX}{index:08d}", RunStep.status == "succeeded")).one_or_none()
        if step is None:
            raise AppError(409, "DATASET_SNAPSHOT_MISMATCH", "提交时的数据快照不完整")
        records = step.result["records"]
        digest = hashlib.sha256(json.dumps(records, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if digest != step.fingerprint:
            raise AppError(409, "DATASET_SNAPSHOT_MISMATCH", "提交时的数据快照已变化")
        for value in records:
            count += 1
            yield PatentRecord.model_validate(value)
    if count != snapshot["count"]:
        raise AppError(409, "DATASET_SNAPSHOT_MISMATCH", "提交时的数据快照不完整")


def _statistical_report_facts(records, versions):
    """Accumulate statistics, the historical UUID5 identity and top-five examples in one pass."""
    from patentcompass_core.statistics import compute_statistics
    digest = hashlib.sha1(NAMESPACE_URL.bytes + b"[")
    best, dataset_ids = [], set()
    first = True

    def observed():
        nonlocal first
        for patent in records:
            if not first:
                digest.update(b", ")
            first = False
            digest.update(json.dumps(patent.model_dump(mode="json"), sort_keys=True, ensure_ascii=False).encode())
            if patent.dataset_version_id:
                dataset_ids.add(patent.dataset_version_id)
            if patent.application_date is not None:
                best.append(patent)
                best.sort(key=lambda row: (row.application_date, row.application_number), reverse=True)
                del best[5:]
            yield patent

    calculated = compute_statistics(observed(), versions=versions)
    digest.update(b"]")
    return calculated, str(UUID(bytes=digest.digest()[:16], version=5)), best, sorted(dataset_ids)


def _source_file(session, file_id):
    source = owned(session, StoredFile, file_id)
    path = resolve_file(source.key)
    if not path.is_file():
        raise AppError(404, "FILE_NOT_FOUND", "原始文件不可用")
    if file_sha256(path) != source.sha256:
        raise AppError(409, "FILE_HASH_MISMATCH", "文件内容与已保存的引用不一致")
    return source, path


def _freeze(session, request):
    payload = request.model_dump(mode="json")
    if isinstance(request, inputs.ImageInput):
        owned(session, Project, request.project_id)
    if isinstance(request, inputs.PatentInput) and request.records is not None:
        rows = _patents(session, request)
        if not rows:
            raise AppError(422, "NO_SELECTED_PATENTS", "当前范围没有可处理的申请")
        payload["records"] = [row.model_dump(mode="json") for row in rows]
        payload["dataset_version_ids"] = None
    if isinstance(request, inputs.FileInput):
        _source_file(session, request.file_id)
    return payload


def _version_snapshots(session, version_ids):
    result = []
    for version_id in version_ids:
        version = owned(session, DatasetVersion, version_id)
        source = owned(session, StoredFile, version.source_file_id)
        result.append({"dataset_version_id": version.id, "source_file_id": source.id,
            "file_name": source.original_name, "sha256": source.sha256, "rule_version": version.rule_version,
            "quality": deepcopy(version.quality), "source_metadata": deepcopy(version.source_metadata)})
    return result


def _model_fingerprint(name, request):
    if name == "generate_report_image":
        settings = get_settings()
        return hashlib.sha256(json.dumps({"model": settings.image_model,
            "base_url": settings.image_base_url or settings.llm_base_url}, sort_keys=True).encode()).hexdigest()
    prefix = "embedding" if name == "build_embeddings" else "llm"
    uses_model = name in {"classify_patents", "build_embeddings"} or (
        name == "build_report" and request.report_mode == "ai") or (
        name == "revise_report_content" and request.instruction is not None)
    if not uses_model:
        return None
    settings = get_settings()
    value = {"protocol": "responses-v1" if prefix == "llm" else "embeddings-v1",
             "model": getattr(settings, prefix + "_model"), "base_url": getattr(settings, prefix + "_base_url"),
             "options": settings.llm_extra_body if prefix == "llm" else {"batch_size": settings.embedding_batch_size}}
    if prefix == "llm":
        names = {"classify_patents": ("semantic-extraction", "semantic-taxonomy"),
                 "build_report": ("report-summary",), "revise_report_content": ("report-rewrite",)}[name]
        versions = {key: prompt_version(key, "legacy") for key in names}
        if any(version != "legacy" for version in versions.values()):
            value["prompts"] = versions
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def invoke(session, name, payload, idempotency_key=None):
    from app.jobs import create_run
    request = validate(name, payload)
    if not CAPABILITIES[name].asynchronous:
        return public_value(_execute(session, name, request)), 200
    if not idempotency_key:
        raise AppError(422, "IDEMPOTENCY_KEY_REQUIRED", "提交任务需要 Idempotency-Key")

    def submit():
        frozen = _freeze(session, request)
        source_ids = [str(value) for value in (getattr(request, "dataset_version_ids", None) or [])]
        project = owned(session, Project, request.project_id) if isinstance(request, inputs.ImageInput) else None
        run = create_run(session, "capability", project, payload={"capability": name, "capability_version": 1,
                         "input": frozen, "source_dataset_version_ids": source_ids,
                         "source_versions": _version_snapshots(session, source_ids),
                         "model_fingerprint": _model_fingerprint(name, request)})
        run.dataset_version_ids = source_ids
        if isinstance(request, inputs.PatentInput) and source_ids:
            _save_source_snapshot(session, run, request)
        return {"run_id": run.id, "status": run.status}

    return idempotent(session, "capability:" + name, idempotency_key, request.model_dump(mode="json"), submit, 202)


def _renderer():
    from app.report_service import chart_renderer_config
    return chart_renderer_config()


def _artifact(session, data, filename, ctx):
    from app.models import ResearchRun
    row, run_id, seen = None, ctx.run_id if ctx else None, set()
    while run_id and run_id not in seen:
        seen.add(run_id)
        row = session.scalar(select(StoredFile).where(StoredFile.run_id == run_id))
        if row:
            break
        run = session.get(ResearchRun, run_id)
        run_id = run.retry_of_id if run else None
    if row is None:
        store = store_path if isinstance(data, Path) else store_bytes
        row = store(session, data, Path(filename).name, "capability", run_id=ctx.run_id if ctx else None)
    return {"file_id": row.id, "filename": row.original_name, "media_type": row.media_type,
            "size": row.size, "sha256": row.sha256, "download_url": f"/api/files/{row.id}"}


def _execute(session, name, request, ctx=None):
    from patentcompass_core import charts, documents, parsing, rendering, reports, retrieval, semantics, statistics
    if name == "generate_report_image":
        owned(session, Project, request.project_id)
        generated = (ctx.step("generate_illustration", lambda: model_provider.generate_image(request.prompt, request.size))
                     if ctx else model_provider.generate_image(request.prompt, request.size))
        from app.public_http import download_public
        data, media_type, _ = download_public(generated["url"], max_bytes=20_000_000)
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise AppError(502, "IMAGE_RESPONSE_INVALID", "生图服务没有返回有效的 PNG 图片")
        value = _artifact(session, data, "illustration.png", ctx)
        row = session.get(StoredFile, value["file_id"])
        row.project_id = str(request.project_id)
        return {**value, "generation": {key: item for key, item in generated.items() if key != "url"},
                "caption": "AI 生成示意图"}
    if name in {"parse_patent_workbook", "parse_document"}:
        source, path = _source_file(session, request.file_id)
        value = parsing.parse_workbook(path) if name == "parse_patent_workbook" else {"blocks": documents.parse_document(path)}
        return jsonable_encoder({**value, "file_id": source.id, "source_sha256": source.sha256})
    if name == "get_patent":
        patent = session.get(PatentApplication, str(request.patent_id))
        if not patent:
            raise AppError(404, "NOT_FOUND", "专利不存在")
        owned(session, DatasetVersion, patent.dataset_version_id)
        return {**record(patent), "publications": [record(row) for row in session.scalars(select(PatentPublication).where(
            PatentPublication.application_id == patent.id))]}
    if name == "search_materials":
        return search_materials(session, str(request.project_id), request.q, request.limit)
    if name == "read_analysis":
        return read_analysis(session, str(request.analysis_id), request.view)
    if name in {"get_evidence", "get_report_version"}:
        model, value = (Evidence, request.evidence_id) if name == "get_evidence" else (ReportVersion, request.report_version_id)
        row = owned(session, model, value)
        if name == "get_report_version":
            from app.chart_service import expand_report_content
            from app.models import Report
            project_id = session.get(Report, row.report_id).project_id
            return {**record(row, exclude=("content",)), "content": expand_report_content(session, project_id, row.content)}
        return record(row)
    if name == "build_chart_options":
        if any(not {"label", "count"} <= set(row) or isinstance(row.get("count"), bool)
               or not isinstance(row.get("count"), (int, float)) or not math.isfinite(row["count"]) for row in request.rows):
            raise AppError(422, "INVALID_CHART_ROWS", "图表行需要 label 和数值 count")
        return {"option": charts.build_chart_options(request.model_dump())}
    if name == "render_chart":
        data = rendering.render_chart(request.option, renderer=_renderer())
        return _artifact(session, data, Path(request.filename).stem + ".png", ctx)
    if name == "export_docx":
        from tempfile import TemporaryDirectory
        from app.report_service import load_report_image
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.docx"
            rendering.build_docx(request.content.model_dump(), request.version_number, renderer=_renderer(),
                                 check_cancelled=ctx.check_cancelled if ctx else lambda: None,
                                 load_image_callable=load_report_image, output_path=path)
            return _artifact(session, path, Path(request.filename).stem + ".docx", ctx)
    if name == "revise_report_content":
        content = reports.revise_report_content(request.content.model_dump(),
            [operation.model_dump(mode="json", exclude_none=True) for operation in request.operations],
            charts=[chart.model_dump(mode="json") for chart in request.charts],
            namespace=ctx.run_id if ctx else "standalone", instruction=request.instruction,
            block_id=request.block_id, generate_callable=model_provider.chat)
        return {"content": content}

    if name == "search_patents" and request.dataset_version_ids and not (
            _requires_detached_filter(request.scope) or _requires_detached_filter(request.filters)
            or any("\\" in query for query in request.queries or [request.q])):
        return _search_dataset_patents(session, request, ctx)
    if name == "compute_statistics":
        versions = _version_snapshots(session, request.dataset_version_ids or [])
        if request.dataset_version_ids and not _requires_detached_filter(request.scope):
            from app.data_service import _filtered_statement, compute_database_statistics
            statement = _filtered_statement(_source_ids(session, request), _database_filters(request.scope))
            return compute_database_statistics(session, statement, versions, order_by=(PatentApplication.id,))
        return statistics.compute_statistics(_iter_patents(session, request), versions=versions)
    snapshot = ctx.payload.get("source_snapshot") if ctx else None
    source = _snapshot_patents(snapshot) if snapshot else _iter_patents(session, request)
    if name == "search_patents":
        return _search_patents(session, request, list(source), ctx)
    if name == "classify_patents":
        return semantics.classify_patents(source, model_provider.chat, hooks=ctx)
    if name == "build_embeddings":
        from itertools import islice
        source_ids = ctx.payload.get("source_dataset_version_ids", []) if ctx else []
        embeddings = []
        size = get_settings().embedding_batch_size
        while batch := list(islice(source, size)):
            vectors = _embed_records(batch, ctx, start_offset=len(embeddings))
            if source_ids:
                _save_embeddings(session, batch, vectors, source_ids)
            embeddings.extend({"application_id": patent.id, "embedding": vector} for patent, vector in zip(batch, vectors))
        return {"model": get_settings().embedding_model, "indexed_count": len(embeddings), "embeddings": embeddings}
    if name == "build_report":
        versions = ctx.payload.get("source_versions", []) if ctx else _version_snapshots(session, request.dataset_version_ids or [])
        if request.analysis is not None:
            patents = list(source)
            draft = semantics.analysis_draft(patents, request.analysis, versions=versions)
            identity = draft["analysis_id"]
            best = sorted(patents, key=lambda p: (p.application_date, p.application_number), reverse=True)[:5]
            dataset_ids = sorted({p.dataset_version_id for p in patents if p.dataset_version_id})
        else:
            draft = None
            calculated, identity, best, dataset_ids = _statistical_report_facts(source, versions)
        representatives = [{"application_id": p.id, "application_number": p.application_number,
            "title": p.title, "abstract": p.abstract, "applicants": p.applicants,
            "publication_numbers": [value["publication_number"] for value in p.publications],
            "source_sheet": p.source_sheet, "source_row": p.source_row, "dataset_version_id": p.dataset_version_id}
            for p in best]
        snapshot = {"project_name": request.title, "analysis_id": identity, "scope": request.scope,
            "scope_version_id": None, "dataset_version_ids": dataset_ids,
            "summary": draft["summary"] if draft else calculated["summary"], "views": draft["views"] if draft else {},
            "sources": versions, "charts": draft["charts"] if draft else charts.statistical_snapshots(calculated, identity),
            "evidence": draft["evidence"] if draft else [], "representatives": representatives}
        content = reports.build_report_content(snapshot)
        content["title"] = request.title
        if request.report_mode == "ai":
            def summarize():
                response = model_provider.chat([
                    {"role": "system", "content": read_prompt('report-summary')},
                    {"role": "user", "content": json.dumps({"summary": snapshot["summary"], "records": representatives}, ensure_ascii=False)}])
                return {"text": reports._response_text(response)}
            synthesis = ctx.step("capability_report_synthesis", summarize) if ctx else summarize()
            content["blocks"].insert(1, {"id": str(uuid5(NAMESPACE_URL, identity + ":ai")), "type": "paragraph",
                                         "text": synthesis["text"], "origin": "model"})
        return {"content": content}
    raise AppError(404, "CAPABILITY_NOT_FOUND", "能力不存在")


def _search_dataset_patents(session, request, ctx):
    """Combine ordered IDs and load only the public records in the requested page."""
    from app import data_service
    from patentcompass_core import retrieval

    source_ids = _source_ids(session, request)
    scope = _database_filters(request.scope)
    scoped = data_service._filtered_statement(source_ids, scope)
    scope_count = data_service._count_matches(session, scoped)
    results, query_counts, index_id = [], [], None
    for query in request.queries or [request.q]:
        requested, mode, active = retrieval.resolve_search({**request.filters, "q": query, "mode": request.mode})
        active_ids = active.pop("dataset_version_ids", None)
        dataset_ids = [value for value in source_ids if not active_ids or value in active_ids]
        filters = {**_database_filters(active), "dataset_version_ids": dataset_ids, "mode": mode}
        fallback = None
        try:
            if mode in {"semantic", "hybrid"} and not get_settings().embedding_enabled:
                raise AppError(503, "MODEL_NOT_CONFIGURED", "尚未配置向量模型")
            if mode in {"semantic", "hybrid"}:
                indexed = session.scalar(select(func.count(PatentEmbedding.id)).join(
                    PatentApplication, PatentApplication.id == PatentEmbedding.application_id).where(
                    PatentApplication.id.in_(scoped.with_only_columns(PatentApplication.id)),
                    data_service.embedding_index_condition()))
                if indexed != scope_count:
                    # Existing portable callers validate legacy vector values
                    # themselves. Preserve their exact historical error cases.
                    same_text = session.scalar(select(func.count(PatentEmbedding.id)).join(
                        PatentApplication, PatentApplication.id == PatentEmbedding.application_id).where(
                        PatentApplication.id.in_(scoped.with_only_columns(PatentApplication.id)),
                        PatentEmbedding.model == get_settings().embedding_model,
                        PatentEmbedding.text_sha256 == PatentApplication.search_text_sha256))
                    if same_text == scope_count:
                        return _search_patents(session, request, _patents(session, request), ctx)
                    raise AppError(409, "EMBEDDING_INDEX_NOT_READY", "请先建立当前数据和模型的向量索引")
            found = data_service.search_patents(session, None, filters, ids_only=True, scope_filters=scope,
                                                embed_callable=model_provider.embed)
        except AppError as error:
            if requested != "auto" or error.code not in {"MODEL_NOT_CONFIGURED", "EMBEDDING_INDEX_NOT_READY",
                                                         "MODEL_REQUEST_FAILED"}:
                raise
            fallback, mode = error.code, "keywords"
            if error.code == "EMBEDDING_INDEX_NOT_READY":
                project = session.get(Project, ctx.project_id) if ctx and ctx.project_id else None
                index_id = data_service.schedule_embedding_index(session, project, request.dataset_version_ids)
            found = data_service.search_patents(session, None,
                {**filters, "mode": mode, "q": retrieval.fallback_query(query)}, ids_only=True, scope_filters=scope)
        found.update(requested_mode=requested, fallback_reason=fallback, scope_application_count=scope_count)
        results.append(found)
        query_counts.append({"query": query, "matched_count": found["candidate_count"], "mode": found["mode"],
                             "fallback_reason": fallback})

    limit = 500 if any(result["mode"] in {"semantic", "hybrid"} for result in results) else sum(len(r["items"]) for r in results)
    identifiers, scores = retrieval.reciprocal_rank_fusion([result["items"] for result in results], max(1, limit))
    page = identifiers[request.offset:request.offset + request.limit]
    publications = {}
    for row in session.scalars(select(PatentPublication).where(PatentPublication.application_id.in_(page)).order_by(
            PatentPublication.created_at, PatentPublication.id)):
        publications.setdefault(row.application_id, []).append(record(row))
    records = {row.id: PatentRecord.model_validate({**record(row), "publications": publications.get(row.id, [])})
               for row in session.scalars(select(PatentApplication).where(PatentApplication.id.in_(page)))}
    modes = {result["mode"] for result in results}
    mode = "hybrid" if modes & {"semantic", "hybrid"} else "field" if modes == {"field"} else "keywords"
    return {**results[-1], "mode": mode, "scores": scores, "items": [records[key].model_dump(mode="json") for key in page],
            "matched_count": len(identifiers), "candidate_count": len(identifiers), "returned_count": len(page),
            "fallback_reason": next((result["fallback_reason"] for result in results if result["fallback_reason"]), None),
            "index_run_id": index_id, "query_counts": query_counts,
            "count_kind": "ranked_candidates" if mode == "hybrid" else "matches",
            "next_offset": request.offset + request.limit if len(identifiers) > request.offset + request.limit else None}



def _search_patents(session, request, patents, ctx):
    from patentcompass_core import retrieval
    results, query_counts, index_id = [], [], None
    for query in request.queries or [request.q]:
        requested, mode, active = retrieval.resolve_search({**request.filters, "q": query, "mode": request.mode})
        kwargs, fallback = {}, None
        if mode in {"semantic", "hybrid"}:
            try:
                if not get_settings().embedding_enabled:
                    raise AppError(503, "MODEL_NOT_CONFIGURED", "尚未配置向量模型")
                if request.dataset_version_ids:
                    hashes = {p.id: retrieval.text_hash(p) for p in patents}
                    indexed = {row.application_id: row for row in session.scalars(select(PatentEmbedding).where(
                        PatentEmbedding.application_id.in_(hashes), PatentEmbedding.model == get_settings().embedding_model))
                        if row.text_sha256 == hashes[row.application_id]}
                    if any(p.id not in indexed for p in patents):
                        raise AppError(409, "EMBEDDING_INDEX_NOT_READY", "请先建立当前数据和模型的向量索引")
                    vectors = {key: row.embedding for key, row in indexed.items()}
                else:
                    vectors = dict(zip([p.id for p in patents], _embed_records(patents, ctx)))
                kwargs = {"embeddings": vectors, "query_vector": model_provider.embed([query])[0]}
            except AppError as error:
                if requested != "auto" or error.code not in {"MODEL_NOT_CONFIGURED", "EMBEDDING_INDEX_NOT_READY",
                                                             "MODEL_REQUEST_FAILED"}:
                    raise
                fallback, mode = error.code, "keywords"
                active["q"] = retrieval.fallback_query(query)
                if error.code == "EMBEDDING_INDEX_NOT_READY" and request.dataset_version_ids:
                    from app.data_service import schedule_embedding_index
                    project = session.get(Project, ctx.project_id) if ctx and ctx.project_id else None
                    index_id = schedule_embedding_index(session, project, request.dataset_version_ids)
        found = retrieval.search_patents(patents, {**active, "mode": mode}, **kwargs)
        found.update(requested_mode=requested, fallback_reason=fallback)
        results.append(found)
        query_counts.append({"query": query, "matched_count": found["candidate_count"], "mode": found["mode"],
                             "fallback_reason": fallback})
    limit = 500 if any(result["mode"] in {"semantic", "hybrid"} for result in results) else sum(len(r["items"]) for r in results)
    items, scores = retrieval.combine_search_results(results, max(1, limit))
    modes = {result["mode"] for result in results}
    mode = "hybrid" if modes & {"semantic", "hybrid"} else "field" if modes == {"field"} else "keywords"
    return {**results[-1], "mode": mode, "scores": scores, "items": items[request.offset:request.offset + request.limit],
        "matched_count": len(items), "candidate_count": len(items), "returned_count": len(items[request.offset:request.offset + request.limit]),
        "fallback_reason": next((r["fallback_reason"] for r in results if r["fallback_reason"]), None),
        "index_run_id": index_id, "query_counts": query_counts,
        "count_kind": "ranked_candidates" if mode == "hybrid" else "matches",
        "next_offset": request.offset + request.limit if len(items) > request.offset + request.limit else None}


def _embed_records(patents, ctx=None, *, start_offset=0):
    size = get_settings().embedding_batch_size
    result = []
    for offset in range(0, len(patents), size):
        batch = patents[offset:offset + size]
        if ctx:
            ctx.check_cancelled()
        call = lambda: {"vectors": model_provider.embed([f"{p.title}\n{p.abstract}" for p in batch])}
        result.extend((ctx.step(f"capability_embeddings_{start_offset + offset}", call) if ctx else call())["vectors"])
    return result


def _save_embeddings(session, patents, vectors, source_ids):
    from sqlalchemy.dialects.postgresql import insert
    from app.models import new_id
    from patentcompass_core.retrieval import text_hash
    for patent, vector in zip(patents, vectors):
        if patent.dataset_version_id not in source_ids:
            raise AppError(409, "DATASET_SNAPSHOT_MISMATCH", "向量原文不属于提交时的数据版本")
        session.execute(insert(PatentEmbedding).values(id=new_id(), application_id=patent.id,
            model=get_settings().embedding_model, dimension=len(vector), text_sha256=text_hash(patent), embedding=vector)
            .on_conflict_do_nothing(index_elements=[PatentEmbedding.application_id, PatentEmbedding.model, PatentEmbedding.text_sha256]))


def execute_capability(ctx):
    """The ordinary durable executor hosts standalone work without project side effects."""
    name = ctx.payload["capability"]
    request = validate(name, ctx.payload["input"])
    if ctx.payload.get("model_fingerprint") and ctx.payload["model_fingerprint"] != _model_fingerprint(name, request):
        raise AppError(409, "MODEL_CONFIGURATION_CHANGED", "模型配置已变化，请按当前配置重新提交任务")

    def calculate():
        ctx.check_cancelled()
        with session_scope() as session:
            result = _execute(session, name, request, ctx)
            ctx.guard(session)
            return jsonable_encoder(result)

    return ctx.step(f"capability_{name}_v1", calculate)


def search_materials(session, project_id, query, limit=10):
    owned(session, Project, project_id)
    statement = select(MaterialBlock).join(Material).where(
        Material.project_id == project_id, Material.status == "ready", MaterialBlock.text.ilike(f"%{query}%"))
    total = session.scalar(select(func.count()).select_from(statement.with_only_columns(MaterialBlock.id).subquery()))
    rows = session.scalars(statement.limit(limit))
    return {"matched_count": total, "records": [{"id": row.id, "material_id": row.material_id,
        "text": row.text, "kind": row.kind, "location": row.location} for row in rows]}


def read_analysis(session, analysis_id, view):
    analysis = owned(session, AnalysisResult, analysis_id, columns=(AnalysisResult.id, AnalysisResult.project_id))
    value = session.scalar(select(AnalysisResult.views[view]).where(AnalysisResult.id == analysis.id)) or {}
    value.pop("evidence_ids", None)
    value.pop("chart_ids", None)
    if isinstance(value.get("data"), dict):
        value["data"].pop("memberships", None)
        value["data"].pop("review_records", None)
        value["data"].pop("_normalized_memberships", None)
    return {"analysis_id": analysis.id, "view": view, "result": value, "records": []}


def conversation_tool(session, name, filters, *, project_id, scope_version_id, dataset_version_ids, analysis_id=None,
                      exploration=None, historical=False):
    """Conversation tools supply frozen context to the same explicit read services."""
    if name == "search_materials":
        return search_materials(session, project_id, filters["q"])
    analysis = owned(session, AnalysisResult, analysis_id) if analysis_id and exploration is None else None
    if analysis and (analysis.project_id != project_id or analysis.scope_version_id != scope_version_id
                     or analysis.dataset_version_ids != dataset_version_ids):
        raise AppError(409, "ANALYSIS_SNAPSHOT_MISMATCH", "引用分析与本轮数据或范围版本不一致")
    if exploration is None and not historical:
        from app.scope_members import require_analysis_scope, scope_ids
        if analysis:
            require_analysis_scope(session, project_id, scope_version_id, dataset_version_ids, analysis)
        else:
            scope_ids(session, project_id, scope_version_id, dataset_version_ids)
    if name == "read_analysis":
        if not analysis:
            return {"status": "unavailable", "reason": "此任务未绑定冻结分析", "records": []}
        return read_analysis(session, analysis_id, filters["view"])
    from app import data_service
    project = owned(session, Project, project_id)
    query = {**{key: value for key, value in filters.items() if key != "queries"},
             "scope_version_id": scope_version_id, "dataset_version_ids": dataset_version_ids, "mode": "keywords"}
    if exploration is not None:
        query.update(exploration, scope_version_id=None)
    elif analysis:
        query["application_ids"] = analysis.patent_ids
    identifiers, counts = {}, []
    for search in filters.get("queries") or [filters.get("q", "")]:
        found = data_service.search_patents(session, project, {**query, "q": search}, ids_only=True)
        counts.append({"query": search, "matched_count": len(found["items"])})
        identifiers.update(dict.fromkeys(found["items"]))
    page = list(identifiers)[:10]
    records = {item.id: item for item in session.scalars(select(PatentApplication).where(PatentApplication.id.in_(page)))}
    return {"matched_count": len(identifiers), "query_counts": counts,
        "query_semantics": "单式空格AND，多式并集去重；零命中仅适用于实际检索式",
        "scope_application_count": len(exploration["application_ids"]) if exploration is not None and "application_ids" in exploration else found["scope_application_count"],
        "records": [{"id": item.id, "application_number": item.application_number, "title": item.title,
            "abstract": item.abstract, "source_sheet": item.source_sheet, "source_row": item.source_row,
            "dataset_version_id": item.dataset_version_id} for item in (records[key] for key in page)]}
