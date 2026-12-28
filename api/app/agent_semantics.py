"""Bounded host-model batches without replaying raw patents through the chat loop."""

from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Lock

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import model_provider
from app.agent_service import _extractions, _records, _save_step, _step_rows, _steps, check_context
from app.config import get_settings
from app.db import session_scope
from app.models import ResearchRun, SemanticCache, new_id
from app.semantic_service import HOST_TAXONOMY_CHECKPOINT_PREFIX, _cache_key, _persist, _taxonomy, hybrid_assignments
from patentcompass_agent import prompt_version
from patentcompass_core import semantics
from patentcompass_core.retrieval import text_hash


def analyze(ctx):
    settings = get_settings()
    model = settings.llm_model
    concurrency = settings.semantic_extraction_concurrency
    with session_scope() as session:
        check_context(session, ctx)
        run = ctx.guard(session)
        patents = _records(session, run)
        fresh = run.payload.get("fresh_classification", False)
        completed = _steps(session, run, "agent_batch_")
        # A cancelled chat can leave useful, evidence-checked batches. Only reuse
        # exactly the same frozen inputs, host model and extraction Skill.
        previous = [] if fresh else session.execute(select(ResearchRun.id, ResearchRun.dataset_version_ids,
            ResearchRun.payload["sources"].label("sources"), ResearchRun.payload["agent_model"].label("agent_model"),
            ResearchRun.payload["skill_version"].label("skill_version"),
            ResearchRun.payload["extraction_prompt_version"].label("extraction_prompt_version")).where(
            ResearchRun.project_id == ctx.project_id, ResearchRun.owner_id == run.owner_id,
            ResearchRun.kind == "agent_analysis", ResearchRun.id != run.id,
            ResearchRun.scope_version_id == run.scope_version_id,
            ResearchRun.status.in_(["succeeded", "failed", "cancelled"]))
            .order_by(ResearchRun.created_at.desc()).limit(20).execution_options(yield_per=1))
        for old in previous:
            if (old.dataset_version_ids == run.dataset_version_ids and all(
                    getattr(old, key) == run.payload.get(key) for key in ("sources", "agent_model", "skill_version"))
                    and (old.extraction_prompt_version or semantics.PROMPT_VERSION)
                    == prompt_version("semantic-extraction", semantics.PROMPT_VERSION)):
                for key, value in _step_rows(session, old, "agent_batch_"):
                    completed.setdefault(key, value)
        keys = {row.id: _cache_key(row, model) for row in patents}
        cached = {} if fresh else {row.cache_key: row.extraction for row in session.execute(
            select(SemanticCache.cache_key, SemanticCache.extraction)
            .where(SemanticCache.cache_key.in_(set(keys.values()))).execution_options(yield_per=256))}
        for batch in completed.values():
            for identifier, extraction in batch.items():
                cached.setdefault(keys[identifier], extraction)

    cached_count = sum(keys[row.id] in cached for row in patents)
    pending = list({keys[row.id]: row for row in patents if keys[row.id] not in cached}.values())
    chunks = (pending[offset:offset + 10] for offset in range(0, len(pending), 10))
    batches = [patents[index:index + semantics.BATCH_SIZE] for index in range(0, len(patents), semantics.BATCH_SIZE)]
    key_counts = Counter(keys.values())
    waiting_by_key = defaultdict(list)
    missing_counts = []
    ready_batches = []
    for index, batch in enumerate(batches):
        missing = {keys[row.id] for row in batch if keys[row.id] not in cached}
        missing_counts.append(len(missing))
        if not missing:
            ready_batches.append(index)
        for key in missing:
            waiting_by_key[key].append(index)
    processed = cached_count
    metrics = {"mode": "parallel", "fresh_classification": fresh, "concurrency": concurrency, "model_requests": 0, "usage": {}}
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
            for index in sorted(ready_batches):
                key = f"agent_batch_{index}"
                _save_step(session, run, key, completed.get(key) or {row.id: cached[keys[row.id]] for row in batches[index]})
        ready_batches.clear()
        ctx.emit("analysis.progress", {"stage": "extract", "processed_count": processed,
            "total_count": len(patents), "cached_count": cached_count, "concurrency": concurrency})

    checkpoint()
    executor = ThreadPoolExecutor(max_workers=concurrency)
    futures, failure = {}, None

    def schedule():
        batch = next(chunks, None)
        if batch:
            ctx.check_cancelled()
            futures[executor.submit(semantics.extract_records, batch, generate)] = batch

    try:
        for _ in range(concurrency):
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
                        else:
                            session.execute(insert(SemanticCache).values(id=new_id(), cache_key=key,
                                text_sha256=text_hash(row), model=model, schema_version=semantics.SCHEMA_VERSION,
                                prompt_version=prompt_version("semantic-extraction", semantics.PROMPT_VERSION),
                                extraction=extraction).on_conflict_do_nothing(index_elements=[SemanticCache.cache_key]))
                            cached[key] = session.scalar(select(SemanticCache.extraction).where(SemanticCache.cache_key == key))
                        processed += key_counts[key]
                        for index in waiting_by_key.pop(key):
                            missing_counts[index] -= 1
                            if not missing_counts[index]:
                                ready_batches.append(index)
                checkpoint()
            if failure is None:
                for _ in ready:
                    schedule()
        if failure:
            raise failure
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    # Reload the exact per-record saved assignments only after releasing the
    # deduplicated extraction cache and prior checkpoint lookups.
    cached.clear()
    completed.clear()
    pending.clear()
    batches.clear()
    with session_scope() as session:
        extractions = _extractions(session, ctx.guard(session))
    taxonomy = ctx.step(HOST_TAXONOMY_CHECKPOINT_PREFIX + prompt_version("semantic-taxonomy", semantics.TAXONOMY_PROMPT_VERSION) +
                        "_" + semantics._digest(extractions, stream=True)[:16],
                        lambda: _taxonomy(ctx, extractions, generate, fresh=fresh))
    assignments, taxonomy = hybrid_assignments(ctx, patents, extractions, taxonomy, generate)
    del extractions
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
