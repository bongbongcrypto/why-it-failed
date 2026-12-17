"""Stand-ins for OpenMinion's blockchain tools and the RPC, answering from recorded fixtures.

Each fixture under tests/fixtures/cortensor/ was captured read-only from chain
4485770 on 2026-11-17: the transaction, its receipt, the explorer's decoded
revert, and two eth_call results (the block before the failure, and latest).
The fake tool answers carry the same shapes as blockchain.inspect and
blockchain.debug at OpenMinion 0.1.22 (tools/blockchain/runtime.py, debug.py),
after wif.agent.unwrap. tests/fixtures/openminion/ holds runtime answers
recorded in Actions (WIF_RECORD lines), checked against these shapes in
tests/test_recorded_tools.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from wif.abi import decode_revert
from wif.chain import RpcError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "cortensor"


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def all_fixture_names() -> list[str]:
    return sorted(p.stem for p in FIXTURES.glob("*.json"))


def _rpc_unavailable() -> dict[str, Any]:
    return {"ok": False, "state": "failed", "error": {"code": "RPC_UNAVAILABLE", "message": "Blockchain RPC operation failed.", "retryable": False, "details": {"operation": "simulate"}}}


def _from_eth_call(recorded: dict[str, Any]) -> dict[str, Any]:
    if recorded.get("ok"):
        return {"ok": True, "state": "succeeded", "action": "simulate_call", "data": {"return_data": recorded["result"]}}
    error = recorded["error"]
    if "missing trie node" in str(error.get("message", "")):
        return _rpc_unavailable()
    data = error.get("data")
    decoded = decode_revert(data)
    revert = {"kind": "standard_error", "reason": decoded.reason, "raw_data": data} if decoded.kind == "error_string" else {"kind": "unknown", "raw_data": data}
    return {"ok": False, "state": "failed", "error": {"code": "SIMULATION_REVERTED", "message": "Transaction simulation reverted.", "retryable": False, "details": {"stage": "debug", "revert": revert, "broadcast_attempted": False}}}


class FixtureGateway:
    def __init__(self, fixture: dict[str, Any], *, decode_with: Any = None) -> None:
        self.fixture = fixture
        self.decode_with = decode_with  # optional callable(function_abi, data) -> list of values
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool, args))
        tx, receipt = self.fixture["transaction"], self.fixture["receipt"]
        action = args.get("action")
        if tool == "blockchain.inspect" and action == "transaction":
            return {"ok": True, "state": "succeeded", "action": "transaction", "data": {
                "chain_id": self.fixture["chain_id"],
                "transaction_hash": tx["hash"],
                "from_address": tx["from"],
                "to_address": tx["to"],
                "value_wei": str(int(tx["value"], 16)),
                "input": tx["input"],
                "nonce": str(int(tx["nonce"], 16)),
                "block_number": str(int(tx["blockNumber"], 16)),
            }}
        if tool == "blockchain.inspect" and action == "receipt":
            status = int(receipt["status"], 16)
            return {"ok": True, "state": "succeeded", "action": "receipt", "data": {
                "chain_id": self.fixture["chain_id"],
                "transaction_hash": receipt["transactionHash"],
                "state": "succeeded" if status == 1 else "reverted",
                "block_number": str(int(receipt["blockNumber"], 16)),
                "status": status,
                "gas_used": str(int(receipt["gasUsed"], 16)),
                "effective_gas_price_wei": str(int(receipt["effectiveGasPrice"], 16)),
            }}
        if tool == "blockchain.debug" and action == "decode_calldata":
            if self.decode_with is None:
                return {"ok": False, "state": "failed", "error": {"code": "FEATURE_UNAVAILABLE", "message": "not recorded", "retryable": False, "details": {}}}
            # The shape unwrap() makes of the recorded runtime answer
            # (tests/fixtures/openminion/decode_calldata_0x8b31a892.json): the values sit in data.arguments.
            return {"ok": True, "state": "succeeded", "data": {
                "action": "decode_calldata",
                "arguments": self.decode_with(args["function_abi"], args["data"]),
                "function_signature": "",
                "state": "succeeded",
            }}
        if tool == "blockchain.debug" and action == "simulate_call":
            block = args["block_identifier"]
            if block == "latest":
                return _from_eth_call(self.fixture["eth_call_latest"])
            if block == str(int(tx["blockNumber"], 16) - 1):
                return _from_eth_call(self.fixture["eth_call_block_before"])
            return _rpc_unavailable()
        raise AssertionError(f"unexpected tool request {tool} {args}")


class FakeRpc:
    """Answers the pipeline's own reads: eth_getBalance at a pruned block reports missing state."""

    def __init__(self, fixture: dict[str, Any]) -> None:
        self.fixture = fixture

    def call(self, method: str, params: list[Any]) -> Any:
        if method == "eth_getTransactionByHash":
            return self.fixture["transaction"]
        if method == "eth_getBalance":
            raise RpcError(method, {"code": -32000, "message": "missing trie node 00 (path ) state 0x00 is not available"})
        raise AssertionError(f"unexpected rpc {method}")

    def call_bounded(self, method: str, params: list[Any], *, max_bytes: int, timeout: float) -> Any:
        """The trace read. The 2026-11-17 fixtures are long past the state window, so by default the
        recorded answer of the real RPC for an old transaction is given (tests/fixtures/trace/errors.json)."""
        if method != "debug_traceTransaction":
            raise AssertionError(f"unexpected bounded rpc {method}")
        if "trace_result" in self.fixture:
            return self.fixture["trace_result"]
        raise RpcError(method, {"code": -32000, "message": "required historical state unavailable (reexec=128)"})

    def head(self) -> int:
        return int(self.fixture["captured_head"])
