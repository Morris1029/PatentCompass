from datetime import date
from types import SimpleNamespace

from app.study_evidence import StudyQuery, summarize


def patent(number, title, abstract="", names=(), year=2020):
    return SimpleNamespace(id="p" + number, application_number=number, dataset_version_id="sample",
                           application_date=date(year, 2, 1), applicants=names, countries=["CA"],
                           title=title, abstract=abstract, source_sheet="data", source_row=int(number),
                           ipc_codes=["X01", "X01"])


def test_literal_sets_use_separate_fields_and_whole_application_not_synonyms():
    rows = [patent("1", "Smooth landing", "gear"), patent("2", "gear", "LANDING gear"),
            patent("3", "平稳降落", "起落架"), patent("4", "gear", "gear")]
    result = summarize(rows, StudyQuery(literal=["landing", "landing gear", "Landing"]))
    assert result["literal"] == {"landing": 2, "landing gear": 1}
    assert result["intersection"] == 1 and result["union"] == 2
    assert {row["application_number"] for row in result["records"]} == {"1", "2"}
    assert result["total"] == 4


def test_exact_applicant_count_joint_credits_and_local_years():
    rows = [patent("1", "A", names=["ABC", "ABC", "DEF"]),
            patent("2", "B", names=["ABCX", "DEF"]), patent("3", "C", names=["ABC"], year=2022)]
    result = summarize(rows, StudyQuery(applicants=["ABC", "DEF"], start=2019, end=2021))
    assert result["total"] == 2 and result["yearly"] == {2019: 0, 2020: 2, 2021: 0}
    assert result["applicants"] == {"ABC": 1, "DEF": 2}
    assert result["joint"] == {"ABC": 1, "DEF": 2}
    assert result["applicant_ipc"]["DEF"] == {"X01": 2}
    assert result["difference"] == -1


def test_query_examples_include_requested_number_and_distinguish_zero_hits():
    rows = [patent(str(i), "sensor") for i in range(1, 101)]
    rows.append(patent("101", "power monitor", "smart grid inspection"))
    result = summarize(rows, StudyQuery(concepts=["grid inspection"], numbers=["76"]))
    assert {row["application_number"] for row in result["records"]} == {"76", "101"}
    zero = summarize(rows, StudyQuery(literal=["nonexistent"]))
    assert zero["records"] == [] and zero["union"] == 0 and zero["total"] == 101


def test_ambiguous_names_are_disclosed_as_candidates_not_merged_or_mistaken_for_zero():
    from app.study_evidence import name_candidates
    names = {"SZ AMP LTD": 2, "SZ AMP IMAGING LTD": 1, "BRAVO LABS LTD": 1}
    query = StudyQuery(applicants=["AMP", "Bravo Labs"])
    candidates = name_candidates(names, query, "安普和布拉沃差多少")
    assert candidates == {"AMP": {"SZ AMP LTD": 2, "SZ AMP IMAGING LTD": 1}, "Bravo Labs": {"BRAVO LABS LTD": 1}}
    assert name_candidates(names, query, "只对比 AMP 和 Bravo Labs 两个原名") == {}
    assert name_candidates(names, StudyQuery(applicants=["MP"]), "查一查甲公司") == {}


def test_concept_recall_accepts_close_word_pairs_without_changing_user_literal_counts():
    rows = [patent("1", "METHOD FOR WIND TURBINE INSPECTION"), patent("2", "wind"), patent("3", "no", "turbine")]
    result = summarize(rows, StudyQuery(literal=["turbine inspection procedure"], concepts=["wind turbine inspection example"]))
    assert result["literal"] == {"turbine inspection procedure": 0}
    assert [r["application_number"] for r in result["records"]] == ["1"]


def test_yearly_applicant_series_full_counts_without_merging_or_duplicate_names():
    rows = [patent("1", "Lens", names=["A", "B", "A"], year=2020),
            patent("2", "Lens", names=["A"], year=2021), patent("3", "Lens", names=["B2"], year=2022)]
    result = summarize(rows, StudyQuery(end=2021))
    assert result["total"] == 2
    assert result["applicant_years"] == {"A": {2020: 1, 2021: 1}, "B": {2020: 1}}
    selected = summarize(rows, StudyQuery(applicants=["B", "B2"]))
    assert selected["applicant_years"] == {"B": {2020: 1}, "B2": {2022: 1}}


def test_annual_name_counts_ignore_rank_cutoff_and_pre_period_appearances():
    rows = [patent("23", "Lens", names=["X"], year=2020),
            patent("24", "Lens", names=["X", "X", "A"], year=2022),
            patent("25", "Lens", names=["A", "B"], year=2023)]
    rows.extend(patent(str(i), "Lens", names=[f"NAME {i}"], year=2023) for i in range(13))
    result = summarize(reversed(rows), StudyQuery(start=2021, end=2023))
    assert result["yearly_names"] == {2021: {"distinct": 0, "first": 0}, 2022: {"distinct": 2, "first": 2},
                                      2023: {"distinct": 15, "first": 14}}
    assert len(result["applicant_years"]) == 12
