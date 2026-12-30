"""Durable task operations, independent of the transport that invokes them."""

from sqlalchemy import func, insert, literal, select
from sqlalchemy.orm import defer

from app.errors import AppError
from app.jobs import RECOVERY_LIMIT, TERMINAL, create_run, emit_event, recovery_count
from app.models import (ImportConflict, Material, Message, ReportVersion,
                        ResearchRun, ResearchVersion, RunStep, ScopeVersion)
from app.resource_service import owned, public_value, record


def research_record(session, research):
    from app.exploration import scope_record
    from app.research_service import context_for
    context = context_for(session, research)
    scope = session.get(ScopeVersion, context.get("scope_version_id")) if context.get("scope_version_id") else None
    head = session.execute(select(ReportVersion.content["title"].label("title"), ReportVersion.created_at)
                           .where(ReportVersion.id == research.current_revision_id)).first() if research.current_revision_id else None
    version = next(iter(context["dataset_version_ids"]), None)
    scope_data = scope_record(session, scope, version) if scope else None
    return {**record(research), "current_version_id": research.current_revision_id,
            "title": head.title if head else "新一轮研究", "updated_at": head.created_at if head else research.created_at,
            "context": {**context, "scope": scope_data, "dataset_version_id": version,
                        "current_analysis_id": context.get("analysis_id") if scope_data and scope_data["confirmed"] else None,
                        "revision": research.revision}}


def public_step_query(run_id):
    from app.capability_service import SOURCE_STEP_PREFIX
    from app.semantic_service import HOST_TAXONOMY_CHECKPOINT_PREFIX, HYBRID_CHECKPOINT_PREFIX
    private = (SOURCE_STEP_PREFIX, HOST_TAXONOMY_CHECKPOINT_PREFIX, HYBRID_CHECKPOINT_PREFIX)
    return select(RunStep).where(RunStep.run_id == run_id,
        *(~RunStep.key.startswith(prefix, autoescape=True) for prefix in private)).order_by(RunStep.created_at)


def get_run(session, run_id, view="full"):
    from app.conversation_execution import activities_for_run
    from app.chat_streaming import stream_for_run
    run = owned(session, ResearchRun, run_id)
    statement = public_step_query(run.id)
    if view == "progress":
        statement = statement.options(defer(RunStep.result))
    steps = session.scalars(statement).all()
    request = dict(run.input_request) if run.input_request else None
    if request and request["kind"] == "dataset_selection":
        from app.models import Project
        from app.orchestration import ready_dataset_choices
        request["versions"] = ready_dataset_choices(session, session.get(Project, run.project_id))
    if request and request["kind"] == "import_conflicts":
        request["conflicts"] = [record(row) for row in session.scalars(select(ImportConflict).where(
            ImportConflict.version_id == run.payload["dataset_version_id"], ImportConflict.resolution.is_(None)))]
    if request and request["kind"] in {"scope_confirmation", "plan_confirmation", "execution_confirmation"}:
        scope = session.get(ScopeVersion, run.scope_version_id)
        request["scope"] = {**(scope.content if scope else {}), **request.get("scope", {}), **request.get("changes", {})}
        request["scope_editable"] = False
    research_id = run.payload.get("research_id")
    progress = {"scope_adopted": run.payload["scope_adopted"]} if run.payload.get("scope_adopted") else {}
    agent = run.payload.get("agent_runtime", {})
    if agent.get("findings"):
        from app.study_evidence import review_window, study_preview
        data = agent["findings"]
        window = agent.get("preview_window")
        intent = agent.get("route", {}).get("intent")
        if "preview_window" not in agent and intent in {"statistics", "evidence"}:
            # Earlier turns did not store their provisional comparison interval.
            question = session.scalar(select(Message.content).where(
                Message.run_id == run.id, Message.role == "user", Message.id == run.payload.get("message_id")))
            window = review_window(data, intent, question or "")
        progress["study_preview"] = study_preview(data, agent.get("citations", []), window)
    if agent.get("progress", {}).get("writing"):
        progress["report_progress"] = agent["progress"]["writing"]
    draft = run if run.kind == "agent_report" else None
    if agent.get("draft_id"):
        child = session.get(ResearchRun, agent["draft_id"])
        if child and child.project_id == run.project_id and child.payload.get("parent_run_id") == run.id:
            draft = child
    if draft:
        from app.report_draft_service import progress as report_progress
        receipt = report_progress(session, draft)
        if receipt["total_count"] or draft == run:
            progress["report_progress"] = receipt
    if run.status in {"running", "queued", "failed"}:
        count = recovery_count(session, run)
        if draft and draft != run and draft.status in {"running", "queued", "failed"}:
            count = max(count, recovery_count(session, draft))
        if count:
            progress["recovery_count"] = count
            progress["recovery_limit"] = RECOVERY_LIMIT
    if view == "progress" and run.kind == "agent_analysis":
        from app.agent_service import _batch_progress
        receipt = _batch_progress(session, run, run.payload["sources"], 0)
        progress["semantic_progress"] = {key: value for key, value in receipt.items() if key not in {"batch_index", "batch_status", "status", "run_id"}}
        progress["semantic_progress"]["completed_dimensions"] = [item.key.removeprefix("agent_taxonomy_") for item in steps
            if item.key.startswith("agent_taxonomy_") and item.status == "succeeded"]
    return public_value({**record(run, exclude=("lease_token", "payload")), **progress,
        "steps": [record(item, exclude=("result",) if view == "progress" else ()) for item in steps],
        "research_id": research_id,
        "context": research_record(session, session.get(ResearchVersion, research_id))["context"] if research_id else None,
        "input_request": request, "plan": run.payload.get("plan"),
        "phase": run.payload.get("agent_runtime", {}).get("phase"),
        "origin_message_id": run.payload.get("message_id") or session.scalar(select(Message.id).where(
            Message.run_id == run.id, Message.role == "user")),
        "activities": activities_for_run(session, run), "stream": stream_for_run(session, run)})


def get_run_events(session, run_id, after=0, limit=200):
    from app.models import RunEvent
    run = owned(session, ResearchRun, run_id)
    events = session.scalars(select(RunEvent).where(RunEvent.run_id == run.id, RunEvent.seq > after)
                            .order_by(RunEvent.seq).limit(limit)).all()
    return public_value({"run_id": run.id, "status": run.status, "items": [record(row) for row in events],
                         "after": events[-1].seq if events else after})


def cancel_run(session, run_id):
    # Changing task state does not modify a key. Remain compatible with the
    # artifact publisher's foreign-key KEY SHARE lock while serializing claims.
    run = owned(session, ResearchRun, run_id, lock=True, no_key_update=True)
    if run.status not in TERMINAL:
        run.cancellation_requested = True
        run.status = "cancelling" if run.status in {"running", "cancelling"} else "cancelled"
        run.dispatch_pending = False
        if run.kind in {"import", "merge_import"} and run.status == "cancelled":
            from app.models import DatasetVersion
            version = session.get(DatasetVersion, run.payload["dataset_version_id"])
            if version.status != "ready":
                version.status = "cancelled"
        if run.kind == "parse_material" and run.status == "cancelled":
            material = session.get(Material, run.payload["material_id"])
            material.status = "cancelled"
        emit_event(session, run.id, "step.updated" if run.status == "cancelling" else "run.completed", {"status": run.status})
        children = list(session.scalars(select(ResearchRun).where(
            ResearchRun.payload["parent_run_id"].astext == run.id, ResearchRun.owner_id == run.owner_id,
            ResearchRun.status.not_in(TERMINAL))))
        for child in children:
            cancel_run(session, child.id)
    return {"run_id": run.id, "status": run.status}


def _copy_draft(session, old, run):
    # Keep the checkpoint JSON inside PostgreSQL, even for embedded legacy assets.
    rows = select(func.gen_random_uuid(), literal(run.id, type_=RunStep.run_id.type), RunStep.key,
                  RunStep.status, RunStep.fingerprint, RunStep.result, RunStep.finished_at, func.now()).where(
        RunStep.run_id == old.id, RunStep.status == "succeeded", RunStep.key != "report_candidate",
        RunStep.key.startswith("report_", autoescape=True))
    session.execute(insert(RunStep).from_select(
        ["id", "run_id", "key", "status", "fingerprint", "result", "finished_at", "created_at"], rows))


def retry_run(session, run_id):
    old = owned(session, ResearchRun, run_id, lock=True)
    if old.status != "failed":
        raise AppError(409, "RUN_NOT_FAILED", "只能重试失败任务")
    if old.payload.get("answer_version"):
        raise AppError(409, "ANSWER_VERSION_RETRY_REQUIRED", "请在对话中重新回答")
    run = create_run(session, old.kind, payload=dict(old.payload), conversation_id=old.conversation_id, retry_of_id=old.id)
    run.project_id, run.scope_version_id, run.dataset_version_ids = old.project_id, old.scope_version_id, list(old.dataset_version_ids)
    if old.kind == "agent_report":
        _copy_draft(session, old, run)
    agent = old.payload.get("agent_runtime", {})
    if agent.get("children") and not agent.get("artifacts", {}).get("analysis_id"):
        failed_analysis = session.scalar(select(ResearchRun.id).where(
            ResearchRun.id.in_(agent["children"]), ResearchRun.kind == "agent_analysis",
            ResearchRun.payload["parent_run_id"].astext == old.id, ResearchRun.status == "failed"))
        if failed_analysis:
            run.payload = {**run.payload, "classification_attempt_id": run.id}
    if agent.get("draft_id"):
        draft = owned(session, ResearchRun, agent["draft_id"], lock=True)
        if draft.status == "failed" and draft.kind == "agent_report" and draft.payload.get("parent_run_id") == old.id:
            child = create_run(session, draft.kind, payload={**draft.payload, "parent_run_id": run.id}, retry_of_id=draft.id)
            child.project_id, child.scope_version_id = draft.project_id, draft.scope_version_id
            child.dataset_version_ids = list(draft.dataset_version_ids)
            _copy_draft(session, draft, child)
            run.payload = {**run.payload, "agent_runtime": {**agent, "draft_id": child.id,
                "children": [child.id if item == draft.id else item for item in agent["children"]]}}
    # Rebind in the retry transaction, before the new worker can start or the
    # caller can cancel the queued retry. Completed children remain historical.
    children = session.scalars(select(ResearchRun).where(ResearchRun.owner_id == old.owner_id,
        ResearchRun.payload["parent_run_id"].astext == old.id, ResearchRun.status.not_in(TERMINAL)).with_for_update()).all()
    for child in children:
        child.payload = {**child.payload, "parent_run_id": run.id}
    origin = session.get(Message, old.payload["message_id"]) if old.payload.get("message_id") else session.scalar(
        select(Message).where(Message.run_id == old.id, Message.role == "user"))
    if origin and origin.role == "user" and origin.conversation_id == old.conversation_id:
        origin.run_id = run.id
        origin.cards = [card for card in origin.cards if card.get("type") != "task"]
    if old.kind == "parse_material":
        material = session.get(Material, old.payload["material_id"])
        material.run_id, material.status, material.error = run.id, "parsing", None
    if old.kind in {"import", "merge_import"}:
        from app.models import DatasetVersion
        version = session.get(DatasetVersion, old.payload["dataset_version_id"])
        if version.status != "ready":
            version.status = "pending"
    return {"run_id": run.id, "status": run.status, "retry_of_id": old.id}
