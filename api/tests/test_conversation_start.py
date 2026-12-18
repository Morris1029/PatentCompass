from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import create_app


def test_first_question_creates_project_and_one_turn_atomically(db_session):
    with TestClient(create_app(start_dispatcher=False)) as client:
        request = {"project_name": "试验项目", "initial_message": {"content": "我想比较主要申请人"}}
        headers = {"Idempotency-Key": str(uuid4())}
        first = client.post("/api/conversations", json=request, headers=headers)
        assert first.status_code == 202, first.text
        result = first.json()
        assert client.post("/api/conversations", json=request, headers=headers).json() == result
        project_id = result["project_id"]
        assert client.get(f"/api/projects/{project_id}").json()["name"] == "试验项目"
        conversations = client.get(f"/api/projects/{project_id}/conversations").json()["items"]
        assert [row["id"] for row in conversations] == [result["conversation_id"]]
        turns = client.get(f"/api/conversations/{result['conversation_id']}/messages").json()["items"]
        assert [(row["content"], row["run_id"]) for row in turns] == [("我想比较主要申请人", result["run_id"])]
        before = client.get("/api/projects").json()["items"]
        request["initial_message"]["attachments"] = [str(uuid4())]
        assert client.post("/api/conversations", json=request).status_code == 404
        assert client.get("/api/projects").json()["items"] == before
