"""Keep patent selections grounded across the workbench, reply, and stored message."""

from sqlalchemy import select

from app import jobs
from app.models import AnalysisResult, DatasetVersion, Message, PatentApplication, Project
from test_agent_runtime import client
from test_conversation_answer_versions import answers, initial, reanswer
from test_portable_agent import source


def evidence_url(project, patent, **query):
    args = "&".join(f"{key}={value}" for key, value in query.items())
    return f"/api/projects/{project.id}/patents/{patent.id}/evidence?{args}"


def test_fixed_group_keeps_all_twelve_references_after_version_switch(client, source, db_session, answers):
    base = db_session.get(DatasetVersion, source.dataset_version_id)
    sample = db_session.scalar(select(PatentApplication).where(PatentApplication.dataset_version_id == base.id))
    db_session.add_all([PatentApplication(dataset_version_id=base.id, application_number=f"GROUP-{i}",
        application_date=sample.application_date, title=sample.title, abstract=sample.abstract,
        source_sheet="Sample", source_row=i+4) for i in range(10)])
    other = DatasetVersion(dataset_id=base.dataset_id, source_file_id=base.source_file_id, status="ready")
    db_session.add(other)
    db_session.flush()
    from app.models import ScopeVersion
    scope = db_session.get(ScopeVersion, source.scope_version_id)
    scope.confirmed, scope.content = False, {}
    db_session.flush()
    url = f"/api/projects/{source.id}/explore"
    group = client.post(url, json={"version": base.id, "scope": source.scope_version_id, "search_scope": "dataset"}).json()
    ids = [row["id"] for row in client.get(url, params={"search_scope": "dataset"}).json()["items"]]
    assert group["count"] == len(ids) == 12
    turn, path = initial(client, source, selection_id=group["id"])
    jobs.execute_run(turn["run_id"])
    bound = client.put(f"/api/projects/{source.id}/datasets", json={
        "dataset_version_ids": [other.id], "expected_revision": client.get(f"/api/projects/{source.id}").json()["revision"]})
    assert bound.status_code == 200
    refs = client.get(path + "/messages").json()["items"][0]["patent_references"]
    assert [item["application_id"] for item in refs] == ids
    saved = client.get(url, params={"selection_id": refs[0]["selection_id"]}).json()
    assert saved["historical"] and saved["version"] == base.id
    assert [item["id"] for item in saved["items"]] == ids


def test_patent_evidence_from_search_round_trips_through_response_and_historical_messages(client, source, db_session, answers):
    patent = db_session.scalar(select(PatentApplication).where(PatentApplication.dataset_version_id == source.dataset_version_id))
    key = {"source_kind": "project", "source_id": source.id}
    detail = client.get(evidence_url(source, patent, **key))
    assert detail.status_code == 200, detail.text
    assert detail.json()["source_file_name"] == "source.xlsx"
    assert detail.json()["abstract"] == patent.abstract
    turn, path = initial(client, source, content="", patent_references=[{"application_id": patent.id, **key}])
    jobs.execute_run(turn["run_id"])
    messages = client.get(path + "/messages").json()["items"]
    assert messages[0]["patent_references"][0]["dataset_version_id"] == patent.dataset_version_id
    assert messages[-1]["reference"]["citations"][0]["application_id"] == patent.id
    assert any(patent.abstract in item["content"] for item in answers[-1])
    source.dataset_version_id = None
    db_session.flush()
    assert client.get(evidence_url(source, patent, **key)).status_code == 404
    for origin in messages:
        params = {"source_kind": "message", "source_id": origin["id"]}
        historic = client.get(evidence_url(source, patent, **params))
        assert historic.status_code == 200, historic.text
        assert historic.json()["dataset_version_id"] == patent.dataset_version_id
    state = client.get(path + "/answer-versions").json()
    alternative = reanswer(client, path, state).json()
    jobs.execute_run(alternative["run_id"])
    assert any(patent.abstract in item["content"] for item in answers[-1])
    assert client.get(path + "/messages").json()["items"][0]["patent_references"][0]["application_id"] == patent.id


def test_direction_requires_real_support_and_rejects_cross_project_and_forged_sources(client, source, db_session, answers):
    patent = db_session.scalar(select(PatentApplication).where(PatentApplication.dataset_version_id == source.dataset_version_id))
    run = jobs.create_run(db_session, "analyze", source)
    run.status = "succeeded"
    proof = {"application_id": patent.id, "quote": "A camera supports autonomous landing"}
    items = [{"id": "confirmed-direction", "basis": "evidence", "evidence": [proof]},
             {"id": "simulated-direction", "basis": "mock", "evidence": [proof]}]
    analysis = AnalysisResult(project_id=source.id, run_id=run.id, scope_version_id=source.scope_version_id,
                              dataset_version_ids=[source.dataset_version_id], patent_ids=[patent.id],
                              views={"opportunities": {"data": {"items": items}}})
    other = Project(owner_id=source.owner_id, name="另一个项目", dataset_version_id=source.dataset_version_id)
    db_session.add_all([other, analysis])
    db_session.flush()
    key = {"source_kind": "analysis", "source_id": analysis.id, "direction_id": "confirmed-direction"}
    detail = client.get(evidence_url(source, patent, **key))
    assert detail.status_code == 200, detail.text
    assert detail.json()["quote"] == proof["quote"]
    assert client.get(evidence_url(other, patent, **key)).status_code == 404
    assert client.get(evidence_url(source, patent, **{**key, "direction_id": "simulated-direction"})).status_code == 404
    reference = {"application_id": patent.id, **key}
    turn, path = initial(client, source, patent_references=[reference, reference])
    jobs.execute_run(turn["run_id"])
    stored = client.get(path + "/messages").json()["items"][0]["patent_references"]
    assert len(stored) == 1 and stored[0]["quote"] == proof["quote"]
    denied = client.post(f"/api/projects/{other.id}/conversations", json={"initial_message": {"content": "测试",
        "patent_references": [{"application_id": patent.id, "source_kind": "message", "source_id": turn["message_id"]}]}})
    assert denied.status_code == 404 and denied.json()["code"] == "PATENT_EVIDENCE_NOT_FOUND"
    assert not db_session.get(Message, turn["message_id"]).answer_hidden
