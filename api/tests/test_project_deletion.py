from sqlalchemy import func, select
import pytest

from app.files import resolve_file, store_bytes
from app.jobs import execute_run
from app.models import (AnalysisResult, Chart, ChartVersion, Conversation, Dataset, DatasetVersion,
                        Material, MaterialBlock, Message, Project, Report, ReportVersion,
                        ResearchRun, ResearchVersion, RunEvent, RunStep, ScopeVersion,
                        SemanticMembership)
from test_api import api_dataset, client, confirm, run


def test_delete_project_removes_its_history_and_reports_but_preserves_shared_data(client, api_dataset, db_session):
    project = api_dataset["project"]
    project_id = project["id"]
    confirm(client, project)
    analyzed = run(client, project_id, "analyze")
    assert analyzed["status"] == "succeeded", analyzed
    generated = run(client, project_id, "generate_report", analysis_id=analyzed["result"]["analysis_id"])
    assert generated["status"] == "succeeded", generated
    report_id, version_id = generated["result"]["report_id"], generated["result"]["report_version_id"]
    original = client.get(f"/api/reports/{report_id}/versions/{version_id}").json()
    block = next(item for item in original["content"]["blocks"] if item["type"] == "paragraph")
    revised = client.post(f"/api/reports/{report_id}/revisions", json={
        "base_version_id": version_id, "expected_current_version_id": version_id,
        "block_id": block["id"], "replacement_text": "保留样本边界。"}).json()
    execute_run(revised["run_id"])
    assert client.get(f"/api/runs/{revised['run_id']}").json()["status"] == "succeeded"

    other = client.post("/api/projects", json={"name": "保留的项目"}).json()
    bound = client.put(f"/api/projects/{other['id']}/datasets", json={
        "expected_revision": 0, "dataset_version_ids": [api_dataset["import"]["dataset_version_id"]]})
    assert bound.status_code == 200
    conversation = Conversation(project_id=project_id, title="待删除历史")
    db_session.add(conversation)
    db_session.flush()
    db_session.add(Message(conversation_id=conversation.id, role="user", content="项目内的对话"))
    file = store_bytes(db_session, b"private material", "notes.docx", "material", project_id=project_id)
    private_path = resolve_file(file.key)
    material = Material(project_id=project_id, file_id=file.id, status="ready")
    db_session.add(material)
    db_session.flush()
    db_session.add(MaterialBlock(material_id=material.id, ordinal=0, kind="paragraph", location={}, text="项目资料", text_sha256="a" * 64))
    chart = db_session.scalar(select(Chart).where(Chart.project_id == project_id))
    if not db_session.scalar(select(ChartVersion.id).where(ChartVersion.chart_id == chart.id)):
        db_session.add(ChartVersion(chart_id=chart.id, number=1, option=chart.option, data=chart.data, data_sha256="b" * 64))
    analysis = db_session.scalar(select(AnalysisResult).where(AnalysisResult.project_id == project_id))
    db_session.add(SemanticMembership(analysis_id=analysis.id, application_id=analysis.patent_ids[0], taxonomy_version="test", status="classified", assignment={}))
    db_session.flush()
    conversation_id, material_id, chart_id = conversation.id, material.id, chart.id
    run_ids = list(db_session.scalars(select(ResearchRun.id).where(ResearchRun.project_id == project_id)))
    research_ids = list(db_session.scalars(select(ResearchVersion.id).where(ResearchVersion.report_id == report_id)))
    headers = {"Idempotency-Key": "delete-full-project"}
    response = client.delete(f"/api/projects/{project_id}", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"id": project_id, "deleted": True}
    assert client.delete(f"/api/projects/{project_id}", headers=headers).json() == response.json()
    for path in (f"/api/projects/{project_id}", f"/api/conversations/{conversation_id}",
                 f"/api/reports/{report_id}/versions/{version_id}", f"/api/materials/{material_id}", f"/api/charts/{chart_id}"):
        assert client.get(path).status_code == 404, path
    assert project_id not in {item["id"] for item in client.get("/api/projects?limit=200").json()["items"]}
    for model in (Conversation, AnalysisResult, Chart, Material, Report, ScopeVersion, ResearchRun):
        assert db_session.scalar(select(func.count()).select_from(model).where(model.project_id == project_id)) == 0
    assert db_session.scalar(select(func.count()).select_from(ResearchVersion).where(ResearchVersion.id.in_(research_ids))) == 0
    assert db_session.scalar(select(func.count()).select_from(ReportVersion).where(ReportVersion.report_id == report_id)) == 0
    for model in (RunEvent, RunStep):
        assert db_session.scalar(select(func.count()).select_from(model).where(model.run_id.in_(run_ids))) == 0
    assert not private_path.exists()
    assert client.get(f"/api/files/{file.id}").status_code == 404
    assert client.get(f"/api/projects/{other['id']}").json()["dataset_version_id"] == api_dataset["import"]["dataset_version_id"]
    assert client.get(f"/api/datasets/{api_dataset['import']['dataset_id']}/quality", params={"dataset_version_id": api_dataset["import"]["dataset_version_id"]}).status_code == 200
    assert client.get(f"/api/files/{api_dataset['import']['source_file_id']}").status_code == 200


@pytest.mark.parametrize("status", ["queued", "running", "waiting_input", "cancelling"])
def test_delete_project_with_unfinished_task_leaves_all_records_intact(client, project, db_session, status):
    project_id = project.id
    db_session.add(ResearchRun(owner_id=project.owner_id, project_id=project_id, kind="analyze", status=status, dispatch_pending=False))
    db_session.flush()
    response = client.delete(f"/api/projects/{project_id}")
    assert response.status_code == 409
    assert response.json()["code"] == "PROJECT_HAS_ACTIVE_TASKS"
    assert client.get(f"/api/projects/{project_id}").status_code == 200
    assert db_session.scalar(select(func.count()).select_from(ScopeVersion).where(ScopeVersion.project_id == project_id)) == 1


def test_delete_project_enforces_ownership_and_missing_project(client, project, db_session):
    project.owner_id = "someone-else"
    db_session.flush()
    response = client.delete(f"/api/projects/{project.id}")
    assert response.status_code == 404
    assert db_session.scalar(select(func.count()).select_from(Project).where(Project.id == project.id)) == 1


def test_delete_empty_project_and_repeated_new_request(client):
    project_id = client.post("/api/projects", json={"name": "空项目"}).json()["id"]
    assert client.delete(f"/api/projects/{project_id}").status_code == 200
    assert client.delete(f"/api/projects/{project_id}").status_code == 404


def test_project_file_referenced_by_shared_dataset_is_retained(client, project, db_session):
    file = store_bytes(db_session, b"shared source", "shared.xlsx", "raw", project_id=project.id)
    dataset = Dataset(owner_id=project.owner_id, name="共享数据", source_sha256=file.sha256)
    db_session.add(dataset)
    db_session.flush()
    db_session.add(DatasetVersion(dataset_id=dataset.id, source_file_id=file.id, status="ready"))
    db_session.flush()
    path = resolve_file(file.key)
    assert client.delete(f"/api/projects/{project.id}").status_code == 200
    assert path.exists()
    assert client.get(f"/api/files/{file.id}").status_code == 200
