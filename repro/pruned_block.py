"""BB-1: ``blockchain.debug`` ``simulate_call`` gives one answer for two different problems.

Asks OpenMinion's own tool for the same harmless call three times, with no model and no key:

1. at a recent block, through the chain's public RPC: the control, it must succeed;
2. at a block whose state the RPC no longer keeps: the RPC is up and says so;
3. through an address where no RPC listens: a real outage.

It also prints what the RPC itself says about the old block. Exit code 0 means the problem reproduced: 2 and 3
carry the same error code and the same details, so a caller cannot tell them apart.

Run (Linux x86_64, CPython 3.12):
    bash ci/install-openminion.sh ci/openminion-0.1.27.lock.txt
    .venv/bin/python repro/pruned_block.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

RPC = "https://mainnet1-rpc.cortensor.org"
CHAIN_ID = 4485770
NOBODY = "0x0000000000000000000000000000000000000001"
BLOCKS_BACK = 20000  # the RPC kept 326 to 653 blocks when measured on 2026-12-17


def rpc(method: str, params: list) -> dict:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(RPC, body, {"content-type": "application/json", "user-agent": "repro/1"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def write_config(home: Path, rpc_url: str) -> Path:
    """``openminion setup`` writes the config; only the blockchain network and policy are added."""
    env = {**os.environ, "OPENMINION_HOME": str(home), "OPENMINION_NO_UPDATE_CHECK": "1",
           "OPENAI_COMPATIBLE_API_KEY": "unused-no-model-call"}
    command = [sys.executable, "-m", "openminion", "setup", "--provider", "custom-openai-compatible",
               "--model", "unused", "--base-url", "http://127.0.0.1:8080/v1", "--no-chat"]
    subprocess.run(command, env=env, check=True, capture_output=True, text=True, timeout=300)
    path = next(home.rglob("agents.json"))
    config = json.loads(path.read_text(encoding="utf-8"))
    config.setdefault("runtime", {}).setdefault("tools", {})["blockchain"] = {
        "enabled": True, "rpc_url": rpc_url, "chain_id": CHAIN_ID, "writes_enabled": False}
    config["action_policy"] = {"mode": "auto", "default_action": "require_confirm",
                               "allow_read_only_without_prompt": True}
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def simulate(home: Path, rpc_url: str, block: int) -> dict:
    from openminion import APIRuntime
    from openminion.api.operations import execute_tool_run

    os.environ.update(OPENMINION_HOME=str(home), OPENAI_COMPATIBLE_API_KEY="unused-no-model-call")
    runtime = APIRuntime.from_config_path(str(write_config(home, rpc_url)))
    try:
        _, payload, _ = execute_tool_run(
            runtime=runtime, tool_name="blockchain.debug", request_id="repro", channel="api", target="repro",
            requested_session_id="repro",
            arguments={"action": "simulate_call", "from_address": NOBODY, "to_address": NOBODY, "data": "0x",
                       "value_wei": "0", "block_identifier": str(block)})
    finally:
        runtime.close()
    return payload.get("tool") or payload


def main() -> int:
    import openminion

    head = int(rpc("eth_blockNumber", [])["result"], 16)
    old = head - BLOCKS_BACK
    print("openminion", openminion.__version__, "| head", head, "| old block", old)
    print("RPC itself, old block:", json.dumps(rpc("eth_getBalance", [NOBODY, hex(old)])))
    answers = {}
    for label, url, block in (("recent block", RPC, head - 5), ("old block", RPC, old),
                              ("no RPC there", "http://127.0.0.1:9", head - 5)):
        with tempfile.TemporaryDirectory() as folder:
            tool = simulate(Path(folder), url, block)
        data = tool.get("data") or {}
        answers[label] = (tool.get("ok"), data.get("error_code"), json.dumps(data.get("details"), sort_keys=True))
        print(f"{label}: ok={tool.get('ok')} error_code={data.get('error_code')} details={data.get('details')}")
        print("  content:", str(tool.get("content"))[:300])
    control = answers["recent block"][0] is True
    same = answers["old block"][0] is False and answers["old block"] == answers["no RPC there"]
    print("control worked:", control, "| old block and outage look the same:", same)
    return 0 if control and same else 1


if __name__ == "__main__":
    sys.exit(main())
