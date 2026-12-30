"""Resumable model/skill/tool loop for the application's actual conversation entry."""

from copy import deepcopy
import hashlib
import json

from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy import func, select

from app import model_provider, tool_service
from app.chat_streaming import stream_response
from app.config import get_settings
from app.conversation_execution import require_execution, retrieval_details
from app.db import session_scope
from app.errors import AppError
from app.models import (AnalysisResult, Chart, Evidence, Message, PatentApplication,
                        Project, Report, ReportVersion, ResearchRun, ScopeVersion)
from app.resource_service import owned, public_value
from app.scope_proposals import ensure_scope
from app.study_evidence import exploration_filters, is_exploration
from patentcompass_agent import files, list_skills, read_system_prompt


_HIDDEN = {"classify_patents", "build_embeddings", "build_report", "revise_report_content",
           "create_agent_project", "create_agent_research", "update_agent_scope", "bind_agent_dataset",
           "adopt_agent_research", "list_projects", "parse_patent_workbook", "parse_document", "render_chart", "export_docx",
           "get_semantic_batch", "submit_semantic_batch", "get_semantic_taxonomy", "submit_semantic_taxonomy", "finish_semantic_analysis"}
_ARTIFACTS = {"analysis_id", "report_id", "report_version_id", "research_id", "chart_id", "chart_version_id", "file_id", "download_url"}
_REQUIRED_ARTIFACT = {"analyze": "analysis_id", "generate_report": "report_version_id", "revise_report": "report_version_id",
                      "revise_chart": "chart_version_id", "export": "file_id", "restore_report": "report_version_id"}
_PROGRESS = _ARTIFACTS | {"run_id", "status", "batch_index", "batch_count", "batch_status", "next_batch_index", "processed_count", "total_count", "completed_count", "next_section_id", "completed_batches", "semantic_progress", "dimension", "theme_count", "review"}
AGENT_TURN_BATCH = 200


def _save(ctx, state):
    with session_scope() as session:
        run = ctx.guard(session)
        run.payload = {**run.payload, "agent_runtime": deepcopy(state)}
        ctx.payload = dict(run.payload)


def _open_report_draft(session, ctx, request=None):
    from app.report_draft_service import progress
    candidates = session.scalars(select(ResearchRun).where(ResearchRun.project_id == ctx.project_id,
        ResearchRun.kind == "agent_report", ResearchRun.status == "waiting_input",
        ResearchRun.cancellation_requested.is_(False), ResearchRun.payload["parent_run_id"].astext == ctx.run_id)
        .order_by(ResearchRun.created_at)).all()
    choices = []
    for draft in candidates:
        if request and (draft.scope_version_id != ctx.scope_version_id or draft.dataset_version_ids != ctx.dataset_version_ids
                or any(draft.payload.get(key) != request.get(key) for key in
                       ("research_id", "analysis_id", "expected_revision", "expected_current_version_id", "expected_adopted_version_id"))):
            continue
        choices.append((draft, progress(session, draft)))
    return max(choices, key=lambda item: item[1]["completed_count"], default=(None, None))


def _context(ctx):
    with session_scope() as session:
        run = ctx.guard(session)
        project = session.get(Project, ctx.project_id)
        scope = session.get(ScopeVersion, ctx.scope_version_id) if ctx.scope_version_id else None
        message = session.get(Message, ctx.payload["message_id"])
        from app.conversation_versions import history_before
        recent = [message, *session.scalars(history_before(message)
                  .order_by(Message.created_at.desc(), Message.id.desc()).limit(11))]
        from app.materials_service import read_materials
        materials = read_materials(session, message.attachments, ctx.project_id)
        serialized = json.dumps(materials, ensure_ascii=False)
        if len(serialized) > 60000:
            materials = {"preview": serialized[:60000], "truncated": True,
                         "sources": [{"material_id": item["material_id"], "name": item["name"]} for item in materials]}
        from app.agent_service import context_assets
        target_id = run.payload.get("reference_version_id")
        action = (run.payload.get("plan") or run.payload.get("agent_runtime", {}).get("route", {})).get("action")
        if not target_id and action in {"revise_report", "restore_report", "export"}:
            target_id = run.payload.get("plan_report_version_id")
        if not target_id and action in {"revise_report", "restore_report", "export"} and not is_exploration(ctx):
            report = session.scalar(select(Report).where(Report.project_id == project.id))
            target_id = report.current_version_id if report else None
        if run.payload.get("analysis_id") and not target_id and not is_exploration(ctx):
            from app.scope_members import require_analysis_scope
            require_analysis_scope(session, project.id, run.scope_version_id, run.dataset_version_ids,
                                   session.get(AnalysisResult, run.payload["analysis_id"]))
        assets = context_assets(session, project.id, {"analysis_id": run.payload.get("analysis_id")}, target_id)
        drafting = (run.payload.get("plan", {}).get("action") == "generate_report"
                    and not run.payload.get("agent_runtime", {}).get("artifacts", {}).get("report_version_id"))
        _, draft_progress = _open_report_draft(session, ctx) if drafting else (None, None)
        recent_patents, directions, strategy_context = [], [], {}
        if (run.payload.get("plan") or {}).get("analysis_mode") == "strategy":
            from app.agent_service import _context as business_context
            from app.study_evidence import APPLICATION_NUMBER
            _, _, current = business_context(session, ctx.project_id, run.payload.get("research_id"))
            strategy_context = {"expected_revision": current["revision"]}
            analysis = session.get(AnalysisResult, run.payload["analysis_id"]) if run.payload.get("analysis_id") else None
            if (analysis and analysis.project_id == project.id and analysis.scope_version_id == run.scope_version_id
                    and analysis.dataset_version_ids == run.dataset_version_ids):
                for item in (analysis.views.get("roadmap", {}).get("data") or {}).get("items", [])[:6]:
                    if item.get("basis") != "mock":
                        directions.append({"title": item["title"], "support_count": item.get("support_count"),
                            "support_ids": item.get("supporting_application_ids", [])[:3],
                            "comparison_ids": [v["application_id"] for v in
                                               item.get("counterexample_search", {}).get("results", [])[:2]]})
            previous = session.execute(select(ResearchRun.dataset_version_ids, ResearchRun.payload["agent_runtime"]["citations"]).where(
                ResearchRun.id.in_([row.run_id for row in recent if row.role == "user" and row.id != message.id]),
                ResearchRun.conversation_id == ctx.conversation_id,
                ResearchRun.scope_version_id == run.scope_version_id,
                ResearchRun.payload["explore_set_id"].astext.is_(None),
                ResearchRun.payload["agent_runtime"]["route"]["search_scope"].astext.is_(None)).order_by(ResearchRun.created_at.desc()))
            for dataset_ids, citations in previous:
                if dataset_ids != run.dataset_version_ids:
                    continue
                recent_patents = [{key: row[key][:2000] if key == "abstract" else row[key]
                    for key in ("id", "dataset_version_id", "application_number", "title", "abstract") if key in row}
                    for row in citations or []
                    if row.get("dataset_version_id") in run.dataset_version_ids and row.get("id")][:20]
                if recent_patents:
                    break
            if analysis and analysis.id == current.get("analysis_id") and analysis.project_id == project.id:
                from app.strategy_service import strategy_quotes
                ids = {key for d in directions for key in d["support_ids"] + d["comparison_ids"]}
                numbers = {n.upper() for n in APPLICATION_NUMBER.findall(message.content)}
                ids.update(row["id"] for row in recent_patents)
                ids.update(session.scalars(select(PatentApplication.id).where(
                    PatentApplication.id.in_(analysis.patent_ids), PatentApplication.application_number.in_(numbers))))
                selected = [{"id": p.id, "dataset_version_id": p.dataset_version_id,
                             "application_number": p.application_number, "applicants": p.applicants,
                             "title": p.title, "quotes": dict(list(strategy_quotes(p).items())[:12])} for p in session.scalars(
                    select(PatentApplication).where(PatentApplication.id.in_(ids.intersection(analysis.patent_ids))))]
                recent_patents = sorted(selected, key=lambda p: p["application_number"] not in numbers)[:20]
        return {**assets, **strategy_context, **({"current_directions": directions} if directions else {}), "run_id": ctx.run_id, "project_id": ctx.project_id, "project_name": project.name,
            "host_model": get_settings().llm_model,
            "research_id": run.payload.get("research_id"), "scope_version_id": run.scope_version_id,
            "dataset_version_ids": list(run.dataset_version_ids), "scope": scope.content if scope else {},
            "analysis_id": run.payload.get("analysis_id"), "report_version_id": run.payload.get("reference_version_id"),
            "plan": run.payload.get("plan"), "report_draft": draft_progress,
            "request_action": run.kind, "semantic_mode": run.payload.get("semantic_mode"),
            "reference": message.reference, "materials": materials,
            "selected_patent_evidence": message.patent_references[:30],
            **({"search_scope": "selection", "fixed_selection": {"id": run.payload["explore_set_id"], "count": len(message.patent_references),
                "preview_count": min(len(message.patent_references), 30),
                "note": "本轮工具按该集合精确检索，范围可超出原研究。预览不等于已核验全部申请。正式研究和报告口径不变。"}}
               if run.payload.get("explore_set_id") else {}),
            **({"search_scope": "dataset", "search_note": "本轮在绑定数据版本中自由检索，正式研究和报告口径不变。"}
                if is_exploration(ctx) and not run.payload.get("explore_set_id") else {}),
            "recent_patents": recent_patents,
            "messages": [{"role": row.role, "content": (row.content if row.id == message.id else row.content[:6000])
                          or ("请核查本条消息附带的专利证据。" if row.patent_references
                              else "已发送附件，正文见资料上下文。" if row.attachments else "")} for row in reversed(recent)]}


def definitions():
    from app.orchestration import Plan
    result = [spec.definition(name) for name, spec in tool_service.catalogue().items() if name not in _HIDDEN]
    for definition in result:
        if definition["function"]["name"] == "start_semantic_analysis":
            definition["function"]["description"] = "对确认范围执行全量语义分类：同一宿主模型短上下文并发抽取、引文校验、缓存和主题归并；工具返回已完成结果，无需主对话逐批处理。"
    result.append(tool_service.Tool(Plan,
        "Prepare the current request and preserve the original scope, research assignment and execution confirmation. Does not perform analysis or produce a report.",
        False, "runtime").definition("prepare_agent_action"))
    result.append(tool_service.Tool(tool_service.Input,
        "执行所需工具并确认产物完成后调用，转入独立的正式回答阶段；此阶段不要提前撰写正式答复。",
        True, "runtime").definition("finish_execution"))
    return result


def _prepare(ctx, arguments):
    from app.orchestration import Plan, prepare_execution, wait_for_input
    proposed = Plan.model_validate(arguments).model_dump(mode="json")
    if is_exploration(ctx) and (proposed["action"] != "chat" or proposed["scope_changes"]):
        raise AppError(409, "TEMPORARY_SELECTION", "本轮仅探索专利，请先明确纳入研究再保存成果")
    route = ctx.payload.get("agent_runtime", {}).get("route", {})
    if proposed["action"] == "analyze" and (proposed["analysis_mode"] == "strategy" or route.get("analysis_mode") == "strategy"):
        proposed.update(analysis_mode="strategy", semantic_mode="off", answer_context="working")
    route_action = ctx.payload.get("agent_runtime", {}).get("route", {}).get("action")
    if route_action and route_action != "chat" and proposed["action"] != route_action:
        raise AppError(409, "ACTION_NOT_AUTHORIZED", "本轮意图已确定，请按当前请求准备业务操作", {"action": route_action})
    requested = getattr(ctx, "kind", "auto")
    if requested in {"analyze", "generate_report"} and proposed["action"] != requested:
        raise AppError(409, "ACTION_NOT_AUTHORIZED", "请遵守原消息入口明确指定的业务操作")
    if (not ctx.payload.get("plan") and proposed["action"] == "revise_report" and not proposed["operations"]
            and not proposed["block_ids"] and not proposed["select_report_target"]):
        raise AppError(422, "REPORT_TARGET_REQUIRED", "请先明确修改操作；仅改标题使用 operations=[{op:set_title,text:目标标题}]。只有正文目标确实不明确时才设置 select_report_target=true。")
    if proposed["action"] in {"analyze", "generate_report"} and ctx.payload.get("semantic_preference", ctx.payload.get("semantic_mode")) == "auto":
        basis = {"scope_version_id": ctx.scope_version_id, "dataset_version_ids": list(ctx.dataset_version_ids)}
        decision = ctx.payload.get("semantic_decision", {})
        if decision.get("basis") == basis:
            proposed["semantic_mode"] = decision["mode"]
        elif proposed.get("semantic_mode") == "full" and not route.get("complete_study"):
            ensure_scope(ctx, changes=proposed["scope_changes"])
            from app.data_service import patent_search_statement
            with session_scope() as session:
                statement = patent_search_statement(session, session.get(Project, ctx.project_id), basis)
                total = session.scalar(select(func.count()).select_from(
                    statement.with_only_columns(PatentApplication.id).subquery()))
            wait_for_input(ctx, "semantic_analysis_confirmation", "选择分析深度", total_count=total,
                           model_requests=(total + 9) // 10 + 3,
                           concurrency=get_settings().semantic_extraction_concurrency)
        elif not route.get("complete_study"):
            proposed["semantic_mode"] = "off"
    plan = prepare_execution(ctx, proposed)
    if plan["action"] == "revise_chart" and plan["chart_mode"] == "data" and not ctx.payload.get("chart_data_confirmed"):
        wait_for_input(ctx, "chart_data_confirmation", "请确认图表局部筛选后重新计算", filters=plan["chart_filters"])
    context = _context(ctx)
    basis = {key: context[key] for key in ("scope_version_id", "dataset_version_ids", "scope", "analysis_id", "report_version_id")}
    if context.get("search_scope"):
        basis.update(search_scope=context["search_scope"])
    return {"plan": plan, "context": context,
        "answer_basis": basis}


def _required_skill(name, arguments):
    if name in {"start_report_draft", "submit_report_outline", "get_report_section", "submit_report_section", "finish_report_draft"}:
        return "patent-navigation-report"
    if name == "save_research_strategy":
        return "patent-research-strategy"
    if "semantic" in name:
        return "patent-semantic-analysis"
    if name == "start_agent_task":
        action = arguments.get("request", {}).get("action")
        if action in {"revise_report", "restore_report", "revise_chart"}:
            return "patent-result-revision"
        if action in {"generate_report", "export"}:
            return "patent-navigation-report"
    if name in {"search_patents", "search_materials", "search_web_sources", "read_web_source", "get_patent", "get_evidence"}:
        return "patent-evidence-qa"
    if name == "generate_report_image":
        return "patent-navigation-report"
    return None


def _scope_tool(ctx, state, name, arguments):
    """Bind shared contracts to this conversation's authorized fixed resources."""
    if name in _HIDDEN:
        raise AppError(422, "TOOL_NOT_AVAILABLE", "此对话不提供该工具")
    required = _required_skill(name, arguments)
    if required and required not in state["skills"]:
        raise AppError(422, "SKILL_REQUIRED", "请先加载对应技能", {"skill": required})
    if name not in {"load_agent_skill", "read_agent_reference", "list_agent_skills", "get_agent_context", "list_datasets"} and not ctx.payload.get("plan"):
        raise AppError(422, "AGENT_PREPARATION_REQUIRED", "请先准备本轮意图和业务上下文")
    request = arguments.get("request", arguments)
    if is_exploration(ctx) and name in {
            "save_research_strategy", "start_semantic_analysis", "start_report_draft", "start_agent_task"}:
        raise AppError(409, "TEMPORARY_SELECTION", "本轮仅引用集合，请先将集合固定为研究范围再保存成果")
    if is_exploration(ctx) and name in {"search_patents", "compute_statistics", "get_patent"}:
        pass
    elif name in {"search_patents", "compute_statistics", "start_semantic_analysis", "start_report_draft"} or (
            name == "start_agent_task" and request.get("action") in {"analyze", "generate_report"}):
        ensure_scope(ctx)
    elif name in {"get_patent", "get_evidence", "read_analysis"} and not ctx.payload.get("reference_version_id"):
        ensure_scope(ctx)
    if name == "generate_report_image" and ctx.payload["plan"]["action"] not in {"generate_report", "revise_report"}:
        raise AppError(409, "ACTION_NOT_AUTHORIZED", "只有明确的报告编写或修改请求可以生成报告插画")
    if request.get("project_id") and str(request["project_id"]) != ctx.project_id:
        raise AppError(404, "PROJECT_NOT_FOUND", "工具目标不属于此对话")
    if request.get("research_id") and str(request["research_id"]) != ctx.payload.get("research_id"):
        raise AppError(409, "RESEARCH_TARGET_CHANGED", "请先通过本轮确认选择研究归属")
    if name in {"get_agent_context", "start_semantic_analysis", "start_report_draft", "start_agent_task", "save_research_strategy"} and ctx.payload.get("research_id"):
        if request.get("research_id") != ctx.payload["research_id"]:
            raise AppError(409, "RESEARCH_TARGET_REQUIRED", "请传入本轮已绑定的研究标识")
    if name in {"get_run", "get_run_events", "cancel_run", "retry_run", "get_semantic_batch",
                "submit_semantic_batch", "get_semantic_taxonomy", "submit_semantic_taxonomy", "finish_semantic_analysis",
                "submit_report_outline", "get_report_section", "submit_report_section", "finish_report_draft"}:
        if str(request.get("run_id")) not in state["children"]:
            raise AppError(404, "RUN_NOT_FOUND", "任务不属于本轮执行")
    with session_scope() as session:
        ctx.guard(session)
        scope = session.get(ScopeVersion, ctx.scope_version_id)
        if name in {"start_semantic_analysis", "start_report_draft", "start_agent_task"} and request.get("action", "analyze") in {"analyze", "generate_report"}:
            from app.agent_service import _context as business_context
            _, _, current = business_context(session, ctx.project_id, ctx.payload.get("research_id"))
            if current["scope_version_id"] != ctx.scope_version_id or current["dataset_version_ids"] != ctx.dataset_version_ids:
                raise AppError(409, "AGENT_CONTEXT_CHANGED", "当前范围或数据已变化，请核对后重新确认")
        if name in {"search_patents", "compute_statistics"}:
            if request.get("records") is not None or sorted(request.get("dataset_version_ids") or []) != sorted(ctx.dataset_version_ids):
                raise AppError(409, "DATASET_SNAPSHOT_MISMATCH", "请采用本轮固定数据版本")
            supplied = request.get("scope", {})
            fixed = scope.content if scope else {}
            if any(fixed.get(key) != value for key, value in supplied.items()):
                raise AppError(409, "SCOPE_SNAPSHOT_FIXED", "检索不能替换固定研究范围")
            exploratory = exploration_filters(session, ctx)
            request["scope"] = dict(fixed) if exploratory is None else exploratory
            if pinned := request["scope"].pop("fixed_selection", None):
                from app.exploration import frozen
                if ctx.dataset_version_ids != [pinned["version"]]:
                    raise AppError(409, "SELECTION_CHANGED", "数据版本与研究集合不一致")
                request["scope"]["application_ids"] = frozen(session, ctx.project_id, pinned["id"])["ids"]
        if name == "read_analysis" and request.get("analysis_id") != ctx.payload.get("analysis_id"):
            raise AppError(409, "ANALYSIS_SNAPSHOT_MISMATCH", "请读取本轮固定分析")
        if name == "read_analysis" and not ctx.payload.get("reference_version_id") and not is_exploration(ctx):
            from app.scope_members import require_analysis_scope
            require_analysis_scope(session, ctx.project_id, ctx.scope_version_id, ctx.dataset_version_ids,
                                   session.get(AnalysisResult, ctx.payload["analysis_id"]))
        if name == "get_patent":
            from app.data_service import _filtered_statement
            exploratory = exploration_filters(session, ctx)
            row = session.scalar(_filtered_statement(ctx.dataset_version_ids,
                                  (scope.content if scope else {}) if exploratory is None else exploratory)
                                 .where(PatentApplication.id == str(request["patent_id"])))
            if not row:
                raise AppError(404, "PATENT_NOT_FOUND", "专利不属于本轮数据或研究范围")
        if name == "get_evidence":
            row = owned(session, Evidence, request["evidence_id"])
            if row.analysis_id != ctx.payload.get("analysis_id"):
                raise AppError(404, "EVIDENCE_NOT_FOUND", "证据不属于固定分析")
        if name == "get_report_version":
            row = owned(session, ReportVersion, request["report_version_id"])
            if session.get(Report, row.report_id).project_id != ctx.project_id:
                raise AppError(404, "REPORT_NOT_FOUND", "报告不属于当前项目")
            frozen = ctx.payload.get("reference_version_id")
            if ctx.payload["plan"]["action"] == "chat" and frozen and row.id != frozen:
                raise AppError(409, "REPORT_SNAPSHOT_FIXED", "报告问答采用已固定版本")
        if name == "get_agent_chart":
            chart = owned(session, Chart, request["chart_id"])
            if chart.project_id != ctx.project_id:
                raise AppError(404, "CHART_NOT_FOUND", "图表不属于当前项目")
            if ctx.payload.get("plan", {}).get("action") == "chat" and ctx.payload.get("reference_version_id"):
                version = session.get(ReportVersion, ctx.payload["reference_version_id"])
                versions = {block["chart_id"]: block["chart_version_id"] for block in version.content["blocks"] if block.get("chart_id")}
                if chart.id not in versions or (request.get("chart_version_id") and request["chart_version_id"] != versions[chart.id]):
                    raise AppError(409, "CHART_SNAPSHOT_FIXED", "图表问答采用报告冻结版本")
                request["chart_version_id"] = versions[chart.id]
        if name == "start_agent_task":
            action = request.get("action")
            plan_action = ctx.payload["plan"]["action"]
            allowed = {plan_action} | ({"analyze"} if plan_action == "generate_report" else set())
            edited = state.get("artifacts", {}).get("report_version_id")
            followup = (plan_action == "revise_report" and action == "export" and edited
                        and state.get("route", {}).get("export_after_edit"))
            if plan_action == "generate_report" and action == "export" and edited and state["route"].get("complete_study"):
                followup = True
            if followup:
                allowed.add("export")
            if action not in allowed:
                raise AppError(409, "ACTION_NOT_AUTHORIZED", "工具操作与本轮已确认目标不一致")
            expected = edited if followup else ctx.payload.get("target_version_id") or ctx.payload.get("plan_report_version_id")
            if action == "revise_report" and not request.get("base_version_id"):
                raise AppError(422, "REPORT_BASE_REQUIRED", "修改报告需要传入 base_version_id；expected_current_version_id 不能代替基础版本。",
                    {"base_version_id": expected, "expected_current_version_id": expected})
            if action == "revise_report" and request.get("base_version_id") != expected:
                raise AppError(409, "REPORT_TARGET_CHANGED", "修改目标必须是本轮确认的报告版本", {"base_version_id": expected})
            if action == "export" and not request.get("report_version_id"):
                raise AppError(422, "REPORT_VERSION_REQUIRED", "导出需要传入 report_version_id。", {"report_version_id": expected})
            approved_operations = ctx.payload["plan"].get("operations", [])
            if action == "revise_report" and approved_operations:
                from app.schemas import ReportOperation
                normalize = lambda values: [ReportOperation.model_validate(item).model_dump(mode="json", exclude_none=True) for item in values]
                if normalize(request.get("operations", [])) != normalize(approved_operations):
                    raise AppError(409, "REPORT_OPERATIONS_CHANGED", "结构化修改必须与本轮确认的操作一致")
            if action == "export" and request.get("report_version_id") != expected:
                raise AppError(409, "REPORT_TARGET_CHANGED", "导出目标必须是本轮固定的报告版本")
            if action == "revise_chart" and (request.get("chart_id") != ctx.payload["plan"].get("chart_id")
                    or request.get("base_version_id") != ctx.payload.get("chart_plan_version_id")
                    or request.get("chart_mode") != ctx.payload["plan"]["chart_mode"]):
                raise AppError(409, "CHART_TARGET_CHANGED", "图表修改目标必须与本轮确认一致")
            targets = ctx.payload.get("target_block_ids") or ctx.payload["plan"].get("block_ids", [])
            if action == "revise_report" and targets and any(op.get("block_id") and op["block_id"] not in targets for op in request.get("operations", [])):
                raise AppError(409, "REPORT_TARGET_CHANGED", "只能修改已确认的正文块")
    if name in {"search_patents", "search_materials"}:
        require_execution(ctx, [name])
    elif name in {"start_semantic_analysis", "start_report_draft"}:
        if name == "start_report_draft" and ctx.payload["plan"]["action"] != "generate_report":
            raise AppError(409, "ACTION_NOT_AUTHORIZED", "本轮没有要求生成报告")
        if ctx.payload["plan"]["action"] not in {"analyze", "generate_report"}:
            raise AppError(409, "ACTION_NOT_AUTHORIZED", "本轮未要求重新分析")
        if name == "start_semantic_analysis" and ctx.payload.get("semantic_mode") == "off":
            raise AppError(409, "STATISTICAL_ONLY", "本轮明确采用统计分析，不额外执行语义分类")
        require_execution(ctx, ["generate_report" if name == "start_report_draft" else "analyze"])
    elif name == "start_agent_task":
        if request["action"] == "analyze" and ctx.payload.get("semantic_mode") == "full":
            raise AppError(409, "SEMANTIC_ANALYSIS_REQUIRED", "本轮要求全量语义分析，请采用语义批次工具")
        require_execution(ctx, [request["action"]])
    elif name == "save_research_strategy":
        complete = state["route"].get("complete_study") and ctx.payload["plan"]["action"] == "generate_report"
        if (not complete and ctx.payload["plan"]["action"] != "analyze") or request["analysis_id"] != ctx.payload.get("analysis_id"):
            raise AppError(409, "STRATEGY_TARGET_MISMATCH", "请先确认完善当前分析的研究方案")
        require_execution(ctx, ["analyze"])


def _collect_child(ctx, state, child_id):
    with session_scope() as session:
        parent = ctx.guard(session)
        child = owned(session, ResearchRun, child_id)
        if child.project_id != ctx.project_id or child_id not in state["children"]:
            raise AppError(404, "RUN_NOT_FOUND", "任务不属于本轮执行")
        artifacts = {key: item for key, item in child.result.items() if key in _ARTIFACTS} if child.status == "succeeded" else {}
        changed = any(state["artifacts"].get(key) != value for key, value in artifacts.items())
        state["artifacts"].update(artifacts)
        if child.kind == "agent_strategy" and artifacts.get("analysis_id"):
            state["progress"]["strategy_analysis_id"] = artifacts["analysis_id"]
        if artifacts.get("analysis_id") and parent.payload.get("analysis_id") != artifacts["analysis_id"]:
            parent.payload = {**parent.payload, "analysis_id": artifacts["analysis_id"]}
            ctx.payload = dict(parent.payload)
        status = child.status
        action = child.payload.get("action") or {"agent_analysis": "analyze", "agent_strategy": "strategy"}.get(child.kind, child.kind)
    if changed:
        ctx.emit("artifact.ready", artifacts)
    ctx.emit("activity.updated", {"id": child_id, "kind": action, "status": status, **artifacts})


def _invoke(ctx, state, name, arguments, call_id):
    if name == "finish_execution":
        tool_service.Input.model_validate(arguments)
        _check_ready(ctx, state)
        return {"ready": True}
    if name == "prepare_agent_action":
        if not state["skills"]:
            raise AppError(422, "SKILL_REQUIRED", "请先加载本轮专业技能")
        value = _prepare(ctx, arguments)
        if state.get("route"):
            state["route"]["action"] = value["plan"]["action"]
        return value
    if name == "get_run":
        arguments = {"view": "progress", **arguments}
    if name == "start_semantic_analysis" and isinstance(arguments.get("request"), dict):
        arguments["request"].update(agent_model=get_settings().llm_model, skill_version="1")
    if name in {"search_patents", "compute_statistics"}:
        if not ctx.dataset_version_ids:
            ensure_scope(ctx)
        # The server restores the selection from the verified scope, never from model-supplied IDs.
        if isinstance(arguments.get("request"), dict) and isinstance(arguments["request"].get("scope"), dict):
            arguments["request"]["scope"].pop("fixed_selection", None)
        if isinstance(arguments.get("request"), dict) and not arguments["request"].get("dataset_version_ids"):
            arguments["request"]["dataset_version_ids"] = list(ctx.dataset_version_ids)
    _, arguments = tool_service.validate_arguments(name, arguments)
    _scope_tool(ctx, state, name, arguments)
    if name == "read_agent_reference" and arguments.get("name") not in state["skills"]:
        raise AppError(422, "SKILL_REQUIRED", "请先加载对应技能")
    if name in {"search_patents", "search_materials"}:
        ctx.emit("activity.updated", {"id": call_id, "kind": name, "status": "running",
                                      "details": retrieval_details(name, arguments.get("request", {}))})
    with session_scope() as session:
        ctx.guard(session)
        draft, receipt = _open_report_draft(session, ctx, arguments["request"]) if name == "start_report_draft" else (None, None)
        value = public_value(jsonable_encoder({**receipt, "analysis_id": draft.payload["analysis_id"]}
            if draft else tool_service.invoke(session, name, arguments)))
        child_id = arguments.get("run_id") if name in {"get_run", "get_run_events"} else value.get("run_id") if isinstance(value, dict) else None
        if child_id and name in {"start_semantic_analysis", "start_report_draft", "start_agent_task", "save_research_strategy", "generate_report_image", "retry_run"}:
            child = owned(session, ResearchRun, child_id, lock=True)
            child.payload = {**child.payload, "parent_run_id": ctx.run_id,
                "conversation_id": ctx.conversation_id, "source_message_id": ctx.payload["message_id"]}
            child.conversation_id = None
            if name == "start_report_draft" and state.get("findings"):
                findings = state["findings"]
                if findings["scope_version_id"] != child.scope_version_id or findings["dataset_version_ids"] != child.dataset_version_ids:
                    raise AppError(409, "EVIDENCE_SNAPSHOT_MISMATCH", "报告范围或数据已变化，请重新核对证据")
                child.payload = {**child.payload, "study": findings}
            if name == "start_semantic_analysis":
                from patentcompass_agent import prompt_version
                from patentcompass_core.semantics import PROMPT_VERSION
                request_text = session.get(Message, ctx.payload["message_id"]).content
                fresh = any(key in request_text for key in ("不使用缓存", "不复用缓存", "禁用缓存", "跳过缓存"))
                child.payload = {**child.payload, "semantic_execution": "parallel", "fresh_classification": fresh,
                    "extraction_prompt_version": prompt_version("semantic-extraction", PROMPT_VERSION)}
                if child.status == "waiting_input":
                    child.status, child.dispatch_pending, child.input_request = "queued", True, None
    if name in {"search_patents", "search_materials"}:
        ctx.emit("activity.updated", {"id": call_id, "kind": name, "status": "succeeded", **{key: value[key] for key in
            ("matched_count", "returned_count", "count_kind", "scope_application_count") if key in value}})
        ctx.emit("evidence.ready", {"records": value.get("items", value.get("records", [])), "matched_count": value.get("matched_count", 0)})
    if child_id and name in {"start_semantic_analysis", "start_report_draft", "start_agent_task", "save_research_strategy", "generate_report_image", "retry_run"}:
        if child_id not in state["children"]:
            state["children"].append(child_id)
    if name == "start_semantic_analysis":
        ctx.emit("activity.updated", {"id": child_id, "kind": "analyze", "status": "running",
            "phase": "并行识别专利技术", "processed_count": value.get("processed_count", 0), "total_count": value["total_count"]})
    if name in {"get_semantic_batch", "submit_semantic_batch"} and "processed_count" in value:
        progress = {"stage": "extract", "processed_count": value["processed_count"], "total_count": value["total_count"]}
        ctx.emit("analysis.progress", progress)
        ctx.emit("activity.updated", {"id": arguments["request"]["run_id"], "kind": "analyze", "status": "running",
            "phase": "识别专利技术", **{key: progress[key] for key in ("processed_count", "total_count")}})
    if name == "load_agent_skill":
        state["skills"][value["name"]] = {"content": value["content"], "references": {}}
        ctx.emit("agent.skill.loaded", {"name": value["name"], "sha256": hashlib.sha256(value["content"].encode()).hexdigest()})
    if name == "read_agent_reference":
        if value["name"] not in state["skills"]:
            raise AppError(422, "SKILL_REQUIRED", "请先加载对应技能")
        state["skills"][value["name"]]["references"][value["resource"]] = value["content"]
    if child_id and name in {"start_semantic_analysis", "start_agent_task", "finish_semantic_analysis", "finish_report_draft", "save_research_strategy", "generate_report_image", "retry_run"}:
        from app.jobs import execute_run
        action = arguments.get("request", {}).get("action", "analyze")
        ctx.emit("activity.updated", {"id": child_id, "kind": action, "status": "running"})
        execute_run(child_id)
    elif child_id in state["children"] and name in {"get_run", "get_run_events"} and get_settings().dispatch_max_inflight:
        # Recovered queued children must not wait for the parent's own slot.
        from app.jobs import execute_run
        execute_run(child_id)
        with session_scope() as session:
            ctx.guard(session)
            value = public_value(jsonable_encoder(tool_service.invoke(session, name, arguments)))
    if child_id and child_id in state["children"] and name in {"start_semantic_analysis", "start_agent_task", "finish_semantic_analysis", "finish_report_draft", "save_research_strategy", "generate_report_image", "retry_run", "get_run", "get_run_events"}:
        _collect_child(ctx, state, child_id)
        if name in {"start_semantic_analysis", "save_research_strategy"}:
            with session_scope() as session:
                child = owned(session, ResearchRun, child_id)
                if name == "save_research_strategy" and child.status == "failed":
                    error = child.error or {}
                    raise AppError(422, error.get("code", "STRATEGY_FAILED"),
                                   error.get("message", "布局未通过核验") + " 请修正后使用新的幂等键提交。")
                if name == "start_semantic_analysis":
                    value = {**value, "status": child.status, "result": child.result, "error": child.error}
    if (name == "get_report_version" and ctx.payload["plan"]["action"] == "generate_report"
            and value.get("id") == state["artifacts"].get("report_version_id")):
        from app.report_draft_service import publication_receipt
        value = publication_receipt(value)
    return value


def _messages(ctx, state):
    context = _context(ctx)
    recent = context.pop("messages")
    patents = context.pop("selected_patent_evidence", [])
    messages = [{"role": "system", "content": state["system_prompt"]},
                {"role": "system", "content": state["adapter"]},
                {"role": "system", "content": "Skill catalogue: " + json.dumps(list_skills(), ensure_ascii=False)},
                {"role": "system", "content": "Current fixed context and progress: " + json.dumps(
                    {**context, "progress": state["progress"], "artifacts": state["artifacts"], "children": state["children"]}, ensure_ascii=False)}]
    if patents:
        from app.patent_evidence import prompt_for
        messages.append(prompt_for(patents))
    if context.get("report_draft"):
        messages.append({"role": "system", "content": "已有报告草稿，按 report_draft.run_id 与 next_section_id 继续，保留已有标题、大纲和完成章节，不重新开始。引用使用独立 citation 节点，不能作为 text.marks。"})
    for name, skill in state["skills"].items():
        messages.append({"role": "system", "content": f"Loaded skill {name}:\n{skill['content']}"})
        for reference, text in skill["references"].items():
            messages.append({"role": "system", "content": f"Skill reference {name}/{reference}. Apply these rules to the corresponding tool payload; submit the result through its business tool, rather than ending the task with raw JSON.\n{text}"})
    messages.extend(recent)
    for group in state["history"][-8:]:
        if any(call.get("function", {}).get("name") == "get_report_section" for call in group[0].get("tool_calls", [])):
            from app.report_draft_service import compact_section
            group = deepcopy(group)
            for item in group[1:]:
                if item.get("role") == "tool":
                    item["content"] = json.dumps(compact_section(json.loads(item["content"])), ensure_ascii=False)
        elif (context.get("plan") or {}).get("action") == "generate_report" and any(
                call.get("function", {}).get("name") == "get_report_version" for call in group[0].get("tool_calls", [])):
            from app.report_draft_service import publication_receipt
            group = deepcopy(group)
            for item in group[1:]:
                if item.get("role") == "tool":
                    value = json.loads(item["content"])
                    if value.get("id") == state["artifacts"].get("report_version_id"):
                        item["content"] = json.dumps(publication_receipt(value), ensure_ascii=False)
        messages.extend(group)
    return messages


def _check_ready(ctx, state):
    if not ctx.payload.get("plan"):
        raise AppError(422, "AGENT_PREPARATION_REQUIRED", "请先完成本轮准备")
    action = ctx.payload["plan"]["action"]
    expected = _REQUIRED_ARTIFACT.get(action)
    if expected and not state["artifacts"].get(expected):
        raise AppError(422, "AGENT_RESULT_INCOMPLETE", f"当前操作为 {action}，缺少实际完成的 {expected}。请调用对应业务工具并核对结果，不要重复输出同一份答复")
    if (action == "analyze" and ctx.payload["plan"].get("analysis_mode") == "strategy"
            and state.get("progress", {}).get("strategy_analysis_id") != state["artifacts"].get("analysis_id")):
        raise AppError(422, "AGENT_RESULT_INCOMPLETE", "候选方向与路线图尚未保存。请根据研究目标、范围和检索原文生成方案，调用 save_research_strategy 并确认成功；仅完成统计不代表方案已生成。")


def _answer(ctx, state, response):
    _check_ready(ctx, state)
    content = response.get("content")
    if response.get("tool_calls") or not isinstance(content, str) or not content.strip() or len(content) > 40000:
        raise AppError(502, "INVALID_MODEL_RESPONSE", "模型没有返回有效的正式回答")
    with session_scope() as session:
        ctx.guard(session)
        message = session.scalar(select(Message).where(Message.run_id == ctx.run_id, Message.role == "assistant"))
        if not message:
            from app.patent_evidence import citations
            anchor = session.get(Message, ctx.payload["message_id"])
            retrieved = state["citations"]
            selected = anchor.patent_references
            if ctx.payload.get("explore_set_id"):
                selected = [p for p in selected if p["application_number"].casefold() in content.casefold()]
            if "findings" in state:
                retrieved = [row for row in retrieved if row["application_number"].casefold() in content.casefold()]
            from app.patent_bibliography import add_publications
            sources = [dict(item) for item in citations(selected, retrieved)]
            add_publications(session, [item for item in sources if item.get("application_number")])
            message = Message(conversation_id=ctx.conversation_id, run_id=ctx.run_id, role="assistant", content=content,
                reference={"report_version_id": ctx.payload.get("reference_version_id"), "analysis_id": ctx.payload.get("analysis_id"),
                    "scope_version_id": ctx.scope_version_id, "dataset_version_ids": ctx.dataset_version_ids,
                    **({"search_scope": "selection" if ctx.payload.get("explore_set_id") else "dataset",
                        "selection_id": ctx.payload.get("explore_set_id")} if is_exploration(ctx) else {}),
                    "citations": sources},
                cards=[{"type": "artifact", **state["artifacts"]}] if state["artifacts"] else [])
            session.add(message)
            session.flush()
        from app.jobs import emit_event
        emit_event(session, ctx.run_id, "message.completed", {"stream_id": response.get("_stream_id", ctx.run_id + ":final"),
            "message_id": message.id, "content": content, "channel": "answer"})
        return {"message_id": message.id, "conversation_id": ctx.conversation_id, **state["artifacts"]}


def _phase(ctx, state, phase):
    if state.get("phase") != phase:
        state["phase"] = phase
        _save(ctx, state)
        ctx.emit("agent.phase.changed", {"phase": phase})


def _respond(ctx, state):
    from app.conversation_routing import direct_messages
    _check_ready(ctx, state)
    _phase(ctx, state, "answering")
    if state["route"].get("intent") == "strategy" and (analysis_id := state.get("progress", {}).get("strategy_analysis_id")):
        with session_scope() as session:
            ctx.guard(session)
            analysis = session.get(AnalysisResult, analysis_id)
            plans = analysis.views["roadmap"]["data"]["items"]
            lines = [f"已保存 {len(plans)} 个候选方向，沿用当前 {len(analysis.patent_ids)} 件申请。以下为待验证的研究建议。"]
            for plan in plans:
                lines.append(f"**{plan['priority']} · {plan['title']}**（{plan['provenance']['label']}）")
                lines.append(plan.get("technical_difference") or plan["description"])
                for phase in plan["phases"]:
                    lines.append(f"**{phase['title']}**　交付{phase['deliverable']}。验收要求为{phase['acceptance']}")
                lines.append("推进条件 · " + "、".join(plan["conditions"]))
            state["answer_response"] = {"content": "\n\n".join(lines)}
    if not state.get("answer_response"):
        if state["route"]["mode"] == "direct":
            messages = direct_messages(ctx)
        elif "findings" in state:
            from app.conversation_study import answer_messages
            messages = answer_messages(ctx, state)
        else:
            messages = [*_messages(ctx, state),
                {"role": "system", "content": "执行阶段已结束，所需产物已通过校验。现在只输出正式回答，不调用工具，不再规划执行步骤。依据实际工具结果说明发现、局限和已保存产物，不重复说明内部函数与参数。"}]
        state["answer_response"] = stream_response(ctx, "answer", messages, channel="answer")
        _save(ctx, state)
    result = _answer(ctx, state, state["answer_response"])
    _phase(ctx, state, "completed")
    return result


def execute(ctx):
    if not get_settings().llm_enabled:
        raise AppError(503, "MODEL_NOT_CONFIGURED", "内置 Agent 需要配置生成模型；确定性统计接口仍可使用")
    state = deepcopy(ctx.payload.get("agent_runtime"))
    if state is None:
        system = read_system_prompt()
        state = {"system_prompt": system, "adapter": files("patentcompass_agent").joinpath("BUILTIN_RUNTIME.md").read_text(encoding="utf-8"),
                 "skills": {}, "history": [], "pending": None, "turn": 0, "children": [], "progress": {}, "artifacts": {}, "citations": []}
        state["model_name"] = get_settings().llm_model
        state["tools"] = definitions()
        state["tools_sha256"] = hashlib.sha256(json.dumps(state["tools"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        ctx.emit("agent.started", {"version": 1, "system_prompt_sha256": hashlib.sha256(system.encode()).hexdigest(),
                                  "skill_count": len(list_skills()), "model_name": state["model_name"], "tools_sha256": state["tools_sha256"]})
        _save(ctx, state)
    else:
        with session_scope() as session:
            ctx.guard(session)
            for identifier in state["children"]:
                child = owned(session, ResearchRun, identifier, lock=True)
                if child.project_id != ctx.project_id:
                    raise AppError(404, "RUN_NOT_FOUND", "恢复任务不属于当前项目")
                if child.status not in {"succeeded", "failed", "cancelled"}:
                    child.payload = {**child.payload, "parent_run_id": ctx.run_id}
    pending = state.get("pending")
    if (pending and not pending["response"].get("tool_calls") and not ctx.payload.get("plan")
            and not state["children"] and not state["artifacts"]):
        # Old greeting failures checkpointed an unaccepted text candidate. It is
        # not a pending business operation and must not force execution routing.
        state["pending"] = None
        state["invalid_answers"] = 0
        if not (state.get("route") or {}).get("action"):
            state.pop("route", None)
    migrating = not state.get("phase")
    if not state.get("route"):
        from app.conversation_routing import route_turn
        _phase(ctx, state, "routing")
        plan = ctx.payload.get("plan")
        if state.get("pending") or state["children"] or state["artifacts"] or plan:
            state["route"] = {"mode": "execute", "action": plan["action"] if plan else None}
        else:
            state["route"] = ctx.step("agent_route_v1", lambda: route_turn(ctx))
        _save(ctx, state)
    if state["route"]["mode"] == "direct":
        from app.orchestration import Plan
        with session_scope() as session:
            run = ctx.guard(session)
            run.payload = {**run.payload, "plan": Plan(action="chat", reason="普通对话，无需执行研究任务").model_dump(mode="json")}
            ctx.payload = dict(run.payload)
        state["history"] = []
        state["invalid_answers"] = 0
        if state["route"].get("reply"):
            state["answer_response"] = {"content": state["route"]["reply"]}
        return _respond(ctx, state)
    if state.get("phase") == "answering" or state.get("answer_response"):
        if (state.get("findings") and not state.get("answer_response") and
                state["route"].get("intent") in {"statistics", "evidence", "scope"}):
            from app.conversation_study import run
            return run(ctx, state)
        return _respond(ctx, state)
    expected = _REQUIRED_ARTIFACT.get((ctx.payload.get("plan") or {}).get("action"))
    if migrating and not state.get("pending") and expected and state["artifacts"].get(expected):
        return _respond(ctx, state)
    _phase(ctx, state, "executing")
    intent = state["route"].get("intent")
    if not ctx.payload.get("plan") and state["route"]["action"] in {"analyze", "generate_report", "scope"}:
        ensure_scope(ctx, state["route"])
    if intent == "classification":
        from app.conversation_study import classify_scope
        return classify_scope(ctx, state)
    if intent == "report" and (state["route"].get("complete_study") or ctx.payload.get("semantic_preference") != "full"):
        from app.conversation_report import generate
        return generate(ctx, state)
    if intent in {"history", "revision", "export"}:
        from app import conversation_report
        if conversation_report.supported(ctx, intent):
            handler = {"history": conversation_report.explain, "revision": conversation_report.revise,
                       "export": conversation_report.export}[intent]
            return handler(ctx, state)
    if intent in {"evidence", "statistics", "scope"}:
        from app.conversation_study import run
        return run(ctx, state)
    if intent == "strategy" and ctx.payload.get("analysis_id") and not ctx.payload.get("plan"):
        from app.conversation_study import load_skill, tool
        load_skill(ctx, state, "patent-research-strategy")
        tool(ctx, state, "prepare_agent_action", action="analyze", analysis_mode="strategy",
             reason="依据当前分析和原文制定布局计划", research_intent="continue", semantic_mode="off")
    end_turn = state["turn"] + AGENT_TURN_BATCH
    while state["turn"] < end_turn:
        ctx.check_cancelled()
        if state["pending"] is None:
            response = model_provider.stream_chat(_messages(ctx, state), tools=state.get("tools") or definitions())
            state["pending"] = {"response": response, "index": 0, "results": []}
            _save(ctx, state)
        pending = state["pending"]
        response = pending["response"]
        calls = response.get("tool_calls") or []
        if not calls:
            try:
                _check_ready(ctx, state)
            except AppError as error:
                if error.code not in {"AGENT_RESULT_INCOMPLETE", "AGENT_PREPARATION_REQUIRED"}:
                    raise
                state["invalid_answers"] = state.get("invalid_answers", 0) + 1
                if state["invalid_answers"] >= 6:
                    code = "AGENT_PREPARATION_FAILED" if error.code == "AGENT_PREPARATION_REQUIRED" else error.code
                    raise AppError(422, code, str(error))
                state["history"].append([{"role": "system", "content":
                    "运行时校验反馈，不是新的用户请求。上一条尝试未通过校验、未保存，不代表任务已经完成。"
                    + str(error) + "。请继续完成原始最新用户请求，先选择正确意图并调用所需工具；不要改答系统准备情况。"}])
                state["pending"] = None
                state["turn"] += 1
                _save(ctx, state)
                continue
            state["pending"] = None
            return _respond(ctx, state)
        for index in range(pending["index"], len(calls)):
            call = calls[index]
            name = call.get("function", {}).get("name", "")
            receipt = {"name": name, "turn": state["turn"], "call_id": call["id"]}
            ctx.emit("agent.tool.called", receipt)
            try:
                if len(calls) > 1:
                    raise AppError(422, "AGENT_TOOL_LIMIT", "请每轮选择一个工具，避免未确认的并行操作")
                arguments = json.loads(call["function"]["arguments"])
                if not isinstance(arguments, dict):
                    raise ValueError()
                if "idempotency_key" in arguments:
                    if not isinstance(arguments["idempotency_key"], str) or not arguments["idempotency_key"]:
                        raise ValueError("idempotency_key must be a nonempty string")
                    digest = hashlib.sha256(arguments["idempotency_key"].encode()).hexdigest()[:20]
                    arguments["idempotency_key"] = f"{ctx.payload.get('operation_id', ctx.run_id)}:agent:{digest}"
                result = _invoke(ctx, state, name, arguments, call["id"])
            except (AppError, ValidationError, ValueError, KeyError) as error:
                result = {"error": {"code": getattr(error, "code", "INVALID_TOOL_REQUEST"),
                                    "message": str(error), "details": getattr(error, "details", None)}}
            result = jsonable_encoder(public_value(result))
            summary = {key: result[key] for key in (_ARTIFACTS | {"run_id", "status"}) - {"download_url"}
                       if isinstance(result, dict) and key in result}
            failed = isinstance(result, dict) and bool(result.get("error"))
            failure = result["error"].get("code") if failed else None
            if failure == "AGENT_CONTEXT_CHANGED" and name == "start_agent_task":
                state["conflicting_writes"] = state.get("conflicting_writes", 0) + 1
                if state["conflicting_writes"] >= 3:
                    raise AppError(409, "AGENT_CONTEXT_CHANGED", "研究版本多次不一致，已停止写入。请核对当前研究和报告版本后再试。")
            elif not failed and name == "start_agent_task":
                state.pop("conflicting_writes", None)
            state["repeated_errors"] = state.get("repeated_errors", 0) + 1 if failure and state.get("last_error") == failure else int(failed)
            state["last_error"] = failure
            if state["repeated_errors"] >= 8:
                if failure in {"AGENT_PREPARATION_REQUIRED", "AGENT_RESULT_INCOMPLETE"}:
                    code = "AGENT_PREPARATION_FAILED" if failure == "AGENT_PREPARATION_REQUIRED" else failure
                    raise AppError(422, code, result["error"]["message"])
                raise AppError(422, "AGENT_NO_PROGRESS", "同一工具错误多次重试仍未解决，已保存进度可在修正后恢复", {"tool": name, "error_code": failure})
            ctx.emit("agent.tool.completed", {**receipt, **summary, "outcome": "error" if failed else "returned",
                **({"error_code": result["error"].get("code", "TOOL_ERROR")} if failed else {})})
            pending["results"].append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, ensure_ascii=False)})
            if isinstance(result, dict):
                state["progress"][name] = {key: item for key, item in result.items() if key in _PROGRESS or key == "error"}
                if name in {"search_patents", "search_materials", "read_web_source"}:
                    for row in result.get("items", result.get("records", result.get("blocks", []))):
                        if row not in state["citations"]:
                            state["citations"].append(row)
            pending["index"] = index + 1
            _save(ctx, state)
        state["history"].append([{"role": "assistant", "content": response.get("content"), "tool_calls": calls,
            **{key: response[key] for key in ("_response_items", "_generation_protocol") if key in response}}, *pending["results"]])
        completed_name = calls[-1].get("function", {}).get("name")
        completed_result = json.loads(pending["results"][-1]["content"])
        if completed_name == "submit_semantic_batch" and "error" not in completed_result:
            # Completed raw batches and label payloads remain in backend checkpoints;
            # the next model round needs their receipts, not repeated patent text.
            state["history"] = [group for group in state["history"] if not any(
                call.get("function", {}).get("name") in {"get_semantic_batch", "submit_semantic_batch"}
                for call in group[0].get("tool_calls", []))]
        if completed_name == "submit_report_section" and "error" not in completed_result:
            latest = state["history"][-1]
            state["history"] = [group for group in state["history"] if group is latest or not any(
                call.get("function", {}).get("name") in {"get_report_section", "submit_report_section"}
                for call in group[0].get("tool_calls", []))]
        state["history"] = state["history"][-8:]
        state["pending"] = None
        state["turn"] += 1
        _save(ctx, state)
        if completed_name == "finish_execution" and completed_result.get("ready"):
            return _respond(ctx, state)
    from app.jobs import Rescheduled, emit_event
    with session_scope() as session:
        run = ctx.guard(session)
        run.status, run.dispatch_pending = "queued", True
        run.lease_token, run.lease_expires_at = None, None
        emit_event(session, run.id, "agent.continuing", {"completed_turns": state["turn"]})
    raise Rescheduled()
