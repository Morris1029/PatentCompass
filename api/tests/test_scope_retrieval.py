"""The review set is independent of paging, example counts and ranking limits."""

from datetime import date
from types import SimpleNamespace

import pytest

from app import scope_retrieval as search
from app.config import get_settings
from app.errors import AppError
from app.models import PatentApplication
from test_capabilities import dataset, records


@pytest.mark.parametrize("answer,added,failed", [
    ('{"include":{"2":0},"exclude":[1]}', 1, 0),
    ('{"include":{"2":3},"exclude":[1]}', 0, 2),
    ('{"include":{},"exclude":[1,1]}', 0, 2),
])
def test_auto_screen(monkeypatch, answer, added, failed):
    from app import model_provider
    monkeypatch.setattr(search, "get_settings", lambda: SimpleNamespace(llm_enabled=True))
    def respond(messages):
        if "独立核验" in messages[0]["content"]:
            return {"content": '{"include":{"1":0},"exclude":[]}'}
        return {"content": answer}

    monkeypatch.setattr(model_provider, "chat", respond)
    ctx = SimpleNamespace(check_cancelled=lambda: None, emit=lambda *args: None)
    result = {"method": {"counts": {"review": 2}}, "items": [
        {"status": "review", "title": title, "abstract": "", "sources": ["hybrid"]} for title in ("扫地机", "无人驾驶飞行器控制")
    ]}
    search.screen_candidates(ctx, {"industry": "无人机", "groups": [["无人机"]]}, result)
    assert result["method"]["counts"] == {"review": 0, "include": added, "exclude": 2 - added}
    assert result["method"]["screen_fallback"] == failed
    if added:
        assert "无人驾驶飞行器" in result["items"][0]["reason"]


@pytest.mark.parametrize("text,expected", [
    ("An unmanned vehicle with a chassis", False),
    ("A flight vehicle with rotors", False),
    ("水下机器人", False),
    ("無人航空機のリスク評価", True),
    ("An unmanned air craft rotor structure", True),
])
def test_uav_requires_unmanned_flight_evidence(text, expected):
    item = {"title": text, "abstract": "", "sources": ["hybrid"]}
    assert search._uav_evidence(item) == expected


@pytest.mark.parametrize("abstract,expected", [
    ("A takeoff/landing apparatus for making a flight device take off/land, which can stably float on water.", "exclude"),
    ("A drone autonomously lands on a floating platform at sea.", "include"),
    ("控制无人机自动降落在海上浮动平台上。", "include"),
])
def test_floating_platform_requires_landing_control(monkeypatch, abstract, expected):
    monkeypatch.setattr(search, "get_settings", lambda: SimpleNamespace(llm_enabled=True))
    monkeypatch.setattr(search, "_screen_batch", lambda *a, **kw: {"1": abstract})
    plan = search.plan_search("研究无人机海上浮动平台自主降落技术")
    item = {"title": "Takeoff/landing apparatus", "abstract": abstract, "sources": ["ipc"], "status": "review"}
    result = {"method": {"counts": {}}, "items": [item]}
    search.screen_candidates(None, plan, result)
    assert item["status"] == expected
    assert result["method"]["screen_added"] == int(expected == "include")


def test_abstract_keyword_gets_independent_check(monkeypatch):
    from app import model_provider
    monkeypatch.setattr(search, "get_settings", lambda: SimpleNamespace(llm_enabled=True))
    def respond(messages):
        assert "独立核验" in messages[0]["content"]
        return {"content": '{"include":{"1":1},"exclude":[]}'}

    monkeypatch.setattr(model_provider, "chat", respond)
    ctx = SimpleNamespace(check_cancelled=lambda: None, emit=lambda *args: None)
    result = {"method": {"counts": {}}, "items": [
        {"status": "review", "sources": ["keywords"], "title": "信标", "abstract": "引导无人机自主飞行。"}
    ]}
    search.screen_candidates(ctx, {"industry": "无人机", "groups": [["无人机"]]}, result)
    assert result["items"][0]["status"] == "include"
    assert "引导无人机自主飞行" in result["items"][0]["reason"]


@pytest.mark.parametrize("text,change", [
    ("查全库有没有相关专利", None),
    ("全库有没有无人机专利？请分析", None),
    ("分析全库有没有洗碗机", None),
    ("分析全部 2020 年申请", None),
    ("请搜遍全库查找洗碗机，并统计数量", None),
    ("对无人机做全流程研究", None),
    ("请基于当前研究范围进行全量语义分类", None),
    ("分析当前范围内所有申请", None),
    ("分析2020年所有专利", None),
    ("研究无人机所有专利", None),
    ("研究整个项目", None),
    ("不要分析全部专利，仅看当前项目", None),
    ("对全部 2 万件做总体分析", "whole"),
    ("请对这两万件专利做分析", "whole"),
    ("对2w件做总体统计", "whole"),
    ("分析 20,000 件申请", "whole"),
    ("按这个库全部申请做分析", "whole"),
    ("全库统计", "whole"),
    ("再到全库找找", "add"),
    ("请补充检索，增加英文同义词", "add"),
    ("改做无人机自主降落", "replace"),
    ("把研究范围限定到近五年", "narrow"),
    ("其中近五年有哪些", None),
])
def test_scope_change(text, change):
    assert search.is_scope_change(text) == change


@pytest.mark.parametrize("question,subject", [
    ("请统计无人机专利数量", "无人机"),
    ("我要做洗碗机的专利导航研究", "洗碗机"),
    ("换个主题研究洗碗机", "洗碗机"),
    ("更换研究主题为洗碗机", "洗碗机"),
    ("改为研究洗碗机", "洗碗机"),
    ("请把研究对象改成洗碗机", "洗碗机"),
    ("全库有没有无人机专利", "无人机"),
    ("请对洗碗机领域进行全流程研究并输出导航报告", "洗碗机"),
    ("帮我研究一下无人机专利", "无人机"),
    ("研究2019至2022年申请人是大疆的无人机申请", "无人机"),
    ("只选IPC是 A47L15/00 的专利", ""),
    ("把研究范围限定到近五年", ""),
    ("请分析现有专利样本", ""),
    ("请生成并保存态势分析", ""),
    ("请基于当前研究范围进行全量语义分类", ""),
    ("请基于当前研究范围和数据完成统计分析，不做语义分类。", ""),
    ("请基于当前研究范围和数据完成完整语义分析。", ""),
    ("请基于当前检索到的专利、研究目标和范围，生成候选方向、文本形式的布局计划。", ""),
    ("请补充检索，增加英文同义词", ""),
])
def test_topic_survives_command_words(question, subject):
    assert search.plan_search(question)["filters"]["q"].split(" OR ")[0] == subject


def test_report_audience_and_parallel_paths_are_not_required_keywords():
    question = "为研发团队生成一份视觉识别专利导航报告，比较图像增强与特征融合两条路线。"
    plan = search.plan_search(question, {"industry": "计算机视觉", "goal": question})
    assert plan["industry"] == "视觉识别"
    assert plan["groups"] == [["视觉识别", "visual recognition", "image recognition"]]
    assert [g[0] for g in plan["branches"]] == ["图像增强", "特征融合"]
    assert "研发团队" not in plan["boundary"] and "比较" not in plan["boundary"]
    assert search.plan_search("请为产品团队撰写一份洗碗机专利导航报告")["industry"] == "洗碗机"
    assert search.plan_search("为研发团队生成一份专利导航报告")["clarification"]
    assert search.plan_search("请帮我" + question)["industry"] == "视觉识别"
    assert search.plan_search("请只研究无人机飞行技术，不要扩大范围")["groups"][1] == ["飞行", "flight", "flying"]


def test_plan_separates_intent_and_hard_constraints():
    plan = search.plan_search("帮我研究无人机自主降落技术的发展趋势和主要竞争企业。",
                              {"industry": "无人机", "query": {"concepts": ["drone landing"]}})
    assert not plan["clarification"]
    assert "UAV".casefold() in plan["groups"][0]
    assert "autonomous landing" in plan["groups"][1]
    assert "发展趋势" not in plan["filters"]["q"] and "竞争" not in plan["filters"]["q"]
    assert plan["goal"] == "发展趋势和主要竞争企业"
    assert search.plan_search("帮我写报告")["clarification"]
    assert search.plan_search("分析中国地区的无人机专利")["clarification"]
    assert search.plan_search("再到全库找找", {"industry": "无人机"})["industry"] == "无人机"
    assert search.plan_search("研究无人机自主降落", {"query": {"literal": ["无人机"]}})["groups"] == plan["groups"]
    assert search.plan_search("帮我分析2021年至2023年申请人是大疆的无人机专利，排除电池")["filters"] == {
        "q": "无人机 OR unmanned aerial vehicle OR uav OR drone OR unmanned aircraft OR unmanned air craft OR 無人航空機 OR ドローン OR 무인항공기 OR 드론", "start": 2021, "end": 2023,
        "applicant": "大疆", "exclude": "电池", "ipc": "",
    }


def test_original_industry_anchors_arbitrary_subjects_without_adding_an_inferred_filter():
    plan = search.plan_search("帮我研究储能系统的热管理技术发展趋势和竞争格局", {"industry": "储能系统"})
    assert plan["groups"] == [["储能系统"], ["热管理"]]
    assert plan["goal"] == "技术发展趋势和竞争格局"
    assert search.plan_search("研究钙钛矿光伏组件的发展趋势", {"industry": "太阳能"})["groups"] == [["钙钛矿光伏组件"]]
    assert search.plan_search("请分析现有专利样本", {"industry": "钙钛矿光伏组件"})["groups"] == [["钙钛矿光伏组件"]]
    assert search.plan_search("请分析现有专利样本")["clarification"]


def test_model_expansions_preserve_technical_boundaries_and_manual_overrides():
    route = {"industry": "储能系统", "term_groups": [["储能系统", "energy storage system"],
             ["热管理", "thermal management"], ["竞争格局", "competition"], ["飞机", "aircraft"]],
             "ipc_hints": ["H01M10/60", "unverified"]}
    question = "帮我研究储能系统的热管理技术发展趋势和竞争格局"
    plan = search.plan_search(question, route)
    assert plan["groups"] == [["储能系统", "energy storage system"], ["热管理", "thermal management"]]
    assert plan["ipc_hints"] == ["H01M10/60"] and not plan["filters"]["ipc"]
    edited = search.plan_search(question, route, {"q": "motor"})
    assert edited["groups"] == [["motor"]] and not edited["ipc_hints"]


def test_plan_edits_preserve_query_and_exclusions():
    question = "分析洗碗机技术发展趋势，排除洗涤剂和测试装置"
    plan = search.plan_search(question)
    assert plan["filters"]["q"] == "洗碗机 OR dishwasher OR dish washer OR dishwashing machine"
    assert plan["exclude"] == ["洗涤剂", "测试装置"]
    edited = search.plan_search(question, filters={**plan["filters"], "start": "2020"})
    assert edited["groups"] == plan["groups"] and edited["exclude"] == plan["exclude"]
    assert edited["filters"]["start"] == 2020
    assert search.plan_search(question, filters={"q": ""})["clarification"]
    assert search.plan_search(question, filters={"q": "", "applicant": "  "})["clarification"]
    assert not search.plan_search(question, filters={"q": "", "ipc": "A47L15"})["groups"]
    with pytest.raises(AppError, match="开始年份"):
        search.plan_search(question, filters={"start": 2024, "end": 2022})


def test_abstract_mentions_and_translations_require_review(db_session, dataset):
    _, version, (drone, battery) = dataset
    battery.abstract = "A household appliance suitable for use in a dishwasher or washing machine."
    db_session.flush()
    result = search.retrieve(db_session, version.id, search.plan_search("分析洗碗机"))
    assert [(item["id"], item["status"]) for item in result["items"]] == [(battery.id, "review")]
    plan = search.plan_search("分析相机", {"query": {"concepts": ["camera"]}})
    result = search.retrieve(db_session, version.id, plan)
    assert [(item["id"], item["status"]) for item in result["items"]] == [(drone.id, "review")]


@pytest.mark.parametrize("question,terms,title,abstract", [
    ("无人机", None, "無人航空機のリスク評価", "飛行"),
    ("无人机", "UAV OR unmanned aerial vehicle", "Method for controlling an unmanned aerial vehicle", "A UAV"),
    ("洗碗机", None, "Dish washer", "The dishwasher includes a tub"),
    ("洗碗机", None, "Domestic dishwashing machine and method", "A water circuit"),
])
def test_title_synonym_precedes_abstract_alias(db_session, dataset, question, terms, title, abstract):
    _, version, (row, _) = dataset
    row.title, row.abstract = title, abstract
    db_session.flush()
    plan = search.plan_search(question, filters={"q": terms} if terms else None)
    items = search.retrieve(db_session, version.id, plan)["items"]
    item = next(item for item in items if item["id"] == row.id)
    assert item["status"] == "include" and "标题命中" in item["reason"]


def test_related_terms_exclude_analysis_tasks_and_duplicate_aliases():
    concepts = ["UAV", "fl ight control", "semantic classification", "patent landscape",
                "competitor analysis", "技术发展趋势", "Flight Control"]
    plan = search.plan_search("研究无人机技术发展趋势", {"query": {"concepts": concepts}})
    assert plan["related"] == ["flight control"]


def test_uav_ipc_and_explicit_subject_identify_parts_without_widening_specific_topics():
    row = SimpleNamespace(id="x", application_number="N", application_date=None, ipc_codes=["B64C39/02"],
                          title="Rotor structure", abstract="The present invention relates to an unmanned air craft rotor structure.")
    plan = search.plan_search("研究无人机")
    assert search._review(row, plan, set())["status"] == "include"
    assert search._review(row, search.plan_search("研究无人机自主降落"), set())["status"] != "include"
    row.abstract = "The invention relates to a sensor for devices such as an unmanned air craft."
    assert search._review(row, plan, set())["status"] == "review"


def test_direct_uav_flight_support_does_not_require_a_title_hit():
    plan = search.plan_search("研究无人机")
    row = SimpleNamespace(id="x", application_number="N", application_date=None, ipc_codes=[],
                          title="Guidance system", abstract="Supports autonomous flight of one or more UAVs.")
    assert search._review(row, plan, set())["status"] == "include"
    row.abstract = "Supports navigation of vehicles such as drones."
    assert search._review(row, plan, set())["status"] == "review"


def test_relevance_and_degraded_retrieval(db_session, dataset):
    _, version, (drone, battery) = dataset
    battery.abstract = "Robot arm transferring a drone from a landing pad to storage."
    battery.title = "Robot-automated drone station"
    db_session.flush()
    plan = search.plan_search("研究无人机自主降落技术的发展趋势")
    result = search.retrieve(db_session, version.id, plan)
    items = {item["id"]: item for item in result["items"]}
    assert items[drone.id]["status"] == "include"
    assert items[battery.id]["status"] == "review"
    assert "landing" in items[battery.id]["reason"]
    assert result["method"]["fallback_code"] == "MODEL_NOT_CONFIGURED"
    assert search.retrieve(db_session, version.id, plan, within_ids=[])["items"] == []
    assert search.retrieve(db_session, version.id, search.plan_search("研究全钒液流电池"))["items"] == []
    assert search.retrieve(db_session, version.id, search.plan_search("按全库做分析"))["method"]["counts"]["include"] == 2


def test_large_keyword_set_survives_hybrid_ranking_and_fields(db_session, dataset, monkeypatch):
    _, version, (other, old) = dataset
    other.title = "A housing"
    other.abstract = "Injection molding"
    old.title = "洗碗机"
    old.applicants = ["B"]
    old.ipc_codes = ["B64"]
    patents = [PatentApplication(dataset_version_id=version.id, title=f"Dishwasher {i}", abstract="",
               application_number=f"APP{i}", application_date=date(2024, 1, 1), applicants=["A"], ipc_codes=["A47L15"],
               source_sheet="test", source_row=i) for i in range(510)]
    db_session.add_all(patents)
    db_session.flush()
    for key in ("embedding_model", "embedding_base_url", "embedding_api_key"):
        monkeypatch.setattr(get_settings(), key, "stub")
    ranked = [p.id for p in patents[:499]] + [other.id]
    monkeypatch.setattr(search, "_ranked_ids", lambda *args: (ranked, {}))
    result = search.retrieve(db_session, version.id, search.plan_search("分析洗碗机", filters={"start": 2024}))
    items = {item["id"]: item for item in result["items"]}
    assert len(items) == len(result["items"]) == 511
    assert items[other.id]["status"] == "review"
    assert result["method"]["counts"]["keywords"] == result["method"]["counts"]["include"] == 510
    assert result["method"]["truncated"]
    assert result["method"]["counts"]["hybrid"] == 500
    plan = search.plan_search("分析洗碗机", filters={"ipc": "A47L15", "applicant": "A", "exclude": "Dishwasher 1"})
    result = search.retrieve(db_session, version.id, plan, within_ids=[old.id, other.id, patents[1].id])
    assert [(i["id"], i["status"]) for i in result["items"]] == [(patents[1].id, "exclude")]


def test_ipc_is_supplemental_and_vector_failure_does_not_widen_scope(db_session, dataset, monkeypatch):
    _, version, (drone, battery) = dataset
    battery.ipc_codes = ["A47L15/00"]
    db_session.flush()
    for key in ("embedding_model", "embedding_base_url", "embedding_api_key"):
        monkeypatch.setattr(get_settings(), key, "stub")

    def failed(*args):
        raise AppError(502, "MODEL_REQUEST_FAILED", "private detail")

    monkeypatch.setattr(search, "_ranked_ids", failed)
    result = search.retrieve(db_session, version.id, search.plan_search("分析洗碗机"))
    assert [(i["id"], i["status"]) for i in result["items"]] == [(battery.id, "review")]
    assert result["method"]["fallback_code"] == "MODEL_REQUEST_FAILED"
    assert "private detail" not in result["method"]["fallback_reason"]
    assert search.retrieve(db_session, version.id, search.plan_search("分析 IPC A47L15/00"))["items"][0]["status"] == "include"
