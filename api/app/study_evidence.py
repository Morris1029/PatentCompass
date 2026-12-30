"""Reproducible, scoped counts and a bounded set of inspectable source records."""

import re
from collections import Counter, defaultdict
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import load_only

from app.conversation_versions import history_before
from app.data_service import _filtered_statement
from app.db import session_scope
from app.errors import AppError
from app.models import Message, PatentApplication, ResearchRun, ScopeVersion
from app.schemas import RequestModel
from app.scope_members import scope_ids, selection_hash


Term = Annotated[str, Field(min_length=1, max_length=200)]

# These translations retrieve possible applications, never literal counts.
SCENE_TERMS = {
    "机库": ("hangar", "droneport", "docking station"),
    "电池管理": ("battery management", "bms"),
    "电网巡检": ("power grid inspection", "power line inspection", "transmission line inspection"),
    "无标记": ("markerless", "without markers", "unmarked"),
}


APPLICATION_NUMBER = re.compile(r"(?<![A-Z0-9])(?:PCT/[A-Z]{2}\d{4}/\d{5,}|[A-Z]{2}\d{4}[A-Z]{0,3}\d{4,}[A-Z0-9]*(?:\.[0-9X])?)", re.I)


class StudyQuery(RequestModel):
    literal: list[Term] = Field(default_factory=list, max_length=8)
    concepts: list[Term] = Field(default_factory=list, max_length=12)
    applicants: list[Term] = Field(default_factory=list, max_length=8)
    numbers: list[Term] = Field(default_factory=list, max_length=10)
    start: int | None = Field(default=None, ge=1800, le=2200)
    end: int | None = Field(default=None, ge=1800, le=2200)

    @field_validator("literal", "concepts", "numbers", "applicants")
    @classmethod
    def distinct(cls, values, info):
        result = {}
        for value in values:
            result.setdefault(value if info.field_name == "applicants" else value.casefold(), value)
        return list(result.values())

    @model_validator(mode="after")
    def year_order(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("开始年份不能晚于结束年份")
        return self


def five_year_review(request):
    return bool(re.search(r"(?<![\d十])(?:五|5)\s*年", request)
                and re.search(r"回顾|趋势|申请量|申请数|按年|逐年|每年|年度|哪年|一直在涨", request))


def review_window(facts, intent, request):
    """A provisional comparison never changes the confirmed research scope."""
    query = facts["query"]
    if (intent not in {"statistics", "evidence"} or not facts.get("last_date")
            or any(query.get(k) for k in ("start", "end", "literal", "applicants", "numbers"))
            or not five_year_review(request)):
        return None
    last = int(facts["last_date"][:4]) - 1
    return last - 4, last


def study_preview(facts, records, window):
    total = facts["total"]
    if window:
        start, end = window
        total = sum(v for y, v in facts["yearly"].items() if start <= int(y) <= end)
        records = [row for row in records if start <= int(row["application_date"][:4]) <= end]
    return {"total": total, "literal": facts.get("literal"), "records": records[:3]}


def name_candidates(counts, query, request):
    """Offer sample spellings for translated names, without merging firms or changing exact filters."""
    inferred = [s for s in query.applicants if s.casefold() not in request.casefold()]
    if not inferred:
        return {}
    result = {}
    for hint in inferred:
        tokens = [s for s in re.findall(r"\w+", hint.casefold())
                  if s not in {"inc", "co", "corp", "ltd", "limited", "company", "technology", "technologies"}]
        if not tokens:
            continue
        pattern = re.compile(r"(?<!\w)" + r"\W+".join(map(re.escape, tokens)) + r"(?!\w)", re.I)
        matches = [s for s in counts if pattern.search(s)]
        if matches:
            best = sorted(matches, key=lambda s: (-counts[s], s))[:4]
            result[hint] = {s: counts[s] for s in best}
    return result


def summarize(rows, query):
    members = []
    """Literal counts never include expansions. An example can illustrate multiple sets."""
    years, names, regions = Counter(), Counter(), Counter()
    by_year, applicant_years = defaultdict(Counter), defaultdict(Counter)
    first_date, last_date = None, None
    literal, joint, applicant_ipc = Counter(), Counter(), defaultdict(Counter)
    requested = {number.casefold() for number in query.numbers}
    terms = {term: term.casefold() for term in [*query.literal, *query.concepts]}
    # Long concept translations may include extra words. Pair matches retrieve examples only.
    pairs = set()
    for concept in query.concepts:
        words = re.findall(r"[a-z]+", concept.casefold())
        if len(words) >= 3:
            pairs.update(a + " " + b for a, b in zip(words, words[1:]) if min(len(a), len(b)) >= 3)
    pairs.difference_update(terms.values())
    total = either = both = 0
    examples = defaultdict(list)

    def keep(key, row, score):
        group = examples[key]
        if len(group) < 3 or score > group[-1][0]:
            group.append((score, row))
            group.sort(key=lambda pair: -pair[0])
            del group[3:]

    for row in rows:
        year = row.application_date.year
        if (query.start and year < query.start) or (query.end and year > query.end):
            continue
        members.append(row.id)
        total += 1
        day = row.application_date.isoformat()
        first_date, last_date = min(first_date or day, day), max(last_date or day, day)
        years[year] += 1
        parties = {name.strip() for name in row.applicants if name.strip()}
        names.update(parties)
        for name in parties:
            applicant_years[name][year] += 1
        regions.update(set(row.countries))
        title, abstract = row.title.casefold(), (row.abstract or "").casefold()
        hits = {term for term, key in terms.items() if key in title or key in abstract}
        matched = [term for term in query.literal if term in hits]
        for term in matched:
            by_year[term][year] += 1
        literal.update(matched)
        either += bool(matched)
        both += bool(matched) and len(matched) == len(query.literal)
        score = len(hits) + sum(terms[term] in title for term in hits)
        proximity = sum(1 + (pair in title) for pair in pairs if pair in title or pair in abstract)
        if proximity:
            keep(("related",), row, score + proximity)
        if row.application_number.casefold() in requested:
            keep(("number", row.id), row, 100)
        for name in query.applicants:
            if name in parties:
                applicant_ipc[name].update(set(row.ipc_codes))
                if len(parties) > 1:
                    joint[name] += 1
                    keep(("joint", name), row, score + 8)
                else:
                    keep(("single", name), row, score + 3)
        if matched:
            keep(("all" if len(matched) == len(query.literal) else "partial", matched[0]), row, score + 6)
        for term in terms:
            if term in hits:
                keep(("term", term), row, score + 2)
        if not (terms or requested or query.applicants):
            keep(("year", year), row, year / 1000)

    if query.start and query.end:
        for year in range(query.start, query.end + 1):
            years.setdefault(year, 0)
    by_id = {}
    for index in range(3):
        choices = [group[index] for group in examples.values() if index < len(group)]
        for _, row in sorted(choices, key=lambda item: -item[0]):
            by_id.setdefault(row.id, row)
    records = [{"id": row.id, "dataset_version_id": row.dataset_version_id,
                "application_number": row.application_number, "application_date": row.application_date.isoformat(),
                "title": row.title, "abstract": row.abstract, "applicants": row.applicants,
                "source_sheet": row.source_sheet, "source_row": row.source_row} for row in list(by_id.values())[:16]]
    ranked = sorted(names, key=lambda name: (-names[name], name))
    reported = query.applicants or ranked[:12]
    distinct = Counter(y for series in applicant_years.values() for y in series)
    first = Counter(min(series) for series in applicant_years.values())
    result = {"selection_sha256": selection_hash(members), "total": total, "yearly": dict(sorted(years.items())),
              "yearly_names": {y: {"distinct": distinct[y], "first": first[y]} for y in sorted(years)},
              "first_date": first_date, "last_date": last_date,
              "subset_years": {name: dict(counts) for name, counts in by_year.items()},
              "applicants": {name: names[name] for name in reported},
              "applicant_years": {name: dict(applicant_years[name]) for name in reported},
              "regions": dict(regions.most_common(15)), "records": records,
              "query": query.model_dump(exclude_defaults=True)}
    if query.literal:
        result.update(literal={term: literal[term] for term in query.literal}, union=either, intersection=both)
    if query.applicants:
        if any(not names[name] for name in query.applicants):
            result["name_index"] = {name: names[name] for name in ranked[:60]}
        result.update(joint={name: joint[name] for name in query.applicants},
                      applicant_ipc={name: dict(applicant_ipc[name].most_common(5)) for name in query.applicants})
        if len(query.applicants) == 2:
            result["difference"] = names[query.applicants[0]] - names[query.applicants[1]]
    return result


def previous_query(session, ctx):
    """Keep comparison criteria within one selected conversation branch and snapshot."""
    current = session.get(Message, ctx.payload["message_id"])
    turns = history_before(current).where(Message.role == "user").with_only_columns(Message.run_id)
    previous = session.execute(select(ResearchRun.dataset_version_ids, ResearchRun.payload["agent_runtime"]["study_query"],
        ResearchRun.payload["explore_set_id"].astext, ResearchRun.payload["agent_runtime"]["route"]["search_scope"].astext)
        .where(ResearchRun.id.in_(turns), ResearchRun.conversation_id == ctx.conversation_id,
               ResearchRun.scope_version_id == ctx.scope_version_id, ResearchRun.status == "succeeded")
        .order_by(ResearchRun.created_at.desc()).limit(12))
    for datasets, query, selection, search_scope in previous:
        if (datasets == ctx.dataset_version_ids and query is not None
                and selection == ctx.payload.get("explore_set_id") and search_scope == ctx.payload.get("agent_runtime", {}).get("route", {}).get("search_scope")):
            return query
    return {}


def is_exploration(ctx):
    return bool(ctx.payload.get("explore_set_id") or ctx.payload.get("search_scope") == "dataset"
                or ctx.payload.get("agent_runtime", {}).get("route", {}).get("search_scope") == "dataset")


def exploration_filters(session, ctx):
    """A temporary selection uses its immutable membership, or an explicit full-data request the bound version."""
    if selection := ctx.payload.get("explore_set_id"):
        from app.exploration import frozen
        group = frozen(session, ctx.project_id, selection)
        if group["scope"] != ctx.scope_version_id or [group["version"]] != ctx.dataset_version_ids:
            raise AppError(409, "SELECTION_CHANGED", "本轮数据版本或集合来源已变化，请重新带入证据")
        return {"application_ids": group["ids"]}
    if is_exploration(ctx):
        if not ctx.dataset_version_ids:
            raise AppError(409, "DATASET_REQUIRED", "请先选择本轮检索的数据版本")
        return {}
    return None


def read_study(ctx, query):
    with session_scope() as session:
        ctx.guard(session)
        scope = session.get(ScopeVersion, ctx.scope_version_id)
        exploratory = exploration_filters(session, ctx)
        if not scope or scope.project_id != ctx.project_id or not ctx.dataset_version_ids:
            raise AppError(409, "SCOPE_SNAPSHOT_FIXED", "请确认当前研究的数据版本与范围")
        members = scope_ids(session, ctx.project_id, scope.id, ctx.dataset_version_ids, required=exploratory is None)
        p = PatentApplication
        statement = _filtered_statement(ctx.dataset_version_ids, scope.content if exploratory is None else exploratory).options(load_only(
            p.id, p.application_number, p.dataset_version_id, p.application_date, p.title, p.abstract,
            p.applicants, p.countries, p.ipc_codes, p.source_sheet, p.source_row)).order_by(p.application_number)
        data = summarize(session.scalars(statement.execution_options(yield_per=500)), query)
        from app.patent_bibliography import add_publications
        add_publications(session, data["records"])
        data.update(scope=scope.content if exploratory is None else {}, dataset_version_ids=ctx.dataset_version_ids,
                    scope_version_id=scope.id, scope_application_count=len(members) or None)
        if exploratory is not None:
            data.update(search_scope="selection" if ctx.payload.get("explore_set_id") else "dataset",
                        selection_id=ctx.payload.get("explore_set_id"))
        return data
