"""Retire the eight superseded local demo datasets and their dependent research.

Run from api with `uv run --frozen python ../scripts/cleanup-dataset-versions.py`.
The default is a read-only preview. Pass --execute to apply the same checks and
delete the listed resources in one database transaction. The production Compose
database requires the explicit --target production option with --execute.
"""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from sqlalchemy import delete, select, text

from app.config import get_settings
from app.db import SessionLocal, engine
from app.files import resolve_file
from app.jobs import TERMINAL
from app.models import (AnalysisResult, Base, Chart, ChartVersion, Conversation, Dataset,
                        DatasetSource, DatasetVersion, Evidence, IdempotencyRequest, ImportConflict,
                        Material, MaterialBlock, Message, PatentApplication, PatentEmbedding,
                        PatentPublication, Project, Report, ReportVersion, ResearchRun, ResearchVersion,
                        RunEvent, RunStep, ScopeVersion, SemanticMembership, StoredFile)
from app.project_service import delete_project
from app.task_service import cancel_run


KEEP_VERSIONS = {
    "9017fae7-c906-4149-a6b7-3e4bf1030aa4": 20000,
    "a7e839b3-72b9-483b-8c95-e5ea7828df54": 7000,
    "579ef73a-f953-414a-bec9-2245f86ec70f": 6000,
    "b1361a5b-cb98-482b-8151-4543d42401e3": 1000,
}
REMOVE_VERSIONS = frozenset({
    "23b44f52-5a25-4b56-9771-89bcc0b73733",
    "3384d884-6bbe-4519-a034-f85654df14d0",
    "646f0fe0-211e-49b7-94c5-be66fa8f4626",
    "40cf8c7b-5403-41d2-ba26-00a8473b04ef",
    "23bc697a-75f6-4465-b4b6-d5a7e7790785",
    "f1f1dd25-65e0-4aa5-a2f6-f0e6cb59464d",
    "89873f5e-2665-419f-8a06-91719dd82c75",
    "6fc2bf62-d3ac-4c0d-bd9d-b1d4f627a20b",
})
UUID_PATTERN = re.compile(r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b", re.I)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def ids(session, model, condition):
    return set(session.scalars(select(model.id).where(condition)))


def keep_snapshot(session):
    counts, fingerprints = {}, {}
    for table in ("patent_applications", "patent_publications", "patent_embeddings"):
        version_column = "p.dataset_version_id" if table == "patent_embeddings" else "a.dataset_version_id"
        join = "JOIN patent_applications p ON p.id=a.application_id" if table == "patent_embeddings" else ""
        # Hash each complete row in the database and combine those hashes in ID order.
        # The query never loads all 34,000 vectors into the maintenance process.
        rows = session.execute(text(f"""
          SELECT {version_column}::text, count(*), md5(string_agg(md5(row_to_json(a)::text), '' ORDER BY a.id))
          FROM {table} a {join}
          WHERE {version_column} = ANY(CAST(:versions AS uuid[])) GROUP BY {version_column}
        """), {"versions": list(KEEP_VERSIONS)}).all()
        counts[table] = {row[0]: row[1] for row in rows}
        fingerprints[table] = {row[0]: row[2] for row in rows}
    return counts, fingerprints


def project_references(session, runs):
    """Read operational version bindings, excluding historical tool-output text."""
    references = defaultdict(set)
    rows = session.execute(text("""
      SELECT p.id, p.dataset_version_id::text FROM projects p
      UNION ALL SELECT t.project_id, x.v FROM analysis_results t
          CROSS JOIN LATERAL jsonb_array_elements_text(t.dataset_version_ids) x(v)
      UNION ALL SELECT r.project_id, x.v FROM research_versions t JOIN reports r ON r.id=t.report_id
          CROSS JOIN LATERAL jsonb_array_elements_text(t.dataset_version_ids) x(v)
      UNION ALL SELECT r.project_id, x.v FROM report_versions t JOIN reports r ON r.id=t.report_id
          CROSS JOIN LATERAL jsonb_array_elements_text(t.dataset_version_ids) x(v)
      UNION ALL SELECT e.project_id, a.dataset_version_id::text FROM evidence_items e
          JOIN patent_applications a ON a.id=e.application_id
      UNION ALL SELECT t.project_id, t.content->>'version' FROM evidence_items t WHERE t.kind='explore_set'
      UNION ALL SELECT s.project_id, s.content->'fixed_selection'->>'version' FROM scope_versions s
      UNION ALL SELECT c.project_id, pr.r->>'dataset_version_id' FROM messages m
          JOIN conversations c ON c.id=m.conversation_id
          CROSS JOIN LATERAL jsonb_array_elements(m.patent_references) pr(r)
      UNION ALL SELECT t.project_id, a.dataset_version_id::text FROM analysis_results t
          CROSS JOIN LATERAL jsonb_array_elements_text(t.patent_ids) x(id)
          JOIN patent_applications a ON a.id::text=x.id
      UNION ALL SELECT t.project_id, a.dataset_version_id::text FROM semantic_memberships m
          JOIN analysis_results t ON t.id=m.analysis_id JOIN patent_applications a ON a.id=m.application_id
      UNION ALL SELECT c.project_id, a.dataset_version_id::text FROM messages m
          JOIN conversations c ON c.id=m.conversation_id
          CROSS JOIN LATERAL jsonb_array_elements(m.patent_references) pr(r)
          JOIN patent_applications a ON a.id::text=pr.r->>'application_id'
    """))
    for project_id, version_id in rows:
        if version_id:
            references[str(project_id)].add(version_id)
    for run in runs:
        if run.project_id:
            references[run.project_id].update(run_versions(run))
    return references


def run_versions(run):
    return set(run.dataset_version_ids) | {run.payload[key] for key in (
        "dataset_version_id", "base_dataset_version_id") if run.payload.get(key)}


def cleanup_plan(session):
    versions = session.execute(select(DatasetVersion.id, DatasetVersion.dataset_id,
        DatasetVersion.source_file_id, DatasetVersion.base_version_id, Dataset.name, Dataset.owner_id)
        .join(Dataset, Dataset.id == DatasetVersion.dataset_id)).all()
    existing = {row.id for row in versions}
    require(KEEP_VERSIONS.keys() <= existing, "A protected dataset version is missing; aborting cleanup.")
    target = {row.id for row in versions if row.id in REMOVE_VERSIONS}
    doomed_datasets = {row.dataset_id for row in versions if row.id in target}
    require(not any(row.owner_id != get_settings().dev_owner_id for row in versions if row.id in target),
            "A removal target belongs to another owner.")
    require(not any(row.base_version_id in REMOVE_VERSIONS and row.id not in target for row in versions),
            "A retained data version inherits from a removal target.")
    require(not ids(session, DatasetSource, DatasetSource.base_version_id.in_(REMOVE_VERSIONS) &
                    DatasetSource.version_id.not_in(target)), "A retained source inherits from a removal target.")

    projects = session.execute(select(Project.id, Project.name, Project.owner_id, Project.dataset_version_id)).all()
    doomed_projects = {row.id for row in projects if row.dataset_version_id in target}
    require(not any(row.owner_id != get_settings().dev_owner_id for row in projects if row.id in doomed_projects),
            "A removal project belongs to another owner.")
    runs = session.execute(select(ResearchRun.id, ResearchRun.project_id, ResearchRun.owner_id,
        ResearchRun.kind, ResearchRun.status, ResearchRun.payload, ResearchRun.dataset_version_ids)).all()
    for project_id, bindings in project_references(session, runs).items():
        if project_id in doomed_projects:
            require(bindings <= target, f"Project {project_id} also references a retained version: {bindings - target}")
        else:
            require(not bindings.intersection(REMOVE_VERSIONS),
                    f"Retained project {project_id} references a removal target; refusing to delete either.")
    standalone = {run.id for run in runs if not run.project_id and run_versions(run).intersection(REMOVE_VERSIONS)}
    require(all(run_versions(run) <= target and run.owner_id == get_settings().dev_owner_id
                for run in runs if run.id in standalone), "A standalone task crosses the cleanup boundary.")
    doomed_runs = {run.id for run in runs if run.project_id in doomed_projects} | standalone
    require(not any(run.id not in doomed_runs and run.payload.get("parent_run_id") in doomed_runs for run in runs),
            "A retained task is a child of a task being deleted.")
    waiting = {run.id for run in runs if run.id in doomed_runs and run.status == "waiting_input"}
    unsafe = [run.id for run in runs if run.id in doomed_runs and run.status not in TERMINAL | {"waiting_input"}]
    require(not unsafe, f"Stop these active tasks before cleanup: {unsafe}")

    apps = ids(session, PatentApplication, PatentApplication.dataset_version_id.in_(target))
    publications = ids(session, PatentPublication, PatentPublication.dataset_version_id.in_(target))
    embeddings = ids(session, PatentEmbedding, PatentEmbedding.application_id.in_(apps))
    source_files = {row.source_file_id for row in versions if row.id in target}
    source_files.update(session.scalars(select(DatasetSource.file_id).where(DatasetSource.version_id.in_(target))))
    candidate_files = source_files | ids(session, StoredFile, StoredFile.project_id.in_(doomed_projects) |
                                         StoredFile.run_id.in_(doomed_runs))
    remaining_file_refs = {run.payload[key] for run in runs if run.id not in doomed_runs
                           for key in ("source_file_id", "file_id") if run.payload.get(key)}
    shared_files = set(session.scalars(select(DatasetVersion.source_file_id))) | set(
        session.scalars(select(DatasetSource.file_id)))
    shared_files.update(session.scalars(select(Material.file_id).where(Material.project_id.not_in(doomed_projects))))
    require(not (remaining_file_refs & (candidate_files - shared_files)),
            "A retained run references a private file slated for deletion.")
    for key in session.scalars(select(StoredFile.key).where(StoredFile.id.in_(candidate_files))):
        resolve_file(key)

    analysis_ids = ids(session, AnalysisResult, AnalysisResult.project_id.in_(doomed_projects))
    report_ids = ids(session, Report, Report.project_id.in_(doomed_projects))
    chart_ids = ids(session, Chart, Chart.project_id.in_(doomed_projects))
    conversation_ids = ids(session, Conversation, Conversation.project_id.in_(doomed_projects))
    material_ids = ids(session, Material, Material.project_id.in_(doomed_projects))
    report_version_ids = ids(session, ReportVersion, ReportVersion.report_id.in_(report_ids))
    removed_ids = target | apps | publications | embeddings | doomed_projects | doomed_runs | analysis_ids | report_ids | chart_ids | conversation_ids | material_ids | report_version_ids
    for model, condition in (
        (ResearchVersion, ResearchVersion.report_id.in_(report_ids)),
        (Message, Message.conversation_id.in_(conversation_ids)),
        (ChartVersion, ChartVersion.chart_id.in_(chart_ids)),
        (Evidence, Evidence.project_id.in_(doomed_projects)),
        (SemanticMembership, SemanticMembership.analysis_id.in_(analysis_ids)),
        (MaterialBlock, MaterialBlock.material_id.in_(material_ids)),
        (ScopeVersion, ScopeVersion.project_id.in_(doomed_projects)),
        (RunEvent, RunEvent.run_id.in_(doomed_runs)), (RunStep, RunStep.run_id.in_(doomed_runs)),
        (ImportConflict, ImportConflict.version_id.in_(target)), (DatasetSource, DatasetSource.version_id.in_(target)),
    ):
        removed_ids.update(ids(session, model, condition))
    protected_counts, protected_fingerprints = keep_snapshot(session)
    return {
        "targets": target, "datasets": doomed_datasets, "projects": doomed_projects,
        "version_parents": {row.id: row.base_version_id for row in versions if row.id in target},
        "project_names": [{"id": row.id, "name": row.name} for row in projects if row.id in doomed_projects],
        "version_names": [{"id": row.id, "name": row.name} for row in versions if row.id in target],
        "kept_projects": {row.id for row in projects if row.id not in doomed_projects},
        "standalone_runs": standalone, "waiting_runs": waiting, "runs": doomed_runs,
        "apps": apps, "publications": publications, "embeddings": embeddings,
        "candidate_files": candidate_files, "remaining_file_refs": remaining_file_refs,
        "removed_ids": removed_ids, "report_version_count": len(report_version_ids),
        "keep_counts": protected_counts, "keep_fingerprints": protected_fingerprints,
    }


def summary(plan):
    return {
        "versions": sorted(plan["version_names"], key=lambda item: item["id"]),
        "projects": sorted(plan["project_names"], key=lambda item: item["id"]),
        "versions_to_delete": len(plan["targets"]), "projects_to_delete": len(plan["projects"]),
        "run_count": len(plan["runs"]), "standalone_imports": len(plan["standalone_runs"]),
        "waiting_input_runs": sorted(plan["waiting_runs"]), "report_version_count": plan["report_version_count"],
        "application_count": len(plan["apps"]), "publication_count": len(plan["publications"]),
        "embedding_count": len(plan["embeddings"]), "candidate_file_count": len(plan["candidate_files"]),
        "kept_project_count": len(plan["kept_projects"]), "protected_counts": plan["keep_counts"],
        "protected_fingerprints": plan["keep_fingerprints"],
    }


def delete_idempotency_receipts(session, removed_ids):
    stale = []
    for row in session.execute(select(IdempotencyRequest.id, IdempotencyRequest.operation, IdempotencyRequest.response)):
        referenced = set(UUID_PATTERN.findall(row.operation + " " + json.dumps(row.response)))
        if referenced.intersection(removed_ids):
            stale.append(row.id)
    session.execute(delete(IdempotencyRequest).where(IdempotencyRequest.id.in_(stale)))
    return len(stale)


def execute_cleanup(session, plan):
    for run_id in sorted(plan["waiting_runs"]):
        require(cancel_run(session, run_id)["status"] == "cancelled", f"Task {run_id} did not cancel.")
    keys = set()
    for project_id in sorted(plan["projects"]):
        _, private_keys = delete_project(session, project_id)
        keys.update(private_keys)
    target = plan["targets"]
    for model, condition in (
        (PatentEmbedding, PatentEmbedding.application_id.in_(plan["apps"])),
        (PatentPublication, PatentPublication.dataset_version_id.in_(target)),
        (PatentApplication, PatentApplication.dataset_version_id.in_(target)),
        (ImportConflict, ImportConflict.version_id.in_(target)),
        (DatasetSource, DatasetSource.version_id.in_(target)),
    ):
        session.execute(delete(model).where(condition))
    # A merged snapshot can have a foreign key to its base. Delete leaves first.
    remaining = set(target)
    while remaining:
        parents = {plan["version_parents"][version_id] for version_id in remaining}
        leaves = remaining - parents
        require(leaves, "The removed dataset versions contain a dependency cycle.")
        session.execute(delete(DatasetVersion).where(DatasetVersion.id.in_(leaves)))
        remaining.difference_update(leaves)
    dataset_ids = plan["datasets"] - set(session.scalars(select(DatasetVersion.dataset_id)))
    session.execute(delete(Dataset).where(Dataset.id.in_(dataset_ids)))

    referenced_files = set(session.scalars(select(DatasetVersion.source_file_id))) | set(
        session.scalars(select(DatasetSource.file_id))) | set(session.scalars(select(Material.file_id))) | plan["remaining_file_refs"]
    retained_candidates = set()
    for file in session.scalars(select(StoredFile).where(StoredFile.id.in_(plan["candidate_files"]))):
        if file.id in referenced_files or file.project_id or (file.run_id and file.run_id not in plan["standalone_runs"]):
            retained_candidates.add(file.id)
            if file.run_id in plan["standalone_runs"]:
                file.run_id = None
        else:
            keys.add(file.key)
            session.delete(file)
    session.flush()
    standalone = plan["standalone_runs"]
    session.execute(delete(RunEvent).where(RunEvent.run_id.in_(standalone)))
    session.execute(delete(RunStep).where(RunStep.run_id.in_(standalone)))
    session.execute(delete(ResearchRun).where(ResearchRun.id.in_(standalone)))

    removed_ids = plan["removed_ids"] | dataset_ids | (plan["candidate_files"] - retained_candidates)
    receipts = delete_idempotency_receipts(session, removed_ids)
    keys.difference_update(session.scalars(select(StoredFile.key).where(StoredFile.key.in_(keys))))
    for key in keys:
        resolve_file(key)
    require(not ids(session, DatasetVersion, DatasetVersion.id.in_(REMOVE_VERSIONS)), "Removal versions remain.")
    require(not ids(session, Project, Project.id.in_(plan["projects"])), "Removal projects remain.")
    require(set(session.scalars(select(Project.id))) == plan["kept_projects"], "Retained projects changed unexpectedly.")
    remaining_plan = cleanup_plan(session)
    require(remaining_plan["keep_counts"] == plan["keep_counts"], "Protected patent, publication or embedding counts changed.")
    require(remaining_plan["keep_fingerprints"] == plan["keep_fingerprints"], "Protected patent, publication or embedding rows changed.")
    require(not remaining_plan["targets"], "Cleanup references remain.")
    return sorted(keys), receipts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Permanently delete the listed local resources.")
    parser.add_argument("--target", choices=("local", "production"), default="local",
                        help="Select the local development or explicitly named production Compose database.")
    args = parser.parse_args()
    if args.execute:
        allowed_hosts = {"localhost", "127.0.0.1", "::1"} if args.target == "local" else {"postgres"}
        require(engine.url.host in allowed_hosts and engine.url.database == "patentcompass",
                f"Database URL does not identify the requested PatentCompass {args.target} database.")
    with SessionLocal() as session:
        if args.execute:
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            # Prevent new research, references or imports appearing between the preview and commit.
            tables = ", ".join(sorted(Base.metadata.tables))
            session.execute(text(f"LOCK TABLE {tables} IN SHARE ROW EXCLUSIVE MODE"))
        else:
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        plan = cleanup_plan(session)
        require(all(counts == KEEP_VERSIONS for counts in plan["keep_counts"].values()),
                "The four protected versions do not have their expected patent, publication and embedding counts.")
        print(json.dumps({"mode": "execute" if args.execute else "preview", "target": args.target,
                          **summary(plan)}, ensure_ascii=False, indent=2))
        if not args.execute:
            return
        keys, receipts = execute_cleanup(session, plan)
        session.commit()
    # Never remove a shared or still-referenced file on a database rollback.
    failures = []
    for key in keys:
        try:
            resolve_file(key).unlink(missing_ok=True)
        except OSError as error:
            failures.append({"key": key, "error": str(error)})
    print(json.dumps({"committed": True, "deleted_idempotency_receipts": receipts,
                      "unlinked_files": len(keys) - len(failures), "file_errors": failures}, ensure_ascii=False))
    require(not failures, "Database cleanup committed; see the file errors above for retry.")


if __name__ == "__main__":
    main()
