"""Run a local navigation study through existing analysis, draft, revision and export tools."""

import re
from time import monotonic_ns, sleep

from sqlalchemy import select

from app import agent_runtime as runtime, navigation_writer as writer
from app.agent_service import _save_step, _steps
from app.conversation_study import load_skill, project_task, study_facts, task_context, tool
from app.conversation_versions import history_before
from app.db import session_scope
from app.errors import AppError
from app.models import Message, Report, ReportVersion, ResearchRun
from app.scope_proposals import ensure_scope


def _version(ctx, version_id=None):
    with session_scope() as session:
        ctx.guard(session)
        message = session.get(Message, ctx.payload["message_id"])
        version_id = version_id or (message.reference or {}).get("report_version_id") or ctx.payload.get("reference_version_id")
        if not version_id:
            from app.orchestration import _research_context
            research, current = _research_context(session, ctx)
            report = session.scalar(select(Report).where(Report.project_id == ctx.project_id))
            version_id = current["current_revision_id"] if research else (report.current_version_id if report else None)
        row = session.get(ReportVersion, version_id) if version_id else None
        if not row or session.get(Report, row.report_id).project_id != ctx.project_id or (
                ctx.payload.get("research_id") and ctx.payload["research_id"] != row.research_id):
            raise AppError(409, "REPORT_VERSION_NOT_FOUND", "当前研究没有可用的报告版本，请选择要查看的报告")
        session.expunge(row)
        return row


def _receipt(ctx, state, text):
    runtime._check_ready(ctx, state)
    state["answer_response"] = {"content": text}
    return runtime._respond(ctx, state)


def _source(ctx, state):
    with session_scope() as session:
        ctx.guard(session)
        message = session.get(Message, ctx.payload["message_id"])
        prior = session.scalars(history_before(message).where(Message.role == "user")
                                .order_by(Message.created_at.desc()).limit(5)).all()
        questions = [row.content[:1200] for row in reversed(prior)]
    facts = {k: v for k, v in state["findings"].items() if k not in {"scope_version_id", "dataset_version_ids"}}
    return {"user_brief": message.content, "prior_questions": questions, "facts": facts,
            "records": {r["application_number"]: {k: r[k] for k in ("title", "abstract", "applicants", "application_date")}
                        for r in state["citations"]}}


def _progress(ctx, state, phase, count, title):
    value = {"phase": phase, "completed_count": count, "total_count": 6, "title": title}
    state["progress"]["writing"] = value
    runtime._save(ctx, state)
    ctx.emit("report.progress", {**value, "monotonic_us": monotonic_ns() // 1000})


def _draft_step(ctx, draft_id, key, callback):
    """Keep authored text on the draft child so a retry resumes at the first unfinished section."""
    with session_scope() as session:
        ctx.guard(session)
        draft = session.get(ResearchRun, draft_id)
        if draft.project_id != ctx.project_id or draft.payload.get("parent_run_id") != ctx.run_id:
            raise AppError(409, "REPORT_TARGET_CHANGED", "报告草稿已不属于本轮任务")
        saved = _steps(session, draft, key).get(key)
        if saved is not None:
            return saved
    result = callback()
    with session_scope() as session:
        ctx.guard(session)
        draft = session.get(ResearchRun, draft_id, with_for_update=True)
        if draft.status != "waiting_input" or draft.cancellation_requested:
            raise AppError(409, "REPORT_DRAFT_CLOSED", "报告草稿已经关闭")
        _save_step(session, draft, key, result)
    return result


def _small_sample_records(records, basis):
    """Include a complete, bounded reading set when ranking misses other languages."""
    total = basis["summary"]["application_count"]
    if not len(records) < total <= 12:
        return records
    frozen = {}
    for item in basis["evidence"]:
        row = item["content"]
        if item["kind"] == "patent" and row.get("application_number") and row.get("abstract"):
            frozen[row["application_number"]] = {k: row.get(k) for k in (
                "title", "abstract", "applicants", "application_date")}
    if len(frozen) != total or not records.keys() <= frozen.keys():
        return records
    # Bound extra prompt size by bytes as well as number of documents. Keep
    # legacy tiny sets intact and never silently truncate an individual quote.
    missing = sorted(frozen.keys() - records.keys())
    if total > 3 and sum(len(str(value).encode("utf-8")) for n in missing
                         for value in frozen[n].values()) > 12000:
        return records
    return {**records, **{n: frozen[n] for n in missing}}


def _verify_frozen_basis(facts, basis):
    """Cross-check independently prepared counts before spending any writing tokens."""
    from app.navigation_chapters import verified_charts
    summary = basis["summary"]
    if (facts["total"] != summary["application_count"] or not basis.get("selection_sha256")
            or facts.get("selection_sha256") != basis["selection_sha256"]):
        raise AppError(409, "ANALYSIS_SNAPSHOT_MISMATCH", "精读与分析的申请集合不一致，请按当前研究范围重新分析后生成报告")
    verified_charts(basis)
    if "yearly" in summary:
        years = {str(row["year"]): row["count"] for row in summary["yearly"]}
        if years != {str(k): v for k, v in facts["yearly"].items()}:
            raise AppError(409, "ANALYSIS_SNAPSHOT_MISMATCH", "年度统计与分析快照不一致，请重新分析后生成报告")


def _check_citations(sections, basis):
    """A saved or resumed paragraph must still have its exact title or abstract in the draft."""
    originals = {e["content"]["application_number"]: e["content"] for e in basis["evidence"]
                 if e["kind"] == "patent" and e.get("application_id") and e["content"].get("application_number")}
    for kind, paragraphs in sections.items():
        for position, item in enumerate(paragraphs, 1):
            for ref in item.get("evidence", []):
                row = originals.get(ref["number"], {})
                field = ref.get("field")
                quote = " ".join((ref.get("quote") or "").split())
                if (field not in {"title", "abstract"} or not quote
                        or quote not in " ".join((row.get(field) or "").split())):
                    raise AppError(409, "REPORT_EVIDENCE_MISMATCH",
                                   f"第 {position} 段引文与冻结原文不一致，请核对分析版本后重新生成。",
                                   {"section": kind, "paragraph": position})


def _report_title(title, method):
    if topic := method.get("broadened_to"):
        return f"{topic[:60]}专利导航报告（已扩大研究范围）"
    if "专利导航" not in title:
        return re.sub(r"(?:导航|分析|研究)?报告$|导航$", "", title) + "专利导航报告"
    return title


def _author(ctx, state, draft_id, basis, saved_outline=None):
    source = _source(ctx, state)
    _verify_frozen_basis(source["facts"], basis)
    source["research_goal"] = str((basis.get("scope") or {}).get("goal") or "")[:500]
    source["records"] = _small_sample_records(source["records"], basis)
    method = basis.get("scope", {}).get("fixed_selection", {}).get("method", {})
    if method.get("broadened_to"):
        source["user_brief"] += (f"\n确认后的总体是「{method['broadened_to']}」。原主题「{method['original_topic']}」"
                                 "只作专题讨论。没有直接证据时明确说明，不能把总体数量、趋势当作专题结果。")
    if branches := method.get("branch_counts"):
        from app.scope_retrieval import TERMS
        source["route_cases"] = [
            [number for number, row in source["records"].items()
             if any(term.casefold() in (row["title"] + " " + (row.get("abstract") or "")).casefold()
                    for term in [name, *TERMS.get(name, [])])]
            for name in branches]
        source["user_brief"] += ("\n按两条路线分别核对原文。标题或摘要的词面命中为"
                                 + "、".join(f"{k} {v} 件" for k, v in branches.items())
                                 + "。仅将明确支撑该路线的个案用于比较，证据不足时要指出缺口，不得强行判优。")
    plans = (basis.get("views", {}).get("roadmap", {}).get("data") or {}).get("items", [])
    if state["route"].get("complete_study"):
        # Read the saved supporting and opposing records even when retrieval terms were in another language.
        ids = [r["application_id"] for plan in plans for r in
               plan.get("evidence", []) + plan.get("counterexample_search", {}).get("results", [])]
        cases = {r["application_id"]: r["content"] for r in basis["evidence"] if r["kind"] == "patent"}
        selected = {cases[k]["application_number"]: cases[k] for k in ids if k in cases}
        source["records"] = {**selected, **source["records"]}
        planned_cases = [[cases[r["application_id"]]["application_number"]
                                  for r in plan.get("evidence", []) if r["application_id"] in cases]
                                 for plan in plans[:2] if plan.get("basis") != "mock"]
        source.setdefault("route_cases", planned_cases)
    source["saved_directions"] = [{k: plan[k] for k in ("title", "goal_fit", "technical_difference", "evidence_gaps")
                                   if plan.get(k)} for plan in plans if plan.get("basis") != "mock"]
    _progress(ctx, state, "outline", 0, "提炼决策问题与检索口径")
    outline = _draft_step(ctx, draft_id, "writer_outline", lambda: writer.outline(ctx, source))
    with session_scope() as session:
        saved = _steps(session, session.get(ResearchRun, draft_id), "writer_")
    sections, prior = {}, {}
    for index, section in enumerate(outline["sections"]):
        name = section["id"]
        _progress(ctx, state, "writing", index, section["title"])
        body = _draft_step(ctx, draft_id, "writer_section_" + name,
            lambda: writer.write_section(ctx, source, outline, section, prior))
        # Older, unfinished drafts can contain several immutable correction passes.
        fixes = [k for k in saved if k.startswith("writer_fix_") and k.endswith("_" + name)]
        if fixes:
            corrected = saved[max(fixes, key=lambda k: int(k.split("_")[2]))]
            if isinstance(corrected, dict):
                section["title"] = corrected["title"]
                corrected = corrected["paragraphs"]
            body = writer.remove_rejected_sentences(corrected, source["facts"], source["records"])
        if name == "trend":
            section["title"] = "申请量变化与趋势边界"
            body = writer.annual_section(source["facts"])
        elif name == "landscape":
            section["title"] = "申请人比较与技术个案"
        sections[name] = body
        if name in {"decision", "comparison", "challenge"}:
            prior[name] = body[0 if name == "decision" else -1]["text"]
    _check_citations(sections, basis)
    _progress(ctx, state, "review", len(sections), "逐段复核技术事实、反例与行动建议")
    review_key = next((key for key, value in saved.items()
                       if key.startswith("writer_review_") and "changes" in value), None)
    if not review_key:
        review_key = "writer_review_" + str(sum(k.startswith("writer_review_") for k in saved))
    review = _draft_step(ctx, draft_id, review_key, lambda: writer.review(ctx, source, outline, sections))
    sections = writer.apply_review(sections, review["changes"], source["facts"], source["records"])
    _check_citations(sections, basis)
    body = writer.compose(state["findings"], outline, basis, sections, source["records"])
    # Resume existing drafts with the original section IDs and order.
    if not saved_outline or saved_outline["sections"][0]["id"] == "overview":
        from app.navigation_chapters import chapters
        directory, body = chapters(basis, source["user_brief"], body, outline)
        return _report_title(outline["title"], method), directory, body
    directory = list(outline["sections"])
    directory.insert(1, {"id": "methods", "title": "样本范围与复核口径"})
    directory.append({"id": "sources", "title": "申请号与原文定位"})
    return outline["title"], directory, body


def _publish(ctx, state):
    draft_id = state.get("draft_id")
    if not draft_id:
        request = {**task_context(ctx), "analysis_id": ctx.payload["analysis_id"],
                   "evidence_application_ids": [record["id"] for record in state["citations"]]}
        with session_scope() as session:
            ctx.guard(session)
            report = session.scalar(select(Report).where(Report.project_id == ctx.project_id))
            request["expected_adopted_version_id"] = report.current_version_id
        draft = tool(ctx, state, "start_report_draft", key="draft", request=request)
        draft_id = state["draft_id"] = draft["run_id"]
        runtime._save(ctx, state)
    from app.report_draft_service import _read_step, progress
    with session_scope() as session:
        ctx.guard(session)
        run = session.get(ResearchRun, draft_id)
        if run.project_id != ctx.project_id or draft_id not in state["children"]:
            raise AppError(404, "RUN_NOT_FOUND", "报告草稿不属于本轮任务")
        status = run.status
        receipt = progress(session, run)
        paused = (run.input_request or {}).get("publication_paused")
        needs_sections = status == "waiting_input" and (not receipt["sections"] or receipt["next_section_id"])
        if needs_sections:
            from app.chart_service import expand_report_chart
            basis = _read_step(session, run, "report_basis")
            basis["charts"] = [expand_report_chart(session, run.project_id, chart) for chart in basis["charts"]]
    if needs_sections:
        title, directory, body = _author(ctx, state, draft_id, basis, receipt if receipt["sections"] else None)
        del basis
        if not receipt["sections"]:
            tool(ctx, state, "submit_report_outline", key="outline",
                 request={"run_id": draft_id, "title": title, "sections": directory})
        for section in directory:
            key = section["id"]
            if key not in receipt["completed_sections"]:
                tool(ctx, state, "submit_report_section", key="section-" + key,
                     request={"run_id": draft_id, "section_id": key, "nodes": body[key]})
    if status == "waiting_input":
        # A paused publication already has a successful finish receipt. A new
        # manual attempt must transition the same draft back to queued once.
        key = "finish-" + ctx.run_id if paused else "finish"
        tool(ctx, state, "finish_report_draft", key=key, request={"run_id": draft_id})
    if not state["artifacts"].get("report_version_id"):
        _await_publication(ctx, state, draft_id)


def _await_publication(ctx, state, draft_id):
    from app.jobs import execute_run
    from app.models import utcnow
    # After a worker loss the parent and child leases can expire on different
    # ticks. A queued child may need the single worker slot held by its parent.
    while True:
        with session_scope() as session:
            ctx.guard(session)
            child = session.get(ResearchRun, draft_id)
            status = child.status
            pending_delay = child.dispatch_pending and child.dispatched_at and child.dispatched_at > utcnow()
            error = child.error or {}
        if status == "succeeded":
            runtime._collect_child(ctx, state, draft_id)
            if state["artifacts"].get("report_version_id"):
                return
        if status == "queued" and not pending_delay:
            execute_run(draft_id)
        elif status in {"running", "queued", "cancelling"}:
            sleep(1)
        else:
            raise AppError(409, error.get("code", "REPORT_PUBLICATION_PENDING"), error.get("message", "报告尚未完成发布"))


def generate(ctx, state):
    route = state["route"]
    complete = route.get("complete_study")
    if not state["artifacts"].get("report_version_id"):
        if not ctx.payload.get("research_decision"):
            ensure_scope(ctx, route)
            load_skill(ctx, state, "patent-navigation-report")
            load_skill(ctx, state, "patent-evidence-qa")
            tool(ctx, state, "prepare_agent_action", action="generate_report",
                 reason=route.get("goal") or "为当前决策生成可回查的导航报告", semantic_mode="full" if complete and ctx.payload.get("semantic_preference") != "off" else "off",
                 research_intent="continue" if ctx.payload.get("research_id") else "choose",
                 research_topic=route.get("goal", "")[:300])
        if "findings" not in state:
            study_facts(ctx, state)
        if complete:
            from app.autonomous_study import analyze
            analyze(ctx, state)
        elif not ctx.payload.get("analysis_id"):
            project_task(ctx, state, "analyze")
        _publish(ctx, state)
    if complete:
        return export(ctx, state)
    version = _version(ctx, state["artifacts"]["report_version_id"])
    content = version.content
    lead = "\n\n".join(b["text"] for b in content["blocks"] if b["id"] in {"figures-decision", "body-decision-1"})
    if not lead:
        lead = next(b["text"] for b in content["blocks"] if b["type"] == "paragraph")
    lead = re.sub(r"\[\d+\]", "", lead)
    return _receipt(ctx, state, f"《{content['title']}》已保存为第 {version.number} 版。\n\n{lead}\n\n"
                    "打开报告可查看图表，点击角标可回查申请原文。")


def _records(content):
    rows = {}
    for item in content.get("evidence_snapshot", []):
        row = item["content"]
        if item.get("kind") == "patent" and row.get("application_number") and item.get("application_id"):
            rows[row["application_number"]] = {**row, "id": item["application_id"]}
    return rows


def _question(ctx):
    with session_scope() as session:
        ctx.guard(session)
        message = session.get(Message, ctx.payload["message_id"])
        return message.content, message.reference or {}


def _readable(content, reference, records):
    targets = set(reference.get("block_ids") or [reference.get("block_id")]) - {None}
    blocks = {}
    section = ""
    for b in content["blocks"]:
        if b["type"] == "heading":
            section = b["text"]
        if b["type"] == "paragraph" and (not targets or b["id"] in targets):
            blocks[b["id"]] = {"section": section, "text": re.sub(r"\[\d+\]", "", b["text"]).strip()}
    relevant = {r["evidence"]["application_id"] for r in content.get("source_references", [])
                if r["kind"] == "patent" and r.get("evidence", {}).get("application_id")}
    return {"title": content["title"], "paragraphs": blocks, "facts": content.get("source", {}).get("study", {}),
            "records": {key: {field: value.get(field) for field in ("title", "abstract", "applicants", "source_row")}
                        for key, value in records.items() if value["id"] in relevant}}


def _links(content, paragraphs):
    sources = {item["source_id"]: item["evidence"]["content"].get("application_number")
               for item in content.get("source_references", []) if item["kind"] == "patent"}
    return {b["id"]: [sources[node["attrs"]["source_id"]] for node in b.get("rich_text", {}).get("content", [])
                      if node["type"] == "citation" and node["attrs"]["source_id"] in sources]
            for b in content["blocks"] if b["id"] in paragraphs}


def _count_evidence(question, facts, records):
    """Reuse the pinned arithmetic and an actual member of the requested set."""
    if re.search(r"原句|引文|为什么变化|导致|怎么改|调整|补充建议|怎么判断", question):
        return None
    names = facts.get("query", {}).get("applicants", [])
    if len(names) == 2 and re.search(r"共同申请|共同署名|联合申请", question) and re.search(r"举|案例|差额|例子", question):
        a, b = names
        for number, row in records.items():
            parties = list(dict.fromkeys(row.get("applicants", [])))
            if len(parties) > 1 and set(parties).intersection(names):
                first, second = facts["applicants"][a], facts["applicants"][b]
                return (f"{a} 为 {first} 件，{b} 为 {second} 件，两者相差 {abs(first - second)} 件。"
                        f"计算为 {max(first, second)} − {min(first, second)} = {abs(first - second)}。"
                        f"例如 {number}（原表第 {row['source_row']} 行）由 {'、'.join(parties)} 共同申请。"
                        "该申请给每个原名各计一件，样本总量中只计一件，未合并关联公司。")
    terms = list(facts.get("literal", {}))
    if len(terms) == 2 and re.search(r"重叠|重复|相加|去重|交集", question):
        for number, row in records.items():
            texts = [(row.get(key) or "").casefold() for key in ("title", "abstract")]
            if all(any(term.casefold() in t for t in texts) for term in terms):
                a, b = facts["literal"].values()
                return (f"直接相加会把同时含有 {' 和 '.join(terms)} 的申请计两次。"
                        f"按申请号去重为 {a} + {b} − {facts['intersection']} = {facts['union']} 件。"
                        f"可查 {number}（原表第 {row['source_row']} 行），在标题或摘要中能找到这两个原词。"
                        "两词同现不能证明同时实现两种功能。")
    if facts.get("yearly") and re.search(r"哪(?:一)?年.*(?:少|回落|下降)|哪(?:一)?年比上年", question):
        return f"按申请日共统计 {facts['total']} 件。" + writer.annual_section(facts)[0]["text"]
    return None


def explain(ctx, state):
    if not ctx.payload.get("plan"):
        load_skill(ctx, state, "patent-evidence-qa")
        tool(ctx, state, "prepare_agent_action", action="chat", answer_context="report", reason="回查报告固定原文和统计")
    if not ctx.payload.get("reference_version_id"):
        return _receipt(ctx, state, "当前研究没有可回查的报告版本。请指出要查的研究或引用原段。")
    version = _version(ctx, ctx.payload["reference_version_id"])
    question, reference = _question(ctx)
    records = _records(version.content)
    data = _readable(version.content, reference, records)
    data.update(question=question, version=version.number, selection=reference.get("text"))
    data["source_links"] = _links(version.content, data["paragraphs"])
    if not reference and re.search(r"第[一1](?:条建议|个建议|段|项建议)|首条建议", question):
        lead = next((key for key in data["paragraphs"] if key.startswith("body-decision-")), None)
        if lead and data["source_links"][lead]:
            data["paragraphs"] = {lead: data["paragraphs"][lead]}
            data["source_links"] = {lead: data["source_links"][lead]}
            data["records"] = {n: r for n, r in data["records"].items() if n in data["source_links"][lead]}

    def checked(value):
        prose = writer.verify_text(value["answer"], data["facts"], data["records"])
        if value.get("number"):
            number = value["number"]
            if number not in data["records"]:
                raise ValueError("请使用该版报告实际引用的申请号")
            if number not in prose:
                prose += "\n\n对应申请为 " + number + "。"
            if value.get("quote"):
                quote = writer._quote(records[number], value["quote"], sentence="原句" in question)
                if "摘要" in question and quote["field"] != "abstract":
                    raise ValueError("用户要求的是摘要原句，请从对应摘要中连续截取")
                records[number]["quote"] = quote["quote"]
                prose += "\n\n" + ("摘要" if quote["field"] == "abstract" else "标题") + "原文\n\n> " + quote["quote"]
        if "原句" in question and data["records"] and not (value.get("number") and value.get("quote")):
            raise ValueError("需返回所指申请号和原文句子")
        return prose

    computed = None if reference else _count_evidence(question, data["facts"], data["records"])
    answer = computed or writer.checked_json(ctx, "explain",
        '只解释传入的这一版报告，回答用户最新问题。返回 {"answer":"直接回答","number":"实际申请号","quote":"摘要连续原句"}。'
        '按指定段落 source_links 选择实际支撑该段的申请。只引用原文确实写明的内容。'
        '有具体案例时给 number。只有用户要求原句时才给 quote，连续摘录摘要最相关的十到二十个原词，系统补齐原句，勿在 answer 中重复。'
        '纯统计问题可只给 answer。差值以全计的原名相减。只参考本稿，不能声称切换、恢复或修改。不要输出内部标识。',
        data, checked)
    state["citations"] = [{**r, "scope_version_id": version.scope_version_id}
                          for number, r in records.items() if number in answer]
    return _receipt(ctx, state, f"根据《{version.content['title']}》第 {version.number} 版，" + answer)


def _targets(question, paragraphs):
    """Narrow an unselected request to the corresponding authored paragraph, never an annex or caption."""
    body = {key: value for key, value in paragraphs.items() if key.startswith("body-")}
    for pattern, kind, index in (
        (r"首页(?:的)?建议|第一段|首段", "decision", 0),
        (r"趋势(?:的)?(?:结论|小结)", "trend", -1),
        (r"(?:竞争|主体|申请人).*?小结", "landscape", -1),
        (r"(?:路线|路径|技术)(?:比较|对照)(?:段|小结|结论)", "comparison", -1),
        (r"最后.{0,3}(?:行动|布局)?建议", "action", -1),
    ):
        if re.search(pattern, question):
            keys = [key for key in body if key.startswith(f"body-{kind}-")]
            return {keys[index]: body[keys[index]]} if keys else {}
    return body


def _edit(ctx, state, version):
    question, reference = _question(ctx)
    records = _records(version.content)
    data = _readable(version.content, reference, records)
    data.update(question=question, selection=reference.get("text"))
    if not (reference.get("block_ids") or reference.get("block_id")):
        candidates = _targets(question, data["paragraphs"])
        if len(candidates) == 1:
            target, original = next(iter(candidates.items()))
            if target.startswith("body-landscape-") and re.search(r"(?:补|加).{0,6}共同申请.{0,10}(?:算|统计|口径)", question):
                rule = "共同申请对每个不同署名各计一件，同一申请号在样本总量中只计一件，不合并关联公司。"
                if rule not in original["text"]:
                    return {"op": "replace_text", "block_id": target, "text": original["text"] + rule}
            data["context"] = [p["text"] for key, p in data["paragraphs"].items()
                               if key.startswith("body-") and key not in candidates]
        data["paragraphs"] = candidates
    if not data["paragraphs"]:
        raise AppError(409, "REPORT_TARGET_REQUIRED", "请选中本次需要修改的正文段落")
    add_example = bool(re.search(r"(?:补|加).{0,12}反例", question))
    cited_records = data["records"]
    linked = _links(version.content, data["paragraphs"])
    if add_example:
        numbers = _links(version.content, {"body-challenge-1"}).get("body-challenge-1")
        if numbers:
            data["records"] = {n: r for n, r in data["records"].items() if n in numbers}

    def checked(value):
        if value["target"] == "title" and not reference and re.search(r"标题|题名|报告名", question):
            return {"op": "set_title", "text": writer.text(value["text"], 240)}
        target = value["target"]
        if target not in data["paragraphs"]:
            raise ValueError("须选择实际存在且获准编辑的一个段落")
        # References are rich-text nodes retained by the server, not part of replacement text.
        prose = re.sub(r"\[\d+\]|【\d+】|\*\*|[\r\n]+", "", value["text"])
        if target.startswith("body-") and data["facts"]:
            prose = writer.narrative(prose, data["facts"], cited_records)
            supporting = [row for n, row in cited_records.items() if n in linked.get(target, []) or n in prose]
            writer.check_case(prose, supporting, data["facts"])
        else:
            prose = writer.verify_text(prose, data["facts"], cited_records)
        if prose == data["paragraphs"][target]["text"] or re.search(r"^#{1,6}\s|\]\(", prose):
            raise ValueError("请实际修改一个完整段落，用纯文本，不加 Markdown")
        if add_example and data["records"] and not any(n in prose for n in data["records"]):
            raise ValueError("请写出该反例在 records 中的申请号，说明误判原因")
        return {"op": "replace_text", "block_id": target, "text": prose}
    return writer.checked_json(ctx, "edit",
        '按用户指令只改一段，返回 {"target":"段落键","text":"完整替换文本"}。目标必须从 paragraphs 选择，只有修改整份报告标题才选 title。'
        '保留原有事实与引用所支撑的论点。context 是只读背景，不能修改。不要添加脚注序号、换行或修改说明。'
        '首页优先第一段。小结或结论优先该节最后一段。竞争主体比较看 landscape，技术路线比较看 comparison。'
        '要求补反例时，用本稿 records 中的申请号解释为什么会误判，注明摘要未披露的内容需查全文。'
        '以用途和所需证据解释取舍，不得臆测现有预算、工程难度、周期或实测效果。保留条件的方向与等号。'
        '涉及先补资料时先回应本报告的决策对象，按资料来源与核查顺序写，不偏离业务问题。'
        '不要断言未经证实的成本、性能、关联公司或行业地位。不加数量或百分比。提出条件、验证办法和判据，通常不超过 200 字。',
        data, checked)


def revise(ctx, state):
    if not state["artifacts"].get("report_version_id"):
        load_skill(ctx, state, "patent-result-revision")
        if not ctx.payload.get("plan"):
            version = _version(ctx)
            op = _edit(ctx, state, version)
            current = _version(ctx)
            if current.id != version.id:
                raise AppError(409, "REPORT_VERSION_CONFLICT", "修改期间报告已变化，请核对新版本")
            tool(ctx, state, "prepare_agent_action", action="revise_report", reason="按要求只修改指定内容",
                 block_ids=[op["block_id"]] if op.get("block_id") else [], operations=[op], research_intent="continue")
        approved = ctx.payload["plan"]
        base = ctx.payload.get("target_version_id") or ctx.payload["plan_report_version_id"]
        project_task(ctx, state, "revise_report", base_version_id=base, operations=approved["operations"])
    version = _version(ctx, state["artifacts"]["report_version_id"])
    if state["route"].get("export_after_edit"):
        return export(ctx, state)
    return _receipt(ctx, state, f"已保存第 {version.number} 版，原版仍可查看。\n\n" + ctx.payload["plan"]["operations"][0]["text"])


def export(ctx, state):
    load_skill(ctx, state, "patent-navigation-report")
    if not ctx.payload.get("plan"):
        tool(ctx, state, "prepare_agent_action", action="export", reason="导出指定的报告版本")
    target = state["artifacts"].get("report_version_id") or ctx.payload["plan_report_version_id"]
    version = _version(ctx, target)
    if not state["artifacts"].get("file_id"):
        project_task(ctx, state, "export", report_version_id=target)
    if not state["artifacts"].get("file_id") or state["artifacts"].get("report_version_id") != target:
        raise AppError(409, "EXPORT_VERSION_CONFLICT", "导出文件与指定报告版本不一致")
    state["artifacts"]["report_id"] = version.report_id
    receipt = f"已导出《{version.content['title']}》第 {version.number} 版。可下载 Word 文件。"
    if state["route"].get("complete_study"):
        source = version.content["source"]
        semantic = source["summary"].get("semantic")
        receipt += f"\n\n本次研究共 {source['summary']['application_count']} 件申请。"
        if semantic:
            receipt += f"完整归类 {semantic['classified_count']} 件，待复核 {semantic['review_count']} 件。"
        lead = next((b["text"] for b in version.content["blocks"] if b["id"] == "body-decision-1"), "")
        if lead:
            receipt += "\n\n" + re.sub(r"\[\d+\]", "", lead)
    return _receipt(ctx, state, receipt)


def supported(ctx, intent):
    if intent not in {"history", "revision", "export"}:
        return False
    try:
        version = _version(ctx)
    except AppError:
        return False
    return bool(version.content.get("source", {}).get("study"))
