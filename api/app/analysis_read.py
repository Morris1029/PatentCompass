"""Read normalized semantic memberships without copying the complete analysis JSON."""

import json

from sqlalchemy import and_, any_, cast, func, select
from sqlalchemy.dialects.postgresql import ARRAY

from app import db
from app.errors import AppError
from app.models import PatentApplication, SemanticMembership
from patentcompass_core.semantics import DIMENSION_LABELS, REVIEW_LABELS


MEMBERSHIP_MARKER = "_normalized_memberships"
MEMBERSHIP_BATCH_SIZE = 200


def normalized_membership_ids(selected):
    data = selected.get("data") or {}
    return data.get(MEMBERSHIP_MARKER) if isinstance(data, dict) else None


def validate_normalized_memberships(session, analysis_id, identifiers):
    matched = session.scalar(select(func.count()).select_from(SemanticMembership).where(
        SemanticMembership.analysis_id == analysis_id,
        SemanticMembership.application_id == any_(cast(identifiers, ARRAY(SemanticMembership.application_id.type)))))
    if matched != len(identifiers):
        raise AppError(409, "ANALYSIS_MEMBERSHIP_INCOMPLETE", "分析归属记录不完整，请核对原分析版本")


def _id_batches(identifiers):
    for offset in range(0, len(identifiers), MEMBERSHIP_BATCH_SIZE):
        yield identifiers[offset:offset + MEMBERSHIP_BATCH_SIZE]


def _membership_batch(session, analysis_id, batch):
    rows = {row.application_id: row for row in session.execute(select(
        SemanticMembership.application_id, SemanticMembership.status, SemanticMembership.assignment)
        .where(SemanticMembership.analysis_id == analysis_id, SemanticMembership.application_id.in_(batch)))}
    return [{"application_id": identifier, "status": rows[identifier].status, "assignment": rows[identifier].assignment}
            for identifier in batch]


def _review_batch(session, analysis_id, batch, dataset_version_ids, include_application_number):
    statement = select(SemanticMembership.application_id, SemanticMembership.assignment["review_reasons"].label("reasons"))
    if include_application_number:
        statement = statement.add_columns(PatentApplication.application_number).outerjoin(PatentApplication, and_(
            PatentApplication.id == SemanticMembership.application_id, PatentApplication.dataset_version_id.in_(dataset_version_ids)))
    rows = {row.application_id: row for row in session.execute(statement.where(
        SemanticMembership.analysis_id == analysis_id, SemanticMembership.application_id.in_(batch),
        SemanticMembership.status == "review"))}
    reviews = []
    for identifier in batch:
        if row := rows.get(identifier):
            review = {"application_id": identifier, "reasons": row.reasons,
                      "descriptions": [DIMENSION_LABELS.get(reason.split(":")[0], "分类") + "：" +
                                       REVIEW_LABELS.get(reason.split(":")[-1], "需要复核") for reason in row.reasons]}
            if include_application_number:
                review["application_number"] = row.application_number
            reviews.append(review)
    return reviews


def materialize_semantic_view(session, analysis_id, selected_view, dataset_version_ids, *, include_memberships=True,
                              include_application_number=False):
    """Reconstruct a small normalized view for internal consumers; HTTP streams larger views."""
    identifiers = normalized_membership_ids(selected_view)
    if identifiers is None:
        if include_memberships or not isinstance(selected_view.get("data"), dict):
            return selected_view
        return {**selected_view, "data": {key: value for key, value in selected_view["data"].items() if key != "memberships"}}
    validate_normalized_memberships(session, analysis_id, identifiers)
    data = {key: value for key, value in selected_view["data"].items()
            if key not in {MEMBERSHIP_MARKER, "memberships", "review_records"}}
    data["review_records"] = [row for batch in _id_batches(identifiers) for row in
                              _review_batch(session, analysis_id, batch, dataset_version_ids, include_application_number)]
    if include_memberships:
        data["memberships"] = [row for batch in _id_batches(identifiers) for row in _membership_batch(session, analysis_id, batch)]
    return {**selected_view, "data": data}


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _array_chunks(batches):
    yield b"["
    first = True
    for rows in batches:
        if not rows:
            continue
        yield (b"" if first else b",") + _encode(rows)[1:-1]
        first = False
    yield b"]"


def _object_chunks(values, streamed):
    yield b"{"
    for index, (key, value) in enumerate(values.items()):
        yield (b"," if index else b"") + _encode(key) + b":"
        if key in streamed:
            yield from streamed[key]
        else:
            yield _encode(value)
    yield b"}"


def _stream_batches(reader, analysis_id, identifiers, *args):
    for batch in _id_batches(identifiers):
        with db.session_scope() as session:
            rows = reader(session, analysis_id, batch, *args)
        # Do not hold a pooled connection while sending bytes to a slow client.
        yield rows


def stream_normalized_analysis(payload, identifiers, include_memberships):
    selected = payload["data"]
    data = {key: value for key, value in selected["data"].items()
            if key not in {MEMBERSHIP_MARKER, "memberships", "review_records"}}
    data["review_records"] = None
    arrays = {"review_records": _array_chunks(_stream_batches(_review_batch, payload["analysis_id"], identifiers,
                                                              payload["dataset_version_ids"], True))}
    if include_memberships:
        data["memberships"] = None
        arrays["memberships"] = _array_chunks(_stream_batches(_membership_batch, payload["analysis_id"], identifiers))
    details = _object_chunks(data, arrays)
    selected_chunks = _object_chunks(selected, {"data": details})
    yield from _object_chunks(payload, {"data": selected_chunks})
