"""Temporary exploratory evidence must not overwrite the confirmed study."""

import pytest
from sqlalchemy import select

from app import agent_runtime, exploration, jobs
from app.errors import AppError
from app.models import AnalysisResult, Message, PatentApplication, Project, ScopeVersion
from app.study_evidence import StudyQuery, read_study
from test_agent_runtime import client
from test_api import confirm
from test_conversation_study import route
from test_portable_agent import source


@pytest.fixture
def sample(client, db_session, source):
    inside, outside = db_session.scalars(select(PatentApplication).where(
        PatentApplication.dataset_version_id == source.dataset_version_id).order_by(PatentApplication.application_number)).all()
    outside.title, outside.abstract = "Battery chemistry", "A battery cell chemistry supports rechargeable energy storage."
    db_session.flush()
    adopted = confirm(client, {"id": source.id, "scope_version_id": source.scope_version_id}, q="camera")
    db_session.refresh(source)
    scope = db_session.get(ScopeVersion, adopted["id"])
    assert scope.content["fixed_selection"]["count"] == 1
    return scope, inside, outside


def test_temporary_selection_reads_exact_members_and_blocks_saved_analysis(db_session, source, sample, context_factory):
    scope, inside, outside = sample
    group = exploration.create_selection(db_session, source, None, exploration.Selection(
        version=source.dataset_version_id, scope=scope.id, search_scope="dataset", ids=[outside.id]))
    ctx = context_factory(source, kind="chat", payload={"explore_set_id": group["id"], "plan": {"action": "chat"}})
    findings = read_study(ctx, StudyQuery(literal=["battery"]))
    assert findings["total"] == 1 and findings["literal"] == {"battery": 1}
    assert [row["id"] for row in findings["records"]] == [outside.id]
    assert findings["selection_id"] == group["id"] and findings["scope_version_id"] == scope.id

    state = {"skills": {"patent-evidence-qa": {}}}
    for tool in ("search_patents", "compute_statistics"):
        arguments = {"request": {"dataset_version_ids": ctx.dataset_version_ids, "scope": scope.content}}
        agent_runtime._scope_tool(ctx, state, tool, arguments)
        assert arguments["request"]["scope"] == {"application_ids": [outside.id]}
    agent_runtime._scope_tool(ctx, state, "get_patent", {"patent_id": outside.id})
    with pytest.raises(AppError) as denied:
        agent_runtime._scope_tool(ctx, state, "get_patent", {"patent_id": inside.id})
    assert denied.value.code == "PATENT_NOT_FOUND"
    with pytest.raises(AppError) as denied:
        agent_runtime._scope_tool(ctx, state, "start_agent_task", {"request": {"project_id": source.id, "action": "analyze"}})
    assert denied.value.code == "TEMPORARY_SELECTION"


def test_dataset_exploration_chat_does_not_change_research_basis(client, db_session, source, sample, monkeypatch):
    scope, inside, outside = sample
    scope_id = scope.id
    group = client.post(f"/api/projects/{source.id}/explore", json={"version": source.dataset_version_id,
        "scope": scope_id, "search_scope": "dataset", "ids": [outside.id]}).json()
    route(monkeypatch, "evidence", query={"literal": ["battery"]})
    selected = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {
        "content": "核查带入专利中原词 battery 的命中件数", "selection_id": group["id"], "action": "auto"}})
    assert selected.status_code == 202, selected.text
    turn = selected.json()

    def finish(run_id):
        jobs.execute_run(run_id)
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "succeeded", run.get("error")
        return run, next(step["result"] for step in run["steps"] if step["key"] == "study_evidence")

    selected_run, selected_facts = finish(turn["run_id"])
    assert selected_facts["total"] == 1 and selected_facts["literal"] == {"battery": 1}
    assert selected_facts["selection_id"] == group["id"]
    db_session.expire_all()
    answer = db_session.get(Message, selected_run["result"]["message_id"])
    assert answer.reference["selection_id"] == group["id"]
    assert answer.reference["scope_version_id"] == scope_id

    url = f"/api/conversations/{turn['conversation_id']}/messages"
    full = client.post(url, json={"content": "在全库检索原词 battery", "action": "auto"}).json()
    _, full_facts = finish(full["run_id"])
    assert full_facts["total"] == 2 and full_facts["literal"] == {"battery": 1}
    assert full_facts["search_scope"] == "dataset"
    normal = client.post(url, json={"content": "在当前研究范围检索原词 battery", "action": "auto"}).json()
    _, normal_facts = finish(normal["run_id"])
    assert normal_facts["total"] == 1 and normal_facts["literal"] == {"battery": 0}
    assert "search_scope" not in normal_facts
    db_session.expire_all()
    assert db_session.get(Project, source.id).scope_version_id == scope_id
    assert db_session.scalar(select(AnalysisResult).where(AnalysisResult.project_id == source.id)) is None
