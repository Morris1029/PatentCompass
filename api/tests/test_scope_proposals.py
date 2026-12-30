"""Conversation and direct task adoption against actual persisted application IDs."""

import json
from datetime import date

import pytest
from sqlalchemy import select

from app import jobs, model_provider
from app.config import get_settings
from app.models import AnalysisResult, PatentApplication, Project, ResearchRun, ScopeVersion
from test_agent_runtime import client
from test_conversation_channels import send
from test_orchestration import _ready_data


@pytest.fixture
def sample(db_session, project, monkeypatch):
    version = _ready_data(db_session, project)
    for i, title in enumerate(["洗碗机", "Dishwasher", "洗碗机 dryer", "dryer", "控制器"]):
        db_session.add(PatentApplication(dataset_version_id=version.id, application_number=f"TEST-{i}",
            application_date=date(2020 + i, 1, 1), title=title, abstract=title,
            applicants=["Sample"], ipc_codes=["A01"], countries=["CN"], source_sheet="Sample", source_row=i + 3))
    db_session.flush()
    monkeypatch.setattr(get_settings(), "default_dataset_version_id", version.id)
    def chat(messages):
        if "同义术语" in messages[0]["content"]:
            return {"content": '{"terms":[]}'}
        return {"content": json.dumps({"intent": "statistics", "industry": "洗碗机", "goal": "态势分析"})}

    monkeypatch.setattr(model_provider, "chat", chat)
    def answer(messages, tools=None, on_delta=None):
        text = "本次按确认清单分析，样本量有限。"
        if on_delta:
            on_delta(text)
        return {"content": text}
    monkeypatch.setattr(model_provider, "stream_chat", answer)
    return version.id


def execute(client, key):
    jobs.execute_run(key)
    return client.get(f"/api/runs/{key}").json()


def submit(client, task, **values):
    return client.post(f"/api/runs/{task['id']}/inputs", json={
        "input_request_id": task["input_request"]["id"], "expected_scope_version_id": task["scope_version_id"],
        "values": values})


def rows(client, task, **filters):
    return client.get(f"/api/runs/{task['id']}/scope-candidates",
                      params={"input_request_id": task["input_request"]["id"], **filters}).json()


def create(client):
    project = client.post("/api/projects", json={"name": "专题测试"}).json()
    assert project["scope"]["status"] == "pending" and project["scope"]["application_count"] is None
    return project["id"]


def test_empty_topic_widens_once_and_freezes_only_filtered_members(client, sample, db_session):
    pid = create(client)
    task = execute(client, send(client, pid, "研究2020年至2021年洗碗机超声烘干技术的发展趋势"))
    req = task["input_request"]
    assert req["scope"]["industry"] == "洗碗机"
    assert req["include_count"] == 2
    assert req["original_topic"] == "洗碗机超声烘干"
    assert not client.get(f"/api/projects/{pid}").json()["scope"]["confirmed"]
    assert submit(client, task, confirmed=True).status_code == 202
    saved = client.get(f"/api/projects/{pid}").json()["scope"]
    assert saved["application_count"] == 2
    method = db_session.get(ScopeVersion, saved["id"]).content["fixed_selection"]["method"]
    assert method["attempts"][0]["included"] == 0
    assert method["attempts"][-1]["stage"] == "broaden"
    assert method["original_topic"] == req["original_topic"]
    from patentcompass_core.reports import scope_method
    description = scope_method({"scope": db_session.get(ScopeVersion, saved["id"]).content})
    assert "洗碗机超声烘干" in description and "扩大到「洗碗机」" in description
    from app.conversation_report import _report_title
    assert _report_title("洗碗机超声烘干专利导航", method) == "洗碗机专利导航报告（已扩大研究范围）"
    assert _report_title("洗碗机超声烘干专利导航", {}) == "洗碗机超声烘干专利导航"


@pytest.mark.parametrize("failed", [False, True])
def test_many_rejected_candidates_or_model_failure(client, sample, db_session, monkeypatch, failed):
    from app import scope_retrieval
    row = db_session.scalar(select(PatentApplication).where(PatentApplication.title == "dryer"))
    monkeypatch.setattr(scope_retrieval, "_hybrid", lambda *a: ({row.id}, None, None))
    monkeypatch.setattr(scope_retrieval, "_screen_batch", lambda *a, **kw: None if failed else {})
    pid = create(client)
    task = execute(client, send(client, pid, "研究洗碗机超声烘干技术的发展趋势"))
    req = task["input_request"]
    assert req["attempts"][0]["candidates"] == 1 and not req["attempts"][0]["included"]
    if failed:
        assert req["retry_search"] and not req["include_count"] and not req["broadened"]
    else:
        assert req["broadened"] and req["include_count"] == 3
    client.post(f"/api/runs/{task['id']}/cancel")
    assert client.get(f"/api/projects/{pid}").json()["scope"]["status"] == "pending"


def test_supplement_outage_does_not_broaden(client, sample, monkeypatch):
    from app.errors import AppError
    calls = []

    def reply(messages):
        if "同义术语" in messages[0]["content"]:
            calls.append(1)
            raise AppError(503, "MODEL_UNAVAILABLE", "unavailable")
        return {"content": '{"intent":"statistics","industry":"洗碗机"}'}

    monkeypatch.setattr(model_provider, "chat", reply)
    task = execute(client, send(client, create(client), "研究洗碗机超声烘干技术的发展趋势"))
    req = task["input_request"]
    assert req["retry_search"] and not req["broadened"] and not req["include_count"]
    assert len(calls) == 2


def test_supplement_reuses_screening_and_stops_at_first_valid_result(client, sample, db_session, monkeypatch):
    from app import scope_retrieval
    old = db_session.scalar(select(PatentApplication).where(PatentApplication.title == "控制器"))
    monkeypatch.setattr(scope_retrieval, "_hybrid", lambda *a: ({old.id}, None, None))

    def reply(messages):
        if "同义术语" in messages[0]["content"]:
            return {"content": '{"terms":["dryer"]}'}
        return {"content": '{"intent":"statistics","industry":"洗碗机"}'}

    evaluated = []

    def screen(ctx, plan, batch, verify=False):
        if not verify:
            evaluated.extend(row["title"] for row in batch)
        return {str(i): row["title"] for i, row in enumerate(batch, 1) if row["title"] == "洗碗机 dryer"}

    monkeypatch.setattr(model_provider, "chat", reply)
    monkeypatch.setattr(scope_retrieval, "_screen_batch", screen)
    task = execute(client, send(client, create(client), "研究洗碗机烘干机技术的发展趋势"))
    req = task["input_request"]
    assert evaluated.count("控制器") == 1
    assert [a["stage"] for a in req["attempts"]] == ["initial", "synonyms"]
    assert req["include_count"] == 1 and not req["broadened"]


def test_strict_and_old_empty_cards(client, sample, db_session):
    pid = create(client)
    task = execute(client, send(client, pid, "仅研究洗碗机超声烘干技术的发展趋势"))
    assert task["input_request"]["include_count"] == 0
    assert task["input_request"]["suggestions"][0]["topic"] == "洗碗机"
    assert submit(client, task, confirmed=True).status_code == 422
    # A legacy preview held a generated, invalid keyword, but had a hard year bound.
    old = execute(client, send(client, pid, "为研发团队生成一份洗碗机专利导航报告"))
    run = db_session.get(ResearchRun, old["id"])
    run.input_request = {**run.input_request, "scope": {"q": "研发团队生成一份洗碗机", "start": 2022},
                         "include_count": 0, "candidate_count": 0}
    db_session.flush()
    assert submit(client, old, recover=True).status_code == 202
    new = execute(client, old["id"])
    assert new["input_request"]["include_count"] == 1
    assert new["input_request"]["scope"]["industry"] == "洗碗机"
    assert submit(client, old, confirmed=True).status_code == 409


def test_agent_adopts_actual_ids_then_inherits_and_expands(client, sample, db_session):
    pid = create(client)
    url = f"/api/projects/{pid}"
    project = client.get(url).json()
    assert project["dataset_version_id"] == sample
    assert project["scope"]["status"] == "pending" and project["scope"]["application_count"] is None
    assert client.get(url + "/explore").json()["items"] == []
    assert client.get(url + "/explore?search_scope=dataset").json()["total_count"] == 6
    task = execute(client, send(client, pid, "研究洗碗机技术发展趋势"))
    req = task["input_request"]
    assert req["kind"] == "scope_proposal" and req["include_count"] == req["candidate_count"] == 3
    assert req["allowed_operations"] == ["replace"]
    assert rows(client, task, limit=1)["total_count"] == 3
    members = {r["id"] for r in rows(client, task)["items"]}
    assert submit(client, task, confirmed=True, operation="add").status_code == 409
    assert submit(client, task, confirmed=True, overrides={pid: "include"}).status_code == 422
    assert not db_session.scalar(select(AnalysisResult))
    assert submit(client, task, confirmed=True).status_code == 202
    assert submit(client, task, confirmed=True).status_code == 409
    done = execute(client, task["id"])
    assert done["status"] == "succeeded", done.get("error")
    assert set(db_session.get(AnalysisResult, done["result"]["analysis_id"]).patent_ids) == members
    scope = client.get(url).json()["scope"]
    assert scope["number"] == 1 and scope["application_count"] == 3
    supplement = execute(client, send(client, pid, "补充检索 dryer"))
    proposal = supplement["input_request"]
    assert (proposal["operation"], proposal["include_count"], proposal["overlap_count"]) == ("add", 2, 1)
    assert client.get(url).json()["scope"] == scope
    assert submit(client, supplement, confirmed=True).status_code == 202
    assert client.get(url).json()["scope"]["number"] == 2
    second = execute(client, send(client, pid, "生成态势分析"))
    assert second["status"] == "succeeded", second.get("error")
    assert db_session.get(AnalysisResult, second["result"]["analysis_id"]).summary["application_count"] == 4


def test_preview_requery_cancel_conflict_and_manual_review(client, sample, db_session):
    pid = create(client)
    url = f"/api/projects/{pid}"
    task = execute(client, send(client, pid, "研究洗碗机"))
    other = execute(client, send(client, pid, "研究洗碗机"))
    assert submit(client, task, requery=True, scope={"q": "nomatch"}).status_code == 202
    empty = execute(client, task["id"])
    assert empty["input_request"]["candidate_count"] == 0
    assert submit(client, empty, confirmed=True).status_code == 422
    assert submit(client, task, confirmed=True).status_code == 409
    assert submit(client, empty, requery=True, scope={"industry": "dryer"}).status_code == 202
    updated = execute(client, task["id"])
    page = rows(client, updated)["items"]
    assert len(page) == 2
    assert submit(client, updated, confirmed=True, overrides={page[0]["id"]: "review"}).status_code == 202
    assert submit(client, other, confirmed=True).status_code == 409
    saved = client.get(url).json()["scope"]
    assert saved["application_count"] == 1
    assert client.get(url + "/explore").json()["items"][0]["id"] == page[1]["id"]
    assert client.patch(url + "/scope", json={"expected_scope_version_id": saved["id"],
                       "changes": {"fixed_selection": None}}).status_code == 409
    cancel = execute(client, send(client, pid, "改做洗碗机研究"))
    assert cancel["input_request"]["operation"] == "new"
    assert client.post(f"/api/runs/{cancel['id']}/cancel").status_code == 200
    assert submit(client, cancel, confirmed=True).status_code == 409
    assert client.get(url).json()["scope"] == saved
    independent = execute(client, send(client, pid, "改做洗碗机研究"))
    response = submit(client, independent, confirmed=True, operation="new")
    assert response.status_code == 202, response.text
    research_id = response.json()["research_id"]
    assert client.get(url).json()["scope"] == saved
    assert client.get(url + "/explore", params={"research_id": research_id}).json()["research_count"] == 3
    assert execute(client, independent["id"])["status"] == "succeeded"


def test_legacy_goals_do_not_authorize_whole_database(client, sample, db_session):
    pid = create(client)
    url = f"/api/projects/{pid}"
    project = db_session.get(Project, pid)
    legacy = db_session.get(ScopeVersion, project.scope_version_id)
    legacy.confirmed = True
    legacy.content = {"industry": "洗碗机", "goal": "技术发展趋势"}
    db_session.flush()
    assert not client.get(url).json()["scope"]["confirmed"]
    for action in ("analyze", "generate_report"):
        key = client.post(url + "/runs", json={"action": action}).json()["run_id"]
        pending = execute(client, key)
        assert pending["input_request"]["include_count"] == 3
        assert not db_session.scalar(select(AnalysisResult))
    whole = execute(client, send(client, pid, "对全部2万件做总体分析"))
    assert whole["input_request"]["whole"] and whole["input_request"]["include_count"] == 6
    assert submit(client, whole, confirmed=True).status_code == 409
    assert submit(client, whole, confirmed=True, confirm_all=True).status_code == 202
    assert client.get(url).json()["scope"]["status"] == "all"
    assert db_session.get(ResearchRun, whole["id"]).scope_version_id != legacy.id


def test_narrowing_uses_only_existing_ids_and_duplicate_add_keeps_version(client, sample, db_session):
    pid = create(client)
    url = f"/api/projects/{pid}"
    first = execute(client, send(client, pid, "研究洗碗机"))
    assert submit(client, first, confirmed=True).status_code == 202
    original = client.get(url).json()["scope"]
    duplicate = execute(client, send(client, pid, "补充检索洗碗机"))
    assert submit(client, duplicate, confirmed=True).status_code == 202
    assert db_session.get(ResearchRun, duplicate["id"]).payload["scope_adopted"]["number"] == 1
    assert client.get(url).json()["scope"] == original
    smaller = execute(client, send(client, pid, "把研究范围缩小到 dryer"))
    assert smaller["input_request"]["within_scope"]
    assert [r["application_number"] for r in rows(client, smaller)["items"]] == ["TEST-2"]
    assert submit(client, smaller, confirmed=True).status_code == 202
    saved = client.get(url).json()["scope"]
    assert (saved["number"], saved["application_count"]) == (2, 1)


def test_dataset_changes_invalidate_previews(client, sample, db_session):
    pid = create(client)
    task = execute(client, send(client, pid, "研究洗碗机"))
    db_session.add(PatentApplication(dataset_version_id=sample, application_number="LATE", title="洗碗机",
        abstract="洗碗机", application_date=date(2024, 1, 1), source_sheet="Sample", source_row=10))
    db_session.flush()
    response = submit(client, task, confirmed=True)
    assert response.status_code == 409 and response.json()["code"] == "DATASET_CHANGED"
    assert client.get(f"/api/projects/{pid}").json()["scope"]["status"] == "pending"


def test_pending_legacy_project_retains_only_explicit_history(client, sample, db_session):
    pid = create(client)
    url = f"/api/projects/{pid}"
    first = execute(client, send(client, pid, "研究洗碗机"))
    assert submit(client, first, confirmed=True).status_code == 202
    analysis_id = execute(client, first["id"])["result"]["analysis_id"]
    project = db_session.get(Project, pid)
    assert project.current_analysis_id == analysis_id
    db_session.get(ScopeVersion, project.scope_version_id).content = {"industry": "洗碗机"}
    db_session.flush()
    assert not client.get(url).json()["current_analysis_id"]
    assert client.get(url + "/analysis").json()["status"] == "not_generated"
    saved = client.get(url + "/analysis", params={"analysis_id": analysis_id}).json()
    assert saved["snapshot_status"] == "stale" and saved["summary"]["application_count"] == 3
    next_run = execute(client, send(client, pid, "研究洗碗机"))
    assert next_run["input_request"]["kind"] == "scope_proposal"
    assert not db_session.get(ResearchRun, next_run["id"]).payload.get("analysis_id")
