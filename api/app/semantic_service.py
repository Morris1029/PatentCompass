"""Full-population, evidence-checked semantic classification with reusable checkpoints."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import islice

from patentcompass_agent import prompt_version

from patentcompass_core.semantics import (
    BATCH_SIZE, DIMENSIONS, DIMENSION_LABELS, PROMPT_VERSION, REVIEW_LABELS, SCHEMA_VERSION,
    TAXONOMY_PROMPT_VERSION, _digest, analysis_draft, assemble_taxonomy, assign_themes as _assign,
    classification_source,
    candidate_directions as _directions, decode_response as _json_message, extract_records,
    group_dimension, taxonomy_examples, taxonomy_labels, validate_extraction as _valid_extraction,
)
from patentcompass_core.statistics import compute_statistics
from patentcompass_core.contracts import PatentRecord

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import model_provider
from app.chart_service import ensure_versions
from app.config import get_settings
from app.data_service import _analysis_result, _text_hash, _update_analysis_context, patent_search_statement
from app.db import session_scope
from app.errors import AppError
from app.models import (AnalysisResult, Chart, DatasetVersion, Evidence, PatentApplication, PatentPublication,
                        Project, ResearchRun, RunStep, SemanticCache, SemanticMembership, new_id)
from app.scope_members import require_analysis_scope, scope_ids


HYBRID_CHECKPOINT_PREFIX = "semantic_hybrid_v1_"
HOST_TAXONOMY_CHECKPOINT_PREFIX = "host_semantic_taxonomy_"


def semantic_records(session, statement):
    """Read the fields needed for internal classification, statistics and saved citations."""
    patent = PatentApplication
    selected = statement.with_only_columns(
        patent.id, patent.dataset_version_id, patent.application_number, patent.application_date,
        patent.title, patent.abstract, patent.applicants, patent.ipc_codes, patent.countries,
        patent.source_sheet, patent.source_row, patent.raw_record["_geo"].label("geo"))
    for row in session.execute(selected.execution_options(yield_per=256)).mappings():
        values = dict(row)
        geo = values.pop("geo")
        yield PatentRecord(**values, raw_record={"_geo": geo} if geo else {})


def _cache_key(patent, model):
    return _digest({"text_sha256": _text_hash(patent), "model": model,
                    "model_options": getattr(get_settings(), "llm_extra_body", {}),
                    "prompt_version": prompt_version("semantic-extraction", PROMPT_VERSION), "schema_version": SCHEMA_VERSION})


def _extract_batch(ctx, patents, model):
    keys = {patent.id: _cache_key(patent, model) for patent in patents}
    with session_scope() as session:
        cached = {row.cache_key: row.extraction for row in session.scalars(select(SemanticCache).where(
            SemanticCache.cache_key.in_(keys.values())))}
    pending_by_key = {}
    for patent in patents:
        if keys[patent.id] not in cached:
            pending_by_key.setdefault(keys[patent.id], patent)
    pending = list(pending_by_key.values())
    if pending:
        by_id = extract_records(pending, model_provider.chat)
        with session_scope() as session:
            for patent in pending:
                extraction = _valid_extraction(patent, by_id[patent.id])
                key = keys[patent.id]
                saved = session.scalar(insert(SemanticCache).values(
                    id=new_id(), cache_key=key, text_sha256=_text_hash(patent), model=model,
                    prompt_version=prompt_version("semantic-extraction", PROMPT_VERSION), schema_version=SCHEMA_VERSION, extraction=extraction
                ).on_conflict_do_nothing(index_elements=[SemanticCache.cache_key]).returning(SemanticCache.extraction))
                cached[key] = saved if saved is not None else session.scalar(select(SemanticCache.extraction).where(SemanticCache.cache_key == key))
            ctx.guard(session)
    return {"records": {patent.id: {**cached[keys[patent.id]], "cache_key": keys[patent.id]} for patent in patents},
            "cached_count": len(patents) - len(pending)}


def _taxonomy(ctx, extractions, generate_callable=None, *, fresh=False):
    version = prompt_version("semantic-taxonomy", TAXONOMY_PROMPT_VERSION)
    labels = taxonomy_labels(extractions)
    if not any(labels.values()):
        return {"version": _digest(labels), "themes": {dimension: [] for dimension in DIMENSIONS}, "mapping": {}}
    model = get_settings().llm_model
    examples = taxonomy_examples(extractions)
    labels_hash = _digest([labels, examples])
    cache_key = _digest({"labels_hash": labels_hash, "model": model,
                        "model_options": getattr(get_settings(), "llm_extra_body", {}),
                        "prompt_version": version, "schema_version": SCHEMA_VERSION})
    with session_scope() as session:
        cached = None if fresh else session.scalar(select(SemanticCache).where(SemanticCache.cache_key == cache_key))
        if cached:
            return cached.extraction
    dimension_keys = {dimension: _digest({"labels": values, "quotes": examples[dimension], "model": model, "dimension": dimension,
        "model_options": getattr(get_settings(), "llm_extra_body", {}), "prompt_version": version,
        "schema_version": SCHEMA_VERSION}) for dimension, values in labels.items()}
    with session_scope() as session:
        dimension_cache = {} if fresh else {row.cache_key: row.extraction for row in session.scalars(select(SemanticCache).where(
            SemanticCache.cache_key.in_(dimension_keys.values())))}
    results = {dimension: dimension_cache[key] for dimension, key in dimension_keys.items() if key in dimension_cache}

    def request(dimension):
        return group_dimension(dimension, labels, generate_callable or model_provider.chat, examples[dimension])

    errors = []
    with ThreadPoolExecutor(max_workers=get_settings().semantic_taxonomy_concurrency) as executor:
        futures = {executor.submit(request, dimension): dimension for dimension in DIMENSIONS if dimension not in results}
        for future in as_completed(futures):
            dimension = futures[future]
            try:
                result = future.result()
            except AppError as exc:
                errors.append(exc)
                continue
            if fresh:
                results[dimension] = result
                ctx.emit("analysis.progress", {"stage": "taxonomy", "completed_dimensions": len(results),
                                               "total_dimensions": len(DIMENSIONS), "dimension": dimension})
                continue
            # Each successful dimension survives failures in the other dimensions. Writes stay on the caller thread.
            with session_scope() as session:
                key = dimension_keys[dimension]
                saved = session.scalar(insert(SemanticCache).values(id=new_id(), cache_key=key, text_sha256=_digest(labels[dimension]),
                        model=model, prompt_version=f"{version}-{dimension}", schema_version=SCHEMA_VERSION,
                        extraction=result).on_conflict_do_nothing(index_elements=[SemanticCache.cache_key]).returning(SemanticCache.extraction))
                results[dimension] = saved if saved is not None else session.scalar(select(SemanticCache.extraction).where(SemanticCache.cache_key == key))
                ctx.guard(session)
            ctx.emit("analysis.progress", {"stage": "taxonomy", "completed_dimensions": len(results), "total_dimensions": 3,
                                           "dimension": dimension})
    if errors:
        raise errors[0]
    taxonomy = assemble_taxonomy(labels, results)
    if fresh:
        return taxonomy
    with session_scope() as session:
        saved = session.scalar(insert(SemanticCache).values(id=new_id(), cache_key=cache_key, text_sha256=labels_hash,
                        model=model, prompt_version=version, schema_version=SCHEMA_VERSION, extraction=taxonomy)
                        .on_conflict_do_nothing(index_elements=[SemanticCache.cache_key]).returning(SemanticCache.extraction))
        taxonomy = saved if saved is not None else session.scalar(select(SemanticCache.extraction).where(SemanticCache.cache_key == cache_key))
        ctx.guard(session)
    return taxonomy


def _statistics(patents, publications, versions):
    result = compute_statistics(patents, publications, versions)
    return result["summary"], result["selections"]


def hybrid_assignments(ctx, patents, extractions, taxonomy, generate):
    """Save a completed hybrid review in bounded, ordered checkpoint chunks."""
    settings = get_settings()
    digest = _digest({"source": classification_source(patents), "extractions": extractions, "taxonomy": taxonomy,
                      "embedding_model": settings.embedding_model, "llm_model": settings.llm_model,
                      "llm_extra_body": settings.llm_extra_body}, stream=True)[:24]
    prefix = HYBRID_CHECKPOINT_PREFIX + digest

    def chunk_key(generation, index):
        return f"{prefix}_{generation}_{index:06d}"

    def review():
        from app.hybrid_classification import resolve

        final_taxonomy = dict(taxonomy)
        assignments = resolve(ctx, patents, final_taxonomy, _assign(extractions, final_taxonomy), generate)
        # An incomplete generation is never combined with a later model run.
        # The manifest is committed only after every chunk has succeeded.
        generation = new_id().replace("-", "")
        items = iter(assignments.items())
        chunk_count = 0
        while batch := list(islice(items, 200)):
            ctx.step(chunk_key(generation, chunk_count), lambda: {"rows": batch})
            chunk_count += 1
        return {"source_run_id": ctx.run_id, "generation": generation, "chunk_count": chunk_count,
                "assignment_count": len(assignments), "hybrid": final_taxonomy.get("hybrid")}

    manifest = ctx.step(prefix + "_manifest", review)
    keys = [chunk_key(manifest["generation"], index) for index in range(manifest["chunk_count"])]
    assignments = {}
    with session_scope() as session:
        ctx.guard(session, lock=False)
        source = session.execute(select(ResearchRun.project_id, ResearchRun.owner_id, ResearchRun.kind,
            ResearchRun.scope_version_id, ResearchRun.dataset_version_ids).where(
            ResearchRun.id == manifest["source_run_id"])).first()
        if (not source or source.owner_id != get_settings().dev_owner_id or source.project_id != ctx.project_id
                or source.kind != ctx.kind or source.scope_version_id != ctx.scope_version_id
                or source.dataset_version_ids != ctx.dataset_version_ids):
            raise AppError(409, "SEMANTIC_CHECKPOINT_INCOMPLETE", "语义复核检查点不属于当前冻结任务")
        rows = session.execute(select(RunStep.key, RunStep.result).where(
            RunStep.run_id == manifest["source_run_id"], RunStep.key.in_(keys), RunStep.status == "succeeded",
            RunStep.fingerprint == ctx.step_fingerprint()).order_by(RunStep.key).execution_options(yield_per=1))
        loaded = 0
        for row in rows:
            ctx.guard(session, lock=False)
            if row.key != keys[loaded] or not 0 < len(row.result["rows"]) <= 200:
                raise AppError(409, "SEMANTIC_CHECKPOINT_INCOMPLETE", "语义复核检查点缺少批次")
            for identifier, assignment in row.result["rows"]:
                if identifier in assignments:
                    raise AppError(409, "SEMANTIC_CHECKPOINT_INCOMPLETE", "语义复核检查点存在重复归属")
                assignments[identifier] = assignment
            loaded += 1
    if (loaded != len(keys) or len(assignments) != manifest["assignment_count"]
            or set(assignments) != {patent.id for patent in patents}):
        raise AppError(409, "SEMANTIC_CHECKPOINT_INCOMPLETE", "语义复核检查点覆盖不完整")
    if manifest["hybrid"] is not None:
        taxonomy = {**taxonomy, "hybrid": manifest["hybrid"]}
    return assignments, taxonomy


def _persist(ctx, patents, assignments, taxonomy, cached_count, revision_of_id=None):
    with session_scope() as session:
        retry_of_id = session.scalar(select(ResearchRun.retry_of_id).where(ResearchRun.id == ctx.run_id))
        run_ids = [ctx.run_id] + ([retry_of_id] if retry_of_id else [])
        selection_id = ctx.payload.get("explore_set_id")
        if revision_of_id:
            # A correction selects records to edit, not a new population to analyze.
            selection_id = session.scalar(select(AnalysisResult.summary["subset_id"].astext)
                                          .where(AnalysisResult.id == revision_of_id))
        existing = session.scalar(select(AnalysisResult).where(AnalysisResult.run_id.in_(run_ids)))
        if existing:
            require_analysis_scope(session, ctx.project_id, ctx.scope_version_id, ctx.dataset_version_ids,
                                   existing, selection_id=selection_id)
            return {**_analysis_result(session, existing), **existing.summary.get("semantic", {})}
        if ctx.payload.get("external_agent"):
            from app.agent_service import check_context
            check_context(session, ctx)
        publications = (dict(row) for row in session.execute(select(PatentPublication.application_id, PatentPublication.publication_number)
            .where(PatentPublication.application_id.in_([p.id for p in patents])).execution_options(yield_per=500)).mappings())
        versions = list(session.scalars(select(DatasetVersion).where(DatasetVersion.id.in_(ctx.dataset_version_ids))))
        source_model = get_settings().llm_model
        if revision_of_id:
            source_model = session.scalar(select(AnalysisResult.summary["semantic"]["model"].astext)
                                          .where(AnalysisResult.id == revision_of_id)) or ""
        if ctx.payload.get("external_agent"):
            source_model = ctx.payload["agent_model"]
        classification = {"source": classification_source(patents), "assignments": assignments, "taxonomy": taxonomy,
                          "coverage": {"cached_count": cached_count, "model": source_model}}
        draft = analysis_draft(patents, classification, versions, publications, include_row_details=False)
        draft["views"]["technology"]["data"]["_normalized_memberships"] = list(assignments)
        coverage = draft["summary"]["semantic"]
        if taxonomy.get("hybrid"):
            coverage["hybrid"] = taxonomy["hybrid"]
        if ctx.payload.get("external_agent"):
            coverage["agent"] = {"model": ctx.payload["agent_model"], "skill_version": ctx.payload["skill_version"]}
            if ctx.payload.get("extraction_source_run_id"):
                coverage["agent"].update(extraction_source_run_id=ctx.payload["extraction_source_run_id"],
                    extraction_model=ctx.payload["extraction_agent_model"])
        analysis = AnalysisResult(id=new_id(), project_id=ctx.project_id, run_id=ctx.run_id, scope_version_id=ctx.scope_version_id,
                                  dataset_version_ids=ctx.dataset_version_ids, patent_ids=draft["patent_ids"],
                                  summary=draft["summary"], revision_of_id=revision_of_id)
        total = require_analysis_scope(session, ctx.project_id, ctx.scope_version_id, ctx.dataset_version_ids,
                                       analysis, selection_id=selection_id)
        if set(assignments) != set(analysis.patent_ids):
            raise AppError(409, "ANALYSIS_MEMBERSHIP_INCOMPLETE", "语义分类没有完整覆盖已选申请")
        if selection_id:
            analysis.summary.update(subset_id=selection_id, scope_application_count=total)
        session.add(analysis)
        session.flush()
        members = ({"analysis_id": analysis.id, "application_id": application_id,
                    "taxonomy_version": taxonomy["version"], **row} for application_id, row in assignments.items())
        while batch := list(islice(members, 250)):
            # The analysis FK already holds KEY SHARE on this run. Use the
            # publishing transaction for the advisory check; fence at commit.
            ctx.guard(session, lock=False)
            session.execute(insert(SemanticMembership), batch)
        charts, identifiers = [], {}
        for content in draft["charts"]:
            if selection_id:
                content["data"]["title"] += f"（专题 {len(patents)} / {total} 件）"
                content["option"]["title"]["text"] = content["data"]["title"]
            chart = Chart(id=new_id(), project_id=ctx.project_id, analysis_id=analysis.id, kind=content["kind"],
                          option=content["option"], data=content["data"], selections=content["selections"],
                          provenance={**content["provenance"], "scope_version_id": ctx.scope_version_id,
                                      "dataset_version_ids": ctx.dataset_version_ids})
            session.add(chart)
            charts.append(chart)
            identifiers[content["id"]] = chart.id
        ensure_versions(session, charts)
        evidence_rows = iter(draft.pop("evidence"))
        while contents := list(islice(evidence_rows, 250)):
            batch = []
            for content in contents:
                evidence_id = new_id()
                identifiers[content["id"]] = evidence_id
                batch.append({"id": evidence_id, "project_id": ctx.project_id, "analysis_id": analysis.id,
                              "application_id": content["application_id"], "kind": content["kind"], "content": content["content"]})
            ctx.guard(session, lock=False)
            session.execute(insert(Evidence), batch)
        analysis.views = draft["views"]
        for view in analysis.views.values():
            view["chart_ids"] = [identifiers[value] for value in view["chart_ids"]]
            view["evidence_ids"] = [identifiers[value] for value in view["evidence_ids"]]
        if not selection_id:
            _update_analysis_context(session, ctx, analysis,
                                     ctx.payload["expected_current_analysis_id"] if revision_of_id else None)
        ctx.guard(session)
        session.flush()
        return {**_analysis_result(session, analysis), **coverage}


def analyze(ctx):
    settings = get_settings()
    if not settings.llm_enabled:
        raise AppError(503, "MODEL_NOT_CONFIGURED", "全量语义分析需要配置对话模型，可先运行统计分析")
    with session_scope() as session:
        project = session.get(Project, ctx.project_id)
        from app.exploration import task_filters
        statement = patent_search_statement(session, project, task_filters(session, ctx))
        patents = list(semantic_records(session, statement.order_by(PatentApplication.application_date.desc(), PatentApplication.id)))
    if not patents:
        raise AppError(422, "NO_SELECTED_PATENTS", "当前范围没有可分析的申请，请调整范围")
    extractions, cached_count = {}, 0
    for offset in range(0, len(patents), BATCH_SIZE):
        batch = patents[offset:offset + BATCH_SIZE]
        batch_fingerprint = _digest([_cache_key(patent, settings.llm_model) for patent in batch])[:16]
        ctx.check_cancelled()
        result = ctx.step(f"semantic_extract_{offset}_{batch_fingerprint}", lambda: _extract_batch(ctx, batch, settings.llm_model))
        extractions.update(result["records"])
        cached_count += result["cached_count"]
        ctx.emit("analysis.progress", {"processed_count": len(extractions), "total_count": len(patents),
                                       "cached_count": cached_count, "stage": "extract"})
    taxonomy = ctx.step("semantic_taxonomy_" + prompt_version("semantic-taxonomy", TAXONOMY_PROMPT_VERSION) + "_" +
                        _digest(extractions, stream=True)[:16], lambda: _taxonomy(ctx, extractions))
    assignments, taxonomy = hybrid_assignments(ctx, patents, extractions, taxonomy, model_provider.chat)
    del extractions
    result = ctx.step("persist_semantic_analysis", lambda: _persist(ctx, patents, assignments, taxonomy, cached_count))
    ctx.emit("analysis.ready", result)
    return result


def revise_analysis(ctx):
    with session_scope() as session:
        technology = AnalysisResult.views["technology"]["data"]
        base = session.execute(select(AnalysisResult.id, AnalysisResult.project_id, AnalysisResult.scope_version_id,
            AnalysisResult.dataset_version_ids, AnalysisResult.patent_ids, technology["classification"].astext.label("classification"),
            technology["taxonomy"].label("taxonomy"), technology["taxonomy_version"].astext.label("taxonomy_version"),
            technology["unmapped_labels"].label("unmapped_labels"), technology["_normalized_memberships"].label("membership_order"),
            AnalysisResult.summary["semantic"]["cached_count"].as_integer().label("cached_count"))
            .where(AnalysisResult.id == ctx.payload["base_analysis_id"])).first()
        if not base or base.project_id != ctx.project_id:
            raise AppError(404, "ANALYSIS_NOT_FOUND", "分析不存在")
        if base.scope_version_id != ctx.scope_version_id or base.dataset_version_ids != ctx.dataset_version_ids:
            raise AppError(409, "ANALYSIS_SNAPSHOT_MISMATCH", "原分类版本与本次研究范围不一致")
        if not set(base.patent_ids) <= scope_ids(session, ctx.project_id, ctx.scope_version_id, ctx.dataset_version_ids):
            raise AppError(409, "ANALYSIS_SNAPSHOT_MISMATCH", "原分类含研究范围外的申请")
        if base.classification != "semantic":
            raise AppError(409, "SEMANTIC_ANALYSIS_REQUIRED", "只有完成语义分类的分析才能纠正归属")
        themes = base.taxonomy
        taxonomy = {"version": base.taxonomy_version, "themes": themes, "mapping": {},
                    "unmapped_labels": base.unmapped_labels or {}}
        assignments = {row.application_id: {"status": row.status, "assignment": row.assignment} for row in session.execute(
            select(SemanticMembership.application_id, SemanticMembership.status, SemanticMembership.assignment)
            .where(SemanticMembership.analysis_id == base.id).execution_options(yield_per=250))}
        if set(assignments) != set(base.patent_ids) or (base.membership_order is not None
                and set(base.membership_order) != set(assignments)):
            raise AppError(409, "ANALYSIS_MEMBERSHIP_INCOMPLETE", "原分类与申请清单不一致")
        if base.membership_order is not None:
            assignments = {identifier: assignments[identifier] for identifier in base.membership_order}
        patents = list(semantic_records(session, select(PatentApplication).where(PatentApplication.id.in_(base.patent_ids))
                                       .order_by(PatentApplication.application_date.desc(), PatentApplication.id)))
    for correction in ctx.payload["corrections"]:
        application_id, dimension = correction["application_id"], correction["dimension"]
        if application_id not in assignments or dimension not in DIMENSIONS:
            raise AppError(422, "INVALID_CLASSIFICATION_CORRECTION", "纠正目标不属于指定分析")
        known = {theme["id"] for theme in themes[dimension]}
        if set(correction["theme_ids"]) - known:
            raise AppError(422, "INVALID_THEME", "纠正主题不属于该分析的分类体系")
        row = assignments[application_id]
        row["assignment"][dimension] = list(dict.fromkeys(correction["theme_ids"]))
        row["assignment"]["review_reasons"] = [reason for reason in row["assignment"]["review_reasons"]
                                                    if not reason.startswith(dimension + ":")]
        if not correction["theme_ids"]:
            row["assignment"]["review_reasons"].append(dimension + ":user_unclassified")
        row["assignment"]["evidence"] = [evidence for evidence in row["assignment"]["evidence"] if evidence["dimension"] != dimension]
        if "unmapped_evidence" in row["assignment"]:
            row["assignment"]["unmapped_evidence"] = [item for item in row["assignment"]["unmapped_evidence"]
                                                       if item["dimension"] != dimension]
        row["assignment"].setdefault("corrections", []).append({"dimension": dimension, "theme_ids": correction["theme_ids"],
                                                                "source": "user", "base_analysis_id": base.id})
        row["status"] = "review" if row["assignment"]["review_reasons"] else "classified"
    result = ctx.step("persist_analysis_correction", lambda: _persist(ctx, patents, assignments, taxonomy,
                     base.cached_count or 0, revision_of_id=base.id))
    ctx.emit("analysis.ready", result)
    return result
