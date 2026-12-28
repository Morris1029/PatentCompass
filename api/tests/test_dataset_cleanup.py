"""The local maintenance command deletes only the explicitly retired datasets."""

from datetime import date
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.files import resolve_file, store_bytes
from app.models import (AnalysisResult, Dataset, DatasetSource, DatasetVersion, IdempotencyRequest,
                        PatentApplication, PatentEmbedding, PatentPublication, Project, Report,
                        ReportVersion, ResearchRun, ResearchVersion, RunStep, ScopeVersion, StoredFile)


spec = importlib.util.spec_from_file_location("dataset_cleanup", Path(__file__).resolve().parents[2] /
                                              "scripts" / "cleanup-dataset-versions.py")
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


def create_version(session, version_id, base=None):
    owner = get_settings().dev_owner_id
    file = store_bytes(session, version_id.encode(), "patents.xlsx", "raw")
    dataset = Dataset(name=version_id, owner_id=owner, source_sha256=file.sha256)
    session.add(dataset)
    session.flush()
    version = DatasetVersion(id=version_id, dataset_id=dataset.id, source_file_id=file.id,
                             status="ready", base_version_id=base.id if base else None)
    session.add(version)
    session.flush()
    session.add(DatasetSource(version_id=version.id, file_id=file.id, base_version_id=version.base_version_id))
    app = PatentApplication(dataset_version_id=version.id, application_number="A1", application_date=date(2020, 1, 1),
                            title="Patent", abstract="Abstract", source_sheet="Sheet", source_row=1)
    session.add(app)
    session.flush()
    session.add(PatentPublication(dataset_version_id=version.id, application_id=app.id, publication_number="P1",
                                  publication_date=date(2020, 2, 1), kind_code="A1"))
    session.add(PatentEmbedding(application_id=app.id, model="test", dimension=2, text_sha256=app.search_text_sha256,
                                embedding=[1.0, 0.0]))
    session.flush()
    return version, app, file


def test_cleanup_preview_then_delete(db_session):
    retained = [create_version(db_session, version_id) for version_id in cleanup.KEEP_VERSIONS]
    first, second = sorted(cleanup.REMOVE_VERSIONS)[:2]
    parent, _, parent_file = create_version(db_session, first)
    retired, app, retired_file = create_version(db_session, second, base=parent)
    owner = get_settings().dev_owner_id
    removed_project = Project(name="old research", owner_id=owner, dataset_version_id=retired.id)
    kept_project = Project(name="retained research", owner_id=owner, dataset_version_id=retained[0][0].id)
    db_session.add_all([removed_project, kept_project])
    db_session.flush()
    scope = ScopeVersion(project_id=removed_project.id, number=1, confirmed=True, content={})
    db_session.add(scope)
    db_session.flush()
    removed_project.scope_version_id = scope.id
    waiting = ResearchRun(kind="auto", status="waiting_input", owner_id=owner, project_id=removed_project.id,
                          dataset_version_ids=[retired.id], scope_version_id=scope.id)
    analyzed = ResearchRun(kind="analyze", status="succeeded", owner_id=owner, project_id=removed_project.id,
                           dataset_version_ids=[retired.id], scope_version_id=scope.id)
    reported = ResearchRun(kind="generate_report", status="succeeded", owner_id=owner, project_id=removed_project.id,
                           dataset_version_ids=[retired.id], scope_version_id=scope.id)
    imported = ResearchRun(kind="import", status="succeeded", owner_id=owner, payload={"dataset_version_id": retired.id})
    db_session.add_all([waiting, analyzed, reported, imported])
    db_session.flush()
    analysis = AnalysisResult(project_id=removed_project.id, run_id=analyzed.id, scope_version_id=scope.id,
                              dataset_version_ids=[retired.id], patent_ids=[app.id])
    report = Report(project_id=removed_project.id)
    db_session.add_all([analysis, report])
    db_session.flush()
    research = ResearchVersion(report_id=report.id, scope_version_id=scope.id, dataset_version_ids=[retired.id],
                               analysis_id=analysis.id)
    db_session.add(research)
    db_session.flush()
    report_version = ReportVersion(report_id=report.id, run_id=reported.id, scope_version_id=scope.id,
                                   analysis_id=analysis.id, research_id=research.id, number=1,
                                   dataset_version_ids=[retired.id], content={})
    db_session.add(report_version)
    db_session.add(RunStep(run_id=imported.id, key="save_dataset", status="succeeded", fingerprint="a" * 64))
    db_session.add_all([
        IdempotencyRequest(owner_id=owner, operation=f"POST /api/projects/{removed_project.id}",
                           client_key="retired", request_hash="a" * 64, response={"run_id": imported.id}, status_code=200),
        IdempotencyRequest(owner_id=owner, operation=f"POST /api/projects/{kept_project.id}",
                           client_key="kept", request_hash="b" * 64, response={"id": kept_project.id}, status_code=200),
    ])
    private_file = store_bytes(db_session, b"artifact", "report.docx", "export", project_id=removed_project.id)
    db_session.flush()
    report_version_id = report_version.id

    plan = cleanup.cleanup_plan(db_session)
    assert plan["targets"] == {parent.id, retired.id}
    assert plan["projects"] == {removed_project.id}
    assert plan["standalone_runs"] == {imported.id}
    assert plan["waiting_runs"] == {waiting.id}
    assert plan["report_version_count"] == 1
    assert resolve_file(private_file.key).exists()
    assert db_session.get(ResearchRun, waiting.id).status == "waiting_input"

    keys, receipts = cleanup.execute_cleanup(db_session, plan)
    assert receipts == 1
    assert set(keys) == {parent_file.key, retired_file.key, private_file.key}
    assert all(resolve_file(key).exists() for key in keys)
    assert db_session.get(Project, removed_project.id) is None
    assert db_session.get(Project, kept_project.id) is not None
    assert db_session.get(ReportVersion, report_version_id) is None
    assert db_session.get(ResearchRun, imported.id) is None
    assert db_session.get(PatentApplication, app.id) is None
    assert set(db_session.scalars(select(DatasetVersion.id))) == set(cleanup.KEEP_VERSIONS)
    assert set(db_session.scalars(select(StoredFile.id))) == {file.id for _, _, file in retained}
    assert list(db_session.scalars(select(IdempotencyRequest.client_key))) == ["kept"]
    assert cleanup.execute_cleanup(db_session, cleanup.cleanup_plan(db_session)) == ([], 0)


def test_cleanup_refuses_a_mixed_history(db_session):
    retained = [create_version(db_session, version_id) for version_id in cleanup.KEEP_VERSIONS]
    retiring, _, _ = create_version(db_session, sorted(cleanup.REMOVE_VERSIONS)[0])
    owner = get_settings().dev_owner_id
    project = Project(name="mixed", owner_id=owner, dataset_version_id=retiring.id)
    db_session.add(project)
    db_session.flush()
    db_session.add(ResearchRun(kind="analyze", status="succeeded", owner_id=owner, project_id=project.id,
                               dataset_version_ids=[retained[0][0].id]))
    db_session.flush()
    with pytest.raises(RuntimeError, match="also references a retained version"):
        cleanup.cleanup_plan(db_session)
    assert db_session.get(Project, project.id) is not None
    assert db_session.get(DatasetVersion, retiring.id) is not None
