"""Public execution text survives tool rounds; first-use scope requires the user."""
from sqlalchemy import select

from app import jobs, model_provider
from app.chat_streaming import stream_for_run, stream_response
from app.models import ResearchRun, RunEvent, ScopeVersion
from test_agent_runtime import client, Director, _plan, _qa, source


def test_tool_round_text_and_receipts_survive_the_final_answer(db_session, project, context_factory, monkeypatch):
    context = context_factory(project, "auto", {})
    answers = iter([
        {"content": "我先检索本地证据。", "tool_calls": [{"id": "search", "function": {"name": "search_patents"}}]},
        {"content": "找到两条原文，下面给出结果。"},
    ])
    def stream(messages, tools=None, on_delta=None):
        response = next(answers)
        on_delta(response["content"])
        return response
    monkeypatch.setattr(model_provider, "stream_chat", stream)
    first = stream_response(context, "first", [])
    waiting = stream_for_run(db_session, db_session.get(ResearchRun, context.run_id))
    assert waiting["segments"][0]["content"] == first["content"]
    jobs.emit_event(db_session, context.run_id, "agent.tool.called", {"call_id": "search", "name": "search_patents"})
    jobs.emit_event(db_session, context.run_id, "agent.tool.completed", {"call_id": "search", "name": "search_patents", "outcome": "returned"})
    final = stream_response(context, "second", [])
    jobs.emit_event(db_session, context.run_id, "message.completed", {"stream_id": final["_stream_id"], "content": final["content"], "message_id": "saved"})
    snapshot = stream_for_run(db_session, db_session.get(ResearchRun, context.run_id))
    assert [segment["content"] for segment in snapshot["segments"]] == [first["content"], final["content"]]
    assert snapshot["tools"][0]["status"] == "succeeded"
    assert snapshot["content"] == final["content"]


def test_empty_project_requires_scope_and_dataset_before_search(client, db_session, source, monkeypatch):
    project = client.post("/api/projects", json={"name": "首次范围确认"}, headers={"Idempotency-Key": "empty"}).json()
    director = Director(_qa(type("Project", (), {"id": project["id"]})()))
    monkeypatch.setattr(model_provider, "stream_chat", director)
    sent = client.post(f"/api/projects/{project['id']}/conversations", json={"initial_message": {"content": "检索视觉降落专利", "action": "auto"}}).json()
    jobs.execute_run(sent["run_id"])
    state = client.get(f"/api/runs/{sent['run_id']}").json()
    assert state["status"] == "waiting_input", (state.get("error"), director.calls[-1][-1])
    request = state["input_request"]
    assert request["kind"] == "scope_confirmation" and request["prompt"] == "研究范围与目标"
    assert request["require_dataset"] is True
    assert any(version["id"] == source.dataset_version_id for version in request["versions"])
    assert not db_session.get(ScopeVersion, project["scope_version_id"]).confirmed
    invalid = client.post(f"/api/runs/{sent['run_id']}/inputs", json={"input_request_id": request["id"],
        "expected_scope_version_id": state["scope_version_id"], "values": {"confirmed": True, "scope": {}, "dataset_version_id": source.dataset_version_id}})
    assert invalid.status_code == 422
    approved = client.post(f"/api/runs/{sent['run_id']}/inputs", json={"input_request_id": request["id"],
        "expected_scope_version_id": state["scope_version_id"], "values": {"confirmed": True,
        "scope": {"industry": "无人机视觉降落", "goal": "核对原文技术证据"}, "dataset_version_id": source.dataset_version_id}})
    assert approved.status_code == 202, approved.text
    state = client.get(f"/api/runs/{sent['run_id']}").json()
    assert state["dataset_version_ids"] == [source.dataset_version_id]
    assert db_session.get(ScopeVersion, state["scope_version_id"]).confirmed
    jobs.execute_run(sent["run_id"])
    completed = client.get(f"/api/runs/{sent['run_id']}").json()
    assert completed["status"] == "succeeded", completed.get("error")
    requests = db_session.scalars(select(RunEvent).where(RunEvent.run_id == sent["run_id"], RunEvent.event_type == "input.required")).all()
    assert len(requests) == 1


def test_empty_project_greeting_does_not_require_scope(client, db_session, monkeypatch):
    project = client.post("/api/projects", json={"name": "普通问答"}, headers={"Idempotency-Key": "greeting"}).json()
    # This script exercises the legacy tool path even when a greeting would normally route directly.
    monkeypatch.setattr("app.conversation_routing.route_turn", lambda ctx: {"mode": "execute", "action": "chat"})
    def script():
        yield "load_agent_skill", {"name": "patent-evidence-qa"}
        yield "prepare_agent_action", _plan("chat")
        return "你好，可以先说明研究问题。"
    monkeypatch.setattr(model_provider, "stream_chat", Director(script()))
    sent = client.post(f"/api/projects/{project['id']}/conversations", json={"initial_message": {"content": "你好", "action": "auto"}}).json()
    jobs.execute_run(sent["run_id"])
    assert client.get(f"/api/runs/{sent['run_id']}").json()["status"] == "succeeded"
    assert not db_session.get(ScopeVersion, project["scope_version_id"]).confirmed


def test_rejected_final_answer_is_not_streamed_repeatedly(client, db_session, source, monkeypatch):
    import json
    calls = []
    def stream(messages, tools=None, on_delta=None):
        calls.append(messages)
        if len(calls) < 3:
            name, arguments = (("load_agent_skill", {"name": "patent-semantic-analysis"}) if len(calls) == 1 else
                               ("prepare_agent_action", _plan("analyze")))
            return {"content": None, "tool_calls": [{"id": str(len(calls)), "function": {"name": name, "arguments": json.dumps(arguments)}}]}
        if len(calls) % 2 == 0:
            return {"content": None, "tool_calls": [{"id": str(len(calls)), "function": {"name": "get_agent_context", "arguments": json.dumps({"request": {"project_id": source.id}})}}]}
        if on_delta:
            on_delta("尚未执行分析的候选回复")
        return {"content": "尚未执行分析的候选回复"}
    monkeypatch.setattr(model_provider, "stream_chat", stream)
    sent = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {"content": "执行统计分析", "action": "auto"}}).json()
    jobs.execute_run(sent["run_id"])
    state = client.get(f"/api/runs/{sent['run_id']}").json()
    assert state["status"] == "failed" and state["error"]["code"] == "AGENT_RESULT_INCOMPLETE"
    events = db_session.scalars(select(RunEvent).where(RunEvent.run_id == sent["run_id"], RunEvent.event_type == "message.delta")).all()
    assert not events


def test_initial_analysis_cannot_auto_confirm_proposed_scope(client, db_session, source, monkeypatch):
    db_session.get(ScopeVersion, source.scope_version_id).confirmed = False
    db_session.flush()
    def script():
        yield "load_agent_skill", {"name": "patent-semantic-analysis"}
        yield "prepare_agent_action", _plan("analyze", scope_changes={"industry": "视觉降落", "goal": "验证技术方向"})
        return "应先等待用户确认"
    director = Director(script())
    monkeypatch.setattr(model_provider, "stream_chat", director)
    sent = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {"content": "分析视觉降落专利", "action": "auto"}}).json()
    jobs.execute_run(sent["run_id"])
    state = client.get(f"/api/runs/{sent['run_id']}").json()
    assert state["status"] == "waiting_input", (state.get("error"), director.calls[-1][-1])
    assert state["input_request"]["kind"] == "scope_confirmation"
    assert state["input_request"]["scope"]["industry"] == "视觉降落"
    assert not db_session.get(ScopeVersion, source.scope_version_id).confirmed
