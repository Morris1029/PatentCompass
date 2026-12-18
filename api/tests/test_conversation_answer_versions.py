"""Exercise chat versioning and notifications through the public API."""

import pytest
from sqlalchemy import select

from app import jobs, model_provider
from app.errors import AppError
from app.files import store_bytes
from app.models import Material, Message, Project, ResearchRun, new_id
from test_agent_runtime import client


@pytest.fixture
def answers(monkeypatch):
    prompts = []
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: {"content": '{"mode":"direct","action":"chat"}'})

    def stream(messages, tools=None, on_delta=None):
        prompts.append(messages)
        text = f"回答 {len(prompts)}"
        if on_delta:
            on_delta(text)
        return {"content": text}

    monkeypatch.setattr(model_provider, "stream_chat", stream)
    return prompts


def initial(client, project, **overrides):
    response = client.post(f"/api/projects/{project.id}/conversations", json={"initial_message": {
        "content": "原始问题", "action": "auto", **overrides}})
    assert response.status_code == 202, response.text
    turn = response.json()
    return turn, f"/api/conversations/{turn['conversation_id']}"


def reanswer(client, path, state, **overrides):
    return client.post(path + "/answer-versions",
                       json={"expected_turn_revision": state["revision"], "message_id": state["message_id"], **overrides})


def test_reanswer_edits_preserve_the_original_and_continuation_uses_the_selected_answer(client, project, db_session, answers):
    file = store_bytes(db_session, b"test attachment", "brief.docx", "raw")
    material = Material(project_id=project.id, file_id=file.id, status="ready")
    db_session.add(material)
    db_session.flush()
    turn, path = initial(client, project, attachments=[material.id])
    jobs.execute_run(turn["run_id"])
    state = client.get(path + "/answer-versions").json()
    assert state["can_reanswer"]
    body = {"expected_turn_revision": state["revision"], "message_id": state["message_id"],
            "content": "调整后的问题", "attachments": []}
    headers = {"Idempotency-Key": new_id()}
    response = client.post(path + "/answer-versions", json=body, headers=headers)
    assert response.status_code == 202, response.text
    candidate = response.json()
    assert client.post(path + "/answer-versions", json=body, headers=headers).json() == candidate
    pending = client.get(path + "/answer-versions").json()
    assert pending["active_run_id"] == candidate["run_id"]
    assert reanswer(client, path, state).json()["code"] == "TURN_VERSION_CONFLICT"
    denied = client.post(path + "/messages", json={"content": "并发续问", "expected_turn_revision": pending["revision"]})
    assert denied.json()["code"] == "ANSWER_VERSION_RUNNING"
    assert [row["content"] for row in client.get(path + "/messages").json()["items"]] == ["原始问题", "回答 1"]

    jobs.execute_run(candidate["run_id"])
    state = client.get(path + "/answer-versions").json()
    assert state["message_id"] == candidate["message_id"] and len(state["versions"]) == 2
    current = client.get(path + "/messages?limit=2&latest=true").json()["items"]
    assert [row["content"] for row in current] == ["调整后的问题", "回答 2"]
    assert current[0]["attachments"] == []
    assert not any("原始问题" in row["content"] or "回答 1" in row["content"] for row in answers[-1])
    old_target = client.get(path + f"/messages/{turn['message_id']}/context").json()
    assert old_target["target_message_id"] == candidate["message_id"]

    selected = client.post(path + "/answer-versions/select", json={
        "message_id": turn["message_id"], "expected_turn_revision": state["revision"]})
    assert selected.status_code == 200, selected.text
    assert client.get(path + "/messages").json()["items"][0]["attachments"] == [material.id]
    next_turn = client.post(path + "/messages", json={"action": "auto", "content": "继续",
        "expected_turn_revision": selected.json()["revision"]}).json()
    jobs.execute_run(next_turn["run_id"])
    used = [row["content"] for row in answers[-1] if row["role"] != "system"]
    assert used == ["原始问题", "回答 1", "继续"]


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_failed_or_cancelled_answer_keeps_selected_reply(client, project, answers, monkeypatch, outcome):
    turn, path = initial(client, project)
    jobs.execute_run(turn["run_id"])
    state = client.get(path + "/answer-versions").json()
    candidate = reanswer(client, path, state).json()
    if outcome == "failed":
        def fail(*args, **kwargs):
            raise AppError(502, "MODEL_UPSTREAM_ERROR", "本轮模型异常")
        monkeypatch.setattr(model_provider, "stream_chat", fail)
        jobs.execute_run(candidate["run_id"])
        retry = client.post(f"/api/runs/{candidate['run_id']}/retry", json={})
        assert retry.json()["code"] == "ANSWER_VERSION_RETRY_REQUIRED"
    else:
        assert client.post(f"/api/runs/{candidate['run_id']}/cancel", json={}).status_code == 200
    assert client.get(f"/api/runs/{candidate['run_id']}").json()["status"] == outcome
    state = client.get(path + "/answer-versions").json()
    assert state["message_id"] == turn["message_id"]
    assert len(state["versions"]) == 1 and not state["active_run_id"]
    assert [row["content"] for row in client.get(path + "/messages").json()["items"]] == ["原始问题", "回答 1"]
    feed = client.get("/api/conversation-notifications").json()["items"]
    notices = [item for item in feed if item["run_id"] == candidate["run_id"]]
    if outcome == "failed":
        assert [(item["status"], item["message_id"]) for item in notices] == [("failed", turn["message_id"])]
    else:
        assert not notices


def test_business_reply_cannot_be_replayed(client, project, db_session, answers):
    turn, path = initial(client, project)
    jobs.execute_run(turn["run_id"])
    run = db_session.get(ResearchRun, turn["run_id"], populate_existing=True)
    run.payload = {**run.payload, "plan": {"action": "generate_report"}}
    db_session.flush()
    state = client.get(path + "/answer-versions").json()
    assert not state["can_reanswer"]
    assert reanswer(client, path, state).json()["code"] == "ANSWER_VERSION_UNAVAILABLE"


def test_feed_keeps_cross_project_event_ids_and_resolves_the_current_anchor(client, db_session, project, answers):
    turn, path = initial(client, project)
    other = Project(owner_id=project.owner_id, name="另一个项目")
    db_session.add(other)
    db_session.flush()
    waiting, _ = initial(client, other)
    feed_url = "/api/conversation-notifications"
    initial_tag = client.get(feed_url).headers["etag"]
    unchanged = client.get(feed_url, headers={"If-None-Match": initial_tag})
    assert unchanged.status_code == 304 and unchanged.content == b""
    assert set(client.get(feed_url).json()["running_conversation_ids"]) == {
        turn["conversation_id"], waiting["conversation_id"]}
    jobs.execute_run(turn["run_id"])
    waiting_run = db_session.get(ResearchRun, waiting["run_id"], populate_existing=True)
    waiting_run.status = "waiting_input"
    waiting_run.input_request = {"id": new_id(), "kind": "scope_confirmation"}
    waiting_event = jobs.emit_event(db_session, waiting_run.id, "input.required", waiting_run.input_request)
    updated = client.get(feed_url, headers={"If-None-Match": initial_tag})
    assert updated.status_code == 200 and updated.headers["etag"] != initial_tag
    rows = {row["status"]: row for row in client.get(feed_url).json()["items"]}
    assert rows["waiting_input"]["id"] == waiting_event.id
    assert rows["waiting_input"]["message_id"] == waiting["message_id"]
    assert rows["succeeded"]["project_id"] == project.id
    assert rows["waiting_input"]["project_id"] == other.id
    assert client.get(path + f"/messages/{rows['succeeded']['message_id']}/context").status_code == 200
    assert {row["id"] for row in client.get(feed_url).json()["items"]} == {row["id"] for row in rows.values()}
    assert db_session.scalar(select(Message).where(Message.id == rows["succeeded"]["message_id"])).role == "assistant"
