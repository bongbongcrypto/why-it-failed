"""Where a failure started inside its transaction, from the public RPC's call trace.

The public RPC of chain 4485770 answers ``debug_traceTransaction`` with the ``callTracer`` for a
transaction whose state it still keeps (a short recent window, see SPEC.md section 3); older ones get
"required historical state unavailable". The call tracer returns the nested call frames with each
frame's type, addresses, input, output and error, which is all this module needs (the struct-log
tracer returns one entry per opcode, about 90 KB for a 62,000-gas failure, and without its stack it
carries no addresses).

``trace_failure`` reads the trace with our own read-only client (one request, no retry, a byte and
time cap) and ``analyse`` walks it without recursion:

- The top frame must match the transaction (sender, target, input); otherwise nothing is claimed.
- From the top frame it steps into a failed child only when the trace is consistent with the failure
  being passed up: the child is the parent's last call and both returned the same non-empty revert data
  (``same_revert_data``), or both ran out of gas (``out_of_gas_passed_up``). This is an inference: the
  callTracer cannot show whether a parent re-threw its child's data or caught the failure and reverted
  with identical data of its own (for example a shared argument-less custom error), so ``inner_call``
  means "the deepest frame whose revert data was passed up unchanged, as far as the trace shows". A failed
  child that is not linked this way (not the last call, or with other data) is counted in
  ``other_failed_calls`` and not named as the origin. If the last frame on the path made such an unlinked
  failed call itself, ``started_at`` is ``not_linked``: the trace follows the failure to that frame and no
  deeper, and does not say whether the failure started there or below.
- Each frame on the path gets its selector, a method name and contract name only from the local registry
  (an inner method name can be a selector match alone, see ``Registry.lookup``; contract names are
  inferred), and a precompile name only from a fixed address list.
- Text from the trace (error, revert reason) is cut and made safe to write as UTF-8.

Every outcome is a plain dict with an explicit ``state``: ``traced``, ``state_not_kept``,
``rpc_error`` or ``not_attempted``. Nothing here raises to the caller.
"""

from __future__ import annotations

import re
from typing import Any

from . import abi
from .chain import RpcError

TRACE_METHOD = "debug_traceTransaction"
TRACER = {"tracer": "callTracer", "timeout": "5s"}
VIA = "debug_traceTransaction callTracer (own client)"

MAX_REPLY_BYTES = 2_000_000
TIMEOUT_SECONDS = 20.0
MAX_FRAMES = 5_000  # frames read when counting failed calls; the rest are not read
MAX_DEPTH = 1_100  # the EVM stops at 1024
MAX_PATH = 12  # frames kept in the report; the deepest ones win
MAX_OUTPUT_CHARS = 4_098  # revert data longer than this is not decoded

_SURROGATE = re.compile("[\ud800-\udfff]")

STATES = ("traced", "state_not_kept", "rpc_error", "not_attempted")
STARTED_AT = ("top_call", "inner_call", "not_linked", "not_shown")
LINKS = ("top", "same_revert_data", "out_of_gas_passed_up")
FRAME_TYPES = ("CALL", "STATICCALL", "DELEGATECALL", "CALLCODE", "CREATE", "CREATE2", "SELFDESTRUCT")

# Fixed list, checked on 2026-12-17 against the Arbitrum Nitro source (its go-ethereum fork's core/types
# address constants and core/vm precompile sets): the Ethereum precompiles up to Osaka, P-256 verify, the
# Nitro system contracts and the NodeInterface addresses. A name here says what sits at that address on a
# Nitro chain; it does not show that the precompile is active at the chain's ArbOS version.
PRECOMPILES = {
    "0x0000000000000000000000000000000000000001": "ecrecover",
    "0x0000000000000000000000000000000000000002": "sha256",
    "0x0000000000000000000000000000000000000003": "ripemd160",
    "0x0000000000000000000000000000000000000004": "identity",
    "0x0000000000000000000000000000000000000005": "modexp",
    "0x0000000000000000000000000000000000000006": "bn256Add",
    "0x0000000000000000000000000000000000000007": "bn256ScalarMul",
    "0x0000000000000000000000000000000000000008": "bn256Pairing",
    "0x0000000000000000000000000000000000000009": "blake2f",
    "0x000000000000000000000000000000000000000a": "pointEvaluation",
    "0x000000000000000000000000000000000000000b": "bls12381G1Add",
    "0x000000000000000000000000000000000000000c": "bls12381G1MultiExp",
    "0x000000000000000000000000000000000000000d": "bls12381G2Add",
    "0x000000000000000000000000000000000000000e": "bls12381G2MultiExp",
    "0x000000000000000000000000000000000000000f": "bls12381Pairing",
    "0x0000000000000000000000000000000000000010": "bls12381MapG1",
    "0x0000000000000000000000000000000000000011": "bls12381MapG2",
    "0x0000000000000000000000000000000000000064": "ArbSys",
    "0x0000000000000000000000000000000000000065": "ArbInfo",
    "0x0000000000000000000000000000000000000066": "ArbAddressTable",
    "0x0000000000000000000000000000000000000067": "ArbBLS",
    "0x0000000000000000000000000000000000000068": "ArbFunctionTable",
    "0x0000000000000000000000000000000000000069": "ArbosTest",
    "0x000000000000000000000000000000000000006b": "ArbOwnerPublic",
    "0x000000000000000000000000000000000000006c": "ArbGasInfo",
    "0x000000000000000000000000000000000000006d": "ArbAggregator",
    "0x000000000000000000000000000000000000006e": "ArbRetryableTx",
    "0x000000000000000000000000000000000000006f": "ArbStatistics",
    "0x0000000000000000000000000000000000000070": "ArbOwner",
    "0x0000000000000000000000000000000000000071": "ArbWasm",
    "0x0000000000000000000000000000000000000072": "ArbWasmCache",
    "0x0000000000000000000000000000000000000073": "ArbNativeTokenManager",
    "0x0000000000000000000000000000000000000074": "ArbFilteredTransactionsManager",
    "0x00000000000000000000000000000000000000c8": "NodeInterface",
    "0x00000000000000000000000000000000000000c9": "NodeInterfaceDebug",
    "0x00000000000000000000000000000000000000ff": "ArbDebug",
    "0x0000000000000000000000000000000000000100": "p256Verify",
}


def _text(value: Any, limit: int) -> str:
    """Text from outside, cut to ``limit`` and safe to write as UTF-8: a lone surrogate (which
    ``json.loads`` makes from an escape such as ``\\ud800``) becomes U+FFFD instead of failing a write."""
    return _SURROGATE.sub("\ufffd", str(value)[:limit])


def _empty(state: str, note: str | None = None) -> dict[str, Any]:
    return {
        "state": state,
        "via": VIA if state != "not_attempted" else None,
        "note": _text(note, 200) if note else None,
        "started_at": None,
        "path": [],
        "path_length": 0,
        "frames_read": 0,
        "truncated": False,
        "other_failed_calls": 0,
    }


def not_attempted(note: str | None = None) -> dict[str, Any]:
    return _empty("not_attempted", note)


def failed(exc: BaseException | str) -> dict[str, Any]:
    """The outcome for a trace request that did not give a usable trace."""
    if isinstance(exc, RpcError):
        if exc.is_missing_state:
            return _empty("state_not_kept", exc.message)
        return _empty("rpc_error", exc.message or str(exc.error))
    if isinstance(exc, BaseException):
        return _empty("rpc_error", f"trace step failed: {type(exc).__name__}")
    return _empty("rpc_error", exc)


def trace_failure(
    rpc: Any,
    tx_hash: str,
    *,
    tx_from: str,
    tx_to: str | None,
    tx_input: str,
    registry: Any = None,
) -> dict[str, Any]:
    """Read and analyse the call trace of one failed transaction. Never raises."""
    try:
        reply = rpc.call_bounded(TRACE_METHOD, [tx_hash, dict(TRACER)], max_bytes=MAX_REPLY_BYTES, timeout=TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - a trace failure must never fail a report
        return failed(exc)
    try:
        return analyse(reply, tx_from=tx_from, tx_to=tx_to, tx_input=tx_input, registry=registry)
    except Exception as exc:  # noqa: BLE001
        return failed(exc)


_ADDRESS = re.compile(r"0x[0-9a-f]{40}")
_SELECTOR = re.compile(r"0x[0-9a-f]{8}")


def _address(value: Any) -> str | None:
    text = value.lower() if isinstance(value, str) else ""
    return text if _ADDRESS.fullmatch(text) else None


def _lower(value: Any) -> str | None:
    return value.lower() if isinstance(value, str) else None


def _hex(value: Any) -> str:
    return value.lower() if isinstance(value, str) and value.startswith(("0x", "0X")) else ""


def _calls(frame: dict[str, Any]) -> list[dict[str, Any]]:
    calls = frame.get("calls")
    if not isinstance(calls, list):
        return []
    return [c for c in calls if isinstance(c, dict)]


def _is_out_of_gas(frame: dict[str, Any]) -> bool:
    return "out of gas" in str(frame.get("error") or "").lower()


def _link(parent: dict[str, Any], child: dict[str, Any]) -> str | None:
    """How the trace shows that ``child``'s failure became ``parent``'s, or None if it does not."""
    if not child.get("error") or not parent.get("error"):
        return None
    out_child, out_parent = _hex(child.get("output")), _hex(parent.get("output"))
    if len(out_child) > 2 and out_child == out_parent:
        return "same_revert_data"
    if _is_out_of_gas(child) and _is_out_of_gas(parent) and len(out_parent) <= 2:
        return "out_of_gas_passed_up"
    return None


def _frame_type(frame: dict[str, Any]) -> str:
    kind = str(frame.get("type") or "").upper()
    return kind if kind in FRAME_TYPES else "OTHER"


def _reason(frame: dict[str, Any], error_abis: list[dict[str, Any]]) -> str | None:
    output = _hex(frame.get("output"))
    if 2 < len(output) <= MAX_OUTPUT_CHARS:
        try:
            decoded = abi.decode_revert(output, error_abis)
        except Exception:  # noqa: BLE001 - outsider bytes; a bad decode is no reason
            decoded = None
        if decoded is not None and decoded.kind != "unknown" and decoded.reason:
            return _text(decoded.reason, 200)
    text = frame.get("revertReason")
    return _text(text, 200) if isinstance(text, str) and text else None


def _describe(frame: dict[str, Any], depth: int, link: str, registry: Any) -> dict[str, Any]:
    kind = _frame_type(frame)
    to = _address(frame.get("to"))
    sender = _address(frame.get("from"))
    data = _hex(frame.get("input"))
    selector = data[:10] if kind not in ("CREATE", "CREATE2") and _SELECTOR.fullmatch(data[:10]) else None
    method = contract = None
    if registry is not None:
        hint = registry.contract_name(to)
        contract = hint["name"] if hint else None
        if selector:
            entry = registry.lookup(selector, to)
            if entry is None and kind in ("DELEGATECALL", "CALLCODE"):
                # The code runs in the caller's context (a proxy): its address may carry the hint.
                entry = registry.lookup(selector, sender)
            method = entry.abi["name"] if entry is not None else None
    error = frame.get("error")
    return {
        "depth": depth,
        "type": kind,
        "from": sender,
        "to": to,
        "selector": selector,
        "method": method,
        "contract_name": contract,
        "precompile": PRECOMPILES.get(to or ""),
        "error": _text(error, 100) if error else None,
        "reason": _reason(frame, registry.errors[:40] if registry is not None else []) if error else None,
        "link": link,
    }


def _count(top: dict[str, Any], on_path: set[int]) -> tuple[int, int, bool]:
    """Frames read, failed frames off the path, and whether the cap cut the walk. No recursion."""
    stack: list[tuple[dict[str, Any], int]] = [(top, 0)]
    read = failed_off = 0
    truncated = False
    while stack:
        frame, depth = stack.pop()
        if read >= MAX_FRAMES or depth > MAX_DEPTH:
            truncated = True
            break
        read += 1
        if frame.get("error") and id(frame) not in on_path:
            failed_off += 1
        for child in reversed(_calls(frame)):
            stack.append((child, depth + 1))
    return read, failed_off, truncated


def analyse(
    top: Any,
    *,
    tx_from: str,
    tx_to: str | None,
    tx_input: str,
    registry: Any = None,
) -> dict[str, Any]:
    """Turn a callTracer result into the report's ``evidence.trace`` part."""
    if not isinstance(top, dict):
        return _empty("rpc_error", "the trace reply is not a call frame")
    same_from = _lower(top.get("from")) == (tx_from or "").lower()
    same_to = (_lower(top.get("to")) == tx_to.lower()) if tx_to else _frame_type(top) in ("CREATE", "CREATE2")
    same_input = _hex(top.get("input")) == (tx_input or "0x").lower()
    if not (same_from and same_to and same_input):
        return _empty("rpc_error", "the trace does not match the transaction")

    out = _empty("traced")
    if not top.get("error"):
        out["started_at"] = "not_shown"
        out["frames_read"], out["other_failed_calls"], out["truncated"] = _count(top, set())
        return out

    path: list[tuple[dict[str, Any], str]] = [(top, "top")]
    frame = top
    while len(path) <= MAX_DEPTH:
        children = _calls(frame)
        if not children:
            break
        link = _link(frame, children[-1])
        if link is None:
            break
        frame = children[-1]
        path.append((frame, link))

    on_path = {id(f) for f, _ in path}
    out["frames_read"], out["other_failed_calls"], out["truncated"] = _count(top, on_path)
    if any(child.get("error") for child in _calls(frame)):
        out["started_at"] = "not_linked"
    else:
        out["started_at"] = "top_call" if len(path) == 1 else "inner_call"
    out["path_length"] = len(path)
    kept = list(enumerate(path))[-MAX_PATH:]
    out["path"] = [_describe(f, depth, link, registry) for depth, (f, link) in kept]
    return out
