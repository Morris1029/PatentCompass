from copy import deepcopy
from datetime import date

from sqlalchemy import delete, event, insert

from app.analysis_read import MEMBERSHIP_BATCH_SIZE, MEMBERSHIP_MARKER, materialize_semantic_view
from app.models import AnalysisResult, PatentApplication, Project, ResearchRun, SemanticMembership, new_id
from patentcompass_core.semantics import DIMENSION_LABELS, REVIEW_LABELS
from test_api import client
from test_semantic_charts import semantic_data


def create_analysis(session, project, identifiers, technology, *, revision_of_id=None):
    run = ResearchRun(owner_id=project.owner_id, project_id=project.id, kind="analyze", status="succeeded",
                      scope_version_id=project.scope_version_id, dataset_version_ids=[project.dataset_version_id])
    session.add(run)
    session.flush()
    analysis = AnalysisResult(project_id=project.id, run_id=run.id, scope_version_id=project.scope_version_id,
                              dataset_version_ids=[project.dataset_version_id], patent_ids=identifiers,
                              summary={"application_count": len(identifiers)}, views={"technology": technology},
                              revision_of_id=revision_of_id)
    session.add(analysis)
    session.flush()
    return analysis


def assignment(reasons):
    return {"elements": [], "methods": [], "scenarios": [], "review_reasons": reasons, "evidence": []}


def test_normalized_and_legacy_technology_views_have_same_public_contract(db_session, project, semantic_data, client):
    first, second = semantic_data
    identifiers = [second.id, first.id]
    reasons = ["methods:unmapped", "scenarios:insufficient_evidence"]
    normalized = {"status": "ready", "data": {"classification": "semantic", "taxonomy": {}, MEMBERSHIP_MARKER: identifiers},
                  "chart_ids": [], "evidence_ids": [new_id()]}
    analysis = create_analysis(db_session, project, identifiers, normalized)
    for identifier, status, details in ((first.id, "classified", []), (second.id, "review", reasons)):
        db_session.add(SemanticMembership(analysis_id=analysis.id, application_id=identifier, taxonomy_version="test", status=status,
                                          assignment=assignment(details)))
    db_session.flush()
    expected = materialize_semantic_view(db_session, analysis.id, normalized, analysis.dataset_version_ids)
    assert [row["application_id"] for row in expected["data"]["memberships"]] == identifiers
    assert expected["data"]["review_records"] == [{"application_id": second.id, "reasons": reasons,
        "descriptions": [DIMENSION_LABELS[reason.split(":")[0]] + "：" + REVIEW_LABELS[reason.split(":")[-1]] for reason in reasons]}]
    assert MEMBERSHIP_MARKER in normalized["data"]
    legacy = create_analysis(db_session, project, identifiers, expected)
    clone = create_analysis(db_session, project, identifiers, deepcopy(normalized), revision_of_id=analysis.id)
    for identifier, status, details in ((first.id, "classified", []), (second.id, "review", reasons)):
        db_session.add(SemanticMembership(analysis_id=clone.id, application_id=identifier, taxonomy_version="test", status=status,
                                          assignment=assignment(details)))
    db_session.flush()
    path = f"/api/projects/{project.id}/analysis"
    bodies = []
    for item in (analysis, legacy, clone):
        response = client.get(path, params={"analysis_id": item.id, "view": "technology"})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/json")
        value = response.json()
        assert value["analysis_id"] == item.id and value["scope_version_id"] == project.scope_version_id
        assert value["dataset_version_ids"] == [project.dataset_version_id] and value["status"] == "ready"
        assert value["summary"] == {"application_count": 2}
        data = value["data"]["data"]
        assert MEMBERSHIP_MARKER not in data
        assert data["review_records"][0]["application_number"] == second.application_number
        bodies.append(value["data"])
        compact = client.get(path, params={"analysis_id": item.id, "view": "technology", "include_memberships": "false"}).json()
        assert "memberships" not in compact["data"]["data"]
        assert compact["data"]["data"]["review_records"] == data["review_records"]
    assert bodies[0] == bodies[1] == bodies[2]
    other_project = Project(owner_id=project.owner_id, name="Other analysis owner context")
    db_session.add(other_project)
    db_session.flush()
    forbidden = client.get(f"/api/projects/{other_project.id}/analysis", params={"analysis_id": analysis.id, "view": "technology"})
    assert forbidden.status_code == 404 and forbidden.json()["code"] == "ANALYSIS_NOT_FOUND"
    db_session.execute(delete(SemanticMembership).where(SemanticMembership.analysis_id == clone.id,
                                                        SemanticMembership.application_id == first.id))
    incomplete = client.get(path, params={"analysis_id": clone.id, "view": "technology"})
    assert incomplete.status_code == 409 and incomplete.json()["code"] == "ANALYSIS_MEMBERSHIP_INCOMPLETE"


def test_normalized_membership_response_streams_bounded_ordered_batches(db_session, project, semantic_data, client):
    count = MEMBERSHIP_BATCH_SIZE * 2 + 17
    ids = [new_id() for _ in range(count)]
    db_session.execute(insert(PatentApplication), [{"id": identifier, "dataset_version_id": project.dataset_version_id,
        "application_number": f"BATCH-READ-{index:04}", "application_date": date(2022, 1, 1), "title": "分类依据",
        "abstract": "原文依据。" * 40, "source_sheet": "Sheet1", "source_row": index + 2} for index, identifier in enumerate(ids)])
    ordered = list(reversed(ids))
    technology = {"status": "ready", "chart_ids": [], "evidence_ids": [], "data": {"classification": "semantic", MEMBERSHIP_MARKER: ordered}}
    analysis = create_analysis(db_session, project, ids, technology)
    rows = [{"analysis_id": analysis.id, "application_id": identifier, "taxonomy_version": "test",
             "status": "review" if index % 2 else "classified", "assignment": {**assignment(["methods:unmapped"] if index % 2 else []),
                 "review_history": {"methods": {"evidence": [], "reasons": ["核对"]}}, "neighbours": {new_id(): .8 for _ in range(4)}}}
            for index, identifier in enumerate(ids)]
    db_session.execute(insert(SemanticMembership), rows)
    db_session.flush()
    sql = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        sql.append((statement.lower(), len(parameters)))

    event.listen(db_session.bind, "before_cursor_execute", capture)
    path = f"/api/projects/{project.id}/analysis"
    try:
        response = client.get(path, params={"analysis_id": analysis.id, "view": "technology"})
        assert response.status_code == 200, response.text
        data = response.json()["data"]["data"]
        assert [member["application_id"] for member in data["memberships"]] == ordered
        reviews = [identifier for identifier in ordered if ids.index(identifier) % 2]
        assert [review["application_id"] for review in data["review_records"]] == reviews
        assert data["review_records"][0]["application_number"] == f"BATCH-READ-{ids.index(reviews[0]):04}"
        assert MEMBERSHIP_MARKER not in data
        full_reads = [(query, params) for query, params in sql if "select semantic_memberships.application_id, semantic_memberships.status, semantic_memberships.assignment" in query]
        review_reads = [(query, params) for query, params in sql if "semantic_memberships.assignment[" in query and "application_number" in query]
        assert len(full_reads) == len(review_reads) == 3
        assert all(params <= MEMBERSHIP_BATCH_SIZE + 4 for _, params in full_reads + review_reads)
        sql.clear()
        compact = client.get(path, params={"analysis_id": analysis.id, "view": "technology", "include_memberships": "false"})
        assert compact.status_code == 200
        compact_data = compact.json()["data"]["data"]
        assert "memberships" not in compact_data and compact_data["review_records"] == data["review_records"]
        assert not any("select semantic_memberships.application_id, semantic_memberships.status, semantic_memberships.assignment" in query for query, _ in sql)
    finally:
        event.remove(db_session.bind, "before_cursor_execute", capture)


def test_stream_releases_database_session_before_each_network_chunk(monkeypatch):
    import json
    from contextlib import contextmanager

    from app import analysis_read

    active, reads = [], []

    @contextmanager
    def scope():
        active.append(True)
        try:
            yield None
        finally:
            active.pop()

    def review_batch(session, analysis_id, batch, dataset_version_ids, include_number):
        assert active and len(batch) <= MEMBERSHIP_BATCH_SIZE
        reads.append("review")
        return [{"application_id": identifier} for identifier in batch]

    def membership_batch(session, analysis_id, batch):
        assert active and len(batch) <= MEMBERSHIP_BATCH_SIZE
        reads.append("membership")
        return [{"application_id": identifier} for identifier in batch]

    monkeypatch.setattr(analysis_read.db, "session_scope", scope)
    monkeypatch.setattr(analysis_read, "_review_batch", review_batch)
    monkeypatch.setattr(analysis_read, "_membership_batch", membership_batch)
    identifiers = [str(index) for index in range(MEMBERSHIP_BATCH_SIZE + 1)]
    payload = {"analysis_id": "test", "dataset_version_ids": [], "data": {"data": {MEMBERSHIP_MARKER: identifiers}}}
    chunks = []
    for chunk in analysis_read.stream_normalized_analysis(payload, identifiers, True):
        assert not active
        chunks.append(chunk)
    result = json.loads(b"".join(chunks))["data"]["data"]
    assert reads == ["review", "review", "membership", "membership"]
    assert [row["application_id"] for row in result["memberships"]] == identifiers
