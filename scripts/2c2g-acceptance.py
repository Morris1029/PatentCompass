"""Measure the real low-resource HTTP deployment without invoking external models."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import subprocess
from threading import Event, Lock
import time
from uuid import UUID, uuid4

import httpx

from scope_setup import adopt_sample


ROOT = Path(__file__).resolve().parents[1]
TERMINAL = {"succeeded", "failed", "cancelled"}
INTERACTION = {"ordinary", "field", "keyword"}


class RequestFailed(RuntimeError):
    pass


def utc_now():
    return datetime.now(timezone.utc)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def percentile(values, fraction):
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)] if values else None


def maximum_overlap(intervals):
    points = sorted((when, change) for start, end in intervals for when, change in [(start, 1), (end, -1)])
    active = maximum = 0
    for _, change in points:
        active += change
        maximum = max(maximum, active)
    return maximum


class Journal:
    def __init__(self, path):
        self.path = path
        self.lock = Lock()

    def append(self, row):
        with self.lock, self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")

    def rows(self):
        if self.path.exists():
            with self.path.open(encoding="utf-8") as stream:
                for line in stream:
                    yield json.loads(line)


def docker_output(*arguments):
    result = subprocess.run(["docker", *arguments], check=True, capture_output=True,
                            text=True, encoding="utf-8", timeout=15)
    return result.stdout.strip()


class ServiceObserver:
    """Low-frequency read-only probes against the explicitly named Compose project."""

    def __init__(self, project, output, interval):
        self.project = project
        self.interval = interval
        self.journal = Journal(output / "services.jsonl")
        self.names = [f"{project}-{service}-1" for service in ("postgres", "redis", "api", "worker", "web", "proxy")]

    def sample(self, containers=False):
        row = {"timestamp": utc_now().isoformat(), "project": self.project}
        try:
            count, active = docker_output("exec", self.names[0], "psql", "-U", "patentcompass", "-d", "patentcompass",
                "-Atc", "select count(*), count(*) filter(where state='active') from pg_stat_activity "
                        "where backend_type='client backend' and datname=current_database() and pid<>pg_backend_pid()").split("|")
            row.update(db_connections=int(count), db_active_connections=int(active))
            queued, unacked, index = docker_output("exec", self.names[1], "redis-cli", "--raw", "EVAL",
                "return {redis.call('LLEN','celery'),redis.call('HLEN','unacked'),redis.call('ZCARD','unacked_index')}", "0").splitlines()
            row.update(broker_queued=int(queued), broker_unacked=int(unacked), broker_unacked_index=int(index))
            if containers:
                row["containers"] = {}
                states = docker_output("inspect", "--format",
                    "{{.Name}}|{{.RestartCount}}|{{.State.OOMKilled}}|{{.State.Status}}|{{.State.StartedAt}}", *self.names)
                for line in states.splitlines():
                    name, restarts, oom, status, started = line.split("|")
                    row["containers"][name.lstrip("/")] = {"restarts": int(restarts), "oom_killed": oom == "true",
                                                              "status": status, "started_at": started}
                for line in docker_output("stats", "--no-stream", "--format", "{{json .}}", *self.names).splitlines():
                    stats = json.loads(line)
                    row["containers"][stats["Name"]].update(working_set=stats["MemUsage"], cpu=stats["CPUPerc"], pids=stats["PIDs"])
        except Exception as exc:
            row["error"] = str(exc)
        self.journal.append(row)

    def monitor(self, stop):
        next_container = time.monotonic() + 30
        while not stop.wait(self.interval):
            containers = time.monotonic() >= next_container
            self.sample(containers)
            if containers:
                next_container = time.monotonic() + 30

    def result(self):
        rows = list(self.journal.rows())
        errors = [row for row in rows if row.get("error")]
        valid = [row for row in rows if not row.get("error")]
        container_rows = [row for row in valid if "containers" in row]
        result = {"samples": len(rows), "errors": errors, "valid_samples": len(valid)}
        gates = [{"metric": "service_observer", "target": "no probe errors", "actual": len(errors),
                  "passed": bool(valid) and not errors and len(container_rows) >= 2}]
        for field, limit in (("db_connections", 12), ("broker_queued", 1), ("broker_unacked", 1)):
            peak = max((row[field] for row in valid), default=None)
            result["peak_" + field] = peak
            gates.append({"metric": "peak_" + field, "target": limit, "actual": peak,
                          "passed": peak is not None and peak <= limit})
        if container_rows:
            initial, final = container_rows[0]["containers"], container_rows[-1]["containers"]
            restarts = {name: final[name]["restarts"] - initial[name]["restarts"] for name in self.names}
            result.update(container_restarts=restarts, initial_containers=initial, final_containers=final)
            gates.append({"metric": "container_restarts", "target": 0, "actual": sum(restarts.values()),
                          "passed": not any(restarts.values()) and all(not final[name]["oom_killed"] and
                              final[name]["status"] == "running" and final[name]["started_at"] == initial[name]["started_at"]
                              for name in self.names)})
        return result, gates


class Acceptance:
    def __init__(self, args, output, identity):
        self.args = args
        self.identity = identity
        self.requests = Journal(output / "requests.jsonl")
        self.events = Journal(output / "events.jsonl")
        self.runs = Journal(output / "runs.jsonl")
        self.errors = Journal(output / "errors.jsonl")

    def client(self):
        return httpx.Client(base_url=self.args.base_url.rstrip("/"), timeout=self.args.request_timeout)

    def request(self, client, phase, category, method, path, expected=200, **kwargs):
        started_at, started = utc_now(), time.monotonic()
        response, error = None, None
        if method in {"POST", "PUT", "PATCH"}:
            kwargs.setdefault("headers", {})["Idempotency-Key"] = self.identity + "-" + uuid4().hex
        try:
            response = client.request(method, path, **kwargs)
            require(response.status_code == expected,
                    f"HTTP {response.status_code}, expected {expected}: {response.text[:500]}")
            return response.json()
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            raise RequestFailed(error) from exc
        finally:
            self.requests.append({"phase": phase, "category": category, "method": method, "path": path,
                                  "params": kwargs.get("params"), "started_at": started_at.isoformat(),
                                  "latency_ms": (time.monotonic() - started) * 1000,
                                  "status": response.status_code if response is not None else None,
                                  "expected": expected, "ok": error is None, "error": error,
                                  "response_bytes": len(response.content) if response is not None else 0})

    def project(self, client, role):
        project = self.request(client, "setup", "ordinary", "POST", "/api/projects", 201,
            json={"name": f"2C2G acceptance {self.identity} {role}", "scope": {"industry": "容量验收"}})
        path = f"/api/projects/{project['id']}"
        project = self.request(client, "setup", "ordinary", "PUT", path + "/datasets",
            json={"expected_revision": project["revision"], "dataset_version_ids": [self.args.dataset_version]})
        scope = adopt_sample(lambda method, url, body: self.request(client, "setup", "ordinary", method, url, json=body),
                             path, project, self.args.dataset_version)
        require(scope["confirmed"], "Acceptance scope was not confirmed")
        return {"id": project["id"], "scope_version_id": scope["id"]}

    def page(self, client, project, phase, mode="field", limit=50, cursor=None):
        params = {"mode": mode, "limit": limit}
        if cursor:
            params["cursor"] = cursor
        if mode == "keywords":
            params["q"] = self.args.keyword
        page = self.request(client, phase, "keyword" if mode == "keywords" else "field", "GET",
                            f"/api/projects/{project['id']}/patents", params=params)
        require(page["scope_application_count"] == self.args.expected_count, "The full dataset scope changed")
        require(page["mode"] == mode and page["returned_count"] == len(page["items"]) <= limit,
                "Unexpected pagination or search mode")
        require(len({row["id"] for row in page["items"]}) == len(page["items"]), "Repeated patent on page")
        if mode == "field":
            require(page["total"] == self.args.expected_count, "Field search did not return the exact dataset total")
        return page

    def verify_pagination(self, client, project):
        first = self.page(client, project, "preflight")
        require(first["items"], "The selected dataset is empty")
        repeat = self.page(client, project, "preflight")
        require([row["id"] for row in first["items"]] == [row["id"] for row in repeat["items"]],
                "First page ordering was unstable")
        if first["next_cursor"]:
            second = self.page(client, project, "preflight", cursor=first["next_cursor"])
            require(not ({row["id"] for row in first["items"]} & {row["id"] for row in second["items"]}),
                    "Consecutive pages overlap")
        keyword = self.page(client, project, "preflight", mode="keywords")
        patent_id = first["items"][0]["id"]
        patent = self.request(client, "preflight", "ordinary", "GET", f"/api/projects/{project['id']}/patents/{patent_id}")
        require(patent["id"] == patent_id and patent["dataset_version_id"] == self.args.dataset_version,
                "Patent details lost the source dataset")
        return {"patent_id": patent_id, "keyword_matches": keyword["total"]}

    def reference_statistics(self, client, project):
        """Independent counters over the API's complete field match set."""
        years, applicants, ipc, countries = Counter(), Counter(), Counter(), Counter()
        ids = set()
        abstracts = 0
        cursor = None
        while True:
            page = self.page(client, project, "reference", limit=200, cursor=cursor)
            for row in page["items"]:
                require(row["id"] not in ids, "Repeated patent in full pagination")
                ids.add(row["id"])
                abstracts += bool(row["abstract"])
                years[int(row["application_date"][:4])] += 1
                applicants.update(set(row["applicants"]))
                ipc.update(set(row["ipc_codes"]))
                countries.update(set(row["countries"]))
            cursor = page["next_cursor"]
            if not cursor:
                break
        require(len(ids) == self.args.expected_count, "Incomplete full pagination")
        return {"dataset_version_id": self.args.dataset_version, "application_count": len(ids),
                "abstract_count": abstracts,
                "yearly": [{"year": year, "count": count} for year, count in sorted(years.items())],
                **{key: [{column: label, "count": count} for label, count in
                         sorted(counter.items(), key=lambda pair: (-pair[1], pair[0]))]
                   for key, column, counter in [("applicants", "name", applicants), ("ipc", "code", ipc),
                                                ("country", "country", countries)]}}

    def submit(self, client, project, phase):
        result = self.request(client, phase, "submit", "POST", f"/api/projects/{project['id']}/runs", 202,
                              json={"action": "analyze", "semantic_mode": "off", "report_mode": "statistical"})
        require(result.get("run_id"), "Task submission returned no run ID")
        return result["run_id"]

    def stream(self, run_id, phase, after=0, *, client=None, client_setup_ms=None):
        path = f"/api/runs/{run_id}/events"
        events = []
        status, error, response_bytes = None, None, 0
        connected_at = None
        preinitialized = client is not None
        started_at, started = utc_now(), time.monotonic()
        try:
            with nullcontext(client) if preinitialized else self.client() as active_client:
                if not preinitialized:
                    client_setup_ms = (time.monotonic() - started) * 1000
                # Separate client construction from actual HTTP request timing.
                started_at, started = utc_now(), time.monotonic()
                with active_client.stream("GET", path, headers={"Last-Event-ID": str(after)}) as response:
                    connected_at = utc_now()
                    status = response.status_code
                    require(status == 200, f"Unexpected SSE HTTP {status}")
                    for line in response.iter_lines():
                        require(time.monotonic() - started <= self.args.task_timeout, "SSE deadline exceeded")
                        response_bytes += len(line.encode("utf-8")) + 1
                        if line.startswith("data: "):
                            event = json.loads(line[6:])
                            require(event["seq"] == after + len(events) + 1, f"Missing or repeated event in run {run_id}")
                            created = datetime.fromisoformat(event["created_at"])
                            received = utc_now()
                            events.append(event)
                            self.events.append({"phase": phase, "run_id": run_id, "seq": event["seq"],
                                "event_type": event["event_type"], "created_at": created.isoformat(),
                                "received_at": received.isoformat(), "replay": created < started_at,
                                "initial_backlog": created <= connected_at, "last_event_id": after,
                                "request_started_at": started_at.isoformat(), "headers_received_at": connected_at.isoformat(),
                                "lag_ms": (received - created).total_seconds() * 1000})
            require(events and events[-1]["event_type"] in {"run.completed", "run.failed"},
                    f"Stream for {run_id} closed without a terminal event")
            return events
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            raise
        finally:
            self.requests.append({"phase": phase, "category": "sse", "method": "GET", "path": path,
                                  "started_at": started_at.isoformat(), "latency_ms": (time.monotonic() - started) * 1000,
                                  "headers_received_at": connected_at.isoformat() if connected_at else None,
                                  "client_setup_ms": client_setup_ms, "client_preinitialized": preinitialized,
                                  "last_event_id": after,
                                  "status": status, "expected": 200, "ok": error is None, "error": error,
                                  "response_bytes": response_bytes})

    def finish(self, client, project, run_id, phase, events, expected="succeeded", reference=None):
        run = self.request(client, phase, "verify", "GET", f"/api/runs/{run_id}", params={"view": "progress"})
        start = next((event["created_at"] for event in events
                      if event["event_type"] == "step.updated" and event["payload"].get("step") == "start"), None)
        end = events[-1]["created_at"]
        self.runs.append({"phase": phase, "run_id": run_id, "project_id": project["id"], "status": run["status"],
                          "expected_status": expected, "attempt": run.get("attempt"), "created_at": run["created_at"],
                          "started_at": start, "ended_at": end, "error": run.get("error")})
        require(run["status"] == expected, f"Run {run_id} is {run['status']}, expected {expected}: {run.get('error')}")
        require(run["dataset_version_ids"] == [self.args.dataset_version] and run["scope_version_id"] == project["scope_version_id"],
                f"Run {run_id} changed its frozen inputs")
        if expected == "cancelled":
            require(not run.get("result"), "A cancelled task published a result")
            return None
        require(run.get("attempt") == 1 and start, f"Run {run_id} did not complete on its first effective attempt")
        require(run["result"].get("application_count") == self.args.expected_count, "The full statistics task lost applications")
        analysis = self.request(client, phase, "verify", "GET", f"/api/projects/{project['id']}/analysis", params={"run_id": run_id})
        summary = analysis["summary"]
        require(analysis["analysis_id"] == run["result"]["analysis_id"] and len(run["result"]["chart_ids"]) == 4 and
                sum(row["count"] for row in summary["yearly"]) == self.args.expected_count,
                "Statistics or chart references are incomplete")
        require(summary["application_count"] == self.args.expected_count and
                summary["publication_count"] == self.args.expected_publications,
                "Statistics differ from the expected application/publication totals")
        if reference:
            require(reference["dataset_version_id"] == self.args.dataset_version, "Reference dataset does not match")
            for key in ("application_count", "abstract_count", "yearly", "applicants", "ipc", "country"):
                require(summary[key] == reference[key], f"Statistics differ from independent pagination: {key}")
        return {"analysis_id": analysis["analysis_id"], "chart_ids": run["result"]["chart_ids"],
                "execution_seconds": (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds(),
                "summary_counts": {key: summary[key] for key in ("application_count", "publication_count", "abstract_count")}}

    def verify_charts(self, client, project, analysis):
        kinds = set()
        for chart_id in analysis["chart_ids"]:
            chart = self.request(client, "preflight", "verify", "GET", f"/api/charts/{chart_id}")
            kinds.add(chart["kind"])
            require(chart["analysis_id"] == analysis["analysis_id"] and
                    chart["provenance"]["dataset_version_ids"] == [self.args.dataset_version] and
                    len(chart["provenance"]["application_ids"]) == self.args.expected_count, "Chart lost its analysis snapshot")
            if chart["data"]["rows"]:
                row = chart["data"]["rows"][0]
                page = self.request(client, "preflight", "verify", "GET", f"/api/projects/{project['id']}/patents",
                    params={"mode": "field", "chart_id": chart_id, "chart_version_id": chart["version_id"],
                            "dimension_value": row["value"], "limit": 50})
                require(page["total"] == row["count"], "Chart drilldown differs from the frozen chart count")
        require(kinds == {"yearly", "applicants", "ipc", "country"}, "Missing standard statistics charts")

    def session_load(self, client, project, number, start, phase, patent_id, stop):
        # Stagger three independent keep-alive clients, with no unbounded request backlog.
        interval = self.args.sessions / self.args.rps
        scheduled, end = start + number / self.args.rps, start + self.args.duration
        iteration = 0
        path = f"/api/projects/{project['id']}"
        while scheduled < end and time.monotonic() < end:
            if stop.wait(max(0, scheduled - time.monotonic())):
                break
            if time.monotonic() >= end:
                break
            try:
                position = iteration % 12
                if position in {1, 5, 9}:
                    self.page(client, project, phase)
                elif position in {3, 8}:
                    self.page(client, project, phase, mode="keywords")
                elif position == 4:
                    patent = self.request(client, phase, "ordinary", "GET", path + "/patents/" + patent_id)
                    require(patent["id"] == patent_id, "Patent detail differs across sessions")
                elif position == 7:
                    self.request(client, phase, "ordinary", "GET", "/api/projects", params={"limit": 50})
                elif position == 10:
                    self.request(client, phase, "ordinary", "GET", path + "/conversations")
                elif position == 11:
                    # Keep one write per cycle without replacing the confirmed sample.
                    selection = self.request(client, phase, "ordinary", "POST", path + "/explore",
                        json={"scope": project["scope_version_id"], "version": self.args.dataset_version,
                              "search_scope": "dataset", "ids": [patent_id], "label": f"容量验收 {uuid4().hex}"})
                    require(selection["count"] == 1, "Temporary selection lost its patent")
                else:
                    detail = self.request(client, phase, "ordinary", "GET", path)
                    require(detail["dataset_version_id"] == self.args.dataset_version, "Project lost its bound dataset")
                    project["scope_version_id"] = detail["scope_version_id"]
            except Exception as exc:
                self.errors.append({"phase": phase, "session": number, "iteration": iteration,
                                    "kind": "request" if isinstance(exc, RequestFailed) else "validation", "error": str(exc)})
            iteration += 1
            scheduled = max(scheduled + interval, time.monotonic())

    def mixed_load(self, client, watch_clients, projects, start, reference, stop):
        phase = "mixed"
        end = start + self.args.duration
        next_batch = start
        with ThreadPoolExecutor(max_workers=3) as watchers:
            try:
                while next_batch < end:
                    if stop.wait(max(0, next_batch - time.monotonic())) or time.monotonic() >= end:
                        break
                    ids = [self.submit(client, project, phase) for project in projects]
                    streams = [watchers.submit(self.stream, run_id, phase, client=watch_client, client_setup_ms=setup_ms)
                               for run_id, (watch_client, setup_ms) in zip(ids, watch_clients)]
                    cancelled = self.request(client, phase, "cancel", "POST", f"/api/runs/{ids[2]}/cancel")
                    require(cancelled["status"] in {"cancelled", "cancelling"}, "The third task could not be cancelled")
                    self.finish(client, projects[2], ids[2], phase, streams[2].result(), expected="cancelled")
                    replacement = self.submit(client, projects[2], phase)
                    require(replacement not in ids, "Regeneration did not create a distinct task")
                    replacement_stream = watchers.submit(self.stream, replacement, phase,
                        client=watch_clients[2][0], client_setup_ms=watch_clients[2][1])
                    for project, run_id, stream in zip(projects[:2], ids[:2], streams[:2]):
                        self.finish(client, project, run_id, phase, stream.result(), reference=reference)
                    self.finish(client, projects[2], replacement, phase, replacement_stream.result(), reference=reference)
                    print("Verified mixed task batch: 3 successful analyses + 1 cancellation and regeneration", flush=True)
                    next_batch = max(next_batch + self.args.batch_interval, time.monotonic())
            except Exception as exc:
                stop.set()
                print(f"Mixed task batch failed: {exc}", flush=True)
                raise


def summarize(acceptance, args):
    groups = defaultdict(list)
    for row in acceptance.requests.rows():
        groups[row["phase"], row["category"]].append(row)
    metrics, gates = {}, []
    for (phase, category), rows in sorted(groups.items()):
        durations = [row["latency_ms"] for row in rows if row["ok"]]
        errors = len(rows) - len(durations)
        value = {"requests": len(rows), "errors": errors, "p50_ms": percentile(durations, .5),
                 "p95_ms": percentile(durations, .95), "max_ms": max(durations) if durations else None}
        metrics.setdefault(phase, {})[category] = value
        thresholds = {"ordinary": 500, "field": 1000, "keyword": 2000, "submit": 500}
        if phase == "mixed":
            thresholds = {"ordinary": 1000, "field": 2000, "keyword": 4000, "submit": 1000}
        if phase in {"interactive", "mixed"} and category in thresholds:
            target = thresholds[category]
            gates.append({"metric": f"{phase}.{category}.p95_ms", "target": target,
                          "actual": value["p95_ms"], "passed": value["p95_ms"] is not None and value["p95_ms"] <= target})
    phase = args.scenario
    if phase in {"interactive", "mixed"}:
        activity = [row for (name, category), rows in groups.items() if name == phase and category in INTERACTION for row in rows]
        errors = sum(not row["ok"] for row in activity)
        rate = len(activity) / args.duration
        error_rate = errors / len(activity) if activity else 1
        gates.extend([{"metric": "ordinary_http_error_rate", "target": .005, "actual": error_rate, "passed": error_rate < .005},
                      {"metric": "offered_rps_achieved", "target": .95 * args.rps,
                       "actual": rate, "passed": rate >= .95 * args.rps}])
    runs = list(acceptance.runs.rows())
    intervals = [(datetime.fromisoformat(row["started_at"]), datetime.fromisoformat(row["ended_at"]))
                 for row in runs if row["phase"] == "mixed" and row["started_at"]]
    if intervals:
        peak = maximum_overlap(intervals)
        gates.append({"metric": "maximum_active_tasks", "target": 1, "actual": peak, "passed": peak <= 1})
    for row in runs:
        if row["phase"] == "isolated" and row["started_at"]:
            duration = (datetime.fromisoformat(row["ended_at"]) - datetime.fromisoformat(row["started_at"])).total_seconds()
            gates.append({"metric": "isolated_statistics_seconds", "target": 20, "actual": duration, "passed": duration <= 20})
    events = list(acceptance.events.rows())
    live_lags = [row["lag_ms"] for row in events if not row["initial_backlog"]]
    request_lags = [row["lag_ms"] for row in events if not row["replay"]]
    backlog_lags = [row["lag_ms"] for row in events if row["initial_backlog"] and row["last_event_id"] == 0]
    if live_lags:
        p95 = percentile(live_lags, .95)
        gates.append({"metric": "live_sse_event_lag_p95_ms", "target": 2000, "actual": p95, "passed": 0 <= p95 <= 2000})
    return {"metrics": metrics, "gates": gates, "runs": runs, "live_sse_events": len(live_lags),
            "sse_request_time_events": len(request_lags), "sse_request_time_lag_p95_ms": percentile(request_lags, .95),
            "sse_initial_backlog_events": len(backlog_lags), "sse_initial_backlog_lag_p95_ms": percentile(backlog_lags, .95),
            "errors": list(acceptance.errors.rows())}


def run(args):
    identity = utc_now().strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    output = args.output_root.resolve() / identity
    output.mkdir(parents=True)
    acceptance = Acceptance(args, output, identity)
    summary = {"identity": identity, "scenario": args.scenario, "base_url": args.base_url,
               "dataset_version_id": args.dataset_version, "expected_count": args.expected_count,
               "started_at": utc_now().isoformat(), "sessions": args.sessions, "target_rps": args.rps,
               "duration_seconds": args.duration if args.scenario != "preflight" else 0,
               "external_model_calls_requested": 0, "projects": [], "status": "running"}
    observer = ServiceObserver(args.observe_project, output, args.observe_interval) if args.observe_project else None
    print(f"Acceptance evidence: {output}", flush=True)
    try:
        reference = json.loads(args.reference.read_text(encoding="utf-8")) if args.reference else None
        setup_started = time.monotonic()
        with acceptance.client() as client:
            client_setup_ms = (time.monotonic() - setup_started) * 1000
            ready = acceptance.request(client, "setup", "ordinary", "GET", "/health/ready")
            require(ready["status"] == "ready", "The target is not ready")
            summary["readiness"] = ready
            projects = [acceptance.project(client, f"interactive-{index}") for index in range(args.sessions if args.scenario != "preflight" else 1)]
            summary["projects"].extend(projects)
            check = acceptance.verify_pagination(client, projects[0])
            summary.update(check)
            print(f"Verified dataset scope and two pages; keyword matches={check['keyword_matches']}", flush=True)
            if args.full_reference:
                reference = acceptance.reference_statistics(client, projects[0])
                (output / "reference.json").write_text(json.dumps(reference, ensure_ascii=False, indent=2), encoding="utf-8")
                print("Verified full dataset pagination and independent statistics counters", flush=True)
            if args.scenario == "preflight":
                identifier = acceptance.submit(client, projects[0], "isolated")
                events = acceptance.stream(identifier, "isolated", client=client, client_setup_ms=client_setup_ms)
                summary["isolated_statistics"] = acceptance.finish(client, projects[0], identifier, "isolated", events, reference=reference)
                require(len(events) > 1, "No durable SSE history to replay")
                replayed = acceptance.stream(identifier, "preflight", after=events[0]["seq"],
                                              client=client, client_setup_ms=client_setup_ms)
                require(replayed == events[1:], "Last-Event-ID did not resume durable event history")
                summary["sse_replay_verified"] = True
                acceptance.verify_charts(client, projects[0], summary["isolated_statistics"])
                summary["chart_snapshots_and_drilldown_verified"] = True
            else:
                heavy = [acceptance.project(client, f"heavy-{index}") for index in range(3)] if args.scenario == "mixed" else []
                summary["projects"].extend(heavy)
        if args.scenario != "preflight":
            with ExitStack() as clients:
                prepared = []
                for _ in range(len(projects) + (len(heavy) + 1 if heavy else 0)):
                    setup_started = time.monotonic()
                    prepared_client = clients.enter_context(acceptance.client())
                    prepared.append((prepared_client, (time.monotonic() - setup_started) * 1000))
                summary["load_client_setup_ms"] = [setup_ms for _, setup_ms in prepared]
                if observer:
                    observer.sample(containers=True)
                start = time.monotonic() + .2
                wall_start = utc_now() + timedelta(seconds=.2)
                summary["load_start"] = wall_start.isoformat()
                summary["scheduled_load_end"] = (wall_start + timedelta(seconds=args.duration)).isoformat()
                stop = Event()
                observation_stop = Event()
                print(f"Starting {args.scenario} load for {args.duration}s: {args.sessions} clients, {args.rps} ordinary RPS", flush=True)
                with ThreadPoolExecutor(max_workers=args.sessions + bool(heavy) + bool(observer)) as executor:
                    recording = executor.submit(observer.monitor, observation_stop) if observer else None
                    sessions = [executor.submit(acceptance.session_load, prepared[index][0], project, index, start,
                                                args.scenario, check["patent_id"], stop)
                                for index, project in enumerate(projects)]
                    task = executor.submit(acceptance.mixed_load, prepared[len(projects)][0], prepared[len(projects) + 1:],
                                           heavy, start, reference, stop) if heavy else None
                    try:
                        for session in sessions:
                            session.result()
                        if task:
                            task.result()
                    except BaseException:
                        stop.set()
                        raise
                    finally:
                        observation_stop.set()
                        if recording:
                            recording.result()
                            observer.sample(containers=True)
        summary["status"] = "completed"
    except KeyboardInterrupt:
        summary["status"], summary["error"] = "interrupted", "Acceptance interrupted"
        print(summary["error"], flush=True)
    except Exception as exc:
        summary["status"], summary["error"] = "failed", str(exc) or type(exc).__name__
        print(summary["error"], flush=True)
    finally:
        summary["finished_at"] = utc_now().isoformat()
        summary.update(summarize(acceptance, args))
        if observer and args.scenario != "preflight":
            services, service_gates = observer.result()
            summary["services"] = services
            summary["gates"].extend(service_gates)
        if summary["status"] == "completed" and (any(error["kind"] == "validation" for error in summary["errors"]) or
                                                  any(not gate["passed"] for gate in summary["gates"])):
            summary["status"] = "thresholds_failed"
        (output / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{summary['status']}: {output / 'result.json'}", flush=True)
    return 0 if summary["status"] == "completed" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Explicit isolated deployment URL")
    parser.add_argument("--dataset-version", required=True, type=lambda value: str(UUID(value)))
    parser.add_argument("--expected-count", type=int, default=20000)
    parser.add_argument("--expected-publications", type=int, default=20000)
    parser.add_argument("--scenario", choices=["preflight", "interactive", "mixed"], default="preflight")
    parser.add_argument("--duration", type=float, default=1800, help="Interaction load duration in seconds")
    parser.add_argument("--sessions", type=int, default=3)
    parser.add_argument("--rps", type=float, default=5)
    parser.add_argument("--batch-interval", type=float, default=300, help="Seconds between mixed task batch starts")
    parser.add_argument("--task-timeout", type=float, default=600)
    parser.add_argument("--request-timeout", type=float, default=30)
    parser.add_argument("--keyword", default="camera", help="Keyword query; field and keyword modes never call a model")
    parser.add_argument("--observe-project", help="Optional isolated Compose project to probe DB, Redis and container state")
    parser.add_argument("--observe-interval", type=float, default=5, help="Seconds between read-only DB/Redis probes")
    parser.add_argument("--output-root", type=Path, default=ROOT / "storage" / "acceptance" / "2c2g")
    reference = parser.add_mutually_exclusive_group()
    reference.add_argument("--full-reference", action="store_true", help="Read every page and independently aggregate all records")
    reference.add_argument("--reference", type=Path, help="Reuse reference.json from the same immutable dataset version")
    options = parser.parse_args()
    if min(options.duration, options.sessions, options.rps, options.batch_interval,
           options.task_timeout, options.request_timeout, options.expected_count, options.expected_publications,
           options.observe_interval) <= 0:
        parser.error("Counts, rates and timeouts must be positive")
    raise SystemExit(run(options))
