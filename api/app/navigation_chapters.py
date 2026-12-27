"""Bind the navigation report's chapter structure to a single analysis snapshot."""
from app.errors import AppError
from app.navigation_writer import paragraph, table
from app.study_evidence import selection_hash


def verify_chart_counts(chart, summary):
    """Validate standard count charts only. Matrices and semantic charts use different encodings."""
    kind = chart["kind"]
    if kind not in {"yearly", "ipc", "applicants"}:
        return
    data = chart["data"]
    rows = data["rows"]
    all_rows = data.get("all_rows") or rows
    members = chart.get("selections", {}).get("values", {})
    allowed = set(chart["provenance"]["application_ids"])
    counts = {str(r["label"]): r["count"] for r in all_rows}
    if kind == "yearly" and "yearly" in summary:
        years = {str(r["year"]): r["count"] for r in summary["yearly"]}
        if counts != years:
            raise AppError(409, "REPORT_CHART_MISMATCH", "年度图与冻结统计不一致，请重新分析。")
    for row in all_rows:
        ids = members.get(str(row.get("value", row["label"])))
        if ids is not None and (not set(ids) <= allowed or len(set(ids)) != row["count"]):
            raise AppError(409, "REPORT_CHART_MISMATCH", "图表分组与申请清单不一致，请重新分析。")
    option = chart.get("option") or {}
    if not option:
        return
    axis = option.get("xAxis" if kind == "yearly" else "yAxis") or {}
    series = option.get("series") or []
    labels = [str(row["label"]) for row in rows]
    values = [row["count"] for row in rows]
    if (len(series) != 1 or not isinstance(axis, dict)
            or [str(label) for label in axis.get("data", [])] != labels
            or [x.get("value") if isinstance(x, dict) else x for x in series[0].get("data", [])] != values
            or any(counts.get(label) != value for label, value in zip(labels, values))):
        raise AppError(409, "REPORT_CHART_MISMATCH", "图表坐标或数值与冻结数据行不一致，请核对图表版本。")


def verified_charts(basis):
    charts = {c["kind"]: c for c in basis["charts"]
              if c["data"].get("rows") and c.get("provenance", {}).get("application_ids")
              and selection_hash(c["provenance"]["application_ids"]) == basis["selection_sha256"]}
    for chart in charts.values():
        verify_chart_counts(chart, basis["summary"])
    return charts


def _leader_text(rows):
    shown = rows[:3]
    result = "、".join(f"「{r['label']}」{r['count']} 件" for r in shown)
    if len(rows) > 3 and rows[3]["count"] == shown[-1]["count"]:
        result += "（末位并列，仅列部分同件数项）"
    return result


def chapters(basis, brief, sections, outline):
    total = basis["summary"]["application_count"]
    charts = verified_charts(basis)
    titles = {item["id"]: item["title"] for item in outline["sections"]}
    directory, content = [], {}

    def section(key, title, nodes, level=2):
        directory.append({"id": key, "title": title, "level": level})
        content[key] = nodes

    def rows(kind):
        data = charts.get(kind, {}).get("data", {})
        return data.get("all_rows") or data.get("rows", [])

    def members(kind, row):
        return set(charts[kind]["selections"]["values"].get(row["value"], []))

    def figure(kind, caption):
        chart = charts[kind]
        return {"type": "reportChart", "attrs": {"chart_id": chart["id"], "chart_version_id": chart["version_id"],
                "caption": f"{caption}（研究集合 {total} 件，按申请计）"}}

    def ranked(kind):
        return sorted(rows(kind), key=lambda row: (-row["count"], row["label"]))

    def leaders(kind):
        return _leader_text(ranked(kind))

    def without_figures(key):
        return [node for node in sections[key] if node["type"] != "reportChart"]

    # Additional comparisons must point to the exact chart cells and verified fragments.
    patents = {r["application_id"]: r for r in basis["evidence"]
               if r.get("kind") == "patent" and r["content"].get("semantic_evidence")}
    cited = {node["attrs"]["source_id"] for group in sections.values() for block in group
             for node in block.get("content", []) if node["type"] == "citation"}
    used = {r["application_id"] for r in basis["evidence"] if r["id"] in cited and r.get("application_id")}
    index = list(sections["sources"])

    def example(ids, topic):
        choices = []
        for key in (ids - used) & patents.keys():
            record = patents[key]["content"]
            for item in record["semantic_evidence"]:
                if (item["theme_id"] == topic and item["field"] == "abstract"
                        and item["quote"] in (record.get("abstract") or "") and item["confidence"] >= .85):
                    choices.append((-item["confidence"], record["application_number"], key, item["label"], item["quote"]))
        return min(choices) if choices else None

    def cite(case):
        _, number, key, _, quote = case
        used.add(key)
        patent = patents[key]
        source = patent["content"]
        index.append(paragraph(f"{number} · {source['source_sheet']} 第 {source['source_row']} 行 · 摘要",
                               sources=[patent["id"]], bold=True))
        index.append(paragraph(quote))
        return patent["id"]

    scope = basis.get("scope") or {}
    objective = str(scope.get("goal") or "").strip() or brief.strip().removesuffix("本次不使用缓存。").rstrip()
    section("overview", "研究概况", [paragraph("研究需求　" + objective),
        paragraph("先按申请日、署名和技术分支定位样本中的差异，再以标题和摘要核对方案的作用对象、动作和条件。"
                  "比较时区分直接依据、相邻方案和反例，最后提出可改变判断的验证条件。")], 1)
    methods = list(sections["methods"])
    coverage = "。".join(str(scope[k]).strip().rstrip("。") for k in ("source_region", "coverage") if scope.get(k))
    if coverage:
        methods.insert(1, paragraph("来源与覆盖说明　" + coverage + "。"))
    semantic = basis["summary"].get("semantic")
    if semantic:
        methods.insert(1, paragraph(f"语义分类共处理 {semantic['total_count']} 件，其中 {semantic['classified_count']} 件已归类，"
            f"{semantic['review_count']} 件需复核。各维度仅统计有原文依据的标签。"))
        if hybrid := semantic.get("hybrid"):
            methods.insert(2, paragraph(f"对 {hybrid['indexed']} 件申请比对题名和摘要向量，结合 IPC 划分出 {hybrid['clusters']} 个相似组，"
                f"涵盖 {hybrid['clustered']} 件申请。按本件原文复核技术归属，邻近申请仅用于提出候选主题。"))
    section("methods", "信息采集、检索策略与数据处理", methods)
    section("decision", titles["decision"], sections["decision"])

    trend = without_figures("trend")
    years = sorted(int(r["year"]) for r in basis["summary"].get("yearly", []) if r.get("year"))
    sparse = bool(years) and (len(years) == 1 or years[-1] - years[0] + 1 != len(years))
    if "yearly" in charts and len(rows("yearly")) > 1:
        series = (charts["yearly"].get("option") or {}).get("series") or []
        # Older snapshots can contain a line connecting years without observations.
        if not (sparse and series and series[0].get("type") == "line"):
            trend.insert(1, figure("yearly", "有记录的申请年分布" if sparse else "各申请年收录量"))
    section("trend", "申请年份与样本边界" if sparse else "现状与发展趋势", trend, 1)
    if "annual_theme" in charts:
        periods = {}
        for r in rows("annual_theme"):
            periods.setdefault(r["theme_id"], []).append(r)
        span = sorted(periods.values(), key=lambda group: (-len(group), -sum(x["count"] for x in group)))[:4]
        matrix = []
        for group in span:
            peak = max(group, key=lambda x: x["count"])
            years = sorted(x["year"] for x in group)
            matrix.append([peak["label"].split(" / ", 1)[-1], f"{years[0]}—{years[-1]}", len(years),
                           f"{peak['year']} 年（{peak['count']} 件）"])
        once = sum(len(group) == 1 for group in periods.values())
        section("evolution", "技术方法的跨年分布", [
            paragraph(f"按有记录的年份数比较，{len(periods)} 个方法主题中有 {once} 个只在一个申请年出现。"
                      "表中按出现年份数列出主要分支，峰值并列时仅列其中一年。跨度不等于连续活跃年数。"),
            table(["技术方法", "首末申请年", "出现年数", "样本内峰值"], matrix),
            figure("annual_theme", "年度与技术方法交叉分布"),
        ])
        for group in span[:3]:
            first, last = min(group, key=lambda r: r["year"]), max(group, key=lambda r: r["year"])
            if first["year"] == last["year"]:
                continue
            early = example(members("annual_theme", first), first["theme_id"])
            late = example(members("annual_theme", last), last["theme_id"])
            if early and late and early[3] != late[3]:
                name = first["label"].split(" / ", 1)[-1]
                content["evolution"].append(paragraph(
                    f"在「{name}」分支，{first['year']} 年的方案采用「{early[3]}」，"
                    f"{last['year']} 年的方案采用「{late[3]}」。", sources=[cite(early), cite(late)]))

    navigation = [paragraph("IPC 反映分类位置，同件申请可以命中多个分类，分类件数之和可能大于样本总量。"
                            + ("语义标签反映标题或摘要中可定位的部件、方法和用途。" if semantic else ""))]
    if "ipc" in charts:
        groups = rows("ipc")
        if len(groups) <= 15 and len({r["count"] for r in groups}) == 1:
            navigation.append(paragraph(f"共收录 {len(groups)} 个 IPC 分类号，每个涉及 {groups[0]['count']} 件申请。"
                                        "仅凭频次无法判断技术重点。"))
            navigation.append(table(["IPC 分类号", "申请数（件）"],
                                    [[r["label"], r["count"]] for r in ranked("ipc")]))
        else:
            navigation.extend([paragraph("样本中件数靠前的分类号包括" + leaders("ipc") + "。可将这些分类号与方法特征组合补检，"
                                         "检查仅用产品名称是否遗漏了以部件命名的申请。"), figure("ipc", "主要 IPC 分类号分布")])
    if "ipc" not in charts and not semantic:
        navigation.append(paragraph("当前快照缺少可核查的分类分布，以下仅比较选读的题名与摘要，不能据此判断技术密度。"))
    section("technology", "技术分支与专利导航分析", navigation, 1)
    branches = []
    if "theme_profile" in charts:
        branches.append(figure("theme_profile", "要素、方法与场景按申请量各取前五项"))
    else:
        for kind, label in (("elements", "基础要素"), ("methods", "技术方法"), ("scenarios", "应用场景")):
            if kind in charts:
                branches.append(figure(kind, label + "分布"))
    if "method_scene" in charts:
        branches.append(figure("method_scene", "技术方法与场景共现前 12 组，线宽表示件数"))
    if "methods" in charts and "scenarios" in charts:
        pairs = []
        for method in ranked("methods")[:5]:
            ids = members("methods", method)
            hits, scene = max(((len(ids & members("scenarios", r)), r["label"]) for r in rows("scenarios")))
            if hits:
                pairs.append([method["label"], len(ids), scene, hits])
        if pairs and pairs[0][1]:
            branches.extend([paragraph("按申请号交叉匹配方法和场景。每个主要方法只列一个共现最多的场景，不把共现解释为技术因果。"),
                             table(["技术方法", "方法总件数", "关联场景", "共同命中件数"], pairs),
                             paragraph(f"「{pairs[0][0]}」共 {pairs[0][1]} 件，其中 {pairs[0][3]} 件与「{pairs[0][2]}」共现，"
                                       f"占该方法的 {pairs[0][3]/pairs[0][1]:.1%}。")])
        seen = set()
        for r in charts.get("method_scene", {}).get("data", {}).get("rows", []):
            if r["method"] in seen or len(seen) >= 4:
                continue
            case = example(members("method_scene", r), r["method"])
            if case:
                seen.add(r["method"])
                branches.append(paragraph(f"{r['label']}（{r['count']} 件）。代表方案采用「{case[3]}」。",
                                          sources=[cite(case)]))
    if branches:
        section("branches", "要素、方法与应用场景", branches)
    for key in ("comparison", "challenge"):
        section(key, titles[key], sections[key])

    landscape = without_figures("landscape")
    if "applicants" in charts:
        top = ranked("applicants")[:5]
        covered = len(set().union(*(members("applicants", r) for r in top)))
        landscape[:0] = [paragraph(f"按署名件数排序，前 {len(top)} 个署名去重后覆盖 {covered} 件申请，占本集合的 {covered / total:.1%}。"
                                    "同一申请的多方署名只在该覆盖率中合并一次。并列时按名称选取，不能据此认定市场地位。"),
                         *([figure("applicants", "主要申请人署名分布")]
                           if len({row["count"] for row in top}) > 1 else []),
                         table(["申请人全称", "署名件数", "占样本比例"],
                               [[r["label"], r["count"], f"{r['count'] / total:.1%}"] for r in top])]
    if "country" not in charts:
        landscape.append(paragraph("缺少同一研究范围内可核对的地域分布图，暂不比较地域布局。"
                                   "公开机构与申请人所在地均不能单独证明权利保护范围。"))
    section("landscape", "竞争主体与地域布局" if "country" in charts else "申请人署名与可比性", landscape, 1)
    if "subject_matrix" in charts:
        cells = charts["subject_matrix"]["data"]["rows"]
        peak = max(cells, key=lambda x: x["count"])
        section("matrix", "重点申请人的方法布局", [
            paragraph(f"图中「{peak['label']}」交叉项为 {peak['count']} 件，达到所示单元格中的最高值。"
                      + ("所有非空格均为单件，暂不足以区分持续投入和个别申请。" if peak["count"] == 1 else
                         "可先核对同一主体在该方法下的申请是否来自同一专利族，再比较其他主体的实现路径。")),
            figure("subject_matrix", "主要申请人与技术方法交叉分布")])
        named = set()
        for cell in sorted(cells, key=lambda x: (-x["count"], x["label"])):
            if cell["applicant"] in named or len(named) >= 4:
                continue
            case = example(members("subject_matrix", cell), cell["theme_id"])
            if case:
                named.add(cell["applicant"])
                content["matrix"].append(paragraph(
                    f"「{cell['applicant']}」在「{cell['label'].rsplit(' / ', 1)[-1]}」有 {cell['count']} 件申请。"
                    f"其中一项采用「{case[3]}」。", sources=[cite(case)]))
    if "country" in charts:
        section("region", "申请人来源与公开范围", [paragraph("申请人主要来自" + leaders("country") +
            "。一件跨地区共同申请可在多地计入。选定跟踪地域时，需另查目标市场的同族公开及有效权利要求。"),
            figure("country", "申请人来源分布，不代表保护地域")])

    # Tables have no layout ID. Preserve the whole sequence after the first plan node.
    nodes = sections["action"]
    split = next((i for i, node in enumerate(nodes)
                  if node.get("attrs", {}).get("id", "").startswith("layout-")), len(nodes))
    action, plans = nodes[:split], nodes[split:]
    section("action", "路径导航与实施建议", action, 1)
    if plans:
        section("paths", "候选路径、阶段任务与验收判据", plans)
    if len(index) > len(sections["sources"]):
        if index[0]["content"][0].get("text", "").startswith("下列引文"):
            index[0] = paragraph("按申请号与原始数据行列出引文，序号对应文末参考专利。")
    section("sources", "附录　专利原文核查索引", index, 1)
    return directory, content
