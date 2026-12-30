import json

import pytest
from sqlalchemy import select

from app import jobs, model_provider
from app.conversation_routing import classify
from app.conversation_study import count_lead, explanation
from app.models import Message, ReportVersion, ScopeVersion
from test_agent_runtime import client
from test_conversation_channels import send
from test_portable_agent import source


@pytest.mark.parametrize("request_text,mode", [
    ("请基于当前研究范围生成并保存态势分析。", "statistics"),
    ("帮我生成布局计划", "strategy"),
])
def test_explicit_workbench_request(request_text, mode):
    assert classify({"request": request_text}) == {
        "intent": mode, "mode": "execute", "action": "analyze", "analysis_mode": mode}


def route(monkeypatch, intent, **args):
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: {"content": json.dumps({"intent": intent, **args})})
    def answer(messages, tools=None, on_delta=None):
        assert tools is None
        text = "原文见 EXAMPLE-1。"
        on_delta(text)
        return {"content": text}
    monkeypatch.setattr(model_provider, "stream_chat", answer)


def test_saved_landscape_from_chat_creates_inspectable_charts(client, source, monkeypatch):
    route(monkeypatch, "general")
    run_id = send(client, source.id, "请基于当前研究范围生成并保存态势分析")
    jobs.execute_run(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "succeeded", run.get("error")
    analysis = run["result"]["analysis_id"]
    result = client.get(f"/api/projects/{source.id}/analysis?view=landscape&analysis_id={analysis}").json()
    assert {"yearly", "applicants"} <= result["data"]["charts_by_kind"].keys()
    for question in ("可以生成布局计划吗？", "不要生成态势分析"):
        assert classify({"request": question})["action"] == "chat"


def test_substring_in_a_longer_literal_is_still_a_separate_filter(monkeypatch):
    route(monkeypatch, "evidence", query={"literal": ["bearing"], "concepts": ["bearing ring", "roller"]})
    result = classify({"request": "标题或摘要里有 bearing 的申请中，提到 bearing ring 的有多少？"})
    assert result["query"]["literal"] == ["bearing", "bearing ring"]
    assert result["query"]["concepts"] == ["roller"]
    route(monkeypatch, "evidence", query={"numbers": ["WO2019CN93906"]})
    assert not classify({"request": "再查 WO2019CN93906 的摘要"})["query"].get("literal")


def test_temporary_limits_and_negative_requests_override_wrong_model_actions(monkeypatch):
    route(monkeypatch, "scope", persist_years=True, query={"applicants": ["EXAMPLE INC"], "start": 2020})
    result = classify({"request": "临时只查 EXAMPLE INC 在 2020 年以来的申请。"})
    assert result["action"] == "chat" and not result.get("persist_years")
    assert result["query"]["applicants"] == ["EXAMPLE INC"]
    route(monkeypatch, "report")
    assert classify({"request": "先别写报告，看看相机定位方案"})["intent"] == "evidence"


def test_short_selections_are_grounded_in_one_actual_list_or_clarified(monkeypatch):
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: pytest.fail("No tool or model selection"))
    def select(message):
        return classify({"request": "就按第二个", "recent_messages": [{"role": "assistant", "content": message}]})
    found = select("有两条路线。第一，定位。第二，图像分割。")
    assert "图像分割" in found["reply"] and found["mode"] == "direct" and found["action"] == "chat"
    for msg in ("没有编号的意见", "第一，测距。第二，定位。第一，视觉。第二，惯导。", "第一，定位。第二，定位。"):
        ambiguous = select(msg)
        assert ambiguous["mode"] == "direct" and "？" in ambiguous["reply"]


def test_pinned_abstract_beats_generic_history_but_does_not_replace_report_context(monkeypatch):
    route(monkeypatch, "history")
    context = {"has_selected_patent_evidence": True, "request": "这句话在摘要哪儿？"}
    answer = classify(context)
    assert answer["intent"] == "evidence" and answer["mode"] == "direct"
    first = classify({**context, "request": "初稿里这条证据的原句是什么？"})
    assert first["intent"] == "history" and first["revision"] == "first"


@pytest.mark.parametrize("fail", [False, True])
def test_empty_search_and_unavailable_search_are_distinct(client, source, monkeypatch, fail):
    from app.errors import AppError
    route(monkeypatch, "evidence", query={"literal": ["nomatch"]})
    def failed(*args):
        raise AppError(503, "SEARCH_UNAVAILABLE", "暂时无法访问资料")
    def empty(*args, **kwargs):
        return {"content": "当前检索条件未命中，请核对同义词。"}
    monkeypatch.setattr(model_provider, "stream_chat", empty)
    if fail:
        monkeypatch.setattr("app.conversation_study.read_study", failed)
    run_id = send(client, source.id, "在标题或摘要查原词 nomatch")
    jobs.execute_run(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    if fail:
        assert run["status"] == "failed" and run["error"]["code"] == "SEARCH_UNAVAILABLE"
        assert not run.get("study_preview") and not run.get("result", {}).get("message_id")
    else:
        assert run["status"] == "succeeded"
        assert "0 件" in run["stream"]["content"]


def test_pause_request_does_not_create_a_scope_analysis_or_report(client, source, monkeypatch, db_session):
    original = source.scope_version_id
    route(monkeypatch, "report")
    run_id = send(client, source.id, "先不要报告")
    jobs.execute_run(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "succeeded" and run["plan"]["action"] == "chat"
    assert source.scope_version_id == original and not db_session.scalar(select(ReportVersion))
    assert not run.get("activities") and "study_evidence" not in {s["key"] for s in run["steps"]}


def test_avoid_repeating_unchecked_counts_in_the_explanation():
    assert explanation("共 88 件，齿轮有 9 件。\n例子为 CN202010001234。") == "例子为 CN202010001234。"
    assert explanation("重叠 30%。") == ""
    assert explanation("暂时无法量化。需核查。", "暂时无法量化。") == "需核查。"


def test_counts_answer_without_extra_speculation(client, source, monkeypatch, db_session):
    route(monkeypatch, "evidence", query={"start": 2018, "end": 2024})
    monkeypatch.setattr(model_provider, "stream_chat", lambda *a, **k: pytest.fail("Answer is complete"))
    run_id = send(client, source.id, "按年列出 2018 至 2024 年的申请数")
    jobs.execute_run(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "succeeded"
    answer = db_session.get(Message, run["result"]["message_id"])
    assert "2018 至 2024 年" in answer.content
    assert "未提供" not in answer.content


def test_applicant_counts_distinguish_market_and_cofiling():
    facts = {"query": {"applicants": ["A", "B"]}, "applicants": {"A": 9, "B": 6},
             "total": 25, "joint": {"A": 0, "B": 1}, "difference": 3}
    lead = count_lead(facts, "evidence", request="A 和 B 差多少？谁的份额更大？")
    assert "3 件" in lead and "市场份额" in lead and "销售" in lead
    assert "其他" in lead and "共同" in lead


def test_scope_goal_stays_readable_when_classifier_translates_a_chinese_request(monkeypatch):
    route(monkeypatch, "evidence", industry="controls", goal="Identify risks in control systems")
    result = classify({"request": "姿态控制有哪些风险？"})
    assert result["goal"] == "姿态控制有哪些风险？"


def test_case_needs_actual_quote_and_correct_requested_identifiers(monkeypatch):
    from app.conversation_study import case_answer
    records = [{"application_number": n, "title": "Guided landing", "abstract": "Observation on a moving platform."}
               for n in ("ONE", "TWO")]
    data = {"query": {"numbers": ["ONE"]}, "records": records}
    value = {"cases": [{"number": "ONE", "quote": "moving platform", "reading": "涉及移动平台，尚需核对环境条件。"}]}
    monkeypatch.setattr("app.navigation_writer.checked_json", lambda *args: args[-1](value))
    with pytest.raises(ValueError, match="比较"):
        case_answer(None, "有哪些案例，与 ONE 有什么不同？", data)
    value["cases"].append({"number": "TWO", "quote": "fictional fragment", "reading": "尚需核实。"})
    with pytest.raises(ValueError, match="不在"):
        case_answer(None, "有哪些案例，与 ONE 有什么不同？", data)
    value["cases"][1]["quote"] = "Observation on a moving platform"
    value["cases"][1]["reading"] = "与 ONE 相近，尚需核对环境条件。"
    text = case_answer(None, "有哪些案例，与 ONE 有什么不同？", data)
    assert "ONE" in text and "TWO" in text and "Observation on a moving platform" in text
    assert records[1]["quote"] == "Observation on a moving platform"


def test_unbounded_five_year_question_states_assumption_without_changing_scope():
    facts = {"query": {}, "last_date": "2024-03-16", "total": 108,
             "yearly": {"2018": 60, "2019": 6, "2020": 5, "2021": 8, "2022": 10, "2023": 16, "2024": 3}}
    lead = count_lead(facts, "evidence", request="要做五年回顾，这几年申请量一直在涨吗？")
    assert "暂按" in lead and "2019 至 2023" in lead and "45 件" in lead
    assert "2020 年 5 件，比上年少 1 件" in lead
    assert "2024-03-16" in lead and "60 件" not in lead
    assert facts["total"] == 108 and not facts["query"]


def test_temporary_calendar_review_uses_one_window_for_answer_preview_and_action(monkeypatch):
    from app.study_evidence import review_window, study_preview
    route(monkeypatch, "statistics")
    request = "想做五年回顾，这几年的申请量一直在涨吗？"
    assert classify({"request": request})["action"] == "chat"
    assert classify({"request": "按年统计样本中的申请量"})["action"] == "analyze"
    facts = {"query": {}, "last_date": "2024-06-08", "total": 108,
             "yearly": {"2018": 60, "2019": 6, "2020": 5, "2021": 8, "2022": 10, "2023": 16, "2024": 3}}
    rows = [{"application_date": f"{year}-01-01"} for year in (2024, 2018, 2019, 2021, 2023)]
    for intent in ("statistics", "evidence"):
        window = review_window(facts, intent, request)
        preview = study_preview(facts, rows, window)
        assert preview["total"] == 45 and preview["records"] == rows[2:]
        assert "45 件" in count_lead(facts, intent, rows, request)
    assert not review_window(facts, "evidence", "2025 年的申请趋势如何？")
    assert not review_window(facts, "report", request)
    assert not review_window({**facts, "query": {"start": 2018, "end": 2022}}, "evidence", request)
    assert study_preview(facts, rows, None)["records"] == rows[:3] and facts["total"] == 108


def test_five_year_preview_matches_the_answer_and_does_not_save_a_full_dataset_chart(client, db_session, source, monkeypatch):
    from datetime import date
    from app.models import PatentApplication, ResearchRun
    route(monkeypatch, "statistics")
    row = db_session.scalar(select(PatentApplication).where(
        PatentApplication.dataset_version_id == source.dataset_version_id,
        PatentApplication.application_number == "EXAMPLE-1"))
    row.application_date = date(2021, 1, 2)
    db_session.flush()
    run_id = send(client, source.id, "想做五年回顾，申请量一直在涨吗？")
    jobs.execute_run(run_id)
    for suffix in ("", "?view=progress"):
        run = client.get(f"/api/runs/{run_id}{suffix}").json()
        assert run["status"] == "succeeded", run.get("error")
        assert "**1 件**" in run["stream"]["content"]
        assert run["study_preview"]["total"] == 1
        assert [x["id"] for x in run["study_preview"]["records"]] == [row.id]
        assert not run["result"].get("analysis_id")
    saved = db_session.get(ResearchRun, run_id)
    runtime = dict(saved.payload["agent_runtime"])
    assert runtime.pop("preview_window") == [2019, 2023]
    saved.payload = {**saved.payload, "agent_runtime": runtime}
    db_session.flush()
    historical = client.get(f"/api/runs/{run_id}?view=progress").json()
    assert historical["input_request"] is None
    assert historical["study_preview"] == run["study_preview"]


def test_concept_match_never_asserts_proportion_or_province():
    facts = {"total": 40, "query": {"concepts": ["sensor", "cable"]}, "regions": {"CN": 40}}
    lead = count_lead(facts, "evidence", [{}], "两项技术重合有多大？")
    assert "逐件" in lead and "无法" in lead
    assert "省级" in count_lead(facts, "evidence", [{}], "哪个省更值得进入？")
    assert "未找到" in count_lead(facts, "evidence", [], "有哪些线索？")


def test_intersection_example_must_match_both_fields_of_the_same_application():
    facts = {"total": 3, "query": {"literal": ["motor", "speed"]},
             "literal": {"motor": 2, "speed": 2}, "intersection": 1, "union": 3}
    records = [{"title": "Motor", "abstract": "Control", "application_number": "FIRST"},
               {"title": "Speed", "abstract": "Motor control", "application_number": "BOTH"}]
    answer = count_lead(facts, "evidence", records, "按原词同时出现多少，记得去重")
    assert "BOTH" in answer and "FIRST" not in answer and "2 + 2 − 1 = 3" in answer


def test_topic_answer_does_not_expose_unfiltered_totals(client, source, monkeypatch):
    route(monkeypatch, "evidence", query={"concepts": ["camera"]})
    captured = []
    def answer(messages, tools=None, on_delta=None):
        captured.append(json.loads(messages[-1]["content"])["verified"])
        return {"content": "可先核对 EXAMPLE-1 的原文。"}
    monkeypatch.setattr(model_provider, "stream_chat", answer)
    run_id = send(client, source.id, "相机在这批样本里是如何应用的？")
    jobs.execute_run(run_id)
    assert client.get(f"/api/runs/{run_id}").json()["status"] == "succeeded"
    assert captured[0]["records"]
    assert not ({"applicants", "yearly", "regions"} & captured[0].keys())


def test_identifiers_are_not_text_searches_and_bilingual_phrases_are_separate(monkeypatch):
    route(monkeypatch, "evidence", query={"literal": ["WO2022CA123456"],
        "concepts": ["wind turbine inspection 风机巡检案例", "detection algorithm"]})
    proposal = classify({"request": "找风机巡检案例，与 WO2022CA123456 有什么不同？"})
    assert proposal["query"]["numbers"] == ["WO2022CA123456"]
    assert not proposal["query"].get("literal")
    assert "wind turbine inspection" in proposal["query"]["concepts"]
    assert "detection algorithm" in proposal["query"]["concepts"]
    route(monkeypatch, "statistics", query={"literal": ["rotor", "battery"], "start": 2000, "end": 2020})
    temporary = classify({"request": "先按原词查标题和摘要里含 rotor、battery 的有多少？"})
    assert temporary["action"] == "chat"
    assert temporary["query"]["literal"] == ["rotor", "battery"]
    assert not temporary["query"].get("start") and not temporary["query"].get("end")
    route(monkeypatch, "evidence", query={"literal": ["风机巡检"], "concepts": ["wind turbine inspection"]})
    assert not classify({"request": "找风机巡检案例"})["query"].get("literal")


def test_alias_resolution_can_only_offer_actual_names_and_respects_exact_requests(monkeypatch):
    from app.conversation_study import resolve_names
    from app.study_evidence import StudyQuery
    from app import navigation_writer
    query = StudyQuery(applicants=["安普", "布拉沃"])
    facts = {"query": query.model_dump(), "applicants": {"安普": 0, "布拉沃": 0},
             "name_index": {"AMP OPTICS LTD": 10, "AMP LTD": 13, "BRAVO LTD": 12}}
    monkeypatch.setattr(navigation_writer, "checked_json", lambda *args: args[-1](
        {"安普": ["AMP OPTICS LTD", "AMP LTD", "AMP GROUP"], "布拉沃": ["BRAVO LTD"]}))
    assert resolve_names(None, "这些公司各有多少", facts) == {
        "安普": {"AMP LTD": 13, "AMP OPTICS LTD": 10}, "布拉沃": {"BRAVO LTD": 12}}
    assert not resolve_names(None, "只按原名精确匹配", facts)


@pytest.mark.parametrize("intent", ["evidence", "statistics"])
def test_retrieval_locates_examples_and_only_cites_used_record(client, db_session, source, monkeypatch, intent):
    route(monkeypatch, intent, query={"literal": ["camera", "landing"]})
    run_id = send(client, source.id, "包含 camera 和 landing 的申请有几件？")
    jobs.execute_run(run_id)
    result = client.get(f"/api/runs/{run_id}").json()
    assert result["status"] == "succeeded", result.get("error")
    compact = client.get(f"/api/runs/{run_id}?view=progress").json()
    assert compact["result"] == result["result"]
    assert compact["stream"]["content"] == result["stream"]["content"]
    assert compact["steps"] and all("result" not in step for step in compact["steps"])
    assert any("result" in step for step in result["steps"])
    assert bool(result["result"].get("analysis_id")) == (intent == "statistics")
    reply = db_session.scalar(select(Message).where(Message.run_id == run_id, Message.role == "assistant"))
    assert [row["application_number"] for row in reply.reference["citations"]] == ["EXAMPLE-1"]
    assert not db_session.scalar(select(ReportVersion))


def test_scope_changes_preview_then_keep_user_edited_year_and_do_not_repeat(client, db_session, source, monkeypatch):
    from test_scope_proposals import execute, submit

    route(monkeypatch, "scope", query={"start": 2025, "end": 2025})
    original = source.scope_version_id
    run_id = send(client, source.id, "今后只看 2025 年")
    result = execute(client, run_id)
    assert result["status"] == "waiting_input", result.get("error")
    request = result["input_request"]
    assert request["kind"] == "scope_proposal" and request["within_scope"]
    assert (request["before_count"], request["include_count"]) == (2, 0)
    assert source.scope_version_id == original
    assert submit(client, result, confirmed=True, scope={"start": 2024}).status_code == 409
    assert submit(client, result, requery=True, scope={"start": 2024}).status_code == 202
    edited = execute(client, run_id)
    assert edited["input_request"]["include_count"] == 2 and edited["input_request"]["scope"]["start"] == 2024
    assert submit(client, result, confirmed=True).status_code == 409
    accepted = submit(client, edited, confirmed=True, confirm_all=True)
    assert accepted.status_code == 202, accepted.text
    result = execute(client, run_id)
    assert result["status"] == "succeeded", result.get("error")
    scope = db_session.get(ScopeVersion, result["scope_version_id"]).content
    assert "2024" in scope["fixed_selection"]["method"]["strategy"] and "start" not in scope
    assert next(s for s in result["steps"] if s["key"] == "study_evidence")["result"]["total"] == 2


def test_local_year_exploration_does_not_create_a_project_sample(client, db_session, source, monkeypatch):
    scope = db_session.get(ScopeVersion, source.scope_version_id)
    scope.confirmed, scope.content = False, {}
    db_session.flush()
    route(monkeypatch, "evidence", industry="航空", goal="查证相机", query={"start": 2025}, persist_years=True)
    run_id = send(client, source.id, "仅本次查 2025 年以后的相机")
    jobs.execute_run(run_id)
    result = client.get(f"/api/runs/{run_id}").json()
    assert result["status"] == "succeeded", result.get("input_request")
    facts = next(step["result"] for step in result["steps"] if step["key"] == "study_evidence")
    assert facts["search_scope"] == "dataset" and facts["query"]["start"] == 2025
    db_session.refresh(source)
    assert not scope.confirmed and source.scope_version_id == scope.id


def test_explicit_adoption_scopes_analysis_and_followups(client, source, monkeypatch, db_session):
    from app import exploration
    from app.models import AnalysisResult, PatentApplication, Project

    route(monkeypatch, "general")
    member = db_session.scalar(select(PatentApplication.id).where(
        PatentApplication.dataset_version_id == source.dataset_version_id))
    group = exploration.create_selection(db_session, source, None, exploration.Selection(
        version=source.dataset_version_id, scope=source.scope_version_id, ids=[member]))
    db_session.commit()
    response = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {
        "content": "固定此集合为研究范围并生成态势分析", "selection_id": group["id"], "action": "auto"}})
    assert response.status_code == 409 and response.json()["code"] == "SCOPE_SELECTION_REQUIRED"
    adopted = client.post(f"/api/projects/{source.id}/explore/scope", json={"operation": "replace",
        "expected_scope_version_id": source.scope_version_id, "expected_revision": source.revision,
        "selection_id": group["id"], "confirmed": True})
    assert adopted.status_code == 200, adopted.text
    for _ in range(2):
        run_id = send(client, source.id, "生成态势分析")
        jobs.execute_run(run_id)
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "succeeded", run.get("error")
        db_session.expire_all()
        result = db_session.get(AnalysisResult, run["result"]["analysis_id"])
        assert result.patent_ids == [member]
        project = db_session.get(Project, source.id)
        assert exploration.analysis_choices(db_session, project, None)["scope_application_count"] == 1
        assert [row["id"] for row in exploration.explore(db_session, project, None)["items"]] == [member]


def test_report_rejects_equal_size_different_applications(monkeypatch):
    from app import conversation_report
    from app.errors import AppError
    from app.study_evidence import selection_hash

    assert selection_hash(["a", "b"]) == selection_hash(["b", "a"])
    monkeypatch.setattr(conversation_report, "_source", lambda *_: {
        "facts": {"total": 2, "selection_sha256": selection_hash(["a", "b"])}})
    with pytest.raises(AppError) as error:
        conversation_report._author(None, {}, None, {
            "summary": {"application_count": 2}, "selection_sha256": selection_hash(["a", "c"])})
    assert error.value.code == "ANALYSIS_SNAPSHOT_MISMATCH"


def test_chat_classification_reused_by_statistics(client, source, monkeypatch, db_session):
    from app.models import AnalysisResult

    def answer(messages, tools=None, on_delta=None):
        assert tools is None
        on_delta("已核实申请。")
        return {"content": "已核实申请。"}

    monkeypatch.setattr(model_provider, "stream_chat", answer)
    turn = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {
        "content": "完成语义分类", "action": "auto", "semantic_mode": "full"}}).json()
    jobs.execute_run(turn["run_id"])
    run = client.get(f"/api/runs/{turn['run_id']}").json()
    assert run["status"] == "succeeded", run.get("error")
    analysis = db_session.get(AnalysisResult, run["result"]["analysis_id"])
    assert analysis.summary["semantic"]["total_count"] == 2
    path = f"/api/projects/{source.id}/explore"
    collection = client.get(path, params={"analysis_id": analysis.id}).json()
    page = client.get(path, params={"analysis_id": analysis.id, "limit": 1}).json()
    assert len(page["items"]) == 1 and page["total_count"] == 2
    assert page["classification_counts"] == collection["classification_counts"]
    assert sum(page["classification_counts"].values()) == 2
    follow = client.post(f"/api/conversations/{turn['conversation_id']}/messages",
                         json={"content": "生成态势分析", "action": "auto"}).json()
    jobs.execute_run(follow["run_id"])
    result = client.get(f"/api/runs/{follow['run_id']}").json()
    assert result["status"] == "succeeded", result.get("error")
    assert result["result"]["analysis_id"] == analysis.id
    answer = db_session.get(Message, result["result"]["message_id"])
    assert "2024 年 2 件" in answer.content and "完整归类" in answer.content


def test_adoption_on_existing_research_keeps_project_scope_and_rejects_unpin(client, source, monkeypatch, db_session):
    from app import exploration, research_service
    from app.models import PatentApplication, Report, ResearchVersion

    route(monkeypatch, "general")
    report = Report(project_id=source.id)
    db_session.add(report)
    db_session.flush()
    research = research_service.ensure_for_report(db_session, report)
    old_scope = research.scope_version_id
    member = db_session.scalar(select(PatentApplication.id).where(
        PatentApplication.dataset_version_id == source.dataset_version_id))
    group = exploration.create_selection(db_session, source, research, exploration.Selection(
        version=source.dataset_version_id, scope=old_scope, ids=[member]))
    db_session.commit()
    conversation = client.post(f"/api/research-versions/{research.id}/conversation").json()["conversation_id"]
    url = f"/api/conversations/{conversation}/messages"
    body = {"content": "固定此集合为研究范围并生成态势分析", "action": "auto", "selection_id": group["id"]}
    rejected = client.post(url, json=body)
    assert rejected.status_code == 409 and rejected.json()["code"] == "SCOPE_SELECTION_REQUIRED"
    db_session.refresh(research)
    adoption = {"operation": "replace", "research_id": research.id, "expected_scope_version_id": old_scope,
                "expected_revision": research.revision, "selection_id": group["id"], "confirmed": True}
    adopted = client.post(f"/api/projects/{source.id}/explore/scope", json=adoption)
    assert adopted.status_code == 200, adopted.text
    turn = client.post(url, json={"content": "生成态势分析", "action": "auto", "research_id": research.id}).json()
    jobs.execute_run(turn["run_id"])
    run = client.get(f"/api/runs/{turn['run_id']}").json()
    assert run["status"] == "succeeded", run.get("error")
    db_session.expire_all()
    current = db_session.get(ResearchVersion, research.id)
    assert source.scope_version_id == old_scope != current.scope_version_id
    assert current.analysis_id == run["result"]["analysis_id"]
    assert exploration.analysis_choices(db_session, source, current)["scope_application_count"] == 1
    stale = client.post(f"/api/projects/{source.id}/explore/scope", json=adoption)
    assert stale.status_code == 409 and stale.json()["code"] == "SCOPE_VERSION_CONFLICT"
    result = client.patch(f"/api/projects/{source.id}/scope", json={"research_id": research.id,
        "expected_scope_version_id": current.scope_version_id, "changes": {"fixed_selection": None}, "confirmed": True})
    assert result.status_code == 409 and result.json()["code"] == "SCOPE_SELECTION_REQUIRED"
    db_session.expire_all()
    assert exploration.analysis_choices(db_session, source, current)["scope_application_count"] == 1
    assert current.analysis_id == run["result"]["analysis_id"]


def test_application_check_digit_survives_chat_and_manuscript_validation(monkeypatch):
    from app.navigation_writer import verify_text

    route(monkeypatch, "evidence", query={"numbers": ["CN202121745215"]})
    assert classify({"request": "核查 CN202121745215.8、CN202310783687.X 的摘要原文。"})["intent"] == "evidence"
    sentence = "核查 CN202121745215.8、CN202310783687.X 与 US13753027 的摘要原文。"
    ids = classify({"request": sentence})["query"]["numbers"]
    assert ids == ["CN202121745215.8", "CN202310783687.X", "US13753027"]
    assert verify_text(sentence, {}, dict.fromkeys(ids)) == sentence
    with pytest.raises(ValueError):
        verify_text(sentence.replace(".8", ".9"), {}, dict.fromkeys(ids))
