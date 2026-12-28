from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import agent_contracts, agent_runtime, chart_service, data_service, model_provider, research_service, strategy_service
from app.errors import AppError
from app.models import AnalysisResult, Chart, DatasetVersion, Evidence, PatentApplication, Report, ResearchRun, ScopeVersion
from patentcompass_core.reports import build_report_content
from test_portable_agent import source, call, complete, context, start, submit_all
from test_agent_runtime import client, _plan, _qa, _run_message


def proposal(patent):
    return {"title": "视觉辅助移动平台着陆", "description": "验证视觉观测与移动平台着陆控制的适配边界。",
        "evidence": [{"application_id": patent.id, "quote": patent.abstract}],
        "risks": ["摘要不足以判断权利要求保护范围"], "conditions": ["核对原文和完整权利要求"],
        "phases": [{"title": "证据核查", "actions": ["核对原文和申请主体"], "deliverable": "可追溯证据表", "acceptance": "每条证据可定位到原始行"},
                   {"title": "方案验证", "actions": ["比较视觉方案与现有控制方法"], "deliverable": "验证方案及补检清单", "acceptance": "形成待验证指标及失败条件"}]}


def test_original_agent_saves_strategy_without_reclassifying_or_changing_statistics(client, db_session, source, context_factory, monkeypatch):
    base_result = data_service.analyze(context_factory(source))
    base = db_session.get(AnalysisResult, base_result["analysis_id"])
    old_views, old_summary = deepcopy(base.views), deepcopy(base.summary)
    baseline_report = build_report_content({"project_name": source.name, "analysis_id": base.id, "scope": {}, "summary": base.summary,
        "views": base.views, "sources": [], "charts": [], "evidence": [], "representatives": []})
    assert baseline_report["blocks"]  # Statistical-only historical snapshots keep exporting before any strategy exists.
    patent = db_session.scalar(select(PatentApplication).where(PatentApplication.id.in_(base.patent_ids)))

    def script():
        yield "load_agent_skill", {"name": "patent-research-strategy"}
        yield "prepare_agent_action", _plan("analyze", semantic_mode="off", research_intent="continue")
        context = yield "get_agent_context", {"request": {"project_id": source.id}}
        task = yield "save_research_strategy", {"request": {"project_id": source.id,
            "expected_revision": context["context"]["revision"], "analysis_id": base.id,
            "agent_model": "controlled-host", "directions": [proposal(patent)]}, "idempotency_key": "strategy"}
        assert "error" not in task, task
        result = yield "get_run", {"run_id": task["run_id"]}
        assert result["status"] == "succeeded", result
        return "候选方向和阶段路线已保存，真实统计保持不变。"

    sent, state, director, confirmations = _run_message(client, source, None, "完善候选和路线图，不重新分类", monkeypatch, script())
    assert confirmations == 0
    revised = db_session.get(AnalysisResult, state["result"]["analysis_id"])
    assert revised.id != base.id and revised.revision_of_id == base.id
    assert revised.summary == old_summary and base.views == old_views
    from app.exploration import analysis_choices
    db_session.refresh(source)
    choices = analysis_choices(db_session, source, None)["choices"]
    assert [(c["stage"], c["result_version"]) for c in choices] == [("strategy", 2), ("statistics", 1)]
    original_run = db_session.get(ResearchRun, base.run_id)
    strategy_run = db_session.get(ResearchRun, revised.run_id)
    original_run.payload = {**original_run.payload, "parent_run_id": strategy_run.payload["parent_run_id"]}
    db_session.flush()
    choices = analysis_choices(db_session, source, None)["choices"]
    assert [c["result_version"] for c in choices] == [1, None]
    db_session.expire(revised)
    assert revised.views["opportunities"]["status"] == revised.views["roadmap"]["status"] == "ready"
    item = revised.views["roadmap"]["data"]["items"][0]
    assert item["support_count"] == 1 and len(item["phases"]) == 2
    assert revised.views["technology"]["data"]["classification"] == "IPC"
    originals = list(db_session.scalars(select(Chart).where(Chart.analysis_id == base.id)))
    copies = list(db_session.scalars(select(Chart).where(Chart.analysis_id == revised.id)))
    assert len(copies) == len(originals) > 0
    assert {row.kind: row.data for row in copies} == {row.kind: row.data for row in originals}
    chart_ids = {row.id: next(copy.id for copy in copies if copy.kind == row.kind) for row in originals}
    for old_id, new_id in zip(old_views["overview"]["evidence_ids"], revised.views["overview"]["evidence_ids"], strict=True):
        original = db_session.get(Evidence, old_id)
        copied = db_session.get(Evidence, new_id)
        content = deepcopy(original.content)
        if content.get("chart_id") in chart_ids:
            content["chart_id"] = chart_ids[content["chart_id"]]
        assert copied.id != original.id and copied.analysis_id == revised.id
        assert (copied.application_id, copied.kind, copied.content) == (original.application_id, original.kind, content)
    evidence = [{"id": row.id, "application_id": row.application_id, "content": row.content} for row in db_session.scalars(select(Evidence).where(Evidence.analysis_id == revised.id))]
    cited = next(row["content"] for row in evidence if row["content"].get("direction_id") == item["id"])
    assert cited["abstract"] == patent.abstract and cited["applicants"] == patent.applicants
    content = build_report_content({"project_name": source.name, "analysis_id": revised.id, "scope": {}, "summary": revised.summary,
        "views": revised.views, "sources": [], "charts": [], "evidence": evidence, "representatives": []})
    text = "\n".join(block.get("text", "") for block in content["blocks"])
    for expected in ["候选研究方向", "布局与路线图", "阶段交付物", "验收条件", patent.application_number]:
        assert expected in text


def test_strategy_rejects_wrong_quotes_and_foreign_ids_and_marks_authorized_mock(db_session, source, context_factory):
    result = data_service.analyze(context_factory(source))
    analysis = db_session.get(AnalysisResult, result["analysis_id"])
    patent = db_session.scalar(select(PatentApplication).where(PatentApplication.id.in_(analysis.patent_ids)))
    invalid = proposal(patent)
    invalid["evidence"][0]["quote"] = "invented evidence that does not occur in the original"
    with pytest.raises(AppError, match="原文"):
        strategy_service.build_directions(db_session, analysis, [agent_contracts.StrategyDirection.model_validate(invalid)], "model")
    invalid["evidence"][0]["application_id"] = "00000000-0000-0000-0000-000000000001"
    with pytest.raises(AppError):
        strategy_service.build_directions(db_session, analysis, [agent_contracts.StrategyDirection.model_validate(invalid)], "model")
    mock = proposal(patent)
    mock.update(basis="mock", evidence=[])
    parsed = agent_contracts.StrategyDirection.model_validate(mock)
    with pytest.raises(AppError) as error:
        strategy_service.build_directions(db_session, analysis, [parsed], "model")
    assert error.value.code == "MOCK_NOT_AUTHORIZED"
    saved = strategy_service.build_directions(db_session, analysis, [parsed], "model", allow_mock=True)[0]
    assert saved["support_count"] == 0 and saved["supporting_application_ids"] == []
    assert "模拟" in saved["provenance"]["label"]


def test_strategy_preserves_semantic_memberships_for_chart_data_edits(db_session, source, context_factory):
    from app.analysis_read import materialize_semantic_view, normalized_membership_ids
    from app.report_service import load_snapshot

    task = start(db_session, source)
    analysis = complete(db_session, submit_all(db_session, task))
    base = db_session.get(AnalysisResult, analysis["analysis_id"])
    patent = db_session.get(PatentApplication, base.patent_ids[0])
    task = call(db_session, "save_research_strategy", {"project_id": source.id,
        "expected_revision": context(db_session, source)["revision"], "analysis_id": base.id,
        "agent_model": "controlled-host", "directions": [proposal(patent)]})
    saved = complete(db_session, task)
    revised = db_session.get(AnalysisResult, saved["analysis_id"])
    original = base.views["technology"]
    copied = revised.views["technology"]
    assert normalized_membership_ids(original) and normalized_membership_ids(copied) == normalized_membership_ids(original)
    old_details = materialize_semantic_view(db_session, base.id, original, base.dataset_version_ids)
    new_details = materialize_semantic_view(db_session, revised.id, copied, revised.dataset_version_ids)
    assert new_details["data"] == old_details["data"]
    frozen = load_snapshot(db_session, context_factory(source, "generate_report", {"analysis_id": revised.id}))
    assert frozen["views"]["technology"] == new_details
    assert normalized_membership_ids(frozen["views"]["technology"]) is None
    assert len(frozen["evidence"]) == len(list(db_session.scalars(select(Evidence.id).where(Evidence.analysis_id == revised.id))))
    chart = db_session.scalar(select(Chart).where(Chart.analysis_id == saved["analysis_id"], Chart.kind == "methods"))
    snapshot = chart_service.snapshot(db_session, chart)
    recomputed = chart_service._recount(db_session, chart, snapshot, {})
    assert recomputed["data"]["rows"] == snapshot["data"]["rows"]
    assert recomputed["data"]["rows"][0]["count"] == 2


@pytest.mark.parametrize("existing_analysis", [False, True])
@pytest.mark.parametrize("bound_research", [False, True])
def test_generate_strategy_uses_recent_patents_and_goal_without_full_classification(
        client, db_session, source, context_factory, monkeypatch, existing_analysis, bound_research):
    scope = db_session.get(ScopeVersion, source.scope_version_id)
    scope.content = {**scope.content, "goal": "进入无人机行业", "focus": "移动平台着陆"}
    db_session.flush()
    if existing_analysis:
        data_service.analyze(context_factory(source))
        db_session.expire(source)
    research = None
    if bound_research:
        report = Report(project_id=source.id)
        db_session.add(report)
        db_session.flush()
        research = research_service.create_draft(db_session, report, None)
        db_session.flush()
    _, searched, _, _ = _run_message(client, source, research.main_conversation_id if research else None,
        "检索移动平台着陆专利", monkeypatch, _qa(source))

    def route(messages, tools=None):
        assert json.loads(messages[-1]["content"])["routing"] == "conversation-turn-v1"
        return {"content": json.dumps({"mode": "execute", "action": "analyze", "analysis_mode": "strategy"})}

    monkeypatch.setattr(model_provider, "chat", route)
    selected = []

    def script():
        yield "load_agent_skill", {"name": "patent-research-strategy"}
        prepared = yield "prepare_agent_action", _plan("analyze", semantic_mode="full")
        assert "error" not in prepared, prepared
        assert prepared["plan"]["analysis_mode"] == "strategy"
        assert prepared["plan"]["semantic_mode"] == "off"
        assert prepared["context"]["scope"]["goal"] == "进入无人机行业"
        patents = prepared["context"]["recent_patents"]
        assert patents and all(p["dataset_version_id"] == source.dataset_version_id for p in patents)
        selected.append(patents[0]["id"])
        target = {"project_id": source.id, **({"research_id": research.id} if research else {})}
        value = yield "get_agent_context", {"request": target}
        assert "error" not in value, value
        if not existing_analysis:
            assert value["context"]["analysis_id"] is None
            task = yield "start_agent_task", {"request": {**target,
                "expected_revision": value["context"]["revision"], "action": "analyze"}, "idempotency_key": "statistics"}
            done = yield "get_run", {"run_id": task["run_id"]}
            assert done["status"] == "succeeded", done
            incomplete = yield "finish_execution", {}
            assert incomplete["error"]["code"] == "AGENT_RESULT_INCOMPLETE"
            value = yield "get_agent_context", {"request": target}
        patent = db_session.get(PatentApplication, patents[0]["id"])
        yield "load_agent_skill", {"name": "patent-evidence-qa"}
        original = yield "get_patent", {"request": {"patent_id": patent.id}}
        assert "error" not in original and original["abstract"] == patent.abstract, original
        task = yield "save_research_strategy", {"request": {**target,
            "expected_revision": value["context"]["revision"], "analysis_id": value["context"]["analysis_id"],
            "agent_model": "controlled-host", "directions": [proposal(patent)]}, "idempotency_key": "strategy"}
        done = yield "get_run", {"run_id": task["run_id"]}
        assert done["status"] == "succeeded", done
        return "已根据检索专利、行业进入目标和范围保存候选方向与路线图。"

    sent, state, director, confirmations = _run_message(client, source, searched["result"]["conversation_id"],
        "根据刚检索的专利和研究目标生成候选方向、布局与路线图，保存到页面", monkeypatch, script())
    assert confirmations == 0
    parent = db_session.get(ResearchRun, sent["run_id"])
    assert parent.payload["semantic_mode"] == "off"
    assert not list(db_session.scalars(select(ResearchRun).where(ResearchRun.kind == "agent_analysis",
        ResearchRun.payload["parent_run_id"].astext == parent.id)))
    for view in ("opportunities", "roadmap"):
        saved = client.get(f"/api/projects/{source.id}/analysis?view={view}" +
            (f"&research_id={research.id}" if research else "")).json()
        assert saved["analysis_id"] == state["result"]["analysis_id"]
        assert saved["data"]["status"] == "ready" and saved["data"]["data"]["items"]
        assert saved["data"]["data"]["items"][0]["evidence"][0]["application_id"] == selected[0]


def test_strategy_cannot_finish_with_only_a_statistics_artifact():
    ctx = SimpleNamespace(payload={"plan": {"action": "analyze", "analysis_mode": "strategy"}})
    with pytest.raises(AppError) as error:
        agent_runtime._check_ready(ctx, {"artifacts": {"analysis_id": "statistics"}, "progress": {}})
    assert error.value.code == "AGENT_RESULT_INCOMPLETE"


def test_strategy_patent_reads_reject_other_dataset_versions(db_session, source, context_factory):
    version = db_session.get(DatasetVersion, source.dataset_version_id)
    other = DatasetVersion(dataset_id=version.dataset_id, source_file_id=version.source_file_id, status="ready")
    db_session.add(other)
    db_session.flush()
    original = db_session.scalar(select(PatentApplication).where(PatentApplication.dataset_version_id == version.id))
    patent = PatentApplication(dataset_version_id=other.id, application_number="OTHER", application_date=original.application_date,
        title="Other patent", abstract="Other evidence", source_sheet="Other", source_row=2)
    db_session.add(patent)
    db_session.flush()
    ctx = context_factory(source, "auto", {"plan": {"action": "analyze", "analysis_mode": "strategy"}})
    with pytest.raises(AppError) as error:
        agent_runtime._scope_tool(ctx, {"skills": {"patent-evidence-qa": {}}, "children": []},
            "get_patent", {"request": {"patent_id": patent.id}})
    assert error.value.code == "PATENT_NOT_FOUND"


def test_grounded_comparison_is_separate_and_cited_in_layout(db_session, source, context_factory):
    from app.navigation_writer import layout_nodes
    from app.agent_contracts import StrategyDirection

    base = db_session.get(AnalysisResult, data_service.analyze(context_factory(source))["analysis_id"])
    a, b = db_session.scalars(select(PatentApplication).where(PatentApplication.id.in_(base.patent_ids))).all()
    value = StrategyDirection.model_validate({**proposal(a), "goal_fit": "对比移动平台着陆",
        "technical_difference": f"{a.application_number} 与 {b.application_number} 的摘要不足以区分两种控制方式", "evidence_gaps": ["缺少定位误差"],
        "comparisons": [{"application_id": b.id, "quote": b.abstract}]})
    item = strategy_service.build_directions(db_session, base, [value], "controlled")[0]
    assert item["supporting_application_ids"] == [a.id]
    item["counterexample_search"]["results"] *= 2
    nodes = layout_nodes({"views": {"roadmap": {"data": {"items": [item]}}},
        "evidence": [{"kind": "patent", "id": p.id, "application_id": p.id,
                      "content": {"application_number": p.application_number, "abstract": p.abstract}} for p in (a, b)]})
    assert nodes[0]["content"][-1]["attrs"]["source_id"] == a.id
    assert [ref["attrs"]["source_id"] for ref in nodes[2]["content"][1:]] == [a.id, b.id]
    assert nodes[3]["content"][-1]["attrs"]["source_id"] == b.id
    assert nodes[3]["content"][0]["text"].count("摘要摘录") == 1
    assert b.abstract in nodes[3]["content"][0]["text"]
    assert "核对原文和申请主体" in str(nodes[4:6])
    assert "核对原文和完整权利要求" in nodes[-2]["content"][0]["text"]
    assert "缺少定位误差" in nodes[-1]["content"][0]["text"]
    with pytest.raises(AppError) as error:
        strategy_service.build_directions(db_session, base, [value], "controlled", brief="请删除“控制方式”")
    assert error.value.code == "STRATEGY_EXCLUDED_TEXT"
    with pytest.raises(AppError) as error:
        strategy_service.build_directions(db_session, base, [value.model_copy(update={"technical_difference": a.application_number})], "controlled")
    assert error.value.code == "STRATEGY_COMPARISON_REQUIRED"
    value.phases[0].acceptance = "切换延迟小于10ms才通过"
    with pytest.raises(AppError) as error:
        strategy_service.build_directions(db_session, base, [value], "controlled")
    assert error.value.code == "STRATEGY_METRIC_UNVERIFIED"
    assert strategy_service.build_directions(db_session, base, [value], "controlled", brief="目标为10 ms")
    value.phases[0].acceptance = "核实切换延迟"
    ref, original = next(iter(strategy_service.strategy_quotes(b).items()))
    value.comparisons[0].quote = ref
    checked = strategy_service.build_directions(db_session, base, [value], "controlled")[0]
    assert checked["counterexample_search"]["results"][0]["quote"] == original
    value.comparisons[0].quote = next(iter(strategy_service.strategy_quotes(a)))
    with pytest.raises(AppError) as error:
        strategy_service.build_directions(db_session, base, [value], "controlled")
    assert error.value.code == "STRATEGY_EVIDENCE_MISMATCH"
    value.comparisons[0].quote = "fabricated quote"
    with pytest.raises(AppError) as error:
        strategy_service.build_directions(db_session, base, [value], "controlled")
    assert error.value.code == "STRATEGY_EVIDENCE_MISMATCH"
