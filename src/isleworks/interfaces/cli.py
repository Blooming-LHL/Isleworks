"""Resident model requests are explicit; terminal runs get a bounded automatic review."""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from dataclasses import replace
from pathlib import Path

from isleworks.config import configured_review_gateway, deepseek_settings, resolve_chat_endpoint
from isleworks.domain import ScenarioConfig
from isleworks.llm import ModelGateway
from isleworks.runner import Runner
from isleworks.storage import Store


def scenario(value: str, rules_version: str = "0.3.0") -> ScenarioConfig:
    if rules_version not in ("0.2.0", "0.3.0"):
        raise ValueError("Unsupported rules version")
    factory = ScenarioConfig if rules_version == "0.3.0" else ScenarioConfig.v02
    if value == "baseline":
        return factory()
    if value == "no-nets":
        return factory(name=value, nets_enabled=False)
    if value == "fishing-shock":
        return factory(name=value, shock_enabled=True)
    if value == "no-credit":
        if rules_version not in ("0.2.0", "0.3.0"):
            raise ValueError("Credit comparison requires rules 0.2.0")
        return factory(name=value, credit_enabled=False)
    config = ScenarioConfig.from_dict(json.loads(Path(value).read_text(encoding="utf-8")))
    if config.rules_version == "0.1.0":
        raise ValueError("0.1.0 配置仅支持历史归档只读查看，不支持新建运行")
    return config


def gateway(args, limit=1800):
    if not args.allow_paid:
        raise ValueError("Model calls require --allow-paid and an explicitly configured DEEPSEEK_API_KEY")
    settings = deepseek_settings()
    key = settings["DEEPSEEK_API_KEY"]
    if not key:
        raise ValueError("Set DEEPSEEK_API_KEY in local .env or environment; see .env.example")
    base_url = getattr(args, "base_url", None)
    legacy_endpoint = getattr(args, "endpoint", None)
    configured_url = settings.get("DEEPSEEK_BASE_URL", settings.get("DEEPSEEK_ENDPOINT", ""))
    endpoint = resolve_chat_endpoint(base_url if base_url is not None else
                                     legacy_endpoint if legacy_endpoint is not None else configured_url)
    model = args.model if args.model is not None else settings["DEEPSEEK_MODEL"]
    return ModelGateway(endpoint, model, key, max_calls=min(args.max_calls, limit),
                        decision_mode=getattr(args, "decision_output", "tool_strict"),
                        thinking=False if urllib.parse.urlparse(endpoint).hostname == "api.deepseek.com" else None)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="isleworks", description="A small, auditable island economy")
    parser.add_argument("--db", default="runs/isleworks.sqlite3", help="Local SQLite archive")
    parser.add_argument("--config", default=None, help="Resident settings TOML (default: project root config.toml)")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Start a new economic experiment")
    run.add_argument("--scenario", default=None, help="baseline, no-nets, fishing-shock, no-credit or a versioned JSON file")
    run.add_argument("--rules-version", choices=("0.3.0",), default="0.3.0",
                     help="Rules for named scenarios; new runs default to 0.3.0")
    run.add_argument("--use-adopted", action="store_true", help="Use the previously registered/adopted config explicitly")
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--days", type=int, default=None, help="Short development run (1-30 days)")
    run.add_argument("--mode", choices=("rules", "llm"), default="rules")
    run.add_argument("--no-llm-review", action="store_true", help="Keep only the automatic facts report")
    resume = sub.add_parser("resume", help="Continue a paused run from its committed day")
    resume.add_argument("run_id")
    report = sub.add_parser("review", help="Read an offline report or explicitly request LLM review")
    report.add_argument("run_id")
    report.add_argument("--mode", choices=("rules", "llm"), default="rules")
    for item in (run, resume, report):
        item.add_argument("--allow-paid", action="store_true")
        urls = item.add_mutually_exclusive_group()
        urls.add_argument("--base-url", default=None, help="Override DEEPSEEK_BASE_URL from environment or .env")
        urls.add_argument("--endpoint", default=None, help="Legacy full endpoint override")
        item.add_argument("--model", default=None, help="Override DEEPSEEK_MODEL (default: deepseek-flash)")
        item.add_argument("--max-calls", type=int, default=180)
        item.add_argument("--decision-output", choices=("tool_strict", "json_object"),
                          default="tool_strict", help="Advanced comparison override; new decisions default to strict tools")
    for command in ("show", "replay", "screen"):
        sub.add_parser(command).add_argument("run_id")
    diagnose = sub.add_parser("diagnose", help="Inspect recorded failure reasons without model calls")
    diagnose.add_argument("run_id")
    diagnose.add_argument("--include-response", action="store_true",
                          help="Include bounded, redacted failed-response excerpts")
    usage = sub.add_parser("tokens", help="Rank resident decisions by provider-reported token usage (offline)")
    usage.add_argument("run_id")
    usage.add_argument("--resident", default=None)
    usage.add_argument("--day", type=int, default=None)
    usage.add_argument("--phase", default=None)
    usage.add_argument("--page", type=int, default=1)
    usage.add_argument("--limit", type=int, default=25)
    sub.add_parser("list")
    serve = sub.add_parser("serve", help="Local observer; rule residents plus automatic model review")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--no-llm-review", action="store_true", help="Disable model review for newly launched runs")
    # Accept the same option before the command or after run/serve.
    for command in (run, serve):
        command.add_argument("--config", default=argparse.SUPPRESS,
                             help="Resident settings TOML; frozen for each new run")
    args = parser.parse_args(argv)
    try:
        store = Store(args.db)
        if args.command == "serve":
            from isleworks.interfaces.server import serve as start_server
            start_server(store, args.port, automatic_review=not args.no_llm_review, config_path=args.config)
            return
        review_factory = None if getattr(args, "no_llm_review", False) else lambda: configured_review_gateway(
            endpoint=getattr(args, "endpoint", None) or getattr(args, "base_url", None),
            model=getattr(args, "model", None))
        runner = Runner(store, review_factory=review_factory, config_path=args.config)
        if args.command == "run":
            if args.mode == "llm":
                runner.gateway = gateway(args)
            if args.use_adopted and args.scenario:
                raise ValueError("Choose --scenario or --use-adopted")
            config = store.adopted_config() if args.use_adopted else scenario(args.scenario or "baseline", args.rules_version)
            if config.rules_version == "0.1.0":
                raise ValueError("已采纳的 0.1.0 配置仅支持历史归档只读查看，请选择 0.3.0 新建运行")
            if args.days is not None:
                config = replace(config, days=args.days)
            run_id = runner.create(config, seed=args.seed, mode=args.mode,
                                   review_enabled=not args.no_llm_review)
            runtime = store.run(run_id)["metadata"].get("resident_runtime")
            if runtime:
                print(f"Resident config: {runtime['source']}; labor validity: {runtime['decision_reuse']['labor_valid_days']} days", file=sys.stderr, flush=True)
            print(f"Run: {run_id}", flush=True)
            result = runner.advance(run_id)
            output = {"run_id": run_id, "status": result["status"], "metrics": runner.metrics(run_id),
                      "model_usage": store.model_usage(run_id),
                      "facts_report": store.review(run_id),
                      "llm_review": store.latest_model_review(run_id),
                      "review": store.latest_model_review(run_id) or store.review(run_id)}
        elif args.command == "resume":
            if store.run(args.run_id)["mode"] == "llm":
                runner.gateway = gateway(args)
            output = runner.advance(args.run_id)
        elif args.command == "tokens":
            output = store.decision_token_usage(args.run_id, resident=args.resident, day=args.day,
                                               phase=args.phase, page=args.page, limit=args.limit)
        elif args.command == "list":
            output = store.list_runs()
        elif args.command == "show":
            output = {"run": store.run(args.run_id), "day": store.day(args.run_id), "metrics": runner.metrics(args.run_id)}
        elif args.command == "replay":
            output = runner.replay(args.run_id)
        elif args.command == "diagnose":
            output = runner.diagnostics(args.run_id, include_response=args.include_response)
        elif args.command == "review":
            if args.mode == "llm" and store.run(args.run_id)["config"].get("rules_version") == "0.1.0":
                raise ValueError("0.1.0 历史归档只支持事实报告，不支持模型复盘")
            output = runner.summarize(args.run_id, gateway(args, 2) if args.mode == "llm" else None)
        else:
            output = runner.screen(args.run_id)
        print(json.dumps(output, ensure_ascii=False, indent=2))
    except KeyboardInterrupt:
        print("Interrupted. Inspect the archive before resuming; uncertain model requests are never silently repeated.")
    except (ValueError, KeyError, RuntimeError, OSError) as exc:
        parser.exit(2, f"{type(exc).__name__}: {exc}\n")
