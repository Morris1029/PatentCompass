"""Single-turn research using the platform's scoped analysis, strategy and draft tools."""

import re

from sqlalchemy import select

from app import exploration, navigation_writer as writer
from app.config import get_settings
from app.conversation_study import load_skill, project_task, task_context, tool
from app.db import session_scope
from app.errors import AppError
from app.models import Message, Project, ScopeVersion, PatentApplication
from app.strategy_service import strategy_quotes


def pin_scope(ctx, route):
    from app.main import update_scope
    from app.orchestration import ready_dataset_choices, wait_for_input

    pending = None
    with session_scope() as session:
        run = ctx.guard(session)
        scope = session.get(ScopeVersion, ctx.scope_version_id)
        if ctx.payload.get("research_id") or scope.content.get("fixed_selection") or (scope.confirmed and any(scope.content.get(k) for k in ("ipc", "q", "applicant"))):
            return
        question = session.get(Message, run.payload["message_id"]).content
        project = session.get(Project, ctx.project_id)
        if not project.dataset_version_id and not exploration.default_dataset_version(session, project.owner_id):
            choices = ready_dataset_choices(session, project)
            pending = {"versions": choices, "expected_project_revision": project.revision}
    if pending:
        wait_for_input(ctx, "dataset_selection", "请选择本次研究的数据版本", **pending)
    ipc = re.search(r"(?<![A-Z0-9])[A-H]\d{2}[A-Z]\s*\d{1,4}/\d*", question.upper())
    query = route.get("query", {})
    if not ipc:
        def terms(value):
            product = value["product"].strip()
            if len(product) < 2 or product not in question:
                raise ValueError("product 必须逐字摘自研究需求中的产品名")
            words = list(dict.fromkeys([product] + [w.strip() for w in value["translations"]
                                                  if isinstance(w, str) and 2 <= len(w.strip()) <= 60]))[:10]
            return words
        words = ctx.step("study_terms", lambda: writer.checked_json(ctx, "retrieval",
            '仅提取研究对象本身。product 是用户原句中最短完整产品名称，不含家用等限定词，不能用待比较的部件、技术路线或场景代替。translations 只列该产品本身的中英日韩译名和同义词，用于标题和摘要匹配。返回 {"product":"产品名","translations":["译名"]}。',
            {"question": question}, terms))
    with session_scope() as session:
        project = session.scalar(select(Project).where(Project.id == ctx.project_id).with_for_update())
        run = ctx.guard(session)
        if project.scope_version_id != run.scope_version_id or run.dataset_version_ids != (
                [project.dataset_version_id] if project.dataset_version_id else []):
            raise AppError(409, "AGENT_CONTEXT_CHANGED", "数据或范围已变化，请核对后重试")
        if not project.dataset_version_id:
            default = exploration.default_dataset_version(session, project.owner_id)
            if not default:
                raise AppError(409, "DATASET_REQUIRED", "请选择本次研究的数据版本")
            project.dataset_version_id = default
            run.dataset_version_ids = [default]
            session.flush()
        version = project.dataset_version_id
        options = {k: query[k] for k in ("start", "end") if query.get(k)}
        if ipc:
            options.update(ipc=ipc.group().replace(" ", ""), ipc_exact=False)
        else:
            from sqlalchemy import or_
            from app.data_service import _filtered_statement
            p = PatentApplication
            filters = {**session.get(ScopeVersion, run.scope_version_id).content, **options}
            ids = session.scalars(_filtered_statement([version], filters).with_only_columns(p.id).where(or_(*(
                column.icontains(word, autoescape=True) for word in words for column in (p.title, p.abstract))))).all()
            if not ids:
                raise AppError(422, "NO_MATCHES", "未找到匹配申请，请补充技术别名或 IPC")
            options = {"ids": ids, "label": "标题或摘要含 " + " / ".join(words)[:270]}
        selection = exploration.create_selection(session, project, None, exploration.Selection(
            version=version, scope=run.scope_version_id, **options))
        if not selection["count"]:
            raise AppError(422, "NO_MATCHES", "没有匹配的专利申请，请核对研究范围")
        changes = {"goal": route["goal"], "industry": route.get("industry") or project.name}
        scope = update_scope(session, project, run.scope_version_id, changes, True, selection={**selection, "version": version})
        run.scope_version_id = ctx.scope_version_id = scope.id
        ctx.dataset_version_ids = [version]
        run.payload = {**run.payload, "plan_confirmed": True}
        ctx.payload = dict(run.payload)
    ctx.emit("study.selection", selection)


def analyze(ctx, state):
    if not state["artifacts"].get("analysis_id"):
        if ctx.payload["semantic_mode"] == "full":
            load_skill(ctx, state, "patent-semantic-analysis")
            request = task_context(ctx)
            request.pop("expected_current_version_id")
            result = tool(ctx, state, "start_semantic_analysis", key="classify", request=request)
            if result["status"] != "succeeded":
                error = result.get("error") or {}
                raise AppError(409, error.get("code", "TASK_INCOMPLETE"), error.get("message", "分类未完成"))
        else:
            project_task(ctx, state, "analyze")
    if state["progress"].get("strategy_analysis_id"):
        return
    load_skill(ctx, state, "patent-research-strategy")
    directions = ctx.step("study_strategy", lambda: propose(ctx, state))
    request = task_context(ctx)
    request.pop("expected_current_version_id")
    tool(ctx, state, "save_research_strategy", key="strategy", request={**request,
         "analysis_id": ctx.payload["analysis_id"], "agent_model": get_settings().llm_model, "directions": directions})


def resolve_quotes(records, choices):
    refs = []
    for code, indices in choices.items():
        if code not in records:
            raise ValueError(f"没有申请 {code}，请从 records 原样选取申请号")
        row = records[code]
        if isinstance(indices, str):
            indices = re.split(r"[,，、\s]+", indices.strip())
        if not isinstance(indices, list) or not indices or not all(isinstance(i, str) and i in row["quotes"] for i in indices):
            raise ValueError(f"{code} 只允许 {list(row['quotes'])} 中的原句，请核对编号")
        for index in list(dict.fromkeys(indices))[:2]:
            refs.append({"application_id": row["id"], "quote": row["quotes"][index]})
    return refs


def propose(ctx, state):
    from app.agent_contracts import StrategyDirection
    from app.models import AnalysisResult
    from app.strategy_service import build_directions
    with session_scope() as session:
        ctx.guard(session)
        question = session.get(Message, ctx.payload["message_id"]).content
        analysis = session.get(AnalysisResult, ctx.payload["analysis_id"])
        rows = session.scalars(select(PatentApplication).where(PatentApplication.id.in_(analysis.patent_ids))
                               .order_by(PatentApplication.application_number)).all()
        selected = {r["id"] for r in state["citations"]}
        if len(rows) > 32:
            # Keep inspected cases. Fill remaining slots by relevance across publication offices.
            from collections import defaultdict
            terms = {t.casefold() for k in ("literal", "concepts") for t in state["study_query"].get(k, []) if t}
            # Use shorter clues for ranking only, never for expanding the fixed selection.
            words = set(re.findall(r"[a-z]{3,}", " ".join(terms)))
            words.update(re.findall(r"(?=([一-龥]{2}))", question))
            def relevance(row):
                title, abstract = row.title.casefold(), (row.abstract or "").casefold()
                exact = sum(2 if t in title else int(t in abstract) for t in terms)
                return 4 * exact + sum(2 if t in title else int(t in abstract) for t in words)
            buckets = defaultdict(list)
            for row in sorted(rows, key=relevance, reverse=True):
                if row.id not in selected:
                    offices = (row.raw_record or {}).get("_geo", {}).get("offices") or ["—"]
                    buckets[offices[0]].append(row)
            pool = [(i, row) for group in buckets.values() for i, row in enumerate(group)]
            rows = [row for row in rows if row.id in selected] + [
                row for _, row in sorted(pool, key=lambda item: (item[0], -relevance(item[1])))]
        records = {row.application_number: {"id": row.id, "title": row.title,
                   "applicants": row.applicants, "quotes": {f"Q{j}": q for j, q in
                       enumerate([v for v in strategy_quotes(row).values() if v != row.title][:8], 1)}}
                   for row in rows[:32]}
        summary = analysis.summary.get("semantic") or {}
    def checked(value):
        directions = []
        for item in value["directions"]:
            support, against = list(item["evidence"]), list(item["comparisons"])
            for key in ("evidence", "comparisons"):
                item[key] = resolve_quotes(records, item[key])
            if not item["evidence"] or not item["comparisons"] or not item["evidence_gaps"] or not item["goal_fit"]:
                raise ValueError("每个方向均需支持、独立对照、目标匹配和待补证事项")
            difference = item["technical_difference"]
            if not difference.strip() or set(writer.APPLICATION_NUMBER.findall(difference)) - set(support + against):
                raise ValueError("技术差异仅描述所选支持方案和对照方案的具体机制，不另写申请号。")
            item["technical_difference"] = f"支持申请 {'、'.join(support)}，对照申请 {'、'.join(against)}。{difference}"
            directions.append(StrategyDirection.model_validate(item))
        if not directions or len(directions) > 6:
            raise ValueError("需提供 1 至 6 个可核查方向")
        try:
            with session_scope() as session:
                build_directions(session, analysis, directions, get_settings().llm_model, brief=question)
        except AppError as error:
            raise ValueError(str(error)) from error
        return [d.model_dump(mode="json") for d in directions]
    directions = writer.checked_json(ctx, "strategy",
        '面向研发团队提出两项按优先级排列的独立研究建议。每项尽量选择两件直接支持和一件不同的对照。'
        '两项建议分别回应用户要求比较的两条路线，优先选择核心机制明确的直接依据。仅关键词相同的相邻用途只能用作对照。'
        '仅根据原句对比结构与机制，缺少记载只能写摘要未说明，禁止断言不存在或仅具备某功能，明确差异、目标适配、反例与假设。每项至少两阶段，匹配样件单变量对照和可靠性复测。'
        '验收同时说明相对基线改善与退化停止条件，禁止编造数值。以下字段全部必填，evidence 和 comparisons 是以实际申请号为键、该记录内存在的Q编号为值的字典，每件仅选一条最重要的引文，必须核对片段明确描述技术机制。'
        '{"directions":[{"title":"方向","description":"建议","goal_fit":"匹配","technical_difference":"按支持与对照顺序描述结构区别，不写申请号，系统自动标注",'
        '"evidence":{"实际支持申请号":"Q编号"},"comparisons":{"实际对照申请号":"Q编号"},"evidence_gaps":["缺口"],"risks":["风险"],"conditions":["推进条件"],'
        '"phases":[{"title":"阶段","actions":["操作"],"deliverable":"交付物","acceptance":"判据"}]}]}',
        {"question": question, "coverage": summary.get("classified_count"),
         "records": {k: {a: b for a, b in r.items() if a != "id"} for k, r in records.items()}}, checked)
    numbers = {row["id"]: code for code, row in records.items()}
    abstracts = {row.application_number: row.abstract for row in rows}

    for index, direction in enumerate(directions, 1):
        cases = {key: [numbers[r["application_id"]] for r in direction[key]] for key in ("evidence", "comparisons")}
        originals = {code: abstracts[code] for codes in cases.values() for code in codes}
        direction["technical_difference"] = writer.checked_json(ctx, f"strategy-review-{index}",
            '逐件依据完整摘要概括技术机制和条件，核对正反转、增减、阻止与允许等方向。'
            '摘要没有记载只能说待核查。不得推断性能和因果。mechanisms 的键必须是全部原始申请号，'
            '每个值只写该件的具体机制，不要标记支持或对照，不写申请号。variable 写一个需对比试验的变量。'
            '只输出 {"mechanisms":{"原申请号":"不超过90字的机制"},"variable":"试验变量"}。',
            {"title": direction["title"], "abstracts": originals}, lambda value: comparison_text(cases, value))
    return [StrategyDirection.model_validate(d).model_dump(mode="json") for d in directions]


def comparison_text(cases, value):
    mechanisms = value["mechanisms"]
    if not isinstance(mechanisms, dict) or set(mechanisms) != set(cases["evidence"] + cases["comparisons"]):
        raise ValueError("请逐件返回全部原始申请号，不增删")
    parts = []
    for key, role in (("evidence", "支持"), ("comparisons", "对照")):
        for code in cases[key]:
            text = writer.text(mechanisms[code], 150)
            if writer.APPLICATION_NUMBER.search(text) or re.search("对照方案|支持方案|对照申请|支持申请", text):
                raise ValueError("机制只描述该件，不标注组别或申请号")
            parts.append(f"{role}申请 {code}（{text.rstrip('。')}）")
    return writer.text("；".join(parts) + "。待验证变量为" + writer.text(value["variable"], 120).rstrip("。") + "。", 1000)
