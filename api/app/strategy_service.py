"""Persist evidence-checked agent research proposals as a new analysis version."""

from copy import deepcopy
import hashlib
import re
import unicodedata

from sqlalchemy import select

from app import agent_contracts
from app.db import session_scope
from app.errors import AppError
from app.models import AnalysisResult, Chart, Evidence, PatentApplication, SemanticMembership, new_id
from app.resource_service import owned


def _text(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def _metrics(text):
    matches = re.findall(r"\d+(?:\.\d+)?\s*(?:%|°c|毫秒|秒|伏|安培|次|小时|循环|(?:m|k|μ)?(?:s|v|a|w|hz)(?![a-z]))", _text(text))
    return {match.replace(" ", "") for match in matches}


def strategy_quotes(row):
    from patentcompass_core.semantics import _source_spans
    return {"ref-" + hashlib.sha256(f"{row.id}:{quote}".encode()).hexdigest()[:12]: quote
            for _, quote in _source_spans(row).values()}


def build_directions(session, analysis, proposals, agent_model, allow_mock=False, *, brief=""):
    rows = session.scalars(select(PatentApplication).where(PatentApplication.id.in_(analysis.patent_ids))).all()
    patents = {row.id: row for row in rows}
    result = []
    for index, proposal in enumerate(proposals):
        for term in re.findall(r'(?:删除|去掉|禁止使用|不要使用)\s*[“"]([^”"\n]+)[”"]', brief):
            if term in proposal.model_dump_json(exclude={"evidence", "comparisons"}):
                raise AppError(422, "STRATEGY_EXCLUDED_TEXT", f"方向 {index + 1} 仍包含要求删除的“{term}”，请按原文修正。")
        if proposal.basis == "mock" and not allow_mock:
            raise AppError(422, "MOCK_NOT_AUTHORIZED", "模拟方案需要明确允许，并且不能计入真实专利证据")
        if proposal.basis == "evidence" and not proposal.evidence:
            raise AppError(422, "STRATEGY_EVIDENCE_REQUIRED", "真实候选方向至少需要一条原文证据")
        if proposal.basis == "mock" and (proposal.evidence or proposal.comparisons):
            raise AppError(422, "MOCK_EVIDENCE_CONFLICT", "模拟方案不能附带伪装为真实支持的证据")
        evidence, comparisons = [], []
        support_ids = {item.application_id for item in proposal.evidence}
        if any(item.application_id in support_ids for item in proposal.comparisons):
            raise AppError(422, "STRATEGY_COMPARISON_OVERLAP", "同一方向的对照申请和支持申请需分开选取")
        for evidence_index, item in enumerate(proposal.evidence + proposal.comparisons):
            row = patents.get(str(item.application_id))
            quote = item.quote
            if row and quote.startswith("ref-"):
                quote = strategy_quotes(row).get(quote, "")
            if not row or not quote or _text(quote) not in _text(f"{row.title}\n{row.abstract}"):
                label = row.application_number if row else str(item.application_id)
                raise AppError(422, "STRATEGY_EVIDENCE_MISMATCH",
                    f"方向 {index + 1} 的证据 {evidence_index + 1}（{label}）未匹配原文。请读取该申请，优先选用该申请 quotes 中的片段编号，或复制标题或摘要连续原文。")
            entry = {"application_id": row.id, "application_number": row.application_number, "quote": quote}
            if item.application_id in support_ids:
                evidence.append(entry)
            else:
                comparisons.append({**entry, "title": row.title, "applicants": row.applicants})
        if comparisons and not all(any(row["application_number"] in proposal.technical_difference for row in group)
                                   for group in (evidence, comparisons)):
            left, right = evidence[0]["application_number"], comparisons[0]["application_number"]
            raise AppError(422, "STRATEGY_COMPARISON_REQUIRED",
                           f"方向 {index + 1} 的 technical_difference 需使用双方完整申请号。"
                           f"保留证据不变，对比支持申请 {left} 与对照申请 {right} 的具体技术特征，两个申请号都要原样写入。")
        if proposal.basis == "evidence":
            sources = _metrics(brief + " " + " ".join(row["quote"] for row in evidence + comparisons))
            for phase in proposal.phases:
                if extra := _metrics(phase.acceptance) - sources:
                    raise AppError(422, "STRATEGY_METRIC_UNVERIFIED",
                                   f"阶段“{phase.title}”的 {'、'.join(sorted(extra))} 缺少依据。删除所有无来源数字，"
                                   "用相同工况下相对基线的改善或退化作为验收条件。仅添加待测字样仍不合格。")
        supported = sorted({item["application_id"] for item in evidence})
        identifier = "strategy-" + hashlib.sha256((proposal.title + str(index)).encode()).hexdigest()[:16]
        phases = [{"id": f"{identifier}-phase-{i + 1}", "title": phase.title,
                   "actions": [{"id": f"{identifier}-{i}-{j}", "title": title, "owner": "待分配", "status": "pending"}
                               for j, title in enumerate(phase.actions)],
                   "conditions": [phase.acceptance], "deliverable": phase.deliverable, "acceptance": phase.acceptance}
                  for i, phase in enumerate(proposal.phases)]
        result.append({"id": identifier, "title": proposal.title, "description": proposal.description,
            "priority": f"P{min(index + 1, 3)}", "priority_reason": "Agent 建议的核查顺序，尚未验证商业价值或可专利性。",
            "basis": proposal.basis, "provenance": {"kind": proposal.basis, "agent_model": agent_model,
                "source_analysis_id": analysis.id, "label": "模拟方案（不计入真实专利证据）" if proposal.basis == "mock" else "原文支持的研究建议"},
            "support_count": len(supported), "supporting_application_ids": supported, "evidence": evidence,
            "goal_fit": proposal.goal_fit, "technical_difference": proposal.technical_difference,
            "evidence_gaps": proposal.evidence_gaps, "conditions": proposal.conditions,
            "risks": [{"id": f"{identifier}-risk-{i}", "title": text, "status": "pending_validation"} for i, text in enumerate(proposal.risks)],
            "phases": phases, "actions": [action for phase in phases for action in phase["actions"]],
            "counterexample_search": {"status": "completed" if comparisons else "not_performed",
                "results": comparisons, "interpretation": "仅供技术对照，竞争关系待核实。" if comparisons else "尚未核实对照申请。"},
            "external_validation": {"status": "not_performed", "reason": "待补充权利要求、法律状态、同族和外部检索；当前为研究建议。"}})
    return result


def persist_strategy(ctx):
    def persist():
        from app.agent_service import check_context
        from app.data_service import _analysis_result, _update_analysis_context
        with session_scope() as session:
            ctx.guard(session)
            check_context(session, ctx)
            base = owned(session, AnalysisResult, ctx.payload["analysis_id"])
            if base.project_id != ctx.project_id or base.scope_version_id != ctx.scope_version_id or base.dataset_version_ids != ctx.dataset_version_ids:
                raise AppError(409, "STRATEGY_CONTEXT_CHANGED", "方案的分析、范围和数据必须一致")
            proposals = [agent_contracts.StrategyDirection.model_validate(value) for value in ctx.payload["directions"]]
            from app.models import Message, ScopeVersion
            scope = session.get(ScopeVersion, base.scope_version_id)
            message = session.get(Message, ctx.payload["source_message_id"]) if ctx.payload.get("source_message_id") else None
            brief = " ".join(str(scope.content.get(k, "")) for k in ("goal", "need", "focus"))
            items = build_directions(session, base, proposals, ctx.payload["agent_model"],
                                     ctx.payload.get("allow_mock", False), brief=brief + (message.content if message else ""))
            views = deepcopy(base.views)
            revised = AnalysisResult(id=new_id(), project_id=ctx.project_id, run_id=ctx.run_id,
                scope_version_id=base.scope_version_id, dataset_version_ids=list(base.dataset_version_ids),
                patent_ids=list(base.patent_ids), summary=deepcopy(base.summary), views={}, revision_of_id=base.id)
            session.add(revised)
            session.flush()
            for row in session.scalars(select(SemanticMembership).where(SemanticMembership.analysis_id == base.id)):
                session.add(SemanticMembership(analysis_id=revised.id, application_id=row.application_id,
                    taxonomy_version=row.taxonomy_version, status=row.status, assignment=deepcopy(row.assignment)))
            chart_ids, evidence_ids = {}, {}
            for row in session.scalars(select(Chart).where(Chart.analysis_id == base.id)):
                copy = Chart(id=new_id(), project_id=ctx.project_id, analysis_id=revised.id, kind=row.kind,
                    option=deepcopy(row.option), data=deepcopy(row.data), provenance=deepcopy(row.provenance), selections=deepcopy(row.selections))
                session.add(copy)
                chart_ids[row.id] = copy.id
            for row in session.scalars(select(Evidence).where(Evidence.analysis_id == base.id)):
                content = deepcopy(row.content)
                if content.get("chart_id") in chart_ids:
                    content["chart_id"] = chart_ids[content["chart_id"]]
                copy = Evidence(id=new_id(), project_id=ctx.project_id, analysis_id=revised.id,
                    application_id=row.application_id, kind=row.kind, content=content)
                session.add(copy)
                evidence_ids[row.id] = copy.id
            for view in views.values():
                view["chart_ids"] = [chart_ids.get(value, value) for value in view.get("chart_ids", [])]
                view["evidence_ids"] = [evidence_ids.get(value, value) for value in view.get("evidence_ids", [])]
            strategy_evidence = []
            for item in items:
                row = Evidence(id=new_id(), project_id=ctx.project_id, analysis_id=revised.id, kind="research_strategy", content=item)
                session.add(row)
                strategy_evidence.append(row.id)
                for original in item["evidence"]:
                    patent = session.get(PatentApplication, original["application_id"])
                    row = Evidence(id=new_id(), project_id=ctx.project_id, analysis_id=revised.id,
                        application_id=patent.id, kind="patent", content={**original, "direction_id": item["id"], "title": patent.title,
                        "abstract": patent.abstract, "applicants": patent.applicants, "source_sheet": patent.source_sheet, "source_row": patent.source_row,
                        "dataset_version_id": patent.dataset_version_id})
                    session.add(row)
                    strategy_evidence.append(row.id)
            for name in ("opportunities", "roadmap"):
                views[name] = {"status": "ready", "data": {"items": items, "reason": None,
                    "coverage": {"basis": "selected_original_evidence", "total_count": len(base.patent_ids),
                                 "evidence_count": len({value for item in items for value in item["supporting_application_ids"]}),
                                 "mock_count": sum(item["basis"] == "mock" for item in items)},
                    "boundary": "候选方案基于核验原文整理，不等于全量语义分类或已证实技术空白。"},
                    "chart_ids": [], "evidence_ids": strategy_evidence}
            overview = views.get("overview", {}).get("data")
            if overview is not None:
                overview.update(directions=items, risks=[risk for item in items for risk in item["risks"]],
                    actions=[action for item in items for action in item["actions"]])
            revised.views = views
            _update_analysis_context(session, ctx, revised, expected_analysis_id=base.id)
            ctx.guard(session)
            session.flush()
            return _analysis_result(session, revised)
    result = ctx.step("persist_research_strategy", persist)
    ctx.emit("analysis.ready", result)
    return result
