"""Loopback-only observer with CSRF and host checks; bounded automatic reviews after explicit experiment launch."""
from __future__ import annotations

import json
import secrets
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse, unquote

from isleworks.analysis import build_metrics, build_statistics
from isleworks.config import ReviewConfigurationError, configured_decision_gateway, configured_review_gateway
from isleworks.domain import ScenarioConfig
from isleworks.interfaces.cli import scenario
from isleworks.runner import Runner
from isleworks.storage import Store


def observer_resident(value, rules_version):
    """Project committed body state; this capacity applies to the following day."""
    result = dict(value)
    if rules_version in ("0.2.0", "0.3.0"):
        stamina = result.get("stamina", 10000)
        result["labor_capacity"] = (4 if stamina >= 5000 else 3 if stamina > 0 else 0) if result.get("active", True) else 0
    return result


def credit_projection(state, *, resident_id=None):
    """Bound public economic terms; never include resident plans or model records."""
    request_fields = ("id", "borrower", "principal", "rate_bps", "purpose", "request_day", "expires_day", "status", "contract_id")
    contract_fields = ("id", "request_id", "lender", "borrower", "principal", "rate_bps", "interest", "due", "issued_day", "due_day", "status", "paid", "recovered_principal", "recovered_interest", "unpaid_principal", "unpaid_interest", "closed_day")
    requests = list(state.get("loan_requests", {}).values())
    contracts = list(state.get("contracts", {}).values())
    if resident_id is not None:
        requests = [r for r in requests if r.get("borrower") == resident_id]
        contracts = [c for c in contracts if resident_id in (c.get("borrower"), c.get("lender"))]
    def project(rows, fields, date):
        return [{k: row[k] for k in fields if k in row}
                for row in sorted(rows, key=lambda r: (r.get(date, 0), r.get("id", "")), reverse=True)[:24]]
    request_rows = project(requests, request_fields, "request_day")
    for row in request_rows:
        row["interest"] = row["principal"] * row["rate_bps"] // 10000
        row["due"] = row["principal"] + row["interest"]
    contract_rows = project(contracts, contract_fields, "issued_day")
    for row in contract_rows:
        request = state.get("loan_requests", {}).get(row["request_id"], {})
        row["purpose"] = request.get("purpose", "")
    return {"requests": request_rows,
            "contracts": contract_rows,
            "request_count": len(requests), "contract_count": len(contracts),
            "active_count": sum(c.get("status") == "active" for c in contracts)}


def intraday_projection(store, run, cutoff, latest):
    """Project public, persisted stage facts without exposing resident balances."""
    if run["config"].get("rules_version") != "0.3.0":
        return None
    from isleworks.storage.intraday import IntradayStore
    stages=IntradayStore(store)
    historical = cutoff < latest
    if historical and cutoff == 0:return None
    stage=stages.phase(run["id"], cutoff, "day_commit") if historical else stages.last_phase(run["id"])
    if stage is None:
        if historical or run["status"] not in ("ready", "running", "paused"):return None
        return {"day":latest+1,"phase":"announcement","status":"running" if run["status"]=="running" else "pending","offers":[],"demands":[],"requests":[],"events":[]}
    if not historical and stage.day not in (latest, latest+1):return None
    data=stage.payload["engine"]
    allowed={"market_offer","market_demand","loan_request","loan_funding","loan_expired","loan_accept","loan_accept_failed","trade","trade_failed","market_failed","loan_request_failed"}
    events=[]
    for event in data.get("events",[]):
        if event.get("kind") in allowed:
            events.append({"day":event.get("day"),"kind":event.get("kind"),"actor":event.get("actor"),
                           "data":{k:v for k,v in event.get("data",{}).items() if k!="deltas"}})
    recovery=stages.recovery(run["id"])
    in_progress=not historical and stage.day>latest and run["status"]=="running"
    return {"historical":historical,"day":stage.day,"phase":recovery["next_phase"] if in_progress else stage.phase,
            "status":"running" if in_progress else stage.status,
            "offers":list(data.get("offers",{}).values()),"demands":list(data.get("demands",{}).values()),
            "requests":list(data.get("requests",{}).values()),"events":events}


class Manager:
    def __init__(self, store, review_factory=None, decision_factory=None, config_path=None):
        self.config_path = config_path
        self.store = store
        self.review_factory = review_factory
        self.decision_factory = decision_factory
        self.jobs = {}
        self.lock = threading.Lock()
        from isleworks.runner.intraday import pause_orphaned
        for run in self.store.list_runs():
            if run["status"] == "running" and run["metadata"].get("rules_version") == "0.3.0":
                pause_orphaned(self.store, run["id"])

    def model_gateway(self, max_calls):
        """Load server-side credentials only after an explicit model action."""
        if self.decision_factory is None:
            raise ValueError("本服务未启用模型居民，请重启新版服务。")
        try:
            gateway = self.decision_factory(max_calls=max_calls)
            if (not callable(getattr(gateway, "request", None)) or
                    not callable(getattr(gateway, "decision_identity", None)) or
                    type(getattr(gateway, "max_calls", None)) is not int or gateway.max_calls < 1):
                raise ValueError("Invalid configured gateway")
            # A factory cannot silently expand the user's accepted budget.
            gateway.max_calls = min(gateway.max_calls, max_calls)
            return gateway
        except ReviewConfigurationError as exc:
            raise ValueError(exc.message) from None
        except Exception:
            raise ValueError("本机模型配置不可用，请检查服务端模型配置；未启动模型调用。") from None

    def launch(self, run_id, max_days=None, *, gateway=None, allow_paid=False):
        with self.lock:
            run = self.store.run(run_id)
            if run["config"].get("rules_version") == "0.1.0":
                raise ValueError("0.1.0 历史归档仅支持只读查看，不能继续运行。")
            if run["status"] not in ("ready", "paused"):
                raise ValueError("运行尚未暂停或已经结束，无法再次启动。")
            if run["mode"] == "llm" and allow_paid is not True:
                raise ValueError("模型调用需要明确确认费用。")
            old = self.jobs.get(run_id)
            if old and old[0].is_alive():
                raise ValueError("Run already active; pause before stepping")
            if run["mode"] == "llm" and gateway is None:
                gateway = self.model_gateway(run["metadata"].get("decision_call_limit", 180))
            prepared_runner = Runner(self.store, gateway=gateway, review_factory=self.review_factory)
            if run["mode"] == "llm":
                prepared_runner.validate_model_identity(run)
            cancel = threading.Event()
            def work():
                try:
                    prepared_runner.advance(
                        run_id, max_days=max_days, cancel=cancel, delay=0.12)
                except Exception:
                    # Runner preserves the failed state and error class in the archive.
                    pass
            thread = threading.Thread(target=work, daemon=True)
            self.jobs[run_id] = (thread, cancel)
            thread.start()

    def pause(self, run_id):
        with self.lock:
            job = self.jobs.get(run_id)
            if not job or not job[0].is_alive():
                raise ValueError("No local active run to pause")
            job[1].set()

    def close(self):
        with self.lock:
            jobs = list(self.jobs.values())
            for _, cancel in jobs:
                cancel.set()
        for thread, _ in jobs:
            if thread is not threading.current_thread():
                thread.join(timeout=5)


def make_server(store: Store, port: int = 8765, *, review_factory=None, decision_factory=None, config_path=None):
    manager, token = Manager(store, review_factory, decision_factory, config_path), secrets.token_urlsafe(32)
    web = Path(__file__).with_name("web")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def host_ok(self):
            port = self.server.server_address[1]
            return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def send(self, value, status=200):
            body = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self.host_ok():
                self.send({"error": "Invalid host"}, 403)
                return
            url = urlparse(self.path)
            try:
                if url.path == "/api/session":
                    presets = {name: scenario(name).to_dict() for name in ("baseline", "no-nets", "fishing-shock", "no-credit")}
                    self.send({"token": token, "world_presets": presets,
                               "automatic_review": manager.review_factory is not None,
                               "model_residents": manager.decision_factory is not None})
                elif url.path == "/api/runs":
                    self.send({"runs": store.list_runs()})
                elif url.path.startswith("/api/runs/"):
                    parts = url.path.strip("/").split("/")
                    if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "token-usage":
                        query = parse_qs(url.query)
                        filters = {key: query[key][0] for key in ("resident", "phase") if key in query}
                        for key in ("day", "page", "limit"):
                            if key in query: filters[key] = int(query[key][0])
                        self.send(store.decision_token_usage(parts[2], **filters))
                        return
                    elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "observer":
                        run_id = parts[2]
                        run = store.run(run_id)
                        requested = parse_qs(url.query).get("day", ["last"])[0]
                        day = None if requested == "last" else int(requested)
                        archive = store.statistics_archive(run_id, day)
                        selected = store.day(run_id, archive["days"][-1]["state"]["day"])
                        cutoff = selected["state"]["day"]
                        stats = build_statistics(ScenarioConfig.from_dict(run["config"]), archive, as_of_day=cutoff)
                        residents = selected["state"]["residents"]
                        plans = selected["plans"]
                        ids = list(residents)
                        sample_ids = ids if len(ids) <= 24 else [ids[(i * len(ids)) // 24] for i in range(24)]
                        samples = {rid: observer_resident(residents[rid], run["config"]["rules_version"]) for rid in sample_ids}
                        sample_plans = {rid: plans[rid] for rid in sample_ids if rid in plans}
                        groups = stats["daily"][-1]["planned_activity_counts"]
                        counts = {key: 0 for key in ("fish", "gather", "craft", "rest", "other")}
                        if groups is not None:
                            for key, value in groups.items():
                                counts[key if key in counts else "other"] += value
                        events = archive["events"]
                        last = archive["last_committed_day"]
                        run["day"] = last
                        final_view = cutoff == last
                        facts = store.review(run_id) if final_view else None
                        llm = store.latest_model_review(run_id) if final_view else None
                        if final_view and run["status"] in ("completed", "collapsed") and llm is None:
                            llm = ({"status": "pending", "mode": "llm", "summary": "世界已完成，正在准备自动复盘。"}
                                   if run["metadata"].get("automatic_review") else
                                   {"status": "unavailable", "mode": "llm", "error_detail": {
                                    "code": "no_automatic_review", "message": "该运行未启用自动模型复盘。"}})
                        self.send({"run": run, "state": {"day": cutoff, "residents": samples,
                                   "rules_version": run["config"]["rules_version"],
                                   "craft_projects": {rid: project for rid, project in selected["state"].get("craft_projects", {}).items() if rid in samples}},
                                   "credit": credit_projection(selected["state"]),
                                   "model_usage": store.model_usage(run_id),
                                   "intraday": intraday_projection(store, run, cutoff, last),
                                   "plans": sample_plans, "decisions": store.observer_decisions(run_id, cutoff, sample_ids),
                                   "population": {"total": len(ids), "sample_size": len(sample_ids),
                                                  "counts": counts if groups is not None else None,
                                                  "planned": sum(groups.values()) if groups is not None else None},
                                   "metrics": {"metrics": stats["totals"],
                                               "daily": {str(row["day"]): row for row in stats["daily"]}},
                                   "recent_events": events[-40:], "facts_report": facts, "llm_review": llm})
                        return
                    if len(parts) == 5 and parts[:2] == ["api", "runs"] and parts[3] == "residents":
                        run_id, resident_id = parts[2], unquote(parts[4])
                        requested = parse_qs(url.query).get("day", ["last"])[0]
                        day = None if requested == "last" else int(requested)
                        selected = store.day(run_id, day)
                        resident = selected["state"]["residents"].get(resident_id)
                        if resident is None:
                            raise KeyError("Unknown resident")
                        selected_day = selected["state"]["day"]
                        self.send({"run_id": run_id, "day": selected_day,
                                   "resident": observer_resident(resident, store.run(run_id)["config"]["rules_version"]),
                                   "craft_project": selected["state"].get("craft_projects", {}).get(resident_id),
                                   "credit": credit_projection(selected["state"], resident_id=resident_id),
                                   "plan": selected["plans"].get(resident_id),
                                   "decision": store.observer_decisions(run_id, selected_day, [resident_id]).get(resident_id)})
                        return
                    if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "statistics":
                        run_id = parts[2]
                        run = store.run(run_id)
                        query = parse_qs(url.query)
                        requested = query.get("day", ["last"])[0]
                        day = None if requested == "last" else int(requested)
                        archive = store.statistics_archive(run_id, day)
                        self.send(build_statistics(ScenarioConfig.from_dict(run["config"]), archive,
                                                   as_of_day=day))
                        return
                    run_id = parts[2]
                    run = store.run(run_id)
                    latest = store.day(run_id)
                    query = parse_qs(url.query)
                    requested = query.get("day", ["last"])[0]
                    day = None if requested == "last" else int(requested)
                    selected = store.day(run_id, day)
                    archive = store.archive(run_id)
                    cutoff = selected["state"]["day"]
                    events = [e for e in archive["events"] if e["day"] <= cutoff]
                    metrics = build_metrics(ScenarioConfig.from_dict(run["config"]), archive["days"][0]["state"], selected["state"], events)
                    run["day"] = latest["state"]["day"]
                    final_view = cutoff == latest["state"]["day"]
                    facts_report = store.review(run_id) if final_view else None
                    llm_review = store.latest_model_review(run_id) if final_view else None
                    if final_view and run["status"] in ("completed", "collapsed") and llm_review is None:
                        if run["metadata"].get("automatic_review"):
                            llm_review = {"status": "pending", "mode": "llm",
                                          "summary": "世界已完成，正在准备自动复盘。"}
                        else:
                            llm_review = {"status": "unavailable", "mode": "llm", "error_detail": {
                                "code": "no_automatic_review", "message": "该运行未启用自动模型复盘。"}}
                    sources = {d["resident_id"]: {"status": d["status"], "source": d.get("source"),
                               "failure_reason": (d.get("failure") or {}).get("reason")}
                               for d in archive["decisions"] if d["day"] == cutoff}
                    self.send({"run": run, "state": selected["state"], "plans": selected["plans"],
                               "decisions": sources,
                               "metrics": metrics, "recent_events": events[-40:],
                               "facts_report": facts_report, "llm_review": llm_review,
                               "review": llm_review or facts_report, "model_usage": store.model_usage(run_id)})
                else:
                    filename = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js",
                                "/review.js": "review.js", "/style.css": "style.css",
                                "/pixel-scene.js": "pixel-scene.js", "/statistics.html": "statistics.html",
                                "/statistics.js": "statistics.js", "/statistics.css": "statistics.css", "/usage.html": "usage.html", "/usage.js": "usage.js"}.get(url.path)
                    if filename is None:
                        self.send({"error": "Not found"}, 404)
                        return
                    body = (web / filename).read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", {"index.html":"text/html; charset=utf-8", "app.js":"text/javascript; charset=utf-8", "review.js":"text/javascript; charset=utf-8", "style.css":"text/css; charset=utf-8", "pixel-scene.js":"text/javascript; charset=utf-8", "statistics.html":"text/html; charset=utf-8", "statistics.js":"text/javascript; charset=utf-8", "statistics.css":"text/css; charset=utf-8", "usage.html":"text/html; charset=utf-8", "usage.js":"text/javascript; charset=utf-8"}[filename])
                    self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(body)
            except (KeyError, ValueError, OSError) as exc:
                self.send({"error": type(exc).__name__}, 400)

        def do_POST(self):
            if not self.host_ok() or not secrets.compare_digest(self.headers.get("X-Isleworks-Token", ""), token):
                self.send({"error": "Missing or invalid local session token"}, 403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384 or self.headers.get("Content-Type") != "application/json":
                    raise ValueError("Expected bounded JSON body")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("Expected object")
                parts = urlparse(self.path).path.strip("/").split("/")
                if parts == ["api", "runs"]:
                    allowed = {"scenario", "seed", "rules_version", "mode", "days", "max_calls", "allow_paid", "world_params"}
                    if set(body) - allowed or body.get("scenario", "baseline") not in ("baseline", "no-nets", "fishing-shock", "no-credit"):
                        raise ValueError("Invalid run request")
                    mode = body.get("mode", "rules")
                    if mode not in ("rules", "llm"):
                        raise ValueError("Invalid run mode")
                    if mode == "rules" and ("max_calls" in body or "allow_paid" in body):
                        raise ValueError("Model fields require llm mode")
                    days = body.get("days", 30)
                    if type(days) is not int or not 1 <= days <= 30:
                        raise ValueError("Invalid days")
                    max_calls = body.get("max_calls", 180)
                    if type(max_calls) is not int or not 1 <= max_calls <= 1800:
                        raise ValueError("Invalid max_calls")
                    allow_paid = body.get("allow_paid", False)
                    if mode == "llm" and allow_paid is not True:
                        raise ValueError("Model calls require explicit consent")
                    version = body.get("rules_version", "0.3.0")
                    if version != "0.3.0":
                        raise ValueError("旧版实验仅用于查看；请新建当前规则实验。")
                    overrides = body.get("world_params", {})
                    fields = {"initial_fish_units", "fishing_abundance_percent", "nets_enabled", "shock_enabled", "credit_enabled"}
                    if "world_params" in body and version != "0.3.0":
                        raise ValueError("世界参数配置仅支持新版本实验。")
                    if not isinstance(overrides, dict) or set(overrides) - fields:
                        raise ValueError("世界参数包含未知或无效字段。")
                    config = replace(scenario(body.get("scenario", "baseline"), version), days=days, **overrides)
                    gateway = None
                    if mode == "llm":
                        # Configuration is checked synchronously, before archiving a run.
                        gateway = manager.model_gateway(max_calls)
                    runner = Runner(store, gateway=gateway, review_factory=manager.review_factory, config_path=manager.config_path)
                    run_id = runner.create(config, seed=body.get("seed", 42), mode=mode,
                                           review_enabled=manager.review_factory is not None)
                    manager.launch(run_id, gateway=gateway, allow_paid=allow_paid)
                elif len(parts) == 4 and parts[:2] == ["api", "runs"]:
                    run_id = parts[2]
                    run = store.run(run_id)
                    if run["mode"] == "rules" and body:
                        raise ValueError("Unexpected fields")
                    if parts[3] == "pause":
                        if body:
                            raise ValueError("Unexpected fields")
                        manager.pause(run_id)
                    elif parts[3] in ("resume", "step"):
                        if run["mode"] == "llm" and body.get("allow_paid") is not True:
                            raise ValueError("Model calls require explicit consent")
                        if run["mode"] == "llm" and set(body) != {"allow_paid"}:
                            raise ValueError("Expected allow_paid")
                        if run["mode"] == "rules" and body:
                            raise ValueError("Unexpected fields")
                        manager.launch(run_id, max_days=1 if parts[3] == "step" else None,
                                       allow_paid=body.get("allow_paid", False))
                    else:
                        raise ValueError("Unknown command")
                else:
                    raise ValueError("Unknown command")
                self.send({"run_id": run_id, "status": store.run(run_id)["status"], "run": store.run(run_id)})
            except (ValueError, KeyError, RuntimeError) as exc:
                self.send({"error": str(exc)}, 409)

    class ObserverServer(ThreadingHTTPServer):
        def server_close(self):
            manager.close()
            super().server_close()

    return ObserverServer(("127.0.0.1", port), Handler)


def serve(store, port=8765, *, automatic_review=True, config_path=None):
    from isleworks.runtime_config import load_runtime_config
    settings = load_runtime_config(config_path)
    print(f"居民决策配置：{settings['source']}；有效期 {settings['decision_reuse']['labor_valid_days']} 日", flush=True)
    server = make_server(store, port, config_path=config_path,
                         review_factory=configured_review_gateway if automatic_review else None,
                         decision_factory=configured_decision_gateway)
    print(f"Isleworks observer: http://127.0.0.1:{server.server_address[1]}", flush=True)
    print("自动模型复盘：开启，每轮最多两次请求。" if automatic_review else "自动模型复盘：关闭，仅生成事实报告。", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
