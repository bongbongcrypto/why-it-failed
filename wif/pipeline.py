"""Collect the facts of one failed transaction through OpenMinion's blockchain tools.

``gateway`` is any callable ``(tool_name, arguments) -> result dict`` with the
result shape of ``blockchain.inspect`` / ``blockchain.debug``. In the Actions job
it is the OpenMinion runtime's own tool executor; in the tests it answers
from recorded fixtures. Our own read-only RPC client is used for three things
the tools do not return: the gas limit, the head block, and telling pruned
state apart from an outage when a simulation answers RPC_UNAVAILABLE.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from . import abi
from .chain import Explorer, Rpc, RpcError, explorer_revert
from .classify import Verdict, classify
from .registry import Registry
from .report import Facts, Simulation

Gateway = Callable[[str, dict[str, Any]], dict[str, Any]]

# Measured 2026-11-17: the public RPC answers eth_call 127 blocks back and
# "missing trie node" at 128 (matches reexec=128).
STATE_WINDOW_BLOCKS = 127

_REVERT_KIND = {
    "standard_error": "error_string",
    "panic": "panic",
    "custom_error": "custom_error",
    "data_unavailable": "empty",
}


class CollectError(RuntimeError):
    pass


def _call(gateway: Gateway, calls: list[dict[str, Any]], tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = gateway(tool, args)
    calls.append({"tool": tool, "action": str(args.get("action", "")), "ok": bool(result.get("ok")), "by": "pipeline"})
    return result


def _revert_from_tool(revert: dict[str, Any] | None, error_abis: list[dict[str, Any]]) -> tuple[str, str | None, str | None, str | None]:
    """Return (kind, reason, raw data, error name) from a blockchain.debug revert fact."""
    if not revert:
        return "unknown", None, None, None
    raw = revert.get("raw_data")
    kind = _REVERT_KIND.get(str(revert.get("kind")), "unknown")
    if kind == "error_string":
        return kind, revert.get("reason"), raw, "Error"
    if kind == "panic":
        decoded = abi.decode_revert(raw) if raw else None
        return kind, decoded.reason if decoded else f"Panic({revert.get('code')})", raw, "Panic"
    if kind == "custom_error":
        signature = str(revert.get("signature", ""))
        name = signature.split("(", 1)[0] or None
        args = revert.get("arguments") or []
        return kind, f"{signature} {json.dumps(args, default=str)}"[:500], raw, name
    if raw in (None, "0x"):
        return "empty", None, raw, None
    local = abi.decode_revert(raw, error_abis)
    return local.kind, local.reason, raw, local.name


def _simulate(
    gateway: Gateway,
    calls: list[dict[str, Any]],
    rpc: Rpc | None,
    tx: dict[str, Any],
    block: str,
    error_abis: list[dict[str, Any]],
) -> tuple[Simulation, dict[str, Any] | None]:
    args = {
        "action": "simulate_call",
        "from_address": tx["from_address"],
        "to_address": tx["to_address"],
        "data": tx["input"],
        "value_wei": tx["value_wei"],
        "block_identifier": block,
    }
    if error_abis:
        args["error_abis"] = error_abis
    result = _call(gateway, calls, "blockchain.debug", args)
    if result.get("ok"):
        return Simulation(block, "succeeded"), None
    error = result.get("error") or {}
    code = error.get("code")
    if code == "SIMULATION_REVERTED":
        revert = (error.get("details") or {}).get("revert")
        kind, reason, _, _ = _revert_from_tool(revert, error_abis)
        return Simulation(block, "reverted", reason or kind), revert
    if code == "RPC_UNAVAILABLE" and block != "latest" and rpc is not None:
        # The tool cannot tell pruned state from an outage; one direct read can.
        try:
            rpc.call("eth_getBalance", [tx["from_address"], hex(int(block))])
        except RpcError as exc:
            if exc.is_missing_state:
                return Simulation(block, "state_missing", "missing trie node (state pruned)", via="blockchain.debug"), None
        return Simulation(block, "rpc_error", "RPC_UNAVAILABLE"), None
    return Simulation(block, "rpc_error", str(code or "unknown error")), None


def collect(
    tx_hash: str,
    *,
    gateway: Gateway,
    registry: Registry,
    chain_id: int,
    rpc: Rpc | None = None,
    explorer: Explorer | None = None,
    head: int | None = None,
    explorer_detail: dict[str, Any] | None = None,
    raw_transaction: dict[str, Any] | None = None,
    state_window: int = STATE_WINDOW_BLOCKS,
) -> tuple[Facts, Verdict]:
    calls: list[dict[str, Any]] = []
    tx_result = _call(gateway, calls, "blockchain.inspect", {"action": "transaction", "transaction_hash": tx_hash})
    if not tx_result.get("ok"):
        raise CollectError(f"transaction read failed: {tx_result.get('error')}")
    tx = tx_result["data"]
    receipt_result = _call(gateway, calls, "blockchain.inspect", {"action": "receipt", "transaction_hash": tx_hash})
    if not receipt_result.get("ok"):
        raise CollectError(f"receipt read failed: {receipt_result.get('error')}")
    receipt = receipt_result["data"]
    if receipt.get("status") != 0:
        raise CollectError(f"transaction did not fail (status {receipt.get('status')})")
    block_number = int(receipt["block_number"])

    if raw_transaction is None and rpc is not None:
        raw_transaction = rpc.call("eth_getTransactionByHash", [tx_hash])
    gas_limit = int(raw_transaction["gas"], 16) if raw_transaction else 0
    gas_used = int(receipt["gas_used"])

    data = str(tx.get("input") or "0x").lower()
    selector = data[:10] if len(data) >= 10 else None
    to_address = tx.get("to_address")
    facts = Facts(
        chain_id=chain_id,
        tx_hash=tx_hash.lower(),
        block_number=block_number,
        from_address=str(tx["from_address"]).lower(),
        to_address=str(to_address).lower() if to_address else None,
        input_data=data,
        gas_limit=gas_limit,
        gas_used=gas_used,
        selector=selector,
        tool_calls=calls,
    )
    hint = registry.contract_name(to_address)
    if hint:
        facts.contract_name = hint["name"]

    entry = registry.lookup(selector, to_address) if selector else None
    if entry is not None:
        facts.method = entry.abi["name"]
        facts.signature = entry.signature
        facts.abi_source = f"abi/{entry.source}"
        local = None
        too_big = False
        try:
            local = abi.decode_calldata(entry.abi, data)
        except abi.AbiDecodeError as exc:
            too_big = "exceed" in str(exc)
        if too_big:
            # Not sent to blockchain.debug either: the same calldata would blow up there.
            decoded = {"ok": False}
            facts.notes.append(f"The arguments decode to more than {abi.MAX_DECODED_BYTES} bytes, so they are not decoded or shown.")
        else:
            decoded = _call(gateway, calls, "blockchain.debug", {"action": "decode_calldata", "function_abi": entry.abi, "data": data})
        if decoded.get("ok"):
            values = decoded.get("arguments") or (decoded.get("data") or {}).get("arguments") or []
            facts.arguments = [
                {"name": p.get("name") or f"arg{i}", "type": abi.canonical_type(p), "value": _normalize(v)}
                for i, (p, v) in enumerate(zip(entry.abi.get("inputs", []), values))
            ]
            facts.decoded_by = "blockchain.debug"
            if local is not None and [a["value"] for a in local.arguments] != [a["value"] for a in facts.arguments]:
                facts.notes.append("Our own decoder and blockchain.debug disagree on the arguments; the blockchain.debug values are shown.")
        elif local is not None:
            facts.arguments = local.arguments
            facts.decoded_by = "local"

    error_abis = registry.errors[:40]
    if head is None and rpc is not None:
        head = rpc.head()
    if head is not None and head - block_number > state_window:
        facts.notes.append(f"The failure is {head - block_number} blocks old; the public RPC keeps state for about {state_window} blocks.")
    reverts: list[dict[str, Any] | None] = []
    before = str(block_number - 1)
    sim, revert = _simulate(gateway, calls, rpc, tx, before, error_abis)
    facts.simulations.append(sim)
    reverts.append(revert)
    if sim.outcome != "reverted":
        sim_latest, revert_latest = _simulate(gateway, calls, rpc, tx, "latest", error_abis)
        facts.simulations.append(sim_latest)
        reverts.append(revert_latest)

    if explorer_detail is None and explorer is not None:
        explorer_detail = explorer.transaction(tx_hash)
        facts.explorer_url = f"{explorer.base_url.rstrip('/')}/tx/{tx_hash}"
    explorer_facts = explorer_revert(explorer_detail)
    if explorer_facts.get("text"):
        facts.revert_reason = explorer_facts["text"]
        facts.revert_source = "explorer"
        raw = explorer_facts.get("raw")
        facts.revert_data = raw if isinstance(raw, str) and raw.startswith("0x") else None
        local = abi.decode_revert(facts.revert_data, error_abis) if facts.revert_data else None
        facts.revert_kind = local.kind if local and local.kind != "unknown" else "error_string"
    elif facts.simulations[0].outcome == "reverted":
        kind, reason, raw, _ = _revert_from_tool(reverts[0], error_abis)
        facts.revert_kind, facts.revert_reason, facts.revert_data = kind, reason, raw
        facts.revert_source = "simulation"
    elif explorer_facts.get("available"):
        facts.revert_kind = "empty"
        facts.revert_source = "explorer"
    else:
        facts.revert_kind = "unknown"
        facts.revert_source = "none"

    error_name = None
    if facts.revert_kind == "custom_error" and facts.revert_reason:
        error_name = facts.revert_reason.split("(", 1)[0]
    verdict = classify(
        revert_kind=facts.revert_kind,
        revert_text=facts.revert_reason,
        error_name=error_name,
        gas_used=gas_used,
        gas_limit=gas_limit,
    )
    return facts, verdict


def _normalize(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.startswith("0x") and len(value) == 42:
        return value.lower()
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    return value if isinstance(value, str) else str(value)
