"""Agent-authored outlines and sections use durable checkpoints, not a fixed report template."""
from copy import deepcopy
import hashlib
import json

from sqlalchemy import column, func, select, true
from sqlalchemy.dialects.postgresql import JSONB

from app.errors import AppError
from app.models import AnalysisResult, Evidence, PatentApplication, PatentPublication, Report, ResearchRun, RunStep
from app.resource_service import owned
from patentcompass_core.report_document import node_text, normalize_document, project_blocks, walk_nodes


def _draft(session, run_id, writing=False):
    run = owned(session, ResearchRun, run_id, lock=writing)
    if run.kind != "agent_report":
        raise AppError(422, "REPORT_DRAFT_REQUIRED", "请使用分节报告草稿任务")
    if writing and (run.status != "waiting_input" or run.cancellation_requested):
        raise AppError(409, "REPORT_DRAFT_CLOSED", "报告草稿已经关闭或进入发布阶段")
    return run


def _read_step(session, run, key, field=RunStep.result):
    return session.scalar(select(field).where(RunStep.run_id == run.id, RunStep.key == key,
                                              RunStep.status == "succeeded"))


def _base(basis):
    from app.chart_service import report_chart
    return {"schema_version": 2, "source": {key: value for key, value in basis.items()
            if key not in {"charts", "evidence", "representatives", "project_name"}},
            "evidence_snapshot": basis["evidence"], "representative_snapshot": basis["representatives"],
            "assets": {chart["id"] + ":" + chart["version_id"]: report_chart(chart) for chart in basis["charts"]}}


def _section_base(session, run, document):
    """Select only the referenced frozen assets, including from older, embedded drafts."""
    from app.chart_service import report_chart
    chart_ids, evidence_ids = set(), set()
    for node in walk_nodes(document):
        attrs = node.get("attrs", {})
        if node["type"] == "reportChart":
            chart_ids.add(attrs.get("chart_id"))
        elif node["type"] == "citation" and attrs["kind"] == "patent":
            evidence_ids.add(attrs["source_id"])

    def matching(field, ids):
        if not ids:
            return []
        items = func.jsonb_array_elements(RunStep.result[field]).table_valued(column("value", JSONB))
        return session.scalars(select(items.c.value).select_from(RunStep).join(items, true()).where(
            RunStep.run_id == run.id, RunStep.key == "report_basis", RunStep.status == "succeeded",
            items.c.value["id"].astext.in_(ids))).all()

    return {"schema_version": 2, "evidence_snapshot": matching("evidence", evidence_ids),
            "assets": {c["id"] + ":" + c["version_id"]: report_chart(c) for c in matching("charts", chart_ids)}}


def compact_section(value):
    """Keep fixed totals and chart versions without replaying duplicate rankings."""
    result = deepcopy(value)
    facts = result.get("facts")
    if not isinstance(facts, dict):
        return result
    coverage = dict(facts.get("ranking_coverage", {}))
    for key, rows in facts.get("summary", {}).items():
        if isinstance(rows, list) and len(rows) > 30:
            coverage[key] = {"returned_groups": 30, "total_groups": len(rows), "truncated": True}
            facts["summary"][key] = rows[:30]
    if coverage:
        facts["ranking_coverage"] = coverage
        facts["detail_hint"] = "排名仅展示前30组，统计总数保持完整；需要详细分布时读取对应分析视图。"
    for chart in facts.get("charts", []):
        data = chart.get("data", {})
        if "rows" in data and "all_rows" in data:
            data["total_groups"] = len(data.pop("all_rows"))
    return result


def publication_receipt(value):
    """Verify a just-published version without replaying its full asset snapshot."""
    if value.get("content_summary_only"):
        return deepcopy(value)
    content = value.get("content")
    if not isinstance(content, dict):
        return value
    nodes = content.get("document", {}).get("content", [])
    return {**{key: deepcopy(item) for key, item in value.items() if key != "content"},
        "content_summary_only": True,
        "content": {"title": content.get("title"), "schema_version": content.get("schema_version"),
            "block_count": len(content.get("blocks", [])), "chart_count": len(value.get("chart_ids", [])),
            "headings": [{"level": node.get("attrs", {}).get("level"), "text": node_text(node)}
                         for node in nodes if node.get("type") == "heading"]},
        "detail_hint": "完整正文、图形和来源已保存在该不可变版本；此回执仅核对发布结果。"}


def progress(session, run):
    from app.agent_service import _step_rows
    outline = _read_step(session, run, "report_outline") or {}
    sections = outline.get("sections", [])
    keys = set(_step_rows(session, run, "report_section_", keys_only=True).scalars())
    completed = [section["id"] for section in sections if "report_section_" + section["id"] in keys]
    next_section = next((section for section in sections if section["id"] not in completed), {})
    return {"run_id": run.id, "status": run.status, "title": outline.get("title"), "sections": sections,
            "completed_sections": completed, "completed_count": len(completed), "total_count": len(sections),
            "next_section_id": next_section.get("id"), "next_section_title": next_section.get("title"),
            "phase": "saving" if next_section else "publishing" if sections else "outline"}


def include_applications(session, analysis, selected):
    """Promote inspected rows to citable evidence without changing an older snapshot."""
    ids = list(dict.fromkeys(str(value) for value in selected))
    if not ids:
        return
    if not set(ids) <= set(analysis.patent_ids):
        raise AppError(409, "EVIDENCE_SNAPSHOT_MISMATCH", "精读申请必须全部属于本次分析")
    session.scalar(select(AnalysisResult.id).where(AnalysisResult.id == analysis.id).with_for_update())
    existing = set(session.scalars(select(Evidence.application_id).where(Evidence.analysis_id == analysis.id,
        Evidence.kind == "patent", Evidence.application_id.in_(ids))))
    missing = set(ids) - existing
    rows = session.scalars(select(PatentApplication).where(PatentApplication.id.in_(missing),
        PatentApplication.dataset_version_id.in_(analysis.dataset_version_ids))).all()
    if len(rows) != len(missing):
        raise AppError(409, "EVIDENCE_SNAPSHOT_MISMATCH", "精读申请与数据版本不一致")
    publications = {}
    for key, number in session.execute(select(PatentPublication.application_id, PatentPublication.publication_number)
            .where(PatentPublication.application_id.in_(missing)).order_by(PatentPublication.publication_number)):
        publications.setdefault(key, []).append(number)
    for row in rows:
        session.add(Evidence(project_id=analysis.project_id, analysis_id=analysis.id, application_id=row.id, kind="patent",
            content={"application_id": row.id, "application_number": row.application_number, "title": row.title,
                     "publication_numbers": publications.get(row.id, []), "abstract": row.abstract,
                     "applicants": row.applicants, "source_sheet": row.source_sheet, "source_row": row.source_row,
                     "dataset_version_id": row.dataset_version_id}))
    session.flush()


def start(session, project, research, context, request):
    from app.agent_service import _expected, _ready, _save_step
    from app.jobs import create_run
    from app.report_service import load_snapshot
    _expected(context, request.expected_revision)
    _ready(session, context)
    if not research:
        raise AppError(422, "RESEARCH_TARGET_REQUIRED", "完整报告需要明确所属研究")
    report = session.get(Report, research.report_id)
    if (research.current_revision_id != (str(request.expected_current_version_id) if request.expected_current_version_id else None)
            or report.current_version_id != (str(request.expected_adopted_version_id) if request.expected_adopted_version_id else None)):
        raise AppError(409, "REPORT_VERSION_CONFLICT", "报告版本已变化，请重新核对")
    analysis = owned(session, AnalysisResult, request.analysis_id)
    if (analysis.project_id != project.id or analysis.scope_version_id != context["scope_version_id"]
            or analysis.dataset_version_ids != context["dataset_version_ids"]):
        raise AppError(409, "ANALYSIS_SNAPSHOT_MISMATCH", "分析与本轮范围或数据不一致")
    run = create_run(session, "agent_report", project, {"research_id": research.id, "analysis_id": analysis.id,
        "external_agent": True, "expected_revision": context["revision"], "expected_analysis_id": analysis.id,
        "expected_current_version_id": research.current_revision_id, "expected_adopted_version_id": report.current_version_id})
    plans = (analysis.views.get("roadmap", {}).get("data") or {}).get("items", [])
    plan_sources = [key for plan in plans if plan.get("basis") != "mock"
                    for key in (plan.get("supporting_application_ids", [])[:2] +
                                [row["application_id"] for row in plan.get("counterexample_search", {}).get("results", [])[:2]])]
    include_applications(session, analysis, [*request.evidence_application_ids, *plan_sources])
    snapshot = load_snapshot(session, run, pin_charts=True)
    if request.evidence_application_ids:
        by_id = {item["application_id"]: item["content"] for item in snapshot["evidence"] if item["kind"] == "patent"}
        snapshot["representatives"] = [by_id[str(value)] for value in dict.fromkeys(request.evidence_application_ids)]
    _save_step(session, run, "report_basis", snapshot)
    run.payload = {**run.payload, "report_target": {"report_id": report.id, "research_id": research.id,
        "expected_current_version_id": research.current_revision_id, "expected_research_revision": research.revision,
        "expected_adopted_version_id": report.current_version_id}}
    run.status, run.dispatch_pending = "waiting_input", False
    run.input_request = {"id": run.id, "kind": "agent_report", "internal": True, "prompt": "由 Agent 按大纲分节撰写，无需用户逐节确认"}
    return {**progress(session, run), "analysis_id": analysis.id}


def step(session, name, request):
    from app.agent_service import _save_step
    from app.jobs import emit_event
    run = _draft(session, request.run_id, writing=name != "get_report_section")
    if name == "submit_report_outline":
        _save_step(session, run, "report_outline", {"title": request.title,
            "sections": [section.model_dump() for section in request.sections]})
    else:
        receipt = progress(session, run)
        if not receipt["sections"]:
            raise AppError(409, "REPORT_OUTLINE_REQUIRED", "请先提交报告标题和动态大纲")
        section_id = getattr(request, "section_id", None) or receipt["next_section_id"]
        section = next((item for item in receipt["sections"] if item["id"] == section_id), None)
        if name == "get_report_section":
            if not section:
                return receipt
            from app.chart_service import expand_report_content
            fields = ("summary", "scope", "sources", "charts")
            basis = session.execute(select(*(RunStep.result[key].label(key) for key in fields)).where(
                RunStep.run_id == run.id, RunStep.key == "report_basis", RunStep.status == "succeeded")).mappings().one()
            views = func.jsonb_each(RunStep.result["views"]).table_valued("key", column("value", JSONB))
            statuses = session.execute(select(views.c.key, views.c.value["status"].astext)
                .select_from(RunStep).join(views, true()).where(RunStep.run_id == run.id,
                    RunStep.key == "report_basis", RunStep.status == "succeeded"))
            saved = _read_step(session, run, "report_section_" + section_id)
            if saved and "blocks" not in saved["content"]:
                content = saved["content"]
                content["blocks"] = project_blocks(content["document"], content["assets"])
                saved["content"] = expand_report_content(session, run.project_id, content)
            summaries = dict(session.execute(select(RunStep.key, RunStep.result["summary"].astext).where(
                RunStep.run_id == run.id, RunStep.key.startswith("report_section_", autoescape=True),
                RunStep.status == "succeeded")).all())
            return compact_section({**receipt, "section": section,
                "saved_content": saved,
                "facts": {"analysis_id": run.payload["analysis_id"], "summary": basis["summary"], "scope": basis["scope"],
                          "available_views": {key: {"status": status} for key, status in statuses},
                          "sources": basis["sources"], "charts": [{"id": chart["id"], "version_id": chart["version_id"],
                              "kind": chart["kind"], "data": chart["data"]} for chart in basis["charts"]]},
                "previous_sections": [{"id": item["id"], "summary": summaries["report_section_" + item["id"]]}
                                      for item in receipt["sections"] if "report_section_" + item["id"] in summaries]})
        if name == "submit_report_section":
            if not section:
                raise AppError(404, "REPORT_SECTION_NOT_FOUND", "章节不属于本次报告大纲")
            fingerprint = hashlib.sha256(json.dumps(request.nodes, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if section_id in receipt["completed_sections"]:
                previous = _read_step(session, run, "report_section_" + section_id, RunStep.result["input_sha256"].astext)
                if previous != fingerprint:
                    raise AppError(409, "REPORT_SECTION_CONFLICT", "已保存章节不能覆盖；请完成报告后通过版本修改")
                return receipt
            document = {"type": "doc", "content": [
                {"type": "reportTitle", "attrs": {"id": "report-title"}, "content": [{"type": "text", "text": receipt["title"]}]},
                {"type": "heading", "attrs": {"id": "section-" + section_id, "level": section["level"]},
                 "content": [{"type": "text", "text": section["title"]}]}, *request.nodes]}
            from app.report_document_service import resolve_document
            namespace = run.id + ":" + section_id
            document = normalize_document(document, namespace)
            content = resolve_document(session, run.project_id, document, base=_section_base(session, run, document),
                                       analysis_id=run.payload["analysis_id"], namespace=namespace, allow_new_charts=False)
            content = {key: value for key, value in content.items() if key not in {"blocks", "source", "evidence_snapshot", "representative_snapshot"}}
            _save_step(session, run, "report_section_" + section_id, {"content": content, "input_sha256": fingerprint,
                "summary": " ".join(node_text(node) for node in content["document"]["content"][2:])[:800]})
        elif name == "finish_report_draft":
            if receipt["completed_count"] != receipt["total_count"]:
                raise AppError(409, "REPORT_SECTIONS_INCOMPLETE", "请先提交大纲中全部章节", receipt)
            run.status, run.dispatch_pending, run.input_request = "queued", True, None
        else:
            raise AppError(422, "UNKNOWN_REPORT_STEP", "不支持的报告草稿操作")
    result = progress(session, run)
    emit_event(session, run.id, "report.progress", {key: value for key, value in result.items() if key != "sections"})
    if run.payload.get("parent_run_id"):
        parent = session.get(ResearchRun, run.payload["parent_run_id"])
        if parent and parent.project_id == run.project_id and parent.status == "running":
            emit_event(session, parent.id, "report.progress", {key: result[key] for key in
                ("run_id", "phase", "completed_count", "total_count", "next_section_id", "next_section_title", "title")})
    return result


def publish(ctx):
    from app.agent_service import check_context
    from app.db import session_scope
    from app.report_service import _complete_candidate, _saved_version
    previous = _saved_version(ctx)
    if previous:
        return previous
    with session_scope() as session:
        run = ctx.guard(session)
        check_context(session, ctx)
        receipt = progress(session, run)
        if not receipt["sections"] or receipt["completed_count"] != receipt["total_count"]:
            raise AppError(409, "REPORT_SECTIONS_INCOMPLETE", "报告尚未完成全部章节")
        # Legacy checkpoints can embed megabytes of chart data twice. Fetch just
        # the canonical nodes and frozen references, in the original outline order.
        base = _base(_read_step(session, run, "report_basis"))
        document = {"type": "doc", "content": []}
        base["source_references"] = []
        part = RunStep.result["content"]
        for section in receipt["sections"]:
            key = "report_section_" + section["id"]
            nodes, refs = session.execute(select(part["document"], part["source_references"]).where(
                RunStep.run_id == run.id, RunStep.key == key, RunStep.status == "succeeded")).one()
            document["content"].extend(nodes["content"][1:] if document["content"] else nodes["content"])
            base["source_references"].extend(refs or [])
            for node in walk_nodes(nodes):
                if node["type"] in {"reportDiagram", "reportImage"}:
                    asset_id = node["attrs"]["asset_id"]
                    base["assets"][asset_id] = _read_step(session, run, key, part["assets"][asset_id])
        from patentcompass_core.reports import NAVIGATION_REPORT_LAYOUT
        base["layout"] = deepcopy(NAVIGATION_REPORT_LAYOUT)
        if run.payload.get("study"):
            base["source"]["study"] = run.payload["study"]
        from app.report_document_service import resolve_document
        content = resolve_document(session, ctx.project_id, document, base=base, analysis_id=ctx.payload["analysis_id"],
                                   namespace=ctx.run_id, allow_new_charts=False)
        candidate = {**run.payload["report_target"], "content": content, "analysis_id": ctx.payload["analysis_id"],
            "scope_version_id": ctx.scope_version_id, "dataset_version_ids": list(ctx.dataset_version_ids),
            "conversation_id": ctx.payload.get("conversation_id"), "source_message_id": ctx.payload.get("source_message_id"),
            "instruction": "按动态大纲分节撰写导航报告", "summary": "完成动态导航报告及固定来源与图形校验", "change_kind": "generate"}
    return _complete_candidate(ctx, "report_candidate", candidate)
