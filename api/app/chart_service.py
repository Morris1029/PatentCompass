"""Immutable, independently adopted chart history and snapshot-based revisions."""

from patentcompass_agent import read_prompt

import copy
import json
from collections import defaultdict
from datetime import date

from sqlalchemy import func, inspect, literal, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from patentcompass_core import charts as core_charts

from app import model_provider
from app.data_service import _chart_option, patent_search_statement
from app.db import session_scope
from app.errors import AppError
from app.models import AnalysisResult, Chart, ChartVersion, PatentApplication, Project, ResearchRun, new_id, utcnow


def data_hash(data):
    return core_charts.data_hash(data)


def ensure_versions(session, charts):
    """Keep existing public version identifiers when first materializing history."""
    session.flush()
    for chart in charts:
        if not session.scalar(select(ChartVersion.id).where(ChartVersion.id == chart.version_id)):
            # Legacy charts have no version row. Copy their immutable JSON in PostgreSQL;
            # only the data document is needed in Python to compute the existing public hash.
            digest = data_hash(session.scalar(select(Chart.data).where(Chart.id == chart.id))
                               if "data" in inspect(chart).unloaded else chart.data)
            source = select(Chart.version_id, Chart.id, literal(1), Chart.option, Chart.data, Chart.provenance,
                            Chart.selections, literal(digest), literal({}, type_=JSONB), literal(utcnow()))
            session.execute(insert(ChartVersion).from_select(
                ["id", "chart_id", "number", "option", "data", "provenance", "selections", "data_sha256",
                 "interpretation", "created_at"], source.where(Chart.id == chart.id), include_defaults=False)
                .on_conflict_do_nothing(index_elements=[ChartVersion.id]))
    session.flush()


def validate_version(session, chart, version_id=None):
    ensure_versions(session, [chart])
    identifier = session.scalar(select(ChartVersion.id).where(ChartVersion.id == (version_id or chart.version_id),
                                                               ChartVersion.chart_id == chart.id))
    if not identifier:
        raise AppError(404, "CHART_VERSION_NOT_FOUND", "图表版本不存在")
    return identifier


def dimension_members(session, version_id, dimension):
    values = ChartVersion.selections["values"]
    found, members = session.execute(select(values.has_key(dimension), values[dimension])
                                    .where(ChartVersion.id == version_id)).one()
    if not found:
        raise AppError(422, "UNKNOWN_DIMENSION_VALUE", "图表中不存在此维度值")
    return members


def snapshot(session, chart, version_id=None, *, copy_content=True):
    ensure_versions(session, [chart])
    version = session.get(ChartVersion, version_id or chart.version_id)
    if not version or version.chart_id != chart.id:
        raise AppError(404, "CHART_VERSION_NOT_FOUND", "图表版本不存在")
    return {"id": chart.id, "chart_id": chart.id, "version_id": version.id,
            "chart_version_id": version.id, "number": version.number, "kind": chart.kind,
            "analysis_id": chart.analysis_id, "current_version_id": chart.version_id,
            "created_at": version.created_at.isoformat(),
            **{key: copy.deepcopy(getattr(version, key)) if copy_content else getattr(version, key) for key in
               ("option", "data", "provenance", "selections", "data_sha256", "interpretation")}}


def report_chart(chart):
    """Keep the frozen renderer inputs, referring to the exact version for drill-down data."""
    if chart.get("version_ref") or not chart.get("data_sha256"):
        return chart
    data = dict(chart["data"])
    if "rows" in data and "all_rows" in data:
        data["total_groups"] = len(data.pop("all_rows"))
    return {**{key: value for key, value in chart.items() if key not in {"selections", "provenance", "data"}},
            "version_ref": True, "application_count": len(chart["provenance"].get("application_ids", [])),
            "data": data,
            "provenance": {"filters": chart["provenance"].get("filters", {})}}


def expand_report_chart(session, project_id, chart):
    if not chart.get("version_ref"):
        return chart
    version = session.scalar(select(ChartVersion).join(Chart, Chart.id == ChartVersion.chart_id).where(
        Chart.project_id == project_id, Chart.analysis_id == chart["analysis_id"], Chart.id == chart["id"],
        ChartVersion.id == chart["version_id"], ChartVersion.data_sha256 == chart["data_sha256"]))
    if not version:
        raise AppError(409, "CHART_SNAPSHOT_FIXED", "报告固定的图表版本缺失或数据已变化")
    return {**{key: value for key, value in chart.items() if key not in {"version_ref", "application_count"}},
            "data": version.data, "provenance": version.provenance, "selections": version.selections}


def expand_report_content(session, project_id, content):
    """Full API consumers still receive the complete embedded v2 chart snapshots."""
    assets = content.get("assets", {})
    if not any(asset.get("version_ref") for asset in assets.values()):
        return content
    expanded = {key: expand_report_chart(session, project_id, asset) for key, asset in assets.items()}
    blocks = []
    for block in content["blocks"]:
        if block.get("chart", {}).get("version_ref"):
            key = block["chart_id"] + ":" + block["chart_version_id"]
            block = {**block, "chart": expanded[key]}
        blocks.append(block)
    return {**content, "assets": expanded, "blocks": blocks}


def adopt(session, chart, version_id, expected_current_version_id):
    chart = session.scalar(select(Chart).where(Chart.id == chart.id).with_for_update()
                           .execution_options(populate_existing=True))
    ensure_versions(session, [chart])
    if chart.version_id != expected_current_version_id:
        raise AppError(409, "CHART_VERSION_CONFLICT", "图表采用版本已变化，请保留输入并查看最新版本",
                       {"current_version_id": chart.version_id})
    version = session.get(ChartVersion, version_id)
    if not version or version.chart_id != chart.id:
        raise AppError(404, "CHART_VERSION_NOT_FOUND", "图表版本不存在")
    chart.version_id = version.id
    for key in ("option", "data", "provenance", "selections"):
        setattr(chart, key, copy.deepcopy(getattr(version, key)))
    return snapshot(session, chart)





def _style_patch(option, patch):
    return core_charts.apply_chart_style(option, patch)


DATA_FILTERS = {"q", "applicant", "ipc", "application_number", "publication_number", "application_start",
                "application_end", "start", "end", "theme_ids"}


class DataFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    q: str | None = Field(default=None, max_length=2000)
    applicant: str | None = Field(default=None, max_length=1000)
    ipc: str | None = Field(default=None, max_length=100)
    application_number: str | None = Field(default=None, max_length=100)
    publication_number: str | None = Field(default=None, max_length=100)
    application_start: date | None = None
    application_end: date | None = None
    start: int | None = Field(default=None, ge=1800, le=2200)
    end: int | None = Field(default=None, ge=1800, le=2200)
    theme_ids: list[str] | None = Field(default=None, max_length=100)


def heatmap_snapshot(dimension, title, patents, assignments, theme_definitions):
    records = [{"id": patent.id, "application_date": patent.application_date,
                "applicants": list(patent.applicants)} for patent in patents]
    return core_charts.heatmap_snapshot(dimension, title, records, assignments, theme_definitions)


def _recount(session, chart, base, filters):
    if not isinstance(filters, dict) or set(filters) - DATA_FILTERS:
        raise AppError(422, "INVALID_CHART_FILTER", "图表筛选包含不支持的条件")
    try:
        filters = DataFilters.model_validate(filters).model_dump(mode="json", exclude_none=True)
        if ((filters.get("start") and filters.get("end") and filters["start"] > filters["end"]) or
                (filters.get("application_start") and filters.get("application_end") and filters["application_start"] > filters["application_end"])):
            raise ValueError("Date order")
    except (ValidationError, ValueError) as exc:
        raise AppError(422, "INVALID_CHART_FILTER", "图表筛选的日期、年份或主题格式无效") from exc
    project = session.get(Project, chart.project_id)
    provenance = base["provenance"]
    original_ids = provenance.get("filter_base_application_ids", provenance.get("application_ids", []))
    analysis = session.get(AnalysisResult, chart.analysis_id)
    if filters.get("theme_ids"):
        from app.models import SemanticMembership
        requested = set(filters["theme_ids"])
        known = {theme["id"] for items in analysis.views.get("technology", {}).get("data", {}).get("taxonomy", {}).values()
                 for theme in items}
        if requested - known:
            raise AppError(422, "INVALID_THEME", "主题不属于图表原分析版本")
        memberships = session.execute(select(SemanticMembership.application_id, SemanticMembership.assignment).where(
            SemanticMembership.analysis_id == analysis.id).execution_options(yield_per=500))
        original_id_set = set(original_ids)
        original_ids = [row.application_id for row in memberships if row.application_id in original_id_set and requested.intersection(
            theme for dimension in ("elements", "methods", "scenarios") for theme in row.assignment.get(dimension, []))]
    statement = patent_search_statement(session, project, {**{key: value for key, value in filters.items() if key != "theme_ids"},
                                               "scope_version_id": provenance.get("scope_version_id", analysis.scope_version_id),
                                               "dataset_version_ids": provenance.get("dataset_version_ids", analysis.dataset_version_ids),
                                               "application_ids": original_ids})
    patents = session.execute(statement.with_only_columns(
        PatentApplication.id, PatentApplication.application_date, PatentApplication.applicants,
        PatentApplication.ipc_codes, PatentApplication.countries).order_by(PatentApplication.application_date.desc(),
                                                                          PatentApplication.id)).all()
    by_value = defaultdict(list)
    dimension = base["data"]["dimension"]
    if dimension in {"annual_theme", "subject_matrix", "theme_profile", "method_scene"}:
        from app.models import SemanticMembership
        assignments = {row.application_id: {"assignment": row.assignment} for row in session.execute(select(
            SemanticMembership.application_id, SemanticMembership.assignment).where(SemanticMembership.analysis_id == analysis.id,
                SemanticMembership.application_id.in_([p.id for p in patents])).execution_options(yield_per=500))}
        themes = analysis.views["technology"]["data"]["taxonomy"]
        computed = (core_charts.theme_snapshot(dimension, assignments, themes)
                    if dimension in {"theme_profile", "method_scene"} else
                    heatmap_snapshot(dimension, base["data"]["title"], patents, assignments, themes["methods"]))
        return {**computed, "provenance": {**provenance, "application_ids": [p.id for p in patents], "filters": filters,
                "filter_base_application_ids": provenance.get("filter_base_application_ids", provenance.get("application_ids", []))}}
    if dimension in {"year", "applicant", "ipc", "country"}:
        for patent in patents:
            values = {"year": [str(patent.application_date.year)], "applicant": patent.applicants,
                      "ipc": patent.ipc_codes, "country": patent.countries}[dimension]
            for value in dict.fromkeys(values):
                by_value[str(value)].append(patent.id)
        names = {}
    elif dimension in {"elements", "methods", "scenarios"}:
        from app.models import SemanticMembership
        names = {theme["id"]: theme["label"] for theme in
                 analysis.views.get("technology", {}).get("data", {}).get("taxonomy", {}).get(dimension, [])}
        for row in session.execute(select(SemanticMembership.application_id, SemanticMembership.assignment).where(
            SemanticMembership.analysis_id == analysis.id, SemanticMembership.application_id.in_([p.id for p in patents]))
            .execution_options(yield_per=500)):
            for theme_id in dict.fromkeys(row.assignment.get(dimension, [])):
                by_value[theme_id].append(row.application_id)
    else:
        raise AppError(422, "UNSUPPORTED_CHART_DATA_EDIT", "该图表暂不支持局部数据筛选")
    ordered = sorted(by_value, key=lambda value: value if dimension == "year" else (-len(by_value[value]), value))
    rows = [{"value": value, "label": names.get(value, value), "count": len(by_value[value])} for value in ordered]
    displayed = rows if dimension == "year" else rows[:15]
    data = {**base["data"], "rows": displayed, "all_rows": rows}
    updated_provenance = {**provenance, "application_ids": [p.id for p in patents], "filters": filters,
                          "filter_base_application_ids": provenance.get("filter_base_application_ids", provenance.get("application_ids", []))}
    return {"data": data, "option": _chart_option(data["title"], displayed, "yearly" if dimension == "year" else chart.kind),
            "provenance": updated_provenance, "selections": {"dimension": dimension, "values": dict(by_value)}}


def revise_chart(ctx):
    payload = ctx.payload
    mode = payload.get("mode")
    if mode not in {"style", "data", "insight"}:
        raise AppError(422, "INVALID_CHART_MODE", "请选择样式、数据或解读修改")
    with session_scope() as session:
        chart = session.get(Chart, payload["chart_id"])
        if not chart or chart.project_id != ctx.project_id:
            raise AppError(404, "CHART_NOT_FOUND", "图表不存在")
        run = session.get(ResearchRun, ctx.run_id)
        completed_ids = [ctx.run_id] + ([run.retry_of_id] if run and run.retry_of_id else [])
        existing = session.scalar(select(ChartVersion).where(ChartVersion.chart_id == chart.id,
                                  ChartVersion.provenance["revision_run_id"].astext.in_(completed_ids)))
        if existing:
            return {"chart_id": chart.id, "chart_version_id": existing.id, "number": existing.number,
                    "current_version_id": chart.version_id, "mode": mode}
        base = snapshot(session, chart, payload["base_version_id"])
        if chart.version_id != payload["expected_current_version_id"]:
            raise AppError(409, "CHART_VERSION_CONFLICT", "图表采用版本已变化", {"current_version_id": chart.version_id})

    def calculate():
        result = {key: copy.deepcopy(base[key]) for key in ("option", "data", "provenance", "selections", "interpretation")}
        if mode == "style":
            result["option"] = _style_patch(base["option"], payload.get("option", {}))
        elif mode == "data":
            with session_scope() as session:
                result.update(_recount(session, session.get(Chart, chart.id), base, payload.get("filters", {})))
            result["interpretation"] = {}
        else:
            with session_scope() as session:
                patents = list(session.scalars(select(PatentApplication).where(
                    PatentApplication.id.in_(base["provenance"].get("application_ids", [])))
                    .order_by(PatentApplication.id).limit(8)))
                evidence = [{"application_id": p.id, "title": p.title, "abstract": p.abstract} for p in patents]
            message = {"content": payload["interpretation"]} if payload.get("external_agent") else model_provider.chat([
                {"role": "system", "content": read_prompt('chart-insight')},
                {"role": "user", "content": json.dumps({"instruction": payload.get("instruction", "解释这张图表"),
                 "chart_data": base["data"], "evidence": evidence}, ensure_ascii=False)}])
            text = message.get("content")
            if not isinstance(text, str) or not text.strip() or len(text) > 40000:
                raise AppError(502, "INVALID_MODEL_RESPONSE", "模型没有返回有效的图表解读文字")
            result["interpretation"] = {"text": text.strip(), "base_version_id": base["version_id"],
                                         "evidence_application_ids": [p.id for p in patents],
                                         "data_sha256": base["data_sha256"]}
        return result

    computed = ctx.step(f"chart_{mode}_{base['version_id']}", calculate)

    def persist():
        with session_scope() as session:
            chart = session.scalar(select(Chart).where(Chart.id == payload["chart_id"]).with_for_update()
                                   .execution_options(populate_existing=True))
            existing = session.scalar(select(ChartVersion).where(ChartVersion.chart_id == chart.id,
                                      ChartVersion.provenance["revision_run_id"].astext == ctx.run_id))
            if existing:
                return {"chart_id": chart.id, "chart_version_id": existing.id, "number": existing.number,
                        "current_version_id": chart.version_id, "mode": mode}
            if chart.version_id != payload["expected_current_version_id"]:
                raise AppError(409, "CHART_VERSION_CONFLICT", "图表采用版本已变化，请重新确认",
                               {"current_version_id": chart.version_id})
            number = session.scalar(select(func.max(ChartVersion.number)).where(ChartVersion.chart_id == chart.id)) + 1
            computed["provenance"] = {**computed["provenance"], "revision_run_id": ctx.run_id}
            version = ChartVersion(id=new_id(), chart_id=chart.id, number=number, **computed,
                                   data_sha256=data_hash(computed["data"]))
            if mode != "data" and version.data_sha256 != base["data_sha256"]:
                raise AppError(409, "CHART_DATA_CHANGED", "呈现或解读修改不能改变图表数据")
            session.add(version)
            session.flush()
            adopted = adopt(session, chart, version.id, payload["expected_current_version_id"])
            ctx.guard(session)
            return {"chart_id": chart.id, "chart_version_id": version.id, "number": number,
                    "current_version_id": adopted["version_id"], "mode": mode}

    result = ctx.step("persist_chart_revision", persist)
    ctx.emit("chart.ready", result)
    return result
