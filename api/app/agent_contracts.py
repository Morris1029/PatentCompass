"""Explicit inputs for portable agents; no generated code or arbitrary task payloads."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.capability_contracts import Input
from patentcompass_core.contracts import ReportOperation


class Page(Input):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=200)


class ProjectRef(Input):
    project_id: UUID
    research_id: UUID | None = None


class WebSearch(ProjectRef):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=8, ge=1, le=20)


class WebRead(ProjectRef):
    url: str = Field(min_length=1, max_length=4000)
    title: str = Field(default="", max_length=500)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=12, ge=1, le=50)


class ProjectCreate(Input):
    name: str = Field(min_length=1, max_length=300)
    scope: dict = Field(default_factory=dict)


class ScopeUpdate(ProjectRef):
    expected_scope_version_id: UUID
    changes: dict = Field(default_factory=dict)
    confirmed: bool


class DatasetBind(ProjectRef):
    dataset_version_id: UUID
    expected_revision: int = Field(ge=0)


class ResearchCreate(Input):
    project_id: UUID
    expected_adopted_version_id: UUID | None


class SemanticStart(ProjectRef):
    expected_revision: int = Field(ge=0)
    agent_model: str = Field(min_length=1, max_length=200)
    skill_version: str = Field(min_length=1, max_length=100)
    reuse_run_id: UUID | None = None


class RunRef(Input):
    run_id: UUID


class ReportDraftStart(ProjectRef):
    expected_revision: int = Field(ge=0)
    analysis_id: UUID
    expected_current_version_id: UUID | None
    expected_adopted_version_id: UUID | None
    evidence_application_ids: list[UUID] = Field(default_factory=list, max_length=20,
        description="In-scope applications selected for close reading, in relevance order.")


class ReportOutlineSection(Input):
    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    title: str = Field(min_length=1, max_length=300)
    level: int = Field(default=1, ge=1, le=3)
    purpose: str = Field(default="", max_length=2000)


class ReportOutlineSubmit(RunRef):
    title: str = Field(min_length=1, max_length=300)
    sections: list[ReportOutlineSection] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_sections(self):
        if len({section.id for section in self.sections}) != len(self.sections):
            raise ValueError("大纲章节标识不能重复")
        return self


class ReportSectionRead(RunRef):
    section_id: str | None = Field(default=None, max_length=80)


class ReportSectionSubmit(RunRef):
    section_id: str = Field(min_length=1, max_length=80)
    nodes: list[dict] = Field(min_length=1, max_length=5000)


class BatchRead(RunRef):
    batch_index: int = Field(default=0, ge=0)


class Tag(Input):
    label: str = Field(min_length=1, max_length=80)
    field: Literal["title", "abstract"]
    quote: str = Field(min_length=5, max_length=300)
    confidence: float = Field(ge=0, le=1, strict=True)


class Extraction(Input):
    id: str = Field(min_length=1, max_length=30)
    elements: list[Tag] = Field(max_length=3)
    methods: list[Tag] = Field(max_length=3)
    scenarios: list[Tag] = Field(max_length=3)


class BatchSubmit(BatchRead):
    records: list[Extraction] = Field(min_length=1, max_length=20)


class TaxonomyRead(RunRef):
    dimension: Literal["elements", "methods", "scenarios"]


class Theme(Input):
    label: str = Field(min_length=1, max_length=80)
    members: list[str] = Field(min_length=1)


class TaxonomySubmit(TaxonomyRead):
    themes: list[Theme] = Field(max_length=16)


class ChartRead(Input):
    chart_id: UUID
    chart_version_id: UUID | None = None


class ProjectTask(ProjectRef):
    action: Literal["analyze", "generate_report", "revise_report", "restore_report", "export", "revise_chart"]
    expected_revision: int = Field(ge=0)
    analysis_id: UUID | None = None
    expected_current_version_id: UUID | None = Field(default=None, description="Expected current report or chart version; this concurrency check does not replace base_version_id.")
    expected_adopted_version_id: UUID | None = None
    base_version_id: UUID | None = Field(default=None, description="Required for revise_report and revise_chart: the exact version being edited.")
    report_version_id: UUID | None = Field(default=None, description="Required for export or restore_report: the exact frozen report version to export or restore.")
    chart_id: UUID | None = None
    chart_mode: Literal["style", "data", "insight"] = "style"
    chart_option: dict = Field(default_factory=dict)
    chart_filters: dict = Field(default_factory=dict)
    interpretation: str | None = Field(default=None, min_length=1, max_length=40000)
    summary_text: str | None = Field(default=None, min_length=1, max_length=40000)
    operations: list[ReportOperation] = Field(default_factory=list, max_length=100)


class ResearchAdopt(Input):
    research_id: UUID
    expected_current_version_id: UUID | None


class StrategyEvidence(Input):
    application_id: UUID
    quote: str = Field(min_length=5, max_length=1200, description="该申请 quotes 中的 ref- 片段编号，或标题、摘要的连续原文")


class StrategyPhase(Input):
    title: str = Field(min_length=1, max_length=100)
    actions: list[str] = Field(min_length=1, max_length=6)
    deliverable: str = Field(min_length=1, max_length=500)
    acceptance: str = Field(min_length=1, max_length=500)


class StrategyDirection(Input):
    title: str = Field(min_length=1, max_length=150)
    description: str = Field(min_length=1, max_length=2000)
    basis: Literal["evidence", "mock"] = "evidence"
    evidence: list[StrategyEvidence] = Field(default_factory=list, max_length=12)
    goal_fit: str = Field("", max_length=800)
    technical_difference: str = Field("", max_length=1000, description="有对照时必须写出至少一件支持申请和一件对照申请的真实申请号及技术差异")
    evidence_gaps: list[str] = Field(default_factory=list, max_length=8)
    comparisons: list[StrategyEvidence] = Field(default_factory=list, max_length=5)
    risks: list[str] = Field(min_length=1, max_length=8)
    conditions: list[str] = Field(min_length=1, max_length=8)
    phases: list[StrategyPhase] = Field(min_length=2, max_length=4)


class StrategySave(ProjectRef):
    expected_revision: int = Field(ge=0)
    analysis_id: UUID
    agent_model: str = Field(min_length=1, max_length=150)
    allow_mock: bool = False
    directions: list[StrategyDirection] = Field(min_length=1, max_length=6)
