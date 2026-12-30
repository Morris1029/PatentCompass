import asyncio
import base64
import hashlib
import json
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic_core import to_json
from sqlalchemy import func, select, text, tuple_
from sqlalchemy.orm import Session, load_only
from starlette.exceptions import HTTPException

from app import conversation_notices, conversation_versions, db, exploration, patent_evidence, schemas, task_service
from app.resource_service import record, owned, idempotent, public_value
from app.task_service import research_record
from app.config import get_settings
from app.data_service import validate_scope
from app.errors import AppError
from app.files import resolve_file, store_stream
from app.upload_service import UPLOAD_LIMIT, upload_metadata
from app.jobs import TERMINAL, create_run, dispatch_pending, emit_event
from app.models import (AnalysisResult, Chart, Conversation, Dataset, DatasetVersion, Evidence,
                        Message, PatentApplication, PatentPublication, Project,
                        Report, ReportVersion, ResearchVersion, ResearchRun, RunEvent, ScopeVersion, StoredFile,
                        ChartVersion, DatasetSource, ImportConflict, Material, MaterialBlock, new_id, utcnow)

logger = logging.getLogger(__name__)


def session_dependency():
    with db.session_scope() as session:
        yield session


DB = Annotated[Session, Depends(session_dependency, scope="function")]


ANALYSIS_CONTEXT_COLUMNS = (AnalysisResult.id, AnalysisResult.project_id, AnalysisResult.run_id,
                            AnalysisResult.scope_version_id, AnalysisResult.dataset_version_ids)
CHART_CONTEXT_COLUMNS = (Chart.id, Chart.project_id, Chart.analysis_id, Chart.kind, Chart.version_id)





def paginate(rows, limit, cursor=None, reverse=False):
    ordered = sorted(rows, key=lambda row: (row.created_at, row.id), reverse=reverse)
    if cursor:
        try:
            cursor_data = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            point = (cursor_data["created_at"], cursor_data["id"])
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise AppError(422, "INVALID_CURSOR", "分页游标无效")
        ordered = [row for row in ordered if ((row.created_at.isoformat(), row.id) < point if reverse
                                              else (row.created_at.isoformat(), row.id) > point)]
    selected = ordered[:limit]
    next_cursor = None
    if len(ordered) > limit:
        last = selected[-1]
        next_cursor = base64.urlsafe_b64encode(json.dumps({"created_at": last.created_at.isoformat(),
                                                         "id": last.id}).encode()).decode()
    return {"items": [record(row) for row in selected], "next_cursor": next_cursor,
            "total": len(rows), "returned_count": len(selected)}


def _directory_page(session, model, limit, cursor=None):
    conditions = [model.owner_id == get_settings().dev_owner_id]
    total = session.scalar(select(func.count()).select_from(model).where(*conditions))
    if cursor:
        try:
            point = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            created_at = datetime.fromisoformat(point["created_at"])
            identifier = UUID(point["id"])
            conditions.append(tuple_(model.created_at, model.id) < tuple_(created_at, identifier))
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise AppError(422, "INVALID_CURSOR", "分页游标无效")
    rows = session.scalars(select(model).where(*conditions)
                          .order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1)).all()
    selected = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = selected[-1]
        next_cursor = base64.urlsafe_b64encode(json.dumps({"created_at": last.created_at.isoformat(),
                                                         "id": last.id}).encode()).decode()
    return {"items": [record(row) for row in selected], "next_cursor": next_cursor,
            "total": total, "returned_count": len(selected)}


def mutate(session, request, response, payload, callback, status_code=200):
    value, response.status_code = idempotent(session, request.method + " " + request.url.path,
        request.headers.get("Idempotency-Key") or request.state.request_id, payload, callback, status_code)
    return value


def task_result(run, **extra):
    return {"run_id": run.id, "status": run.status, **extra}


def research_for(session, project, research_id):
    if not research_id:
        return None
    research = owned(session, ResearchVersion, research_id, lock=True)
    if session.get(Report, research.report_id).project_id != project.id:
        raise AppError(404, "RESEARCH_NOT_FOUND", "研究版本不属于此项目")
    return research




def revision_metadata(session, value):
    result = dict(value)
    research = session.get(ResearchVersion, result.get("research_id")) if result.get("research_id") else None
    source = session.get(Message, result.get("source_message_id")) if result.get("source_message_id") else None
    return {**result, "research_number": research.number if research else None,
            "main_conversation_id": research.main_conversation_id if research else None,
            "source_conversation_id": source.conversation_id if source else result.get("conversation_id")}


def _full_versions(project_id, items, page):
    """Serialize one immutable version at a time, releasing the connection before sending bytes."""
    from app.chart_service import expand_report_content
    yield b'{"items":['
    for index, item in enumerate(items):
        with db.session_scope() as session:
            version = owned(session, ReportVersion, item["id"])
            content = expand_report_content(session, project_id, version.content)
            data = to_json(schemas.ReportVersionResponse.model_validate({**item, "content": content}))
        del version, content
        if index:
            yield b","
        yield data
        del data
    yield b"]," + to_json(page)[1:]


def update_scope(session, project, expected_id, changes, confirmed, research=None, *, selection=None,
                 exact_selection=False, dataset_version=None):
    current_id = research.scope_version_id if research else project.scope_version_id
    if current_id != str(expected_id):
        raise AppError(409, "SCOPE_VERSION_CONFLICT", "范围已被更新，请刷新后重试")
    old = session.get(ScopeVersion, current_id)
    content = validate_scope({**old.content, **changes}, inherited=old.content)
    if selection:
        if exact_selection:
            for key in ("q", "applicant", "ipc", "start", "end", "application_start", "application_end"):
                content.pop(key, None)
        content["fixed_selection"] = selection
    number = session.scalar(select(func.max(ScopeVersion.number)).where(ScopeVersion.project_id == project.id)) or 0
    scope = ScopeVersion(project_id=project.id, number=number + 1, content=content, confirmed=confirmed)
    session.add(scope)
    session.flush()
    if research:
        from app.research_service import set_context
        changes = {"dataset_ids": [dataset_version]} if dataset_version else {}
        set_context(session, research, scope_id=scope.id, analysis_id=None, **changes)
    else:
        if dataset_version:
            project.dataset_version_id = dataset_version
        project.scope_version_id = scope.id
        if selection or old.content.get("fixed_selection") or dataset_version:
            project.current_analysis_id = None
        project.revision += 1
    return scope


def adopt_explore_scope(session, project, research, body):
    current, scope_id = exploration.context(project, research)
    if scope_id != str(body.expected_scope_version_id):
        raise AppError(409, "SCOPE_VERSION_CONFLICT", "范围已被更新，请刷新后重试")
    selected = exploration.frozen(session, project.id, body.selection_id)
    exploration.require_selection_context(selected, current, scope_id)
    version = selected["version"]
    cross_dataset = version != current
    revision = research.revision if research else project.revision
    if (body.expected_revision is not None or cross_dataset) and body.expected_revision != revision:
        raise AppError(409, "PROJECT_REVISION_CONFLICT", "项目或研究已发生变化，请刷新后重试")
    if cross_dataset and body.operation == "add":
        raise AppError(409, "CROSS_DATASET_ADOPTION_REQUIRED", "请将跨库集合设为研究范围或创建新研究")
    if cross_dataset and not body.preview and not body.confirmed:
        raise AppError(409, "CROSS_DATASET_CONFIRMATION_REQUIRED", "请确认采用新数据库及所选研究范围")
    selected_ids = set(selected["ids"])
    if not selected_ids:
        raise AppError(422, "EMPTY_SELECTION", "所选集合没有申请")
    if owned(session, DatasetVersion, version).status != "ready":
        raise AppError(409, "DATASET_NOT_READY", "请选择就绪的数据版本")
    available = session.scalar(select(func.count()).select_from(PatentApplication).where(
        PatentApplication.dataset_version_id == version, PatentApplication.id.in_(selected_ids)))
    if available != len(selected_ids):
        raise AppError(409, "INCOMPLETE_SELECTION", "原集合存在不可访问记录")
    previous = exploration.research_member_ids(session, project.id, current, scope_id)
    members = previous | selected_ids if body.operation == "add" else selected_ids
    result = {"count": len(selected_ids), "previous_count": len(previous), "new_count": len(members),
              "scope_version_id": scope_id, "research_id": research.id if research else None,
              "previous_version": current, "new_version": version, "cross_dataset": cross_dataset}
    if body.preview or (body.operation == "add" and previous == members and
                        session.get(ScopeVersion, scope_id).confirmed):
        return result

    if members == selected_ids:
        selection_id = str(body.selection_id)
    else:
        combined = exploration.create_selection(session, project, research, exploration.Selection(
            research_id=research.id if research else None, version=version, scope=scope_id,
            search_scope="dataset", ids=sorted(members), label="合并后的研究范围"))
        selection_id = combined["id"]

    if body.operation == "new":
        from app.research_service import create_draft, set_context
        report = session.scalar(select(Report).where(Report.project_id == project.id).with_for_update())
        if not report:
            report = Report(project_id=project.id)
            session.add(report)
            session.flush()
        base = (research.current_revision_id or research.base_revision_id) if research else None
        research = create_draft(session, report, base or report.current_version_id)
        set_context(session, research, scope_id=scope_id, dataset_ids=[version], analysis_id=None)
        result.update(research_id=research.id, conversation_id=research.main_conversation_id)

    scope = update_scope(session, project, scope_id, {}, True, research,
                         selection={"id": selection_id, "version": version, "count": len(members)},
                         exact_selection=True, dataset_version=version if cross_dataset else None)
    return {**result, "scope_version_id": scope.id}


def select_run_dataset(session, run, project, research, values):
    current_revision = research.revision if research else project.revision
    expected_revision = run.input_request.get("expected_research_revision" if research else "expected_project_revision", current_revision)
    if current_revision != expected_revision:
        if values.get("confirm_project_change") is not True or values.get("expected_revision") != current_revision:
            raise AppError(409, "PROJECT_REVISION_CONFLICT", "项目数据或范围已变化，请核对最新状态后重新确认采用数据",
                           {"revision": current_revision, "dataset_version_id": (research.dataset_version_ids or [None])[0] if research else project.dataset_version_id})
    version = owned(session, DatasetVersion, values.get("dataset_version_id"))
    if version.status != "ready":
        raise AppError(409, "DATASET_NOT_READY", "所选数据版本尚未就绪")
    exploration.require_dataset_binding_scope(session, research.scope_version_id if research else project.scope_version_id, version.id)
    if research:
        from app.research_service import set_context
        set_context(session, research, dataset_ids=[version.id], analysis_id=None)
    else:
        project.dataset_version_id = version.id
        project.revision += 1
    run.dataset_version_ids = [version.id]
    run.payload = {key: value for key, value in run.payload.items() if key not in {"analysis_id", "execution_authorization"}}


def check_reference(session, project, reference):
    if not reference:
        return
    from app.markdown_text import markdown_visible_text
    version = owned(session, ReportVersion, reference["report_version_id"])
    if session.get(Report, version.report_id).project_id != project.id:
        raise AppError(404, "REFERENCE_NOT_FOUND", "引用不属于当前项目")
    from patentcompass_core.report_document import comparison_blocks
    blocks = version.content.get("blocks", [])
    requested = reference.get("block_ids") or [reference.get("block_id")]
    if any(identifier and identifier not in {item["id"] for item in blocks} for identifier in requested):
        blocks = comparison_blocks(version.content)
    if reference.get("block_id"):
        block = next((item for item in blocks if item.get("id") == reference["block_id"]), None)
        if not block:
            raise AppError(404, "BLOCK_NOT_FOUND", "引用段落不存在")
        if (reference.get("text") and reference["text"] not in str(block.get("text", ""))
                and " ".join(reference["text"].split()) not in markdown_visible_text(str(block.get("text", "")))):
            raise AppError(409, "REFERENCE_TEXT_MISMATCH", "引用原文与报告版本不匹配")
    if reference.get("block_ids"):
        selected = [item for item in blocks if item.get("id") in reference["block_ids"]]
        if len(selected) != len(set(reference["block_ids"])):
            raise AppError(404, "BLOCK_NOT_FOUND", "引用正文块不存在")
        if (reference.get("text") and " ".join(reference["text"].split()) not in " ".join(
                " ".join(str(item.get("text", "")) for item in selected).split())
                and " ".join(reference["text"].split()) not in " ".join(
                    markdown_visible_text(str(item.get("text", ""))) for item in selected)):
            raise AppError(409, "REFERENCE_TEXT_MISMATCH", "引用文字与报告快照不匹配")


def create_project_record(session, name, scope):
    owner = get_settings().dev_owner_id
    project = Project(owner_id=owner, name=name, dataset_version_id=exploration.default_dataset_version(session, owner))
    session.add(project)
    session.flush()
    version = ScopeVersion(project_id=project.id, number=1, confirmed=False, content=validate_scope(scope))
    session.add(version)
    session.flush()
    project.scope_version_id = version.id
    return project


def start_conversation(session, project, message):
    title = message.content[:80] or ("专利证据核查" if message.patent_references else "资料研究")
    conversation = Conversation(project_id=project.id, title=title)
    session.add(conversation)
    session.flush()
    return make_message(session, project, conversation, message)


def make_message(session, project, conversation, message):
    value = message.model_dump(mode="json")
    check_reference(session, project, value.get("reference"))
    patent_refs = patent_evidence.snapshots(session, project, message.patent_references)
    if message.selection_id:
        if message.reference or patent_refs or message.action not in {"chat", "auto"}:
            raise AppError(422, "CONFLICTING_REFERENCES", "整组提问请单独发送，不能同时指定其他证据")
        patent_refs = exploration.message_selection(session, project, message.selection_id)
    for material_id in message.attachments:
        material = owned(session, Material, material_id)
        if material.project_id != project.id:
            raise AppError(404, "MATERIAL_NOT_FOUND", "资料不属于此项目")
        if material.status != "ready":
            raise AppError(409, "MATERIAL_NOT_READY", "请等待附件解析完成后发送", {"material_id": material.id})
    from app.research_service import for_conversation, ensure_for_report
    research = research_for(session, project, message.research_id) if message.research_id else for_conversation(session, conversation.id)
    if message.reference:
        cited = session.get(ReportVersion, str(message.reference.report_version_id))
        report = session.get(Report, cited.report_id)
        ensure_for_report(session, report)
        research = session.get(ResearchVersion, cited.research_id)
    # A temporary citation must never silently become the scope of later turns.
    pin = message.selection_id and message.content.strip().rstrip("。") in {
        "固定此集合为研究范围并生成态势分析", "固定此集合为研究范围并完成语义分类"}
    if pin:
        project = owned(session, Project, project.id, lock=True)
        if research:
            research = owned(session, ResearchVersion, research.id, lock=True)
        group = exploration.frozen(session, project.id, message.selection_id)
        exploration.require_current(group, *exploration.context(project, research))
        if not session.get(ScopeVersion, group["scope"]).confirmed:
            raise AppError(409, "SCOPE_REQUIRED", "请先确认研究范围")
        current_ids = exploration.research_member_ids(session, project.id, group["version"], group["scope"])
        update_scope(session, project, group["scope"], {}, True, research, selection={
            "id": str(message.selection_id), "version": group["version"], "count": len(group["ids"])},
            exact_selection=not set(group["ids"]).issubset(current_ids))
        message = message.model_copy(update={"action": "analyze", "semantic_mode":
            "full" if "语义分类" in message.content else "off"})
    if message.action in {"analyze", "generate_report"} and not (research.dataset_version_ids if research else project.dataset_version_id):
        raise AppError(409, "DATASET_REQUIRED", "请先绑定就绪的数据版本")
    row = Message(conversation_id=conversation.id, role="user", content=message.content,
                  reference=value.get("reference"), attachments=value["attachments"], patent_references=patent_refs)
    session.add(row)
    session.flush()
    run = create_run(session, message.action, project, {"message_id": row.id, "report_mode": message.report_mode,
                     "semantic_mode": message.semantic_mode, "semantic_preference": message.semantic_mode, "attachments": value["attachments"],
                     **({"agent_runtime_version": 1} if get_settings().llm_enabled or message.action in {"auto", "chat"}
                        or message.semantic_mode == "full" or message.report_mode == "ai" else {}),
                     **({"research_id": research.id} if research else {})}, conversation.id)
    if not research and message.action in {"chat", "auto"} and project.current_analysis_id:
        analysis = session.get(AnalysisResult, project.current_analysis_id)
        if analysis.scope_version_id == run.scope_version_id and analysis.dataset_version_ids == run.dataset_version_ids:
            run.payload = {**run.payload, "analysis_id": analysis.id}
    from app.conversation_routing import requests_dataset_search
    if message.action == "chat" and not message.reference and requests_dataset_search(message.content):
        run.payload = {**run.payload, "reference_version_id": None, "analysis_id": None}
    elif message.action == "chat" and not message.reference and not run.payload.get("reference_version_id"):
        report = session.scalar(select(Report).where(Report.project_id == project.id))
        if report and report.current_version_id:
            run.payload = {**run.payload, "reference_version_id": report.current_version_id}
    if message.reference or (message.action == "chat" and run.payload.get("reference_version_id")):
        version = session.get(ReportVersion, str(message.reference.report_version_id) if message.reference else run.payload["reference_version_id"])
        run.scope_version_id, run.dataset_version_ids = version.scope_version_id, list(version.dataset_version_ids)
        run.payload = {**run.payload, "reference_version_id": version.id, "analysis_id": version.analysis_id}
    if pin:
        run.payload = {**run.payload, "fixed_set_id": str(message.selection_id), "reference_version_id": None}
    if message.selection_id and not pin:
        group = exploration.frozen(session, project.id, message.selection_id)
        run.scope_version_id, run.dataset_version_ids = group["scope"], [group["version"]]
        run.payload = {**run.payload, "explore_set_id": str(message.selection_id),
                       "analysis_id": group.get("analysis_id"), "reference_version_id": None}
    row.run_id = run.id
    return task_result(run, conversation_id=conversation.id, message_id=row.id)


def message_idempotency_payload(message):
    value = message.model_dump(mode="json")
    if value["expected_turn_revision"] is None:
        del value["expected_turn_revision"]
    if not value["patent_references"]:
        del value["patent_references"]
    if not value["selection_id"]:
        del value["selection_id"]
    return value


def lock_conversation_and_project(session, conversation_id):
    conversation = owned(session, Conversation, conversation_id)
    project = owned(session, Project, conversation.project_id, lock=True)
    return owned(session, Conversation, conversation_id, lock=True), project


async def _dispatcher(stop, ready):
    while not stop.is_set():
        ready.clear()
        try:
            await asyncio.to_thread(dispatch_pending)
        except Exception:
            logger.exception("Task dispatcher temporarily unavailable")
        try:
            await asyncio.wait_for(ready.wait(), timeout=get_settings().dispatch_interval)
        except TimeoutError:
            pass


def create_app(start_dispatcher=True):
    from app.mcp_server import create_mcp
    mcp_server, mcp_app = create_mcp()

    @asynccontextmanager
    async def lifespan(app):
        async with mcp_server.session_manager.run():
            stop = asyncio.Event()
            app.state.dispatch_ready = asyncio.Event()
            task = asyncio.create_task(_dispatcher(stop, app.state.dispatch_ready)) if start_dispatcher else None
            try:
                yield
            finally:
                stop.set()
                if task:
                    app.state.dispatch_ready.set()
                    await task

    app = FastAPI(title="PatentCompass API", version="0.1.0", lifespan=lifespan,
                  responses={400: {"model": schemas.ErrorResponse}, 404: {"model": schemas.ErrorResponse},
                             409: {"model": schemas.ErrorResponse}, 422: {"model": schemas.ErrorResponse},
                             503: {"model": schemas.ErrorResponse}})

    app.mount("/mcp", mcp_app)

    @app.middleware("http")
    async def request_id(request, call_next):
        request.state.request_id = request.headers.get("X-Request-ID", "")[:100] or new_id()
        response = await call_next(request)
        # Function-scoped sessions have committed by now. Keep the timer for
        # lease recovery, MCP calls and tasks created by other processes.
        if response.status_code == 202 and start_dispatcher and hasattr(app.state, "dispatch_ready"):
            app.state.dispatch_ready.set()
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(AppError)
    async def app_error(request, exc):
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message,
                            "details": jsonable_encoder(exc.details), "request_id": request.state.request_id})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse(status_code=422, content={"code": "VALIDATION_ERROR", "message": "请求参数无效",
                            "details": jsonable_encoder(exc.errors(), custom_encoder={ValueError: str}),
                            "request_id": request.state.request_id})

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse(status_code=exc.status_code, content={"code": "HTTP_ERROR", "message": str(exc.detail),
                            "details": None, "request_id": request.state.request_id})

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        logger.error("Request failed: %s", request.state.request_id, exc_info=exc)
        return JSONResponse(status_code=500, content={"code": "INTERNAL_ERROR", "message": "服务暂时无法完成请求",
                            "details": None, "request_id": request.state.request_id},
                            headers={"X-Request-ID": request.state.request_id})

    @app.get("/health/live", response_model=schemas.HealthResponse, tags=["health"])
    def live():
        return {"status": "ok"}

    @app.get("/health/ready", response_model=schemas.HealthResponse, tags=["health"])
    def ready(response: Response):
        from redis import Redis
        database = vector = redis = False
        try:
            with db.engine.connect() as connection:
                database = connection.scalar(text("SELECT 1")) == 1
                vector = bool(connection.scalar(text("SELECT 1 FROM pg_extension WHERE extname='vector'")))
            redis = bool(Redis.from_url(get_settings().redis_url, socket_connect_timeout=1, socket_timeout=1).ping())
        except Exception:
            logger.warning("Readiness dependencies unavailable")
        if not (database and vector and redis):
            response.status_code = 503
        return {"status": "ready" if database and vector and redis else "unavailable", "database": database,
                "pgvector": vector, "redis": redis,
                "capabilities": {"chat": get_settings().llm_enabled, "embeddings": get_settings().embedding_enabled,
                                 "statistical_reports": True, "pdf_export": False}}

    @app.post("/api/projects", response_model=schemas.ProjectResponse, status_code=201, tags=["projects"])
    def create_project(body: schemas.ProjectCreate, request: Request, response: Response, session: DB):
        def action():
            return record(create_project_record(session, body.name, dict(body.scope)))
        return mutate(session, request, response, body.model_dump(mode="json"), action, 201)

    @app.get("/api/projects", response_model=schemas.Page[schemas.ProjectResponse], tags=["projects"])
    def projects(session: DB, limit: int = Query(50, ge=1, le=200), cursor: str | None = None):
        page = _directory_page(session, Project, limit, cursor)
        ids = [item["id"] for item in page["items"]]
        reports = dict(session.execute(select(Report.project_id, Report.current_version_id)
                                       .where(Report.project_id.in_(ids))).all()) if ids else {}
        for item in page["items"]:
            item["current_report_version_id"] = reports.get(item["id"])
        return page

    @app.get("/api/projects/{id}", response_model=schemas.ProjectResponse, tags=["projects"])
    def project_detail(id: UUID, session: DB):
        project = owned(session, Project, id)
        report = session.scalar(select(Report).where(Report.project_id == project.id))
        scope = session.get(ScopeVersion, project.scope_version_id)
        active = session.scalars(select(ResearchRun).where(ResearchRun.project_id == project.id,
                                ResearchRun.status.not_in(TERMINAL)).order_by(ResearchRun.created_at)).all()
        last = session.scalar(select(Conversation).where(Conversation.project_id == project.id)
                              .order_by(Conversation.created_at.desc(), Conversation.id.desc()).limit(1))
        return {**record(project), "scope": record(scope),
                "dataset_version_ids": [project.dataset_version_id] if project.dataset_version_id else [],
                "report_id": report.id if report else None,
                "current_report_version_id": report.current_version_id if report else None,
                "current_research_id": report.current_research_id if report else None,
                "active_runs": [{"id": item.id, "kind": item.kind, "status": item.status} for item in active],
                "last_conversation_id": last.id if last else None}

    @app.delete("/api/projects/{id}", response_model=schemas.ProjectDeleteResponse, tags=["projects"])
    def delete_project(id: UUID, request: Request, response: Response, background: BackgroundTasks, session: DB):
        from app.project_service import delete_project as remove_project, remove_project_files
        def action():
            result, keys = remove_project(session, str(id))
            background.add_task(remove_project_files, keys)
            return result
        return mutate(session, request, response, {}, action)

    @app.patch("/api/projects/{id}/scope", response_model=schemas.ScopeResponse, tags=["projects"])
    def scope_update(id: UUID, body: schemas.ScopeUpdate, request: Request, response: Response, session: DB):
        def action():
            project = owned(session, Project, id, lock=True)
            research = research_for(session, project, body.research_id)
            scope = update_scope(session, project, body.expected_scope_version_id, body.changes, body.confirmed, research)
            return {**record(scope), "project_revision": research.revision if research else project.revision,
                    "analysis_status": "stale" if project.current_analysis_id else "not_generated"}
        return mutate(session, request, response, body.model_dump(mode="json"), action)

    @app.get("/api/datasets", response_model=schemas.Page[schemas.DatasetResponse], tags=["datasets"])
    def datasets(session: DB, limit: int = Query(50, ge=1, le=200), cursor: str | None = None):
        result = _directory_page(session, Dataset, limit, cursor)
        grouped = {item["id"]: [] for item in result["items"]}
        if grouped:
            for version in session.scalars(select(DatasetVersion).where(DatasetVersion.dataset_id.in_(grouped))
                                           .order_by(DatasetVersion.created_at)):
                grouped[version.dataset_id].append(record(version))
        for item in result["items"]:
            item["versions"] = grouped[item["id"]]
        return result

    @app.post("/api/datasets/imports", response_model=schemas.TaskResponse, status_code=202, tags=["datasets"])
    def import_dataset(request: Request, response: Response, session: DB,
                       file: UploadFile | None = File(None), source_file_id: UUID | None = Form(None),
                       name: str | None = Form(None, min_length=1, max_length=300), source_metadata: str = Form("{}"),
                       base_dataset_version_id: UUID | None = Form(None), research_id: UUID | None = Form(None)):
        if research_id:
            owned(session, ResearchVersion, research_id)
        if (file is None) == (source_file_id is None):
            raise AppError(422, "IMPORT_SOURCE_REQUIRED", "上传文件和 source_file_id 必须且只能提供一项")
        try:
            metadata = json.loads(source_metadata)
            if not isinstance(metadata, dict):
                raise ValueError()
        except ValueError:
            raise AppError(422, "INVALID_SOURCE_METADATA", "来源说明需要 JSON 对象")
        size, digest = upload_metadata(file.file) if file else (0, None)
        if file and (not file.filename or not file.filename.lower().endswith(".xlsx") or size > UPLOAD_LIMIT):
            raise AppError(422, "INVALID_IMPORT_FILE", "请上传不超过 20MB 的 .xlsx 文件")
        if not name or not name.strip():
            filename = file.filename if file else owned(session, StoredFile, source_file_id).original_name
            stem = filename.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0].strip()
            name = stem[:300] or "专利数据"
        payload = {"source_file_id": str(source_file_id) if source_file_id else None,
                   "sha256": digest,
                   "name": name, "source_metadata": metadata,
                   "base_dataset_version_id": str(base_dataset_version_id) if base_dataset_version_id else None}
        def action():
            source = owned(session, StoredFile, source_file_id) if source_file_id else None
            if source and source.kind != "raw":
                raise AppError(422, "INVALID_SOURCE_FILE", "只能从原始导入文件创建数据集")
            file_hash = source.sha256 if source else payload["sha256"]
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": "import:" + file_hash})
            if base_dataset_version_id:
                base = owned(session, DatasetVersion, base_dataset_version_id)
                if base.status != "ready":
                    raise AppError(409, "BASE_DATASET_NOT_READY", "合并基础版本尚未就绪")
                fingerprint = hashlib.sha256(f"{base.id}:{file_hash}:cnipa-v1:merge-v1".encode()).hexdigest()
                version = session.scalar(select(DatasetVersion).where(DatasetVersion.merge_fingerprint == fingerprint))
                if version:
                    run = session.scalar(select(ResearchRun).where(ResearchRun.kind == "merge_import",
                        ResearchRun.payload["dataset_version_id"].astext == version.id).order_by(ResearchRun.created_at.desc()).limit(1))
                    if run.status == "cancelled":
                        run = create_run(session, "merge_import", payload=dict(run.payload), retry_of_id=run.id)
                    return task_result(run, dataset_id=base.dataset_id, dataset_version_id=version.id,
                                       source_file_id=version.source_file_id, reused=True)
                source = source or store_stream(session, file.file, file.filename, "raw")
                version = DatasetVersion(dataset_id=base.dataset_id, source_file_id=source.id, status="pending",
                    base_version_id=base.id, merge_fingerprint=fingerprint,
                    source_metadata={**base.source_metadata, **metadata})
                session.add(version)
                session.flush()
                run = create_run(session, "merge_import", payload={"dataset_version_id": version.id,
                    "source_file_id": source.id, "base_dataset_version_id": base.id, "merge_fingerprint": fingerprint})
                return task_result(run, dataset_id=base.dataset_id, dataset_version_id=version.id,
                                   source_file_id=source.id, reused=False)
            dataset = session.scalar(select(Dataset).where(Dataset.owner_id == get_settings().dev_owner_id,
                                                          Dataset.source_sha256 == file_hash))
            if dataset:
                version = session.scalar(select(DatasetVersion).where(DatasetVersion.dataset_id == dataset.id,
                     DatasetVersion.rule_version == "cnipa-v1", DatasetVersion.base_version_id.is_(None)))
                run = session.scalar(select(ResearchRun).where(ResearchRun.kind == "import",
                                     ResearchRun.payload["dataset_version_id"].astext == version.id)
                                     .order_by(ResearchRun.created_at.desc()).limit(1))
                if run.status == "cancelled":
                    run = create_run(session, "import", payload={"dataset_version_id": version.id}, retry_of_id=run.id)
                    if version.status != "ready":
                        version.status = "pending"
                        version.quality = {key: value for key, value in version.quality.items() if key != "error"}
                return task_result(run, dataset_id=dataset.id, dataset_version_id=version.id,
                                   source_file_id=version.source_file_id, reused=True)
            source = source or store_stream(session, file.file, file.filename, "raw")
            dataset = Dataset(owner_id=get_settings().dev_owner_id, name=name, source_sha256=source.sha256)
            session.add(dataset)
            session.flush()
            version = DatasetVersion(dataset_id=dataset.id, source_file_id=source.id, rule_version="cnipa-v1",
                                     status="pending", source_metadata=metadata)
            session.add(version)
            session.flush()
            session.add(DatasetSource(version_id=version.id, file_id=source.id, details={"kind": "original"}))
            run = create_run(session, "import", payload={"dataset_version_id": version.id})
            return task_result(run, dataset_id=dataset.id, dataset_version_id=version.id, source_file_id=source.id, reused=False)
        return mutate(session, request, response, payload, action, 202)

    @app.get("/api/datasets/{id}/quality", response_model=schemas.QualityResponse, tags=["datasets"])
    def quality(id: UUID, session: DB, dataset_version_id: UUID):
        dataset = owned(session, Dataset, id)
        version = owned(session, DatasetVersion, dataset_version_id)
        if version.dataset_id != dataset.id:
            raise AppError(404, "VERSION_NOT_FOUND", "数据版本不属于此数据集")
        return {"dataset_id": dataset.id, "dataset_version_id": version.id, "status": version.status,
                "quality": version.quality, "source_metadata": version.source_metadata, "source_file_id": version.source_file_id,
                "base_version_id": version.base_version_id,
                "conflicts": [record(row) for row in session.scalars(select(ImportConflict).where(ImportConflict.version_id == version.id))],
                "sources": [record(row) for row in session.scalars(select(DatasetSource).where(DatasetSource.version_id == version.id))]}

    @app.put("/api/projects/{id}/datasets", response_model=schemas.ProjectResponse, tags=["datasets"])
    def bind_dataset(id: UUID, body: schemas.DatasetBinding, request: Request, response: Response, session: DB):
        def action():
            project = owned(session, Project, id, lock=True)
            research = research_for(session, project, body.research_id)
            if (research.revision if research else project.revision) != body.expected_revision:
                raise AppError(409, "PROJECT_REVISION_CONFLICT", "项目已发生变化，请刷新后重试")
            version = owned(session, DatasetVersion, body.dataset_version_ids[0])
            if version.status != "ready":
                raise AppError(409, "DATASET_NOT_READY", "数据版本尚未通过质量检查")
            exploration.require_dataset_binding_scope(session, research.scope_version_id if research else project.scope_version_id, version.id)
            if research:
                from app.research_service import set_context
                set_context(session, research, dataset_ids=[version.id], analysis_id=None)
                return {**record(project), "revision": research.revision, "dataset_version_id": version.id,
                        "scope_version_id": research.scope_version_id, "current_analysis_id": research.analysis_id}
            project.dataset_version_id = version.id
            project.current_analysis_id = None
            project.revision += 1
            return record(project)
        return mutate(session, request, response, body.model_dump(mode="json"), action)

    @app.get("/api/exploration/versions", tags=["patents"])
    def explore_versions(session: DB, limit: int = Query(200, ge=1, le=500)):
        return {"items": exploration.versions(session)[:limit]}

    @app.get("/api/projects/{id}/explore", tags=["patents"])
    def explore(id: UUID, session: DB, research_id: UUID | None = None, selection_id: UUID | None = None,
                analysis_id: UUID | None = None, summary_only: bool = False,
                search_scope: Literal["dataset", "research"] = "research", offset: int = Query(0, ge=0),
                limit: int | None = Query(None, ge=1, le=500), search_dataset_version_id: UUID | None = None):
        project = owned(session, Project, id)
        if summary_only:
            return exploration.analysis_choices(session, project, research_for(session, project, research_id))
        return exploration.explore(session, project, research_for(session, project, research_id), selection_id, analysis_id,
                                    search_scope, offset, limit, search_dataset_version_id)

    @app.get("/api/projects/{id}/explore/{patent_id}", tags=["patents"])
    def explore_detail(id: UUID, patent_id: UUID, session: DB, research_id: UUID | None = None,
                       selection_id: UUID | None = None, analysis_id: UUID | None = None,
                        search_scope: Literal["dataset", "research"] = "research", search_dataset_version_id: UUID | None = None):
        project = owned(session, Project, id)
        return exploration.detail(session, project, research_for(session, project, research_id), patent_id, selection_id,
                                   analysis_id, search_scope, search_dataset_version_id)

    @app.post("/api/projects/{id}/explore", tags=["patents"])
    def select_patents(id: UUID, body: exploration.Selection, request: Request, response: Response, session: DB):
        def action():
            project = owned(session, Project, id)
            return exploration.create_selection(session, project, research_for(session, project, body.research_id), body)
        return mutate(session, request, response, body.model_dump(mode="json"), action)

    @app.post("/api/projects/{id}/explore/actions", tags=["patents"])
    def explore_action(id: UUID, body: exploration.Action, request: Request, response: Response, session: DB):
        def action():
            project = owned(session, Project, id, lock=True)
            return exploration.execute(session, project, research_for(session, project, body.research_id), body)
        return mutate(session, request, response, body.model_dump(mode="json"), action, 202)

    @app.post("/api/projects/{id}/explore/scope", tags=["patents"])
    def explore_scope(id: UUID, body: schemas.ExploreScopeUpdate, request: Request, response: Response, session: DB):
        def action():
            project = owned(session, Project, id, lock=True)
            return adopt_explore_scope(session, project, research_for(session, project, body.research_id), body)
        payload = body.model_dump(mode="json")
        if body.expected_revision is None:
            payload.pop("expected_revision")
        if not body.confirmed:
            payload.pop("confirmed")
        return mutate(session, request, response, payload, action)

    @app.get("/api/projects/{id}/patents", response_model=schemas.PatentPage, tags=["patents"])
    def patents(id: UUID, session: DB, q: str = "", applicant: str | None = None, ipc: str | None = None,
                application_number: str | None = None, publication_number: str | None = None,
                start: int | None = None, end: int | None = None, application_start: date | None = None,
                application_end: date | None = None, mode: str = Query("auto", pattern="^(auto|field|keywords|semantic|hybrid)$"),
                limit: int = Query(50, ge=1, le=200), cursor: str | None = None, analysis_id: UUID | None = None,
                chart_id: UUID | None = None, chart_version_id: UUID | None = None, dimension_value: str | None = None,
                research_id: UUID | None = None, ipc_exact: bool = False):
        from app.data_service import search_patents
        project = owned(session, Project, id)
        research = research_for(session, project, research_id)
        validate_scope({"start": start, "end": end,
                        "application_start": application_start, "application_end": application_end})
        filters = {"q": q, "applicant": applicant, "ipc": ipc, "application_number": application_number,
                   "publication_number": publication_number, "start": start, "end": end,
                   "application_start": application_start.isoformat() if application_start else None,
                   "application_end": application_end.isoformat() if application_end else None,
                   "mode": mode, "limit": limit, "ipc_exact": ipc_exact}
        if research:
            filters.update(scope_version_id=research.scope_version_id, dataset_version_ids=list(research.dataset_version_ids))
        analysis = None
        if analysis_id:
            analysis = owned(session, AnalysisResult, analysis_id, columns=ANALYSIS_CONTEXT_COLUMNS)
            if analysis.project_id != project.id:
                raise AppError(404, "ANALYSIS_NOT_FOUND", "分析不属于此项目")
        if chart_id:
            from app.chart_service import dimension_members, validate_version
            chart = owned(session, Chart, chart_id, columns=CHART_CONTEXT_COLUMNS)
            if chart.project_id != project.id:
                raise AppError(404, "CHART_NOT_FOUND", "图表或版本不属于此项目")
            selected_version = validate_version(session, chart, str(chart_version_id) if chart_version_id else None)
            chart_analysis = session.get(AnalysisResult, chart.analysis_id, options=[load_only(*ANALYSIS_CONTEXT_COLUMNS)])
            if analysis and analysis.id != chart_analysis.id:
                raise AppError(409, "SNAPSHOT_CONFLICT", "图表与指定分析版本不一致")
            analysis = chart_analysis
            if dimension_value is not None:
                filters["application_ids"] = dimension_members(session, selected_version, dimension_value)
        if analysis:
            filters.update(scope_version_id=analysis.scope_version_id, dataset_version_ids=analysis.dataset_version_ids)
            if "application_ids" not in filters:
                filters["application_ids"] = analysis.patent_ids
        found = search_patents(session, project, filters, page_size=limit, cursor=cursor)
        page = {"items": [record(row) for row in found["items"]], "next_cursor": found["next_cursor"],
                "total": found["total"], "returned_count": len(found["items"])}
        from app.patent_bibliography import add_publications
        add_publications(session, page["items"])
        page.update(mode=found["mode"], candidate_count=found["candidate_count"],
                    scope_application_count=found["scope_application_count"],
                    requested_mode=found.get("requested_mode", mode), fallback_reason=found.get("fallback_reason"),
                    index_run_id=found.get("index_run_id"))
        for item in page["items"]:
            item["score"] = found.get("scores", {}).get(item["id"])
        return page

    @app.get("/api/projects/{id}/patents/{patent_id}", response_model=schemas.PatentResponse, tags=["patents"])
    def patent_detail(id: UUID, patent_id: UUID, session: DB, analysis_id: UUID | None = None, research_id: UUID | None = None):
        project = owned(session, Project, id)
        application = session.get(PatentApplication, str(patent_id))
        allowed_versions = [project.dataset_version_id]
        research = research_for(session, project, research_id)
        if research:
            allowed_versions = list(research.dataset_version_ids)
        if analysis_id:
            analysis = owned(session, AnalysisResult, analysis_id, columns=ANALYSIS_CONTEXT_COLUMNS)
            if analysis.project_id != project.id or not session.scalar(select(AnalysisResult.patent_ids.contains([str(patent_id)]))
                                                                       .where(AnalysisResult.id == analysis.id)):
                raise AppError(404, "PATENT_NOT_FOUND", "记录不在指定分析中")
            allowed_versions = analysis.dataset_version_ids
        if not application or application.dataset_version_id not in allowed_versions:
            raise AppError(404, "PATENT_NOT_FOUND", "专利不在此项目的数据范围内")
        publications = session.scalars(select(PatentPublication).where(PatentPublication.application_id == application.id)).all()
        return {**record(application), "publications": [record(item) for item in publications]}

    @app.get("/api/projects/{id}/patents/{patent_id}/evidence", tags=["patents"])
    def patent_reference_detail(id: UUID, patent_id: UUID, session: DB,
                                source_kind: Literal["project", "research", "analysis", "message"],
                                source_id: UUID, direction_id: str | None = Query(None, max_length=200)):
        project = owned(session, Project, id)
        reference = schemas.PatentReference(application_id=patent_id, source_kind=source_kind,
                                            source_id=source_id, direction_id=direction_id)
        return patent_evidence.resolve(session, project, reference, detail=True)

    @app.post("/api/conversations", response_model=schemas.TaskResponse, status_code=202, tags=["conversations"])
    def welcome_conversation(body: schemas.ConversationStart, request: Request, response: Response, session: DB):
        def action():
            project = create_project_record(session, body.project_name, {})
            return {**start_conversation(session, project, body.initial_message), "project_id": project.id}
        return mutate(session, request, response, body.model_dump(mode="json"), action, 202)

    @app.post("/api/projects/{id}/conversations", response_model=schemas.TaskResponse, status_code=202, tags=["conversations"])
    def new_conversation(id: UUID, body: schemas.ConversationCreate, request: Request, response: Response, session: DB):
        def action():
            project = owned(session, Project, id)
            return start_conversation(session, project, body.initial_message)
        return mutate(session, request, response, {"initial_message": message_idempotency_payload(body.initial_message)}, action, 202)

    @app.get("/api/projects/{id}/conversations", response_model=schemas.Page[schemas.ConversationResponse], tags=["conversations"])
    def conversations(id: UUID, session: DB, limit: int = Query(50, ge=1, le=200), cursor: str | None = None):
        project = owned(session, Project, id)
        result = paginate(session.scalars(select(Conversation).where(Conversation.project_id == project.id)).all(), limit, cursor, True)
        groups = {row.main_conversation_id: row for row in session.scalars(select(ResearchVersion).join(Report, ResearchVersion.report_id == Report.id).where(Report.project_id == project.id)) if row.main_conversation_id}
        for item in result["items"]:
            research = groups.get(item["id"])
            item.update(research_id=research.id if research else None, is_main=bool(research),
                        research_number=research.number if research else None,
                        research_status=research.status if research else None)
        return result

    @app.get("/api/conversations/{id}", tags=["conversations"])
    def conversation_detail(id: UUID, session: DB):
        from app.research_service import for_conversation
        conversation = owned(session, Conversation, id)
        research = for_conversation(session, conversation.id)
        details = research_record(session, research) if research else None
        return {**record(conversation), "research_id": research.id if research else None,
                "research": details, "context": details["context"] if details else None}

    @app.get("/api/conversations/{id}/messages/{message}/context", response_model=schemas.MessageContextPage, tags=["conversations"])
    def message_context(id: UUID, message: UUID, session: DB, limit: int = Query(50, ge=3, le=200)):
        conversation = owned(session, Conversation, id)
        target = owned(session, Message, message)
        if target.conversation_id != conversation.id:
            raise AppError(404, "MESSAGE_NOT_FOUND", "消息不属于此对话")
        visible = conversation_versions.visible_messages(conversation.id)
        if target.answer_hidden:
            target = session.scalar(visible.where(Message.answer_group_id == target.answer_group_id, Message.role == target.role)
                                    .order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
            if not target:
                raise AppError(404, "MESSAGE_NOT_FOUND", "消息尚未发布")
        point = (target.created_at, target.id)
        before = session.scalars(visible.where(
            tuple_(Message.created_at, Message.id) <= point).order_by(Message.created_at.desc(), Message.id.desc()).limit(limit // 2 + 1)).all()
        after = session.scalars(visible.where(
            tuple_(Message.created_at, Message.id) > point).order_by(Message.created_at, Message.id).limit(limit - len(before))).all()
        items = [record(row) for row in [*reversed(before), *after]]
        return {"items": items, "returned_count": len(items), "next_cursor": None, "target_message_id": target.id}

    @app.get("/api/conversations/{id}/messages", response_model=schemas.Page[schemas.MessageResponse], tags=["conversations"])
    def messages(id: UUID, session: DB, limit: int = Query(50, ge=1, le=200), cursor: str | None = None, latest: bool = False):
        conversation = owned(session, Conversation, id)
        page = paginate(session.scalars(conversation_versions.visible_messages(conversation.id)).all(), limit, cursor, latest)
        if latest:
            page["items"].reverse()
        return page

    @app.post("/api/conversations/{id}/messages", response_model=schemas.TaskResponse, status_code=202, tags=["conversations"])
    def send_message(id: UUID, body: schemas.MessageCreate, request: Request, response: Response, session: DB):
        def action():
            conversation, project = lock_conversation_and_project(session, id)
            conversation_versions.check_send(session, conversation, body.expected_turn_revision)
            return make_message(session, project, conversation, body)
        return mutate(session, request, response, message_idempotency_payload(body), action, 202)

    @app.get("/api/conversations/{id}/answer-versions", tags=["conversations"])
    def answer_versions(id: UUID, session: DB):
        return conversation_versions.state(session, owned(session, Conversation, id))

    @app.post("/api/conversations/{id}/answer-versions", response_model=schemas.TaskResponse, status_code=202, tags=["conversations"])
    def new_answer_version(id: UUID, body: schemas.AnswerVersionCreate, request: Request, response: Response, session: DB):
        def action():
            conversation, project = lock_conversation_and_project(session, id)
            return conversation_versions.create(session, conversation, project, body)
        return mutate(session, request, response, body.model_dump(mode="json"), action, 202)

    @app.post("/api/conversations/{id}/answer-versions/select", tags=["conversations"])
    def select_answer_version(id: UUID, body: schemas.AnswerVersionSelect, request: Request, response: Response, session: DB):
        return mutate(session, request, response, body.model_dump(mode="json"),
                      lambda: conversation_versions.select_version(session, owned(session, Conversation, id, lock=True), body))

    @app.get("/api/conversation-notifications", tags=["conversations"])
    def conversation_notifications(session: DB, request: Request, response: Response):
        feed = conversation_notices.list_notices(session)
        snapshot = json.dumps([feed["items"], feed["running_conversation_ids"]], default=str)
        etag = 'W/"' + hashlib.sha256(snapshot.encode()).hexdigest() + '"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        response.headers["ETag"] = etag
        return feed

    @app.post("/api/projects/{id}/runs", response_model=schemas.TaskResponse, status_code=202, tags=["runs"])
    def start_run(id: UUID, body: schemas.RunCreate, request: Request, response: Response, session: DB):
        def action():
            project = owned(session, Project, id)
            payload = body.model_dump(mode="json", exclude={"action"}, exclude_none=True)
            if body.analysis_id:
                analysis = owned(session, AnalysisResult, body.analysis_id)
                if analysis.project_id != project.id:
                    raise AppError(404, "ANALYSIS_NOT_FOUND", "分析不属于此项目")
            run = create_run(session, body.action, project, payload)
            if not run.dataset_version_ids:
                raise AppError(409, "DATASET_REQUIRED", "请先绑定就绪数据")
            return task_result(run)
        return mutate(session, request, response, body.model_dump(mode="json"), action, 202)

    @app.get("/api/runs/{id}", response_model=schemas.RunResponse, tags=["runs"])
    def run_status(id: UUID, session: DB, view: Literal["full", "progress"] = "full"):
        return task_service.get_run(session, id, view=view)

    @app.get("/api/runs/{id}/events", tags=["runs"], response_class=StreamingResponse,
             responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
    def run_events(id: UUID, session: DB, after: int = Query(0, ge=0), last_event_id: str | None = Header(None)):
        run = owned(session, ResearchRun, id)
        if last_event_id:
            try:
                value = int(last_event_id)
                if value < 0:
                    raise ValueError()
                after = max(after, value)
            except ValueError:
                raise AppError(422, "INVALID_EVENT_CURSOR", "Last-Event-ID 必须为非负序号")
        run_id = run.id
        session.commit()
        async def stream():
            nonlocal after
            def batch():
                with db.session_scope() as inner:
                    events = inner.scalars(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.seq > after)
                                           .order_by(RunEvent.seq).limit(200)).all()
                    state = inner.scalar(select(ResearchRun.status).where(ResearchRun.id == run_id))
                    return [public_value(record(event)) for event in events], state
            delay = 0.25
            last_heartbeat = -float("inf")
            loop = asyncio.get_running_loop()
            while True:
                events, state = await asyncio.to_thread(batch)
                for event in events:
                    after = event["seq"]
                    yield f"id: {after}\nevent: {event['event_type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                if state in TERMINAL | {"waiting_input"} and len(events) < 200:
                    break
                if events:
                    delay = 0.25
                else:
                    delay = min(delay * 2, 1.5)
                if not events and loop.time() - last_heartbeat >= 15:
                    yield ": heartbeat\n\n"
                    last_heartbeat = loop.time()
                await asyncio.sleep(delay)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/runs/{id}/inputs", response_model=schemas.TaskResponse, status_code=202, tags=["runs"])
    def submit_input(id: UUID, body: schemas.RunInput, request: Request, response: Response, session: DB):
        def action():
            initial = owned(session, ResearchRun, id)
            project = owned(session, Project, initial.project_id, lock=True) if initial.project_id else None
            proposal_id = initial.payload.get("research_proposal", {}).get("existing_research_id")
            candidate_id = (initial.payload.get("research_id") if initial.payload.get("research_decision")
                            else proposal_id or initial.payload.get("research_id"))
            candidate = research_for(session, project, candidate_id) if project and candidate_id else None
            research = candidate if initial.payload.get("research_id") else None
            run = owned(session, ResearchRun, id, lock=True)
            if run.status != "waiting_input" or not run.input_request or run.input_request["id"] != str(body.input_request_id):
                raise AppError(409, "INPUT_REQUEST_CONFLICT", "此确认请求已经失效")
            kind = run.input_request["kind"]
            forwarded = {}
            submitted_scope = body.values.get("scope")
            if "scope" in body.values and not isinstance(submitted_scope, dict):
                raise AppError(422, "INVALID_SCOPE", "研究范围需要使用表格字段值")
            if kind == "execution_confirmation":
                from app.conversation_execution import execution_context, execution_request, scope_editable_for_run
                if body.values.get("confirmed") is not True:
                    raise AppError(422, "CONFIRMATION_REQUIRED", "请明确确认本轮操作")
                if run.input_request.get("context") != execution_context(session, run):
                    run.input_request = execution_request(session, run, run.input_request["actions"], changed=True)
                    if submitted_scope is not None:
                        run.input_request = {**run.input_request, "scope": {**run.input_request.get("scope", {}), **submitted_scope}}
                    emit_event(session, run.id, "input.required", run.input_request)
                    return task_result(run)
                from app.conversation_execution import accept_execution
                forwarded = accept_execution(session, run, project, body.values, body.expected_scope_version_id)
            elif kind == "import_conflicts":
                from app.merge_service import resolve_conflicts
                version = owned(session, DatasetVersion, run.payload["dataset_version_id"])
                resolve_conflicts(session, version.id, body.values.get("choices", []))
            elif kind == "dataset_selection":
                select_run_dataset(session, run, project, research, body.values)
            elif kind in {"scope_confirmation", "plan_confirmation"}:
                if body.values.get("confirmed") is not True:
                    raise AppError(422, "CONFIRMATION_REQUIRED", "需要明确确认研究范围")
                current_scope = research.scope_version_id if research else project.scope_version_id
                if current_scope != run.scope_version_id and body.values.get("confirm_scope_change") is not True:
                    raise AppError(409, "SCOPE_VERSION_CONFLICT", "项目范围已变化，请核对最新范围后明确重新确认",
                                   {"scope_version_id": current_scope})
                proposed = run.input_request.get("changes", {}) if kind == "plan_confirmation" else run.input_request.get("scope", {})
                changes = {**proposed, **(submitted_scope or {})}
                if run.input_request.get("initial_scope"):
                    confirmed_content = {**session.get(ScopeVersion, current_scope).content, **changes}
                    if any(not isinstance(confirmed_content.get(field), str) or not confirmed_content[field].strip() for field in ("industry", "goal")):
                        raise AppError(422, "SCOPE_GOAL_REQUIRED", "请填写研究领域和研究目标后确认")
                    if run.input_request.get("require_dataset") or body.values.get("dataset_version_id"):
                        select_run_dataset(session, run, project, research, body.values)
                    run.payload = {**run.payload, "plan_confirmed": True}
                scope = update_scope(session, project, body.expected_scope_version_id, changes, True, research)
                run.scope_version_id = scope.id
                if kind == "scope_confirmation":
                    run.payload = {**run.payload, "plan_confirmed": True}
                if kind == "plan_confirmation":
                    run.payload = {**run.payload, "plan_confirmed": True,
                                   "plan": {**run.payload.get("plan", {}), "scope_changes": changes}}
                run.payload = {key: value for key, value in run.payload.items()
                               if key not in {"analysis_id", "execution_authorization"}}
            elif kind == "report_target":
                if body.values.get("confirmed") is not True:
                    raise AppError(422, "CONFIRMATION_REQUIRED", "请明确确认修改目标与报告采用版本")
                version = owned(session, ReportVersion, body.values.get("base_version_id"))
                report = owned(session, Report, version.report_id, lock=True)
                if report.project_id != project.id:
                    raise AppError(404, "REPORT_NOT_FOUND", "报告不属于此项目")
                target_research = session.get(ResearchVersion, version.research_id) if version.research_id else None
                if research and (not target_research or target_research.id != research.id):
                    raise AppError(409, "RESEARCH_TARGET_CHANGED", "请在该报告所属研究的主对话中修改")
                target_head = target_research.current_revision_id if target_research else report.current_version_id
                if target_head != body.values.get("expected_current_version_id") or target_head != version.id:
                    raise AppError(409, "REPORT_VERSION_CONFLICT", "采用版本已经变化，请重新选择")
                targets = body.values.get("block_ids", [])
                has_operations = bool(run.payload.get("plan", {}).get("operations"))
                if not isinstance(targets, list) or (not targets and not has_operations) or any(
                    target not in {block["id"] for block in version.content["blocks"]} for target in targets):
                    raise AppError(422, "BLOCK_TARGET_REQUIRED", "请选择此版本内需要修改的正文块")
                run.scope_version_id, run.dataset_version_ids = version.scope_version_id, list(version.dataset_version_ids)
                run.payload = {**run.payload, "target_version_id": version.id, "target_current_id": version.id,
                               "target_block_ids": targets}
            elif kind == "semantic_analysis_confirmation":
                if body.values.get("confirmed") is not True or body.values.get("semantic_mode", "off") not in {"off", "full"}:
                    raise AppError(422, "CONFIRMATION_REQUIRED", "请选择快速分析或全量语义分类")
                basis = {"scope_version_id": run.scope_version_id, "dataset_version_ids": run.dataset_version_ids}
                run.payload = {**run.payload, "semantic_decision": {"basis": basis, "mode": body.values.get("semantic_mode", "off")}}
            elif kind == "chart_data_confirmation":
                if body.values.get("confirmed") is not True:
                    raise AppError(422, "CONFIRMATION_REQUIRED", "需要明确确认图表筛选")
                run.payload = {**run.payload, "chart_data_confirmed": True}
            else:
                raise AppError(422, "UNKNOWN_INPUT_KIND", "不支持此确认类型")
            run.input_request, run.status, run.dispatch_pending = None, "queued", True
            emit_event(session, run.id, "step.updated", {"step": kind, "status": "succeeded"})
            return task_result(run, scope_version_id=run.scope_version_id, **forwarded)
        return mutate(session, request, response, body.model_dump(mode="json"), action, 202)

    @app.post("/api/runs/{id}/cancel", response_model=schemas.TaskResponse, tags=["runs"])
    def cancel_run(id: UUID, request: Request, response: Response, session: DB):
        return mutate(session, request, response, {}, lambda: task_service.cancel_run(session, id))

    @app.post("/api/runs/{id}/retry", response_model=schemas.TaskResponse, status_code=202, tags=["runs"])
    def retry_run(id: UUID, request: Request, response: Response, session: DB):
        return mutate(session, request, response, {}, lambda: task_service.retry_run(session, id), 202)

    @app.get("/api/projects/{id}/analysis", response_model=schemas.AnalysisResponse, tags=["analysis"])
    def analysis_view(id: UUID, session: DB, run_id: UUID | None = None, view: str = "overview", analysis_id: UUID | None = None,
                      research_id: UUID | None = None, include_memberships: bool = True):
        project = owned(session, Project, id)
        research = research_for(session, project, research_id)
        analysis_id = str(analysis_id) if analysis_id else research.analysis_id if research else project.current_analysis_id
        if run_id:
            run = owned(session, ResearchRun, run_id,
                        columns=(ResearchRun.id, ResearchRun.owner_id, ResearchRun.project_id, ResearchRun.status))
            if run.project_id != project.id:
                raise AppError(404, "RUN_NOT_FOUND", "任务不属于当前项目")
            analysis_id = session.scalar(select(ResearchRun.result["analysis_id"].astext).where(ResearchRun.id == run.id))
            if not analysis_id:
                return {"status": "not_generated", "run_status": run.status, "analysis_id": None, "data": None}
        if not analysis_id:
            return {"status": "not_generated", "analysis_id": None, "data": None}
        analysis = owned(session, AnalysisResult, analysis_id, columns=ANALYSIS_CONTEXT_COLUMNS)
        if analysis.project_id != project.id:
            raise AppError(404, "ANALYSIS_NOT_FOUND", "分析不属于当前项目")
        view_data = AnalysisResult.views[view]
        if view == "technology" and not include_memberships:
            # Historical analysis snapshots may still embed the full array. The
            # compact frontend path must not transfer that JSON before omitting it.
            view_data = view_data.delete_path(["data", "memberships"])
        selected, summary = session.execute(select(view_data, AnalysisResult.summary)
                                            .where(AnalysisResult.id == analysis.id)).one()
        if selected is None:
            keys = list(session.scalars(select(func.jsonb_object_keys(AnalysisResult.views)).where(AnalysisResult.id == analysis.id)))
            raise AppError(422, "UNKNOWN_ANALYSIS_VIEW", "不支持的分析视角", keys)
        if view in {"landscape", "technology", "geography"} and selected.get("chart_ids"):
            kinds = session.execute(select(Chart.kind, Chart.id).where(
                Chart.analysis_id == analysis.id, Chart.id.in_(selected["chart_ids"])))
            selected = {**selected, "charts_by_kind": dict(kinds.all())}
        if view in {"roadmap", "opportunities", "overview"} and selected.get("data") and any(
                selected["data"].get(key) for key in ("items", "directions", "opportunities")):
            from app.patent_bibliography import enrich_directions
            selected = enrich_directions(session, selected, analysis.patent_ids)
        normalized_ids = None
        if view == "technology":
            from app.analysis_read import materialize_semantic_view, normalized_membership_ids, validate_normalized_memberships
            normalized_ids = normalized_membership_ids(selected)
            if normalized_ids is not None:
                validate_normalized_memberships(session, analysis.id, normalized_ids)
            else:
                if not include_memberships:
                    selected = materialize_semantic_view(session, analysis.id, selected, analysis.dataset_version_ids,
                                                         include_memberships=False)
                if reviews := (selected.get("data") or {}).get("review_records"):
                    numbers = dict(session.execute(select(PatentApplication.id, PatentApplication.application_number)
                        .where(PatentApplication.dataset_version_id.in_(analysis.dataset_version_ids),
                               PatentApplication.id.in_([r["application_id"] for r in reviews]))).all())
                    for review in reviews:
                        review["application_number"] = numbers.get(review["application_id"])
        stale = analysis.scope_version_id != (research.scope_version_id if research else project.scope_version_id) or analysis.dataset_version_ids != (research.dataset_version_ids if research else [project.dataset_version_id])
        payload = {"status": "stale" if stale else selected.get("status", "ready"), "analysis_id": analysis.id,
                   "run_id": analysis.run_id, "scope_version_id": analysis.scope_version_id,
                   "dataset_version_ids": analysis.dataset_version_ids, "data": selected,
                   "summary": summary, "snapshot_status": "stale" if stale else "current"}
        if normalized_ids is not None:
            from app.analysis_read import stream_normalized_analysis
            return StreamingResponse(stream_normalized_analysis(payload, normalized_ids, include_memberships),
                                     media_type="application/json")
        return payload

    @app.get("/api/charts/{id}", response_model=schemas.ChartResponse, tags=["analysis"])
    def chart_detail(id: UUID, session: DB, version_id: UUID | None = None):
        from app.chart_service import snapshot
        chart = owned(session, Chart, id, columns=CHART_CONTEXT_COLUMNS)
        return {"project_id": chart.project_id, **snapshot(session, chart, str(version_id) if version_id else None,
                                                           copy_content=False)}

    @app.get("/api/evidence/{id}", response_model=schemas.EvidenceResponse, tags=["analysis"])
    def evidence_detail(id: UUID, session: DB):
        return record(owned(session, Evidence, id))

    @app.get("/api/reports/{id}/research-versions", tags=["reports"])
    def research_versions(id: UUID, session: DB, limit: int = Query(50, ge=1, le=200), cursor: str | None = None):
        report = owned(session, Report, id)
        rows = session.scalars(select(ResearchVersion).where(ResearchVersion.report_id == report.id,
                                      ResearchVersion.status == "published")).all()
        page = paginate(rows, limit, cursor, True)
        page["items"] = [research_record(session, session.get(ResearchVersion, item["id"])) for item in page["items"]]
        return {**page, "current_research_id": report.current_research_id, "current_version_id": report.current_version_id}

    @app.post("/api/reports/{id}/research-versions", status_code=201, tags=["reports"])
    def new_research(id: UUID, body: schemas.ResearchCreate, request: Request, response: Response, session: DB):
        def action():
            from app.research_service import create_draft
            report = owned(session, Report, id, lock=True)
            research = create_draft(session, report, str(body.base_revision_id))
            return {**research_record(session, research), "research_id": research.id, "conversation_id": research.main_conversation_id}
        return mutate(session, request, response, body.model_dump(mode="json"), action, 201)

    @app.get("/api/research-versions/{id}", tags=["reports"])
    def research_detail(id: UUID, session: DB):
        return research_record(session, owned(session, ResearchVersion, id))

    @app.post("/api/research-versions/{id}/conversation", tags=["reports"])
    def research_conversation(id: UUID, request: Request, response: Response, session: DB):
        def action():
            from app.research_service import ensure_conversation
            research = owned(session, ResearchVersion, id, lock=True)
            conversation = ensure_conversation(session, research)
            return {"research_id": research.id, "conversation_id": conversation.id}
        return mutate(session, request, response, {}, action)

    @app.put("/api/research-versions/{id}/adopt", tags=["reports"])
    def adopt_research(id: UUID, body: schemas.ResearchAdopt, request: Request, response: Response, session: DB):
        def action():
            from app.research_service import adopt
            research = owned(session, ResearchVersion, id)
            report = owned(session, Report, research.report_id)
            owned(session, Project, report.project_id, lock=True)
            report = owned(session, Report, research.report_id, lock=True)
            research = owned(session, ResearchVersion, id, lock=True)
            adopt(session, research, str(body.expected_current_version_id))
            return {"research_id": research.id, "current_version_id": research.current_revision_id}
        return mutate(session, request, response, body.model_dump(mode="json"), action)

    @app.post("/api/research-versions/{id}/restore", response_model=schemas.TaskResponse, status_code=202, tags=["reports"])
    def restore_research(id: UUID, body: schemas.ResearchRestore, request: Request, response: Response, session: DB):
        def action():
            research = owned(session, ResearchVersion, id)
            report = owned(session, Report, research.report_id)
            version = owned(session, ReportVersion, body.revision_id)
            if version.research_id != research.id:
                raise AppError(404, "REPORT_VERSION_NOT_FOUND", "修改记录不属于此研究版本")
            if research.current_revision_id != str(body.expected_current_version_id) or report.current_version_id != str(body.expected_adopted_version_id):
                raise AppError(409, "REPORT_VERSION_CONFLICT", "当前报告已变化，请重新核对后恢复")
            run = create_run(session, "restore_report", owned(session, Project, report.project_id), {
                "research_id": research.id, "restore_revision_id": version.id,
                "expected_current_version_id": str(body.expected_current_version_id),
                "expected_adopted_version_id": str(body.expected_adopted_version_id)})
            return task_result(run)
        return mutate(session, request, response, body.model_dump(mode="json"), action, 202)

    @app.get("/api/reports/{id}/versions", response_model=schemas.ReportVersionPage | schemas.ReportVersionSummaryPage,
             tags=["reports"])
    def report_versions(id: UUID, session: DB, limit: int = Query(50, ge=1, le=200), cursor: str | None = None,
                        summary: bool = False, research_id: UUID | None = None):
        report = owned(session, Report, id)
        columns = (ReportVersion.id, ReportVersion.number, ReportVersion.parent_id,
                   ReportVersion.created_at, ReportVersion.summary, ReportVersion.research_id,
                   ReportVersion.change_kind, ReportVersion.change_count, ReportVersion.change_summary,
                   ReportVersion.conversation_id, ReportVersion.source_message_id, ReportVersion.restored_from_id) if summary else tuple(
                       column for column in ReportVersion.__table__.columns if column.key != "content")
        query = select(*columns).where(ReportVersion.report_id == report.id)
        if research_id:
            research = owned(session, ResearchVersion, research_id)
            if research.report_id != report.id:
                raise AppError(404, "RESEARCH_NOT_FOUND", "研究版本不属于此报告")
            query = query.where(ReportVersion.research_id == research.id)
        if cursor:
            try:
                point = json.loads(base64.urlsafe_b64decode(cursor.encode()))
                created_at = datetime.fromisoformat(point["created_at"])
                identifier = str(UUID(point["id"]))
                if created_at.utcoffset() is None:
                    raise ValueError("Cursor timestamp requires a timezone")
            except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError) as exc:
                raise AppError(422, "INVALID_CURSOR", "分页游标无效") from exc
            query = query.where(tuple_(ReportVersion.created_at, ReportVersion.id) < (created_at, identifier))
        rows = session.execute(query.order_by(ReportVersion.created_at.desc(), ReportVersion.id.desc())
                               .limit(limit + 1)).mappings().all()
        items = [revision_metadata(session, row) for row in rows[:limit]]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            next_cursor = base64.urlsafe_b64encode(json.dumps({
                "created_at": last["created_at"].isoformat(), "id": last["id"]}).encode()).decode()
        for item in items:
            item["is_current"] = item["id"] == report.current_version_id
        count_query = select(func.count()).select_from(ReportVersion).where(ReportVersion.report_id == report.id)
        if research_id:
            count_query = count_query.where(ReportVersion.research_id == str(research_id))
        total = session.scalar(count_query)
        page = {"next_cursor": next_cursor, "total": total, "returned_count": len(items),
                "current_version_id": report.current_version_id}
        if summary:
            return {"items": items, **page}
        return StreamingResponse(_full_versions(report.project_id, items, page), media_type="application/json")

    @app.get("/api/reports/{id}/versions/{version}", response_model=schemas.ReportVersionResponse, tags=["reports"])
    def report_version(id: UUID, version: UUID, session: DB, view: Literal["full", "display"] = "full"):
        report = owned(session, Report, id)
        if view == "display":
            metadata = [column for column in ReportVersion.__table__.columns if column.key != "content"]
            fields = ("title", "layout", "blocks", "schema_version", "document", "assets", "source_references")
            row = session.execute(select(*metadata, *(ReportVersion.content[key].label(f"display_{key}") for key in fields))
                                  .join(Report, ReportVersion.report_id == Report.id)
                                  .join(Project, Report.project_id == Project.id)
                                  .where(ReportVersion.id == str(version), Project.owner_id == get_settings().dev_owner_id)
                                  ).mappings().first()
            if not row:
                raise AppError(404, "NOT_FOUND", "记录不存在")
            if row["report_id"] != report.id:
                raise AppError(404, "REPORT_VERSION_NOT_FOUND", "报告版本不属于此报告")
            result = dict(row)
            result["content"] = {key: result.pop(f"display_{key}") for key in fields}
            result["selection_id"] = session.scalar(select(ResearchRun.payload["explore_set_id"].astext)
                .where(ResearchRun.id == result["run_id"], ResearchRun.project_id == report.project_id))
            if not result["content"].get("document"):
                from patentcompass_core.report_document import from_legacy
                document, assets = from_legacy(result["content"])
                result["content"].update(document=document, assets=assets, schema_version=1)
            from patentcompass_core.report_document import comparison_blocks
            result["content"]["comparison_blocks"] = comparison_blocks(result["content"])
            return revision_metadata(session, result)
        row = owned(session, ReportVersion, version)
        if row.report_id != report.id:
            raise AppError(404, "REPORT_VERSION_NOT_FOUND", "报告版本不属于此报告")
        from app.chart_service import expand_report_content
        content = expand_report_content(session, report.project_id, row.content)
        return revision_metadata(session, {**record(row, exclude=("content",)), "content": content, "selection_id": session.scalar(
            select(ResearchRun.payload["explore_set_id"].astext).where(
                ResearchRun.id == row.run_id, ResearchRun.project_id == report.project_id))})

    @app.post("/api/reports/{id}/revisions", response_model=schemas.TaskResponse, status_code=202, tags=["reports"])
    def report_revision(id: UUID, body: schemas.ReportRevision, request: Request, response: Response, session: DB):
        def action():
            report = owned(session, Report, id)
            project = owned(session, Project, report.project_id)
            base = owned(session, ReportVersion, body.base_version_id)
            if base.report_id != report.id:
                raise AppError(404, "REPORT_VERSION_NOT_FOUND", "基础版本不属于当前报告")
            from app.research_service import ensure_for_report, ensure_conversation
            ensure_for_report(session, report)
            research = session.get(ResearchVersion, base.research_id)
            if body.research_id and str(body.research_id) != research.id:
                raise AppError(404, "RESEARCH_NOT_FOUND", "基础记录不属于此研究版本")
            if research.current_revision_id != str(body.expected_current_version_id) or research.current_revision_id != base.id:
                raise AppError(409, "REPORT_VERSION_CONFLICT", "请使用本研究的最新内容，历史内容可通过恢复操作采用")
            payload = {**body.model_dump(mode="json", exclude_none=True), "report_id": report.id, "research_id": research.id}
            run = create_run(session, "revise_report", project, payload)
            if body.conversation_id:
                conversation = owned(session, Conversation, body.conversation_id)
                if conversation.project_id != project.id:
                    raise AppError(404, "CONVERSATION_NOT_FOUND", "对话不属于此项目")
                conversation = ensure_conversation(session, research)
                conversation = owned(session, Conversation, conversation.id, lock=True)
                conversation_versions.check_send(session, conversation, None)
                run.conversation_id = conversation.id
                labels = {"set_title": "修改标题", "replace_text": "修改文字", "insert_block": "添加内容",
                          "remove_block": "移除内容", "move_block": "调整顺序", "append_roadmap": "追加布局与路线图",
                          "insert_chart": "插入图表", "update_chart": "更新图表", "set_layout": "调整页面排版",
                          "set_chart_layout": "调整图表排版"}
                origin = Message(conversation_id=conversation.id, run_id=run.id, role="user",
                    content=body.instruction or ("修改报告正文" if not body.operations else "更新报告：" + "、".join(labels[op.op] for op in body.operations)),
                    reference={"report_version_id": base.id, "block_id": body.block_id},
                    cards=[{"type": "task", "run_id": run.id, "kind": "revise_report"}])
                session.add(origin)
                session.flush()
                run.payload = {**run.payload, "source_message_id": origin.id}
            run.scope_version_id, run.dataset_version_ids = base.scope_version_id, list(base.dataset_version_ids)
            return task_result(run)
        return mutate(session, request, response, body.model_dump(mode="json"), action, 202)

    @app.put("/api/reports/{id}/current-version", response_model=schemas.AdoptedVersionResponse, tags=["reports"])
    def adopt_version(id: UUID, body: schemas.CurrentVersionUpdate, request: Request, response: Response, session: DB):
        def action():
            report = owned(session, Report, id)
            owned(session, Project, report.project_id, lock=True)
            report = owned(session, Report, id, lock=True)
            if report.current_version_id != str(body.expected_current_version_id):
                raise AppError(409, "REPORT_VERSION_CONFLICT", "当前采用版本已更新")
            version = owned(session, ReportVersion, body.version_id)
            if version.report_id != report.id:
                raise AppError(404, "REPORT_VERSION_NOT_FOUND", "版本不属于此报告")
            from app.research_service import ensure_for_report, adopt
            ensure_for_report(session, report)
            research = owned(session, ResearchVersion, version.research_id, lock=True)
            if research.current_revision_id != version.id:
                raise AppError(409, "RESTORE_REQUIRED", "请通过恢复历史内容操作采用此记录")
            adopt(session, research, str(body.expected_current_version_id))
            return {"report_id": report.id, "current_version_id": version.id}
        return mutate(session, request, response, body.model_dump(mode="json"), action)

    @app.post("/api/reports/{id}/exports", response_model=schemas.TaskResponse, status_code=202, tags=["reports"])
    def export_report(id: UUID, body: schemas.ReportExport, request: Request, response: Response, session: DB):
        def action():
            report = owned(session, Report, id)
            version = owned(session, ReportVersion, body.report_version_id)
            if version.report_id != report.id:
                raise AppError(404, "REPORT_VERSION_NOT_FOUND", "版本不属于当前报告")
            run = create_run(session, "export", owned(session, Project, report.project_id),
                             {**body.model_dump(mode="json"), "report_id": report.id})
            run.scope_version_id, run.dataset_version_ids = version.scope_version_id, list(version.dataset_version_ids)
            return task_result(run)
        return mutate(session, request, response, body.model_dump(mode="json"), action, 202)

    @app.get("/api/files/{id}", tags=["files"], response_class=FileResponse)
    def download_file(id: UUID, session: DB):
        file = owned(session, StoredFile, id)
        path = resolve_file(file.key)
        if not path.is_file():
            raise AppError(404, "FILE_NOT_FOUND", "文件未生成或已不可用")
        return FileResponse(path, media_type=file.media_type, filename=file.original_name)

    from app.extension_api import register
    register(app)
    from app.capability_api import register as register_capabilities
    register_capabilities(app)
    from app.management import register as register_management
    register_management(app)
    return app


app = create_app()
