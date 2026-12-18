"""Automatic routing never changes the frozen scope or invents total counts."""
import pytest

from patentcompass_core.contracts import CapabilityError
from patentcompass_core.retrieval import combine_search_results, search_patents
from test_portable_agent import source


def test_auto_identifiers_use_fields_and_questions_use_hybrid():
    from patentcompass_core.retrieval import resolve_search

    assert resolve_search({"mode": "auto", "q": "CN202111632392.X"})[2] == {"application_number": "CN202111632392.X"}
    rows = [{"id": "a", "application_number": "CN202410012345.6", "title": "Camera landing", "ipc_codes": ["G06N3/00"]},
            {"id": "b", "application_number": "CN202410098765.4", "title": "Other"}]
    exact = search_patents(rows, {"mode": "auto", "q": "CN202410012345.6"})
    assert exact["mode"] == "field" and [row["id"] for row in exact["items"]] == ["a"]
    ipc = search_patents(rows, {"mode": "auto", "q": "G06N3/00"})
    assert ipc["mode"] == "field" and ipc["candidate_count"] == 1
    question = search_patents(rows, {"mode": "auto", "q": "How does vision guide a landing?"},
        embeddings={"a": [1., 0.], "b": [0., 1.]}, query_vector=[1., 0.])
    assert question["mode"] == "hybrid" and question["items"][0]["id"] == "a"
    assert question["scope_application_count"] == 2


def test_auto_fallback_is_explicit_but_selected_semantic_mode_still_fails():
    rows = [{"id": "a", "title": "drone landing"}, {"id": "b", "title": "camera"}]
    found = search_patents(rows, {"mode": "auto", "q": "哪些专利涉及无人机降落？"}, scope_filters={"q": "landing"})
    assert found["requested_mode"] == "auto" and found["mode"] == "keywords"
    assert found["fallback_reason"] == "EMBEDDING_INDEX_NOT_READY"
    assert found["scope_application_count"] == 1 and found["candidate_count"] == 1
    with pytest.raises(CapabilityError, match="索引"):
        search_patents(rows, {"mode": "semantic", "q": "landing"}, query_vector=[1., 0.])


def test_multiple_queries_fuse_ranks_and_deduplicate():
    items, scores = combine_search_results([
        {"items": [{"id": "a"}, {"id": "b"}]}, {"items": [{"id": "b"}, {"id": "c"}]}])
    assert [row["id"] for row in items] == ["b", "a", "c"]
    assert scores["b"] > scores["a"]


def test_missing_index_is_queued_once_and_auto_uses_it_after_completion(db_session, source, monkeypatch):
    from app import data_service, jobs
    from app.config import get_settings
    from app.models import ResearchRun
    settings = get_settings()
    for key, value in {"embedding_base_url": "https://controlled.invalid", "embedding_api_key": "test",
                       "embedding_model": "automatic-index-test"}.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(data_service, "embed", lambda texts: [[1., 0.] for _ in texts])
    first = data_service.search_patents(db_session, source, {"mode": "auto", "q": "camera"})
    second = data_service.search_patents(db_session, source, {"mode": "auto", "q": "camera"})
    assert first["mode"] == "keywords" and first["fallback_reason"] == "EMBEDDING_INDEX_NOT_READY"
    assert first["index_run_id"] == second["index_run_id"]
    queued = db_session.get(ResearchRun, first["index_run_id"])
    assert queued.dataset_version_ids == [source.dataset_version_id]
    jobs.execute_run(queued.id)
    db_session.expire_all()
    assert db_session.get(ResearchRun, queued.id).status == "succeeded"
    found = data_service.search_patents(db_session, source, {"mode": "auto", "q": "camera"})
    assert found["mode"] == "hybrid" and found["fallback_reason"] is None
