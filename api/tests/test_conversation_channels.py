"""Public execution receipts and formal answers never share a stream."""
import json

import pytest
from sqlalchemy import select

from app import jobs, model_provider
from app.errors import AppError
from app.models import Message, ResearchRun, RunEvent, ScopeVersion
from patentcompass_agent import read_system_prompt
from test_agent_runtime import client, _plan
from test_portable_agent import source


def events(session, run_id):
    return list(session.scalars(select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.seq)))


def send(client, project, text):
    response = client.post(f"/api/projects/{project}/conversations", json={"initial_message": {
        "content": text, "action": "auto"}})
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def tool(name, arguments, number):
    return {"content": "执行阶段的长段落不能作为正文显示", "tool_calls": [{"id": str(number), "function": {
        "name": name, "arguments": json.dumps(arguments)}}]}


def test_standalone_greeting_skips_classifier_and_scope(client, db_session, monkeypatch):
    project = client.post("/api/projects", json={"name": "空白问答"}).json()
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: pytest.fail("unexpected classifier call"))
    def answer(messages, tools=None, on_delta=None):
        assert not tools and messages[-1]["content"] == "你好"
        on_delta("你好。")
        return {"content": "你好。"}
    monkeypatch.setattr(model_provider, "stream_chat", answer)
    run_id = send(client, project["id"], "你好")
    jobs.execute_run(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "succeeded" and run["stream"]["content"] == "你好。"
    assert not db_session.get(ScopeVersion, project["scope_version_id"]).confirmed


def test_greeting_streams_directly_without_business_preparation(client, db_session, monkeypatch):
    project = client.post("/api/projects", json={"name": "直接对话验收"}).json()
    calls = []
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: {"content": '{"mode":"direct","action":"chat"}'})

    def stream(messages, tools=None, on_delta=None):
        calls.append(tools)
        assert tools is None
        on_delta("你好，")
        on_delta("我可以协助专利研究。")
        return {"content": "你好，我可以协助专利研究。"}

    monkeypatch.setattr(model_provider, "stream_chat", stream)
    run_id = send(client, project["id"], "你好，你能干什么？")
    jobs.execute_run(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "succeeded", run.get("error")
    assert run["plan"]["action"] == "chat" and run["phase"] == "completed"
    assert len(calls) == 1
    journal = events(db_session, run_id)
    assert not any(e.event_type in {"agent.tool.called", "input.required", "message.reset"} for e in journal)
    assert all(e.payload["channel"] == "answer" for e in journal if e.event_type.startswith("message."))
    assert not db_session.get(ScopeVersion, project["scope_version_id"]).confirmed


def test_tool_prose_is_never_published_as_formal_answer(client, db_session, source, monkeypatch):
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: {"content": '{"mode":"execute","action":"chat"}'})
    steps = iter([
        ("load_agent_skill", {"name": "patent-evidence-qa"}),
        ("prepare_agent_action", _plan("chat")),
        ("search_patents", {"request": {"dataset_version_ids": [source.dataset_version_id], "q": "camera"}}),
        ("finish_execution", {}),
    ])
    calls = []

    def stream(messages, tools=None, on_delta=None):
        calls.append(bool(tools))
        if tools:
            assert on_delta is None
            name, arguments = next(steps)
            return tool(name, arguments, len(calls))
        on_delta("根据核验原文，")
        on_delta("摄像头用于自主降落。")
        return {"content": "根据核验原文，摄像头用于自主降落。"}

    monkeypatch.setattr(model_provider, "stream_chat", stream)
    run_id = send(client, source.id, "检索摄像头降落原文")
    jobs.execute_run(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "succeeded", run.get("error")
    journal = events(db_session, run_id)
    published = "".join(e.payload.get("delta", "") for e in journal if e.event_type == "message.delta")
    assert published == "根据核验原文，摄像头用于自主降落。"
    assert not any(e.event_type == "message.phase_completed" for e in journal)
    first_answer = next(e.seq for e in journal if e.event_type == "message.started")
    assert all(e.seq < first_answer for e in journal if e.event_type == "agent.tool.called")
    assert run["stream"]["channel"] == "answer" and len(run["stream"]["tools"]) == 4


def test_missing_business_artifact_cannot_start_answer_stream(client, db_session, source, monkeypatch):
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: {"content": '{"mode":"execute","action":"analyze"}'})
    calls = []

    def stream(messages, tools=None, on_delta=None):
        calls.append(True)
        assert tools and on_delta is None
        if len(calls) == 1:
            return tool("load_agent_skill", {"name": "patent-semantic-analysis"}, 1)
        if len(calls) == 2:
            return tool("prepare_agent_action", _plan("analyze", semantic_mode="off"), 2)
        return {"content": "我已经完成了分析。"}

    monkeypatch.setattr(model_provider, "stream_chat", stream)
    run_id = send(client, source.id, "生成统计分析结果")
    jobs.execute_run(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "failed" and run["error"]["code"] == "AGENT_RESULT_INCOMPLETE"
    assert not any(e.event_type.startswith("message.") for e in events(db_session, run_id))


def test_failed_answer_preserves_partial_formal_text(client, db_session, monkeypatch):
    project = client.post("/api/projects", json={"name": "中断回答验收"}).json()
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: {"content": '{"mode":"direct","action":"chat"}'})

    def stream(messages, tools=None, on_delta=None):
        on_delta("已接收的正式回答🧭")
        raise AppError(502, "MODEL_REQUEST_FAILED", "controlled interruption")

    monkeypatch.setattr(model_provider, "stream_chat", stream)
    run_id = send(client, project["id"], "你好")
    jobs.execute_run(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "failed"
    assert run["stream"]["content"] == "已接收的正式回答🧭"
    assert run["stream"]["channel"] == "answer" and run["stream"]["status"] == "failed"
    assert not any(e.event_type in {"message.reset", "message.phase_completed"} for e in events(db_session, run_id))


@pytest.mark.parametrize("already_migrated", [False, True])
def test_retry_of_legacy_greeting_discards_only_invalid_preparation_feedback(client, db_session, monkeypatch, already_migrated):
    project = client.post("/api/projects", json={"name": "旧问候失败恢复"}).json()
    run_id = send(client, project["id"], "你好，你能干什么？")
    row = db_session.get(ResearchRun, run_id)
    old_state = {"system_prompt": read_system_prompt(), "adapter": "旧宿主规则", "skills": {},
        "history": [[{"role": "system", "content": "运行时校验反馈：请先完成本轮准备"}]],
        "turn": 5, "pending": {"response": {"content": "你好，这是未提交的候选回答"}, "index": 0, "results": []},
        "children": [], "progress": {}, "artifacts": {}, "citations": [], "invalid_answers": 5}
    if already_migrated:
        old_state.update(phase="executing", route={"mode": "execute", "action": None})
    row.status, row.error = "failed", {"code": "AGENT_NO_PROGRESS", "message": "旧错误"}
    row.payload = {**row.payload, "agent_runtime": old_state}
    db_session.flush()
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: {"content": '{"mode":"direct","action":"chat"}'})

    def stream(messages, tools=None, on_delta=None):
        assert tools is None and "校验反馈" not in json.dumps(messages, ensure_ascii=False)
        on_delta("你好，可以协助检索专利。")
        return {"content": "你好，可以协助检索专利。"}

    monkeypatch.setattr(model_provider, "stream_chat", stream)
    retried = client.post(f"/api/runs/{run_id}/retry").json()["run_id"]
    jobs.execute_run(retried)
    result = client.get(f"/api/runs/{retried}").json()
    assert result["status"] == "succeeded", result.get("error")
    saved = db_session.get(ResearchRun, retried).payload["agent_runtime"]
    assert saved["invalid_answers"] == 0 and saved["history"] == []
    assert db_session.get(ResearchRun, run_id).payload["agent_runtime"]["history"] == old_state["history"]
    assert not list(db_session.scalars(select(RunEvent).where(RunEvent.run_id == retried, RunEvent.event_type == "input.required")))


def test_cancellation_keeps_received_answer_in_answer_channel(client, db_session, monkeypatch):
    project = client.post("/api/projects", json={"name": "取消保留正文"}).json()
    run_id = send(client, project["id"], "你好")
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: {"content": '{"mode":"direct","action":"chat"}'})

    def stream(messages, tools=None, on_delta=None):
        on_delta("取消前的正式回答")
        client.post(f"/api/runs/{run_id}/cancel")
        on_delta("不应再发布的内容")

    monkeypatch.setattr(model_provider, "stream_chat", stream)
    jobs.execute_run(run_id)
    result = client.get(f"/api/runs/{run_id}").json()
    assert result["status"] == "cancelled"
    assert result["stream"]["content"] == "取消前的正式回答"
    assert result["stream"]["channel"] == "answer"


def test_explicit_business_route_cannot_be_downgraded_to_chat(client, db_session, source, monkeypatch):
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: {"content": '{"mode":"execute","action":"generate_report"}'})
    calls = []

    def stream(messages, tools=None, on_delta=None):
        calls.append(True)
        assert tools and on_delta is None
        if len(calls) == 1:
            return tool("load_agent_skill", {"name": "patent-navigation-report"}, len(calls))
        return tool("prepare_agent_action", _plan("chat"), len(calls))

    monkeypatch.setattr(model_provider, "stream_chat", stream)
    run_id = send(client, source.id, "生成完整报告")
    jobs.execute_run(run_id)
    result = client.get(f"/api/runs/{run_id}").json()
    assert result["status"] == "failed"
    assert not any(e.event_type.startswith("message.") for e in events(db_session, run_id))
    assert not list(db_session.scalars(select(Message).where(Message.run_id == run_id, Message.role == "assistant")))
