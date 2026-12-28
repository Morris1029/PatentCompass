"""Reproducible application-level statistics over detached patent records."""

from collections import Counter, defaultdict
from collections.abc import Mapping

from .contracts import CapabilityError, PatentRecord


COUNTING_METHOD = {"unit": "application", "applicants": "full_count", "ipc": "multi_label_full_count",
                   "year": "application_date", "coverage": "imported_sample_only"}


def _value(row, key, default=None):
    return row.get(key, default) if isinstance(row, Mapping) else getattr(row, key, default)


def geography_view(summary):
    unavailable = {"protection": "缺少有效保护地及法律状态", "family": "没有完整同族数据"}
    regions = summary.get("regions", {})
    if not regions.get("provinces"):
        unavailable["province"] = "样本没有省级来源信息"
    return {"country": summary["country"], **regions, "unavailable": unavailable,
            "counting_method": "同一申请在每个来源地计一次，申请人来源不等于保护地"}


def compute_statistics(records, publications=None, versions=None, *, publication_count=None) -> dict:
    """Count each application once and each distinct applicant/IPC/country once per application.

    Publication rows can be supplied separately, or embedded in each input record.
    The result retains the existing analysis checkpoint structure and contains JSON values only.
    A database caller may provide the exact publication_count and only the publication
    rows needed for representative evidence.
    """
    years, applicants, ipc, countries = (defaultdict(list) for _ in range(4))
    region_counts = {field: Counter() for field in ("provinces", "cities", "offices")}
    region_coverage = Counter()
    representative, patent_ids = [], []
    representative_ids = set()
    publication_map = defaultdict(list)
    observed_publications, abstract_count = 0, 0
    has_locations = False
    for row in records:
        patent = PatentRecord.model_validate(row)
        if patent.application_date is None:
            raise CapabilityError(422, "STATISTICS_DATE_REQUIRED", "统计分析需要每条申请的申请日")
        if len(representative) < 10:
            representative.append({"application_id": patent.id, "application_number": patent.application_number,
                                   "title": patent.title, "abstract": patent.abstract, "source_sheet": patent.source_sheet,
                                   "source_row": patent.source_row, "dataset_version_id": patent.dataset_version_id})
            representative_ids.add(patent.id)
        patent_ids.append(patent.id)
        abstract_count += bool(patent.abstract)
        if publications is None:
            observed_publications += len(patent.publications)
            if patent.id in representative_ids:
                publication_map[patent.id].extend(_value(publication, "publication_number") for publication in patent.publications)
        years[str(patent.application_date.year)].append(patent.id)
        for source, target in ((patent.applicants, applicants), (patent.ipc_codes, ipc), (patent.countries, countries)):
            for value in dict.fromkeys(source):
                target[value].append(patent.id)
        location = patent.raw_record.get("_geo", {})
        if location:
            has_locations = True
            for field, counts in region_counts.items():
                values = location.get(field, [])
                region_coverage[field] += bool(values)
                counts.update(dict.fromkeys(values, 1))

    if publications is not None:
        for publication in publications:
            observed_publications += 1
            application_id = _value(publication, "application_id")
            if application_id in representative_ids:
                publication_map[application_id].append(_value(publication, "publication_number"))
    for patent in representative:
        patent["publication_numbers"] = sorted(publication_map[patent["application_id"]])

    def ranking(mapping, key):
        return [{key: value, "count": len(ids)} for value, ids in
                sorted(mapping.items(), key=lambda pair: (-len(pair[1]), pair[0]))]

    versions = list(versions or [])
    summary = {"application_count": len(patent_ids),
               "publication_count": observed_publications if publication_count is None else publication_count,
               "abstract_count": abstract_count,
               "yearly": [{"year": int(year), "count": len(ids)} for year, ids in sorted(years.items())],
               "applicants": ranking(applicants, "name"), "ipc": ranking(ipc, "code"),
               "country": ranking(countries, "country"), "quality": _value(versions[0], "quality", {}) if versions else {},
               "source_metadata": _value(versions[0], "source_metadata", {}) if versions else {},
               "counting_method": dict(COUNTING_METHOD)}
    if has_locations:
        regions = {}
        for field, counts in region_counts.items():
            regions[field] = [{"name": label, "count": count} for label, count in
                              sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))]
            regions[field + "_coverage"] = region_coverage[field]
        summary["regions"] = regions
    return {"summary": summary, "patent_ids": patent_ids,
            "selections": {"yearly": dict(years), "applicants": dict(applicants), "ipc": dict(ipc), "country": dict(countries)},
            "representative": representative}
