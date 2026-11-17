"""Command line: ``python -m wif explain`` (runs inside the Actions job).

Finds failed transactions on chain 4485770 (given hashes, or a scan back from
the head), collects facts through OpenMinion's tools, classifies them, runs a
model turn per failure, and writes typed reports plus a run summary.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import omconfig, pipeline, schema
from .chain import Explorer, Rpc
from .registry import load as load_registry
from .report import build_report, to_markdown

EXPLORER = "https://explorer.cortensor.network"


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
    work = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "wif"
    work.mkdir(parents=True, exist_ok=True)
    data_root = work / "data"
    os.environ["OPENMINION_HOME"] = str(work / "home")
    os.environ["OPENMINION_DATA_ROOT"] = str(data_root)
    os.environ["OPENMINION_NO_UPDATE_CHECK"] = "1"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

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

    config_path, settings = omconfig.build(args.provider, args.model or None, work, model_timeout=int(args.model_timeout))
    from .agent import RuntimeGateway, model_turn

    gateway = RuntimeGateway(config_path)
    reports, problems = [], []
    try:
        for index, tx_hash in enumerate(hashes):
            print(f"--- {tx_hash}")
            try:
                facts, verdict = pipeline.collect(
                    tx_hash, gateway=gateway, registry=registry, chain_id=omconfig.CORTENSOR_CHAIN_ID,
                    rpc=rpc, explorer=explorer, head=head,
                )
            except pipeline.CollectError as exc:
                problems.append(f"{tx_hash}: {exc}")
                print("collect failed:", exc)
                continue
            model_verdict, model_error, seconds, model_calls, outside = (None, None, None, [], [])
            if not args.no_model:
                model_verdict, model_error, seconds, model_calls, outside = model_turn(
                    config_path, facts, verdict, data_root=data_root,
                    session_id=f"wif-{tx_hash[2:14]}-{index}", timeout_seconds=args.model_timeout,
                )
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
    finally:
        gateway.close()

    kill = kill_check(reports)
    summary = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "chain_id": omconfig.CORTENSOR_CHAIN_ID,
        "head": head,
        "scan": scan,
        "provider": settings["provider"],
        "model": args.model_label or settings["model"],
        "reports": len(reports),
        "by_class": _count(r["cause"]["class"] for r in reports),
        "written_by_model": sum(1 for r in reports if r["written_by"]["mode"] == "model"),
        "problems": problems,
        "kill_check": kill,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    print("SUMMARY " + json.dumps(summary))
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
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

    Only model tool calls that worked count. The model turn forces its first call
    (``blockchain.inspect``), so calls after the first are reported separately as chosen by the model.
    """
    best = None
    for report in reports:
        tools = report["evidence"]["tool_calls"]
        pipeline_inspect = any(t["by"] == "pipeline" and t["tool"] == "blockchain.inspect" and t["ok"] for t in tools)
        pipeline_debug = any(t["by"] == "pipeline" and t["tool"] == "blockchain.debug" and t["ok"] for t in tools)
        model_tools = [t for t in tools if t["by"] == "model"]
        chosen = model_tools[1:] if forced_first else model_tools
        ok_calls = sum(1 for t in model_tools if t["ok"])
        chosen_ok = sum(1 for t in chosen if t["ok"])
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
    ok_calls = sum(1 for t in calls if t["ok"])
    return {
        "status": "fail",
        "reason": (f"modes {modes}, model tool calls {len(calls)} ({ok_calls} worked), "
                   f"first model error: {errors[0] if errors else None}"),
        "model_calls_ok": ok_calls,
        "model_calls_chosen_ok": 0,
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
    run.add_argument("--no-model", action="store_true")
    run.add_argument("--require-model", action="store_true",
                     help="exit 1 unless the kill check passes (a model-written report with working tool calls)")
    run.add_argument("--out", default="reports")
    args = parser.parse_args(argv)
    if args.command == "explain":
        return explain(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
