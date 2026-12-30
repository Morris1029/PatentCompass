from datetime import date

import pytest
from sqlalchemy import select

from app import agent_service, data_service, exploration, report_service, research_service, schemas
from app.errors import AppError
from app.files import store_bytes
from app.main import adopt_explore_scope
from app.models import (AnalysisResult, Chart, ChartVersion, Dataset, DatasetVersion, Evidence, PatentApplication,
                        ReportVersion, ResearchRun, ResearchVersion, ScopeVersion, SemanticMembership, new_id)
from app.scope_members import require_analysis_scope, scope_ids, selection_hash
from app.study_evidence import StudyQuery, read_study


@pytest.fixture
def members(db_session, project):
    dataset = Dataset(owner_id=project.owner_id, name="样本库", source_sha256=new_id())
    source = store_bytes(db_session, b"scope test", "sample.xlsx", "raw")
    db_session.add(dataset)
    db_session.flush()
    version = DatasetVersion(dataset_id=dataset.id, source_file_id=source.id, status="ready", quality={"application_count": 5})
    db_session.add(version)
    db_session.flush()
    project.dataset_version_id = version.id
    rows = [PatentApplication(dataset_version_id=version.id, application_number=f"CN{i}", title=f"装置{i}",
                application_date=date(2020 + i, 1, 1), abstract="A camera supports autonomous landing on a moving platform.",
                countries=["CN"] if i else [],
                source_sheet="test", source_row=i + 2) for i in range(5)]
    db_session.add_all(rows)
    db_session.flush()
    ids = [p.id for p in rows]
    group = Evidence(project_id=project.id, kind="explore_set",
                     content={"ids": ids[:4], "scope": project.scope_version_id, "version": version.id})
    db_session.add(group)
    db_session.flush()
    scope = db_session.get(ScopeVersion, project.scope_version_id)
    scope.confirmed = True
    scope.content = {"fixed_selection": {"version": version.id, "id": group.id, "count": 4, "number": 1,
        "selection_sha256": selection_hash(ids[:4]), "full_dataset": False, "method": {
            "dataset_name": dataset.name, "dataset_count": 5, "strategy": "装置 OR device", "candidate_count": 5,
            "counts": {"keywords": 5, "include": 4, "review": 1, "exclude": 0}}}}
    db_session.flush()
    return ids, scope, group


def test_only_frozen_valid_population_is_reusable(db_session, project, members, context_factory):
    ids, scope, group = members
    args = db_session, project.id, scope.id, [project.dataset_version_id]
    fixed = scope.content["fixed_selection"]
    assert scope_ids(*args) == set(ids[:4])
    assert scope_ids(db_session, project.id, scope.id, [new_id()], required=False) == set()
    for invalid in ({"industry": "装置", "goal": "分析"}, {"fixed_selection": {**fixed, "id": new_id()}},
                    {"fixed_selection": fixed, "end": 2021}, {"fixed_selection": {**fixed, "full_dataset": True}}):
        scope.content = invalid
        db_session.flush()
        assert not scope_ids(*args, required=False)
        with pytest.raises(AppError) as error:
            data_service.analyze(context_factory(project))
        assert error.value.code == "SCOPE_REQUIRED"
    assert db_session.scalar(select(AnalysisResult).where(AnalysisResult.project_id == project.id)) is None
    scope.content = {"fixed_selection": fixed}
    group.content = {**group.content, "ids": ids[1:]}
    assert not scope_ids(*args, required=False)
    legacy = {key: fixed[key] for key in ("id", "version", "count")}
    scope.content = {"fixed_selection": legacy}
    assert scope_ids(*args) == set(ids[1:])
    group.content = {**group.content, "ids": ids}
    scope.content = {"fixed_selection": {**legacy, "count": 5}}
    assert not scope_ids(*args, required=False)
    scope.content = {"fixed_selection": {**legacy, "count": 5, "full_dataset": True, "selection_sha256": selection_hash(ids)}}
    assert scope_ids(*args) == set(ids)


def test_cannot_forge_fixed_selection(members):
    _, scope, _ = members
    with pytest.raises(AppError):
        data_service.validate_scope(dict(scope.content))
    assert data_service.validate_scope({"goal": "分析"}, inherited=scope.content)["fixed_selection"] == scope.content["fixed_selection"]
    with pytest.raises(AppError):
        data_service.validate_scope({"fixed_selection": {"id": new_id()}}, inherited=scope.content)


def test_statistics_agent_study_and_report_use_identical_members(db_session, project, members, context_factory):
    ids, scope, _ = members
    result = data_service.analyze(context_factory(project))
    analysis = db_session.get(AnalysisResult, result["analysis_id"])
    assert set(analysis.patent_ids) == set(ids[:4])
    assert result["application_count"] == 4
    report = context_factory(project, "generate_report", {"analysis_id": analysis.id})
    snapshot = report_service.load_snapshot(db_session, report)
    assert snapshot["selection_sha256"] == selection_hash(ids[:4])
    assert all(set(c["provenance"]["application_ids"]) == set(ids[:4]) for c in snapshot["charts"])
    content = report_service.build_report_content(snapshot)
    text = "".join(b.get("text", "") for b in content["blocks"])
    assert "装置 OR device" in text and "5 件候选" in text and "V1 最终纳入 4 件" in text and "缺失 1 件" in text
    facts = read_study(report, StudyQuery())
    assert facts["selection_sha256"] == snapshot["selection_sha256"]
    narrowed = read_study(report, StudyQuery(start=2022))
    assert narrowed["total"] == 2 and narrowed["scope_application_count"] == 4
    assert narrowed["selection_sha256"] == selection_hash(ids[2:4])
    task = agent_service.invoke(db_session, "start_semantic_analysis", {
        "project_id": project.id, "expected_revision": project.revision, "agent_model": "test", "skill_version": "1"}, new_id())
    run = db_session.get(ResearchRun, task["run_id"])
    assert {row["id"] for row in run.payload["sources"]} == set(ids[:4])
    run.payload = {**run.payload, "sources": [*run.payload["sources"][:3], {"id": ids[4]}]}
    with pytest.raises(AppError) as error:
        agent_service._records(db_session, run)
    assert error.value.code == "AGENT_SOURCE_CHANGED"
    analysis.patent_ids = ids[1:]
    with pytest.raises(AppError) as error:
        report_service.load_snapshot(db_session, report)
    assert error.value.code == "ANALYSIS_SNAPSHOT_MISMATCH"
    analysis.patent_ids = ids[:4]
    chart = db_session.scalar(select(Chart).where(Chart.analysis_id == analysis.id))
    saved = db_session.get(ChartVersion, chart.version_id)
    saved.provenance = {**saved.provenance, "application_ids": ids[1:]}
    with pytest.raises(AppError) as error:
        report_service.load_snapshot(db_session, report)
    assert error.value.code == "REPORT_CHART_MISMATCH"


def test_classification_and_strategy_cannot_change_the_application_population(db_session, project, members, context_factory):
    from test_portable_agent import call, complete, start, submit_all
    from test_research_strategy import proposal

    ids, scope, _ = members
    classified = complete(db_session, submit_all(db_session, start(db_session, project)))
    base = db_session.get(AnalysisResult, classified["analysis_id"])
    assert set(base.patent_ids) == set(ids[:4])
    request = {"project_id": project.id, "analysis_id": base.id, "expected_revision": project.revision,
               "agent_model": "test", "directions": [proposal(db_session.get(PatentApplication, ids[0]))]}
    revised = complete(db_session, call(db_session, "save_research_strategy", request))
    analysis = db_session.get(AnalysisResult, revised["analysis_id"])
    assert analysis.patent_ids == base.patent_ids
    report = context_factory(project, "generate_report", {"analysis_id": analysis.id})
    snapshot = report_service.load_snapshot(db_session, report)
    assert snapshot["selection_sha256"] == scope.content["fixed_selection"]["selection_sha256"]
    assert snapshot["views"]["roadmap"]["data"]["coverage"]["total_count"] == 4
    route = analysis.views["roadmap"]["data"]["items"][0]
    support = route["supporting_application_ids"]
    route["supporting_application_ids"] = [ids[4]]
    with pytest.raises(AppError) as error:
        report_service.load_snapshot(db_session, report)
    assert error.value.code == "ANALYSIS_SNAPSHOT_MISMATCH"
    route["supporting_application_ids"] = support
    matching = select(SemanticMembership).where(SemanticMembership.analysis_id == analysis.id)
    rows = db_session.scalars(matching).all()
    assert {r.application_id for r in rows} == set(ids[:4])
    rows[0].application_id = ids[4]
    db_session.flush()
    with pytest.raises(AppError) as error:
        call(db_session, "save_research_strategy", {**request, "analysis_id": analysis.id})
    assert error.value.code == "ANALYSIS_MEMBERSHIP_INCOMPLETE"


def test_subset_analysis_is_labeled_and_never_supplies_population(db_session, project, members, context_factory):
    ids, scope, _ = members
    subset = exploration.create_selection(db_session, project, None, exploration.Selection(
        version=project.dataset_version_id, scope=scope.id, ids=ids[:2]))
    payload = {"explore_set_id": subset["id"]}
    result = data_service.analyze(context_factory(project, payload=payload))
    analysis = db_session.get(AnalysisResult, result["analysis_id"])
    assert set(analysis.patent_ids) == set(ids[:2])
    assert analysis.summary["scope_application_count"] == 4
    db_session.refresh(project)
    assert not project.current_analysis_id
    args = db_session, project.id, scope.id, [project.dataset_version_id], analysis
    assert require_analysis_scope(*args, selection_id=subset["id"]) == 4
    with pytest.raises(AppError) as error:
        require_analysis_scope(*args)
    assert error.value.code == "ANALYSIS_SNAPSHOT_MISMATCH"
    report = context_factory(project, "generate_report", {**payload, "analysis_id": analysis.id})
    content = report_service.build_report_content(report_service.load_snapshot(db_session, report))
    assert "专题分析" in content["title"]
    assert any("4 件申请中的 2 件" in block.get("text", "") for block in content["blocks"])


def test_project_report_uses_current_selection_and_rejects_stale_tasks(db_session, project, members, context_factory):
    ids, scope, _ = members
    first = data_service.analyze(context_factory(project))
    db_session.refresh(project)
    original = report_service.generate_report(context_factory(project, "generate_report"))
    delayed = context_factory(project, "generate_report", {"analysis_id": first["analysis_id"]})
    pending = context_factory(project, "generate_report")
    pending.defer_report_publish = True
    candidate = report_service.generate_report(pending)
    group = exploration.create_selection(db_session, project, None, exploration.Selection(
        version=project.dataset_version_id, scope=scope.id, search_scope="dataset", ids=ids[1:]))
    adopt_explore_scope(db_session, project, None, schemas.ExploreScopeUpdate(
        selection_id=group["id"], operation="replace", confirmed=True,
        expected_scope_version_id=scope.id, expected_revision=project.revision))
    current = data_service.analyze(context_factory(project))
    db_session.refresh(project)
    with pytest.raises(AppError) as error:
        report_service.generate_report(delayed)
    assert error.value.code == "RESEARCH_CONTEXT_CONFLICT"
    with pytest.raises(AppError) as error:
        research_service.publish_candidate(db_session, pending, candidate)
    assert error.value.code == "RESEARCH_CONTEXT_CONFLICT"
    ctx = context_factory(project, "generate_report")
    snapshot = report_service.load_snapshot(db_session, ctx)
    assert snapshot["analysis_id"] == current["analysis_id"]
    assert snapshot["selection_sha256"] == selection_hash(ids[1:])
    updated = report_service.generate_report(ctx)
    db_session.expire_all()
    assert updated["research_id"] != original["research_id"]
    old = db_session.get(ResearchVersion, original["research_id"])
    assert (old.scope_version_id, old.analysis_id) == (scope.id, first["analysis_id"])
    new = db_session.get(ResearchVersion, updated["research_id"])
    assert new.base_revision_id == original["report_version_id"]
    published = db_session.get(ReportVersion, updated["report_version_id"])
    assert new.scope_version_id == published.scope_version_id == project.scope_version_id != scope.id
    assert new.analysis_id == published.analysis_id == current["analysis_id"]
    research_service.adopt(db_session, old, published.id)
    db_session.flush()
    assert project.scope_version_id == new.scope_version_id and project.current_analysis_id == new.analysis_id


@pytest.mark.parametrize("bound,change_research", [(False, False), (True, True), (True, False)])
def test_report_assignment_checks_original_source_before_creating_draft(
        db_session, project, members, context_factory, bound, change_research):
    from app.conversation_execution import execution_request
    from app.task_service import retry_run

    ids, scope, _ = members
    data_service.analyze(context_factory(project))
    db_session.refresh(project)
    original = report_service.generate_report(context_factory(project, "generate_report"))
    research = db_session.get(ResearchVersion, original["research_id"])
    payload = {"plan": {"action": "generate_report", "research_intent": "new"}}
    if bound:
        payload["research_id"] = research.id
    run = db_session.get(ResearchRun, context_factory(project, "auto", payload).run_id)
    run.input_request = execution_request(db_session, run, [{"kind": "generate_report"}])
    target = research if change_research else None
    group = exploration.create_selection(db_session, project, target, exploration.Selection(
        research_id=target.id if target else None, version=project.dataset_version_id, scope=scope.id,
        search_scope="dataset", ids=ids[1:]))
    adopt_explore_scope(db_session, project, target, schemas.ExploreScopeUpdate(
        research_id=target.id if target else None, selection_id=group["id"], operation="replace", confirmed=True,
        expected_scope_version_id=scope.id, expected_revision=(target or project).revision))
    db_session.flush()
    if bound == change_research:
        with pytest.raises(AppError) as error:
            research_service.confirm_assignment(db_session, run, "new")
        assert error.value.code == "RESEARCH_CONTEXT_CONFLICT"
        assert not run.payload.get("research_decision")
        assert db_session.scalars(select(ResearchVersion).where(
            ResearchVersion.report_id == original["report_id"])).all() == [research]
    else:
        draft, conversation = research_service.confirm_assignment(db_session, run, "new")
        assert draft.scope_version_id == research.scope_version_id != project.scope_version_id
        run.status = "failed"
        db_session.flush()
        retry = db_session.get(ResearchRun, retry_run(db_session, run.id)["run_id"])
        assert research_service.confirm_assignment(db_session, retry, "new") == (draft, conversation)
