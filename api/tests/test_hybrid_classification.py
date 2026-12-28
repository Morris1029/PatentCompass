import json
from types import SimpleNamespace

import pytest

from app import hybrid_classification as hybrid
from patentcompass_core.charts import theme_snapshot
from patentcompass_core.contracts import PatentRecord


def patent(key):
    return PatentRecord(id=key, title="薄膜清洗设备", abstract="采用超声振动去除表面颗粒。", ipc_codes=["H01L21/00"])


def test_hybrid_executor_only_submits_the_configured_window():
    from concurrent.futures import Future

    submitted = []

    class Executor:
        def submit(self, callback, value):
            submitted.append(value)
            future = Future()
            future.set_result(callback(value))
            return future

    results = hybrid._bounded_map(Executor(), lambda value: value * 2, range(10), 2)
    assert next(results) == 0
    assert submitted == [0, 1]
    assert next(results) == 2
    assert submitted == [0, 1, 2]
    assert list(results) == [value * 2 for value in range(2, 10)]


def test_cluster_requires_mutual_similarity_and_ipc(monkeypatch):
    from contextlib import nullcontext

    records = [patent(i) for i in "abcde"]
    records[-1].ipc_codes = ["G06V10/00"]
    pairs = [("a", "b", .55), ("b", "a", .55), ("c", "a", .90), ("d", "a", .49),
             ("a", "d", .49), ("e", "b", .91), ("b", "e", .91)]
    monkeypatch.setattr(hybrid, "get_settings", lambda: SimpleNamespace(embedding_model="test"))

    def execute(statement, parameters):
        assert statement.get_execution_options()["yield_per"] == 500
        return iter(pairs)

    monkeypatch.setattr(hybrid, "session_scope", lambda: nullcontext(
        SimpleNamespace(execute=execute)))
    graph, clusters = hybrid.neighbours(records)
    assert graph["a"] == {"b": .55}
    assert not graph["c"] and not graph["d"] and not graph["e"]
    assert clusters == {"a": "a", "b": "a"}


def test_large_neighbour_lookup_keeps_global_candidate_pool_and_current_scope(db_session, project, monkeypatch):
    import math
    from datetime import date

    from sqlalchemy import text

    from app.config import get_settings
    from app.models import Dataset, DatasetVersion, PatentApplication, PatentEmbedding, StoredFile, new_id
    from patentcompass_core.retrieval import text_hash

    model = "controlled-large-neighbours"
    monkeypatch.setattr(get_settings(), "embedding_model", model)
    file = StoredFile(owner_id=project.owner_id, kind="upload", key="upload/neighbours.xlsx", original_name="neighbours.xlsx",
                      media_type="application/octet-stream", sha256="b" * 64, size=1)
    dataset = Dataset(owner_id=project.owner_id, name="Neighbour sample", source_sha256="b" * 64)
    db_session.add_all([file, dataset])
    db_session.flush()
    version = DatasetVersion(dataset_id=dataset.id, source_file_id=file.id, status="ready")
    db_session.add(version)
    db_session.flush()

    def add_row(index, angle, *, stale=False):
        row = PatentApplication(dataset_version_id=version.id, application_number=f"N{index}", application_date=date(2020, 1, 1),
                                title="薄膜清洗设备", abstract=f"采用超声振动去除表面颗粒。{index}", ipc_codes=["H01L21/00"],
                                source_sheet="Sheet1", source_row=index + 2)
        db_session.add(row)
        db_session.flush()
        db_session.add(PatentEmbedding(application_id=row.id, model=model, dimension=1024,
                                      text_sha256="0" * 64 if stale else text_hash(row),
                                      embedding=[math.cos(angle), math.sin(angle), *([0.] * 1022)]))
        return row

    first, second, stale = add_row(0, 0.), add_row(1, .6), add_row(2, .1, stale=True)
    add_row(3, .2)  # A current but out-of-scope candidate must not vote.
    db_session.flush()
    scoped = [first, second, stale]
    padded = scoped + [patent(new_id()) for _ in range(1198)]
    small_graph, small_clusters = hybrid.neighbours(scoped)
    large_graph, large_clusters = hybrid.neighbours(padded)
    assert large_graph == small_graph == {first.id: {second.id: .8253}, second.id: {first.id: .8253}}
    assert large_clusters == small_clusters
    assert db_session.scalar(text("select to_regclass('pg_temp.pc_valid_embeddings')")) is None

    # Sixty-five global neighbours closer than either in-scope seed exclude the
    # other seed from the original nearest-64 pool. Filtering scope before that
    # pool would invent a connection and change the existing hybrid algorithm.
    for index in range(4, 69):
        add_row(index, .3 + index / 10000)
    db_session.flush()
    graph, clusters = hybrid.neighbours(padded)
    assert graph == {first.id: {}, second.id: {}}
    assert clusters == {}
    assert db_session.scalar(text("select to_regclass('pg_temp.pc_valid_embeddings')")) is None


@pytest.mark.parametrize("override,approve,valid", [
    ({}, True, True), ({"anchor": "邻居专利"}, True, False), ({"theme": "m3"}, True, False),
    ({"confidence": .72}, True, False), ({}, False, False)])
def test_hybrid_requires_local_anchor_theme_and_separate_review(monkeypatch, override, approve, valid):
    monkeypatch.setattr(hybrid, "neighbours", lambda records: ({"a": {}}, {}))
    taxonomy = {"themes": {"methods": [{"id": "m", "label": "清洗净化"}, {"id": "x", "label": "测量"}], "elements": [], "scenarios": []}}
    row = {"methods": [], "elements": [], "scenarios": [], "review_reasons": ["methods:insufficient_evidence"],
           "evidence": []}
    calls = []

    def generate(messages):
        data = json.loads(messages[-1]["content"])
        calls.append(data)
        if "items" in data:
            return {"content": '{"changes": {}}'}
        if "evidence" in data:
            case = data["evidence"]["0-methods"]
            assert case["quote"] == patent("a").abstract
            assert set(case) == {"title", "dimension", "label", "quote"}
            result = {"answers": {"0-methods": ["m0"] if approve else ["m1"]}}
        else:
            result = {"records": [{"id": "p0", "methods": {"source": "a1", "label": "超声清洗", "theme": "m0",
                       "anchor": "超声振动", "confidence": .95, **override}}]}
        return {"content": json.dumps(result)}

    hybrid.resolve(SimpleNamespace(check_cancelled=lambda: None, emit=lambda *args: None), [patent("a")], taxonomy,
                   {"a": {"assignment": row, "status": "review"}}, generate)
    assert bool(row["methods"]) == valid
    assert bool(row["review_reasons"]) != valid
    if not approve:
        assert len(calls) == 2


def test_theme_sankey_uses_actual_intersections_and_typed_labels():
    themes = {kind: [{"id": key, "label": "同名"}] for kind, key in zip(["methods", "scenarios", "elements"], "mse")}
    assigned = {"a": {"assignment": {"methods": ["m"], "scenarios": ["s"], "elements": ["e"]}},
                "b": {"assignment": {"methods": ["m"], "scenarios": [], "elements": []}}}
    flow = theme_snapshot("method_scene", assigned, themes)
    assert flow["selections"]["values"] == {"m/s": ["a"]}
    assert len(flow["option"]["series"][0]["data"]) == 2
    profile = theme_snapshot("theme_profile", assigned, themes)
    assert [r["count"] for r in profile["data"]["rows"]] == [1, 2, 1]


def test_uncorroborated_assignment_requires_two_agreeing_judgments():
    records = [patent(i) for i in "abc"]
    rows = {p.id: {"status": "classified", "assignment": {"methods": ["x"], "review_reasons": [],
        "evidence": [{"dimension": "methods", "theme_id": "x", "label": "振动去除颗粒", "quote": p.abstract}]}}
        for p in records}
    themes = {"methods": {"m0": "封装", "m1": "清洗"}}
    catalog = {"methods": {"m0": {"id": "x", "label": "封装"}, "m1": {"id": "y", "label": "清洗"}}}

    def generate(messages):
        payload = json.loads(messages[-1]["content"])
        if "items" in payload:
            return {"content": '{"changes":{"0":"m1","1":"m1","2":null}}'}
        assert "parent" not in payload["evidence"]["0"]
        return {"content": '{"answers":{"0":["m1"],"1":["m0"],"2":[]}}'}

    with hybrid.ThreadPoolExecutor(max_workers=1) as executor:
        hybrid._audit_outliers(SimpleNamespace(check_cancelled=lambda: None), records, rows, themes, catalog, generate, executor)
    assert rows["a"]["assignment"]["methods"] == ["y"]
    assert rows["b"]["assignment"]["methods"] == ["x"]
    assert rows["c"]["assignment"]["methods"] == []
    assert rows["c"]["status"] == "review"
    assert rows["c"]["assignment"]["unmapped_evidence"][0]["quote"] == records[2].abstract
