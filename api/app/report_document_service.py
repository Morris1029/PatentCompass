"""Resolve user documents against authorized, immutable evidence and figure assets."""
from copy import deepcopy
import hashlib
import json
from tempfile import TemporaryDirectory
from pathlib import Path

from app.errors import AppError
from app.files import store_path
from app.models import Chart, Evidence, Material, MaterialBlock, ResearchRun, StoredFile
from app.resource_service import owned
from patentcompass_core.report_document import canonical_content, from_legacy, normalize_document, walk_nodes


def resolve_document(session, project_id, document, *, base, analysis_id, namespace, allow_new_charts=True):
    document = normalize_document(document, namespace)
    existing = base.get("assets", {})
    if base.get("schema_version") != 2 and base.get("blocks"):
        _, existing = from_legacy(base)
    assets, references = {}, {}
    evidence = {item["id"]: item for item in base.get("evidence_snapshot", [])}
    frozen_references = {item["kind"] + ":" + item["source_id"]: item for item in base.get("source_references", [])}
    for node in walk_nodes(document):
        attrs, kind = node.get("attrs", {}), node["type"]
        if kind == "reportChart":
            chart_id, version_id = attrs.get("chart_id"), attrs.get("chart_version_id")
            key = str(chart_id) + ":" + str(version_id)
            if key in existing:
                asset = existing[key]
            else:
                if not allow_new_charts:
                    raise AppError(409, "CHART_SNAPSHOT_FIXED", "新报告只能使用开始撰写时固定的图表版本")
                from app.chart_service import snapshot
                chart = owned(session, Chart, chart_id)
                if chart.project_id != project_id:
                    raise AppError(404, "CHART_NOT_FOUND", "图表不属于当前项目")
                if chart.analysis_id != analysis_id:
                    raise AppError(409, "REPORT_CHART_MISMATCH", "图表不属于报告冻结的分析版本")
                asset = snapshot(session, chart, str(version_id) if version_id else None)
                key = chart.id + ":" + asset["version_id"]
                attrs["chart_version_id"] = asset["version_id"]
                from sqlalchemy import select
                for row in session.scalars(select(Evidence).where(Evidence.analysis_id == chart.analysis_id)):
                    evidence[row.id] = {"id": row.id, "kind": row.kind, "application_id": row.application_id, "content": deepcopy(row.content)}
            attrs["asset_id"], assets[key] = key, asset
        elif kind == "reportImage":
            source = owned(session, StoredFile, attrs.get("file_id"))
            if source.project_id != project_id or source.media_type != "image/png":
                raise AppError(422, "REPORT_IMAGE_INVALID", "报告图片需要当前项目已保存的 PNG 图片")
            key = "image:" + source.id + ":" + source.sha256
            run = session.get(ResearchRun, source.run_id) if source.run_id else None
            assets[key] = {"kind": "image", "file_id": source.id, "sha256": source.sha256,
                           "download_url": f"/api/files/{source.id}", "generation": deepcopy((run.result or {}).get("generation")) if run else None}
            attrs["asset_id"] = key
        elif kind == "reportDiagram":
            from patentcompass_core.diagrams import build_diagram
            digest = hashlib.sha256(json.dumps(attrs["spec"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            key = "diagram:" + digest
            if key in existing:
                assets[key] = deepcopy(existing[key])
            else:
                from app.report_service import render_chart
                option = build_diagram(attrs["spec"])
                with TemporaryDirectory(prefix="patentcompass-diagram-") as temporary:
                    path = Path(temporary) / "diagram.png"
                    render_chart(option, path)
                    source = store_path(session, path, "diagram.png", "diagram", project_id=project_id)
                assets[key] = {"kind": "diagram", "spec": deepcopy(attrs["spec"]), "renderer_version": "diagram-v2",
                    "option": option, "file_id": source.id, "sha256": source.sha256, "download_url": f"/api/files/{source.id}"}
            attrs["asset_id"] = key
        elif kind == "citation":
            key = attrs["kind"] + ":" + attrs["source_id"]
            if key not in references:
                if key in frozen_references:
                    references[key] = deepcopy(frozen_references[key])
                elif attrs["kind"] == "material":
                    from uuid import UUID
                    try:
                        source_id = str(UUID(attrs["source_id"]))
                    except ValueError as error:
                        raise AppError(422, "INVALID_REPORT_CITATION", "引用资料需要真实的段落标识") from error
                    block = session.get(MaterialBlock, source_id)
                    if not block:
                        raise AppError(404, "SOURCE_NOT_FOUND", "引用的资料段落不存在")
                    material = owned(session, Material, block.material_id)
                    if material.project_id != project_id:
                        raise AppError(404, "SOURCE_NOT_FOUND", "引用资料不属于当前项目")
                    source = owned(session, StoredFile, material.file_id)
                    references[key] = {"kind": "material", "source_id": block.id, "material_id": material.id,
                        "text": block.text, "location": deepcopy(block.location), "source_metadata": deepcopy(material.source_metadata),
                        "file_id": source.id, "sha256": source.sha256, "text_sha256": block.text_sha256}
                else:
                    item = evidence.get(attrs["source_id"])
                    if not item:
                        row = owned(session, Evidence, attrs["source_id"])
                        if row.project_id != project_id or row.analysis_id != analysis_id:
                            raise AppError(409, "EVIDENCE_SNAPSHOT_MISMATCH", "引用专利证据不属于报告固定分析")
                        item = {"id": row.id, "kind": row.kind, "application_id": row.application_id, "content": deepcopy(row.content)}
                        evidence[row.id] = item
                    references[key] = {"kind": "patent", "source_id": item["id"], "evidence": deepcopy(item)}
                references[key]["number"] = len(references)
            attrs["label"] = f"[{references[key]['number']}]"
    metadata = {k: v for k, v in base.items() if k not in {
        "assets", "document", "blocks", "evidence_snapshot", "source_references"}}
    content = canonical_content(document, base=metadata, assets=assets, namespace=namespace)
    content["source_references"] = list(references.values())
    content["evidence_snapshot"] = list(evidence.values())
    return content
