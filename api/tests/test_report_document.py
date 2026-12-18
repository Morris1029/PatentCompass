"""Rich documents preserve text, formatting, identities and frozen projections."""
from copy import deepcopy

import pytest

from patentcompass_core.contracts import CapabilityError, ReportDocument
from patentcompass_core.report_document import canonical_content, from_legacy, node_text, normalize_document
from patentcompass_core.reports import revise_report_content
from patentcompass_core.diagrams import build_diagram


def document(*nodes):
    return {"type": "doc", "content": [{"type": "reportTitle", "attrs": {"id": "title"},
        "content": [{"type": "text", "text": "自由研究报告"}]}, *nodes]}


def paragraph(text="研究正文", identifier="body", **extra):
    return {"type": "paragraph", "attrs": {"id": identifier}, "content": [{"type": "text", "text": text, **extra}]}


def test_citation_as_mark_explains_the_supported_node_shape():
    with pytest.raises(CapabilityError) as error:
        normalize_document(document(paragraph(marks=[{"type": "citation", "attrs": {"source_id": "source"}}])))
    assert error.value.code == "INVALID_REPORT_MARK"
    assert "citation" in str(error.value) and "marks" in str(error.value)
    assert error.value.details["citation_node"]["type"] == "citation"
    assert "bold" in error.value.details["allowed_marks"]


def test_docx_groups_material_segments_but_keeps_all_numbers_and_patent_locator():
    from io import BytesIO
    from docx import Document
    from patentcompass_core.rich_rendering import build_rich_docx
    entries = [{"kind": "material", "number": i, "source_id": f"s{i}",
                "source_metadata": {"url": "https://example.test/a", "title": "同一公告"}} for i in [1, 2]]
    entries.append({"kind": "patent", "number": 3, "source_id": "p",
                    "evidence": {"content": {"application_number": "TEST", "source_sheet": "样本", "source_row": 10}}})
    doc = build_rich_docx({"document": document(paragraph()), "source_references": entries}, 2)
    text = "\n".join(p.text for p in Document(BytesIO(doc)).paragraphs)
    assert "共 2 份来源" in text and "[1] [2]" in text
    assert "[3] TEST" in text and "样本 第 10 行" in text


def test_study_export_opens_with_its_own_first_recommendation_and_denominator():
    from io import BytesIO
    from docx import Document
    from patentcompass_core.rich_rendering import build_rich_docx
    draft = {"document": document(paragraph("先核实设备能否对接。", "body-decision-1")),
             "source": {"study": {"total": 42, "scope": {"start": 2019, "end": 2021}}}}
    before = deepcopy(draft)
    doc = Document(BytesIO(build_rich_docx(draft, 3)))
    cover = "\n".join(p.text for p in doc.paragraphs).split("目录", 1)[0]
    assert "先核实设备能否对接。" in cover and "42 件" in cover and "2019" in cover and "2021" in cover
    assert draft == before


def test_study_cover_keeps_a_medium_title_together_without_shortening_it():
    from io import BytesIO
    from docx import Document
    from patentcompass_core.rich_rendering import build_rich_docx
    title = "可穿戴式传感器技术路线筛选与验证优先级"
    draft = {"document": document(paragraph("优先核对采集时间。", "body-decision-1")),
             "source": {"study": {"total": 4}}}
    draft["document"]["content"][0]["content"][0]["text"] = title
    doc = Document(BytesIO(build_rich_docx(draft, 1)))
    header = next(p for p in doc.paragraphs if p.style.name == "Title")
    assert header.text == title
    assert 18 <= header.runs[0].font.size.pt < 26


def test_legacy_markdown_converts_without_losing_structure_or_source():
    legacy = {"title": "旧报告", "blocks": [{"id": "a", "type": "heading", "level": 1, "text": "研究方法"},
        {"id": "b", "type": "paragraph", "text": "**原始证据**\n\n- 方向一\n- 方向二\n\n> 尚需核验"}],
        "source": {"analysis_id": "frozen"}}
    before = deepcopy(legacy)
    converted, assets = from_legacy(legacy)
    content = canonical_content(converted, base=legacy, assets=assets)
    assert legacy == before
    assert [node["type"] for node in converted["content"]] == ["reportTitle", "heading", "paragraph", "bulletList", "blockquote"]
    assert content["blocks"][1]["text"] == "**原始证据**"
    assert content["source"] == legacy["source"]
    assert content["document"]["content"][1]["attrs"]["id"] == "a"


def test_legacy_display_derived_paragraph_can_be_revised_without_changing_history():
    legacy = {"title": "旧报告", "blocks": [{"id": "old", "type": "paragraph", "text": "第一段\n\n第二段"}]}
    original = deepcopy(legacy)
    converted, _ = from_legacy(legacy)
    target = converted["content"][2]["attrs"]["id"]
    revised = revise_report_content(legacy, [{"op": "replace_text", "block_id": target, "text": "第二段修订"}])
    assert revised["schema_version"] == 2
    assert [block["text"] for block in revised["blocks"]] == ["第一段", "第二段修订"]
    assert legacy == original


def test_more_than_100_nodes_save_as_one_document_and_title_edits_preserve_rich_text():
    content = canonical_content(document(*[paragraph(str(index), str(index), marks=[{"type": "bold"}]) for index in range(120)]),
                                base={"source": {"analysis_id": "frozen"}})
    assert len(content["blocks"]) == 120
    revised = revise_report_content(content, [{"op": "set_title", "text": "新的自由标题"}], namespace="title-edit")
    assert revised["title"] == "新的自由标题"
    assert revised["document"]["content"][1:] == content["document"]["content"][1:]
    assert revised["source"] == content["source"]
    assert ReportDocument.model_validate(revised).document == revised["document"]


@pytest.mark.parametrize("value", [
    document(paragraph(), paragraph(identifier="body")),
    document({"type": "script", "content": []}),
    document(paragraph(marks=[{"type": "link", "attrs": {"href": "javascript:alert(1)"}}])),
    {"type": "doc", "content": [{"type": "text", "text": "title"}]},
    document({"type": "table", "content": [paragraph()]}),
])
def test_invalid_documents_are_rejected(value):
    with pytest.raises(CapabilityError):
        normalize_document(value)


def test_program_diagrams_keep_labels_and_reject_cycles():
    spec = {"kind": "roadmap", "title": "验证路线", "nodes": [
        {"id": "a", "label": "证据核验", "text": "确认范围与原文"}, {"id": "b", "label": "试验验证", "text": "形成验收记录"}]}
    result = build_diagram(spec)
    assert result["width"] >= 1200
    labels = [item.get("style", {}).get("text") for item in result["option"]["graphic"]]
    assert "证据核验" in labels and "形成验收记录" in labels
    spec["edges"] = [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}]
    with pytest.raises(CapabilityError, match="循环"):
        build_diagram(spec)


def test_chinese_diagram_labels_fit_inside_node_padding():
    spec = {"kind": "roadmap", "nodes": [{"id": "a", "label": "阶段一算法仿真验证建议验收目标", "text": "在复杂光照条件下开展算法仿真并形成验证记录"}]}
    result = build_diagram(spec)
    graphics = result["option"]["graphic"]
    box = next(item for item in graphics if item["type"] == "rect")["shape"]
    for item in (item for item in graphics if item["type"] == "text"):
        for line in item["style"]["text"].splitlines():
            assert item["left"] + len(line) * item["style"]["fontSize"] <= box["x"] + box["width"] - 18
