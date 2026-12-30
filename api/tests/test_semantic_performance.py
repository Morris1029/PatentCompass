import json
from datetime import date
from math import ceil
from threading import Barrier, Lock
import time

import pytest
from sqlalchemy import select

from app import agent_runtime, agent_semantics, agent_service, jobs, model_provider
from app.config import get_settings
from app.errors import AppError
from app.models import PatentApplication, ResearchRun, RunStep, SemanticCache
from patentcompass_agent import prompt_version
from patentcompass_core.retrieval import text_hash
from patentcompass_core.semantics import PROMPT_VERSION
from test_agent_runtime import client, Director, _plan
from test_portable_agent import source, extraction


def managed_context(db_session, source, context_factory, fresh=False):
    db_session.flush()
    db_session.expire_all()
    rows = agent_service._execute(db_session, "get_agent_context",
        agent_service.inputs.ProjectRef(project_id=source.id))["context"]
    from app.data_service import search_patents
    patents = search_patents(db_session, source, {"scope_version_id": source.scope_version_id,
        "dataset_version_ids": [source.dataset_version_id]})["items"]
    return context_factory(source, "agent_analysis", {"external_agent": True, "semantic_execution": "parallel",
        "fresh_classification": fresh,
        "extraction_prompt_version": prompt_version("semantic-extraction", PROMPT_VERSION),
        "agent_model": get_settings().llm_model, "skill_version": "1", "expected_revision": rows["revision"],
        "expected_analysis_id": rows["analysis_id"],
        "sources": [{"id": row.id, "sha256": text_hash(row)} for row in patents]})


def add_distinct(db_session, source, count):
    for index in range(count):
        db_session.add(PatentApplication(dataset_version_id=source.dataset_version_id,
            application_number=f"PERF-{index}", application_date=date(2024, 1, 1), title=f"Camera landing {index}",
            abstract=f"A camera supports autonomous landing on a moving platform. Variant {index}.",
            applicants=["A"], ipc_codes=["G01"], countries=["CN"], source_sheet="Sample", source_row=index + 4))
    db_session.flush()
    from conftest import freeze_sample
    freeze_sample(db_session, source)


def model_response(messages):
    assert len(messages) == 2
    payload = json.loads(messages[-1]["content"])
    if "records" in payload:
        assert len(payload["records"]) <= 10
        return {"content": json.dumps({"records": extraction(payload)}),
                "usage": {"input_tokens": 100, "output_tokens": 50}}
    return {"content": json.dumps({dimension: [{"label": dimension, "members": [row["id"] for row in labels]}]
                                   for dimension, labels in payload.items()})}


@pytest.mark.parametrize("concurrency", [4, 2])
def test_parallel_batches_are_bounded_deduplicated_and_cached(db_session, source, context_factory, monkeypatch, concurrency):
    monkeypatch.setattr(get_settings(), "llm_model", "performance-host")
    monkeypatch.setattr(get_settings(), "semantic_extraction_concurrency", concurrency)
    add_distinct(db_session, source, 48)
    barrier, lock = Barrier(concurrency), Lock()
    activity = {"active": 0, "peak": 0, "calls": 0}

    def chat(messages, tools=None):
        is_batch = "records" in json.loads(messages[-1]["content"])
        if is_batch:
            with lock:
                activity["calls"] += 1
                number = activity["calls"]
                activity["active"] += 1
                activity["peak"] = max(activity["peak"], activity["active"])
            if number <= concurrency:
                barrier.wait(timeout=5)
            time.sleep(.01)
        result = model_response(messages)
        if is_batch:
            with lock:
                activity["active"] -= 1
        return result

    monkeypatch.setattr(model_provider, "chat", chat)
    first = agent_semantics.analyze(managed_context(db_session, source, context_factory))
    assert first["processed_count"] == first["classified_count"] == 50
    assert activity["peak"] == concurrency
    assert first["execution"]["concurrency"] == concurrency
    assert activity["calls"] == ceil(49 / 10)  # The original two rows share the same raw text.
    assert first["execution"]["model_requests"] == activity["calls"] + 3
    assert first["execution"]["usage"]["input_tokens"] == 500
    second = agent_semantics.analyze(managed_context(db_session, source, context_factory))
    assert second["cached_count"] == 50
    assert second["execution"]["model_requests"] == 0
    uncached = agent_semantics.analyze(managed_context(db_session, source, context_factory, fresh=True))
    assert uncached["cached_count"] == 0
    assert uncached["execution"]["fresh_classification"] is True
    assert uncached["execution"]["model_requests"] == first["execution"]["model_requests"]


def test_cancelled_manual_checkpoints_are_reused_without_repeating_generation(db_session, source, context_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_model", "performance-host")
    old = managed_context(db_session, source, context_factory)
    old_run = db_session.get(ResearchRun, old.run_id)
    rows = agent_service._records(db_session, old_run)
    raw = {"records": [{"id": row.id, "abstract": row.abstract} for row in rows]}
    from patentcompass_core.semantics import validate_extraction
    by_id = {item["id"]: item for item in extraction(raw)}
    agent_service._save_step(db_session, old_run, "agent_batch_0", {
        row.id: validate_extraction(row, by_id[row.id]) for row in rows})
    old_run.status = "cancelled"
    db_session.flush()
    calls = []

    def chat(messages, tools=None):
        calls.append(json.loads(messages[-1]["content"]))
        return model_response(messages)

    monkeypatch.setattr(model_provider, "chat", chat)
    result = agent_semantics.analyze(managed_context(db_session, source, context_factory))
    assert result["cached_count"] == 2
    assert not any("records" in payload for payload in calls)
    assert len(calls) == 3


def test_batch_failure_preserves_other_completed_work_for_retry(db_session, source, context_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_model", "performance-host")
    add_distinct(db_session, source, 38)
    lock, calls = Lock(), []

    def failing(messages, tools=None):
        with lock:
            calls.append(messages)
            number = len(calls)
        if number == 1:
            raise AppError(502, "MODEL_REQUEST_FAILED", "controlled failure")
        time.sleep(.03)
        return model_response(messages)

    monkeypatch.setattr(model_provider, "chat", failing)
    old = managed_context(db_session, source, context_factory)
    with pytest.raises(AppError, match="controlled failure"):
        agent_semantics.analyze(old)
    assert len(calls) == 4
    assert len(list(db_session.scalars(select(SemanticCache)))) == 29
    db_session.get(ResearchRun, old.run_id).status = "failed"
    monkeypatch.setattr(model_provider, "chat", lambda messages, tools=None: model_response(messages))
    result = agent_semantics.analyze(managed_context(db_session, source, context_factory))
    assert result["processed_count"] == 40
    assert result["execution"]["model_requests"] == 4  # Only one missing chunk, then three taxonomy dimensions.


def test_cancellation_stops_scheduling_more_than_inflight_requests(db_session, source, context_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_model", "performance-host")
    add_distinct(db_session, source, 80)
    ctx = managed_context(db_session, source, context_factory)
    checks, calls = [], []

    def check():
        checks.append(True)
        if len(checks) > 4:
            raise jobs.Cancelled()

    def chat(messages, tools=None):
        calls.append(True)
        return model_response(messages)

    monkeypatch.setattr(ctx, "check_cancelled", check)
    monkeypatch.setattr(model_provider, "chat", chat)
    with pytest.raises(jobs.Cancelled):
        agent_semantics.analyze(ctx)
    assert len(calls) <= 4
    assert not list(db_session.scalars(select(RunStep).where(RunStep.run_id == ctx.run_id)))


@pytest.mark.parametrize("selected", ["off", "full"])
def test_automatic_depth_does_not_silently_start_full_analysis(client, db_session, source, monkeypatch, selected):
    def script():
        yield "load_agent_skill", {"name": "patent-semantic-analysis"}
        prepared = yield "prepare_agent_action", _plan("analyze", semantic_mode="full")
        assert prepared["plan"]["semantic_mode"] == selected
        current = yield "get_agent_context", {"request": {"project_id": source.id}}
        request = {"project_id": source.id, "expected_revision": current["context"]["revision"]}
        if selected == "full":
            task = yield "start_semantic_analysis", {"request": {**request,
                "agent_model": "controlled-host", "skill_version": "1"}, "idempotency_key": "full"}
        else:
            task = yield "start_agent_task", {"request": {**request, "action": "analyze"}, "idempotency_key": "quick"}
        value = yield "get_run", {"run_id": task["run_id"]}
        assert value["status"] == "succeeded", value
        return "已按选择完成分析。"

    director = Director(script())
    monkeypatch.setattr(model_provider, "stream_chat", director)
    sent = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {
        "content": "分析专利方向", "action": "auto", "semantic_mode": "auto"}}).json()
    jobs.execute_run(sent["run_id"])
    run = client.get(f"/api/runs/{sent['run_id']}").json()
    assert run["status"] == "waiting_input"
    assert run["input_request"]["kind"] == "semantic_analysis_confirmation"
    assert run["input_request"]["total_count"] == 2
    assert not list(db_session.scalars(select(ResearchRun).where(ResearchRun.kind == "agent_analysis")))
    confirmed = client.post(f"/api/runs/{sent['run_id']}/inputs", json={
        "input_request_id": run["input_request"]["id"], "values": {"confirmed": True, "semantic_mode": selected}})
    assert confirmed.status_code == 202
    # Resume the persisted tool call without asking another model to regenerate it.
    ctx = db_session.get(ResearchRun, sent["run_id"])
    assert ctx.payload["semantic_decision"]["mode"] == selected
    jobs.execute_run(sent["run_id"])
    final = client.get(f"/api/runs/{sent['run_id']}").json()
    assert final["status"] == "succeeded", final.get("error")
    assert final["plan"]["semantic_mode"] == selected
    assert "get_semantic_batch" not in {item["function"]["name"] for item in agent_runtime.definitions()}
