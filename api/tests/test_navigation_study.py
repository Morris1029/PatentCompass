from datetime import date
import json

import pytest
from sqlalchemy import select

from app import jobs, model_provider, navigation_writer as writer
from app.models import Message, PatentApplication, ReportVersion, ResearchRun, RunStep
from test_agent_runtime import client
from test_conversation_channels import send
from test_portable_agent import source


def test_model_call_interval_never_includes_event_write_or_content(monkeypatch):
    from types import SimpleNamespace
    from app.errors import AppError
    clock = iter([1000, 9000, 12000, 16000])
    monkeypatch.setattr(model_provider, "monotonic_ns", lambda: next(clock))
    events = []
    ctx = SimpleNamespace(emit=lambda event, data: events.append((event, data)))
    def failed():
        raise AppError(504, "MODEL_REQUEST_FAILED", "test")
    with pytest.raises(AppError):
        model_provider.measured(ctx, "question", failed)
    model_provider.measured(ctx, "question", lambda: {"content": "private", "usage": {"total_tokens": 4}}, 2)
    assert events[1][1]["error_code"] == "MODEL_REQUEST_FAILED"
    assert [(e["monotonic_start_us"], e["monotonic_end_us"]) for name, e in events if name == "model.finished"] == [(1, 9), (12, 16)]
    assert events[-1][1]["usage"] == {"total_tokens": 4} and "private" not in str(events)


def test_numbered_fragments_are_verbatim_including_punctuation_and_line_breaks():
    row = {"title": "Motor controller", "abstract": "A device with 2.5 mm spacing.\n" +
           "The second claim describes the system, " * 13 + "and a sensor."}
    excerpts = writer.excerpts(row)
    assert len(excerpts) >= 3 and "2.5 mm" in excerpts[1]
    for index, phrase in excerpts.items():
        assert phrase in row["abstract"]
        assert writer._quote(row, index) == {"field": "abstract", "quote": phrase}
    assert " ".join(row["abstract"].split()) == " ".join(" ".join(excerpts.values()).split())
    with pytest.raises(ValueError):
        writer._quote(row, len(excerpts) + 1)


def director(monkeypatch):
    def answer(messages, tools=None):
        data = json.loads(messages[-1]["content"])
        if "routing" in data:
            if data["request"] == "改标题再导出":
                value = {"intent": "revision", "export_after_edit": True}
            elif data["request"] == "只改第一段":
                value = {"intent": "revision"}
            elif data["request"] == "第一版的原句是什么":
                value = {"intent": "history", "revision": "first"}
            elif data["request"] == "导出修订版":
                value = {"intent": "export"}
            else:
                value = {"intent": "report", "query": {"literal": ["camera", "landing"]}}
        elif "source_links" in data:
            assert data["version"] == 1
            assert data["source_links"]["body-decision-1"] == ["EXAMPLE-0", "EXAMPLE-1"]
            value = {"answer": "第一版建议先验证移动平台的相机方案。", "number": "EXAMPLE-0",
                     "quote": "supports autonomous landing"}
        elif "paragraphs" in data:
            value = ({"target": "title", "text": "相机方案评审"} if data["question"] == "改标题再导出" else
                     {"target": "body-decision-1", "text": "**先验证移动平台的相机定位**，\n再决定是否转向复杂地形。[1]"})
        elif "manuscript" in data:
            value = {"issues": []}

        elif "section" in data:
            case = {"point": "评审组应先验证能否在移动目标处保持定位。",
                    "fact": "原始摘要给出的用途只是辅助降落，未证明恶劣天气下的识别能力。", "quote": 1,
                    "test": "在固定设备接入前，应当确认图像质量与载体运动的耦合关系。"}
            last = ("如果原文并未描述闭环控制，就暂缓硬件联动。由验证团队建立同工况试验记录，以识别失败时的退出能力作为转向依据。"
                    "应先记录触发条件与失败次数，保留控制组的原始采样供复核。")
            if data["section"]["id"] == "action":
                assert not data["records"]
                value = {"steps": [case["point"] + case["fact"] + case["test"], last]}
            else:
                value = {"cases": {k: case for k in data["records"]}, "conclusion": last}
        else:
            value = {"title": "相机辅助降落研究", "cases": ["S1", "S2"],
                     "sections": [{"id": key, "title": f"研究 {key}", "purpose": "验证相机用途"} for key in writer.FOCUS]}
        return {"content": json.dumps(value)}
    monkeypatch.setattr(model_provider, "chat", answer)


def test_navigation_report_real_services_and_pinned_sources(client, db_session, source, monkeypatch):
    # Use two years and applicant/IPC distributions with distinct frequencies
    # so that all four statistical figures are meaningful under the chart rules.
    first, second = list(db_session.scalars(select(PatentApplication).where(
        PatentApplication.dataset_version_id == source.dataset_version_id).order_by(PatentApplication.application_number)))
    first.ipc_codes = ["G01", "G08"]
    second.applicants = ["A"]
    second.application_date = date(2023, 1, 1)
    db_session.flush()
    director(monkeypatch)
    run_id = send(client, source.id, "写一份完整导航报告")
    jobs.execute_run(run_id)
    result = client.get(f"/api/runs/{run_id}").json()
    assert result["status"] == "succeeded", (result.get("error"), result.get("input_request"))
    report = db_session.get(ReportVersion, result["result"]["report_version_id"])
    assert [ref["evidence"]["content"]["application_number"] for ref in report.content["source_references"]] == [
        "EXAMPLE-0", "EXAMPLE-1"]
    assert report.content["source"]["study"]["intersection"] == 2
    assert {c["kind"] for c in report.content["assets"].values()} == {"yearly", "applicants", "country", "ipc"}
    assert [node["content"][0]["text"] for node in report.content["document"]["content"]
            if node["type"] == "heading" and node["attrs"]["level"] == 1] == [
        "研究概况", "现状与发展趋势", "技术分支与专利导航分析", "竞争主体与地域布局", "路径导航与实施建议", "附录　专利原文核查索引"]
    assert report.content["layout"]["body_font_pt"] == 14
    assert db_session.scalar(select(RunStep).where(RunStep.run_id == report.run_id, RunStep.key == "writer_review_0"))

    def follow(text):
        turn = client.post(f"/api/conversations/{report.conversation_id}/messages", json={"content": text, "action": "auto"})
        assert turn.status_code == 202, turn.text
        run_id = turn.json()["run_id"]
        jobs.execute_run(run_id)
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "succeeded", (run.get("error"), run.get("input_request"))
        if text in {"只改第一段", "导出修订版"}:
            assert not any(row["kind"] == "generate_report" for row in run["activities"])
        return run["result"]

    revised = follow("只改第一段")
    new = db_session.get(ReportVersion, revised["report_version_id"])
    diff = [a["id"] for a, b in zip(report.content["blocks"], new.content["blocks"], strict=True) if a != b]
    assert diff == ["body-decision-1"]
    lead = next(b for b in new.content["blocks"] if b["id"] == "body-decision-1")
    assert lead["text"] == "先验证移动平台的相机定位，再决定是否转向复杂地形。[1][2]"
    original_lead = next(b for b in report.content["blocks"] if b["id"] == lead["id"])
    before = [node["attrs"]["source_id"] for node in original_lead["rich_text"]["content"] if node["type"] == "citation"]
    after = [node["attrs"]["source_id"] for node in lead["rich_text"]["content"] if node["type"] == "citation"]
    assert len(before) == 2 and after == before
    assert lead["rich_text"]["content"][-1]["type"] == "citation"
    answer = db_session.get(Message, follow("第一版的原句是什么")["message_id"])
    assert answer.reference["report_version_id"] == report.id
    source_record = answer.reference["citations"][0]
    original = client.get(f"/api/projects/{source.id}/patents/{source_record['id']}/evidence",
                          params={"source_kind": "message", "source_id": answer.id}).json()
    assert original["quote"] == "A camera supports autonomous landing on a moving platform."
    assert original["scope_version_id"] == report.scope_version_id
    assert original["dataset_version_id"] in report.dataset_version_ids
    assert "A camera supports autonomous landing on a moving platform." in answer.content
    exported = follow("导出修订版")
    assert exported["report_version_id"] == new.id and exported["file_id"]
    combined = follow("改标题再导出")
    assert combined["file_id"] and combined["report_version_id"] != new.id
    assert db_session.get(ReportVersion, combined["report_version_id"]).content["title"] == "相机方案评审"


@pytest.mark.parametrize("publication", ["paused", "failed", "queued"])
def test_resume_publication_without_rewriting_or_replaying_finish(client, db_session, source, monkeypatch, publication):
    from app import report_service
    from app.errors import AppError
    from app.models import RunEvent

    director(monkeypatch)
    run_id = send(client, source.id, "写一份完整导航报告")
    with monkeypatch.context() as patch:
        def interrupted(*args, **kwargs):
            raise AppError(503, "WORKER_RECOVERY_LIMIT", "模拟发布中断")

        patch.setattr(report_service, "_complete_candidate", interrupted)
        jobs.execute_run(run_id)
    db_session.expire_all()
    parent = db_session.get(ResearchRun, run_id)
    assert parent.status == "failed" and parent.error["code"] == "WORKER_RECOVERY_LIMIT"
    draft = db_session.get(ResearchRun, parent.payload["agent_runtime"]["draft_id"])
    if publication == "paused":
        draft.status = "waiting_input"
        draft.input_request = {"kind": "agent_report", "internal": True, "publication_paused": True}
    elif publication == "queued":
        draft.status, draft.dispatch_pending = "queued", True
    db_session.flush()
    progress = client.get(f"/api/runs/{run_id}?view=progress").json()["report_progress"]
    assert progress["completed_count"] == progress["total_count"] and progress["phase"] == "publishing"
    assert progress["completed_count"] > 0
    monkeypatch.setattr(model_provider, "chat", lambda *a, **kw: pytest.fail("replayed model call"))
    response = client.post(f"/api/runs/{run_id}/retry", json={}, headers={"Idempotency-Key": "resume"})
    assert response.status_code == 202, response.text
    retry_id = response.json()["run_id"]
    jobs.execute_run(retry_id)
    jobs.execute_run(retry_id)
    db_session.expire_all()
    retry = db_session.get(ResearchRun, retry_id)
    assert retry.status == "succeeded", retry.error
    version = db_session.get(ReportVersion, retry.result["report_version_id"])
    assert version.operation_id == draft.id
    assert not db_session.scalar(select(RunEvent).where(
        RunEvent.run_id == retry_id, RunEvent.event_type == "model.started"))
    assert not db_session.scalar(select(RunEvent).where(
        RunEvent.run_id == retry_id, RunEvent.payload["name"].astext == "submit_report_section"))


def test_targeting_only_allows_the_requested_section_and_keeps_freeform_requests():
    from app.conversation_report import _targets
    keys = [f"body-{kind}-{n}" for kind in writer.FOCUS for n in (1, 2)]
    blocks = dict.fromkeys(keys, {})
    assert list(_targets("改首页建议", blocks)) == ["body-decision-1"]
    assert list(_targets("只改趋势结论", blocks)) == ["body-trend-2"]
    assert list(_targets("修改竞争比较小结", blocks)) == ["body-landscape-2"]
    assert list(_targets("只改路线比较段", blocks)) == ["body-comparison-2"]
    assert list(_targets("调整最后的行动建议", blocks)) == ["body-action-2"]
    assert _targets("把成本假设补充到最合适的一段", blocks) == blocks
    assert not _targets("只改趋势结论", {"body-action-2": {}})


def test_cross_field_facts_and_unknown_quotes_are_blocked():
    stats = {"yearly": {2024: 5}, "union": 8, "intersection": 1}
    for prose in ("2024 年申请量为 9 件", "交集为 4 件", "去重并集为 7 件", "WO2025XY111144 属于样本"):
        with pytest.raises(ValueError):
            writer.verify_text(prose, stats, {})
    with pytest.raises(ValueError):
        writer._quote({"abstract": "An inspection system.", "application_number": "P1"}, "An underwater system")
    assert writer._quote({"abstract": "An inspection system."}, "an inspection system")["quote"] == "An inspection system"


def test_sample_count_is_not_a_thematic_count_and_editorial_notes_are_blocked():
    facts = {"yearly": {2023: 2}, "literal": {"sensor": 1}, "applicants": {"LAB X": 2}}
    for sentence in ("sensor 命中 2 件", "LAB X（1 件）", "审校指出需要改写结论。"):
        with pytest.raises(ValueError):
            writer.verify_text(sentence, facts, {})
    assert writer.verify_text("LAB X（2 件）", facts, {})


def test_recovery_removes_rejected_claims_without_altering_older_checkpoints():
    original = [{"text": "应核查设备数据。", "evidence": []},
                {"text": "已经形成技术护城河。", "evidence": []}]
    repaired = writer.remove_rejected_sentences(original, {}, {})
    assert repaired[0] == original[0] and repaired[1]["text"] == ""
    assert original[1]["text"] == "已经形成技术护城河。"


def test_population_figures_cannot_be_attributed_to_keyword_subsets():
    facts = {"yearly": {"2020": 51}, "applicants": {"EXAMPLE": 42},
             "total": 100, "literal": {"sensing": 3}, "union": 3}
    for claim in ("EXAMPLE 拥有42件含sensing关键词的专利。", "含sensing原词的专利在2020年有51件。",
                  "当前统计仅针对标题或摘要含sensing的专利。", "含sensing原词的专利在2018至2020年位居高点，分别为5件、7件和51件。"):
        with pytest.raises(ValueError):
            writer.verify_text(claim, facts, {})
    assert writer.verify_text("全样本含 sensing 原词的申请有3件。", facts, {})
    assert writer.verify_text("EXAMPLE有42件，不能据此判断专利规避空间。", facts, {})
    stats = {"yearly": {"2021": 15, "2022": 10, "2023": 14}, "total": 39}
    assert "2022 年比上年少 5 件" in writer.annual_section(stats)[0]["text"]
    assert "比上年" not in writer.annual_section({"yearly": {2016: 2, 2018: 1}, "total": 3})[0]["text"]


def test_outline_uses_both_saved_routes_and_a_separate_counterexample(monkeypatch):
    source = {"user_brief": "评估加工设备", "prior_questions": [], "facts": {"query": {}},
              "records": {n: {"title": n} for n in "abcde"}, "route_cases": [["a", "b", "c"], ["d"]]}
    def choose(_ctx, _task, _prompt, data, check):
        assert data["route_cases"] == [["S1", "S2", "S3"], ["S4"]]
        return check({"title": "研究", "cases": ["S1", "S2", "S3"],
                      "sections": [{"id": k, "title": k, "purpose": k} for k in writer.FOCUS]})
    monkeypatch.setattr(writer, "checked_json", choose)
    assert writer.outline(None, source)["cases"] == ["a", "d", "e"]


def test_full_review_refuses_unresolved_or_untraceable_changes(monkeypatch):
    from app.errors import AppError
    source = {"user_brief": "选方向", "prior_questions": [], "facts": {"total": 100, "yearly": {"2024": 100}}, "records": {}}
    outline = {"title": "轴承", "sections": [{"id": "decision", "title": "评估轴承"}]}
    case = {"text": "建议进一步验证设备的运行状态，核实达到条件所需的资料，并比较实际信号的可靠性和稳定性。" * 2, "evidence": []}
    more = {"text": "现有样本无法说明市场竞争强度，验证团队应跟踪信号不稳定的时间与环境，并将观察结果与技术方案进行对照。" * 2,
            "evidence": []}
    draft = {"decision": [case, more], "trend": writer.annual_section(source["facts"])}
    proposed = {"at": "decision-1", "phrase": "不在草稿中的错误",
                "text": "请安排工程组补充对照组资料，验证同一设备在不同工况下的信号稳定性与适配性，并记录触发失败的条件。",
                "reason": "缺乏对照"}
    response = {"issues": [], "changes": [proposed]}
    monkeypatch.setattr(writer, "checked_json", lambda *args: args[-1](response))
    with pytest.raises(ValueError):
        writer.review(None, source, outline, draft)
    proposed["phrase"] = "建议进一步验证"
    output = writer.review(None, source, outline, draft)
    result = writer.apply_review(draft, output["changes"], source["facts"], {})
    assert result["decision"][1] == more and result["decision"][0]["text"] == proposed["text"]
    assert draft["decision"][0]["text"] != proposed["text"]
    proposed.pop("phrase")
    proposed["at"] = 1
    edit = writer.review(None, source, outline, draft)["changes"]["decision-1"]
    assert edit["phrase"] == case["text"] and edit["text"] == proposed["text"]
    for unknown in (0, -1, 3, 1.5, True, "trend-1"):
        proposed["at"] = unknown
        with pytest.raises(ValueError):
            writer.review(None, source, outline, draft)
    proposed["at"] = 1
    response["changes"].append({**proposed, "at": "1"})
    with pytest.raises(ValueError):
        writer.review(None, source, outline, draft)
    response["changes"].pop()
    response["changes"] = [{**proposed, "text": proposed["text"] + "建议核查 CN201720648150.2。"}]
    with pytest.raises(ValueError, match="终审无法补引文"):
        writer.review(None, {**source, "records": {"CN201720648150.2": {}}}, outline, draft)
    response["changes"] = [proposed]
    proposed["text"] += "该公司共 100 件。"
    with pytest.raises(ValueError):
        writer.review(None, source, outline, draft)
    with pytest.raises(ValueError, match="既定偏好"):
        writer.verify_text("用户下一步优先改进夹持与传送结构", source["facts"], {})
    response["issues"] = [{"at": 1, "phrase": "可定位的错误", "replacement": "需进一步核实"}]
    with pytest.raises(ValueError, match="changes"):
        writer.review(None, source, outline, draft)
    response["issues"] = ["缺少关键决策依据"]
    with pytest.raises(AppError) as error:
        writer.review(None, source, outline, draft)
    assert error.value.code == "REPORT_REVIEW_REQUIRED"


def test_adjacent_example_cannot_be_used_as_direct_evidence_of_a_different_application():
    facts = {"query": {"literal": ["navigation"]}}
    record = {"TEST": {"title": "Motor control", "abstract": "The processor adjusts motor speed."}}
    example = {"text": "本例体现了电机技术在导航中的应用。该装置具有速度调节能力。"
                       "为判断其适用性，应查看控制输入和目标变量的定义。",
               "evidence": [{"number": "TEST", "quote": "adjusts motor speed"}]}
    second = {"text": "应先核查完整控制流程，特别是信号异常时是否仍可获取设备的反馈。"
                      "验证团队按信号通道形成对照记录，再决定是否继续试验。若无法核实信号来源或响应状态，则暂缓后续投入。"
                      "还应当从说明书中找到对应的安装环境与数据采集条件，排除操作和检测链路的偶发偏差。"}
    with pytest.raises(ValueError, match="相邻"):
        writer.checked_section("decision", {"paragraphs": [example, second]}, facts, record)
    example["text"] = "该结构的用途限于电机控制，未提及导航，只能作为需要排除的相邻案例。" + example["text"].split("。", 1)[1]
    assert writer.checked_section("challenge", {"paragraphs": [example, second]}, facts, record)


def test_generic_circuit_does_not_establish_a_facility_or_an_extra_control_protocol():
    record = [{"title": "Charging system", "abstract": "The processor uses circuit parameters to control charging."}]
    facts = {"query": {"concepts": ["hangar", "battery management"]}}
    for prose in ("展示了充电接口在机库场景下的功能集成。", "控制器实现了与BMS的通信。"):
        with pytest.raises(ValueError, match="相邻"):
            writer.check_case(prose, record, facts)
    writer.check_case("可控制充电。未提及机库，是否与BMS通信仍需验证。", record, facts)
    writer.check_case("该设备用于机库。", [{"title": "Drone hangar equipment"}], facts)


def test_action_chapter_must_contain_a_task_result_and_change_condition():
    poor = {"paragraphs": [{"text": "当前建议应充分重视后续发展，增强现有环节的可靠性和稳定性。" * 3},
                            {"text": "某申请提及感知输入，建议继续关注技术发展及其未来应用。" * 3}]}
    with pytest.raises(ValueError, match="行动"):
        writer.checked_section("action", poor, {}, {})
    poor["paragraphs"][1]["text"] += "由测试组交付同工况记录表。若误判在多次回放中重复出现，暂缓硬件采购。"
    assert writer.checked_section("action", poor, {}, {})


@pytest.mark.parametrize("unsupported", [
    "某公司则侧重于视觉定位精度与云台结构创新。",
    "这显示其研发重心已向算法侧转移。",
    "某公司在飞行安全与能耗管理的算法逻辑上展现出系统性布局。",
    "样本中两者技术布局呈现出明显的错位特征。",
    "点云方案在静态地形适应性上占优。",
    "这类申请多聚焦机械折叠。",
    "现有记录显示，自主降落的核心技术点在于利用点云分布图进行区域检测。",
])
def test_one_abstract_cannot_determine_a_whole_portfolio_or_performance(unsupported):
    with pytest.raises(ValueError):
        writer.narrative(unsupported, {}, {})
    assert writer.narrative("不能据此判断该公司的技术重心。应当核对同一申请人的其他申请。", {}, {})


def test_writer_uses_local_source_keys_and_repairs_only_invalid_content(monkeypatch):
    from types import SimpleNamespace
    row = {"title": "Motor housing", "abstract": "The cam at the end of the shaft is enclosed by a sleeve.",
           "applicants": ["EXAMPLE CORP"]}
    source = {"user_brief": "选出值得继续试验的结构", "prior_questions": [],
              "facts": {"total": 13, "query": {}, "applicants": {"EXAMPLE CORP": 2}},
              "records": {"WO2018CN101201": row}}
    section = {"id": "decision", "title": "如何选型", "purpose": "评估结构"}
    events, requests = [], []
    ctx = SimpleNamespace(emit=lambda k, v: events.append((k, v)), check_cancelled=lambda: None)

    def answer(messages):
        requests.append(messages)
        if len(requests) == 1:
            return {"content": '{"paragraphs":[{"text":"这两家公司侧重于壳体。"}]}'}
        return {"content": json.dumps({"cases": {"S1": {"point": "建议先验证套筒与凸轮的干涉条件。",
                "fact": "摘要记载轴端凸轮由套筒包围，未说明接触面的磨损情况。", "quote": 1,
                "test": "先统一安装基准，分别保留换向与连续旋转工况的摩擦记录，再考虑实际装配。"}},
            "conclusion": "暂缓定制整机。现有材料无法说明不同尺寸的壳体能否互换。可先在现成的测试台上比较安装偏差和检修时间，"
                          "若套筒不利于维护或未能改善定位，则重新评估该结构。"})}

    monkeypatch.setattr(writer.model_provider, "chat", answer)
    result = writer.write_section(ctx, source, {"title": "套筒评估", "thesis": "未经验证的提纲断言"}, section, {})
    assert len(requests) == 2
    assert "未经验证的提纲断言" not in str(requests[0])
    assert requests[1][-2]["role"] == "assistant" and "侧重" in requests[1][-2]["content"]
    assert requests[1][-1]["role"] == "user" and "校验" in requests[1][-1]["content"]
    assert list(json.loads(requests[0][-1]["content"])["records"]) == ["S1"]
    assert result[0]["evidence"] == [{"number": "WO2018CN101201", "field": "abstract", "quote": row["abstract"]}]


def test_action_repair_only_requests_missing_criterion():
    with pytest.raises(ValueError, match="缺少停止") as error:
        writer.check_action("研发团队负责复核洗涤效果，并提交对照表。")
    assert "缺少执行" not in str(error.value)
    writer.check_action("研发团队负责复核洗涤效果，并提交对照表。若出现漏水，暂停试验。")


def test_report_corrects_step_numbers_using_visible_case_and_fragment_keys(monkeypatch):
    from types import SimpleNamespace
    abstract = "一种行为识别方法，包括以下步骤：(1)读取视频；(2)提取时空特征；(3)输出分类。"
    source = {"user_brief": "比较图像增强与特征融合", "prior_questions": [],
              "facts": {"total": 96, "query": {}, "applicants": {}},
              "records": {"CN202310717800.4": {"title": "行为识别", "abstract": abstract}}}
    requests = []

    def answer(messages):
        requests.append(messages)
        case = {"point": "该方法适用于视频中的行为识别。", "fact": "该申请从视频提取时空特征。",
                "test": "应使用相同视频核对分类结果。请将训练过程和验证过程分开记录，检查拍摄角度和识别时延是否影响识别结果。", "quote": 2 if len(requests) == 1 else 1}
        return {"content": json.dumps({"cases": {"S1": case}, "conclusion": "需查明训练样本的来源和规模。建议在同一场景、同一标注规则下复测，记录遮挡条件与失败片段，再决定是否进入下一轮验证。单条申请只能支撑方法的存在，不能由此推断实际准确率和技术路线的市场表现。"})}

    monkeypatch.setattr(writer.model_provider, "chat", answer)
    ctx = SimpleNamespace(emit=lambda *a: None, check_cancelled=lambda: None)
    result = writer.write_section(ctx, source, {"title": "视觉识别"}, {"id": "landscape", "title": "主体差异"}, {})
    feedback = requests[1][-1]["content"]
    assert "S1.quote" in feedback and "[1]" in feedback and "CN202310717800.4" not in feedback
    assert result[0]["evidence"][0]["quote"] == abstract


def test_visual_control_does_not_establish_a_landing_application():
    row = [{"title": "UAV", "abstract": "The flight path changes when an obstacle enters the radar coverage."}]
    with pytest.raises(ValueError, match="相邻"):
        writer.check_case("基于雷达的避障降落方案则强调对障碍物相对运动轨迹的快速解算。", row,
                          {"query": {"literal": ["landing"]}})
    writer.check_case("该摘要讨论避障，能否用于降落需另行验证。", row, {"query": {"literal": ["landing"]}})


def test_ordered_research_cases_are_grounded_in_exact_names_and_independent_records(monkeypatch):
    source = {"user_brief": "选出原型", "prior_questions": ["丙与EX1是否相关"],
              "facts": {"query": {"applicants": ["A", "B"]}, "applicants": {"A": 1, "B": 4}},
              "records": {"EX1": {"applicants": ["B2"]}, "EX2": {"applicants": ["B", "C"]},
                          "EX3": {"applicants": ["A"]}, "EX4": {"applicants": ["A2"]}}}
    proposal = {"title": "高空作业平台选择", "cases": ["S2", "S3", "S1"],
                "sections": [{"id": key, "title": f"研究 {key}", "purpose": "核实用途"} for key in writer.FOCUS]}
    monkeypatch.setattr(writer, "checked_json", lambda *args: args[-1](proposal))
    plan = writer.outline(None, source)
    assert writer.section_cases("decision", source, plan) == ["EX2", "EX3"]
    assert writer.section_cases("comparison", source, plan) == ["EX2", "EX3"]
    assert writer.section_cases("landscape", source, plan) == ["EX3", "EX2"]
    assert writer.section_cases("challenge", source, plan) == ["EX1"]
    assert writer.section_cases("action", source, plan) == []
    for bad in (["S1", "S1", "S2"], ["S1", "S2", "S7"]):
        proposal["cases"] = bad
        with pytest.raises(ValueError):
            writer.outline(None, source)
    source["records"] = {}
    proposal["cases"] = []
    assert writer.outline(None, source)["cases"] == []


def test_challenge_question_uses_only_section_local_case_keys(monkeypatch):
    source = {"user_brief": "研究无人机飞控", "prior_questions": [], "facts": {"query": {}},
              "records": {n: {"title": n, "abstract": n} for n in ("flight", "landing", "radio")}}
    outline = {"title": "无人机飞控", "cases": ["flight", "landing", "radio"]}
    section = {"id": "challenge", "title": "通信边界", "purpose": "S3的通信是否属于S1的飞行控制？"}
    monkeypatch.setattr(writer, "checked_json", lambda ctx, task, instruction, data, validate: data)
    packet = writer.write_section(None, source, outline, section, {})
    assert list(packet["records"]) == ["S1"]
    assert packet["records"]["S1"]["title"] == "radio"
    assert packet["section"]["question"] == "S1的通信是否属于相关申请的飞行控制？"


def test_case_counts_in_words_cannot_replace_the_actual_denominator():
    with pytest.raises(ValueError):
        writer.narrative("本样本中甲涉及两件申请，乙涉及四件申请。", {"total": 25}, {})


def test_decision_basis_uses_frozen_subsets_and_order_not_the_reading_sample():
    facts = {"query": {"literal": ["sensor", "sensor mount"]}, "literal": {"sensor mount": 3, "sensor": 9},
             "total": 100, "intersection": 3, "union": 9, "records": [{}]}
    basis = writer.decision_basis(facts)
    assert "只含 sensor 的有 6 件" in basis and "只含 sensor mount 的有 0 件" in basis
    assert "合并去重后 9 件" in basis
    figures = {"query": {"applicants": ["X", "Y"]}, "applicants": {"Y": 10, "X": 4}, "total": 200}
    assert "相差 6 件" in writer.decision_basis(figures)
    timeline = {"query": {}, "scope": {"start": 2018, "end": 2019},
                "total": 30, "yearly": {"2018": 22, "2019": 8}}
    assert "2019 年比上年少 14 件" in writer.decision_basis(timeline)
    region = {"query": {}, "scope": {"goal": "比较各省"}, "regions": {"CN": 3}, "total": 3}
    assert "未记录项目所在省份" in writer.decision_basis(region)
    region["regions"] = {"广西": 1}
    assert writer.decision_basis(region) is None


def test_top_name_annual_changes_belong_to_individual_filers_not_the_whole_population():
    facts = {"query": {}, "scope": {"start": 2018, "end": 2019}, "yearly": {"2018": 6, "2019": 15},
             "applicants": {"ABC": 11, "DE": 4}, "applicant_years": {"ABC": {"2018": 5, "2019": 6},
             "DE": {"2019": 4}}, "total": 21}
    note = writer.applicant_change(facts)
    assert "DE" in note and "0 件" in note and "4 件" in note and "9 件" in note
    assert "相加" in note
    assert not writer.applicant_change({**facts, "yearly": {"2017": 6, "2019": 15}})


def test_unsupported_business_and_performance_verdicts_are_rejected():
    for verdict in ("商业风险更低。", "雷达数据处理复杂度较高。", "不适用于动态快速移动场景。"):
        with pytest.raises(ValueError):
            writer.narrative(verdict, {}, {})
    assert writer.narrative("需通过实测验证雷达数据处理复杂度是否更高。", {}, {})


def test_arithmetic_questions_use_only_named_records_of_the_pinned_version():
    from app.conversation_report import _count_evidence
    records = {"EX1": {"applicants": ["D", "C"], "title": "signal", "source_row": 5},
               "EX2": {"applicants": ["B", "C"], "source_row": 3, "title": "arm", "abstract": "A signal."}}
    facts = {"query": {"applicants": ["A", "B"]}, "applicants": {"A": 1, "B": 6}, "total": 29}
    answer = _count_evidence("初稿中的差额是多少？举个共同申请的例子。", facts, records)
    assert "6 − 1 = 5" in answer and "EX2" in answer and "EX1" not in answer and "第 3 行" in answer
    assert not _count_evidence("能否说明两家存在合作关系？", facts, records)
    assert not _count_evidence("举个共同申请的例子，给我原句。", facts, records)
    lookup = {"literal": {"signal": 5, "arm": 3}, "intersection": 2, "union": 6}
    answer = _count_evidence("最初版本为什么不能相加？", lookup, records)
    assert "5 + 3 − 2 = 6" in answer and "EX2" in answer and "EX1" not in answer
    assert _count_evidence("去重怎么算？", lookup, {"EX1": records["EX1"]}) is None
    assert "少 7 件" in _count_evidence("哪年下降？", {"yearly": {"2018": 9, "2019": 2}, "total": 11}, {})


def test_a_cofiling_note_keeps_the_existing_conclusion_and_does_not_infer_a_group(monkeypatch):
    from types import SimpleNamespace
    from app import conversation_report
    monkeypatch.setattr(conversation_report, "_question", lambda _: ("只改主体比较小结，补充共同申请的计数口径", {}))
    version = SimpleNamespace(content={"title": "主体选择", "blocks": [
        {"type": "paragraph", "id": "body-landscape-1", "text": "样本有限。"},
        {"type": "paragraph", "id": "body-landscape-2", "text": "建议核对产品数据。"}]})
    change = conversation_report._edit(None, {}, version)
    assert change["block_id"] == "body-landscape-2"
    assert change["text"].startswith("建议核对产品数据。") and "各计一件" in change["text"]
    assert "不合并关联公司" in change["text"] and "合作" not in change["text"]


def test_conditional_trigger_must_preserve_inequality_and_its_boundary():
    source = {"abstract": "If the sensor height is not greater than a preset threshold, raise it to the threshold or above."}
    for text in ("若高度未低于预设阈值就调整。", "当高度超过阈值时调整。", "高度低于阈值才需要调整。"):
        with pytest.raises(ValueError, match="阈值"):
            writer.check_case(text, [source], {})
    writer.check_case("若高度未超过预设阈值，抬升至阈值以上。验证高于阈值时是否仍会动作。", [source], {})
    writer.check_case("高度不大于阈值才调整。", [source], {})
    other = {"abstract": "If the voltage is lower than a preset threshold, start the alarm."}
    with pytest.raises(ValueError, match="阈值"):
        writer.check_case("若电压不高于阈值就报警。", [other], {})
    writer.check_case("若电压小于阈值就启动报警。", [other], {})


def test_the_editor_cannot_invent_capacity_results_or_leave_source_aliases():
    for claim in ("当前算力与时间预算下难以完成闭环验证。", "团队现有预算不足以支撑样机验证。",
                  "该方案在光照剧烈变化场景下存在局限。", "方案算法复杂度低且失效模式清晰。",
                  "原文3仅描述设备本体。", "避开触地 crash。", "该方案易受现有技术规避。"):
        with pytest.raises(ValueError):
            writer.narrative(claim, {}, {})
    with pytest.raises(ValueError, match="复杂度较低"):
        writer.narrative("该工艺复杂度较低。", {}, {})
    writer.narrative("需验证光照剧烈变化时是否存在局限。若现有预算不足，则暂缓样机验证。", {}, {})


def test_short_editor_patches_replace_only_a_unique_phrase(monkeypatch):
    source = {"user_brief": "选方向", "prior_questions": [], "facts": {}, "records": {}}
    outline = {"title": "轴承", "sections": [{"id": "decision", "title": "轴承选择"}]}
    first = {"text": "建议核对输入参数。根据当前材料确认负载条件，评估哪些场景需要复测。"
                     "请由项目团队记录运行环境、样本来源、设备安装和实际负载条件，关注摩擦损耗。", "evidence": []}
    last = {"text": "暂不建议直接进入整机试验。需在不同部件尺寸下比较回转间隙以及长时间运行时的发热情况，"
                    "保留测试设备的校准记录和人员签字，再决定下一阶段的样机数量。", "evidence": []}
    draft = {"decision": [first, last], "trend": []}
    patch = {"at": 1, "reason": "不能直接确认", "phrase": "根据当前材料确认", "replacement": "对照实测数据核查"}
    monkeypatch.setattr(writer, "checked_json", lambda *args: args[-1]({"issues": [], "changes": [patch]}))
    changed = writer.review(None, source, outline, draft)["changes"]["decision-1"]
    assert changed["text"] == first["text"].replace(patch["phrase"], patch["replacement"])
    for invalid in ("负载条件", "没有这句话"):
        patch["phrase"] = invalid
        with pytest.raises(ValueError):
            writer.review(None, source, outline, draft)
    patch.pop("phrase")
    patch.update(sentence=2, replacement="建议对照实测数据核查负载条件，评估哪些场景需要复测。")
    edit = writer.review(None, source, outline, draft)["changes"]["decision-1"]
    assert edit["phrase"] == "根据当前材料确认负载条件，评估哪些场景需要复测。"
    assert edit["text"] == first["text"].replace(edit["phrase"], patch["replacement"])
    for invalid in (0, 4, True, 1.5, "2"):
        patch["sentence"] = invalid
        with pytest.raises(ValueError):
            writer.review(None, source, outline, draft)
    patch["sentence"] = 1
    repeated = {**first, "text": "建议核对输入参数。" + first["text"]}
    with pytest.raises(ValueError, match="唯一定位"):
        writer.review(None, source, outline, {**draft, "decision": [repeated, last]})


def test_decision_depends_on_the_original_request_and_the_specific_research_task():
    source = {"user_brief": "写一份专利导航报告", "prior_questions": ["评估哪些省份值得进入"],
              "facts": {"regions": {"CN": 30}}}
    assert writer.decision_topic(source) == "region"
    with pytest.raises(ValueError):
        writer.check_alignment("region", "action", "只需评估路径重规划与导航精度。")
    writer.check_alignment("region", "action", "收集项目实际地点与采购需求，逐一核对招标项目与当地使用单位的反馈。")
    assert writer.decision_topic({**source, "prior_questions": ["样本的申请量一直在涨吗"]}) == "annual"
    combined = {**source, "prior_questions": [], "user_brief": "洗碗机全流程研究，分析技术发展趋势和主要竞争企业"}
    assert writer.decision_topic(combined) == "choice"
    assert writer.decision_topic({**combined, "user_brief": "洗碗机专利申请量年度趋势"}) == "annual"
    with pytest.raises(ValueError):
        writer.check_alignment("annual", "comparison", "设计同条件跌落试验，判断技术含金量。")
    writer.check_alignment("annual", "comparison", "分年检查样本的收录边界，判断申请人改名是否影响原名排行。")


def test_a_shorter_common_window_is_explicit_and_never_replaces_original_counts():
    facts = {"query": {"applicants": ["RED", "BLUE"]},
             "applicant_years": {"RED": {"2021": 1, "2022": 3, "2024": 9}, "BLUE": {"2021": 4, "2024": 2}}}
    note = writer.common_years(facts)
    assert "2021" in note and "2024" in note and "2022" not in note
    assert "RED" in note and "10 件" in note and "BLUE" in note and "6 件" in note and "4 件" in note
    assert writer.common_years({**facts, "query": {}}) is None


def test_annual_profiles_tie_and_do_not_mix_whole_sample_with_literal_subset():
    facts = {"query": {"literal": ["Camera"]}, "applicants": {"R": 8},
             "subset_years": {"Camera": {2019: 2, 2017: 2}}}
    from patentcompass_core.report_document import node_text
    profile, = writer.annual_profiles(facts)
    row = [node_text(cell) for cell in profile["content"][1]["content"]]
    assert row == ["Camera", "4", "2", "2017、2019（2）"]
    facts = {"yearly_names": {"2019": {"distinct": 3, "first": 3}, "2020": {"distinct": 5, "first": 3}}}
    note = writer.name_turnover(facts)
    assert "2020" in note and "5 个" in note and "3 个" in note and "新进入" in note
    assert not writer.name_turnover({})


def test_editor_uses_the_unique_original_span_even_for_a_long_sentence(monkeypatch):
    source = {"user_brief": "选方向", "prior_questions": [], "facts": {}, "records": {}}
    outline = {"title": "轴承", "sections": [{"id": "decision", "title": "轴承选择"}]}
    phrase = "建议核对输入参数，" + "对照测量设备的采样区间和安装环境，" * 11 + "确认极端工况的安全余量。"
    original = "先检查装配间隙。" + phrase + "其他选项暂缓。"
    draft = {"decision": [{"text": original, "evidence": []},
                          {"text": "对磨损程度作评估。" * 20, "evidence": []}], "trend": []}
    patch = {"at": 1, "reason": "原记录不能确认", "phrase": phrase, "replacement": "结合负载记录核实安全余量。"}
    monkeypatch.setattr(writer, "checked_json", lambda *args: args[-1]({"issues": [], "changes": [patch]}))
    changed = writer.review(None, source, outline, draft)["changes"]["decision-1"]
    assert changed["text"] == "先检查装配间隙。结合负载记录核实安全余量。其他选项暂缓。"
    assert draft["decision"][0]["text"] == original
    for invalid in ("对照测量设备", "从未出现的原句", None):
        patch["phrase"] = invalid
        with pytest.raises(ValueError):
            writer.review(None, source, outline, draft)


@pytest.mark.parametrize("unsupported", [
    "新申请人比例显著上升，建议核查企业信息。",
    "误差补偿电路通过比对消除环境因素引起的定位误差。",
    "该方法能从根本上规避碰撞风险。",
    "该专利仅涉及机械卡扣，未包含任何通信电路。",
    "若摘要未提及内部参数采集，应认定两者无重合。",
    "两种技术仅在断电动作上有词面重叠。",
    "housing一侧设置卡扣按钮。",
    "该结构直接对应用户高频的滤芯更换动作。",
    "主要解决低频结垢问题。",
])
def test_review_rejects_stronger_claims_than_the_measured_evidence(unsupported):
    with pytest.raises(ValueError):
        writer.narrative(unsupported, {"yearly_names": {"2019": {"distinct": 7, "first": 6}}}, {})


def test_incomplete_abstracts_are_allowed_as_hypotheses_or_missing_evidence():
    for valid in ("建议进行高频次拆装循环试验。", "摘要未包含任何通信电路的细节，尚无法确认是否提供该功能。",
                  "若摘要未提及状态反馈，暂缓归类并回查全文。",
                  "不能断言新申请人比例显著上升。应先合并历史曾用名。",
                  "需验证能否消除温漂误差。摘要只提到减小误差。",
                  "两组记录都含有 charging，词面重合不能用来确定技术归属。"):
        writer.narrative(valid, {}, {})


def test_technical_claims_keep_the_object_and_network_meaning_of_the_source():
    network = [{"abstract": "The communication network transmits tasks via a relay node."}]
    with pytest.raises(ValueError, match="中继"):
        writer.check_case("网络传输经过继电节点。", network, {})
    writer.check_case("网络传输经过中继节点。", network, {})
    controller = [{"abstract": "The sensor transmits a control signal to a holder of the device."}]
    with pytest.raises(ValueError, match="控制对象"):
        writer.check_case("传感器信号用于操控无人机飞行。", controller, {})
    writer.check_case("传感器向支架发送控制信号。能否操控飞行，需核对说明书。", controller, {})


def test_action_plan_does_not_inherit_uncited_case_numbers(monkeypatch):
    number = "CN201821439564.5"
    source = {"user_brief": number, "prior_questions": [number], "records": {},
              "facts": {"query": {}}, "saved_directions": [{"technical_difference": number}]}
    monkeypatch.setattr(writer, "checked_json", lambda ctx, stage, prompt, data, check: data)
    data = writer.write_section(None, source, {"title": "验证推荐"}, {"id": "action", "title": "试验"},
                                {"decision": number + "的摘要提到散热底座"})
    assert number not in json.dumps(data, ensure_ascii=False)
    assert "散热底座" in data["recommendation"]


def test_cover_recommendation_is_not_an_example_or_an_unattributed_claim(monkeypatch):
    row = {"title": "Sensor", "abstract": "The sensor determines the angle of the assembly."}
    source = {"user_brief": "先选一种验证方案", "prior_questions": [],
              "facts": {"total": 12, "query": {}, "applicants": {}}, "records": {"EX1": row}}
    section = {"id": "decision", "title": "技术取舍"}
    case = {"point": "传感器适合用来判断组件的姿态变化。", "quote": 1,
            "fact": "传感器记录组件的转角。",
            "test": "复测转角与机械参考值的偏移，检查不同温度条件下的稳定性，留存每个温度点的原始记录和时间戳。"}
    recommendation = ("建议优先验证角度检测，先观察静置偏移再测试移动中的响应。若偏移超过设计要求，暂停后续采购并复核标定数据。"
                      "暂缓修改固定装置，待定位误差来源后再决定是否需要机械调整。")
    monkeypatch.setattr(writer, "checked_json", lambda *args: args[-1]({"cases": {"S1": case}, "conclusion": recommendation}))
    result = writer.write_section(None, source, {"title": "验证推荐"}, section, {})
    assert result[0]["text"].startswith(recommendation)
    assert result[0]["evidence"][0]["number"] == "EX1"
    assert "".join(p["text"] for p in result).count(recommendation) == 1
    assert any(case["fact"] in p["text"] for p in result)


def test_editor_receives_the_ids_used_in_the_manuscript_and_only_the_cited_records(monkeypatch):
    record = {"title": "Valve", "abstract": "The pressure valve limits flow when the inlet pressure rises."}
    number = "WO2020XX123456"
    source = {"user_brief": "选方向", "prior_questions": [], "facts": {}, "records": {number: record, "OTHER": {}}}
    outline = {"title": "阀门", "sections": [{"id": "decision", "title": "验证优先级"}]}
    case = {"text": f"{number} 给出了入口压力发生变化时限制流量的方案。"
                    "核查阀门在重复动作时是否仍然稳定，记录实际流量与设定值的差异。",
            "evidence": [{"number": number, "quote": record["abstract"]}]}
    plan = {"text": "建议先由记录人员复核输入和输出的采样时间，再与仪器现场日志交叉比对，重点检查气温变化下触发条件是否一致。"
                    "在控制精度达标之前，暂缓订购额外设备，并检查上下游的安装条件。", "evidence": []}
    draft = {"decision": [case, plan], "trend": []}

    def review(ctx, task, prompt, data, check):
        assert task == "review"
        assert data["manuscript"]["1"]["sources"] == [number]
        assert "".join(data["manuscript"]["1"]["sentences"].values()) == case["text"]
        assert data["records"] == {number: record}
        return check({"issues": [], "changes": []})

    monkeypatch.setattr(writer, "checked_json", review)
    assert writer.review(None, source, outline, draft)["changes"] == {}


def test_chat_fixed_set_to_strategy_report_and_export(client, source, db_session, monkeypatch):
    from app import exploration
    from app.models import AnalysisResult, PatentApplication
    from test_agent_runtime import _run_message, _plan
    from test_research_strategy import proposal

    a, b = db_session.scalars(select(PatentApplication).where(
        PatentApplication.dataset_version_id == source.dataset_version_id)).all()
    group = exploration.create_selection(db_session, source, None, exploration.Selection(
        version=source.dataset_version_id, scope=source.scope_version_id, ids=[a.id, b.id]))
    db_session.commit()
    def answer(messages, tools=None, on_delta=None):
        assert tools is None
        on_delta("已完成。")
        return {"content": "已完成。"}
    monkeypatch.setattr(model_provider, "stream_chat", answer)
    rejected = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {
        "content": "固定此集合为研究范围并完成语义分类", "selection_id": group["id"], "action": "auto"}})
    assert rejected.status_code == 409 and rejected.json()["code"] == "SCOPE_SELECTION_REQUIRED"
    adopted = client.post(f"/api/projects/{source.id}/explore/scope", json={"operation": "replace",
        "selection_id": group["id"], "expected_revision": source.revision,
        "expected_scope_version_id": source.scope_version_id, "confirmed": True, "confirm_all": True})
    assert adopted.status_code == 200, adopted.text
    turn = client.post(f"/api/projects/{source.id}/conversations", json={"initial_message": {
        "content": "完成语义分类", "semantic_mode": "full", "action": "auto"}}).json()

    def finish(turn):
        jobs.execute_run(turn["run_id"])
        run = client.get(f"/api/runs/{turn['run_id']}").json()
        assert run["status"] == "succeeded", (run.get("error"), run.get("input_request"))
        return run["result"]

    first = finish(turn)
    analysis = db_session.get(AnalysisResult, first["analysis_id"])
    assert analysis.scope_version_id == adopted.json()["scope_version_id"]
    assert set(analysis.patent_ids) == {a.id, b.id}
    assert analysis.summary["semantic"]["total_count"] == 2

    def script():
        yield "load_agent_skill", {"name": "patent-research-strategy"}
        yield "prepare_agent_action", _plan("analyze", semantic_mode="off", research_intent="continue")
        context = yield "get_agent_context", {"request": {"project_id": source.id}}
        task = yield "save_research_strategy", {"request": {"project_id": source.id,
            "expected_revision": context["context"]["revision"], "analysis_id": analysis.id,
            "agent_model": "controlled-host", "directions": [{**proposal(a), "goal_fit": "对比移动平台着陆",
            "technical_difference": f"{a.application_number} 与 {b.application_number} 的摘要相同，需进一步核实。",
            "comparisons": [{"application_id": b.id, "quote": b.abstract}]}]}, "idempotency_key": "strategy"}
        assert "error" not in task, task
        return "已保存布局计划。"

    conversation = turn["conversation_id"]
    _, state, _, _ = _run_message(client, source, conversation, "生成布局计划", monkeypatch, script())
    director(monkeypatch)
    def follow(question):
        return finish(client.post(f"/api/conversations/{conversation}/messages",
                      json={"content": question, "action": "auto"}).json())
    report = db_session.get(ReportVersion, follow("写一份完整导航报告")["report_version_id"])
    assert report.analysis_id == state["result"]["analysis_id"]
    assert report.scope_version_id == analysis.scope_version_id
    assert report.content["source"]["selection_sha256"] == report.content["source"]["study"]["selection_sha256"]
    blocks = {row["id"]: row.get("text", "") for row in report.content["blocks"]}
    assert "对比移动平台着陆" in blocks["layout-0-fit"]
    assert b.application_number in blocks["layout-0-compare-0"]
    revised = db_session.get(ReportVersion, follow("只改第一段")["report_version_id"])
    assert revised.analysis_id == report.analysis_id
    assert next(row for row in revised.content["blocks"] if row["id"] == "layout-0-fit")["text"] == blocks["layout-0-fit"]
    receipt = follow("导出修订版")
    assert receipt["report_version_id"] == revised.id and receipt["file_id"]


def test_report_discloses_frozen_population_and_nonoverlapping_offices():
    basis = {"sources": [{"file_name": "sample.xlsx"}], "selection_sha256": "abc123",
             "selection_origin": {"label": "封装", "filters": {"ipc": "H01L23/", "ipc_exact": False}},
             "office_years": {"CN": {"2024": 3}, "US": {"2016": 2}},
             "views": {"technology": {"data": {"taxonomy": {"methods": [{"label": "互连", "count": 2}]}}}}}
    nodes = writer.method_nodes({"total": 5, "query": {}, "scope": {}}, basis)
    value = json.dumps(nodes, ensure_ascii=False)
    assert "IPC 包含 H01L23/" in value and "没有共同覆盖的申请年" in value and "互连" in value

def test_one_request_classifies_saves_evidence_and_exports_new_report(client, db_session, source, monkeypatch):
    from test_research_strategy import proposal
    from app.models import AnalysisResult, PatentApplication
    semantic = model_provider.chat
    director(monkeypatch)
    writing = model_provider.chat
    row = db_session.scalar(select(PatentApplication).where(PatentApplication.dataset_version_id == source.dataset_version_id))

    def answer(messages, tools=None):
        data = json.loads(messages[-1]["content"])
        if "abstracts" in data:
            return {"content": json.dumps({"mechanisms": {k: "相机" for k in data["abstracts"]}, "variable": "定位误差"})}
        if "coverage" in data and "question" in data:
            return {"content": json.dumps({"directions": [{**proposal(row), "goal_fit": "移动平台",
                "technical_difference": "两者都描述相机，尚无差异证据", "evidence_gaps": ["缺少实验"],
                "evidence": {"EXAMPLE-0": "Q1"}, "comparisons": {"EXAMPLE-1": "Q1"}}]})}
        if isinstance(data.get("records"), list) or set(data) <= {"elements", "methods", "scenarios"}:
            return semantic(messages, tools)
        if set(data) == {"question"}:
            return {"content": json.dumps({"product": "相机", "translations": ["camera"]})}
        return writing(messages, tools)

    monkeypatch.setattr(model_provider, "chat", answer)
    run = send(client, source.id, "请为相机团队开展专利导航研究，分析移动平台着陆方案")
    jobs.execute_run(run)
    result = client.get(f"/api/runs/{run}").json()
    assert result["status"] == "succeeded", (result.get("error"), result.get("input_request"))
    data = result["result"]
    version = db_session.get(ReportVersion, data["report_version_id"])
    analysis = db_session.get(AnalysisResult, version.analysis_id)
    assert analysis.summary["semantic"]["total_count"] == 2
    blocks = version.content["document"]["content"]
    phase = next(i for i, b in enumerate(blocks) if b.get("attrs", {}).get("id") == "layout-0-phase-0")
    assert blocks[phase + 1]["type"] == "table"
    assert [a["analysis_id"] for a in result["activities"] if a["kind"] == "analyze"] == [analysis.id]
    assert result["activities"][-1]["file_id"] == data["file_id"]
    assert analysis.views["roadmap"]["data"]["items"][0]["counterexample_search"]["results"]
    assert client.get(data["download_url"]).content.startswith(b"PK")


def test_autonomous_intent_and_source_limits():
    from app.autonomous_study import resolve_quotes
    from app.conversation_routing import complete_request
    from app.study_evidence import APPLICATION_NUMBER
    assert complete_request("请帮我开展投影仪专利导航研究")
    assert not complete_request("如何开展专利导航研究？")
    assert not complete_request("请解释专利导航研究的步骤")
    assert not complete_request("做全流程研究，暂不导出")
    assert APPLICATION_NUMBER.findall("核对 PCT/IT2021/050093") == ["PCT/IT2021/050093"]
    source = {"A": {"id": "a", "quotes": {"Q1": "原文一", "Q2": "原文二"}}}
    assert len(resolve_quotes(source, {"A": "Q1,Q2"})) == 2
    with pytest.raises(ValueError):
        resolve_quotes(source, {"A": "Q1,Q3"})


def test_strategy_review_keeps_each_mechanism_with_its_source():
    from app.autonomous_study import comparison_text

    cases = {"evidence": ["A", "B"], "comparisons": ["C"]}
    data = {"mechanisms": {"C": "间隙报警", "B": "寿命预测", "A": "振动诊断"}, "variable": "预警提前量"}
    result = comparison_text(cases, data)
    assert "支持申请 B（寿命预测）" in result and "对照申请 C（间隙报警）" in result
    del data["mechanisms"]["B"]
    with pytest.raises(ValueError):
        comparison_text(cases, data)
