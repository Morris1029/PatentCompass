"""Task-local search previews. Only adoption changes a project or research round."""

from collections import Counter
import hashlib
import json

from sqlalchemy import func, select

from app import exploration, schemas
from app.data_service import validate_scope
from app.db import session_scope
from app.errors import AppError
from app.jobs import WaitingForInput, emit_event
from app.models import (Conversation, Dataset, DatasetVersion, Evidence, Message,
                        PatentApplication, Project, ResearchVersion, ScopeVersion, new_id)
from app.resource_service import owned
from app.scope_members import scope_ids, selection_hash
from app.scope_retrieval import is_scope_change, plan_search, retrieve, screen_candidates, suggestions, supplement


FILTERS = {"q", "ipc", "applicant", "start", "end", "application_start", "application_end", "exclude"}
STATUSES = ("include", "review", "exclude")


def _digest(content):
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _preview(session, run):
    request = run.input_request
    row = session.get(Evidence, request["preview_id"])
    if (not row or row.project_id != run.project_id or row.kind != "scope_preview"
            or row.content["run_id"] != run.id or _digest(row.content) != request["preview_sha256"]):
        raise AppError(409, "PREVIEW_CHANGED", "候选清单已失效，请重新检索")
    return row.content


def candidates(session, run, request_id, status, offset, limit):
    if (run.status != "waiting_input" or not run.input_request or run.input_request["kind"] != "scope_proposal"
            or run.input_request["id"] != str(request_id)):
        raise AppError(409, "INPUT_REQUEST_CONFLICT", "此确认请求已经失效")
    rows = _preview(session, run)["items"]
    if status:
        rows = [item for item in rows if item["status"] == status]
    page = rows[offset:offset + limit]
    p = PatentApplication
    records = {r.id: r._asdict() for r in session.execute(
        select(p.id, p.title, p.application_number, p.application_date).where(
            p.dataset_version_id == run.input_request["dataset_version_id"], p.id.in_([r["id"] for r in page])))}
    if len(records) != len(page):
        raise AppError(409, "INCOMPLETE_SELECTION", "候选申请已不可用，请重新检索")
    return {"items": [{**row, **records[row["id"]]} for row in page], "total_count": len(rows)}


def _plan(question, route, draft, edit, change):
    if edit:
        draft = edit["scope"]
        if not edit.get("recover") and "q" not in draft:
            question = draft.get("industry") or ""
            route = {**route, "query": {}}
    filters = {k: v for k, v in draft.items() if k in FILTERS and (edit or v)}
    route = {**route, **{k: draft[k] for k in ("industry", "goal") if draft.get(k)}}
    plan = plan_search(question, route, filters or None)
    if draft.get("industry") and (change == "narrow" or not question or filters.get("q") and not change):
        plan["industry"] = draft["industry"]
    if plan.get("clarification") and not plan.get("groups") and not draft.get("industry"):
        plan["industry"] = ""
    if edit and not edit.get("recover"):
        plan.update({k: draft[k] for k in ("industry", "goal") if draft.get(k)})
        plan["boundary"] = filters.get("q") or plan["industry"]
        plan["strict"] = True
    return plan


def _search(ctx, version, plan, question, within_ids):
    """Run at most two additional searches. Only the final preview can be adopted."""
    if plan["clarification"]:
        return plan, {"items": [], "method": {}}
    attempts = []
    original = plan["industry"]
    prior = None
    for stage in ("initial", "synonyms", "broaden"):
        ctx.check_cancelled()
        if stage == "synonyms":
            extra = supplement(ctx, plan)
            if extra is None:
                method.update(fallback_code="MODEL_SYNONYMS_UNAVAILABLE", fallback_reason="同义词补检暂不可用，请重新检索。")
                break
            if not extra:
                continue
            plan = {**plan, "related": [*plan["related"], *extra]}
            prior = {item["id"]: item for item in result["items"]}
        if stage == "broaden":
            if not plan["parent"] or within_ids is not None:
                break
            limits = {k: v for k, v in plan["filters"].items() if k != "q"}
            broader = plan_search(plan["parent"], filters=limits)
            if not broader["groups"] or broader["clarification"] or broader["groups"] == plan["groups"]:
                break
            plan = {**broader, "goal": plan["goal"], "branches": plan["branches"]}
            prior = None
        with session_scope() as session:
            result = retrieve(session, version, plan, within_ids=within_ids, prior=prior)
        screen_candidates(ctx, plan, result)
        method = result["method"]
        if prior and attempts[0]["screened"]:
            method["screened"] = method.get("screened", 0) + attempts[0]["screened"]
            method.setdefault("screen_added", 0)
            method.setdefault("screen_fallback", 0)
        counts = method["counts"]
        attempts.append({"stage": stage, "strategy": method["strategy"], "candidates": len(result["items"]),
                         "included": counts["include"], "screened": method.get("screened", 0)})
        if (counts["include"] or not counts["fields"] or not plan["groups"] or method.get("screen_fallback")
                or method.get("fallback_code") not in (None, "MODEL_NOT_CONFIGURED") or plan["strict"]):
            break
    method["attempts"] = attempts
    method["original_topic"] = original
    if attempts[-1]["stage"] == "broaden":
        method["broadened_to"] = plan["industry"]
    if method.get("broadened_to") or plan["branches"]:
        method["original_request"] = question[:1000]
    if plan["branches"]:
        method["branches"] = [group[0] for group in plan["branches"]]
    return plan, result


def ensure_scope(ctx, route=None, changes=None):
    """Reuse a valid snapshot or pause the same task for one concrete selection."""
    from app.orchestration import ready_dataset_choices, wait_for_input
    route = route or ctx.payload.get("agent_runtime", {}).get("route", {})
    with session_scope() as session:
        ctx.guard(session, lock=False)
        project = session.get(Project, ctx.project_id)
        target = ctx.payload.get("research_id")
        research = session.get(ResearchVersion, target) if target else None
        current, scope_id = exploration.context(project, research)
        scope = session.get(ScopeVersion, ctx.scope_version_id)
        previous = scope_ids(session, project.id, ctx.scope_version_id, ctx.dataset_version_ids, required=False)
        message = session.get(Message, ctx.payload["message_id"]) if ctx.payload.get("message_id") else None
        question = message.content if message else ""
        edit = ctx.payload.get("scope_requery")
        change = is_scope_change(question) or route.get("scope_change")
        if route.get("persist_years") and not change:
            change = "narrow"
        if route.get("intent") == "scope" and not change:
            change = "replace"
        stale = ctx.scope_version_id != scope_id or ctx.dataset_version_ids != ([current] if current else [])
        if stale and (ctx.kind == "generate_report" or route.get("action") == "generate_report"
                      or ctx.payload.get("plan", {}).get("action") == "generate_report"):
            raise AppError(409, "SCOPE_VERSION_CONFLICT", "研究范围或数据已变化，请按最新范围重新生成报告")
        if previous and not edit and (ctx.payload.get("scope_adopted") or not change and not changes):
            return
        if message and message.reference:
            raise AppError(409, "SCOPE_SNAPSHOT_FIXED", "历史报告只使用原始快照，请在普通对话中发起新的研究")
        if stale:
            raise AppError(409, "SCOPE_VERSION_CONFLICT", "研究范围或数据已变化，请按最新范围重新发起研究")
        versions = ready_dataset_choices(session, project)
        revision = research.revision if research else project.revision
        version = edit["dataset_version_id"] if edit else current or exploration.default_dataset_version(session, project.owner_id)
    if not version:
        wait_for_input(ctx, "dataset_selection", "请选择就绪的检索库，或先导入专利数据", versions=versions,
                       **{"expected_research_revision" if target else "expected_project_revision": revision})
    within = bool(previous and change == "narrow" and current == version)
    draft = {} if previous or change in {"replace", "whole"} else scope.content
    if previous and change in {"add", "narrow"}:
        draft = {k: scope.content[k] for k in ("industry", "goal") if scope.content.get(k)}
    plan = _plan(question, route, {**draft, **(changes or {})}, edit, change if previous else None)
    with session_scope() as session:
        dataset = owned(session, DatasetVersion, version)
        if dataset.status != "ready":
            raise AppError(409, "DATASET_NOT_READY", "所选检索库尚未就绪")
        total = session.scalar(select(func.count()).select_from(PatentApplication).where(
            PatentApplication.dataset_version_id == version))
        clarification = plan.get("clarification")
    within_ids = sorted(previous) if within else None
    plan, result = _search(ctx, version, plan, question, within_ids)
    with session_scope() as session:
        items = [{**{k: item[k] for k in ("id", "status", "sources", "reason", "branches") if k in item},
                  "in_research": item["id"] in previous} for item in result["items"]]
        method = result["method"]
        counts = Counter(item["status"] for item in items)
        scope_fields = {"industry": plan.get("industry") or "", "goal": plan.get("goal") or "",
                        **{k: v for k, v in plan.get("filters", {}).items() if k in FILTERS}}
        content = {"run_id": ctx.run_id, "items": items, "method": method, "scope": scope_fields,
                   "previous_sha256": selection_hash(previous)}
        preview = Evidence(project_id=project.id, kind="scope_preview", content=content)
        session.add(preview)
        session.flush()
        allowed = ["replace"]
        if previous:
            allowed.append("new")
            if version == current and not within:
                allowed.append("add")
        operation = "add" if change == "add" and "add" in allowed else (
            "new" if previous and change == "replace" else "replace")
        broadened = bool(method.get("broadened_to"))
        retry = bool(method.get("screen_fallback") or method.get("fallback_code") not in (None, "MODEL_NOT_CONFIGURED"))
        alternatives = []
        if not retry and counts["include"] <= 3 and not plan["whole"]:
            alternatives = suggestions(session, version, plan, within_ids)
        notes = [s for s in (method.get("fallback_reason"),
                 "混合检索取排名前 500 件，相似不一定相关。关键词及字段命中完整保留。" if method.get("truncated") else None,
                 f"智能体已判断 {method['screened']} 件边界候选，补充纳入 {method['screen_added']} 件。" if method.get("screened") else None,
                 f"{method['screen_fallback']} 件模型判断未完成，规则证据不足，暂不纳入。可重新检索。" if method.get("screen_fallback") else None,
                 "已补检同义表达和译名。" if any(a["stage"] == "synonyms" for a in method.get("attempts", [])) else None,
                 "样本较少，趋势和主体排名仅供参考。" if 0 < counts["include"] <= 3 else None,
                 "限定条件下未找到可纳入的专利。可调整条件或切换检索库。" if not counts["include"] and not clarification and not retry else None)
                 if s]
        request = {"kind": "scope_proposal", "id": new_id(), "prompt": "确认研究范围",
                   "preview_id": preview.id, "preview_sha256": _digest(content),
                   "scope_version_id": scope_id, "expected_scope_version_id": scope_id,
                   "expected_revision": revision, "research_id": target, "scope": scope_fields,
                   "dataset_version_id": version, "dataset_name": session.get(Dataset, dataset.dataset_id).name,
                   "dataset_count": total, "versions": [{"id": v["id"], "name": v["name"]} for v in versions],
                   "operation": operation, "allowed_operations": allowed, "whole": bool(plan.get("whole")),
                   "strategy": method.get("strategy", ""), "notes": notes, "clarification": clarification,
                   "original_topic": method.get("original_topic"), "broadened": broadened,
                   "attempts": method.get("attempts", []), "suggestions": alternatives, "retry_search": retry,
                   "before_count": len(previous) or None, "candidate_count": len(items), "within_scope": within,
                   "overlap_count": sum(r["in_research"] and r["status"] == "include" for r in items),
                   **{k + "_count": counts[k] for k in STATUSES}}
        run = ctx.guard(session)
        run.status, run.input_request = "waiting_input", request
        run.lease_token, run.lease_expires_at = None, None
        emit_event(session, run.id, "input.required", request)
    raise WaitingForInput()


def _requery(session, run, values, current, scope_id):
    request = run.input_request
    fields = values.get("scope", {})
    if set(fields) - FILTERS - {"industry", "goal"}:
        raise AppError(422, "INVALID_SCOPE_FIELD", "检索条件包含不支持的字段")
    scope = {**request["scope"], **fields}
    if any(not isinstance(v, str) or len(v) > 1000 for k, v in scope.items()
           if k not in ("start", "end") and v is not None):
        raise AppError(422, "INVALID_SCOPE_FILTER", "请输入长度不超过 1000 的文本")
    validate_scope({k: v for k, v in scope.items() if k != "exclude"})
    if scope.get("industry") != request["scope"].get("industry") and scope.get("q") == request["scope"].get("q"):
        # Rebuild term groups when the subject is changed without editing its suggested keywords.
        scope.pop("q", None)
    version = owned(session, DatasetVersion, values.get("dataset_version_id") or request["dataset_version_id"])
    if version.status != "ready":
        raise AppError(409, "DATASET_NOT_READY", "请先选择就绪的检索库")
    run.scope_version_id = scope_id
    run.dataset_version_ids = [current] if current else []
    run.payload = {**run.payload, "scope_requery": {"scope": scope, "dataset_version_id": version.id}}


def submit(session, project, research, run, body):
    from app.main import adopt_explore_scope
    request, values = run.input_request, body.values
    current, scope_id = exploration.context(project, research)
    revision = research.revision if research else project.revision
    if request["research_id"] != (research.id if research else None):
        raise AppError(409, "RESEARCH_CONTEXT_CONFLICT", "请重新核对研究归属")
    if values.get("recover") is True:
        if request["include_count"] and not request.get("retry_search"):
            raise AppError(409, "SCOPE_RETRY_UNAVAILABLE", "请使用调整检索策略重新检索")
        if scope_id != request["expected_scope_version_id"] or revision != request["expected_revision"]:
            raise AppError(409, "SCOPE_VERSION_CONFLICT", "研究范围已变化，请重新检索")
        if not run.payload.get("scope_requery") and run.payload.get("message_id"):
            limits = {k: v for k, v in request["scope"].items() if k in FILTERS and k != "q"}
            run.payload = {**run.payload, "scope_requery": {"scope": limits, "recover": True,
                                                             "dataset_version_id": request["dataset_version_id"]}}
        return {}
    if values.get("requery") is True:
        _requery(session, run, values, current, scope_id)
        return {}
    if values.get("confirmed") is not True or request["clarification"]:
        raise AppError(422, "CONFIRMATION_REQUIRED", "请先完成检索并确认样本")
    version = request["dataset_version_id"]
    if ("scope" in values or values.get("dataset_version_id", version) != version
            or request["expected_scope_version_id"] != scope_id or request["expected_revision"] != revision
            or values.get("expected_revision", revision) != revision
            or (body.expected_scope_version_id and str(body.expected_scope_version_id) != scope_id)):
        raise AppError(409, "SCOPE_VERSION_CONFLICT", "条件或研究范围已变化，请重新检索并核对清单")
    operation = values.get("operation", request["operation"])
    if operation not in request["allowed_operations"]:
        raise AppError(409, "INVALID_SCOPE_OPERATION", "当前范围不支持此操作")
    preview = _preview(session, run)
    previous = exploration.research_member_ids(session, project.id, current, scope_id)
    if selection_hash(previous) != preview["previous_sha256"]:
        raise AppError(409, "SCOPE_VERSION_CONFLICT", "原研究集合已变化，请重新检索")
    states = {item["id"]: item["status"] for item in preview["items"]}
    overrides = values.get("overrides", {})
    if not isinstance(overrides, dict) or any(k not in states or v not in STATUSES for k, v in overrides.items()):
        raise AppError(422, "INVALID_REVIEW", "仅可复核本次候选中的申请")
    states.update(overrides)
    counts = Counter(states.values())
    ids = [key for key, status in states.items() if status == "include"]
    if not ids:
        raise AppError(422, "EMPTY_SELECTION", "暂无拟纳入的申请，请重新检索或手动复核")
    scope = preview["scope"]
    selection = exploration.create_selection(session, project, research, exploration.Selection(
        version=version, scope=scope_id, search_scope="dataset", ids=ids, label=(scope["industry"] or "研究样本")[:300]))
    method = {**preview["method"], "preview_id": request["preview_id"], "dataset_count": request["dataset_count"],
              "manual_changes": len(overrides),
              **{k + "_count": counts[k] for k in STATUSES}}
    if method.get("branches"):
        method["branch_counts"] = {name: sum(states[row["id"]] == "include" and name in row.get("branches", [])
                                             for row in preview["items"]) for name in method["branches"]}
    adopted = adopt_explore_scope(session, project, research, schemas.ExploreScopeUpdate(
        selection_id=selection["id"], expected_scope_version_id=scope_id, expected_revision=revision,
        operation=operation, confirmed=True, confirm_all=values.get("confirm_all") is True),
        changes={k: scope[k] for k in ("industry", "goal") if scope[k] or not previous or operation != "add"},
        method=method)
    run.scope_version_id, run.dataset_version_ids = adopted["scope_version_id"], [version]
    payload = {k: v for k, v in run.payload.items() if k not in {
        "scope_requery", "analysis_id", "execution_authorization", "reference_version_id", "semantic_decision",
        "research_proposal"}}
    payload.update(scope_adopted=adopted, scope_review=overrides, plan_confirmed=True)
    forwarded = {}
    if operation == "new":
        payload["research_id"] = adopted["research_id"]
        if run.conversation_id:
            from app.conversation_execution import forward_message
            destination = session.get(Conversation, adopted["conversation_id"])
            run.payload = payload
            forwarded = forward_message(session, run, destination, adopted["research_id"])
            payload = run.payload
    run.payload = payload
    emit_event(session, run.id, "study.selection", adopted)
    return forwarded
