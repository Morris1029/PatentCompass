"""Exercise semantic retrieval and durable model jobs against a disposable deployment.

Configure that deployment with fixture-model-server.py before running. Results measure
local processing with deterministic external replay, not real model quality or latency.
"""

import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx

from scope_setup import adopt_sample


ROOT = Path(__file__).resolve().parents[1]
TERMINAL = {"succeeded", "failed", "cancelled", "waiting_input"}


def request(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    response.raise_for_status()
    return response.json()


def select_sample(client, project, dataset, **filters):
    return adopt_sample(lambda method, path, body: request(client, method, path, json=body),
                        f"/api/projects/{project['id']}", project, dataset, **filters)


def new_project(client, dataset, phase):
    project = request(client, "POST", "/api/projects", json={"name": f"2C2G fixture {phase} {time.time_ns()}",
                                                               "scope": {"industry": "容量验证"}})
    project = request(client, "PUT", f"/api/projects/{project['id']}/datasets", json={
        "expected_revision": project["revision"], "dataset_version_ids": [dataset]})
    if phase in {"classify-small", "index"}:
        return project["id"], project["scope_version_id"]
    scope = select_sample(client, project, dataset)
    return project["id"], scope["id"]


def narrow_scope(client, project, scope, dataset, count, sample_ids=None):
    path = f"/api/projects/{project}/explore"
    if sample_ids is None:
        page = request(client, "GET", path, params={"search_scope": "dataset", "limit": count})
        ids = [row["id"] for row in page["items"]]
    else:
        ids = sample_ids
    assert len(ids) == count and len(set(ids)) == count
    current = request(client, "GET", f"/api/projects/{project}")
    assert current["scope_version_id"] == scope
    adopted = select_sample(client, current, dataset, mode="field", ids=ids)
    assert adopted["application_count"] == count
    return ids, adopted["id"]


def percentile(values, proportion):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(proportion * len(ordered)) - 1)]


def search_checks(client, project, args):
    path = f"/api/projects/{project}/patents"
    measurements = {}
    seed = json.loads(args.replay_source.read_text(encoding="utf-8")) if args.replay_source else None
    for mode in ("semantic", "hybrid"):
        def fetch(cursor=None):
            params = {"mode": mode, "q": args.query, "limit": args.limit}
            if cursor:
                params["cursor"] = cursor
            start = time.perf_counter()
            page = request(client, "GET", path, params=params)
            elapsed = time.perf_counter() - start
            assert page["mode"] == mode and page.get("fallback_reason") is None
            assert page["scope_application_count"] == args.count and page["total"] is None
            assert page["candidate_count"] == min(500, args.count)
            assert page["returned_count"] == args.limit
            identifiers = [row["id"] for row in page["items"]]
            assert len(set(identifiers)) == len(identifiers) == args.limit
            return elapsed, identifiers, page

        elapsed, identifiers, first = fetch()
        scores = [row["score"] for row in first["items"]]
        if mode == "semantic" and seed:
            assert seed["dataset_version_id"] == args.dataset and seed["query_alias"] == args.query
            assert seed["application_id"] in identifiers
            assert scores[identifiers.index(seed["application_id"])] >= .99999
        _, following, second = fetch(first["next_cursor"])
        assert not set(identifiers).intersection(following)
        if second["next_cursor"]:
            assert second["next_cursor"] != first["next_cursor"]
        values = []
        with ThreadPoolExecutor(max_workers=args.concurrency) as executor:
            for duration, matched, page in executor.map(lambda _: fetch(), range(args.rounds)):
                assert matched == identifiers
                assert [row["score"] for row in page["items"]] == scores
                values.append(duration)
        measurements[mode] = {"first_request_seconds": round(elapsed, 4), "repeat_seconds": [round(v, 4) for v in values],
                              "p95_seconds": round(percentile(values, .95), 4), "candidate_count": first["candidate_count"],
                              "return_count": first["returned_count"], "page1_ids": identifiers, "page2_ids": following}
    return measurements


def wait_job(client, run_id, args, on_progress):
    started = time.perf_counter()
    progress, last_status = [], None
    while time.perf_counter() - started < args.timeout:
        try:
            run = request(client, "GET", f"/api/runs/{run_id}", params={"view": "progress"})
        except httpx.HTTPError as error:
            receipt = {"elapsed_seconds": round(time.perf_counter() - started, 2), "status": "poll_error",
                       "error_type": type(error).__name__, "error": str(error)}
            progress.append(receipt)
            on_progress(progress)
            print(json.dumps({"run_id": run_id, **receipt}), flush=True)
            time.sleep(args.poll)
            continue
        status = run["status"]
        receipt = {"elapsed_seconds": round(time.perf_counter() - started, 2), "status": status,
                   "completed_steps": sum(step["status"] == "succeeded" for step in run.get("steps", [])),
                   "attempt": run.get("attempt")}
        progress.append(receipt)
        on_progress(progress)
        if status != last_status or len(progress) % 6 == 0:
            print(json.dumps({"run_id": run_id, **receipt}), flush=True)
            last_status = status
        if status in TERMINAL:
            return run, progress
        time.sleep(args.poll)
    return {"id": run_id, "status": "timeout"}, progress


def verify_classification(client, project, analysis, expected_ids=None):
    path = f"/api/projects/{project}"
    technology = request(client, "GET", f"{path}/analysis", params={"view": "technology", "analysis_id": analysis})
    selected = technology["data"]["data"]
    members = selected["memberships"]
    coverage = selected["coverage"]
    assert len(members) == coverage["processed_count"] == coverage["total_count"]
    assert len({member["application_id"] for member in members}) == len(members)
    assert coverage["classified_count"] + coverage["review_count"] == len(members)
    if expected_ids is not None:
        assert {member["application_id"] for member in members} == set(expected_ids)
    by_id = {member["application_id"]: member for member in members}
    verified = 0
    cursor = None
    while True:
        params = {"analysis_id": analysis, "mode": "field", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        page = request(client, "GET", f"{path}/patents", params=params)
        for patent in page["items"]:
            member = by_id.pop(patent["id"])
            for entry in member["assignment"]["evidence"]:
                assert entry["quote"] in patent[entry["field"]]
                verified += 1
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert not by_id
    assert verified > 0
    return {"coverage": coverage, "verified_quotes": verified, "memberships": len(members)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:18080")
    parser.add_argument("--fixture-url", default="http://127.0.0.1:18765")
    parser.add_argument("--dataset", default="9017fae7-c906-4149-a6b7-3e4bf1030aa4")
    parser.add_argument("--phase", choices=("search", "classify-small", "classify-full", "index"), default="search")
    parser.add_argument("--resume-run", help="Verify an existing durable classification or index run after recovery")
    parser.add_argument("--count", type=int, default=20000, help="Expected applications in the whole dataset")
    parser.add_argument("--small-count", type=int, default=30)
    parser.add_argument("--sample-ids", type=Path, help="Optional list of actual patent IDs exercising known fixture terms")
    parser.add_argument("--expect-classified", type=int, default=0, help="Minimum classified count for a deliberately chosen sample")
    parser.add_argument("--query", default="camera")
    parser.add_argument("--replay-source", type=Path, help="Optional provenance for a stored-vector query; verify its seed hit")
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--poll", type=float, default=10)
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--request-timeout", type=float, default=90)
    parser.add_argument("--expect-cold-index", action="store_true")
    parser.add_argument("--verify-full-technology", action="store_true")
    parser.add_argument("--output", type=Path, default=ROOT / "storage/acceptance/model-fixture-2c2g")
    args = parser.parse_args()
    if args.count < 1 or not 1 <= args.small_count <= 200 or args.rounds < 1 or args.concurrency < 1:
        parser.error("invalid page, sample or concurrency configuration")
    if args.phase == "search" and not 1 <= args.limit <= min(200, min(500, args.count) // 2):
        parser.error("the search page must allow two complete pages of candidates")
    if args.phase == "search" and args.resume_run:
        parser.error("search is synchronous and cannot resume a task")
    args.output.mkdir(parents=True, exist_ok=True)
    suffix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_path = args.output / f"{args.phase}-{suffix}.json"
    result = {"phase": args.phase, "dataset_version_id": args.dataset, "mode": "external deterministic fixture replay",
              "fixture_health": httpx.get(f"{args.fixture_url}/health").json(), "started_at": suffix, "status": "running"}
    before = httpx.get(f"{args.fixture_url}/metrics").json()

    def save():
        output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        with httpx.Client(base_url=args.base_url, timeout=args.request_timeout) as client:
            if args.resume_run:
                previous = request(client, "GET", f"/api/runs/{args.resume_run}", params={"view": "progress"})
                project, scope = previous["project_id"], previous["scope_version_id"]
                assert previous["dataset_version_ids"] == [args.dataset]
                result["resume_from"] = {"run_id": args.resume_run, "attempt": previous.get("attempt"),
                                         "status": previous["status"], "completed_step_keys": [step["key"] for step in previous.get("steps", [])
                                                                                              if step["status"] == "succeeded"]}
            else:
                project, scope = new_project(client, args.dataset, args.phase)
            result["project_id"], result["scope_version_id"] = project, scope
            save()
            if args.phase == "search":
                result["measurements"] = search_checks(client, project, args)
            else:
                expected = None
                if args.phase == "classify-small":
                    sample_ids = json.loads(args.sample_ids.read_text(encoding="utf-8")) if args.sample_ids else None
                    if args.resume_run:
                        expected = sample_ids if sample_ids is not None else [row["id"] for row in request(client, "GET",
                            f"/api/projects/{project}/patents", params={"mode": "field", "limit": args.small_count})["items"]]
                        assert len(expected) == args.small_count and len(set(expected)) == args.small_count
                    else:
                        expected, scope = narrow_scope(client, project, scope, args.dataset, args.small_count, sample_ids)
                        result["scope_version_id"] = scope
                action = "index" if args.phase == "index" else "analyze"
                if args.resume_run:
                    result["run_id"] = args.resume_run
                else:
                    submitted = request(client, "POST", f"/api/projects/{project}/runs", json={"action": action, "semantic_mode": "full" if action == "analyze" else "off"})
                    result["run_id"] = submitted["run_id"]
                save()

                def persist_progress(progress):
                    result["progress"] = progress
                    save()

                run, progress = wait_job(client, result["run_id"], args, persist_progress)
                result["run"] = {key: run[key] for key in ("id", "status", "result", "error", "attempt", "scope_version_id", "dataset_version_ids") if key in run}
                result["progress"] = progress
                assert run["status"] == "succeeded", f"job ended with {run['status']}"
                if action == "index":
                    assert run["result"]["indexed_count"] == args.count
                else:
                    count = len(expected) if expected is not None else args.count
                    receipt = run["result"]
                    assert receipt["processed_count"] == receipt["total_count"] == count
                    assert receipt["classified_count"] + receipt["review_count"] == count
                    assert receipt["classified_count"] >= args.expect_classified
                    if expected is not None or args.verify_full_technology:
                        result["verification"] = verify_classification(client, project, receipt["analysis_id"], expected)
            result["status"] = "passed"
    except (httpx.HTTPError, AssertionError, KeyError, ValueError) as error:
        result.update(status="failed", error_type=type(error).__name__, error=str(error))
    finally:
        after = httpx.get(f"{args.fixture_url}/metrics").json()
        result["fixture_request_delta"] = {key: value - before.get(key, 0) for key, value in after.items() if value != before.get(key, 0)}
        if args.expect_cold_index and result["status"] == "passed" and result["fixture_request_delta"].get("embedding.items", 0) < args.count:
            result.update(status="failed", error="index did not request all expected cold embeddings")
        save()
        print(json.dumps({"status": result["status"], "phase": args.phase, "output": str(output_path),
                          "fixture_request_delta": result["fixture_request_delta"]}, ensure_ascii=False), flush=True)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
