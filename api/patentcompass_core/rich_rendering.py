"""Word export of canonical rich documents, frozen figures and citations."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from docx.opc.constants import RELATIONSHIP_TYPE

from .contracts import CapabilityError
from .report_document import node_text, normalize_document, walk_nodes
from .reports import DEFAULT_REPORT_LAYOUT, patent_reference


def _print_option(snapshot):
    # ECharts renders a wide desktop canvas that Word scales down to the text width.
    option = deepcopy(snapshot)
    # Unfamiliar ECharts layouts keep their frozen configuration.
    if (not isinstance(option.get("series"), list)
            or any(not isinstance(option.get(key, {}), dict) for key in ("title", "grid", "xAxis", "yAxis"))):
        return option
    if option["series"] and option["series"][0].get("type") == "sankey":
        option.setdefault("title", {}).setdefault("textStyle", {})["fontSize"] = 26
        option["series"][0].update(top=72, bottom=28, nodeGap=16, nodeWidth=20,
                                    label={"fontSize": 21, "width": 280, "overflow": "truncate"})
    if "xAxis" not in option or "yAxis" not in option:
        return option
    matrix = "visualMap" in option
    option["grid"] = {"top": 64, "bottom": 76 if matrix else 30, "left": "3%", "right": "6%", "containLabel": True}
    option.setdefault("title", {}).setdefault("textStyle", {})["fontSize"] = 26
    for axis in ("xAxis", "yAxis"):
        spec = option[axis]
        label = spec.setdefault("axisLabel", {})
        label["fontSize"] = 19 if matrix else 22
        if spec.get("type") == "category":
            if len(spec.get("data", [])) <= 20:
                label["interval"] = 0
            if axis == "yAxis":
                label.update(width=300 if matrix else 455, overflow="truncate")
            elif matrix:
                label.update(width=195, overflow="truncate", rotate=50)
    if matrix:
        # Units, endpoints and labels belong to the frozen evidence.
        scales = option["visualMap"]
        for scale in scales if isinstance(scales, list) else [scales]:
            if isinstance(scale, dict):
                scale["calculable"] = False
                scale.setdefault("textStyle", {})["fontSize"] = 18
    for series in option["series"]:
        series.setdefault("label", {})["fontSize"] = 18 if matrix else 22
    return option


def build_rich_docx(content, version_number, *, render_chart_callable=None, renderer=None,
                    default_layout=None, check_cancelled=lambda: None, load_image_callable=None, output_path=None):
    from .rendering import render_report_charts
    root = normalize_document(content["document"])
    study = content.get("source", {}).get("study")
    lead = next((node for node in root["content"] if node.get("attrs", {}).get("id") == "body-decision-1"), None)
    decision_figures = next((node for node in root["content"] if node.get("attrs", {}).get("id") == "figures-decision"), None)
    layout = {**(default_layout or DEFAULT_REPORT_LAYOUT), **content.get("layout", {})}
    formal = layout.get("template_version") == "navigation-v2"
    document = Document()
    section = document.sections[0]
    section.page_width, section.page_height = Inches(layout["page_width_inches"]), Inches(layout["page_height_inches"])
    for key, value in layout["margins_inches"].items():
        setattr(section, key + "_margin", Inches(value))
    family, size = layout["font_family"], layout["body_font_pt"]
    for name in ("Normal", "Title", "Caption", *["Heading " + str(index) for index in range(1, 7)]):
        style = document.styles[name]
        style.font.name, style.font.color.rgb = family, RGBColor(25, 43, 52)
        style._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), family)
    document.styles["Normal"].font.size = Pt(size)
    document.styles["Normal"].paragraph_format.line_spacing = 1.5
    document.styles["Normal"].paragraph_format.space_after = Pt(7)
    document.styles["Title"].font.size = Pt(26)
    document.styles["Title"].paragraph_format.space_before = Pt(40 if study and lead else 100)
    if formal:
        for name, face, points in (("Title", "黑体", 26), ("Heading 1", "黑体", 18),
                                   ("Heading 2", "黑体", 16), ("Heading 3", "黑体", 14),
                                   ("Normal", family, size), ("Caption", "宋体", 11), ("TOC Heading", "黑体", 18)):
            style = document.styles[name]
            style.font.name, style.font.size = face, Pt(points)
            style.font.color.rgb = RGBColor(0, 0, 0)
            style.font.italic = False
            fonts = style._element.get_or_add_rPr().rFonts
            for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
                fonts.attrib.pop(qn("w:" + attr), None)
            fonts.set(qn("w:eastAsia"), face)
            if name.startswith("Heading"):
                style.paragraph_format.keep_with_next = True
                style.paragraph_format.space_before = Pt(10)
                style.paragraph_format.space_after = Pt(6)
        document.styles["Normal"].paragraph_format.space_after = Pt(3)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run("第 ")
    field = OxmlElement("w:fldSimple"); field.set(qn("w:instr"), "PAGE"); footer._p.append(field)
    footer.add_run(" 页")
    update = OxmlElement("w:updateFields"); update.set(qn("w:val"), "true"); document.settings.element.append(update)
    counters, figures, chapters, heading_index = [0] * 6, 0, 0, 0
    outline, outline_counters = [], [0] * 6
    def prefix(counts, level, text):
        if formal and level == 1 and text.startswith("附录"):
            return ""
        if formal and level == 1 and counts[0] <= 10:
            return "第" + "一二三四五六七八九十"[counts[0]-1] + "章　"
        return ".".join(map(str, counts[:level])) + "　"

    for index, node in enumerate(node for node in walk_nodes(root) if node["type"] == "heading"):
        level = node["attrs"].get("level", 1)
        outline_counters[level - 1] += 1
        outline_counters[level:] = [0] * (6 - level)
        if level <= 3:
            outline.append((level, prefix(outline_counters, level, node_text(node)) + node_text(node), f"report_heading_{index + 1}"))

    def runs(paragraph, children):
        for node in children:
            kind = node["type"]
            if kind == "hardBreak":
                paragraph.add_run().add_break(); continue
            if kind not in {"text", "citation"}:
                continue
            text = node.get("text", "") if kind == "text" else node["attrs"].get("label", "[来源]")
            marks = {mark["type"]: mark.get("attrs", {}) for mark in node.get("marks", [])}
            run = paragraph.add_run(text)
            run.bold, run.italic, run.underline = True if "bold" in marks else None, "italic" in marks, "underline" in marks
            run.font.strike = "strike" in marks
            run.font.superscript = kind == "citation"
            if "code" in marks:
                run.font.name = "Consolas"
            if "link" in marks:
                link = OxmlElement("w:hyperlink")
                link.set(qn("r:id"), paragraph.part.relate_to(marks["link"]["href"], RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
                run._element.getparent().remove(run._element)
                link.append(run._element); paragraph._p.append(link)

    with TemporaryDirectory(prefix="patentcompass-rich-export-") as temporary:
        chart_files = {}

        def charts():
            for node in walk_nodes(root):
                kind, attrs = node["type"], node.get("attrs", {})
                if kind in {"reportChart", "reportDiagram"} and not (kind == "reportDiagram" and load_image_callable):
                    asset = content.get("assets", {}).get(attrs.get("asset_id"))
                    if not asset:
                        raise CapabilityError(422, "FIGURE_SNAPSHOT_REQUIRED", "图形缺少冻结的资产")
                    path = Path(temporary) / f"chart-{len(chart_files)}.png"
                    chart_files[attrs["id"]] = path
                    option = _print_option(asset["option"]) if formal and kind == "reportChart" else asset.get("option")
                    yield option, path

        render_report_charts(charts(), renderer=renderer, render_chart_callable=render_chart_callable,
                             check_cancelled=check_cancelled)
        def render(nodes, target=document, depth=0):
            nonlocal figures, chapters, heading_index
            for node in nodes:
                check_cancelled()
                kind, attrs, children = node["type"], node.get("attrs", {}), node.get("content", [])
                if kind == "reportTitle":
                    if study and lead:
                        badge = target.add_paragraph().add_run(f"专利导航    /    第 {version_number} 版")
                        badge.bold, badge.font.color.rgb = True, RGBColor(15, 99, 98)
                    paragraph = target.add_paragraph(style="Title")
                    paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT if study and lead else WD_ALIGN_PARAGRAPH.CENTER
                    runs(paragraph, children)
                    if study and lead:
                        width = (section.page_width - section.left_margin - section.right_margin) / Pt(1)
                        units = sum(.55 if c.isascii() else 1 for c in node_text(node))
                        if width / 26 < units <= width / 18:
                            for run in paragraph.runs:
                                run.font.size = Pt(max(18, int(width / (units + .5))))
                        scope = study.get("scope", {})
                        start = scope.get("application_start") or scope.get("start")
                        end = scope.get("application_end") or scope.get("end")
                        period = f"{start or '样本起点'} 至 {end or '样本终点'}" if start or end else "全部收录年份"
                        target.add_paragraph(f"按申请日统计    /    {period}    /    样本 {study['total']} 件")
                        label = target.add_paragraph()
                        label.paragraph_format.space_before = Pt(28)
                        tag = label.add_run("评审要点")
                        tag.bold, tag.font.size, tag.font.color.rgb = True, Pt(15), RGBColor(15, 99, 98)
                        runs(target.add_paragraph(), lead["content"])
                        if decision_figures:
                            runs(target.add_paragraph(), decision_figures["content"])
                    else:
                        target.add_paragraph(f"报告修订 {version_number}").alignment = WD_ALIGN_PARAGRAPH.CENTER
                    target.add_page_break()
                    target.add_paragraph("目录", "TOC Heading")
                    for index, (level, text, anchor) in enumerate(outline):
                        toc = target.add_paragraph()
                        toc.paragraph_format.left_indent = Inches((level - 1) * .22)
                        toc.paragraph_format.space_after = Pt(3)
                        toc.paragraph_format.line_spacing = 1.2
                        if index == 0:
                            field = OxmlElement("w:fldChar"); field.set(qn("w:fldCharType"), "begin"); field.set(qn("w:dirty"), "true")
                            toc.add_run()._r.append(field)
                            instruction = OxmlElement("w:instrText"); instruction.set(qn("xml:space"), "preserve"); instruction.text = ' TOC \\o "1-3" \\h \\z \\u '
                            toc.add_run()._r.append(instruction)
                            separator = OxmlElement("w:fldChar"); separator.set(qn("w:fldCharType"), "separate"); toc.add_run()._r.append(separator)
                        link = OxmlElement("w:hyperlink"); link.set(qn("w:anchor"), anchor)
                        run = toc.add_run(text)
                        if formal:
                            run.font.size, run.bold = Pt(12), level == 1
                        toc._p.remove(run._r); link.append(run._r); toc._p.append(link)
                        if index == len(outline) - 1:
                            end = OxmlElement("w:fldChar"); end.set(qn("w:fldCharType"), "end"); toc.add_run()._r.append(end)
                    target.add_page_break()
                elif kind == "heading":
                    level = attrs.get("level", 1)
                    counters[level - 1] += 1
                    counters[level:] = [0] * (6 - level)
                    paragraph = target.add_paragraph(style="Heading " + str(level))
                    if level == 1:
                        paragraph.paragraph_format.page_break_before = chapters > 0
                        chapters += 1
                    paragraph.add_run(prefix(counters, level, node_text(node)))
                    runs(paragraph, children)
                    heading_index += 1
                    bookmark = OxmlElement("w:bookmarkStart"); bookmark.set(qn("w:id"), str(heading_index)); bookmark.set(qn("w:name"), f"report_heading_{heading_index}")
                    paragraph._p.insert(0, bookmark)
                    end = OxmlElement("w:bookmarkEnd"); end.set(qn("w:id"), str(heading_index)); paragraph._p.append(end)
                elif kind in {"paragraph", "codeBlock"}:
                    paragraph = target.add_paragraph()
                    paragraph.paragraph_format.left_indent = Inches(depth * .22)
                    if formal and not depth:
                        paragraph.paragraph_format.first_line_indent = Pt(28)
                        paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                    runs(paragraph, children)
                    if study and children and any(m["type"] == "bold" for m in children[0].get("marks", [])):
                        paragraph.paragraph_format.keep_with_next = True
                elif kind in {"bulletList", "orderedList"}:
                    for index, item in enumerate(children, attrs.get("start", 1)):
                        item_nodes = item.get("content", [])
                        if item_nodes and item_nodes[0]["type"] == "paragraph":
                            paragraph = target.add_paragraph()
                            paragraph.paragraph_format.left_indent = Inches(.18 + depth * .22)
                            paragraph.add_run(f"{index}. " if kind == "orderedList" else "• ")
                            runs(paragraph, item_nodes[0].get("content", []))
                            render(item_nodes[1:], target, depth + 1)
                        else:
                            render(item_nodes, target, depth + 1)
                elif kind in {"blockquote", "listItem"}:
                    render(children, target, depth + 1)
                elif kind == "table":
                    rows = children
                    columns = max((sum(cell.get("attrs", {}).get("colspan", 1) for cell in row.get("content", [])) for row in rows), default=1)
                    if not rows or columns > 40:
                        raise CapabilityError(422, "INVALID_REPORT_TABLE", "表格需要有效的行与列")
                    table = target.add_table(rows=len(rows), cols=columns); table.style = "Table Grid"
                    occupied = set()
                    for y, row in enumerate(rows):
                        x = 0
                        for cell_node in row.get("content", []):
                            while (y, x) in occupied:
                                x += 1
                            cell_attrs = cell_node.get("attrs", {})
                            cols, row_count = cell_attrs.get("colspan", 1), cell_attrs.get("rowspan", 1)
                            if x + cols > columns or y + row_count > len(rows):
                                raise CapabilityError(422, "INVALID_REPORT_TABLE", "合并单元格超出表格范围")
                            cell = table.cell(y, x)
                            if cols > 1 or row_count > 1:
                                cell = cell.merge(table.cell(y + row_count - 1, x + cols - 1))
                            cell.text = ""
                            for index, paragraph_node in enumerate(cell_node.get("content", [])):
                                if paragraph_node["type"] == "paragraph":
                                    paragraph = cell.paragraphs[0] if index == 0 else cell.add_paragraph()
                                    runs(paragraph, paragraph_node.get("content", []))
                                    if formal:
                                        paragraph.paragraph_format.keep_with_next = y == 0
                                        paragraph.paragraph_format.line_spacing = 1.15
                                        paragraph.paragraph_format.space_after = Pt(3)
                                        paragraph.paragraph_format.space_before = Pt(3)
                                        for run in paragraph.runs:
                                            run.font.size = Pt(11)
                                            run.bold = cell_node["type"] == "tableHeader"
                                else:
                                    render([paragraph_node], cell, depth)
                            if cell_node["type"] == "tableHeader":
                                shade = OxmlElement("w:shd"); shade.set(qn("w:fill"), "E8F1F0"); cell._tc.get_or_add_tcPr().append(shade)
                            for dy in range(row_count):
                                for dx in range(cols):
                                    occupied.add((y + dy, x + dx))
                            x += cols
                    if formal:
                        for row in table.rows:
                            row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
                    repeat = OxmlElement("w:tblHeader"); table.rows[0]._tr.get_or_add_trPr().append(repeat)
                elif kind in {"reportChart", "reportDiagram", "reportImage"}:
                    asset = content.get("assets", {}).get(attrs.get("asset_id"))
                    if not asset:
                        raise CapabilityError(422, "FIGURE_SNAPSHOT_REQUIRED", "图形缺少冻结的资产")
                    figures += 1
                    if kind == "reportImage":
                        if load_image_callable is None:
                            raise CapabilityError(503, "IMAGE_READER_REQUIRED", "图片导出需要授权的文件读取器")
                        image = BytesIO(load_image_callable(asset))
                    elif kind == "reportDiagram" and load_image_callable is not None:
                        image = BytesIO(load_image_callable(asset))
                    else:
                        image = str(chart_files[attrs["id"]])
                    paragraph = target.add_paragraph()
                    paragraph.alignment = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT}[attrs.get("alignment", "center")]
                    usable = layout["page_width_inches"] - layout["margins_inches"]["left"] - layout["margins_inches"]["right"]
                    width = min(usable, layout["chart_width_inches"]) * attrs.get("width_percent", 100) / 100
                    paragraph.paragraph_format.line_spacing = 1.0
                    paragraph.add_run().add_picture(image, width=Inches(width))
                    paragraph.paragraph_format.keep_with_next = True
                    caption = target.add_paragraph(f"图 {figures}　{attrs.get('caption', '')}", "Caption")
                    caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    if kind == "reportImage":
                        target.add_paragraph("AI 生成示意图", "Caption")
                elif kind == "horizontalRule":
                    target.add_paragraph("________________________")
        render(root["content"])
    if content.get("source_references"):
        heading = document.add_heading("参考来源", level=1)
        if study and len(content["source_references"]) > 3:
            heading.paragraph_format.page_break_before = True
        sources = {}
        for item in content["source_references"]:
            key = ((item.get("source_metadata") or {}).get("url") or item.get("sha256") or item.get("material_id")
                   if item["kind"] == "material" else item["evidence"]["content"].get("application_number"))
            sources.setdefault((item["kind"], key or item["source_id"]), []).append(item)
        if len(sources) < len(content["source_references"]):
            document.add_paragraph(f"共 {len(sources)} 份来源。来自同一来源的不同段落合并列出，正文仍保留各段编号。")
        for group in sources.values():
            item = group[0]
            paragraph = document.add_paragraph(" ".join(f"[{entry['number']}]" for entry in group) + " ")
            paragraph.paragraph_format.keep_together = True
            if item["kind"] == "material":
                metadata = item.get("source_metadata", {})
                title, url = metadata.get("title") or "项目研究资料", metadata.get("url")
                runs(paragraph, [{"type": "text", "text": title, **({"marks": [{"type": "link", "attrs": {"href": url}}]} if url else {})}])
                if metadata.get("published_at"):
                    paragraph.add_run("；发布于 " + metadata["published_at"])
                if metadata.get("retrieved_at"):
                    paragraph.add_run("；获取于 " + metadata["retrieved_at"][:10])
            else:
                evidence = item["evidence"]["content"]
                if evidence.get("title"):
                    paragraph.add_run(patent_reference(evidence))
                else:
                    paragraph.add_run(str(evidence.get("application_number", item["source_id"])) + "　题名未载明")
                    if evidence.get("source_sheet") and evidence.get("source_row"):
                        paragraph.add_run(f"（{evidence['source_sheet']} 第 {evidence['source_row']} 行）")
                paragraph.paragraph_format.left_indent = Pt(24)
                paragraph.paragraph_format.first_line_indent = Pt(-24)
                for run in paragraph.runs:
                    run.font.size = Pt(12)
    if output_path is not None:
        document.save(output_path)
        return Path(output_path)
    output = BytesIO(); document.save(output)
    return output.getvalue()
