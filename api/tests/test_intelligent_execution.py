"""Clear user requests execute directly; unresolved targets still ask for input."""
from sqlalchemy import select

from app import jobs, model_provider
from app.models import ResearchRun, RunEvent
from test_agent_runtime import client, source, Director, _analysis, _plan, _qa, _report, _run_message


def test_local_evidence_search_does_not_require_confirmation(client, db_session, source, monkeypatch):
    sent, state, director, confirmations = _run_message(
        client, source, None, "请检索摄像头原文", monkeypatch, _qa(source))
    assert confirmations == 0
    assert len(director.calls) == 4
    run = db_session.get(ResearchRun, sent["run_id"])
    authorization = run.payload["execution_authorization"]
    assert authorization["source"] == "explicit_user_request"
    assert "search_patents" in authorization["allowed_actions"]
    assert not list(db_session.scalars(select(RunEvent).where(
        RunEvent.run_id == run.id, RunEvent.event_type == "input.required")))


def test_long_agent_run_reschedules_and_resumes_without_replaying_tools(client, db_session, source, monkeypatch):
    from app import agent_runtime
    monkeypatch.setattr(agent_runtime, "AGENT_TURN_BATCH", 2)
    director = Director(_qa(source))
    monkeypatch.setattr(model_provider, "stream_chat", director)
    sent = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {
        "content": "请检索摄像头原文", "action": "auto"}}).json()
    jobs.execute_run(sent["run_id"])
    assert client.get(f"/api/runs/{sent['run_id']}").json()["status"] == "queued"
    jobs.execute_run(sent["run_id"])
    assert client.get(f"/api/runs/{sent['run_id']}").json()["status"] == "succeeded"
    assert len(director.calls) == 4


def test_clear_analysis_and_new_report_resolve_without_confirmation(client, db_session, source, monkeypatch):
    _, analysis, _, confirmations = _run_message(
        client, source, None, "分析当前样本", monkeypatch, _analysis(source))
    assert confirmations == 0
    sent, report, _, confirmations = _run_message(
        client, source, analysis["result"]["conversation_id"], "生成独立导航报告", monkeypatch, _report(source))
    assert confirmations == 0
    run = db_session.get(ResearchRun, sent["run_id"])
    assert run.payload["research_decision"]["choice"] == "new"
    assert report["result"]["report_version_id"]

    def ambiguous():
        yield "load_agent_skill", {"name": "patent-result-revision"}
        yield "prepare_agent_action", _plan("revise_report", research_intent="choose",
            research_reason="无法确定是修改原研究还是创建新的研究",
            operations=[{"op": "set_title", "text": "另一项研究"}])
        return "不应在归属明确前执行"

    monkeypatch.setattr(model_provider, "stream_chat", Director(ambiguous()))
    sent = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {
        "content": "换个研究改一下报告", "action": "auto"}}).json()
    jobs.execute_run(sent["run_id"])
    state = client.get(f"/api/runs/{sent['run_id']}").json()
    assert state["status"] == "waiting_input"
    assert state["input_request"]["research_assignment"]["intent"] == "choose"
