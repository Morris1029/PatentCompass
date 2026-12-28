"""Explicit, provenance-preserving supplementary patent snapshot imports."""

import copy
import hashlib
import json
from datetime import date, datetime
from tempfile import TemporaryFile

from sqlalchemy import func, select, text

from patentcompass_core.parsing import LIST_FIELDS, _date, parse_supplement
from app.db import session_scope
from app.errors import AppError
from app.files import resolve_file
from app.ingest_checkpoint import restore_parse_checkpoint
from app.jobs import WaitingForInput, emit_event
from app.models import (DatasetSource, DatasetVersion, ImportConflict, PatentApplication,
                        PatentPublication, Project, StoredFile, new_id)

def _json_value(value):
    return value.isoformat() if isinstance(value, (date, datetime)) else copy.deepcopy(value)


def _quality(session, version, parsed):
    application_count, abstract_count = session.execute(select(func.count(), func.count().filter(PatentApplication.abstract != ""))
        .select_from(PatentApplication).where(PatentApplication.dataset_version_id == version.id)).one()
    prefix = func.substr(PatentPublication.publication_number, 1, 2)
    prefix_counts = dict(session.execute(select(prefix, func.count()).where(
        PatentPublication.dataset_version_id == version.id).group_by(prefix)).all())
    unresolved = session.scalar(select(func.count()).select_from(ImportConflict).where(
        ImportConflict.version_id == version.id, ImportConflict.resolution.is_(None)))
    return {"status": "waiting_input" if unresolved else "ready", "application_count": application_count,
            "publication_count": sum(prefix_counts.values()), "abstract_count": abstract_count,
            "source_row_count": session.get(DatasetVersion, version.base_version_id).quality.get("source_row_count", 0) + parsed["row_count"],
            "supplement_row_count": parsed["row_count"], "base_dataset_version_id": version.base_version_id,
            "unresolved_conflict_count": unresolved, "errors": [], "sheets": parsed["sheets"],
            "publication_prefixes": prefix_counts,
            "warnings": ["此版本为原样本与补充文件合并后的完整快照，仍不代表检索结果全集"],
            "unavailable_fields": ["claims", "full_text", "legal_status", "family", "detailed_address"]}


def resolve_conflicts(session, version_id: str, choices: list[dict]) -> dict:
    version = session.scalar(select(DatasetVersion).where(DatasetVersion.id == version_id).with_for_update())
    if not version or version.status != "waiting_input":
        raise AppError(409, "IMPORT_NOT_WAITING", "此数据版本当前没有待处理冲突")
    conflicts = session.scalars(select(ImportConflict).where(ImportConflict.version_id == version_id)
                               .with_for_update()).all()
    unresolved = {item.id: item for item in conflicts if item.resolution is None}
    if not isinstance(choices, list) or any(not isinstance(choice, dict) for choice in choices):
        raise AppError(422, "INVALID_CONFLICT_CHOICES", "请逐项选择冲突处理方式")
    choice_ids = [choice.get("conflict_id") for choice in choices]
    if len(set(choice_ids)) != len(choice_ids) or set(choice_ids) != set(unresolved):
        raise AppError(422, "INCOMPLETE_CONFLICT_CHOICES", "必须且只能处理此版本的全部未解决冲突")
    # Validate the complete request before applying any choice.
    selected = []
    for choice in choices:
        conflict = unresolved[choice["conflict_id"]]
        mode = choice.get("choice")
        if mode not in {"old", "new", "merge"}:
            raise AppError(422, "INVALID_CONFLICT_CHOICE", "冲突处理方式必须为 old、new 或 merge")
        if mode == "merge":
            if conflict.field not in LIST_FIELDS or not isinstance(conflict.old_value, list) or not isinstance(conflict.new_value, list):
                raise AppError(422, "INVALID_CONFLICT_MERGE", "只有多值字段支持合并")
            value = copy.deepcopy(conflict.old_value)
            value.extend(item for item in conflict.new_value if item not in value)
        else:
            value = copy.deepcopy(conflict.old_value if mode == "old" else conflict.new_value)
        selected.append((conflict, mode, value))
    for conflict, mode, value in selected:
        conflict.resolution, conflict.chosen_value = mode, value
    session.flush()
    return {"dataset_version_id": version_id, "resolved_count": len(selected), "unresolved_conflict_count": 0}


def _clone_snapshot(session, base, version):
    # PostgreSQL clones the immutable snapshot and rewrites the references without
    # building a second full application/publication object graph in the worker.
    parameters = {"base_id": base.id, "version_id": version.id, "file_id": base.source_file_id}
    session.execute(text("""
        INSERT INTO patent_applications (id, created_at, dataset_version_id, application_number,
            application_date, title, abstract, applicants, inventors, ipc_codes, countries,
            priorities, raw_record, source_sheet, source_row)
        SELECT gen_random_uuid(), now(), CAST(:version_id AS uuid), application_number,
            application_date, title, abstract, applicants, inventors, ipc_codes, countries,
            priorities, raw_record || jsonb_build_object('_sources',
                CASE WHEN jsonb_typeof(raw_record -> '_sources') = 'array' THEN raw_record -> '_sources'
                ELSE jsonb_build_array(jsonb_build_object('file_id', CAST(:file_id AS text),
                    'dataset_version_id', CAST(:base_id AS text), 'sheet', source_sheet, 'row', source_row,
                    'raw_record', raw_record)) END), source_sheet, source_row
        FROM patent_applications WHERE dataset_version_id = CAST(:base_id AS uuid)
        """), parameters)
    session.execute(text("""
        INSERT INTO patent_publications (id, created_at, application_id, dataset_version_id,
            publication_number, publication_date, kind_code)
        SELECT gen_random_uuid(), now(), successor.id, CAST(:version_id AS uuid),
            publication.publication_number, publication.publication_date, publication.kind_code
        FROM patent_publications publication
        JOIN patent_applications original ON original.id = publication.application_id
        JOIN patent_applications successor ON successor.dataset_version_id = CAST(:version_id AS uuid)
            AND successor.application_number = original.application_number
        WHERE publication.dataset_version_id = CAST(:base_id AS uuid)
        """), parameters)


def _apply_patch_row(session, base, version, patch, application, existing_publications):
    publications = patch["publications"]
    for publication in publications:
        number = publication["publication_number"]
        existing = existing_publications.get(number)
        if existing and (not application or existing.application_id != application.id):
            raise AppError(422, "PUBLICATION_APPLICATION_CONFLICT", "同一公开编号不能归属于不同申请", {"publication_number": number})
        if not existing and not publication["publication_date"]:
            raise AppError(422, "PUBLICATION_DATE_REQUIRED", "新增公开编号必须提供公开日期", {"publication_number": number})
    source_location = {"file_id": version.source_file_id, "sheet": patch["source_sheet"],
                       "row": patch["source_row"], "raw_record": patch["raw_record"]}
    if not application:
        fields = dict(patch["fields"])
        fields["application_date"] = _date(fields["application_date"])
        application = PatentApplication(id=new_id(), dataset_version_id=version.id,
                                        application_number=patch["application_number"], **fields,
                                        raw_record={**patch["raw_record"], "_sources": [source_location]},
                                        source_sheet=patch["source_sheet"], source_row=patch["source_row"])
        session.add(application)
    else:
        previous_sources = application.raw_record["_sources"]
        application.raw_record = {**application.raw_record, "_sources": [*previous_sources, source_location]}
        for field, value in patch["fields"].items():
            old_value = _json_value(getattr(application, field))
            if old_value in (None, "", []):
                setattr(application, field, _date(value) if field == "application_date" else value)
            elif old_value != value:
                session.add(ImportConflict(version_id=version.id, application_number=application.application_number,
                                           field=field, old_value=old_value, new_value=value,
                                           source={"old": previous_sources, "new": source_location}))
    for publication in publications:
        old = existing_publications.get(publication["publication_number"])
        if old and publication["publication_date"] and old.publication_date.isoformat() != publication["publication_date"]:
            session.add(ImportConflict(version_id=version.id, application_number=application.application_number,
                                       field="publication_date:" + old.publication_number,
                                       old_value=old.publication_date.isoformat(), new_value=publication["publication_date"],
                                       source={"new": source_location, "base_version_id": base.id}))
        elif not old:
            new = PatentPublication(application_id=application.id, dataset_version_id=version.id,
                                    **{**publication, "publication_date": _date(publication["publication_date"])})
            session.add(new)
            existing_publications[new.publication_number] = new


def _apply_patch_batch(session, base, version, rows):
    applications = {application.application_number: application for application in session.scalars(select(PatentApplication).where(
        PatentApplication.dataset_version_id == version.id,
        PatentApplication.application_number.in_([row["application_number"] for row in rows])))}
    requested_publications = {publication["publication_number"] for row in rows for publication in row["publications"]}
    publications = {publication.publication_number: publication for publication in session.scalars(select(PatentPublication).where(
        PatentPublication.dataset_version_id == version.id,
        PatentPublication.publication_number.in_(requested_publications)))} if requested_publications else {}
    for row in rows:
        _apply_patch_row(session, base, version, row, applications.get(row["application_number"]), publications)
    session.flush()


def merge_dataset(ctx) -> dict:
    version_id = ctx.payload["dataset_version_id"]

    def prepare():
        with session_scope() as session:
            version = session.get(DatasetVersion, version_id)
            if version and version.status in {"waiting_input", "ready"}:
                return {"dataset_version_id": version.id}
            base = session.get(DatasetVersion, version.base_version_id) if version else None
            if not base or base.status != "ready":
                raise AppError(409, "BASE_DATASET_NOT_READY", "基础数据版本必须已完成质量检查")
        with TemporaryFile(mode="w+t", encoding="utf-8") as staged:
            staged_count = 0

            def stage(row):
                nonlocal staged_count
                staged.write(json.dumps(row, ensure_ascii=False) + "\n")
                staged_count += 1
                if staged_count % 250 == 0:
                    ctx.check_cancelled()

            parsed = restore_parse_checkpoint(ctx, "parse_merge_workbook", "rows", {"errors": "array", "sheets": "array"}, stage)
            if parsed is None:
                with session_scope() as session:
                    version = session.get(DatasetVersion, version_id)
                    source = session.get(StoredFile, version.source_file_id)
                    path, digest = resolve_file(source.key), source.sha256
                    existing_numbers = set(session.scalars(select(PatentApplication.application_number).where(
                        PatentApplication.dataset_version_id == version.base_version_id)))
                with path.open("rb") as original:
                    if hashlib.file_digest(original, "sha256").hexdigest() != digest:
                        raise AppError(409, "SOURCE_FILE_CHANGED", "原始文件校验失败")
                parsed = parse_supplement(path, existing_numbers, on_row=stage)
            ctx.check_cancelled()
            if parsed["errors"]:
                with session_scope() as session:
                    version = session.get(DatasetVersion, version_id)
                    ctx.guard(session)
                    version.status = "failed"
                    version.quality = {"status": "failed", "errors": parsed["errors"], "sheets": parsed["sheets"]}
                raise AppError(422, "DATASET_QUALITY_FAILED", "补充文件包含异常，请查看质量说明", {"errors": parsed["errors"]})
            staged.seek(0)
            with session_scope() as session:
                version = session.scalar(select(DatasetVersion).where(DatasetVersion.id == version_id).with_for_update())
                if version.status in {"waiting_input", "ready"}:
                    return {"dataset_version_id": version.id}
                base = session.get(DatasetVersion, version.base_version_id)
                _clone_snapshot(session, base, version)
                ctx.check_cancelled()
                # Application ownership conflicts roll back the entire copy.
                rows = []
                for line in staged:
                    rows.append(json.loads(line))
                    if len(rows) >= 250:
                        ctx.check_cancelled()
                        _apply_patch_batch(session, base, version, rows)
                        rows.clear()
                if rows:
                    ctx.check_cancelled()
                    _apply_patch_batch(session, base, version, rows)
                sources = session.scalars(select(DatasetSource).where(DatasetSource.version_id == base.id)).all()
                inherited = {source.file_id: source.details for source in sources}
                inherited.setdefault(base.source_file_id, {"source_dataset_version_id": base.id})
                for file_id, details in inherited.items():
                    session.add(DatasetSource(version_id=version.id, file_id=file_id, base_version_id=base.id, details=copy.deepcopy(details)))
                if version.source_file_id not in inherited:
                    session.add(DatasetSource(version_id=version.id, file_id=version.source_file_id, base_version_id=base.id,
                                              details={"sheets": parsed["sheets"], "row_count": parsed["row_count"]}))
                session.flush()
                version.quality = _quality(session, version, parsed)
                version.status = version.quality["status"]
                ctx.guard(session)
                return {"dataset_version_id": version.id}

    ctx.step("prepare_merge", prepare)
    with session_scope() as session:
        version = session.scalar(select(DatasetVersion).where(DatasetVersion.id == version_id).with_for_update())
        run = ctx.guard(session)
        conflict_count = session.scalar(select(func.count()).select_from(ImportConflict).where(
            ImportConflict.version_id == version_id, ImportConflict.resolution.is_(None)))
        if conflict_count:
            request = {"id": new_id(), "kind": "import_conflicts", "dataset_version_id": version_id,
                       "prompt": "补充文件与当前数据存在差异，请逐项确认后继续", "conflict_count": conflict_count}
            run.status, run.input_request = "waiting_input", request
            run.lease_token, run.lease_expires_at = None, None
            emit_event(session, run.id, "input.required", request)
    if conflict_count:
        raise WaitingForInput()

    def finalize():
        with session_scope() as session:
            version = session.scalar(select(DatasetVersion).where(DatasetVersion.id == version_id).with_for_update())
            conflicts = select(ImportConflict).where(ImportConflict.version_id == version.id).execution_options(yield_per=250)
            for conflict in session.scalars(conflicts):
                if conflict.field.startswith("publication_date:"):
                    publication = session.scalar(select(PatentPublication).where(PatentPublication.dataset_version_id == version.id,
                        PatentPublication.publication_number == conflict.field.split(":", 1)[1]))
                    publication.publication_date = _date(conflict.chosen_value)
                else:
                    value = conflict.chosen_value
                    application = session.scalar(select(PatentApplication).where(PatentApplication.dataset_version_id == version.id,
                        PatentApplication.application_number == conflict.application_number))
                    setattr(application, conflict.field,
                            _date(value) if conflict.field == "application_date" else copy.deepcopy(value))
            session.flush()
            # The prepared quality metadata is persisted even for legacy runs whose
            # prepare_merge checkpoint only recorded the dataset version id.
            parsed = {"row_count": version.quality["supplement_row_count"], "sheets": version.quality["sheets"]}
            version.quality = _quality(session, version, parsed)
            version.status = "ready"
            ctx.guard(session)
            return {"dataset_version_id": version.id, **version.quality}

    result = ctx.step("finalize_merge", finalize)
    ctx.emit("dataset.ready", result)
    from app.config import get_settings
    if get_settings().embedding_enabled:
        from app.data_service import schedule_embedding_index
        with session_scope() as session:
            ctx.guard(session)
            schedule_embedding_index(session, session.get(Project, ctx.project_id) if ctx.project_id else None,
                                     [result["dataset_version_id"]])
    return result
