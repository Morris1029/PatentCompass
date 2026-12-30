from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import event, select

from app import chart_service, data_service, exploration
from app.config import get_settings
from app.errors import AppError
from app.models import (AnalysisResult, Chart, ChartVersion, Dataset, DatasetVersion, PatentApplication, PatentEmbedding,
                        ResearchRun, ScopeVersion, SemanticMembership, StoredFile, new_id)
from patentcompass_core.retrieval import keyword_score, reciprocal_rank_fusion, text_hash
from test_api import client


@pytest.fixture
def search_sample(db_session, project):
    file = StoredFile(owner_id=project.owner_id, kind="upload", key="upload/search.xlsx", original_name="search.xlsx",
                      media_type="application/octet-stream", sha256="e" * 64, size=1)
    dataset = Dataset(owner_id=project.owner_id, name="Query bounds", source_sha256="e" * 64)
    db_session.add_all([file, dataset])
    db_session.flush()
    version = DatasetVersion(dataset_id=dataset.id, source_file_id=file.id, status="ready")
    db_session.add(version)
    db_session.flush()
    project.dataset_version_id = version.id
    db_session.get(ScopeVersion, project.scope_version_id).content = {"end": 2023}
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    rows = []
    for offset, (year, title, abstract) in enumerate([
        (2023, "Camera camera", "camera"), (2020, "camera", "Camera camera"),
        (2022, "Optical drive", "camera"), (2021, "Optical drive", "infrared"),
        (2023, "Navigation", "platform"), (2024, "Camera outside", "camera"),
    ]):
        rows.append(PatentApplication(dataset_version_id=version.id, application_number=f"P{offset}",
                    application_date=date(year, 1, 1), title=title, abstract=abstract, created_at=base + timedelta(seconds=offset // 2),
                    source_sheet="Sheet1", source_row=offset + 2))
    db_session.add_all(rows)
    db_session.flush()
    records = [{"id": row.id, "date": row.application_date, "created_at": row.created_at,
                "title": row.title, "abstract": row.abstract} for row in rows]
    for row in rows:
        db_session.expunge(row)
    return records


def test_field_page_materializes_only_limit_plus_one_and_preserves_existing_order(db_session, project, search_sample, client):
    expected = [row["id"] for row in sorted(search_sample[:-1], key=lambda row: (row["created_at"], row["id"]))]
    loaded = []

    def on_load(session, row):
        if isinstance(row, PatentApplication):
            loaded.append(row.id)

    event.listen(db_session, "loaded_as_persistent", on_load)
    try:
        found = data_service.search_patents(db_session, project, {"mode": "field"}, page_size=2)
    finally:
        event.remove(db_session, "loaded_as_persistent", on_load)
    assert len(loaded) == 3
    assert [row.id for row in found["items"]] == expected[:2]
    assert found["candidate_count"] == found["total"] == found["scope_application_count"] == 5
    path = f"/api/projects/{project.id}/patents"
    second = client.get(path, params={"mode": "field", "limit": 2, "cursor": found["next_cursor"]}).json()
    assert [row["id"] for row in second["items"]] == expected[2:4]
    third = client.get(path, params={"mode": "field", "limit": 2, "cursor": second["next_cursor"]}).json()
    assert [row["id"] for row in third["items"]] == expected[4:]
    assert third["next_cursor"] is None and third["total"] == 5
    keywords = client.get(path, params={"mode": "keywords", "q": "camera", "limit": 1}).json()
    assert keywords["total"] == keywords["candidate_count"] == 3
    assert keywords["scope_application_count"] == 5 and len(keywords["items"]) == 1
    assert client.get(path, params={"cursor": "invalid!"}).status_code == 422


def test_search_digest_is_automatic_exact_and_private(db_session, search_sample):
    from app.resource_service import record

    patent = db_session.get(PatentApplication, search_sample[0]["id"])
    assert patent.search_text_sha256 == text_hash(search_sample[0])
    patent.title = "航拍相机\\测试"
    patent.abstract = "第一行\nsecond line\\n"
    db_session.flush()
    db_session.refresh(patent)
    assert patent.search_text_sha256 == text_hash({"title": patent.title, "abstract": patent.abstract})
    assert "search_text_sha256" not in record(patent)


def test_database_hybrid_rank_is_exact_and_reads_only_requested_documents(db_session, project, search_sample, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://test.invalid")
    monkeypatch.setattr(settings, "embedding_api_key", "controlled")
    monkeypatch.setattr(settings, "embedding_model", "query-bounds")
    monkeypatch.setattr(data_service, "embed", lambda texts: [[1., 0.] for _ in texts])
    vectors = [[0., 1.], [1., 0.], [1., 0.], [1., 0.], [-1., 0.]]
    for row, vector in zip(search_sample, vectors):
        db_session.add(PatentEmbedding(application_id=row["id"], model=settings.embedding_model, dimension=2,
                       text_sha256=text_hash(row), embedding=vector))
    db_session.flush()
    semantic = [row["id"] for _, row in sorted(zip(vectors, search_sample), key=lambda pair: (-pair[0][0], pair[1]["id"]))[:3]]
    keywords = [row["id"] for row in sorted(search_sample[:3], key=lambda row: (-keyword_score(row, "camera"), row["id"]))]
    expected, scores = reciprocal_rank_fusion([semantic, keywords], 3)
    found = data_service.search_patents(db_session, project, {"mode": "hybrid", "q": "camera", "candidate_limit": 3}, ids_only=True)
    assert found["items"] == expected and found["scores"] == scores
    loaded = []
    sql = []

    def on_load(session, row):
        if isinstance(row, PatentApplication):
            loaded.append(row.id)

    def capture(connection, cursor, statement, parameters, context, executemany):
        sql.append(statement.lower())

    event.listen(db_session, "loaded_as_persistent", on_load)
    event.listen(db_session.bind, "before_cursor_execute", capture)
    try:
        first = data_service.search_patents(db_session, project, {"mode": "hybrid", "q": "camera", "candidate_limit": 3}, page_size=1)
    finally:
        event.remove(db_session, "loaded_as_persistent", on_load)
        event.remove(db_session.bind, "before_cursor_execute", capture)
    assert loaded == expected[:1]
    assert sum("patent_embeddings" in query and "sha256" in query for query in sql) == 1
    assert any("search_text_sha256" in query for query in sql)
    assert not any("sha256(" in query for query in sql)
    ranking = next(query for query in sql if "<=>" in query)
    assert "any (" in ranking and "uuid[]" in ranking and "sha256" not in ranking and "vector_norm" not in ranking
    assert first["total"] is None and first["candidate_count"] == 3 and first["scope_application_count"] == 5
    rest = data_service.search_patents(db_session, project, {"mode": "hybrid", "q": "camera", "candidate_limit": 3},
                                       page_size=2, cursor=first["next_cursor"], ids_only=True)
    assert rest["items"] == expected[1:] and rest["next_cursor"] is None
    # A changed model dimension remains a deterministic error even when only page one was requested.
    monkeypatch.setattr(data_service, "embed", lambda texts: [[1., 0., 0.] for _ in texts])
    with pytest.raises(AppError) as error:
        data_service.search_patents(db_session, project, {"mode": "semantic", "q": "camera"}, page_size=1)
    assert error.value.code == "EMBEDDING_DIMENSION_MISMATCH"
    embedding = db_session.scalar(select(PatentEmbedding).where(PatentEmbedding.application_id == search_sample[0]["id"]))
    embedding.text_sha256 = "0" * 64
    db_session.flush()
    monkeypatch.setattr(data_service, "embed", lambda texts: pytest.fail("incomplete index must not call the model"))
    with pytest.raises(AppError) as error:
        data_service.search_patents(db_session, project, {"mode": "semantic", "q": "camera"}, page_size=1)
    assert error.value.code == "EMBEDDING_INDEX_NOT_READY"


def test_explore_history_and_frozen_set_preserve_intersections(db_session, project, search_sample):
    inside, outside = search_sample[0]["id"], search_sample[-1]["id"]
    selection = exploration.create_selection(db_session, project, None, exploration.Selection(
        version=project.dataset_version_id, scope=project.scope_version_id, search_scope="dataset", end=2023))
    scope = db_session.get(ScopeVersion, project.scope_version_id)
    scope.content = {**scope.content, "fixed_selection": {**selection, "version": project.dataset_version_id}}
    db_session.flush()
    run = ResearchRun(owner_id=project.owner_id, project_id=project.id, kind="analyze", status="succeeded",
                      scope_version_id=project.scope_version_id, dataset_version_ids=[project.dataset_version_id])
    db_session.add(run)
    db_session.flush()
    history = AnalysisResult(project_id=project.id, run_id=run.id, scope_version_id=project.scope_version_id,
                             dataset_version_ids=[project.dataset_version_id], patent_ids=[inside, outside],
                             summary={"semantic": {"review_count": 1}})
    db_session.add(history)
    db_session.flush()
    for identifier, status in ((inside, "classified"), (outside, "review")):
        db_session.add(SemanticMembership(analysis_id=history.id, application_id=identifier, status=status,
                                          taxonomy_version="test", assignment={}))
    db_session.flush()
    research = exploration.explore(db_session, project, None, analysis_id=history.id, limit=1)
    assert research["choices"][0]["count"] == 1 and research["choices"][0]["same_set"] is False
    assert research["classification_counts"] == {"classified": 1, "review": 0, "unprocessed": 4}
    selected = exploration.create_selection(db_session, project, None, exploration.Selection(
        version=project.dataset_version_id, scope=project.scope_version_id, search_scope="dataset", ids=[inside, outside]))
    frozen = exploration.explore(db_session, project, None, identifier=selected["id"], analysis_id=history.id, limit=1)
    assert frozen["total_count"] == 2 and frozen["research_overlap_count"] == 1
    assert frozen["choices"][0]["count"] == 2 and frozen["choices"][0]["same_set"] is True
    assert frozen["choices"][0]["review_count"] == 1
    assert frozen["classification_counts"] == {"classified": 1, "review": 1, "unprocessed": 0}


def test_large_chart_read_and_historical_drilldown_do_not_load_unrelated_json(db_session, project, search_sample, client):
    import json

    run = ResearchRun(owner_id=project.owner_id, project_id=project.id, kind="analyze", status="succeeded",
                      scope_version_id=project.scope_version_id, dataset_version_ids=[project.dataset_version_id])
    db_session.add(run)
    db_session.flush()
    included = [row["id"] for row in search_sample[:-1]]
    dimension = "SAMSUNG ELECTRONICS CO LTD"
    historical_ids = included[:2]
    # Mimic a large applicant chart with many grouped application identifiers.
    other_ids = [new_id() for _ in range(12)]
    values = {f"Applicant {index:05}": other_ids for index in range(7000)}
    values[dimension] = historical_ids
    data = {"title": "Applicants", "dimension": "applicant", "all_rows": [
        {"value": name, "label": name, "count": len(members)} for name, members in values.items()]}
    selections = {"dimension": "applicant", "values": values}
    assert len(json.dumps({"data": data, "selections": selections})) > 3_000_000
    analysis = AnalysisResult(project_id=project.id, run_id=run.id, scope_version_id=project.scope_version_id,
                              dataset_version_ids=[project.dataset_version_id], patent_ids=included,
                              summary={"application_count": len(included)},
                              views={"overview": {"status": "ready", "data": {"application_count": len(included)}},
                                     "technology": {"status": "ready", "data": selections}})
    db_session.add(analysis)
    db_session.flush()
    chart = Chart(project_id=project.id, analysis_id=analysis.id, kind="applicants",
                  option={"title": {"text": "Current"}}, data=data, provenance={"application_ids": included},
                  selections={"dimension": "applicant", "values": {dimension: included[2:]}})
    db_session.add(chart)
    db_session.flush()
    old = ChartVersion(chart_id=chart.id, number=1, data=data, option={"title": {"text": "Historical"}},
                       provenance={"application_ids": included}, selections=selections, data_sha256=chart_service.data_hash(data))
    current = ChartVersion(id=chart.version_id, chart_id=chart.id, number=2, option=chart.option, data=data,
                           provenance=chart.provenance, selections=chart.selections, data_sha256=chart_service.data_hash(data))
    db_session.add_all([old, current])
    db_session.flush()
    old_id, current_id, chart_id, analysis_id = old.id, current.id, chart.id, analysis.id
    sql = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        sql.append(statement.lower())

    event.listen(db_session.bind, "before_cursor_execute", capture)
    try:
        path = f"/api/projects/{project.id}/patents"
        response = client.get(path, params={"mode": "field", "chart_id": chart_id, "chart_version_id": old_id,
                                             "dimension_value": dimension, "limit": 1})
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["total"] == page["candidate_count"] == 2 and len(page["items"]) == 1
        assert page["items"][0]["id"] in historical_ids and page["next_cursor"]
        assert all("chart_versions.option" not in query and "chart_versions.data" not in query and
                   "charts.option" not in query and "analysis_results.views" not in query and
                   "analysis_results.summary" not in query and "analysis_results.patent_ids" not in query for query in sql)
        sql.clear()
        detail = client.get(f"/api/charts/{chart_id}", params={"version_id": old_id})
        assert detail.status_code == 200
        snapshot = detail.json()
        assert snapshot["id"] == chart_id and snapshot["project_id"] == project.id and snapshot["analysis_id"] == analysis_id
        assert snapshot["version_id"] == snapshot["chart_version_id"] == old_id and snapshot["current_version_id"] == current_id
        assert snapshot["number"] == 1 and snapshot["option"] == old.option and snapshot["data"] == data
        assert snapshot["selections"] == selections and snapshot["data_sha256"] == chart_service.data_hash(data)
        assert snapshot["provenance"] == old.provenance and snapshot["interpretation"] == old.interpretation
        assert sum("chart_versions.option" in query for query in sql) == 1
        assert all("charts.option" not in query for query in sql)
        sql.clear()
        overview = client.get(f"/api/projects/{project.id}/analysis", params={"analysis_id": analysis_id, "view": "overview"})
        assert overview.status_code == 200 and overview.json()["data"] == analysis.views["overview"]
        assert any("analysis_results.views[" in query for query in sql)
        assert all("analysis_results.views," not in query for query in sql)
    finally:
        event.remove(db_session.bind, "before_cursor_execute", capture)
    missing = client.get(path, params={"chart_id": chart_id, "chart_version_id": old_id, "dimension_value": "unknown"})
    assert missing.status_code == 422 and missing.json()["code"] == "UNKNOWN_DIMENSION_VALUE"
    unknown = client.get(path, params={"chart_id": chart_id, "chart_version_id": new_id(), "dimension_value": dimension})
    assert unknown.status_code == 404 and unknown.json()["code"] == "CHART_VERSION_NOT_FOUND"


def test_legacy_chart_first_drilldown_preserves_materialized_version_and_data_hash(db_session, project, search_sample, client):
    run = ResearchRun(owner_id=project.owner_id, project_id=project.id, kind="analyze", status="succeeded",
                      scope_version_id=project.scope_version_id, dataset_version_ids=[project.dataset_version_id])
    db_session.add(run)
    db_session.flush()
    included = [row["id"] for row in search_sample[:-1]]
    analysis = AnalysisResult(project_id=project.id, run_id=run.id, scope_version_id=project.scope_version_id,
                              dataset_version_ids=[project.dataset_version_id], patent_ids=included)
    db_session.add(analysis)
    db_session.flush()
    chart = Chart(project_id=project.id, analysis_id=analysis.id, kind="yearly", option={"series": [{"data": [1]}]},
                  data={"title": "Legacy", "rows": [{"value": "2023", "count": 1}]},
                  provenance={"application_ids": included}, selections={"dimension": "year", "values": {"2023": included[:1]}})
    db_session.add(chart)
    db_session.flush()
    assert db_session.get(ChartVersion, chart.version_id) is None
    page = client.get(f"/api/projects/{project.id}/patents", params={"chart_id": chart.id, "dimension_value": "2023"})
    assert page.status_code == 200 and [row["id"] for row in page.json()["items"]] == included[:1]
    version = db_session.get(ChartVersion, chart.version_id)
    assert version.number == 1 and version.data_sha256 == chart_service.data_hash(chart.data)
    assert version.option == chart.option and version.selections == chart.selections and version.provenance == chart.provenance
