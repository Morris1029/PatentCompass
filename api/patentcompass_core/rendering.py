"""Word and chart rendering with explicit renderer configuration."""

from copy import deepcopy
from dataclasses import dataclass
import hashlib
from io import BytesIO
from itertools import chain, islice
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, time
from uuid import uuid4

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from .contracts import CapabilityError
from .reports import DEFAULT_REPORT_LAYOUT


@dataclass(frozen=True)
class RendererConfig:
    node_binary: str | Path
    script_path: str | Path
    timeout_seconds: float = 60
    cache_directory: Path | None = None


_BATCH_SIZE = 10
_CACHE_LIMIT = 64 * 1024 * 1024
_CACHE_TTL = 7 * 24 * 60 * 60


def _require_renderer(renderer):
    if not renderer.node_binary or not Path(renderer.script_path).is_file():
        raise CapabilityError(503, "CHART_RENDERER_UNAVAILABLE", "图表导出环境尚未就绪")


def _chart_payload(option):
    if "visualMap" in option and isinstance(option.get("yAxis"), dict):
        rows = len(option["yAxis"].get("data", []))
        if rows > 12:
            return {"option": option, "height": min(1500, 335 + 28 * rows)}
    return option


def _renderer_signature(renderer):
    script = Path(renderer.script_path)
    digest = hashlib.sha256(script.read_bytes())
    for relative in ("node_modules/echarts/package.json", "node_modules/sharp/package.json"):
        path = script.parent / relative
        if path.is_file():
            digest.update(path.read_bytes())
    node = Path(renderer.node_binary)
    if node.is_file():
        info = node.stat()
        digest.update(f"{info.st_size}:{info.st_mtime_ns}".encode())
    for key in ("FONTCONFIG_FILE", "FONTCONFIG_PATH", "LANG"):
        digest.update(os.environ.get(key, "").encode())
    # The production container includes system Noto fonts. Include their installation
    # in the cache version so a worker image change cannot reuse an obsolete rendering.
    fonts = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".local/share/fonts"]
    if os.name == "nt":
        fonts.append(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts")
    for directory in fonts:
        if directory.is_dir():
            for path in sorted(directory.rglob("*")):
                if path.suffix.lower() in {".ttf", ".ttc", ".otf"} and path.is_file():
                    info = path.stat()
                    digest.update(f"{path}:{info.st_size}:{info.st_mtime_ns}".encode())
    return digest.digest()


def _prune_cache(directory, incoming=0):
    entries = []
    cutoff = time() - _CACHE_TTL
    for path in directory.glob("*.png"):
        try:
            info = path.stat()
            if info.st_mtime < cutoff:
                path.unlink(missing_ok=True)
            else:
                entries.append((info.st_mtime, info.st_size, path))
        except FileNotFoundError:
            continue
    for temporary in directory.glob("*.tmp"):
        try:
            if temporary.stat().st_mtime < cutoff:
                temporary.unlink(missing_ok=True)
        except FileNotFoundError:
            continue
    total = sum(size for _, size, _ in entries)
    for _, size, path in sorted(entries):
        if total + incoming <= _CACHE_LIMIT:
            break
        path.unlink(missing_ok=True)
        total -= size


def _restore_cache(directory, key, target):
    source = directory / f"{key}.png"
    try:
        with source.open("rb") as stream:
            valid = stream.read(8) == b"\x89PNG\r\n\x1a\n"
        if not valid:
            source.unlink(missing_ok=True)
            return False
        shutil.copyfile(source, target)
        os.utime(source, None)
        return True
    except OSError:
        return False


def _save_cache(directory, key, source):
    temporary = directory / f"{key}.{uuid4().hex}.tmp"
    try:
        size = source.stat().st_size
        if size <= _CACHE_LIMIT:
            _prune_cache(directory, incoming=size)
            shutil.copyfile(source, temporary)
            temporary.replace(directory / f"{key}.png")
            _prune_cache(directory)
    except OSError:
        # Cache errors are recoverable; the newly rendered chart remains available.
        pass
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _render_batch(entries, renderer, check_cancelled):
    with TemporaryDirectory(prefix="patentcompass-chart-batch-") as temporary:
        root = Path(temporary)
        manifest = []
        for index, (payload, target) in enumerate(entries):
            source = root / f"option-{index}.json"
            source.write_bytes(payload)
            manifest.append({"input": str(source), "output": str(target.resolve())})
        path = root / "manifest.json"
        path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        command = [str(renderer.node_binary), str(renderer.script_path), "--batch", str(path)]
        timeout = renderer.timeout_seconds
        check_cancelled()
        try:
            progress_path = root / "progress.log"
            error_path = root / "error.log"
            with progress_path.open("wb") as output, progress_path.open("rb") as progress, error_path.open("wb") as errors:
                with subprocess.Popen(command, stdout=output, stderr=errors) as process:
                    deadline = monotonic() + timeout
                    try:
                        while True:
                            left = deadline - monotonic()
                            if left <= 0:
                                raise subprocess.TimeoutExpired(command, timeout)
                            try:
                                process.wait(timeout=min(1, left))
                                break
                            except subprocess.TimeoutExpired:
                                check_cancelled()
                                # The renderer emits one line after each sequential image.
                                # Preserve the configured timeout for every chart in the batch.
                                if b"\n" in progress.read():
                                    deadline = monotonic() + timeout
                        if process.returncode:
                            with error_path.open("rb") as diagnostic:
                                diagnostic.seek(max(0, error_path.stat().st_size - 4096))
                                raise subprocess.CalledProcessError(process.returncode, command, stderr=diagnostic.read())
                    finally:
                        if process.poll() is None:
                            process.kill()
                            process.wait()
        except (subprocess.SubprocessError, OSError) as error:
            raise CapabilityError(502, "CHART_RENDER_FAILED", "图表渲染失败，请检查导出服务日志") from error
        check_cancelled()
        if any(not target.is_file() for _, target in entries):
            raise CapabilityError(502, "CHART_RENDER_FAILED", "图表渲染未生成图片")


def render_charts(items, *, renderer: RendererConfig, check_cancelled=lambda: None):
    """Render a report's chart files in bounded batches, processing each chart sequentially."""
    items = iter(items)
    batch_items = list(islice(items, _BATCH_SIZE))
    if not batch_items:
        return
    _require_renderer(renderer)
    directory = renderer.cache_directory
    signature = b""
    if directory is not None:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            _prune_cache(directory)
            signature = _renderer_signature(renderer)
        except OSError:
            directory = None
    while batch_items:
        pending = {}
        for option, target in batch_items:
            check_cancelled()
            target = Path(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(_chart_payload(option), ensure_ascii=False).encode()
            key = hashlib.sha256(signature + payload).hexdigest()
            if directory is not None and _restore_cache(directory, key, target):
                continue
            if key not in pending:
                pending[key] = (payload, [])
            pending[key][1].append(target)
        if pending:
            batch = list(pending.items())
            _render_batch([(payload, paths[0]) for _, (payload, paths) in batch], renderer, check_cancelled)
            for key, (_, paths) in batch:
                if directory is not None:
                    _save_cache(directory, key, paths[0])
                for target in paths[1:]:
                    shutil.copyfile(paths[0], target)
        batch_items = list(islice(items, _BATCH_SIZE))


def render_report_charts(items, *, renderer=None, render_chart_callable=None, check_cancelled=lambda: None):
    items = iter(items)
    first = next(items, None)
    if first is None:
        return
    items = chain((first,), items)
    if render_chart_callable is not None:
        batch = getattr(render_chart_callable, "render_many", None)
        if batch is not None:
            batch(items, check_cancelled=check_cancelled)
        else:
            for option, target in items:
                check_cancelled()
                render_chart_callable(option, target)
    elif renderer is not None:
        render_charts(items, renderer=renderer, check_cancelled=check_cancelled)
    else:
        raise CapabilityError(503, "CHART_RENDERER_UNAVAILABLE", "图表导出需要显式提供渲染器")


def render_chart(option, output_path=None, *, renderer: RendererConfig):
    """Return PNG bytes and optionally write them to an explicit destination."""
    _require_renderer(renderer)
    with TemporaryDirectory(prefix="patentcompass-chart-") as temporary:
        source = Path(temporary) / "option.json"
        target = Path(output_path) if output_path is not None else Path(temporary) / "chart.png"
        if renderer.cache_directory is not None:
            render_charts([(option, target)], renderer=renderer)
            return target.read_bytes()
        payload = _chart_payload(option)
        source.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            subprocess.run([str(renderer.node_binary), str(renderer.script_path), "--input", str(source), "--output", str(target)],
                           check=True, capture_output=True, timeout=renderer.timeout_seconds)
        except (subprocess.SubprocessError, OSError) as error:
            raise CapabilityError(502, "CHART_RENDER_FAILED", "图表渲染失败，请检查导出服务日志") from error
        if not target.is_file():
            raise CapabilityError(502, "CHART_RENDER_FAILED", "图表渲染未生成图片")
        return target.read_bytes()


def _font(run, size, family):
    run.font.name = family
    run.font.size = Pt(size)
    run.font.color.rgb = RGBColor(0, 0, 0)
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), family)


def build_docx(content, version_number, *, renderer=None, render_chart_callable=None,
               default_layout=None, check_cancelled=lambda: None, load_image_callable=None, output_path=None):
    """Render solely from a report version's deep snapshot, including chart options."""
    if content.get("schema_version") == 2:
        from .rich_rendering import build_rich_docx
        return build_rich_docx(content, version_number, renderer=renderer, render_chart_callable=render_chart_callable,
            default_layout=default_layout, check_cancelled=check_cancelled, load_image_callable=load_image_callable,
            output_path=output_path)
    defaults = DEFAULT_REPORT_LAYOUT if default_layout is None else default_layout
    layout = {**deepcopy(defaults), **content.get("layout", {})}
    margins = {**defaults["margins_inches"], **layout["margins_inches"]}
    family, body_size = layout["font_family"], layout["body_font_pt"]
    document = Document()
    section = document.sections[0]
    section.page_width, section.page_height = Inches(layout["page_width_inches"]), Inches(layout["page_height_inches"])
    for edge, inches in margins.items():
        setattr(section, f"{edge}_margin", Inches(inches))
    for style_name in ("Normal", "Title", "Heading 1", "Heading 2", "Caption"):
        style = document.styles[style_name]
        face = "黑体" if layout.get("template_version") == "navigation-v2" and style_name.startswith(("Heading", "Title")) else family
        style.font.name = face
        style.font.color.rgb = RGBColor(0, 0, 0)
        style._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), face)
    for border in document.styles["Title"]._element.xpath("./w:pPr/w:pBdr"):
        border.getparent().remove(border)
    normal = document.styles["Normal"]
    normal.font.size = Pt(body_size)
    normal.paragraph_format.space_after = Pt(7)
    normal.paragraph_format.line_spacing = 1.5 if layout.get("template_version") == "navigation-v2" else 1.25
    document.add_paragraph(content["title"], "Title")
    analysis_id = content.get("source", {}).get("analysis_id")
    document.add_paragraph(f"报告版本 {version_number}" + (f"    分析结果 {analysis_id}" if analysis_id else ""))
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run("第 ")
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    footer.add_run(" 页")
    with TemporaryDirectory(prefix="patentcompass-export-") as temporary:
        render_report_charts(((block["chart"]["option"], Path(temporary) / f"chart-{index}.png")
                              for index, block in enumerate(content["blocks"]) if block["type"] == "chart"),
                             renderer=renderer, render_chart_callable=render_chart_callable,
                             check_cancelled=check_cancelled)
        for index, block in enumerate(content["blocks"]):
            check_cancelled()
            kind = block["type"]
            if kind == "heading":
                document.add_heading(block["text"], level=block.get("level", 1))
            elif kind == "paragraph":
                document.add_paragraph(block["text"])
            elif kind == "table":
                caption = document.add_paragraph(block.get("caption", ""), "Caption")
                caption.paragraph_format.keep_with_next = True
                table = document.add_table(rows=1, cols=len(block["columns"]))
                table.style = "Table Grid"
                header = table.rows[0]
                repeat = OxmlElement("w:tblHeader")
                header._tr.get_or_add_trPr().append(repeat)
                for cell, text in zip(header.cells, block["columns"]):
                    cell.text = str(text)
                    shade = OxmlElement("w:shd")
                    shade.set(qn("w:fill"), "E8EEF5")
                    cell._tc.get_or_add_tcPr().append(shade)
                for values in block["rows"]:
                    for cell, value in zip(table.add_row().cells, values):
                        cell.text = str(value)
                for row in table.rows:
                    for cell_index, cell in enumerate(row.cells):
                        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                        usable_width = layout["page_width_inches"] - margins["left"] - margins["right"]
                        fraction = (0.8 if cell_index == 0 else 0.2) if len(block["columns"]) == 2 else 1 / len(block["columns"])
                        cell.width = Inches(usable_width * fraction)
                        properties = cell._tc.get_or_add_tcPr()
                        cell_margins = OxmlElement("w:tcMar")
                        for edge in ("top", "left", "bottom", "right"):
                            margin = OxmlElement(f"w:{edge}")
                            margin.set(qn("w:w"), "90")
                            margin.set(qn("w:type"), "dxa")
                            cell_margins.append(margin)
                        properties.append(cell_margins)
                        borders = OxmlElement("w:tcBorders")
                        for edge in ("top", "left", "bottom", "right"):
                            border = OxmlElement(f"w:{edge}")
                            for attr, value in (("val", "single"), ("sz", "4"), ("color", "D9D9D9")):
                                border.set(qn(f"w:{attr}"), value)
                            borders.append(border)
                        properties.append(borders)
                        for paragraph in cell.paragraphs:
                            paragraph.paragraph_format.space_after = Pt(3)
                            paragraph.paragraph_format.space_before = Pt(3)
                            if cell_index:
                                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            elif kind == "chart":
                path = Path(temporary) / f"chart-{index}.png"
                paragraph = document.add_paragraph()
                chart_layout = {"width_percent": 100, "alignment": "center", **block.get("layout", {})}
                paragraph.alignment = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER,
                                       "right": WD_ALIGN_PARAGRAPH.RIGHT}[chart_layout["alignment"]]
                paragraph.paragraph_format.keep_with_next = True
                usable_width = layout["page_width_inches"] - margins["left"] - margins["right"]
                width = min(layout["chart_width_inches"], usable_width) * chart_layout["width_percent"] / 100
                paragraph.add_run().add_picture(str(path), width=Inches(width))
                caption = document.add_paragraph(block.get("caption", ""), "Caption")
                caption.paragraph_format.keep_with_next = True
                document.add_paragraph("来源：当前报告固定分析样本；计数单位为申请记录。", "Caption")
    for paragraph in document.paragraphs:
        for run in paragraph.runs:
            size = {"Title": 20, "Heading 1": 14, "Heading 2": 11}.get(paragraph.style.name, body_size)
            if layout.get("template_version") == "navigation-v2":
                size = {"Title": 26, "Heading 1": 18, "Heading 2": 16}.get(paragraph.style.name, body_size)
            _font(run, size, paragraph.style.font.name or family)
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    for run in paragraph.runs:
                        _font(run, body_size - 1, family)
    if output_path is not None:
        document.save(output_path)
        return Path(output_path)
    output = BytesIO()
    document.save(output)
    return output.getvalue()
