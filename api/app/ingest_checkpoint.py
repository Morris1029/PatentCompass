"""Read legacy, frozen parse checkpoints with bounded application memory."""

from sqlalchemy import func, select, text

from app.db import session_scope
from app.errors import AppError
from app.models import ResearchRun, RunStep


def restore_parse_checkpoint(ctx, key, row_key, metadata_fields, on_row):
    """Use a matching legacy parse result from this run or its retry lineage.

    Metadata is selected separately from the JSON array. PostgreSQL expands the
    frozen rows in their original order and the driver reads them in batches.
    The old checkpoint remains intact; retries need not duplicate its JSON.
    """
    fingerprint = ctx.step_fingerprint()
    checkpoint = None
    with session_scope() as session:
        run = ctx.guard(session)
        run_id, seen = run.id, set()
        while run_id and run_id not in seen:
            seen.add(run_id)
            ancestor = session.execute(select(ResearchRun.owner_id, ResearchRun.kind, ResearchRun.project_id,
                ResearchRun.retry_of_id).where(ResearchRun.id == run_id)).one_or_none()
            if not ancestor or (ancestor.owner_id, ancestor.kind, ancestor.project_id) != (run.owner_id, run.kind, run.project_id):
                break
            result = RunStep.result[row_key]
            metadata = session.execute(select(RunStep.id, func.jsonb_array_length(result).label("row_count"),
                *[RunStep.result[field].label(field) for field in metadata_fields]).where(
                RunStep.run_id == run_id, RunStep.key == key, RunStep.status == "succeeded", RunStep.fingerprint == fingerprint,
                func.jsonb_typeof(result) == "array",
                *[func.jsonb_typeof(RunStep.result[field]) == kind for field, kind in metadata_fields.items()])).mappings().one_or_none()
            if metadata:
                quality = metadata.get("quality")
                # The old workbook parser always records the exact valid-row count
                # (including valid rows of a failed quality check).
                if quality is None or (quality.get("status") in {"ready", "failed"}
                                       and quality.get("application_count") == metadata["row_count"]):
                    checkpoint = dict(metadata)
                    checkpoint["run_id"] = run_id
                    break
            run_id = ancestor.retry_of_id
    if checkpoint is None:
        return None

    staged_count = 0
    with session_scope() as session:
        statement = text("""
            SELECT item.value FROM run_steps step
            CROSS JOIN LATERAL jsonb_array_elements(step.result -> :row_key) WITH ORDINALITY AS item(value, ordinal)
            WHERE step.id = CAST(:step_id AS uuid)
            ORDER BY item.ordinal
            """).execution_options(yield_per=250)
        for row in session.execute(statement, {"row_key": row_key, "step_id": checkpoint["id"]}).scalars():
            if not isinstance(row, dict):
                raise AppError(409, "INVALID_PARSE_CHECKPOINT", "历史解析检查点包含无效记录")
            on_row(row)
            staged_count += 1
    if staged_count != checkpoint["row_count"]:
        raise AppError(409, "INVALID_PARSE_CHECKPOINT", "历史解析检查点记录数不一致")
    if checkpoint["run_id"] != ctx.run_id:
        ctx.emit("step.updated", {"step": key, "status": "succeeded", "reused": True})
    return {"row_count": staged_count, **{field: checkpoint[field] for field in metadata_fields}}
