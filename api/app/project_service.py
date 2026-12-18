"""Delete one project's private research records, preserving shared datasets."""

import logging

from sqlalchemy import delete, select, update

from app.errors import AppError
from app.files import resolve_file
from app.jobs import TERMINAL
from app.models import (AnalysisResult, Chart, ChartVersion, Conversation, DatasetSource,
                        DatasetVersion, Evidence, Material, MaterialBlock, Message, Project,
                        Report, ReportVersion, ResearchRun, ResearchVersion, RunEvent, RunStep,
                        ScopeVersion, SemanticMembership, StoredFile)
from app.resource_service import owned

logger = logging.getLogger(__name__)


def delete_project(session, project_id):
    project = owned(session, Project, project_id, lock=True)
    runs = session.execute(select(ResearchRun.id, ResearchRun.status).where(ResearchRun.project_id == project.id)).all()
    if any(run.status not in TERMINAL for run in runs):
        raise AppError(409, "PROJECT_HAS_ACTIVE_TASKS", "项目仍有进行中或待确认任务，请先停止任务后删除。")

    run_ids = [run.id for run in runs]
    conversation_ids = list(session.scalars(select(Conversation.id).where(Conversation.project_id == project.id)))
    analysis_ids = list(session.scalars(select(AnalysisResult.id).where(AnalysisResult.project_id == project.id)))
    chart_ids = list(session.scalars(select(Chart.id).where(Chart.project_id == project.id)))
    report_ids = list(session.scalars(select(Report.id).where(Report.project_id == project.id)))
    material_ids = list(session.scalars(select(Material.id).where(Material.project_id == project.id)))
    files = list(session.scalars(select(StoredFile).where(
        (StoredFile.project_id == project.id) | StoredFile.run_id.in_(run_ids))))
    file_ids = [file.id for file in files]
    shared_files = set(session.scalars(select(DatasetVersion.source_file_id).where(DatasetVersion.source_file_id.in_(file_ids))))
    shared_files.update(session.scalars(select(DatasetSource.file_id).where(DatasetSource.file_id.in_(file_ids))))
    shared_files.update(session.scalars(select(Material.file_id).where(Material.file_id.in_(file_ids), Material.project_id != project.id)))
    private_files = [file for file in files if file.id not in shared_files]
    # Resolve every path before removing any records. Files are unlinked only after commit.
    keys = [file.key for file in private_files]
    for key in keys:
        resolve_file(key)

    session.execute(update(Project).where(Project.id == project.id).values(
        scope_version_id=None, dataset_version_id=None, current_analysis_id=None))
    session.execute(update(Report).where(Report.id.in_(report_ids)).values(current_version_id=None, current_research_id=None))
    session.execute(update(ResearchVersion).where(ResearchVersion.report_id.in_(report_ids)).values(
        base_revision_id=None, initial_revision_id=None, current_revision_id=None))
    session.execute(delete(ReportVersion).where(ReportVersion.report_id.in_(report_ids)))
    session.execute(delete(ResearchVersion).where(ResearchVersion.report_id.in_(report_ids)))
    session.execute(delete(Report).where(Report.id.in_(report_ids)))
    session.execute(delete(ChartVersion).where(ChartVersion.chart_id.in_(chart_ids)))
    session.execute(delete(Chart).where(Chart.id.in_(chart_ids)))
    session.execute(delete(Evidence).where(Evidence.project_id == project.id))
    session.execute(delete(SemanticMembership).where(SemanticMembership.analysis_id.in_(analysis_ids)))
    session.execute(delete(AnalysisResult).where(AnalysisResult.id.in_(analysis_ids)))
    session.execute(delete(MaterialBlock).where(MaterialBlock.material_id.in_(material_ids)))
    session.execute(delete(Material).where(Material.id.in_(material_ids)))
    session.execute(delete(Message).where(Message.conversation_id.in_(conversation_ids)))
    if shared_files:
        session.execute(update(StoredFile).where(StoredFile.id.in_(shared_files)).values(project_id=None, run_id=None))
    session.execute(delete(StoredFile).where(StoredFile.id.in_([file.id for file in private_files])))
    session.execute(delete(RunEvent).where(RunEvent.run_id.in_(run_ids)))
    session.execute(delete(RunStep).where(RunStep.run_id.in_(run_ids)))
    session.execute(delete(ResearchRun).where(ResearchRun.id.in_(run_ids)))
    session.execute(delete(Conversation).where(Conversation.id.in_(conversation_ids)))
    session.execute(delete(ScopeVersion).where(ScopeVersion.project_id == project.id))
    session.execute(delete(Project).where(Project.id == project.id))
    return {"id": project_id, "deleted": True}, keys


def remove_project_files(keys):
    for key in keys:
        try:
            resolve_file(key).unlink(missing_ok=True)
        except OSError:
            logger.exception("Unable to remove deleted project file %s", key)
