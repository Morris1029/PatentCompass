"""The bounded data path preserves exact results and atomic snapshot publication."""

from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import data_service, merge_service
from app.config import get_settings
from app.errors import AppError
from app.files import resolve_file, store_bytes
from app.jobs import Cancelled
from app.models import Dataset, DatasetVersion, PatentApplication, PatentPublication, ResearchRun, RunStep, StoredFile
from patentcompass_core.parsing import parse_supplement, parse_workbook
from patentcompass_core.statistics import compute_statistics
from test_data import imported_sample
from test_materials_merge import create_base, create_merge, workbook_bytes


SAMPLE = Path(__file__).resolve().parents[2] / "database" / "patent-demo.xlsx"


def test_streamed_workbook_retains_every_row_and_quality():
    original = parse_workbook(SAMPLE)
    rows = []
    streamed = parse_workbook(SAMPLE, on_application=rows.append)
    assert streamed["applications"] == []
    assert rows == original["applications"]
    assert streamed["quality"] == original["quality"]


def test_projected_statistics_preserve_order_membership_and_representatives(db_session, project, imported_sample):
    statement = select(PatentApplication).where(PatentApplication.dataset_version_id == imported_sample.id)
    patents = db_session.scalars(statement.order_by(PatentApplication.application_date.desc(), PatentApplication.id)).all()
    for patent in patents[:12]:
        patent.raw_record = {**patent.raw_record, "_geo": {"provinces": ["P", "P"], "cities": ["C"], "offices": ["CN"]}}
    patents[-1].abstract = ""
    db_session.flush()
    publications = db_session.scalars(select(PatentPublication).where(
        PatentPublication.dataset_version_id == imported_sample.id)).all()
    expected = compute_statistics(patents, publications, [imported_sample])
    actual = data_service.compute_database_statistics(db_session, statement, [imported_sample])
    assert actual == expected
    assert actual["summary"]["publication_count"] == 526
    assert actual["summary"]["abstract_count"] == 519
    assert actual["summary"]["regions"]["provinces_coverage"] == 12
    assert actual["summary"]["regions"]["provinces"] == [{"name": "P", "count": 12}]
    assert len(actual["representative"]) == 10
    assert actual["patent_ids"] == [patent.id for patent in patents]
    checkpoints = db_session.scalars(select(RunStep).where(RunStep.key == "save_dataset")).all()
    assert checkpoints and all("applications" not in step.result for step in checkpoints)
    assert db_session.scalar(select(func.count()).select_from(RunStep).where(RunStep.key == "parse_workbook")) == 0


def test_cancelled_streamed_import_rolls_back_inserted_batch(db_session, context_factory, monkeypatch):
    source = store_bytes(db_session, SAMPLE.read_bytes(), "source.xlsx", "upload")
    dataset = Dataset(owner_id=get_settings().dev_owner_id, name="cancelled import", source_sha256=source.sha256)
    db_session.add(dataset)
    db_session.flush()
    version = DatasetVersion(dataset_id=dataset.id, source_file_id=source.id)
    db_session.add(version)
    db_session.flush()
    ctx = context_factory(kind="import", payload={"dataset_version_id": version.id})
    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        # Two parse batches, post-parse check, first DB batch then cancel.
        if checks == 5:
            raise Cancelled()

    monkeypatch.setattr(ctx, "check_cancelled", cancelled)
    with pytest.raises(Cancelled):
        data_service.import_dataset(ctx)
    db_session.expire_all()
    assert version.status == "pending"
    assert db_session.scalar(select(func.count()).select_from(PatentApplication).where(PatentApplication.dataset_version_id == version.id)) == 0
    assert db_session.scalar(select(func.count()).select_from(PatentPublication).where(PatentPublication.dataset_version_id == version.id)) == 0


def test_second_merge_keeps_inherited_lineage_without_storing_full_workbook(db_session, context_factory, project):
    base = create_base(db_session, context_factory, project)
    first = create_merge(db_session, base, workbook_bytes(["申请号", "IPC分类号"], [["WO2020CN1", "B64U10/13"]]))
    ctx = context_factory(project, kind="merge_import", payload={"dataset_version_id": first.id})
    assert merge_service.merge_dataset(ctx)["status"] == "ready"
    db_session.expire_all()
    second = create_merge(db_session, first, workbook_bytes(["申请号", "申请人所在国（省）"], [["WO2020CN1", "CN"]]))
    ctx = context_factory(project, kind="merge_import", payload={"dataset_version_id": second.id})
    assert merge_service.merge_dataset(ctx)["status"] == "ready"
    db_session.expire_all()
    row = db_session.scalar(select(PatentApplication).where(PatentApplication.dataset_version_id == second.id,
                                                             PatentApplication.application_number == "WO2020CN1"))
    assert row.ipc_codes == ["B64U10/13"] and row.countries == ["CN"]
    assert len(row.raw_record["_sources"]) == 3
    assert row.raw_record["_sources"][0]["dataset_version_id"] == base.id
    assert [entry["file_id"] for entry in row.raw_record["_sources"]] == [base.source_file_id, first.source_file_id, second.source_file_id]
    assert db_session.scalar(select(func.count()).select_from(RunStep).where(RunStep.key == "parse_merge_workbook")) == 0


def _pending_import(db_session, context_factory, content):
    source = store_bytes(db_session, content, "legacy.xlsx", "raw")
    dataset = Dataset(owner_id=get_settings().dev_owner_id, name="legacy checkpoint", source_sha256=source.sha256)
    db_session.add(dataset)
    db_session.flush()
    version = DatasetVersion(dataset_id=dataset.id, source_file_id=source.id)
    db_session.add(version)
    db_session.flush()
    return version, context_factory(kind="import", payload={"dataset_version_id": version.id}), resolve_file(source.key)


def test_old_import_checkpoint_survives_removed_source(db_session, context_factory):
    version, ctx, path = _pending_import(db_session, context_factory, SAMPLE.read_bytes())
    legacy = ctx.step("parse_workbook", lambda: parse_workbook(path))
    path.unlink()
    result = data_service.import_dataset(ctx)
    assert result == {"dataset_version_id": version.id, **legacy["quality"]}
    stored = db_session.scalar(select(func.count()).select_from(PatentApplication).where(PatentApplication.dataset_version_id == version.id))
    assert stored == 520
    original = legacy["applications"][0]
    row = db_session.scalar(select(PatentApplication).where(PatentApplication.dataset_version_id == version.id,
        PatentApplication.application_number == original["application_number"]))
    assert row.raw_record == original["raw_record"] and row.title == original["title"]


def test_invalid_legacy_fingerprint_cannot_bypass_source_validation(db_session, context_factory):
    version, ctx, path = _pending_import(db_session, context_factory, SAMPLE.read_bytes())
    ctx.step("parse_workbook", lambda: parse_workbook(path))
    checkpoint = db_session.scalar(select(RunStep).where(RunStep.run_id == ctx.run_id, RunStep.key == "parse_workbook"))
    checkpoint.fingerprint = "0" * 64
    db_session.flush()
    path.write_bytes(b"changed file")
    with pytest.raises(AppError) as error:
        data_service.import_dataset(ctx)
    assert error.value.code == "SOURCE_FILE_CHANGED"
    assert db_session.scalar(select(func.count()).select_from(PatentApplication).where(PatentApplication.dataset_version_id == version.id)) == 0


def test_old_merge_checkpoint_survives_changed_source_and_two_retries(db_session, context_factory, project):
    base = create_base(db_session, context_factory, project)
    version = create_merge(db_session, base, workbook_bytes(["申请号", "IPC分类号"], [["WO2020CN1", "B64U10/13"]]))
    payload = {"dataset_version_id": version.id}
    original = context_factory(project, kind="merge_import", payload=payload)
    path = resolve_file(db_session.get(StoredFile, version.source_file_id).key)
    legacy = original.step("parse_merge_workbook", lambda: parse_supplement(path, {"WO2020CN1", "WO2020CN2"}))
    assert not legacy["errors"]
    path.write_bytes(b"changed supplemental source")
    retry = context_factory(project, kind="merge_import", payload=payload)
    db_session.get(ResearchRun, retry.run_id).retry_of_id = original.run_id
    resumed = context_factory(project, kind="merge_import", payload=payload)
    db_session.get(ResearchRun, resumed.run_id).retry_of_id = retry.run_id
    db_session.flush()
    result = merge_service.merge_dataset(resumed)
    assert result["status"] == "ready" and result["supplement_row_count"] == 1
    row = db_session.scalar(select(PatentApplication).where(PatentApplication.dataset_version_id == version.id,
        PatentApplication.application_number == "WO2020CN1"))
    assert row.ipc_codes == ["B64U10/13"]
    assert row.raw_record["_sources"][1]["raw_record"] == legacy["rows"][0]["raw_record"]
    assert db_session.scalar(select(func.count()).select_from(RunStep).where(RunStep.key == "parse_merge_workbook")) == 1
