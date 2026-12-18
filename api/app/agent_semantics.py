"""Bounded host-model batches without replaying raw patents through the chat loop."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Lock

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import model_provider
from app.agent_service import _extractions, _records, _save_step, _steps, check_context
from app.config import get_settings
from app.db import session_scope
from app.models import ResearchRun, SemanticCache, new_id
from app.semantic_service import _cache_key, _persist, _taxonomy
from patentcompass_agent import prompt_version
from patentcompass_core import semantics
from patentcompass_core.contracts import PatentRecord
from patentcompass_core.retrieval import text_hash


def analyze(ctx):
    model = get_settings().llm_model
    with session_scope() as session:
        check_context(session, ctx)
        run = ctx.guard(session)
        patents = [PatentRecord.model_validate(row) for row in _records(session, run)]
        fresh = run.payload.get("fresh_classification", False)
        completed = _steps(session, run, "agent_batch_")
        # A cancelled chat can leave useful, evidence-checked batches. Only reuse
        # exactly the same frozen inputs, host model and extraction Skill.
        previous = [] if fresh else session.scalars(select(ResearchRun).where(
            ResearchRun.project_id == ctx.project_id, ResearchRun.owner_id == run.owner_id,
            ResearchRun.kind == "agent_analysis", ResearchRun.id != run.id,
            ResearchRun.scope_version_id == run.scope_version_id,
            ResearchRun.status.in_(["succeeded", "failed", "cancelled"]))
            .order_by(ResearchRun.created_at.desc()).limit(20)).all()
        for old in previous:
            if (old.dataset_version_ids == run.dataset_version_ids and all(
                    old.payload.get(key) == run.payload.get(key) for key in ("sources", "agent_model", "skill_version"))
                    and old.payload.get("extraction_prompt_version", semantics.PROMPT_VERSION)
                    == prompt_version("semantic-extraction", semantics.PROMPT_VERSION)):
                for key, value in _steps(session, old, "agent_batch_").items():
                    completed.setdefault(key, value)
        keys = {row.id: _cache_key(row, model) for row in patents}
        cached = {} if fresh else {row.cache_key: row.extraction for row in session.scalars(select(SemanticCache).where(
            SemanticCache.cache_key.in_(set(keys.values()))))}
        for batch in completed.values():
            for identifier, extraction in batch.items():
                cached.setdefault(keys[identifier], extraction)

    cached_count = sum(keys[row.id] in cached for row in patents)
    pending = list({keys[row.id]: row for row in patents if keys[row.id] not in cached}.values())
    chunks = iter([pending[offset:offset + 10] for offset in range(0, len(pending), 10)])
    saved = set()
    metrics = {"mode": "parallel", "fresh_classification": fresh, "concurrency": 4, "model_requests": 0, "usage": {}}
    metrics_lock = Lock()

    def generate(messages, tools=None):
        with metrics_lock:
            metrics["model_requests"] += 1
        response = model_provider.chat(messages, tools)
        with metrics_lock:
            for key, value in response.get("usage", {}).items():
                if isinstance(value, (int, float)):
                    metrics["usage"][key] = metrics["usage"].get(key, 0) + value
        return response

    def checkpoint():
        with session_scope() as session:
            run = ctx.guard(session)
            for index in range(0, len(patents), semantics.BATCH_SIZE):
                key = f"agent_batch_{index // semantics.BATCH_SIZE}"
                batch = patents[index:index + semantics.BATCH_SIZE]
                if key not in saved and all(keys[row.id] in cached for row in batch):
                    _save_step(session, run, key, completed.get(key) or {row.id: cached[keys[row.id]] for row in batch})
                    saved.add(key)
        processed = sum(keys[row.id] in cached for row in patents)
        ctx.emit("analysis.progress", {"stage": "extract", "processed_count": processed,
            "total_count": len(patents), "cached_count": cached_count, "concurrency": 4})

    checkpoint()
    executor = ThreadPoolExecutor(max_workers=4)
    futures, failure = {}, None

    def schedule():
        batch = next(chunks, None)
        if batch:
            ctx.check_cancelled()
            futures[executor.submit(semantics.extract_records, batch, generate)] = batch

    try:
        for _ in range(4):
            schedule()
        while futures:
            ctx.check_cancelled()
            ready, _ = wait(futures, timeout=.5, return_when=FIRST_COMPLETED)
            for future in ready:
                batch = futures.pop(future)
                try:
                    result = future.result()
                except Exception as error:
                    failure = error
                    continue
                # The executor performs model IO only. All DB writes, evidence
                # validation and cancellation checks stay on this caller thread.
                with session_scope() as session:
                    ctx.guard(session)
                    for row in batch:
                        extraction = semantics.validate_extraction(row, result[row.id])
                        key = keys[row.id]
                        if fresh:
                            cached[key] = extraction
                            continue
                        session.execute(insert(SemanticCache).values(id=new_id(), cache_key=key,
                            text_sha256=text_hash(row), model=model, schema_version=semantics.SCHEMA_VERSION,
                            prompt_version=prompt_version("semantic-extraction", semantics.PROMPT_VERSION),
                            extraction=extraction).on_conflict_do_nothing(index_elements=[SemanticCache.cache_key]))
                        cached[key] = session.scalar(select(SemanticCache.extraction).where(SemanticCache.cache_key == key))
                checkpoint()
            if failure is None:
                for _ in ready:
                    schedule()
        if failure:
            raise failure
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    with session_scope() as session:
        extractions = _extractions(session, ctx.guard(session))
    from app.hybrid_classification import resolve
    taxonomy = _taxonomy(ctx, extractions, generate, fresh=fresh)
    assignments = resolve(ctx, patents, taxonomy, semantics.assign_themes(extractions, taxonomy), generate)
    metrics["hybrid"] = taxonomy.get("hybrid")
    with session_scope() as session:
        run = ctx.guard(session)
        for dimension in semantics.DIMENSIONS:
            _save_step(session, run, "agent_taxonomy_" + dimension, {
                "themes": taxonomy["themes"][dimension],
                "mapping": {key: value for key, value in taxonomy["mapping"].items() if key.startswith(dimension + ":")},
                "unmapped_labels": taxonomy.get("unmapped_labels", {}).get(dimension, [])})
    result = ctx.step("persist_agent_analysis", lambda: _persist(ctx, patents,
        assignments, taxonomy, cached_count))
    return {**result, "execution": metrics}
