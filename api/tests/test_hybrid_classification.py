import json
from types import SimpleNamespace

import pytest

from app import hybrid_classification as hybrid
from patentcompass_core.charts import theme_snapshot
from patentcompass_core.contracts import PatentRecord


def patent(key):
    return PatentRecord(id=key, title="薄膜清洗设备", abstract="采用超声振动去除表面颗粒。", ipc_codes=["H01L21/00"])


def test_cluster_requires_mutual_similarity_and_ipc(monkeypatch):
    from contextlib import nullcontext

    records = [patent(i) for i in "abcde"]
    records[-1].ipc_codes = ["G06V10/00"]
    pairs = [("a", "b", .55), ("b", "a", .55), ("c", "a", .90), ("d", "a", .49),
             ("a", "d", .49), ("e", "b", .91), ("b", "e", .91)]
    monkeypatch.setattr(hybrid, "get_settings", lambda: SimpleNamespace(embedding_model="test"))
    monkeypatch.setattr(hybrid, "session_scope", lambda: nullcontext(
        SimpleNamespace(execute=lambda *args: SimpleNamespace(all=lambda: pairs))))
    graph, clusters = hybrid.neighbours(records)
    assert graph["a"] == {"b": .55}
    assert not graph["c"] and not graph["d"] and not graph["e"]
    assert clusters == {"a": "a", "b": "a"}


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
