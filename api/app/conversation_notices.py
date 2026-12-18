"""Workspace notifications derived from persisted conversation run events."""

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import load_only

from app.config import get_settings
from app.models import Conversation, Message, Project, ResearchRun, RunEvent, utcnow


def _anchors(session, runs):
    preferred = {run.id: (run.answer_id if run.status == "succeeded" else None) or run.question_id for run in runs}
    ids = {value for value in preferred.values() if value}
    summary = select(Message).options(load_only(Message.id, Message.conversation_id, Message.answer_group_id,
                                                Message.answer_hidden, Message.role, Message.run_id))
    targets = {row.id: row for row in session.scalars(summary.where(Message.id.in_(ids)))} if ids else {}
    groups = {row.answer_group_id for row in targets.values() if row.answer_hidden and row.answer_group_id}
    visible = summary.where(Message.answer_hidden.is_(False))
    aliases = {(row.conversation_id, row.answer_group_id, row.role): row.id
               for row in session.scalars(visible.where(Message.answer_group_id.in_(groups)))} if groups else {}
    anchors, missing = {}, []
    for run in runs:
        target = targets.get(preferred[run.id])
        if target and target.conversation_id == run.conversation_id:
            anchors[run.id] = (aliases.get((run.conversation_id, target.answer_group_id, target.role))
                               if target.answer_hidden else target.id)
        else:
            missing.append(run.id)
    if missing:
        fallback = {(row.run_id, row.conversation_id): row.id for row in session.scalars(
            visible.where(Message.run_id.in_(missing), Message.role == "user"))}
        for run in runs:
            anchors.setdefault(run.id, fallback.get((run.id, run.conversation_id)))
    return anchors


def list_notices(session):
    observed_at = utcnow()
    owner = get_settings().dev_owner_id
    base = (select(ResearchRun).join(Conversation, Conversation.id == ResearchRun.conversation_id)
            .join(Project, Project.id == Conversation.project_id)
            .where(ResearchRun.owner_id == owner, Project.owner_id == owner))
    running = session.scalars(base.with_only_columns(ResearchRun.conversation_id)
                              .where(ResearchRun.status.in_(["queued", "running", "cancelling"])).distinct()).all()
    events = base.join(RunEvent, RunEvent.run_id == ResearchRun.id).with_only_columns(
        ResearchRun.id, ResearchRun.status, ResearchRun.conversation_id,
        ResearchRun.result["message_id"].astext.label("answer_id"),
        ResearchRun.payload["message_id"].astext.label("question_id"),
        RunEvent.id.label("event_id"), RunEvent.created_at,
        Conversation.title, Project.id.label("project_id"), Project.name.label("project_name"))
    terminal = session.execute(events.where(or_(
        and_(ResearchRun.status == "succeeded", RunEvent.event_type == "run.completed"),
        and_(ResearchRun.status == "failed", RunEvent.event_type == "run.failed"),
    )).order_by(RunEvent.created_at.desc(), RunEvent.id.desc()).limit(100)).all()
    requests = session.execute(events.where(ResearchRun.status == "waiting_input", RunEvent.event_type == "input.required",
        RunEvent.payload["id"].astext == ResearchRun.input_request["id"].astext,
        ResearchRun.input_request["internal"].astext.is_distinct_from("true"))
        .order_by(RunEvent.created_at.desc(), RunEvent.id.desc()).limit(100)).all()
    entries = {}
    for row in sorted([*terminal, *requests], key=lambda row: (row.created_at, row.event_id), reverse=True):
        entries.setdefault(row.id, row)
    anchors = _anchors(session, entries.values())
    items = [{"id": row.event_id, "run_id": row.id, "status": row.status, "created_at": row.created_at,
              "project_id": row.project_id, "project_name": row.project_name, "conversation_id": row.conversation_id,
              "conversation_title": row.title, "message_id": anchors[row.id]} for row in entries.values()]
    return {"items": items, "running_conversation_ids": sorted(running), "observed_at": observed_at}
