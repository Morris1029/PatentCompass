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
