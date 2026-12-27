"""Offline checks for small civil navigation reports. No database fixtures or provider calls."""
import unittest

from app.conversation_report import _small_sample_records
from app.navigation_writer import decision_topic, figure_note, narrative


class WaterReportTests(unittest.TestCase):
    def test_dishwasher_counts_and_tied_cutoff(self):
        from app.navigation_chapters import _leader_text
        from patentcompass_core.charts import build_chart_options
        from patentcompass_core.rich_rendering import _print_option
        rows = [{"label": label, "count": count} for label, count in
                zip(["A47L15/42", "A47L15/48", "A47L15/00", "A47L15/16"], [6, 5, 1, 1])]
        self.assertIn("末位并列", _leader_text(rows))
        self.assertNotIn("末位并列", _leader_text(rows[:3]))
        option = build_chart_options({"title": "洗碗机分类", "rows": rows, "kind": "ipc"})
        for spec in (option, _print_option(option)):
            self.assertEqual(spec["xAxis"]["minInterval"], 1)
            self.assertEqual(spec["series"][0]["data"], [6, 5, 1, 1])

    def test_boundary_case_can_also_support_a_comparison(self):
        from app.navigation_writer import section_cases
        source = {"records": dict.fromkeys(["lid", "seal", "flow", "extra"]), "facts": {}}
        plan = {"cases": ["seal", "lid", "flow"], "topic": "choice"}
        for kind in ("decision", "comparison"):
            self.assertEqual(section_cases(kind, source, plan), plan["cases"])
        self.assertEqual(section_cases("challenge", source, plan), ["flow"])
        source["route_cases"] = [["seal"], ["lid"]]
        self.assertEqual(section_cases("comparison", source, plan), ["seal", "lid"])

    def test_comparison_does_not_reorder_the_action_plan(self):
        from app.navigation_writer import check_local_conclusion
        with self.assertRaisesRegex(ValueError, "另排"):
            check_local_conclusion("choice", "comparison", "建议先按主要用途核实变色依据。")
        with self.assertRaisesRegex(ValueError, "另排"):
            check_local_conclusion("choice", "landscape", "流路输出路径暂缓。")
        check_local_conclusion("choice", "comparison", "若计数与寿命无关联，不能作为提示依据。")
        check_local_conclusion("choice", "action", "建议先查验变色条件。")

    def test_counter_is_not_evidence_of_a_replacement_alert(self):
        from app.navigation_writer import check_case
        lid = {"abstract": "A counter records operations of the lid."}
        with self.assertRaisesRegex(ValueError, "计数原文"):
            check_case("更换提示依据是操作次数。", [lid], {})
        check_case("操作次数能否用于更换提示仍需核实。", [lid], {})
        check_case("变色用于到期提示。", [{"abstract": "Color indicates expiration."}], {})

    def test_scope_preserves_rank_and_never_adds_an_unfrozen_record(self):
        items = [{"kind": "patent", "content": {"application_number": n, "abstract": "water filter"}}
                 for n in ("A", "B", "C")]
        basis = {"summary": {"application_count": 3}, "evidence": items}
        ranked = {"C": {"abstract": "water filter"}}
        self.assertEqual(list(_small_sample_records(ranked, basis)), ["C", "A", "B"])
        self.assertEqual(list(ranked), ["C"])
        self.assertEqual(_small_sample_records({"D": {}}, basis), {"D": {}})
        items.pop()
        self.assertEqual(_small_sample_records(ranked, basis), ranked)

    def test_multilingual_dishwasher_candidates_respect_frozen_set_and_budget(self):
        items = [{"kind": "patent", "content": {"application_number": n, "abstract": abstract}}
                 for n, abstract in enumerate(("Dishwasher", "Wärmepumpe", "Dishes", "Wärmetauscher", "Air flow"), 1)]
        basis = {"summary": {"application_count": len(items)}, "evidence": items}
        ranked = {3: {"abstract": "Dishes"}}
        self.assertEqual(list(_small_sample_records(ranked, basis)), [3, 1, 2, 4, 5])
        items[0]["content"]["abstract"] = "餐具" * 2100
        self.assertEqual(_small_sample_records(ranked, basis), ranked)
        items.pop()
        self.assertEqual(_small_sample_records(ranked, basis), ranked)

    def test_discontinuous_years_do_not_imply_a_continuous_series(self):
        from patentcompass_core.charts import build_chart_options
        for years, expected in [([2007], "bar"), ([2007, 2014, 2025], "bar"), ([2023, 2024], "line")]:
            rows = [{"label": year, "count": 1} for year in years]
            option = build_chart_options({"title": "滤水样本", "kind": "yearly", "rows": rows})
            self.assertEqual(option["series"][0]["type"], expected)
            self.assertEqual(option["xAxis"]["data"], list(map(str, years)))
            self.assertEqual(option["series"][0]["data"], [1] * len(years))

    def test_missing_and_tied_years(self):
        def note(rows):
            return figure_note("trend", {"total": sum(rows.values()), "yearly": rows})
        self.assertIsNone(note({}))
        self.assertIn("无法比较", note({"2007": 1}))
        self.assertIn("数量相同", note({"2007": 1, "2014": 1, "2025": 1}))
        self.assertIn("2007、2025 年各有 2 件，并列最多", note({"2007": 2, "2014": 1, "2025": 2}))
        self.assertIn("2025 年有 2 件", note({"2007": 1, "2025": 2}))

    def test_tied_ipc_uses_table_and_frozen_coverage(self):
        from app.navigation_chapters import chapters
        from app.study_evidence import selection_hash
        ids = ["water-a", "water-b"]
        chart = {"kind": "ipc", "provenance": {"application_ids": ids},
                 "data": {"rows": [{"label": value, "count": 1} for value in ["C02F1/00", "B01D27/10"]]}}
        basis = {"summary": {"application_count": 2}, "scope": {"coverage": "抽取两份净水摘要"},
                 "selection_sha256": selection_hash(ids), "charts": [chart], "evidence": []}
        sections = {key: [] for key in ("methods", "decision", "trend", "comparison", "challenge",
                                        "landscape", "action", "sources")}
        outline = {"sections": [{"id": key, "title": key} for key in sections]}
        _, content = chapters(basis, "滤芯", sections, outline)
        self.assertIn("抽取两份净水摘要", str(content["methods"]))
        self.assertEqual(content["technology"][-1]["type"], "table")
        self.assertNotIn("reportChart", str(content))
        self.assertIn("暂不比较地域布局", str(content["landscape"]))

    def test_research_question_is_not_the_research_limitation(self):
        def topic(brief):
            return decision_topic({"facts": {}, "prior_questions": [], "user_brief": brief})
        self.assertEqual(topic("比较滤芯密封和计数。不能推断市场趋势。"), "choice")
        self.assertEqual(topic("回顾各申请年的收录趋势，不要推断市场增长。"), "annual")

    def test_annual_counts_match_frozen_analysis_before_authoring(self):
        from app.conversation_report import _verify_frozen_basis
        from app.errors import AppError
        basis = {"selection_sha256": "water", "summary": {"application_count": 1,
                 "yearly": [{"year": 2020, "count": 1}]}, "charts": []}
        facts = {"selection_sha256": "water", "total": 1, "yearly": {"2020": 1}}
        _verify_frozen_basis(facts, basis)
        for bad in [dict(facts, yearly={"2021": 1}), dict(facts, selection_sha256="other")]:
            with self.assertRaises(AppError):
                _verify_frozen_basis(bad, basis)

    def test_saved_quote_must_match_the_cited_original(self):
        from app.conversation_report import _check_citations
        from app.errors import AppError
        basis = {"evidence": [{"kind": "patent", "application_id": "one", "content": {
            "application_number": "A", "abstract": "A filter  for water"}}]}
        ref = {"field": "abstract", "quote": "filter for water", "number": "A"}
        sections = {"comparison": [{"evidence": [ref]}]}
        _check_citations(sections, basis)
        for change in ({"number": "B"}, {"quote": "automatic replacement"}, {"field": "applicants"}):
            with self.assertRaises(AppError):
                _check_citations({"comparison": [{"evidence": [{**ref, **change}]}]}, basis)

    def test_chart_rejects_wrong_values_year_or_members_even_with_same_count(self):
        from app.navigation_chapters import verify_chart_counts
        from app.errors import AppError
        summary = {"yearly": [{"year": 2014, "count": 1}]}
        chart = {"kind": "yearly", "data": {"rows": [{"label": "2014", "count": 1}]},
                 "provenance": {"application_ids": ["a"]}, "selections": {"values": {"2014": ["a"]}},
                 "option": {"xAxis": {"data": ["2014"]}, "series": [{"data": [1]}]}}
        verify_chart_counts(chart, summary)
        for change in ({"xAxis": {"data": ["2024"]}}, {"series": [{"data": [2]}]}):
            with self.assertRaises(AppError):
                verify_chart_counts(dict(chart, option={**chart["option"], **change}), summary)
        with self.assertRaises(AppError):
            verify_chart_counts(dict(chart, selections={"values": {"2014": ["b"]}}), summary)

    def test_rejection_points_to_the_quantity(self):
        with self.assertRaisesRegex(ValueError, "两件"):
            narrative("两件申请比较滤芯。", {"yearly": {}, "total": 3, "query": {}}, {})
