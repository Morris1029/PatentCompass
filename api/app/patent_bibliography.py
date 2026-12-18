"""Resolve one number/date pair per authorized application, independent of application dates."""
from sqlalchemy import select

from app.models import PatentPublication


def add_publications(session, rows, key="id"):
    ids = {str(row[key]) for row in rows if row.get(key)}
    if not ids:
        return
    p = PatentPublication
    pairs = {}
    for identifier, number, date in session.execute(
            select(p.application_id, p.publication_number, p.publication_date)
            .where(p.application_id.in_(ids)).order_by(p.application_id, p.publication_date, p.publication_number)):
        if number and date:
            pairs.setdefault(identifier, {"publication_number": number, "publication_date": date.isoformat()})
    for row in rows:
        row.update(pairs.get(str(row.get(key)), {}))


def enrich_directions(session, selected, patent_ids):
    from copy import deepcopy
    from app.models import PatentApplication as Patent

    snapshot = deepcopy(selected)
    allowed = set(patent_ids)
    entries = [entry for key in ("items", "directions", "opportunities")
               for plan in snapshot["data"].get(key, []) if isinstance(plan, dict)
               for entry in [*plan.get("evidence", []), *plan.get("counterexample_search", {}).get("results", [])]
               if isinstance(entry, dict) and entry.get("application_id") in allowed]
    if entries:
        records = {row.id: row for row in session.execute(select(Patent.id, Patent.title,
                   Patent.application_number, Patent.applicants).where(
                   Patent.id.in_({entry["application_id"] for entry in entries})))}
        for entry in entries:
            if row := records.get(entry["application_id"]):
                entry.update(title=row.title, application_number=row.application_number, applicants=row.applicants)
        add_publications(session, entries, "application_id")
    return snapshot
