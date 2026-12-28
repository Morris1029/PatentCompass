"""A constrained, persisted research plan on the existing durable run lifecycle."""
from patentcompass_agent import read_prompt

import json
from typing import Literal
from uuid import UUID

from pydantic import Field, ValidationError
from sqlalchemy import select

from app import model_provider, schemas
from app.db import session_scope
from app.conversation_execution import REPORT_ACTIONS, prepare_assignment, require_execution, run_activity
from app.data_service import validate_scope
from app.errors import AppError
from app.jobs import WaitingForInput, emit_event
from app.models import (Chart, Dataset, DatasetVersion, MaterialBlock, Message, Project,
                        Report, ReportVersion, ResearchVersion, ScopeVersion, new_id)


class Plan(schemas.RequestModel):
    action: Literal["chat", "scope", "analyze", "generate_report", "revise_report", "revise_chart", "export", "restore_report"]
    reason: str = Field(max_length=2000)
    research_intent: Literal["continue", "target", "new", "choose"] = "choose"
    target_research_id: UUID | None = None
    research_reason: str = Field(default="", max_length=1000)
    research_topic: str = Field(default="", max_length=300)
    answer_context: Literal["report", "working"] = "report"
    analysis_mode: Literal["statistics", "strategy"] = Field(default="statistics",
        description="For action=analyze: strategy generates and saves candidate directions and a layout roadmap from retrieved patents, goals and scope; it does not require full semantic classification.")
    semantic_mode: Literal["off", "full"] | None = Field(default=None,
        description="Use off for quick statistics; full only for explicitly requested full-population semantic classification. Exploratory search/opportunity questions use action=chat without reclassification.")
    scope_changes: dict = Field(default_factory=dict)
    block_ids: list[str] = Field(default_factory=list, max_length=100)
    chart_id: UUID | None = None
    chart_mode: Literal["style", "data", "insight"] = "insight"
    chart_option: dict = Field(default_factory=dict)
    chart_filters: dict = Field(default_factory=dict)
    operations: list[schemas.ReportOperation] = Field(default_factory=list, max_length=100,
        description="Known global edits must specify operations; title-only edits use set_title with the requested text, not empty block selection.")
    select_report_target: bool = Field(default=False,
        description="True only when the body target is genuinely ambiguous and the user must select paragraphs. False for title-only or other explicit global operations.")


def wait_for_input(ctx, kind, prompt, **details):
    with session_scope() as session:
        run = ctx.guard(session)
        request = {"id": new_id(), "kind": kind, "prompt": prompt, **details}
        run.status, run.input_request = "waiting_input", request
        run.lease_token, run.lease_expires_at = None, None
        emit_event(session, run.id, "input.required", request)
    raise WaitingForInput()


def _decode(response):
    try:
        content = response["content"].strip()
        if content.startswith("```"):
            content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
        return Plan.model_validate_json(content).model_dump(mode="json")
    except (KeyError, AttributeError, IndexError, ValueError, ValidationError) as exc:
        raise AppError(502, "INVALID_RESEARCH_PLAN", "模型未返回有效的研究计划，请重试") from exc


def _research_context(session, ctx):
    if not ctx.payload.get("research_id"):
        return None, None
    from app import research_service
    from app.models import ResearchVersion
    research = session.scalar(select(ResearchVersion).join(Report, ResearchVersion.report_id == Report.id).where(
        ResearchVersion.id == ctx.payload["research_id"], Report.project_id == ctx.project_id))
    if not research:
        raise AppError(404, "RESEARCH_NOT_FOUND", "研究版本不存在")
    return research, research_service.context_for(session, research)


def _research_chart_versions(session, research, current):
    if current["current_revision_id"]:
        version = session.get(ReportVersion, current["current_revision_id"])
        return {block["chart_id"]: block["chart_version_id"] for block in version.content["blocks"]
                if block.get("chart_id") and block.get("chart_version_id")}
    from app.models import AnalysisResult, ResearchRun
    analysis = session.get(AnalysisResult, current["analysis_id"]) if current["analysis_id"] else None
    run = session.get(ResearchRun, analysis.run_id) if analysis else None
    if not run or run.payload.get("research_id") != research.id:
        return {}
    return {chart.id: chart.version_id for chart in session.scalars(select(Chart).where(Chart.analysis_id == analysis.id))}


def _prepare_plan(ctx, proposed_plan=None):
    if ctx.payload.get("plan"):
        current_plan = Plan.model_validate(ctx.payload["plan"]).model_dump(mode="json")
        validate_scope(dict(current_plan["scope_changes"]))
        return current_plan
    with session_scope() as session:
        project = session.get(Project, ctx.project_id)
        message = session.get(Message, ctx.payload["message_id"])
        report = session.scalar(select(Report).where(Report.project_id == project.id))
        research, current = _research_context(session, ctx)
        current_revision_id = current["current_revision_id"] if research else (report.current_version_id if report else None)
        version_id = ctx.payload.get("reference_version_id") or current_revision_id or (research.base_revision_id if research else None)
        version = session.get(ReportVersion, version_id) if version_id else None
        route = ctx.payload.get("agent_runtime", {}).get("route", {})
        revision = route.get("revision")
        if version and not message.reference and revision in {"first", "previous"} and route.get("intent") in {"history", "export"}:
            statement = select(ReportVersion).where(ReportVersion.report_id == version.report_id,
                ReportVersion.research_id == version.research_id, ReportVersion.number <= version.number)
            if revision == "previous":
                statement = statement.where(ReportVersion.id == version.parent_id)
            version = session.scalar(statement.order_by(ReportVersion.number).limit(1))
            if not version:
                raise AppError(409, "REPORT_VERSION_NOT_FOUND", "本研究还没有可回查的上一版报告")
            version_id = version.id
        analysis_id = ctx.payload.get("analysis_id") or (current["analysis_id"] if research else project.current_analysis_id)
        chart_versions = _research_chart_versions(session, research, current) if research else None
        charts = session.scalars(select(Chart).where(Chart.project_id == project.id,
            Chart.id.in_(list(chart_versions)) if research else Chart.analysis_id == analysis_id))
        scope = session.get(ScopeVersion, ctx.scope_version_id) if ctx.scope_version_id else None
        context = {"scope": scope.content if scope else {},
                   "dataset_version_ids": ctx.dataset_version_ids, "request": message.content,
                   "report": {"id": version.id, "title": version.content["title"],
                              "blocks": [{"id": b["id"], "type": b["type"], "text": b.get("text", "")[:250],
                                          "chart_id": b.get("chart_id"), "chart_version_id": b.get("chart_version_id")}
                                         for b in version.content["blocks"]]} if version else None,
                   "reference": message.reference,
                   "charts": [{"id": c.id, "kind": c.kind,
                               "version_id": chart_versions[c.id] if research else c.version_id} for c in charts]}
        from app.conversation_versions import history_before
        recent = session.scalars(history_before(message)
            .order_by(Message.created_at.desc(), Message.id.desc()).limit(8)).all()
        context["recent_messages"] = [{"role": item.role, "content": item.content[:1500],
                                       "reference": item.reference} for item in reversed(recent)]
        context["conversation"] = {"id": ctx.conversation_id,
            "bound_research_id": research.id if research else None,
            "adopted_research_id": report.current_research_id if report else None}
        directory = session.execute(select(ResearchVersion, ReportVersion.content["title"].astext.label("title"))
            .outerjoin(ReportVersion, ReportVersion.id == ResearchVersion.current_revision_id)
            .where(ResearchVersion.report_id == report.id,
                   (ResearchVersion.status == "published") | (ResearchVersion.id == research.id if research else False))
            .order_by(ResearchVersion.created_at.desc(), ResearchVersion.id.desc()).limit(30)).all() if report else []
        context["research_directory"] = [{"id": item.id, "number": item.number, "status": item.status,
            "title": title or "尚未生成报告的研究", "main_conversation_id": item.main_conversation_id,
            "current_revision_id": item.current_revision_id,
            "scope": session.get(ScopeVersion, item.scope_version_id).content if item.scope_version_id else {}}
            for item, title in directory]
        from app.materials_service import read_materials
        context["attachments"] = read_materials(session, message.attachments, project.id)
        pin = {"plan_report_version_id": version_id,
               "plan_report_current_id": current_revision_id}
        if not ctx.payload.get("analysis_id") and analysis_id:
            from app.models import AnalysisResult
            analysis = session.get(AnalysisResult, analysis_id)
            if analysis.scope_version_id == ctx.scope_version_id and analysis.dataset_version_ids == ctx.dataset_version_ids:
                pin["analysis_id"] = analysis.id
    instructions = (
        read_prompt("planning") + "\nJSON schema:" + json.dumps(Plan.model_json_schema(), ensure_ascii=False))
    def understand_and_save():
        plan = (Plan.model_validate(proposed_plan).model_dump(mode="json") if proposed_plan is not None else
                Plan(action="chat", reason="已收到附件，先概括资料并确认研究目的").model_dump(mode="json")
                if not context["request"] else _decode(model_provider.chat([
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)}])))
        plan["scope_changes"] = validate_scope(dict(plan["scope_changes"]))
        if plan["action"] == "revise_chart" and plan.get("chart_id"):
            chart_versions = {chart["id"]: chart["version_id"] for chart in context["charts"]}
            if context["report"] and not research:
                chart_versions.update({block["chart_id"]: block["chart_version_id"] for block in context["report"]["blocks"]
                                       if block.get("chart_id") and block.get("chart_version_id")})
            if plan["chart_id"] in chart_versions:
                pin["chart_plan_version_id"] = chart_versions[plan["chart_id"]]
        with session_scope() as session:
            run = ctx.guard(session)
            answer_basis = None
            from app.study_evidence import is_exploration
            if plan["action"] == "chat" and is_exploration(ctx):
                answer_basis = {"scope_version_id": ctx.scope_version_id, "dataset_version_ids": list(ctx.dataset_version_ids)}
                pin.update(reference_version_id=None, plan_report_version_id=None, plan_report_current_id=None,
                           analysis_id=ctx.payload.get("analysis_id") if ctx.payload.get("explore_set_id") else None)
            elif plan["action"] == "chat":
                answer_version, answer_current = version, current
                if plan["research_intent"] == "target" and plan.get("target_research_id") and not message.reference:
                    target = session.scalar(select(ResearchVersion).join(Report, ResearchVersion.report_id == Report.id).where(
                        ResearchVersion.id == plan["target_research_id"], Report.project_id == ctx.project_id))
                    if not target:
                        raise AppError(422, "RESEARCH_TARGET_INVALID", "计划中的研究目标不属于此项目，请重新核对")
                    from app.research_service import context_for
                    answer_current = context_for(session, target)
                    answer_id = target.current_revision_id or target.base_revision_id
                    answer_version = session.get(ReportVersion, answer_id) if answer_id else None
                    pin.update(plan_report_version_id=answer_id, plan_report_current_id=target.current_revision_id)
                if answer_version and (message.reference or plan["answer_context"] == "report"):
                    answer_basis = {"scope_version_id": answer_version.scope_version_id,
                                    "dataset_version_ids": list(answer_version.dataset_version_ids)}
                    pin.update(reference_version_id=answer_version.id, analysis_id=answer_version.analysis_id)
                else:
                    answer_basis = answer_current or {"scope_version_id": ctx.scope_version_id,
                        "dataset_version_ids": list(ctx.dataset_version_ids),
                        "analysis_id": ctx.payload.get("analysis_id") or pin.get("analysis_id")}
                    pin.update(reference_version_id=None, analysis_id=answer_basis.get("analysis_id"))
            run.payload = {**run.payload, "plan": plan, **pin}
            proposal = prepare_assignment(session, run, plan)
            if proposal:
                run.payload = {**run.payload,
                    "plan_report_version_id": proposal["base_revision_id"],
                    "plan_report_current_id": proposal["existing_current_revision_id"]}
            ctx.payload = dict(run.payload)
            if answer_basis:
                run.scope_version_id = ctx.scope_version_id = answer_basis["scope_version_id"]
                run.dataset_version_ids = list(answer_basis["dataset_version_ids"])
                ctx.dataset_version_ids = list(run.dataset_version_ids)
            emit_event(session, run.id, "plan.ready", plan)
        return plan
    plan = ctx.step("understand_request", understand_and_save)
    return plan


def _persist_payload(ctx, **values):
    with session_scope() as session:
        run = ctx.guard(session)
        run.payload = {**run.payload, **values}
        ctx.payload = dict(run.payload)


def ready_dataset_choices(session, project):
    from app.exploration import default_dataset_version
    default = default_dataset_version(session, project.owner_id)
    result = [{"id": version.id, "name": dataset.name, "quality": version.quality, "default": version.id == default}
            for version, dataset in session.execute(select(DatasetVersion, Dataset).join(
                Dataset, DatasetVersion.dataset_id == Dataset.id).where(
                Dataset.owner_id == project.owner_id, DatasetVersion.status == "ready")
                .order_by(DatasetVersion.created_at, DatasetVersion.id))]
    return sorted(result, key=lambda version: not version["default"])


def _require_scope_confirmation(ctx, changes=None, require_dataset=False):
    with session_scope() as session:
        scope = session.get(ScopeVersion, ctx.scope_version_id)
        if scope and scope.confirmed and scope.content:
            return
        project = session.get(Project, ctx.project_id)
        research, current = _research_context(session, ctx)
        versions = ready_dataset_choices(session, project)
        selected = [item for item in versions if item["id"] in ctx.dataset_version_ids]
        details = {"scope_version_id": ctx.scope_version_id, "scope": {**(scope.content if scope else {}), **(changes or {})},
                   "initial_scope": True, "require_dataset": require_dataset and not ctx.dataset_version_ids and bool(versions),
                   "data_sources": selected,
                   "versions": versions if not ctx.dataset_version_ids else [],
                   "expected_research_revision" if research else "expected_project_revision": current["revision"] if research else project.revision}
    wait_for_input(ctx, "scope_confirmation", "研究范围与目标", **details)


def _require_data_scope(ctx):
    _require_scope_confirmation(ctx, require_dataset=True)
    if not ctx.dataset_version_ids:
        with session_scope() as session:
            project = session.get(Project, ctx.project_id)
            research, current = _research_context(session, ctx)
            expected_revision = ({"expected_research_revision": current["revision"]} if research
                                 else {"expected_project_revision": project.revision})
            versions = ready_dataset_choices(session, project)
        wait_for_input(ctx, "dataset_selection", "请选择本次研究的数据版本", versions=versions,
                       **expected_revision)


def confirm_study_scope(ctx, route):
    """Propose a first scope or a persistent date change once, before any analysis."""
    from app.data_service import _filtered_statement
    from sqlalchemy import func
    with session_scope() as session:
        ctx.guard(session)
        scope = session.get(ScopeVersion, ctx.scope_version_id)
        fixed = scope.content if scope else {}
        first = not (scope and scope.confirmed and fixed)
        proposal = {key: value for key, value in route.get("query", {}).items()
                    if key in {"start", "end"} and route.get("persist_years") and value is not None}
        if first:
            for key in ("industry", "goal"):
                if not fixed.get(key) and route.get(key):
                    proposal[key] = route[key]
        elif not ctx.payload.get("plan_confirmed") and any(fixed.get(k) != v for k, v in proposal.items()):
            updated = validate_scope({**fixed, **proposal}, inherited=fixed)
            def count(filters):
                statement = _filtered_statement(ctx.dataset_version_ids, filters)
                return session.scalar(select(func.count()).select_from(statement.subquery()))
            preview = {"before": count(fixed), "after": count(updated)} if ctx.dataset_version_ids else {}
        else:
            return
    if first:
        _require_scope_confirmation(ctx, proposal, require_dataset=True)
    else:
        wait_for_input(ctx, "scope_confirmation", "按申请日调整后续研究范围，并按确认值重新统计",
                       scope_version_id=ctx.scope_version_id, scope=proposal, count_preview=preview)


def _confirm_explicit_scope(ctx, changes):
    from app.main import update_scope
    with session_scope() as session:
        project = session.scalar(select(Project).where(Project.id == ctx.project_id).with_for_update())
        run = ctx.guard(session)
        research, _ = _research_context(session, ctx)
        scope = update_scope(session, project, run.scope_version_id, changes, True, research)
        run.scope_version_id = ctx.scope_version_id = scope.id
        run.payload = {key: value for key, value in {**run.payload, "plan_confirmed": True}.items()
                       if key not in {"analysis_id", "execution_authorization"}}
        ctx.payload = dict(run.payload)


def prepare_execution(ctx, proposed_plan=None):
    plan = _prepare_plan(ctx, proposed_plan)
    validate_scope(dict(plan["scope_changes"]))
    action = plan["action"]
    if action in REPORT_ACTIONS and not ctx.payload.get("research_decision"):
        actions = ["analyze", "generate_report"] if action == "generate_report" and (
            plan["scope_changes"] or not ctx.payload.get("analysis_id") or plan.get("semantic_mode") == "full") else [action]
        if action == "generate_report" and ctx.payload.get("agent_runtime", {}).get("route", {}).get("complete_study"):
            actions.append("export")
        if action == "revise_report" and ctx.payload.get("agent_runtime", {}).get("route", {}).get("export_after_edit"):
            actions.append("export")
        require_execution(ctx, actions)
    if plan["scope_changes"] and action not in REPORT_ACTIONS and not ctx.payload.get("plan_confirmed"):
        if ctx.payload.get("agent_runtime_version"):
            _confirm_explicit_scope(ctx, plan["scope_changes"])
        else:
            wait_for_input(ctx, "plan_confirmation", "识别到统计范围变更，请确认后重新计算", changes=plan["scope_changes"],
                           scope_version_id=ctx.scope_version_id, plan=plan)
    if plan.get("semantic_mode") is not None:
        if ctx.payload.get("agent_runtime_version"):
            _persist_payload(ctx, semantic_mode=plan["semantic_mode"])
        else:
            ctx.payload = {**ctx.payload, "semantic_mode": plan["semantic_mode"]}
    if ctx.payload.get("agent_runtime_version") and action in {"analyze", "export", "restore_report", "revise_chart"}:
        require_execution(ctx, [action])
        if action == "revise_chart" and plan["chart_mode"] == "data" and plan["chart_filters"]:
            _persist_payload(ctx, chart_data_confirmed=True)
    return plan


def execute(ctx):
    from app import chart_service, jobs, report_service, semantic_service
    plan = prepare_execution(ctx)
    action = plan["action"]
    if action == "chat":
        return jobs._chat(ctx)
    if action == "scope":
        return {"scope_version_id": ctx.scope_version_id, "message": "研究范围已确认，请运行分析以更新统计"}
    if action in {"analyze", "generate_report"}:
        _require_data_scope(ctx)
        result = None
        if action == "generate_report" and ctx.payload.get("analysis_id"):
            from app.models import AnalysisResult
            with session_scope() as session:
                existing = session.get(AnalysisResult, ctx.payload["analysis_id"])
                matches = existing and existing.project_id == ctx.project_id and existing.scope_version_id == ctx.scope_version_id and existing.dataset_version_ids == ctx.dataset_version_ids
                full_requested = ctx.payload.get("semantic_mode", "full") == "full"
                if matches and (not full_requested or existing.summary.get("semantic")):
                    result = {"analysis_id": existing.id}
        if result is None:
            require_execution(ctx, ["analyze", "generate_report"] if action == "generate_report" else ["analyze"])
            result = run_activity(ctx, "analyze", "analyze", lambda: semantic_service.analyze(ctx)
                                  if ctx.payload.get("semantic_mode", "full") == "full" else jobs.run_analysis(ctx))
        if action == "analyze":
            return result
        _persist_payload(ctx, analysis_id=result["analysis_id"])
        require_execution(ctx, ["generate_report"])
        return run_activity(ctx, "generate_report", "generate_report", lambda: report_service.generate_report(ctx))
    if action == "revise_report":
        base_id = ctx.payload.get("target_version_id") or ctx.payload.get("plan_report_version_id")
        with session_scope() as session:
            research, current = _research_context(session, ctx)
            if research and not current["current_revision_id"]:
                raise AppError(409, "RESEARCH_REPORT_REQUIRED", "本轮尚未生成报告，请先生成本轮报告")
            version = session.get(ReportVersion, base_id) if base_id else None
            report = session.get(Report, version.report_id) if version else None
            if not report or report.project_id != ctx.project_id:
                raise AppError(409, "REPORT_REQUIRED", "请先生成本项目的报告")
            if research and version.research_id != research.id:
                raise AppError(409, "RESEARCH_VERSION_CONFLICT", "引用报告属于另一轮研究，请进入对应研究对话修改")
            blocks = {b["id"]: b for b in version.content["blocks"]}
            message = session.get(Message, ctx.payload["message_id"])
            reference = message.reference or {}
            cited_targets = reference.get("block_ids") or ([reference["block_id"]] if reference.get("block_id") else [])
            targets = ctx.payload.get("target_block_ids", cited_targets or plan["block_ids"])
            if any(target not in blocks for target in targets):
                from patentcompass_core.report_document import comparison_blocks
                blocks = {b["id"]: b for b in comparison_blocks(version.content)}
            if any(target not in blocks for target in targets):
                raise AppError(422, "BLOCK_NOT_FOUND", "计划引用的正文块不存在")
            expected = ctx.payload.get("target_current_id") or ctx.payload.get("plan_report_current_id")
            current_id = current["current_revision_id"] if research else report.current_version_id
            changed = current_id != expected or current_id != version.id
            title = version.content["title"]
            options = [{"id": b["id"], "text": b.get("text", "")[:200], "type": b["type"]} for b in blocks.values()]
            if research and changed:
                latest = session.get(ReportVersion, current_id)
                base_id, title = latest.id, latest.content["title"]
                options = [{"id": b["id"], "text": b.get("text", "")[:200], "type": b["type"]}
                           for b in latest.content["blocks"]]
            report_id = report.id
            instruction = session.get(Message, ctx.payload["message_id"]).content
            snapshot_scope, snapshot_data = version.scope_version_id, list(version.dataset_version_ids)
        if changed or (not targets and not plan["operations"]):
            wait_for_input(ctx, "report_target", "请选择需要修改的段落并确认采用的报告版本", report_id=report_id,
                           base_version_id=base_id, title=title, blocks=options, version_changed=changed)
        ctx.scope_version_id, ctx.dataset_version_ids = snapshot_scope, snapshot_data
        with session_scope() as session:
            run = ctx.guard(session)
            run.scope_version_id, run.dataset_version_ids = snapshot_scope, snapshot_data
            run.payload = {**run.payload, "analysis_id": version.analysis_id}
            ctx.payload = dict(run.payload)
        require_execution(ctx, ["revise_report"])
        ctx.emit("activity.updated", {"id": "revise_report", "kind": "revise_report", "status": "running"})
        operations = [schemas.ReportOperation.model_validate(op).model_dump(mode="json", exclude_none=True) for op in plan["operations"]]
        if not operations:
            for block_id in targets:
                response = ctx.step(f"rewrite_{block_id}", lambda block_id=block_id: model_provider.chat([
                    {"role": "system", "content": read_prompt('selection-rewrite')},
                    {"role": "user", "content": json.dumps({"instruction": instruction, "block": blocks[block_id],
                        "summary": version.content.get("source", {}).get("summary", {})}, ensure_ascii=False)}]))
                operations.append({"op": "replace_text", "block_id": block_id, "text": report_service._response_text(response)})
        ctx.payload = {**ctx.payload, "report_id": report_id, "base_version_id": base_id,
                       "expected_current_version_id": expected, "operations": operations}
        return run_activity(ctx, "revise_report", "revise_report", lambda: report_service.revise_report(ctx))
    if action == "revise_chart":
        with session_scope() as session:
            research, current = _research_context(session, ctx)
            chart = session.get(Chart, plan["chart_id"]) if plan["chart_id"] else None
            if not chart or chart.project_id != ctx.project_id:
                raise AppError(422, "CHART_TARGET_REQUIRED", "请在图表详情中选定需要修改的图表")
            chart_versions = _research_chart_versions(session, research, current) if research else None
            if research and chart.id not in chart_versions:
                raise AppError(409, "RESEARCH_ANALYSIS_REQUIRED", "请先完成本轮分析或生成报告，再修改本轮图表")
            pinned = ctx.payload.get("chart_plan_version_id")
            if not pinned:
                pinned = chart_versions[chart.id] if research else chart.version_id
                _persist_payload(ctx, chart_plan_version_id=pinned)
        if plan["chart_mode"] == "data" and not ctx.payload.get("chart_data_confirmed"):
            wait_for_input(ctx, "chart_data_confirmation", "确认图表局部筛选后重新计算；项目范围保持不变", filters=plan["chart_filters"])
        require_execution(ctx, ["revise_chart"])
        ctx.payload = {**ctx.payload, "chart_id": chart.id, "base_version_id": pinned,
            "expected_current_version_id": pinned, "mode": plan["chart_mode"], "option": plan["chart_option"],
            "filters": plan["chart_filters"], "instruction": plan["reason"]}
        return run_activity(ctx, "revise_chart", "revise_chart", lambda: chart_service.revise_chart(ctx))
    raise AppError(422, "INVALID_RESEARCH_ACTION", "不支持此研究操作")
