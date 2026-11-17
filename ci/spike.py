"""One diagnostic run inside Actions: can pinned OpenMinion plus the chosen model
drive blockchain.inspect on chain 4485770?

Prints the tool inventory, one direct tool request, one model turn with an
explicit tool allowlist, the tool calls the model made, and timings.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wif import omconfig  # noqa: E402
from wif import omtrace  # noqa: E402

TX = "0x8b31a892c3a06b261516f6a6b370132415798827a2d6fb8b4129064b06fb0211"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", default="local")
    parser.add_argument("--model", default=None)
    parser.add_argument("--work", default=os.environ.get("RUNNER_TEMP", "/tmp") + "/wif")
    args = parser.parse_args()

    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    os.environ["OPENMINION_HOME"] = str(work / "home")
    os.environ["OPENMINION_DATA_ROOT"] = str(work / "data")
    os.environ["OPENMINION_NO_UPDATE_CHECK"] = "1"
    config_path, settings = omconfig.build(args.provider, args.model, work)

    from openminion import Agent, APIRuntime, ProviderError, __version__

    print("openminion", __version__)
    runtime = APIRuntime.from_config_path(str(config_path))
    try:
        inventory = runtime.tool_inventory_report()
        names = sorted(str(row.get("name") or row.get("tool") or row) for row in inventory)
        print("tool inventory:", len(names))
        print(json.dumps(names))
        for name in ("blockchain.inspect", "blockchain.debug"):
            schema = runtime.tool_schema_report(tool_name=name)
            print(name, "schema bytes", len(json.dumps(schema or {})))

        from openminion.api.operations import execute_tool_run

        started = time.monotonic()
        status, payload, session_id = execute_tool_run(
            runtime=runtime,
            tool_name="blockchain.inspect",
            arguments={"action": "receipt", "transaction_hash": TX},
            request_id="spike-direct-1",
            channel="api",
            target="spike",
            requested_session_id="spike-direct",
        )
        print("direct tool request", status, round(time.monotonic() - started, 2), "s")
        print(json.dumps(payload, default=str)[:3000])
    finally:
        runtime.close()

    instructions = (
        "You inspect one failed transaction on the configured EVM blockchain. "
        "Call blockchain.inspect with action receipt for the hash you are given, "
        "then answer in one sentence with the receipt status and gas used."
    )
    started = time.monotonic()
    try:
        with Agent(
            config_path=str(config_path),
            instructions=instructions,
            tools=["blockchain.inspect", "blockchain.debug"],
            session_id="spike-model",
        ) as agent:
            result = agent.run(f"Transaction hash: {TX}", timeout_seconds=900)
    except ProviderError as exc:
        print("provider error", exc.code, exc.message)
        return 1
    elapsed = time.monotonic() - started
    print("model turn seconds", round(elapsed, 1))
    print("model text:", (result.text or "")[:2000])
    print("metadata keys:", sorted((result.metadata or {}).keys()))
    print("stats:", json.dumps(result.stats or {}, default=str)[:2000])
    calls = omtrace.tool_results(Path(os.environ["OPENMINION_DATA_ROOT"]))
    print("tool results recorded:", len(calls))
    for call in calls:
        print(json.dumps(call, default=str)[:1500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
