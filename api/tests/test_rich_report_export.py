from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile
import base64

from docx import Document

from patentcompass_core.report_document import canonical_content
from patentcompass_core.rendering import build_docx
from test_report_document import document, paragraph


def test_rich_word_exports_format_tables_frozen_figures_sources_and_toc(tmp_path):
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aZHkAAAAASUVORK5CYII=")
    doc = document({"type": "heading", "content": [{"type": "text", "text": "证据与路径"}]},
        paragraph("原文论证", marks=[{"type": "bold"}, {"type": "underline"}]),
        {"type": "table", "content": [{"type": "tableRow", "content": [
            {"type": "tableHeader", "content": [paragraph("技术", identifier="th1")]}, {"type": "tableHeader", "content": [paragraph("结论", identifier="th2")]}]},
            {"type": "tableRow", "content": [{"type": "tableCell", "content": [paragraph("感知", identifier="td1")]},
                                              {"type": "tableCell", "content": [paragraph("待验证", identifier="td2")]}]}]},
        {"type": "reportImage", "attrs": {"asset_id": "image", "file_id": "frozen", "caption": "应用场景示意"}},
        {"type": "reportChart", "attrs": {"asset_id": "chart", "chart_id": "c", "chart_version_id": "v1", "caption": "固定年度统计"}})
    content = canonical_content(doc, assets={"image": {"file_id": "frozen", "sha256": "hash"},
        "chart": {"id": "c", "version_id": "v1", "option": {"series": [{"type": "bar", "data": [1]}]}}})
    content["source_references"] = [{"kind": "material", "source_id": "source", "number": 1,
        "source_metadata": {"title": "政策原文", "url": "https://example.org/policy", "published_at": "2026-01-01", "retrieved_at": "2026-11-15"}}]
    original, calls = deepcopy(content), []

    def render(option, path):
        calls.append(deepcopy(option)); path.write_bytes(png)

    result = build_docx(content, 3, render_chart_callable=render, load_image_callable=lambda asset: png)
    assert content == original
    parsed = Document(BytesIO(result))
    assert len(parsed.tables) == 1 and parsed.tables[0].cell(1, 1).text == "待验证"
    assert len(parsed.inline_shapes) == 2
    run = next(run for p in parsed.paragraphs for run in p.runs if run.text == "原文论证")
    assert run.bold and run.underline
    assert calls == [content["assets"]["chart"]["option"]]
    with ZipFile(BytesIO(result)) as archive:
        assert b'TOC' in archive.read("word/document.xml")
        xml = archive.read("word/document.xml").decode()
        assert 'w:anchor="report_heading_1"' in xml and 'w:bookmarkStart' in xml
        assert b'https://example.org/policy' in archive.read("word/_rels/document.xml.rels")
    target = tmp_path / "report.docx"
    assert build_docx(content, 3, render_chart_callable=render, load_image_callable=lambda asset: png,
                      output_path=target) == target
    direct = Document(target)
    assert len(direct.inline_shapes) == len(parsed.inline_shapes)
    assert [p.text for p in direct.paragraphs] == [p.text for p in parsed.paragraphs]


def test_navigation_typography_and_references_distinguish_application_and_publication():
    from docx.oxml.ns import qn
    from patentcompass_core.reports import NAVIGATION_REPORT_LAYOUT, patent_reference

    record = {"title": "阀体", "applicants": ["甲", "乙"], "application_number": "CN100",
              "application_date": "2019-03-05", "publication_number": "CN123A", "publication_date": "2020-02-03"}
    doc = document({"type": "heading", "content": [{"type": "text", "text": "研究概况"}]}, paragraph("研究正文"))
    content = canonical_content(doc, base={"layout": NAVIGATION_REPORT_LAYOUT})
    content["source_references"] = [{"kind": "patent", "source_id": "a", "number": 1, "evidence": {"content": record}}]
    result = Document(BytesIO(build_docx(content, 1)))
    assert result.paragraphs[-1].text == "[1] 甲、乙. 阀体: CN123A[P]. 2020-02-03."
    assert result.styles["Normal"].font.size.pt == 14
    assert result.styles["Normal"].paragraph_format.line_spacing == 1.5
    for style, name in (("Heading 1", "黑体"), ("Normal", "仿宋")):
        assert result.styles[style]._element.rPr.rFonts.get(qn("w:eastAsia")) == name
    assert patent_reference({**record, "applicants": ["CO., LTD."]}).startswith("CO., LTD. 阀体:")
    assert "公开日期未载明" in patent_reference({"application_date": "2000-01-01"})


def test_print_heatmap_preserves_units_nonzero_bounds_and_piecewise_labels():
    from patentcompass_core.rich_rendering import _print_option
    percent = {"min": 50, "max": 90, "text": ["90%", "50%"], "textStyle": {"color": "red"}}
    segments = {"type": "piecewise", "pieces": [{"gte": 50, "label": "达标"}]}
    for scale in [percent, segments, [percent, segments]]:
        snapshot = {"xAxis": {"type": "category"}, "yAxis": {"type": "category"},
                    "series": [{"type": "heatmap"}], "visualMap": scale}
        original = deepcopy(snapshot)
        printed = _print_option(snapshot)["visualMap"]
        for before, after in zip(scale if isinstance(scale, list) else [scale],
                                 printed if isinstance(printed, list) else [printed], strict=True):
            assert after == {**before, "calculable": False,
                             "textStyle": {**before.get("textStyle", {}), "fontSize": 18}}
        assert snapshot == original


def test_statistical_findings_follow_fixed_scope_ties_and_empty_groups():
    from patentcompass_core.reports import build_report_content

    snapshot = {"project_name": "合成水处理", "analysis_id": "water",
                "scope": {"fixed_selection": {"count": 4}}, "selection_origin": {"label": "过滤"},
                "summary": {"application_count": 4, "yearly": [{"year": 2020, "count": 2}, {"year": 2021, "count": 2}]},
                "sources": [], "charts": [], "evidence": [], "representatives": []}
    blocks = build_report_content(snapshot)["blocks"]
    text = "".join(b.get("text", "") for b in blocks)
    assert "固定申请集合（过滤）" in text and "2020、2021各有 2 件，并列最多" in text
    assert text.count("缺少可统计的分组记录") == 2
    assert not any(b["type"] == "table" and not b["rows"] for b in blocks)
    snapshot["summary"]["ipc"] = [{"code": "F28D1/00", "count": 4}]
    snapshot["charts"] = [{"kind": "ipc"}]
    single = build_report_content(snapshot)["blocks"]
    assert any(b.get("rows") == [["F28D1/00", "4"]] for b in single)
    assert all(b["type"] != "chart" for b in single)


def test_print_labels_preserve_chart_snapshot():
    from patentcompass_core.rich_rendering import _print_option
    snapshot = {"xAxis": {"type": "category", "data": ["技术一", "技术二"]}, "yAxis": {"type": "value"},
                "series": [{"type": "bar", "data": [9, 7]}]}
    original = deepcopy(snapshot)
    printed = _print_option(snapshot)
    assert printed["xAxis"]["axisLabel"]["fontSize"] >= 20
    assert printed["series"][0]["data"] == original["series"][0]["data"]
    assert snapshot == original
