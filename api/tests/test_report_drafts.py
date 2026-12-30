"""Dynamic reports are authored through the actual shared Agent tool loop."""
from copy import deepcopy
import json

import pytest
from sqlalchemy import select

from app import jobs, model_provider, tool_service
from app.errors import AppError
from app.models import ReportVersion, ResearchRun, RunStep
from test_agent_runtime import client, _plan, _run_message
from test_reports import report_analysis


def test_full_document_revision_is_atomic_and_keeps_frozen_sources(client, db_session, project, context_factory, report_analysis):
    from app.report_service import generate_report
    from patentcompass_core.report_document import from_legacy
    first = generate_report(context_factory(project, "generate_report", {"analysis_id": report_analysis.id}))
    original = db_session.get(ReportVersion, first["report_version_id"])
    frozen = deepcopy(original.content)
    document, _ = from_legacy(frozen)
    document["content"][0]["content"] = [{"type": "text", "text": "整篇编辑的新标题"}]
    document["content"].extend([paragraph(f"连续编辑新增正文 {index}") for index in range(110)])
    body = {"base_version_id": original.id, "expected_current_version_id": original.id, "document": document}
    response = client.post(f"/api/reports/{original.report_id}/revisions", json=body, headers={"Idempotency-Key": "whole-document"})
    assert response.status_code == 202, response.text
    jobs.execute_run(response.json()["run_id"])
    db_session.expire_all()
    run = db_session.get(ResearchRun, response.json()["run_id"])
    assert run.status == "succeeded", run.error
    revised = db_session.get(ReportVersion, run.result["report_version_id"])
    assert revised.parent_id == original.id
    assert revised.content["schema_version"] == 2 and revised.content["title"] == "整篇编辑的新标题"
    assert len(revised.content["blocks"]) > 110
    assert revised.content["source"] == frozen["source"]
    assert db_session.get(ReportVersion, original.id).content == frozen
    conflict = client.post(f"/api/reports/{original.report_id}/revisions", json=body, headers={"Idempotency-Key": "stale-document"})
    assert conflict.status_code == 409


def paragraph(text):
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def start_draft(session, project):
    research = tool_service.invoke(session, "create_agent_research", {"request": {
        "project_id": project.id, "expected_adopted_version_id": None}, "idempotency_key": "research"})
    task = tool_service.invoke(session, "start_report_draft", {"request": {
        "project_id": project.id, "research_id": research["research_id"], "analysis_id": project.current_analysis_id,
        "expected_revision": research["context"]["revision"], "expected_current_version_id": None,
        "expected_adopted_version_id": None}, "idempotency_key": "draft"})
    return task


def test_report_outline_sections_and_publication_run_without_user_confirmation(client, db_session, project, report_analysis, monkeypatch):
    def script():
        yield "load_agent_skill", {"name": "patent-navigation-report"}
        prepared = yield "prepare_agent_action", _plan("generate_report", research_intent="new", semantic_mode="off")
        research_id = prepared["context"]["research_id"]
        value = yield "get_agent_context", {"request": {"project_id": project.id, "research_id": research_id}}
        context = value["context"]
        task = yield "start_report_draft", {"request": {"project_id": project.id, "research_id": research_id,
            "analysis_id": context["analysis_id"], "expected_revision": context["revision"],
            "expected_current_version_id": context["current_revision_id"], "expected_adopted_version_id": value["adopted_report_version_id"]},
            "idempotency_key": "draft"}
        assert "error" not in task, task
        sections = [{"id": "evidence", "title": "视觉降落证据与研究方法"}, {"id": "path", "title": "验证路径与布局建议"}]
        value = yield "submit_report_outline", {"request": {"run_id": task["run_id"], "title": "视觉降落技术证据及布局路径研究", "sections": sections},
            "idempotency_key": "outline"}
        assert value["total_count"] == 2, value
        for index, section in enumerate(sections):
            value = yield "get_report_section", {"request": {"run_id": task["run_id"]}}
            assert value["section"]["id"] == section["id"], value
            assert value["facts"]["summary"]["application_count"] == 1
            nodes = [paragraph(f"{section['title']}，第 {number + 1} 段研究论证，范围仅限已导入样本。") for number in range(60)]
            if index == 0:
                chart = value["facts"]["charts"][0]
                nodes.append({"type": "reportChart", "attrs": {"chart_id": chart["id"], "chart_version_id": chart["version_id"], "caption": "固定样本统计"}})
            value = yield "submit_report_section", {"request": {"run_id": task["run_id"], "section_id": section["id"], "nodes": nodes},
                "idempotency_key": section["id"]}
            assert "error" not in value, value
        yield "finish_report_draft", {"request": {"run_id": task["run_id"]}, "idempotency_key": "finish"}
        value = yield "get_run", {"run_id": task["run_id"]}
        assert value["status"] == "succeeded", value
        return "动态报告及固定图表已保存。"

    _, state, _, confirmations = _run_message(client, project, None, "生成完整导航报告", monkeypatch, script())
    assert confirmations == 0
    version = db_session.get(ReportVersion, state["result"]["report_version_id"])
    assert version.content["schema_version"] == 2
    assert version.content["title"] == "视觉降落技术证据及布局路径研究"
    assert len(version.content["blocks"]) == 123
    assert sum(block["type"] == "chart" for block in version.content["blocks"]) == 1
    steps = dict(db_session.execute(select(RunStep.key, RunStep.result).where(RunStep.run_id == version.run_id)).all())
    assert "blocks" not in steps["report_section_evidence"]["content"]
    assert "content" not in steps["report_candidate"]
    assert all("selections" not in chart for chart in steps["report_basis"]["charts"])
    key, chart = next(iter(version.content["assets"].items()))
    assert chart["version_ref"] and "application_ids" not in chart["provenance"]
    path = f"/api/reports/{version.report_id}/versions/{version.id}"
    display = client.get(path + "?view=display").json()["content"]
    assert display["assets"][key]["option"] == chart["option"]
    full = client.get(path).json()["content"]
    assert full["assets"][key]["provenance"]["application_ids"] == report_analysis.patent_ids
    assert full["assets"][key] == next(b["chart"] for b in full["blocks"] if b["type"] == "chart")
    assert client.get(path.rsplit("/", 1)[0]).json()["items"][0]["content"] == full
    assert tool_service.invoke(db_session, "get_report_version", {"request": {
        "report_version_id": version.id}})["content"] == full


def test_sections_resume_idempotently_and_cannot_publish_incomplete_report(db_session, project, report_analysis):
    task = start_draft(db_session, project)
    tool_service.invoke(db_session, "submit_report_outline", {"request": {"run_id": task["run_id"], "title": "动态标题",
        "sections": [{"id": "one", "title": "研究方法"}, {"id": "two", "title": "发展路径"}]}, "idempotency_key": "outline"})
    request = {"run_id": task["run_id"], "section_id": "one", "nodes": [paragraph("已经完成的研究内容") ]}
    tool_service.invoke(db_session, "submit_report_section", {"request": request, "idempotency_key": "section"})
    saved = deepcopy(db_session.scalar(select(RunStep).where(RunStep.run_id == task["run_id"], RunStep.key == "report_section_one")).result)
    result = tool_service.invoke(db_session, "submit_report_section", {"request": request, "idempotency_key": "section-again"})
    assert result["next_section_id"] == "two"
    assert db_session.scalar(select(RunStep).where(RunStep.run_id == task["run_id"], RunStep.key == "report_section_one")).result == saved
    with pytest.raises(AppError, match="全部章节"):
        tool_service.invoke(db_session, "finish_report_draft", {"request": {"run_id": task["run_id"]}, "idempotency_key": "too-early"})
    run = db_session.get(ResearchRun, task["run_id"])
    assert run.status == "waiting_input" and run.input_request["internal"] is True


def test_large_rankings_are_bounded_for_writing_but_frozen_basis_stays_complete(db_session, project, report_analysis):
    from app.chart_service import report_chart
    from app.report_draft_service import compact_section
    ranking = [{"name": "Applicant " + str(index), "count": 100 - index} for index in range(80)]
    raw = {"facts": {"summary": {"application_count": 520, "applicants": ranking},
        "charts": [{"id": "fixed-chart", "version_id": "fixed-version", "data": {
            "rows": ranking[:15], "all_rows": ranking}}]}}
    frozen = deepcopy(raw)
    compact = compact_section(raw)
    assert compact["facts"]["summary"]["application_count"] == 520
    assert len(compact["facts"]["summary"]["applicants"]) == 30
    assert compact["facts"]["ranking_coverage"]["applicants"] == {
        "returned_groups": 30, "total_groups": 80, "truncated": True}
    assert compact["facts"]["charts"][0]["version_id"] == "fixed-version"
    assert compact["facts"]["charts"][0]["data"]["total_groups"] == 80
    pinned = report_chart({**raw["facts"]["charts"][0], "data_sha256": "fixed", "provenance": {}})
    assert pinned["data"] == compact["facts"]["charts"][0]["data"]
    assert "all_rows" not in compact["facts"]["charts"][0]["data"]
    assert compact_section(compact) == compact and raw == frozen


def test_malformed_section_call_is_rejected_then_corrected_without_breaking_model_history(client, db_session, project, report_analysis, monkeypatch):
    from test_agent_runtime import Director
    from patentcompass_core.generation import response_input
    requests, poisoned = [], []
    original_invoke = tool_service.invoke

    def invoke(session, name, arguments):
        if name == "submit_report_section":
            requests.append(arguments)
        return original_invoke(session, name, arguments)

    monkeypatch.setattr(tool_service, "invoke", invoke)

    def script():
        yield "load_agent_skill", {"name": "patent-navigation-report"}
        prepared = yield "prepare_agent_action", _plan("generate_report", semantic_mode="off", research_intent="new")
        current = yield "get_agent_context", {"request": {"project_id": project.id, "research_id": prepared["context"]["research_id"]}}
        context = current["context"]
        task = yield "start_report_draft", {"request": {"project_id": project.id, "research_id": prepared["context"]["research_id"],
            "analysis_id": context["analysis_id"], "expected_revision": context["revision"],
            "expected_current_version_id": context["current_revision_id"], "expected_adopted_version_id": current["adopted_report_version_id"]},
            "idempotency_key": "draft"}
        yield "submit_report_outline", {"request": {"run_id": task["run_id"], "title": "可恢复报告", "sections": [{"id": "one", "title": "布局建议"}]}, "idempotency_key": "outline"}
        yield "get_report_section", {"request": {"run_id": task["run_id"]}}
        arguments = {"request": {"run_id": task["run_id"], "section_id": "one", "nodes": [paragraph("真实保存的布局建议正文") ]}, "idempotency_key": "section"}
        failed = yield "submit_report_section", arguments
        assert failed["error"]["code"] == "INVALID_TOOL_REQUEST"
        corrected = yield "submit_report_section", arguments
        assert corrected["completed_count"] == 1, corrected
        resumed = yield "start_report_draft", {"request": {"project_id": project.id, "research_id": prepared["context"]["research_id"],
            "analysis_id": context["analysis_id"], "expected_revision": context["revision"],
            "expected_current_version_id": context["current_revision_id"], "expected_adopted_version_id": current["adopted_report_version_id"]},
            "idempotency_key": "resume-with-new-key"}
        assert resumed["run_id"] == task["run_id"] and resumed["completed_count"] == 1
        yield "finish_report_draft", {"request": {"run_id": task["run_id"]}, "idempotency_key": "finish"}
        done = yield "get_run", {"run_id": task["run_id"]}
        checked = yield "get_report_version", {"request": {"report_version_id": done["result"]["report_version_id"]}}
        assert checked["content_summary_only"] is True
        assert checked["content"]["title"] == "可恢复报告" and "assets" not in checked["content"]
        assert checked["content"]["block_count"] > 0 and checked["content"]["headings"]
        return "报告已经完成。"

    director = Director(script())

    def stream(messages, tools=None, on_delta=None):
        replay = response_input(messages)
        assert all(isinstance(json.loads(item["arguments"]), dict) for item in replay if item.get("type") == "function_call")
        result = director(messages, tools, on_delta)
        calls = result.get("tool_calls", [])
        if calls and calls[0]["function"]["name"] == "submit_report_section" and not poisoned:
            poisoned.append(True)
            calls[0]["function"]["arguments"] = '{"request": INVALID JSON}'
        return result

    monkeypatch.setattr(model_provider, "stream_chat", stream)
    sent = client.post(f"/api/projects/{project.id}/conversations", json={"initial_message": {
        "content": "生成完整导航报告", "action": "auto", "semantic_mode": "off"}}).json()
    jobs.execute_run(sent["run_id"])
    run = client.get(f"/api/runs/{sent['run_id']}").json()
    assert run["status"] == "succeeded", run.get("error")
    assert len(requests) == 1
    version = db_session.get(ReportVersion, run["result"]["report_version_id"])
    assert "真实保存的布局建议正文" in json.dumps(version.content, ensure_ascii=False)
    assert not any(call["function"]["name"] == "get_report_section" for message in director.calls[-1]
                   for call in message.get("tool_calls", []))
