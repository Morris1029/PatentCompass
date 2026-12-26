"""Admission, selection and projection of the latest read-only answer versions."""

from sqlalchemy import select, tuple_, update

from app.errors import AppError
from app.jobs import TERMINAL, create_run
from app.models import Material, Message, ResearchRun
from app.resource_service import owned


def visible_messages(conversation_id):
    return select(Message).where(Message.conversation_id == conversation_id, Message.answer_hidden.is_(False))


def history_before(message):
    statement = visible_messages(message.conversation_id)
    if message.answer_group_id:
        statement = statement.where(Message.answer_group_id.is_distinct_from(message.answer_group_id))
    return statement.where(tuple_(Message.created_at, Message.id) < (message.created_at, message.id))


def current_message(session, conversation_id):
    return session.scalar(visible_messages(conversation_id).where(Message.role == "user")
                          .order_by(Message.created_at.desc(), Message.id.desc()).limit(1))


def version_rows(session, message):
    if not message or not message.run_id:
        return []
    members = select(Message).where(Message.conversation_id == message.conversation_id, Message.role == "user")
    if message.answer_group_id:
        members = members.where(Message.answer_group_id == message.answer_group_id)
    else:
        members = members.where(Message.id == message.id)
    return session.execute(members.join(ResearchRun, Message.run_id == ResearchRun.id)
                           .add_columns(ResearchRun).order_by(Message.created_at, Message.id)).all()


def reply_for(session, run):
    return session.scalar(select(Message).where(Message.run_id == run.id, Message.role == "assistant",
                                               Message.conversation_id == run.conversation_id)
                          .order_by(Message.created_at.desc(), Message.id.desc()).limit(1))


def can_reanswer(message, run, reply):
    if not reply or not reply.content or reply.cards or run.status != "succeeded":
        return False
    plan = run.payload.get("plan") or {}
    runtime = run.payload.get("agent_runtime") or {}
    authorization = run.payload.get("execution_authorization") or {}
    return (run.kind in {"chat", "auto"} and run.conversation_id == message.conversation_id
            and run.payload.get("message_id") == message.id and plan.get("action", run.kind) == "chat"
            and (runtime.get("route") or {}).get("action", "chat") == "chat"
            and not (plan.get("scope_changes") or runtime.get("artifacts") or runtime.get("children")
                     or run.payload.get("forwarding") or run.payload.get("research_proposal"))
            and set(authorization.get("allowed_actions", [])) <= {"search_patents", "search_materials", "chat"})


def state(session, conversation):
    current = current_message(session, conversation.id)
    versions, active_run, failed_run = [], None, None
    allowed = False
    for message, run in version_rows(session, current):
        if run.status == "succeeded":
            reply = reply_for(session, run)
            if message.id == current.id:
                allowed = can_reanswer(message, run, reply)
            if reply:
                versions.append({"message_id": message.id, "reply_id": reply.id, "run_id": run.id})
            failed_run = None
        if message.answer_hidden and run.status not in TERMINAL:
            active_run = run.id
        if message.answer_hidden and run.status == "failed":
            failed_run = {"run_id": run.id, "message": (run.error or {}).get("message", "重新回答失败")}
    return {"revision": conversation.turn_revision, "message_id": current.id if current else None,
            "can_reanswer": allowed, "active_run_id": active_run, "failed_run": failed_run, "versions": versions}


def check_revision(conversation, revision):
    if revision is not None and revision != conversation.turn_revision:
        raise AppError(409, "TURN_VERSION_CONFLICT", "对话已有更新，请刷新后再操作")


def check_send(session, conversation, revision):
    check_revision(conversation, revision)
    if session.scalar(select(Message.id).join(ResearchRun, ResearchRun.id == Message.run_id)
                      .where(Message.conversation_id == conversation.id, Message.answer_hidden.is_(True),
                             Message.role == "user", ResearchRun.status.not_in(TERMINAL)).limit(1)):
        raise AppError(409, "ANSWER_VERSION_RUNNING", "请等待重新回答完成，或先停止生成")
    conversation.turn_revision += 1


def _assert_latest(session, conversation, revision):
    check_revision(conversation, revision)
    if session.scalar(select(ResearchRun.id).where(ResearchRun.conversation_id == conversation.id,
                                                  ResearchRun.status.not_in(TERMINAL)).limit(1)):
        raise AppError(409, "CONVERSATION_RUNNING", "本对话还有任务进行中，请等待或停止后再操作")
    current = current_message(session, conversation.id)
    if not current or not current.run_id:
        raise AppError(409, "ANSWER_VERSION_UNAVAILABLE", "最近一轮暂无可用回答")
    return current


def create(session, conversation, project, body):
    current = _assert_latest(session, conversation, body.expected_turn_revision)
    if current.id != str(body.message_id):
        raise AppError(409, "TURN_VERSION_CONFLICT", "只能从当前选中的最近一轮重新回答")
    original = session.get(ResearchRun, current.run_id)
    reply = reply_for(session, original)
    if not can_reanswer(current, original, reply):
        raise AppError(409, "ANSWER_VERSION_UNAVAILABLE", "此轮请复制问题后作为新请求发送")
    attachments = current.attachments if body.attachments is None else list(dict.fromkeys(map(str, body.attachments)))
    if not set(attachments).issubset(current.attachments):
        raise AppError(422, "INVALID_ANSWER_ATTACHMENTS", "改写时仅可保留或移除本轮附件")
    for material_id in attachments:
        material = owned(session, Material, material_id)
        if material.project_id != project.id or material.status != "ready":
            raise AppError(409, "MATERIAL_NOT_READY", "原轮次附件已不可用，请移除后再发送")
    content = current.content if body.content is None else body.content
    patents = current.patent_references if body.keep_reference else []
    if not content.strip() and not attachments and not patents:
        raise AppError(422, "EMPTY_ANSWER_INPUT", "请输入文字或保留原附件、专利证据")
    group = current.answer_group_id or current.id
    current.answer_group_id = reply.answer_group_id = group
    reference = current.reference if body.keep_reference else None
    candidate = Message(conversation_id=conversation.id, role="user", content=content, reference=reference,
                        attachments=attachments, patent_references=patents, answer_group_id=group, answer_hidden=True)
    session.add(candidate)
    session.flush()
    pins = {key: original.payload[key] for key in ("research_id", "analysis_id", "reference_version_id")
            if original.payload.get(key) is not None and (key != "reference_version_id" or body.keep_reference)}
    if body.keep_reference and original.payload.get("explore_set_id"):
        pins["explore_set_id"] = original.payload["explore_set_id"]
    if body.keep_reference and (original.payload.get("search_scope") == "dataset"
            or original.payload.get("agent_runtime", {}).get("route", {}).get("search_scope") == "dataset"):
        pins["search_scope"] = "dataset"
    run = create_run(session, "chat", project, {"message_id": candidate.id, "answer_version": True,
                                               "attachments": attachments}, conversation.id)
    run.payload = {"operation_id": run.payload["operation_id"], "message_id": candidate.id,
                   "answer_version": True, "attachments": attachments, **pins}
    run.scope_version_id, run.dataset_version_ids = original.scope_version_id, list(original.dataset_version_ids)
    candidate.run_id = run.id
    conversation.turn_revision += 1
    return {"run_id": run.id, "message_id": candidate.id, "conversation_id": conversation.id, "status": run.status}


def activate(session, conversation, candidate):
    session.execute(update(Message).where(Message.conversation_id == conversation.id,
                                         Message.answer_group_id == candidate.answer_group_id)
                    .values(answer_hidden=Message.run_id.is_distinct_from(candidate.run_id)))
    conversation.turn_revision += 1


def select_version(session, conversation, body):
    current = _assert_latest(session, conversation, body.expected_turn_revision)
    for message, run in version_rows(session, current):
        if message.id == str(body.message_id) and run.status == "succeeded":
            if message.id != current.id:
                activate(session, conversation, message)
            return state(session, conversation)
    raise AppError(409, "ANSWER_VERSION_UNAVAILABLE", "此回答版本不可切换")
