from io import BytesIO

import openpyxl
import pytest

from app.jobs import execute_run
from app.main import update_scope
from app.models import Evidence, Project, ResearchRun
from test_api import client, confirm


@pytest.fixture
def api_dataset(client):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["申请号", "发明名称", "摘要", "申请日", "公开（公告）号", "公开（公告）日", "申请（专利权）人", "IPC分类号"])
    for year, number, title in [(2020, "WO2020CN12345", "water filtration"), (2024, "WO2024CN12346", "heat recovery")]:
        sheet.append([number, title, "Synthetic " + title, f"{year}-01-02", f"WO{year}000123A1", f"{year}-09-01", "合成企业", "F28D1/00"])
    stream = BytesIO()
    book.save(stream)
    project = client.post("/api/projects", json={"name": "合成水处理", "scope": {}}).json()
    response = client.post("/api/datasets/imports", files={"file": ("合成水处理.xlsx", stream.getvalue())})
    assert response.status_code == 202, response.text
    task = response.json()
    dataset = next(row for row in client.get("/api/datasets").json()["items"] if row["id"] == task["dataset_id"])
    assert dataset["name"] == "合成水处理"
    execute_run(task["run_id"])
    bound = client.put(f"/api/projects/{project['id']}/datasets", json={"expected_revision": 0,
                       "dataset_version_ids": [task["dataset_version_id"]]})
    assert bound.status_code == 200, bound.text
    return {"project": bound.json(), "import": task}


def set_narrow_scope(client, project):
    scope = confirm(client, project, end=2021)
    assert scope["content"]["fixed_selection"]["count"] == 1


def test_dataset_exploration_does_not_change_research_scope(client, api_dataset):
    project = api_dataset["project"]
    set_narrow_scope(client, project)
    path = f"/api/projects/{project['id']}/explore"
    research = client.get(path).json()
    assert research["search_scope"] == "research"
    assert research["dataset_count"] == 2
    assert research["research_count"] == research["total_count"] == research["base_count"] == 1
    inside = research["items"][0]
    assert inside["in_research"] is True

    first = client.get(path, params={"search_scope": "dataset", "offset": 0, "limit": 1}).json()
    second = client.get(path, params={"search_scope": "dataset", "offset": 1, "limit": 1}).json()
    outside = first["items"][0]
    assert outside["date"].startswith("2024") and outside["in_research"] is False
    assert second["items"] == [inside]
    for page in (first, second):
        assert page["search_scope"] == "dataset"
        assert page["total_count"] == page["base_count"] == page["dataset_count"] == 2
        assert page["research_count"] == page["research_overlap_count"] == page["scope_application_count"] == 1
        assert page["scope"] == research["scope"]
    assert client.get(f"{path}/{outside['id']}").status_code == 404
    detail = client.get(f"{path}/{outside['id']}", params={"search_scope": "dataset"})
    assert detail.status_code == 200 and detail.json()["in_research"] is False
    assert detail.json()["item"] == outside

    args = {"version": research["version"], "scope": research["scope"]}
    filtered = client.post(path, json={**args, "search_scope": "research", "start": 2024}).json()
    assert filtered["count"] == 0
    whole = client.post(path, json={**args, "search_scope": "dataset", "ipc": "F28D1/00"}).json()
    assert whole["count"] == 2
    for offset, expected in enumerate((outside, inside)):
        saved_page = client.get(path, params={"selection_id": whole["id"], "offset": offset, "limit": 1}).json()
        assert saved_page["total_count"] == 2 and saved_page["research_overlap_count"] == 1
        assert saved_page["items"] == [expected]
    narrowed = client.post(path, json={**args, "search_scope": "selection", "parent": whole["id"], "start": 2024}).json()
    assert narrowed["count"] == 1
    result = client.get(path, params={"selection_id": narrowed["id"], "search_scope": "research"}).json()
    assert result["search_scope"] == "selection" and result["items"] == [outside]
    assert result["base_count"] == 2 and result["total_count"] == 1
    assert result["research_count"] == 1 and result["research_overlap_count"] == 0
    assert client.post(path, json={**args, "search_scope": "selection"}).status_code == 422
    assert client.post(path, json={**args, "search_scope": "dataset", "parent": narrowed["id"]}).status_code == 422
    assert client.post(path, json={**args, "parent": narrowed["id"], "ids": [inside["id"]]}).status_code == 409
    assert client.post(path, json={**args, "search_scope": "research", "ids": [outside["id"]]}).status_code == 409
    for action in ("classify", "report"):
        response = client.post(path + "/actions", json={"action": action, "selection_id": narrowed["id"]})
        assert response.status_code == 409 and response.json()["code"] == "OUTSIDE_RESEARCH_SCOPE"
    assert client.get(path).json() == research


def test_dataset_exploration_respects_fixed_scope_and_legacy_sets(client, api_dataset, db_session):
    project = api_dataset["project"]
    confirm(client, project)
    path = f"/api/projects/{project['id']}/explore"
    root = client.get(path).json()
    args = {"version": root["version"], "scope": root["scope"]}
    one, two = [row["id"] for row in root["items"]]
    group = client.post(path, json={**args, "ids": [one]}).json()
    evidence = db_session.get(Evidence, group["id"])
    evidence.content = {k: v for k, v in evidence.content.items() if k not in {"search_scope", "base_count"}}
    db_session.commit()
    legacy = client.get(path, params={"selection_id": group["id"]}).json()
    assert legacy["search_scope"] == "research" and legacy["base_count"] == 2
    assert legacy["total_count"] == legacy["research_overlap_count"] == 1

    scope = update_scope(db_session, db_session.get(Project, project["id"]), root["scope"], {}, True,
                         selection={"id": group["id"], "version": root["version"], "count": 1})
    db_session.commit()
    dataset = client.get(path, params={"search_scope": "dataset"}).json()
    assert dataset["total_count"] == 2 and dataset["research_count"] == dataset["scope_application_count"] == 1
    assert {row["id"]: row["in_research"] for row in dataset["items"]} == {one: True, two: False}
    assert client.get(path, params={"selection_id": group["id"]}).json()["historical"] is True
    group = client.post(path, json={"version": root["version"], "scope": scope.id,
                                   "search_scope": "dataset", "ids": [two]}).json()
    assert group["count"] == 1
    selected = client.get(path, params={"selection_id": group["id"], "limit": 1}).json()
    assert selected["research_overlap_count"] == 0 and selected["items"][0]["id"] == two


def test_dataset_semantic_results_keep_rank_and_neighbor_metadata(client, api_dataset, monkeypatch):
    from app import data_service
    from app.config import get_settings
    from test_api import run

    project = api_dataset["project"]
    set_narrow_scope(client, project)
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://test.invalid/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "controlled-key")
    monkeypatch.setattr(settings, "embedding_model", "controlled-explore-test")
    monkeypatch.setattr(data_service, "embed", lambda texts: [[1., 0.] if "filtration" in text.lower() else [0., 1.] for text in texts])
    indexed = run(client, project["id"], "index")
    assert indexed["status"] == "succeeded", indexed
    path = f"/api/projects/{project['id']}/explore"
    root = client.get(path).json()
    group = client.post(path, json={"version": root["version"], "scope": root["scope"], "search_scope": "dataset",
                                   "mode": "semantic", "q": "filtration"}).json()
    assert group["count"] == 2
    first = client.get(path, params={"selection_id": group["id"], "limit": 1}).json()
    second = client.get(path, params={"selection_id": group["id"], "offset": 1, "limit": 1}).json()
    one, two = first["items"][0], second["items"][0]
    assert one["number"] == "WO2020CN12345" and two["number"] == "WO2024CN12346"
    detail = client.get(f"{path}/{one['id']}", params={"selection_id": group["id"]}).json()
    assert detail["item"] == one
    assert len(detail["similar"]) == 1
    assert {key: detail["similar"][0][key] for key in ("id", "number", "title")} == {
        key: two[key] for key in ("id", "number", "title")}


def import_second_library(client):
    from test_api import source_bytes

    imported = client.post("/api/datasets/imports", files={"file": ("other.xlsx", source_bytes())}).json()
    execute_run(imported["run_id"])
    return imported["dataset_version_id"]


def test_cross_dataset_search_and_adoption_are_separate(client, api_dataset, db_session):
    project = api_dataset["project"]
    project_path = f"/api/projects/{project['id']}"
    path = project_path + "/explore"
    pending = client.get(path).json()
    assert pending["dataset_count"] == 2 and pending["research_count"] is None
    assert pending["items"] == [] and not pending["confirmed"]
    original = client.get(path, params={"search_scope": "dataset"}).json()
    original_member = original["items"][0]["id"]
    unconfirmed = client.post(path, json={"version": original["version"], "scope": original["scope"],
                                         "search_scope": "research", "ids": [original_member]})
    assert unconfirmed.status_code == 409
    chosen = client.post(path, json={"version": original["version"], "scope": original["scope"],
                                     "search_scope": "dataset", "ids": [original_member]}).json()
    fixed = client.post(path + "/scope", json={"selection_id": chosen["id"], "operation": "replace",
                        "expected_scope_version_id": original["scope"], "confirmed": True,
                        "expected_revision": project["revision"]}).json()
    scope_id = fixed["scope_version_id"]
    before = client.get(project_path).json()
    other = import_second_library(client)
    page = client.get(path, params={"search_scope": "dataset", "search_dataset_version_id": other, "limit": 1}).json()
    assert page["version"] == other and page["research_version"] == original["version"]
    assert page["cross_dataset"] and not page["historical"]
    assert (page["dataset_count"], page["research_count"], page["research_overlap_count"]) == (2, 1, 0)
    assert page["scope"] == scope_id and not page["items"][0]["in_research"]
    member = page["items"][0]["id"]
    assert client.get(f"{path}/{member}", params={"search_scope": "dataset", "search_dataset_version_id": other}).json()["item"] == page["items"][0]
    assert client.get(f"{path}/{member}").status_code == 404
    assert client.get(path, params={"search_scope": "research", "search_dataset_version_id": other}).json()["version"] == original["version"]
    args = {"version": other, "scope": scope_id, "ids": [member]}
    cross = client.post(path, json={**args, "search_scope": "dataset"}).json()
    assert cross["count"] == 1
    nested = client.post(path, json={**args, "search_scope": "selection", "parent": cross["id"]}).json()
    saved = client.get(path, params={"selection_id": nested["id"], "search_dataset_version_id": original["version"]}).json()
    assert saved["version"] == other and not saved["historical"] and saved["research_overlap_count"] == 0
    assert client.post(path, json={**args, "search_scope": "research"}).status_code == 409
    for action in ("classify", "report"):
        assert client.post(path + "/actions", json={"action": action, "selection_id": cross["id"]}).status_code == 409
    binding = client.put(project_path + "/datasets", json={"expected_revision": before["revision"],
                                                            "dataset_version_ids": [other]})
    assert binding.status_code == 409 and binding.json()["code"] == "CROSS_DATASET_ADOPTION_REQUIRED"
    assert client.get(project_path).json() == before

    request = {"selection_id": cross["id"], "expected_scope_version_id": scope_id,
               "expected_revision": before["revision"]}
    preview = client.post(path + "/scope", json={**request, "operation": "replace", "preview": True}).json()
    assert preview["cross_dataset"] and preview["previous_version"] == original["version"] and preview["new_version"] == other
    assert (preview["previous_count"], preview["new_count"]) == (1, 1)
    assert client.post(path + "/scope", json={**request, "operation": "add", "confirmed": True}).status_code == 409
    assert client.post(path + "/scope", json={**request, "operation": "replace"}).status_code == 409
    stale = client.post(path + "/scope", json={**request, "operation": "replace", "confirmed": True,
                                               "expected_revision": before["revision"] - 1})
    assert stale.status_code == 409
    assert client.get(project_path).json() == before

    created = client.post(path + "/scope", json={**request, "operation": "new", "confirmed": True})
    assert created.status_code == 200, created.text
    draft = client.get(path, params={"research_id": created.json()["research_id"]}).json()
    assert draft["version"] == other and [row["id"] for row in draft["items"]] == [member]
    assert client.get(path).json()["version"] == original["version"]
    replaced = client.post(path + "/scope", json={**request, "operation": "replace", "confirmed": True})
    assert replaced.status_code == 200, replaced.text
    current = client.get(path).json()
    assert current["version"] == other and [row["id"] for row in current["items"]] == [member] and current["confirmed"]
    history = client.get(path, params={"selection_id": chosen["id"]}).json()
    assert history["historical"] and history["version"] == original["version"] and history["items"][0]["id"] == original_member
    assert client.post(path + "/scope", json={**request, "operation": "replace", "confirmed": True}).status_code == 409


def test_cross_dataset_research_preserves_report_and_temporary_chat(client, api_dataset, db_session):
    from test_api import run

    project = api_dataset["project"]
    set_narrow_scope(client, project)
    generated = run(client, project["id"], "generate_report")
    assert generated["status"] == "succeeded", generated
    report_id, report_version, research_id = (generated["result"][key] for key in
                                             ("report_id", "report_version_id", "research_id"))
    report_path = f"/api/reports/{report_id}/versions/{report_version}"
    before = client.get(report_path).json()
    project_path = f"/api/projects/{project['id']}"
    path = project_path + "/explore"
    other = import_second_library(client)
    page = client.get(path, params={"research_id": research_id, "search_scope": "dataset",
                                    "search_dataset_version_id": other}).json()
    member = page["items"][0]["id"]
    cross = client.post(path, json={"research_id": research_id, "version": other, "scope": page["scope"],
                                    "search_scope": "dataset", "ids": [member]}).json()
    conversation = client.post(f"/api/research-versions/{research_id}/conversation").json()["conversation_id"]
    chat = client.post(f"/api/conversations/{conversation}/messages", json={"content": "核对该专利", "action": "chat",
                        "selection_id": cross["id"], "research_id": research_id})
    assert chat.status_code == 202, chat.text
    task = db_session.get(ResearchRun, chat.json()["run_id"])
    assert task.dataset_version_ids == [other] and task.payload["explore_set_id"] == cross["id"]
    research = client.get(path, params={"research_id": research_id}).json()
    assert research["version"] == before["dataset_version_ids"][0] and research["scope"] == before["scope_version_id"]
    from app.models import ResearchVersion
    db_session.expire_all()
    revision = db_session.get(ResearchVersion, research_id).revision
    replaced = client.post(path + "/scope", json={"research_id": research_id, "selection_id": cross["id"],
                           "expected_scope_version_id": research["scope"], "expected_revision": revision,
                           "operation": "replace", "confirmed": True})
    assert replaced.status_code == 200, replaced.text
    assert client.get(path, params={"research_id": research_id}).json()["items"][0]["id"] == member
    latest_report = client.get(report_path).json()
    for key in ("content", "scope_version_id", "dataset_version_ids", "analysis_id"):
        assert latest_report[key] == before[key]


def test_default_library_is_explicit_and_survives_new_imports(client, api_dataset, monkeypatch, db_session):
    from uuid import uuid4
    from app.agent_contracts import ProjectCreate
    from app.agent_service import _execute
    from app.config import get_settings
    from app.models import Dataset, DatasetVersion

    default = api_dataset["import"]["dataset_version_id"]
    settings = get_settings()
    monkeypatch.setattr(settings, "default_dataset_version_id", default)
    other = import_second_library(client)
    libraries = client.get("/api/exploration/versions").json()["items"]
    assert libraries[0]["id"] == default and libraries[0]["default"]
    assert any(row["id"] == other and not row["default"] for row in libraries)
    project = client.post("/api/projects", json={"name": "默认数据库"}).json()
    assert project["dataset_version_id"] == default
    agent_project = _execute(db_session, "create_agent_project", ProjectCreate(name="Agent 默认数据库"))
    assert agent_project["dataset_version_id"] == default

    version = db_session.get(DatasetVersion, default)
    data = db_session.get(Dataset, version.dataset_id)
    data.owner_id = "other-owner"
    db_session.commit()
    unknown = client.post("/api/projects", json={"name": "无权默认数据库"}).json()
    assert unknown["dataset_version_id"] is None
    path = f"/api/projects/{unknown['id']}/explore"
    assert client.get(path, params={"search_scope": "dataset", "search_dataset_version_id": default}).status_code == 404
    explicit = client.get(path, params={"search_scope": "dataset", "search_dataset_version_id": other}).json()
    assert explicit["version"] == other and explicit["research_version"] is None and not explicit["historical"]
    monkeypatch.setattr(settings, "default_dataset_version_id", uuid4())
    assert client.post("/api/projects", json={"name": "无效默认数据库"}).json()["dataset_version_id"] is None
