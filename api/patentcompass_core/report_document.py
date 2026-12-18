"""Canonical rich report documents and deterministic legacy projections."""
from copy import deepcopy
import json
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from markdown_it import MarkdownIt

from .contracts import CapabilityError


BLOCK_TYPES = {"reportTitle", "heading", "paragraph", "bulletList", "orderedList", "listItem", "blockquote",
               "table", "tableRow", "tableCell", "tableHeader", "reportChart", "reportDiagram", "reportImage",
               "horizontalRule", "codeBlock"}
INLINE_TYPES = {"text", "hardBreak", "citation"}
MARKS = {"bold", "italic", "strike", "underline", "code", "link"}


def node_text(node):
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") == "hardBreak":
        return "\n"
    if node.get("type") == "citation":
        return node.get("attrs", {}).get("label", "[来源]")
    return "".join(node_text(child) for child in node.get("content", []))


def walk_nodes(node):
    yield node
    for child in node.get("content", []):
        yield from walk_nodes(child)


def normalize_document(document, namespace="document"):
    if not isinstance(document, dict) or document.get("type") != "doc" or not isinstance(document.get("content"), list):
        raise CapabilityError(422, "INVALID_REPORT_DOCUMENT", "报告需要完整的富文本文档")
    if len(json.dumps(document, ensure_ascii=False)) > 4_000_000:
        raise CapabilityError(422, "REPORT_DOCUMENT_TOO_LARGE", "报告正文超过允许的大小")
    used, count = set(), 0

    def clean(raw, path, depth=0):
        nonlocal count
        count += 1
        if depth > 30 or count > 40000 or not isinstance(raw, dict):
            raise CapabilityError(422, "INVALID_REPORT_DOCUMENT", "报告节点结构过深或格式无效")
        kind = raw.get("type")
        if kind not in BLOCK_TYPES | INLINE_TYPES | {"doc"}:
            raise CapabilityError(422, "INVALID_REPORT_NODE", "报告包含不支持的正文类型", {"type": kind})
        result = {"type": kind}
        attrs = raw.get("attrs") or {}
        if not isinstance(attrs, dict):
            raise CapabilityError(422, "INVALID_REPORT_NODE", "正文属性需要对象")
        if kind in BLOCK_TYPES:
            identifier = attrs.get("id") or str(uuid5(NAMESPACE_URL, f"{namespace}:{path}"))
            if not isinstance(identifier, str) or len(identifier) > 200 or identifier in used:
                raise CapabilityError(422, "DUPLICATE_REPORT_NODE", "正文节点标识无效或重复")
            used.add(identifier)
            allowed = {"id", "level", "start", "colspan", "rowspan", "colwidth", "language", "textAlign",
                       "chart_id", "chart_version_id", "file_id", "caption", "width_percent", "alignment", "spec", "asset_id"}
            result["attrs"] = {key: deepcopy(value) for key, value in attrs.items() if key in allowed and value is not None}
            result["attrs"]["id"] = identifier
            if kind == "heading":
                result["attrs"].setdefault("level", 1)
            if kind == "orderedList":
                result["attrs"].setdefault("start", 1)
            if kind in {"tableCell", "tableHeader"}:
                for key in ("colspan", "rowspan"):
                    value = attrs.get(key, 1)
                    if type(value) is not int or not 1 <= value <= 40:
                        raise CapabilityError(422, "INVALID_REPORT_TABLE", "合并单元格的行列跨度无效")
                    result["attrs"][key] = value
            if kind == "heading" and (type(attrs.get("level", 1)) is not int or not 1 <= attrs.get("level", 1) <= 6):
                raise CapabilityError(422, "INVALID_REPORT_HEADING", "标题级别需要 1 到 6 的整数")
            if kind == "reportDiagram":
                from .diagrams import DiagramSpec
                from pydantic import ValidationError
                try:
                    result["attrs"]["spec"] = DiagramSpec.model_validate(attrs.get("spec")).model_dump()
                except ValidationError as error:
                    raise CapabilityError(422, "INVALID_DIAGRAM", "结构图节点或连线格式无效") from error
            if kind in {"reportChart", "reportImage", "reportDiagram"}:
                if attrs.get("width_percent", 100) not in {50, 100} or attrs.get("alignment", "center") not in {"left", "center", "right"}:
                    raise CapabilityError(422, "INVALID_FIGURE_LAYOUT", "图片宽度和对齐方式无效")
                result["attrs"].setdefault("width_percent", 100)
                result["attrs"].setdefault("alignment", "center")
        elif kind == "citation":
            if attrs.get("kind") not in {"material", "patent"} or not isinstance(attrs.get("source_id"), str):
                raise CapabilityError(422, "INVALID_REPORT_CITATION", "引用需要明确的来源类型和标识")
            result["attrs"] = {key: str(attrs[key]) for key in ("kind", "source_id", "label") if key in attrs}
        if kind == "text":
            if not isinstance(raw.get("text"), str):
                raise CapabilityError(422, "INVALID_REPORT_TEXT", "正文文字无效")
            result["text"] = raw["text"]
        if raw.get("marks"):
            result["marks"] = []
            for mark in raw["marks"]:
                if not isinstance(mark, dict) or mark.get("type") not in MARKS:
                    raise CapabilityError(422, "INVALID_REPORT_MARK", "正文包含不支持的文字样式；引用必须使用 citation 节点，不能放在 marks 中", {
                        "allowed_marks": sorted(MARKS), "citation_kinds": ["material", "patent"],
                        "citation_node": {"type": "citation",
                            "attrs": {"kind": "material", "source_id": "真实来源段落 id"}}})
                value = {"type": mark["type"]}
                if mark["type"] == "link":
                    href = mark.get("attrs", {}).get("href", "")
                    if urlsplit(href).scheme not in {"http", "https", "mailto"}:
                        raise CapabilityError(422, "INVALID_REPORT_LINK", "链接地址无效")
                    value["attrs"] = {"href": href, "target": "_blank", "rel": "noopener noreferrer"}
                result["marks"].append(value)
        if "content" in raw:
            if not isinstance(raw["content"], list):
                raise CapabilityError(422, "INVALID_REPORT_NODE", "正文子节点需要列表")
            result["content"] = [clean(child, f"{path}.{index}", depth + 1) for index, child in enumerate(raw["content"])]
        if kind in {"paragraph", "heading", "reportTitle", "codeBlock"} and any(
                child["type"] not in INLINE_TYPES for child in result.get("content", [])):
            raise CapabilityError(422, "INVALID_REPORT_NODE", "段落和标题只能包含文字、换行及引用")
        allowed_children = {"doc": BLOCK_TYPES - {"listItem", "tableRow", "tableCell", "tableHeader"},
            "table": {"tableRow"}, "tableRow": {"tableCell", "tableHeader"},
            "bulletList": {"listItem"}, "orderedList": {"listItem"},
            "listItem": {"paragraph", "bulletList", "orderedList", "blockquote"},
            "tableCell": {"paragraph", "bulletList", "orderedList"}, "tableHeader": {"paragraph"},
            "blockquote": {"paragraph", "heading", "bulletList", "orderedList"}}
        if kind in allowed_children and any(child["type"] not in allowed_children[kind] for child in result.get("content", [])):
            raise CapabilityError(422, "INVALID_REPORT_NODE", "正文节点嵌套关系无效")
        if kind in INLINE_TYPES | {"reportChart", "reportDiagram", "reportImage", "horizontalRule"} and result.get("content"):
            raise CapabilityError(422, "INVALID_REPORT_NODE", "此类型的节点不能包含正文子节点")
        return result

    value = clean(document, "root")
    children = value["content"]
    if not children or children[0]["type"] != "reportTitle" or sum(node["type"] == "reportTitle" for node in walk_nodes(value)) != 1:
        raise CapabilityError(422, "REPORT_TITLE_REQUIRED", "报告首个节点需要唯一的报告标题")
    title = node_text(children[0]).strip()
    if not title or len(title) > 300:
        raise CapabilityError(422, "INVALID_REPORT_TITLE", "报告标题需要 1 到 300 个字符")
    if len(children) < 2:
        raise CapabilityError(422, "EMPTY_REPORT", "报告至少需要保留一个正文节点")
    return value


def inline_markdown(node):
    if node["type"] != "text":
        return node_text(node)
    text = node["text"]
    for mark in reversed(node.get("marks", [])):
        kind = mark["type"]
        if kind in {"bold", "italic", "strike", "code"}:
            delimiter = {"bold": "**", "italic": "*", "strike": "~~", "code": "`"}[kind]
            text = delimiter + text + delimiter
        elif kind == "link":
            text = f"[{text}]({mark['attrs']['href']})"
    return text


def node_markdown(node):
    kind = node["type"]
    if kind in INLINE_TYPES:
        return inline_markdown(node)
    content = node.get("content", [])
    if kind in {"paragraph", "heading", "reportTitle", "codeBlock"}:
        return "".join(inline_markdown(child) for child in content)
    if kind in {"bulletList", "orderedList"}:
        return "\n".join((f"{index}. " if kind == "orderedList" else "- ") + node_markdown(child).replace("\n", "\n  ")
                          for index, child in enumerate(content, node.get("attrs", {}).get("start", 1)))
    text = "\n\n".join(node_markdown(child) for child in content)
    return "> " + text.replace("\n", "\n> ") if kind == "blockquote" else text


def project_blocks(document, assets=None):
    assets = assets or {}
    blocks = []
    for node in document["content"][1:]:
        attrs, kind = node.get("attrs", {}), node["type"]
        block = {"id": attrs["id"], "rich_text": deepcopy(node)}
        if kind == "heading":
            block.update(type="heading", text=node_markdown(node), level=attrs.get("level", 1))
        elif kind == "table":
            rows = [[node_text(cell) for cell in row.get("content", [])] for row in node.get("content", [])]
            block.update(type="table", columns=rows[0] if rows else [""], rows=rows[1:], text=node_markdown(node))
        elif kind in {"reportChart", "reportDiagram", "reportImage"}:
            asset = deepcopy(assets.get(attrs.get("asset_id"), {}))
            block.update(type={"reportChart": "chart", "reportDiagram": "diagram", "reportImage": "image"}[kind],
                caption=attrs.get("caption", ""), layout={"width_percent": attrs.get("width_percent", 100), "alignment": attrs.get("alignment", "center")})
            if kind == "reportChart":
                block.update(chart=asset, chart_id=attrs.get("chart_id"), chart_version_id=attrs.get("chart_version_id"))
            else:
                block.update(asset=asset, spec=deepcopy(attrs.get("spec")) if kind == "reportDiagram" else None)
        else:
            block.update(type="paragraph", text=node_markdown(node))
        blocks.append(block)
    return blocks


def inline_nodes(tokens):
    result, marks = [], []
    for token in tokens or []:
        if token.type in {"strong_open", "em_open", "s_open", "link_open"}:
            kind = {"strong_open": "bold", "em_open": "italic", "s_open": "strike", "link_open": "link"}[token.type]
            mark = {"type": kind}
            if kind == "link":
                mark["attrs"] = {"href": token.attrGet("href") or ""}
            marks.append(mark)
        elif token.type in {"strong_close", "em_close", "s_close", "link_close"}:
            if marks:
                marks.pop()
        elif token.type in {"text", "code_inline"}:
            if token.content:
                result.append({"type": "text", "text": token.content,
                    **({"marks": deepcopy(marks) + ([{"type": "code"}] if token.type == "code_inline" else [])}
                       if marks or token.type == "code_inline" else {})})
        elif token.type in {"softbreak", "hardbreak"}:
            result.append({"type": "hardBreak"})
    return result


def markdown_nodes(text):
    nodes, stack = [], []
    mapping = {"paragraph": "paragraph", "heading": "heading", "bullet_list": "bulletList", "ordered_list": "orderedList",
               "list_item": "listItem", "blockquote": "blockquote", "table": "table", "tr": "tableRow", "th": "tableHeader", "td": "tableCell"}
    for token in MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"]).parse(text):
        base = token.type.removesuffix("_open").removesuffix("_close")
        if token.nesting == 1 and base in mapping:
            node = {"type": mapping[base], "content": []}
            if base == "heading":
                node["attrs"] = {"level": int(token.tag[1])}
            (stack[-1]["content"] if stack else nodes).append(node)
            stack.append(node)
        elif token.nesting == -1 and base in mapping:
            stack.pop()
        elif token.type == "inline":
            (stack[-1]["content"] if stack else nodes).extend(inline_nodes(token.children))
        elif token.type in {"fence", "code_block"}:
            (stack[-1]["content"] if stack else nodes).append({"type": "codeBlock", "content": [{"type": "text", "text": token.content}]})
        elif token.type == "hr":
            (stack[-1]["content"] if stack else nodes).append({"type": "horizontalRule"})
    # Markdown table cells contain inline content; Tiptap cells contain paragraphs.
    for root in nodes:
        for node in walk_nodes(root):
            if node["type"] in {"tableCell", "tableHeader"} and any(c["type"] in INLINE_TYPES for c in node["content"]):
                node["content"] = [{"type": "paragraph", "content": node["content"]}]
    return nodes or [{"type": "paragraph", "content": []}]


def from_legacy(content, namespace="legacy"):
    if content.get("schema_version") == 2:
        return deepcopy(content["document"]), deepcopy(content.get("assets", {}))
    title = {"type": "reportTitle", "attrs": {"id": "report-title"}, "content": inline_nodes(
        MarkdownIt().parseInline(content["title"])[0].children)}
    nodes, assets = [title], {}
    for block in content["blocks"]:
        kind, identifier = block["type"], block["id"]
        attrs = {"id": identifier}
        if kind in {"heading", "paragraph"}:
            values = markdown_nodes(block.get("text", ""))
            if kind == "heading":
                values = [{"type": "heading", "attrs": {"level": block.get("level", 1)}, "content": values[0].get("content", [])}]
            values[0]["attrs"] = {**values[0].get("attrs", {}), **attrs}
            nodes.extend(values)
        elif kind == "table":
            def row(values, header=False):
                return {"type": "tableRow", "content": [{"type": "tableHeader" if header else "tableCell", "content": markdown_nodes(str(value))} for value in values]}
            columns = block.get("columns") or block.get("headers") or []
            rows = [list(values.values()) if isinstance(values, dict) else values for values in block["rows"]]
            nodes.append({"type": "table", "attrs": attrs, "content": [*([row(columns, True)] if columns else []), *[row(values) for values in rows]]})
        elif kind == "chart":
            chart = block["chart"]
            key = chart["id"] + ":" + chart["version_id"]
            assets[key] = deepcopy(chart)
            nodes.append({"type": "reportChart", "attrs": {**attrs, "asset_id": key,
                "chart_id": chart["id"], "chart_version_id": chart["version_id"], "caption": block.get("caption", ""), **block.get("layout", {})}})
        elif kind in {"diagram", "image"}:
            asset = block.get("asset", {})
            key = block.get("rich_text", {}).get("attrs", {}).get("asset_id") or kind + ":" + identifier
            assets[key] = deepcopy(asset)
            values = {**attrs, "asset_id": key, "caption": block.get("caption", ""), **block.get("layout", {})}
            if kind == "diagram":
                values["spec"] = deepcopy(block["spec"])
            else:
                values["file_id"] = asset.get("file_id")
            nodes.append({"type": "reportDiagram" if kind == "diagram" else "reportImage", "attrs": values})
    return normalize_document({"type": "doc", "content": nodes}, namespace=namespace), assets


def sync_projection(original, revised, namespace):
    """Legacy operations preserve rich nodes that they did not actually change."""
    old = {block["id"]: block for block in original["blocks"]}
    legacy = {key: deepcopy(value) for key, value in revised.items() if key not in {"schema_version", "document"}}
    document, assets = from_legacy(legacy, namespace)
    for index, node in enumerate(document["content"]):
        identifier = node.get("attrs", {}).get("id")
        before = old.get(identifier)
        after = next((block for block in revised["blocks"] if block["id"] == identifier), None)
        if before and after and before == after and before.get("rich_text"):
            document["content"][index] = deepcopy(before["rich_text"])
        elif (before and after and original.get("source", {}).get("study") and node["type"] == "paragraph"
              and before["type"] == after["type"] == "paragraph"):
            citations = [deepcopy(item) for item in before.get("rich_text", {}).get("content", [])
                         if item["type"] == "citation"]
            linked = {item["attrs"]["source_id"] for item in citations}
            for ref in original.get("source_references", []):
                number = ref.get("evidence", {}).get("content", {}).get("application_number")
                if number and number in after["text"] and ref["source_id"] not in linked:
                    citations.append({"type": "citation", "attrs": {"kind": "patent", "source_id": ref["source_id"],
                                       "label": f"[{ref['number']}]"}})
            node.setdefault("content", []).extend(citations)
    if original["title"] == revised["title"]:
        document["content"][0] = deepcopy(original["document"]["content"][0])
    return canonical_content(document, base=revised, assets={**original.get("assets", {}), **assets}, namespace=namespace)


def canonical_content(document, *, base=None, assets=None, namespace="document"):
    value = normalize_document(document, namespace)
    result = deepcopy(base or {})
    result.update(schema_version=2, title=node_text(value["content"][0]).strip(), document=value,
                  assets=deepcopy(assets if assets is not None else result.get("assets", {})))
    result["blocks"] = project_blocks(value, result["assets"])
    return result


def comparison_blocks(content):
    document, assets = from_legacy(content)
    return project_blocks(document, assets)


def content_for_targets(content, identifiers):
    """Resolve identities introduced by the legacy display adapter when editing."""
    if content.get("schema_version") != 2 and set(identifiers) - {b["id"] for b in content["blocks"]}:
        document, assets = from_legacy(content)
        return canonical_content(document, base=content, assets=assets)
    return content
