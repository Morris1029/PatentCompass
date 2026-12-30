"""Detached report construction and revision; no application state is required."""

from patentcompass_agent import read_prompt

from copy import deepcopy
import json
from uuid import NAMESPACE_URL, uuid5

from .contracts import CapabilityError


DEFAULT_REPORT_LAYOUT = {
    "template_version": "statistical-brief-v1", "paper_size": "A4",
    "page_width_inches": 8.27, "page_height_inches": 11.69,
    "margins_inches": {"top": 0.75, "bottom": 0.75, "left": 0.8, "right": 0.8},
    "font_family": "Noto Sans CJK SC", "body_font_pt": 10.5, "chart_width_inches": 6.5,
}


NAVIGATION_REPORT_LAYOUT = {**DEFAULT_REPORT_LAYOUT, "template_version": "navigation-v2",
                            "font_family": "仿宋", "body_font_pt": 14,
                            "margins_inches": {"top": 1, "bottom": 1, "left": 1, "right": 1}}


def patent_reference(evidence):
    authors = "、".join(evidence.get("applicants") or []) or "申请人未载明"
    title = evidence.get("title") or "题名未载明"
    number = evidence.get("publication_number") or next(iter(evidence.get("publication_numbers") or []), "")
    if not number:
        number = "公开号未载明（申请号 " + (evidence.get("application_number") or "未载明") + "）"
    date = evidence.get("publication_date") or "公开日期未载明"
    return f"{authors.rstrip().rstrip('.')}. {title}: {number}[P]. {date}."


def scope_method(snapshot):
    """Disclose the actual search and review recorded when this scope was adopted."""
    fixed = (snapshot.get("scope") or {}).get("fixed_selection") or {}
    method = fixed.get("method")
    if not method:
        return ""
    parts = [f"检索库为{method['dataset_name']}（版本 {fixed['version']}，共 {method['dataset_count']} 件）。"]
    if method.get("original_request"):
        parts.append(f"原研究问题为“{method['original_request']}”。")
    if method.get("broadened_to"):
        parts.append(f"原主题「{method['original_topic']}」没有可直接纳入的申请，"
                     f"经确认将研究范围扩大到「{method['broadened_to']}」。总体统计不能作为原专题的统计结果。")
    if branches := method.get("branch_counts"):
        hits_by_branch = "、".join(f"「{name}」{n} 件" for name, n in branches.items())
        parts.append(f"本次选入申请中，标题或摘要分别命中{hits_by_branch}，可有重合。词面命中不能证明技术效果。")
        if not all(branches.values()):
            parts.append("部分路线缺少直接文字依据，不能据此判定路线优劣。")
    if method.get("strategy"):
        parts.append(f"检索策略为“{method['strategy']}”。")
    filters = method.get("filters") or {}
    fields = [f"{label} {filters[k]}" for k, label in (("q", "关键词"), ("ipc", "IPC"), ("applicant", "申请人"),
              ("start", "申请起始年"), ("end", "申请结束年"), ("application_number", "申请号"), ("publication_number", "公开号"))
              if filters.get(k)]
    if fields:
        parts.append("限定条件包括" + "、".join(fields) + "。")
    counts = method.get("counts") or {}
    hits = [f"{label} {counts[k]} 件" for k, label in (("keywords", "关键词命中"), ("ipc", "IPC 补检"),
            ("related", "邻近词补检"), ("hybrid", "混合检索")) if counts.get(k)]
    if hits:
        parts.append("，".join(hits) + "，各路可能重叠。")
    if method.get("truncated"):
        parts.append("混合检索仅保留排名靠前的候选，未截断关键词命中。")
    if method.get("fallback_reason"):
        parts.append(f"检索限制为{method['fallback_reason'].rstrip('。')}。")
    if "candidate_count" in method:
        parts.append(f"按申请号去重后共 {method['candidate_count']} 件候选。")
    if counts and not fixed.get("full_dataset"):
        parts.append(f"初筛拟纳入 {counts.get('include', 0)} 件，"
                     f"待复核 {counts.get('review', 0)} 件，拟排除 {counts.get('exclude', 0)} 件。"
                     f"人工调整 {method.get('manual_changes', 0)} 件，只有确认选中的申请计入研究。")
        if "screened" in method:
            parts.append(f"模型根据标题及摘要节选判断 {method['screened']} 件边界候选，补充纳入 {method['screen_added']} 件。"
                         f"模型未完成判断且规则证据不足的 {method['screen_fallback']} 件默认排除。")
        elif hits:
            parts.append("仅有相邻分类或混合排序依据的申请需人工复核，明确命中排除词的申请默认不纳入。")
    if method.get("operation") == "add":
        parts.append(f"与原范围 {method['previous_count']} 件合并去重。")
    parts.append(f"研究范围 V{fixed['number']} 最终纳入 {fixed['count']} 件，结论仅适用于该样本。")
    return "".join(parts)


def build_report_content(snapshot, *, default_layout=None):
    """Build a detached report from explicit facts and frozen assets.

    Required snapshot keys: project_name, analysis_id, scope, summary, sources,
    charts, evidence, representatives. Optional views adds semantic sections.
    Sources contain file_name, quality, source_metadata; chart snapshots contain
    id, version_id, kind, data and option. No project or database is consulted.
    """
    summary = snapshot["summary"]
    blocks = []

    def add(key, kind, **values):
        block_id = str(uuid5(NAMESPACE_URL, f"patentcompass:{snapshot['analysis_id']}:{key}"))
        blocks.append({"id": block_id, "type": kind, **values})

    add("scope-heading", "heading", text="研究范围与数据说明", level=1)
    add("overview", "paragraph", text=(
        f"本报告统计当前确认范围内的 {summary.get('application_count', 0)} 条申请记录，"
        f"涉及 {summary.get('publication_count', 0)} 个公开标识及 "
        f"{summary.get('abstract_count', 0)} 份行级摘要。结论仅适用于已导入样本，不能代表全部检索结果。"))
    scope_labels = {"industry": "研究行业", "goal": "决策目标", "need": "应用需求", "focus": "关注对象",
                    "q": "统计关键词", "query": "检索词", "keyword": "检索词", "region": "地区",
                    "source_region": "来源地区说明", "coverage": "覆盖说明", "applicant": "申请人", "ipc": "IPC",
                    "start": "申请起始年份", "end": "申请结束年份",
                    "application_start": "申请起始日期", "application_end": "申请结束日期"}
    scope_values = {**snapshot["scope"], **(snapshot["scope"].get("filters") or {})}
    scope_description = "；".join(f"{label}：{scope_values[key]}" for key, label in scope_labels.items()
                                  if scope_values.get(key))
    if snapshot["scope"].get("fixed_selection"):
        origin = (snapshot.get("selection_origin") or {}).get("label")
        selection = "已确认的固定申请集合" + (f"（{origin}）" if origin else "")
        scope_description = "；".join(filter(None, [selection, scope_description]))
    add("scope", "paragraph", text="确认范围：" + (scope_description or "按本次冻结的研究范围统计"))
    if method := scope_method(snapshot):
        add("scope-method", "paragraph", text=method)
    if summary.get("subset_id"):
        add("subset", "paragraph", text=f"本次专题分析选取研究范围 {summary['scope_application_count']} 件申请中的"
            f" {summary['application_count']} 件，以下统计和图表仅覆盖该子集。")
    if snapshot.get("coverage") and summary.get("yearly"):
        years = [item["year"] for item in summary["yearly"]]
        dated = sum(item["count"] for item in summary["yearly"])
        located = snapshot["coverage"]["located"]
        add("scope-coverage", "paragraph", text=f"申请年份覆盖 {min(years)} 至 {max(years)} 年，"
            f"可统计 {dated} 件，缺失 {summary['application_count'] - dated} 件。"
            f"申请人来源可核查 {located} 件，缺失 {summary['application_count'] - located} 件。")
    for index, source in enumerate(snapshot["sources"]):
        metadata, quality = source["source_metadata"], source["quality"]
        conditions = "；".join(f"{label}：{metadata[key]}" for key, label in (
            ("query", "原始检索式"), ("search_query", "原始检索式"), ("region", "原始地区筛选"))
                               if metadata.get(key))
        add(f"source-{index}", "paragraph", text=(
            f"原始文件：{source['file_name']}。{conditions + '。' if conditions else ''}"
            f"导入校验得到 {quality.get('application_count', 0)} 条有效申请、"
            f"{quality.get('publication_count', 0)} 个公开标识，"
            f"记录异常 {len(quality.get('errors', []))} 项。"))
        for warning_index, warning in enumerate(quality.get("warnings", [])):
            add(f"source-{index}-warning-{warning_index}", "paragraph", text=str(warning))
    add("counting", "paragraph", text=(
        "统计以申请记录为单位，共同申请人分别全计数，多 IPC 标签分别计数。"
        "因此申请人或 IPC 合计可超过申请总量。公开标识与申请记录分开统计。"))
    for key, heading, field, columns in (
        ("yearly", "年度申请分布", "yearly", ["年度", "申请数量"]),
        ("applicants", "主要申请人", "applicants", ["申请人", "申请数量"]),
        ("ipc", "IPC 技术分类", "ipc", ["IPC 分类", "申请数量"]),
    ):
        add(f"{key}-heading", "heading", text=heading, level=1)
        rows = summary.get(field, [])
        label = {"yearly": "year", "applicants": "name", "ipc": "code"}[key]
        question, caveat = {
            "yearly": ("各申请年的样本量有何差异？", "未列出的年份不能直接视为零申请，近期公开可能尚不完整。"),
            "applicants": ("哪些申请人在样本中出现较多？", "共同申请分别计数，申请量不能代替市场份额。"),
            "ipc": ("样本集中在哪些 IPC 分类？", "一件申请可归入多个分类，低频分类不能据此认定为技术空白。"),
        }[key]
        add(f"{key}-question", "paragraph", text=question + "按已确认范围内的申请记录计数，数据来源见首节。")
        if not rows:
            add(f"{key}-missing", "paragraph", text="缺少可统计的分组记录，暂不判断分布。")
            continue
        limit = len(rows) if key == "yearly" else 15
        add(f"{key}-table", "table", columns=columns,
            rows=[[str(row.get(label, "")), str(row["count"])] for row in rows[:limit]],
            caption="全部入选记录统计" if limit >= len(rows) else f"按数量展示前 {min(limit, len(rows))} 项")
        for chart in snapshot["charts"]:
            if chart["kind"] == key and len(rows) > 1:
                add(f"{key}-chart", "chart", chart=deepcopy(chart),
                    chart_id=chart["id"], chart_version_id=chart["version_id"],
                    caption=chart["data"].get("title", heading),
                    layout={"width_percent": 100, "alignment": "center"})
        maximum = max(row["count"] for row in rows)
        leaders = [str(row[label]) for row in rows if row["count"] == maximum and row.get(label) is not None]
        if leaders:
            names = "、".join(leaders[:3]) + (f"等 {len(leaders)} 项" if len(leaders) > 3 else "")
            finding = f"{names}对应的申请数为 {maximum} 件。" if len(rows) == 1 else (
                f"{names}各有 {maximum} 件，并列最多。" if len(leaders) > 1 else f"{names}最多，共 {maximum} 件。")
            add(f"{key}-finding", "paragraph", text=finding + caveat)
    technology = snapshot.get("views", {}).get("technology", {})
    semantic_ready = technology.get("status") == "ready" and technology.get("data", {}).get("classification") == "semantic"
    strategy_ready = bool((snapshot.get("views", {}).get("opportunities", {}).get("data") or {}).get("items"))
    if semantic_ready:
        data = technology["data"]
        coverage = data.get("coverage", {})
        add("semantic-heading", "heading", text="全量语义分类与技术结构", level=1)
        add("semantic-coverage", "paragraph", text=(
            f"已处理 {coverage.get('processed_count', 0)} 条入选申请，可靠归类 {coverage.get('classified_count', 0)} 条，"
            f"待复核 {coverage.get('review_count', 0)} 条。分类归属及数量来自固定分析版本，待复核记录仍保留在总体中。"))
        themes = {}
        for dimension, label in (("elements", "基础要素"), ("methods", "技术方法"), ("scenarios", "应用场景")):
            rows = data.get("taxonomy", {}).get(dimension, [])
            themes.update({item["id"]: item["label"] for item in rows})
            add(f"semantic-{dimension}-heading", "heading", text=label, level=2)
            add(f"semantic-{dimension}-table", "table", columns=[label, "涉及申请数"],
                rows=[[item["label"], str(item.get("count", 0))] for item in rows], caption="多标签分别计数")
            for chart in snapshot["charts"]:
                if chart["kind"] == dimension:
                    add(f"semantic-{dimension}-chart", "chart", chart=deepcopy(chart), chart_id=chart["id"],
                        chart_version_id=chart["version_id"], caption=label,
                        layout={"width_percent": 100, "alignment": "center"})
        landscape = snapshot.get("views", {}).get("landscape", {}).get("data", {})
        if landscape.get("subject_matrix"):
            add("matrix-heading", "heading", text="申请人与技术方法交叉统计", level=1)
            add("matrix-table", "table", columns=["申请人", "技术方法", "申请数"], rows=[
                [item["applicant"], themes.get(item["theme_id"], item["theme_id"]), str(item["count"])]
                for item in landscape["subject_matrix"]], caption="逐条申请归属计算；共同申请人全计数")
    opportunities = (snapshot.get("views", {}).get("opportunities", {}).get("data") or {}).get("items", [])
    if opportunities:
        originals = {item["application_id"]: item for item in snapshot.get("evidence", []) if item.get("application_id")}
        add("directions-heading", "heading", text="候选研究方向与风险关注", level=1)
        for item in opportunities:
            if item.get("basis") == "mock":
                add(f"direction-mock-{item['id']}", "paragraph", text="模拟方案（不计入真实专利证据）", direction_id=item["id"])
            add(f"direction-{item['id']}", "heading", text=f"{item.get('priority', '')} {item['title']}", level=2,
                direction_id=item["id"])
            add(f"direction-description-{item['id']}", "paragraph", text=item.get("description", ""), direction_id=item["id"])
            add(f"direction-support-{item['id']}", "paragraph", text=(
                f"样本支持记录 {item.get('support_count', 0)} 条。{item.get('priority_reason', '')}"
                "外部补检尚未执行，不能据此认定技术空白、可专利性或法律结论。"), direction_id=item["id"],
                application_ids=item.get("supporting_application_ids", []))
            for index, application_id in enumerate(item.get("supporting_application_ids", [])[:3]):
                evidence = next((row for row in snapshot.get("evidence", []) if row.get("application_id") == application_id
                    and row.get("content", {}).get("direction_id") == item["id"]), None) or originals.get(application_id)
                if evidence:
                    original = evidence["content"]
                    quotes = original.get("semantic_evidence", [])
                    quote = next((part.get("quote") for part in quotes if part.get("theme_id") in
                                  {item.get("method_theme_id"), item.get("scenario_theme_id")}), original.get("abstract", "")[:280])
                    quote = next((part["quote"] for part in item.get("evidence", []) if part["application_id"] == application_id), quote)
                    add(f"direction-evidence-{item['id']}-{index}", "paragraph", text=(
                        f"原文依据：{original.get('application_number', application_id)}；"
                        f"工作表 {original.get('source_sheet', '')}，第 {original.get('source_row', '')} 行。{quote}"),
                        direction_id=item["id"], application_id=application_id, evidence_id=evidence["id"])
            for index, comparison in enumerate(item.get("counterexample_search", {}).get("results", [])[:3]):
                evidence = originals.get(comparison["application_id"])
                number = evidence["content"].get("application_number") if evidence else comparison["application_id"]
                add(f"direction-comparison-{item['id']}-{index}", "paragraph", text=(
                    f"本地相近记录（待人工核对）：{number}。{comparison.get('quote', '')}"),
                    direction_id=item["id"], application_id=comparison["application_id"],
                    evidence_id=evidence["id"] if evidence else None)
            for risk in item.get("risks", []):
                add(f"risk-{risk['id']}", "paragraph", text=f"风险关注：{risk['title']}。{risk.get('reason', '')}",
                    risk_id=risk["id"], direction_id=item["id"])
    blocks.extend(_roadmap_blocks({"source": snapshot}, snapshot["analysis_id"], allow_unavailable=True))
    geography = snapshot.get("views", {}).get("geography", {}).get("data") or {}
    if geography.get("country"):
        origin = "来源国家或地区" if "offices" in geography else "来源国家"
        add("source-country-heading", "heading", text="申请人" + origin, level=1)
        add("source-country-table", "table", columns=[origin, "申请数"],
            rows=[[item["country"], str(item["count"])] for item in geography["country"]],
            caption="同一申请在每个来源地计一次，来源地不等于保护地")
        for field, label in (("provinces", "省或州"), ("cities", "城市或地区")):
            if geography.get(field):
                add("source-" + field, "table", columns=[label, "申请数"],
                    rows=[[item["name"], str(item["count"])] for item in geography[field][:15]],
                    caption=f"{label}有记录 {geography[field + '_coverage']} 件，按申请数最多列出前 15 项")
        add("source-country-limit", "paragraph", text=(summary.get("source_metadata") or {}).get("geography_note")
            or "各地样本规模及收录年份可能不同，来源分布不能推算全球市场份额。")
    add("limits-heading", "heading", text="可用结论与待补充资料", level=1)
    add("limits", "paragraph", text=(
        "本次提供年度、申请人和 IPC 描述性统计，以及原文摘要定位。"
        + ("语义分类覆盖全部入选记录；候选方向与阶段行动仅用于后续核查，不表示已证明的技术空白。" if semantic_ready else
           "候选方向与阶段行动基于核验原文提出，属于待验证研究建议，不代表全量语义分类或已证明的技术空白。" if strategy_ready else
           "IPC 分类不能直接替代语义技术路线。当前固定分析未形成语义分类和候选路线结论。")
        + "有效保护地及完整同族布局仍需核查权利要求、法律状态和同族记录。"))
    add("representatives-heading", "heading", text="样本记录与原文证据附录", level=1)
    add("representatives-method", "paragraph", text=(
        "以下按申请日期从新到旧列出最多五条样本记录，仅用于追溯原文，不代表技术重要性排名。"
        "保留样本摘要原文，不据此推断授权或法律状态。"))
    for i, record in enumerate(snapshot["representatives"], 1):
        key = record["application_id"]
        add(f"patent-{key}", "heading", level=2,
            text=f"{record['application_number']} {record['title']}")
        add(f"patent-source-{key}", "paragraph", text=(
            f"[{i}] {patent_reference(record)} "
            f"来源工作表：{record['source_sheet']}；原始行：{record['source_row']}；"
            f"数据版本：{record['dataset_version_id']}。"), application_id=key)
        add(f"abstract-{key}", "paragraph", text=record["abstract"], application_id=key)
    title = "专利导航研究报告" if semantic_ready or strategy_ready else "专利样本统计简报"
    if summary.get("subset_id"):
        title = f"专题分析 · {title}"
    return {"title": f"{snapshot['project_name']} {title}", "blocks": blocks,
            "layout": deepcopy(NAVIGATION_REPORT_LAYOUT if (semantic_ready or strategy_ready) and default_layout in (None, DEFAULT_REPORT_LAYOUT)
                               else default_layout or DEFAULT_REPORT_LAYOUT),
            "source": {key: deepcopy(value) for key, value in snapshot.items()
                       if key not in {"charts", "evidence", "representatives", "project_name"}},
            "evidence_snapshot": deepcopy(snapshot["evidence"]),
            "representative_snapshot": deepcopy(snapshot["representatives"])}


def _response_text(response):
    content = response.get("content")
    if not isinstance(content, str) or not content.strip() or len(content) > 40000:
        raise CapabilityError(502, "INVALID_MODEL_RESPONSE", "模型没有返回有效的报告文字")
    return content.strip()


def replace_block(content, block_id, replacement):
    from .report_document import content_for_targets
    content = content_for_targets(content, [block_id])
    original = content
    content = deepcopy(content)
    block = next((block for block in content["blocks"] if block["id"] == block_id), None)
    if not block:
        raise CapabilityError(404, "BLOCK_NOT_FOUND", "指定正文块不存在")
    if block["type"] not in {"paragraph", "heading"}:
        raise CapabilityError(422, "BLOCK_TYPE_UNSUPPORTED", "首轮仅支持替换段落或标题文字")
    block["text"] = replacement
    if original.get("schema_version") == 2:
        from .report_document import sync_projection
        return sync_projection(original, content, "replace:" + block_id)
    return content


def _roadmap_blocks(content, namespace, allow_unavailable=False):
    view = content.get("source", {}).get("views", {}).get("roadmap", {})
    items = (view.get("data") or {}).get("items", [])
    if view.get("status") != "ready" or not items:
        if allow_unavailable:
            return []
        raise CapabilityError(409, "ROADMAP_UNAVAILABLE", "当前报告固定分析版本尚无可追加的布局与路线图，请先完成全量语义分析")
    blocks = []

    def add(key, kind, **values):
        blocks.append({"id": str(uuid5(NAMESPACE_URL, f"patentcompass:{namespace}:roadmap:{key}")),
                       "type": kind, **values})

    add("heading", "heading", text="布局与路线图", level=1, section="roadmap")
    for item in items:
        direction_id = item["id"]
        add(direction_id, "heading", text=f"{item.get('priority', '')} {item['title']}", level=2,
            direction_id=direction_id)
        if item.get("provenance"):
            add(direction_id + "-basis", "paragraph", text=item["provenance"]["label"], direction_id=direction_id)
        for name in ("goal_fit", "technical_difference"):
            if item.get(name):
                add(direction_id + "-" + name, "paragraph", text=item[name], direction_id=direction_id)
        for i, row in enumerate(item.get("counterexample_search", {}).get("results", [])[:2]):
            add(f"{direction_id}-comparison-{i}", "paragraph",
                text=f"技术对照 · {row.get('application_number', '')} {row['title']}（单列核查）",
                direction_id=direction_id, application_ids=[row["application_id"]])
        if item.get("evidence_gaps"):
            add(direction_id + "-gaps", "paragraph", text="待补证事项 · " + "、".join(item["evidence_gaps"]),
                direction_id=direction_id)
        add(direction_id + "-conditions", "paragraph", text="推进条件：" + "；".join(item.get("conditions", [])),
            direction_id=direction_id)
        for phase in item.get("phases", []):
            add(phase["id"], "heading", text=phase["title"], level=3, direction_id=direction_id, phase_id=phase["id"])
            if phase.get("deliverable"):
                add(phase["id"] + "-deliverable", "paragraph", text="阶段交付物：" + phase["deliverable"], direction_id=direction_id)
            if phase.get("acceptance"):
                add(phase["id"] + "-acceptance", "paragraph", text="验收条件：" + phase["acceptance"], direction_id=direction_id)
            for index, action in enumerate(phase.get("actions", [])):
                add(f"{phase['id']}-action-{index}", "paragraph", text=(
                    f"行动：{action['title']}；负责人：{action.get('owner', '待分配')}；"
                    f"状态：{'待外部验证' if action.get('status') == 'pending_external' else '待执行'}。"),
                    direction_id=direction_id, action_id=action.get("id"))
        add(direction_id + "-boundary", "paragraph", text="外部补检尚未执行；本节为样本核查计划，不能替代完整检索或法律判断。",
            direction_id=direction_id, application_ids=item.get("supporting_application_ids", []))
    return blocks


def _validated_layout(change, *, chart=False):
    if not isinstance(change, dict) or not change:
        raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "请提供有效的排版设置")
    if chart:
        if set(change) - {"width_percent", "alignment"}:
            raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "图表排版仅支持宽度和对齐")
        if "width_percent" in change and change["width_percent"] not in {50, 100}:
            raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "图表宽度只能为 50 或 100")
        if "alignment" in change and change["alignment"] not in {"left", "center", "right"}:
            raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "无效的图表对齐方式")
        return deepcopy(change)
    allowed = {"paper_size", "page_width_inches", "page_height_inches", "margins_inches", "font_family", "body_font_pt", "chart_width_inches"}
    if set(change) - allowed:
        raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "报告排版包含不支持的设置")
    for key, value in change.items():
        if key == "paper_size" and value != "A4":
            raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "当前仅支持 A4 页面")
        if key == "font_family" and (not isinstance(value, str) or not value.strip() or len(value) > 100):
            raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "无效的字体名称")
        if key == "margins_inches":
            if not isinstance(value, dict) or set(value) - {"top", "bottom", "left", "right"}:
                raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "页边距设置无效")
            if any(isinstance(item, bool) or not isinstance(item, (int, float)) or not 0.25 <= item <= 2 for item in value.values()):
                raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "页边距须在 0.25 到 2 英寸之间")
        bounds = {"page_width_inches": (6, 12), "page_height_inches": (8, 16), "body_font_pt": (8, 24), "chart_width_inches": (2, 10)}
        if key in bounds and (isinstance(value, bool) or not isinstance(value, (int, float)) or not bounds[key][0] <= value <= bounds[key][1]):
            raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "页面、字体或图表尺寸超出支持范围")
    return deepcopy(change)


def _new_block(raw, block_id):
    if not isinstance(raw, dict) or set(raw) - {"id", "type", "text", "level", "columns", "rows", "caption"}:
        raise CapabilityError(422, "INVALID_REPORT_BLOCK", "新增正文块格式无效")
    block = {**deepcopy(raw), "id": raw.get("id") or block_id}
    if not isinstance(block["id"], str) or not 1 <= len(block["id"]) <= 200:
        raise CapabilityError(422, "INVALID_REPORT_BLOCK", "正文块标识无效")
    if block.get("type") in {"paragraph", "heading"}:
        if not isinstance(block.get("text"), str) or len(block["text"]) > 40000:
            raise CapabilityError(422, "INVALID_REPORT_BLOCK", "正文块需要有效文字")
        if block["type"] == "heading" and block.get("level", 1) not in {1, 2, 3}:
            raise CapabilityError(422, "INVALID_REPORT_BLOCK", "章节标题层级只能为 1、2 或 3")
    elif block.get("type") == "table":
        columns, rows = block.get("columns"), block.get("rows")
        if (not isinstance(columns, list) or not 1 <= len(columns) <= 10 or
                any(not isinstance(column, str) for column in columns) or not isinstance(rows, list) or len(rows) > 5200 or
                any(not isinstance(row, list) or len(row) != len(columns) or
                    any(not isinstance(cell, (str, int, float)) for cell in row) for row in rows)):
            raise CapabilityError(422, "INVALID_REPORT_BLOCK", "表格列、行或单元格格式无效")
    else:
        raise CapabilityError(422, "INVALID_REPORT_BLOCK", "新增正文块仅支持标题、段落或表格；图表请使用插入图表操作")
    return block


def revise_report_content(content, operations=None, *, namespace="revision", charts=None,
                          instruction=None, block_id=None, generate_callable=None, default_layout=None):
    """Apply atomic edits to detached content, using explicit frozen chart assets.

    Natural-language editing requires a block_id and generate_callable(messages)
    returning a message with content. Chart snapshots can include an optional
    evidence_snapshot list, which is merged into the report's frozen evidence.
    """
    from .report_document import content_for_targets
    targets = [value for operation in operations or [] for key, value in operation.items() if key in {"block_id", "after_id", "before_id"} and value]
    content = content_for_targets(content, targets + ([block_id] if block_id else []))
    result = deepcopy(content)
    if instruction is not None:
        block = next((item for item in result["blocks"] if item["id"] == block_id), None)
        if block is None:
            raise CapabilityError(404, "BLOCK_NOT_FOUND", "指定正文块不存在")
        if block["type"] not in {"paragraph", "heading"}:
            raise CapabilityError(422, "BLOCK_TYPE_UNSUPPORTED", "文字修改仅支持段落或标题")
        if generate_callable is None:
            raise CapabilityError(503, "MODEL_NOT_CONFIGURED", "自然语言修改需要显式提供生成能力")
        response = generate_callable([
            {"role": "system", "content": read_prompt('report-rewrite')},
            {"role": "user", "content": json.dumps({"instruction": instruction,
                "block": block, "source": result.get("source", {})}, ensure_ascii=False)},
        ])
        result = replace_block(result, block_id, _response_text(response))
    blocks = result["blocks"]

    def locate(block_id):
        block = next((item for item in blocks if item["id"] == block_id), None)
        if block is None:
            raise CapabilityError(404, "BLOCK_NOT_FOUND", "指定正文块不存在", {"block_id": block_id})
        return block

    def insert(block, after_id):
        if any(item["id"] == block["id"] for item in blocks):
            raise CapabilityError(422, "DUPLICATE_REPORT_BLOCK", "正文块标识重复")
        index = blocks.index(locate(after_id)) + 1 if after_id is not None else 0
        blocks.insert(index, block)

    def frozen_chart(operation):
        chart = next((item for item in (charts or []) if str(item["id"]) == str(operation.get("chart_id"))
                      and (not operation.get("chart_version_id") or
                           str(item["version_id"]) == str(operation["chart_version_id"]))), None)
        if chart is None:
            raise CapabilityError(404, "CHART_NOT_FOUND", "未提供指定图表的冻结快照")
        snapshot = deepcopy(chart)
        existing = {item["id"] for item in result.get("evidence_snapshot", [])}
        for evidence in snapshot.pop("evidence_snapshot", []):
            if evidence["id"] not in existing:
                result.setdefault("evidence_snapshot", []).append(deepcopy(evidence))
                existing.add(evidence["id"])
        return snapshot

    for index, operation in enumerate(operations or []):
        op = operation["op"]
        block_id = operation.get("block_id")
        new_id = str(uuid5(NAMESPACE_URL, f"patentcompass:revision:{namespace}:{index}"))
        if op == "set_title":
            text = operation.get("text")
            if not isinstance(text, str) or not text.strip() or len(text) > 300:
                raise CapabilityError(422, "INVALID_REPORT_TITLE", "报告标题需要 1 到 300 个字符")
            result["title"] = text.strip()
        elif op == "replace_text":
            block = locate(block_id)
            if block["type"] not in {"heading", "paragraph"} or not isinstance(operation.get("text"), str):
                raise CapabilityError(422, "BLOCK_TYPE_UNSUPPORTED", "文字修改仅支持标题和段落")
            block["text"] = operation["text"]
        elif op == "insert_block":
            insert(_new_block(operation.get("block"), new_id), operation.get("after_id"))
        elif op == "remove_block":
            blocks.remove(locate(block_id))
        elif op == "move_block":
            block = locate(block_id)
            if operation.get("after_id") == block_id:
                raise CapabilityError(422, "INVALID_BLOCK_POSITION", "正文块不能移动到自身之后")
            if operation.get("after_id") is not None:
                locate(operation["after_id"])
            blocks.remove(block)
            insert(block, operation.get("after_id"))
        elif op == "append_roadmap":
            if any(block.get("section") == "roadmap" for block in blocks):
                raise CapabilityError(409, "ROADMAP_ALREADY_PRESENT", "当前报告已包含布局与路线图章节")
            blocks.extend(_roadmap_blocks(result, namespace))
        elif op in {"insert_chart", "update_chart"}:
            chart = frozen_chart(operation)
            if op == "insert_chart":
                block = {"id": new_id, "type": "chart", "layout": {"width_percent": 100, "alignment": "center"}}
            else:
                block = locate(block_id)
                if block["type"] != "chart":
                    raise CapabilityError(422, "BLOCK_TYPE_UNSUPPORTED", "此操作需要指定图表块")
            block.update({"chart": chart, "chart_id": chart["id"], "chart_version_id": chart["version_id"],
                          "caption": operation.get("text") or chart["data"].get("title", chart["kind"])})
            if operation.get("layout"):
                block["layout"] = {**block.get("layout", {}), **_validated_layout(operation["layout"], chart=True)}
            if op == "insert_chart":
                insert(block, operation.get("after_id"))
        elif op == "set_chart_layout":
            block = locate(block_id)
            if block["type"] != "chart":
                raise CapabilityError(422, "BLOCK_TYPE_UNSUPPORTED", "此操作需要指定图表块")
            block["layout"] = {**block.get("layout", {}), **_validated_layout(operation.get("layout"), chart=True)}
        elif op == "set_layout":
            layout = {**deepcopy(DEFAULT_REPORT_LAYOUT if default_layout is None else default_layout),
                      **result.get("layout", {})}
            change = _validated_layout(operation.get("layout"))
            if "margins_inches" in change:
                change["margins_inches"] = {**layout["margins_inches"], **change["margins_inches"]}
            layout.update(change)
            if layout["page_width_inches"] - layout["margins_inches"]["left"] - layout["margins_inches"]["right"] < 2:
                raise CapabilityError(422, "INVALID_REPORT_LAYOUT", "页面正文区域过窄")
            result["layout"] = layout
        else:
            raise CapabilityError(422, "INVALID_REPORT_OPERATION", "不支持的报告操作")
    if not blocks:
        raise CapabilityError(422, "EMPTY_REPORT", "报告至少需要保留一个正文块")
    if content.get("schema_version") == 2:
        from .report_document import sync_projection
        result = sync_projection(content, result, namespace)
    return result
