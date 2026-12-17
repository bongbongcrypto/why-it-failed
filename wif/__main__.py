"""Command line, run inside Actions jobs.

``python -m wif explain`` finds failed transactions on chain 4485770 (given hashes, or a scan back
from the head), collects facts through OpenMinion's tools, classifies them, runs a model turn per
failure, and writes typed reports plus a run summary.

``python -m wif archive`` copies the reports of one finished explain run, read from that run's own
log, into the data branch checkout (``wif/archive.py``). It needs no model, key or OpenMinion.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import logmark, omconfig, pipeline, schema
from .chain import Explorer, Rpc
from .registry import load as load_registry
from .report import build_report, to_markdown

EXPLORER = "https://explorer.cortensor.network"


def run_facts() -> dict:
    """Which Actions run this is, from the runner's own environment (empty outside Actions)."""
    server = os.environ.get("GITHUB_SERVER_URL", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    return {
        "id": run_id or None,
        "attempt": os.environ.get("GITHUB_RUN_ATTEMPT") or None,
        "sha": os.environ.get("GITHUB_SHA") or None,
        "event": os.environ.get("GITHUB_EVENT_NAME") or None,
        "url": f"{server}/{repo}/actions/runs/{run_id}" if server and repo and run_id else None,
    }


def _hashes(text: str) -> list[str]:
    out = []
    for piece in (text or "").replace("\n", ",").split(","):
        piece = piece.strip().lower()
        if not piece:
            continue
        if not (piece.startswith("0x") and len(piece) == 66 and all(c in "0123456789abcdef" for c in piece[2:])):
            raise SystemExit(f"not a transaction hash: {piece[:80]!r}")
        out.append(piece)
    return out


def explain(args: argparse.Namespace) -> int:
    # Drawn before anything is read from the chain: see wif/logmark.py.
    nonce = logmark.new_nonce()
    print(logmark.nonce_line(nonce), flush=True)
    work = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "wif"
    work.mkdir(parents=True, exist_ok=True)
    data_root = work / "data"
    os.environ["OPENMINION_HOME"] = str(work / "home")
    os.environ["OPENMINION_DATA_ROOT"] = str(data_root)
    os.environ["OPENMINION_NO_UPDATE_CHECK"] = "1"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    from .agent import FORMAT_TIMEOUT_SECONDS, RuntimeGateway, model_turn

    format_timeout = args.format_timeout if args.format_timeout else FORMAT_TIMEOUT_SECONDS
    too_long = model_budget_problem(no_model=args.no_model, max_failures=args.max_failures,
                                    model_timeout=args.model_timeout, format_timeout=format_timeout)
    if too_long:
        raise SystemExit(too_long)

    rpc = Rpc(omconfig.CORTENSOR_RPC)
    if rpc.chain_id() != omconfig.CORTENSOR_CHAIN_ID:
        raise SystemExit("RPC is not chain 4485770")
    head = rpc.head()
    explorer = Explorer(EXPLORER)
    registry = load_registry()

    hashes = _hashes(args.tx_hashes or os.environ.get("INPUT_TX_HASHES", ""))
    scan = None
    if not hashes:
        receipts, scan = pipeline_scan(rpc, head, args.lookback_blocks, args.max_failures)
        hashes = [r["transactionHash"].lower() for r in receipts]
    hashes = hashes[: args.max_failures]
    print(f"head {head}; {len(hashes)} failed transactions to explain; scan {scan}")
    # Read every call trace now: the RPC keeps the state for 10 to 30 minutes, and the model turns
    # below can take longer than that for the later transactions.
    early = {tx_hash: pipeline.read_trace(rpc, tx_hash, registry) for tx_hash in hashes}
    print("traces:", {tx_hash[:10]: part["state"] for tx_hash, (_, part) in early.items()})

    config_path, settings = omconfig.build(args.provider, args.model or None, work, model_timeout=int(args.model_timeout))
    gateway = RuntimeGateway(config_path)
    reports, problems = [], []
    printed = 0

    def print_records(tx_hash: str, records: list[dict]) -> None:
        for record in records:
            print(logmark.line("RECORD", nonce, {"tx_hash": tx_hash, **record}))

    try:
        # Every failure's facts (the block N-1 re-simulation included) are collected before any model
        # turn, for the same reason as the traces above: the state window is shorter than the turns.
        collected = []
        for index, tx_hash in enumerate(hashes):
            print(f"--- {tx_hash}")
            try:
                facts, verdict = pipeline.collect(
                    tx_hash, gateway=gateway, registry=registry, chain_id=omconfig.CORTENSOR_CHAIN_ID,
                    rpc=rpc, explorer=explorer,
                    raw_transaction=early[tx_hash][0], call_trace=early[tx_hash][1],
                )
            except pipeline.CollectError as exc:
                problems.append(f"{tx_hash}: {exc}")
                print("collect failed:", exc)
                continue
            finally:
                print_records(tx_hash, gateway.records[printed:])
                printed = len(gateway.records)
            collected.append((index, tx_hash, facts, verdict))
        for index, tx_hash, facts, verdict in collected:
            print(f"--- model turn {tx_hash}")
            model_verdict, model_error, seconds, model_calls, outside = (None, None, None, [], [])
            if not args.no_model:
                stored: list[dict] = []
                model_verdict, model_error, seconds, model_calls, outside = model_turn(
                    config_path, facts, verdict, data_root=data_root,
                    session_id=f"wif-{tx_hash[2:14]}-{index}", timeout_seconds=args.model_timeout,
                    format_timeout_seconds=format_timeout, record=stored,
                )
                print_records(tx_hash, stored)
            if outside:
                problems.append(f"{tx_hash}: model called tools outside the allowlist: {sorted(set(outside))}")
            facts.tool_calls.extend(model_calls)
            report = build_report(
                facts, verdict, model=model_verdict, model_error=model_error,
                provider=None if args.no_model else settings["provider"],
                model_name=None if args.no_model else (args.model_label or settings["model"]),
                model_seconds=seconds,
            )
            errors = schema.validate(report)
            if errors:
                problems.append(f"{tx_hash}: schema errors {errors[:3]}")
            reports.append(report)
            (out / f"{tx_hash}.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
            print(json.dumps(report, indent=1))
            for marked in logmark.lines("REPORT", nonce, report):
                print(marked)
    finally:
        gateway.close()

    kill = kill_check(reports)
    summary = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run": run_facts(),
        "chain_id": omconfig.CORTENSOR_CHAIN_ID,
        "head": head,
        "scan": scan,
        "provider": settings["provider"],
        "model": args.model_label or settings["model"],
        "no_model": bool(args.no_model),
        "reports": len(reports),
        "tx_hashes": [r["tx_hash"] for r in reports],
        "by_class": _count(r["cause"]["class"] for r in reports),
        "written_by_model": sum(1 for r in reports if r["written_by"]["mode"] == "model"),
        "problems": problems,
        "kill_check": kill,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    print("SUMMARY " + json.dumps(summary))
    for marked in logmark.lines("SUMMARY", nonce, summary):
        print(marked)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        # errors="replace": chain text that is not valid UTF-8 (a lone surrogate) must not fail the run.
        with open(step_summary, "a", encoding="utf-8", errors="replace") as handle:
            handle.write(f"## Why It Failed: {len(reports)} reports\n\n")
            handle.write(f"Kill check: **{kill['status']}** ({kill['reason']})\n\n")
            for report in reports:
                handle.write(to_markdown(report) + "\n")
    if problems:
        print("PROBLEMS", problems)
    code = exit_code(reports, problems, kill, require_model=args.require_model)
    if code and args.require_model and kill["status"] != "pass":
        print(f"kill check failed and --require-model is set: {kill['reason']}")
    return code


# explain.yml gives the job 90 minutes; setup takes about 5 and the rest is margin. The model turns
# must end on their own timeouts inside this, or the job is killed before any report is written.
JOB_MODEL_BUDGET_SECONDS = 4500


def model_budget_problem(*, no_model: bool, max_failures: int, model_timeout: float, format_timeout: float) -> str | None:
    """Why the requested model time cannot fit the job, or None if it can (worst case: every failure
    uses its whole turn and its whole format pass)."""
    if no_model:
        return None
    worst = max_failures * (model_timeout + format_timeout)
    if worst > JOB_MODEL_BUDGET_SECONDS:
        return (f"{max_failures} failure(s) x ({model_timeout:.0f} s turn + {format_timeout:.0f} s format pass) = "
                f"{worst:.0f} s, over the job's {JOB_MODEL_BUDGET_SECONDS} s model budget; lower model_timeout or max_failures")
    return None


def exit_code(reports: list[dict], problems: list[str], kill: dict, *, require_model: bool) -> int:
    """Red when there is no report, a report breaks the schema, the model called a tool outside the
    allowlist, or a model-written report was required (the kill-check run) and none passed."""
    if not reports:
        return 1
    if any("schema errors" in p or "outside the allowlist" in p for p in problems):
        return 1
    if require_model and kill.get("status") != "pass":
        return 1
    return 0


def kill_check(reports: list[dict], forced_first: bool = True) -> dict:
    """Plan section 11: one real failure on 4485770 turned into a typed report by a model turn,
    with the pipeline's blockchain.inspect and blockchain.debug requests on the explicit path.

    Only model tool calls that worked count. The model turn asks for its first call to be forced
    (``blockchain.inspect``), so with a hosted provider the calls after the first are reported separately
    as chosen by the model. The runner's llama.cpp server drops the object form of ``tool_choice``, so on
    provider ``local`` nothing is forced and every call counts as chosen.
    """

    def split(report: dict) -> tuple[int, int]:
        model_tools = [t for t in report["evidence"]["tool_calls"] if t["by"] == "model"]
        forced = forced_first and report["written_by"]["provider"] != "local"
        chosen = model_tools[1:] if forced else model_tools
        return sum(1 for t in model_tools if t["ok"]), sum(1 for t in chosen if t["ok"])

    best = None
    for report in reports:
        tools = report["evidence"]["tool_calls"]
        pipeline_inspect = any(t["by"] == "pipeline" and t["tool"] == "blockchain.inspect" and t["ok"] for t in tools)
        pipeline_debug = any(t["by"] == "pipeline" and t["tool"] == "blockchain.debug" and t["ok"] for t in tools)
        ok_calls, chosen_ok = split(report)
        if report["written_by"]["mode"] == "model" and pipeline_inspect and pipeline_debug and ok_calls:
            result = {
                "status": "pass",
                "reason": (f"{report['tx_hash']} written by a model turn with {ok_calls} working tool call(s) "
                           f"({ok_calls - chosen_ok} forced, {chosen_ok} chosen by the model)"),
                "model_calls_ok": ok_calls,
                "model_calls_chosen_ok": chosen_ok,
            }
            if best is None or chosen_ok > best["model_calls_chosen_ok"]:
                best = result
    if best is not None:
        return best
    if not reports:
        return {"status": "fail", "reason": "no report", "model_calls_ok": 0, "model_calls_chosen_ok": 0}
    modes = _count(r["written_by"]["mode"] for r in reports)
    errors = [r["written_by"]["model_error"] for r in reports if r["written_by"]["model_error"]]
    calls = [t for r in reports for t in r["evidence"]["tool_calls"] if t["by"] == "model"]
    counted = [split(r) for r in reports]
    return {
        "status": "fail",
        "reason": (f"modes {modes}, model tool calls {len(calls)} ({sum(c[0] for c in counted)} worked), "
                   f"first model error: {errors[0] if errors else None}"),
        "model_calls_ok": sum(c[0] for c in counted),
        "model_calls_chosen_ok": sum(c[1] for c in counted),
    }


def _count(values) -> dict:
    out: dict = {}
    for value in values:
        out[value] = out.get(value, 0) + 1
    return out


def pipeline_scan(rpc: Rpc, head: int, lookback: int, want: int):
    from .chain import scan_failures

    started = time.monotonic()
    receipts, stats = scan_failures(rpc, head=head, max_blocks=lookback, want=want)
    stats["seconds"] = round(time.monotonic() - started, 1)
    return receipts, stats


def archive(args: argparse.Namespace) -> int:
    from . import archive as store

    data = Path(args.data)
    data.mkdir(parents=True, exist_ok=True)
    if args.log_file or args.run_file:
        # Replay of a saved run (tests and reruns): {"run": ..., "job": ...} next to the job log.
        if not (args.log_file and args.run_file):
            raise SystemExit("--log-file and --run-file go together")
        saved = json.loads(Path(args.run_file).read_text(encoding="utf-8"))
        run, job = saved["run"], saved.get("job")
        log_text = Path(args.log_file).read_text(encoding="utf-8")
        rpc = None if args.no_rpc else Rpc(omconfig.CORTENSOR_RPC)
        try:
            outcome = store.archive_run(data_dir=data, run=run, job=job, log_text=log_text, rpc=rpc)
        except store.ArchiveError as exc:
            print(f"not archived: {exc}")
            return 1
        print(json.dumps(outcome, indent=1))
        return 0

    token, repo = os.environ.get("TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repo:
        raise SystemExit("archive needs TOKEN and GITHUB_REPOSITORY")
    github = store.GitHub(repo, token)
    rpc = None if args.no_rpc else Rpc(omconfig.CORTENSOR_RPC)
    skipped_path = data / "skipped.json"
    skipped = json.loads(skipped_path.read_text(encoding="utf-8")).get("runs", []) if skipped_path.is_file() else []

    def one(run_id: str) -> bool:
        run: dict = {}
        try:
            run, job, log_text = store.explain_run(github, run_id)
            outcome = store.archive_run(data_dir=data, run=run, job=job, log_text=log_text, rpc=rpc)
        except store.ArchiveError as exc:
            print(f"not archived: run {run_id}: {exc}")
            if run.get("status") == "completed":
                # Refused for good (no marked summary, another run's summary): not fetched again.
                skipped.append({"run_id": str(run_id), "attempt": str(run.get("run_attempt")), "reason": str(exc)[:300]})
            return False
        print(f"run {run_id}:", json.dumps(outcome, indent=1))
        return True

    code = 0
    done: set[str] = set()
    if args.run_id:
        done.add(str(args.run_id))
        code = 0 if one(str(args.run_id)) else 1
    if args.catch_up:
        ledger = json.loads((data / "runs.json").read_text(encoding="utf-8")) if (data / "runs.json").is_file() else {}
        for run_id in store.missing_runs(github, ledger, limit=args.catch_up, skipped=skipped):
            if run_id not in done:
                done.add(run_id)
                one(run_id)
    if skipped:
        skipped_path.write_text(json.dumps({"schema": "why-it-failed/skipped-runs/v1", "runs": skipped[-200:]},
                                           indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wif")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("explain")
    run.add_argument("--provider", default="local", choices=sorted(omconfig.PROVIDERS))
    run.add_argument("--model", default="")
    run.add_argument("--model-label", default="")
    run.add_argument("--tx-hashes", default="")
    run.add_argument("--max-failures", type=int, default=2)
    run.add_argument("--lookback-blocks", type=int, default=20000)
    run.add_argument("--model-timeout", type=float, default=900)
    run.add_argument("--format-timeout", type=float, default=None,
                     help="seconds for the format pass, which has its own budget (default 900)")
    run.add_argument("--no-model", action="store_true")
    run.add_argument("--require-model", action="store_true",
                     help="exit 1 unless the kill check passes (a model-written report with working tool calls)")
    run.add_argument("--out", default="reports")
    keep = sub.add_parser("archive")
    keep.add_argument("--run-id", default="")
    keep.add_argument("--data", required=True, help="checkout of the data branch")
    keep.add_argument("--log-file", default="")
    keep.add_argument("--run-file", default="")
    keep.add_argument("--no-rpc", action="store_true", help="leave block times unknown")
    keep.add_argument("--catch-up", type=int, default=0,
                      help="also archive up to N of the latest finished explain runs the ledger lacks")
    args = parser.parse_args(argv)
    if args.command == "explain":
        return explain(args)
    if args.command == "archive":
        return archive(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
