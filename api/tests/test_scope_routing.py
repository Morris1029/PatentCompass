"""An explicit search of the platform may be exploratory or lead to a new sample."""

from types import SimpleNamespace

import pytest

from app import conversation_routing as routing
from app.models import AnalysisResult, ResearchRun
from test_api import confirm
from test_scope_proposals import client, create, execute, rows, sample, send, submit


def test_complete_request_retries_malformed_intent(monkeypatch):
    answers = iter(["{}", '{"intent":"report"}'])
    monkeypatch.setattr(routing.model_provider, "chat", lambda messages: {"content": next(answers)})
    assert routing.classify({"request": "请开展洗碗机全流程研究"})["intent"] == "report"


def route(monkeypatch, question, intent="scope", **context):
    ctx = SimpleNamespace(kind="auto", payload={}, dataset_version_ids=["dataset"])
    monkeypatch.setattr(routing, "turn_context", lambda ctx: {
        "request": question, "reference": None, "has_attachments": False, "has_selected_patent_evidence": False,
        "scope": {"fixed_selection": {"id": "prior"}}, **context})
    monkeypatch.setattr(routing, "classify", lambda *_: {
        "mode": "execute", "action": routing.ACTIONS.get(intent, "chat"), "intent": intent,
        "query": {"literal": ["dryer"]}, "persist_years": intent == "scope"})
    return routing.route_turn(ctx)


@pytest.mark.parametrize("question", [
    "全库有没有 dryer 专利？", "全库中有无 dryer", "查全库有没有相关专利", "在全库找 dryer",
    "在平台专利数据库搜一下 dryer", "在全库检索 dryer，不要改变项目范围", "搜遍全库有没有 dryer，先不要分析",
    "在全库检索 dryer，不要修改研究范围", "全库有没有自动生成报告的专利？",
])
def test_dataset_lookup_remains_read_only_even_with_scope_prediction(monkeypatch, question):
    result = route(monkeypatch, question)
    assert result["intent"] == "evidence" and result["action"] == "chat" and result["search_scope"] == "dataset"
    assert not result.get("persist_years") and not result.get("scope_change")
    assert result["query"] == {"literal": ["dryer"]}


@pytest.mark.parametrize("question,expected", [
    ("全库检索 dryer 并分析", "analyze"),
    ("全库检索 dryer，生成态势分析", "analyze"),
    ("在全库查找 dryer 并写专利导航报告", "generate_report"),
    ("换个主题，从全库检索 dryer", "scope"),
    ("改做 dryer 并生成态势分析", "analyze"),
    ("对全库做总体分析", "analyze"),
    ("调整研究范围，在全库查找 dryer", "scope"),
    ("再到全库找找", "scope"),
    ("把研究范围限定到近五年", "scope"),
])
def test_explicit_research_actions_do_not_use_temporary_dataset_queries(monkeypatch, question, expected):
    result = route(monkeypatch, question)
    assert result["action"] == expected and "search_scope" not in result


def test_no_dataset_override_when_search_is_negated_or_bound_to_a_report(monkeypatch):
    assert not routing.requests_dataset_search("别在全库找，只看原范围")
    result = route(monkeypatch, "全库有没有 dryer", "history", reference={"text": "旧报告"})
    assert result["intent"] == "history" and "search_scope" not in result
    result = route(monkeypatch, "调整研究范围为 dryer", "evidence")
    assert result["action"] == "scope" and result["scope_change"] == "replace"


def test_plain_lookup_reads_the_dataset_without_changing_an_existing_sample(client, sample, monkeypatch):
    pid = create(client)
    path = f"/api/projects/{pid}"
    previous = confirm(client, client.get(path).json(), q="洗碗机")
    monkeypatch.setattr(routing.model_provider, "chat", lambda *a, **kw: {
        "content": '{"intent":"scope","query":{"literal":["dryer"]}}'})
    task = execute(client, send(client, pid, "全库有没有含原词 dryer 的申请？"))
    assert task["status"] == "succeeded" and not task["input_request"]
    facts = next(s["result"] for s in task["steps"] if s["key"] == "study_evidence")
    assert facts["search_scope"] == "dataset" and facts["total"] == 6 and facts["literal"] == {"dryer": 2}
    from app.conversation_study import count_lead
    explanation = count_lead(facts, "evidence")
    assert "进行探索" in explanation and "专题分析覆盖" not in explanation
    assert client.get(path).json()["scope"] == previous


def test_dataset_search_and_analysis_waits_for_new_selection_then_runs_on_it(client, sample, db_session):
    pid = create(client)
    first = execute(client, send(client, pid, "研究洗碗机"))
    assert submit(client, first, confirmed=True).status_code == 202
    assert execute(client, first["id"])["status"] == "succeeded"
    task = execute(client, send(client, pid, "从全库检索 dryer 并分析"))
    req = task["input_request"]
    assert task["status"] == "waiting_input" and req["kind"] == "scope_proposal"
    assert (req["operation"], req["before_count"], req["include_count"]) == ("new", 3, 2)
    assert db_session.get(ResearchRun, task["id"]).payload["agent_runtime"]["route"]["scope_change"] == "replace"
    ids = {item["id"] for item in rows(client, task)["items"]}
    assert submit(client, task, confirmed=True, operation="replace").status_code == 202
    done = execute(client, task["id"])
    assert done["status"] == "succeeded", done.get("error")
    assert set(db_session.get(AnalysisResult, done["result"]["analysis_id"]).patent_ids) == ids
