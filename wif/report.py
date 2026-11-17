"""Compose one typed report from collected facts, the rule verdict and an optional model verdict.

Everything here is a pure function of its inputs so it can be tested on
recorded fixtures. The rules decide the cause class; a model may only write
the plain-words summary, pick who must act and say what to do, and its text
must pass ``check_model_claims`` (SPEC.md, "What the agent may and may not
claim"). A model answer that fails the check is dropped and the rule text is
used, with the reason recorded in ``written_by.model_error``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .classify import WHO, Verdict

SCHEMA_ID = "why-it-failed/report/v1"

_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")


@dataclass
class Simulation:
    block: str  # "latest" or a decimal block number
    outcome: str  # reverted | succeeded | state_missing | rpc_error
    reason: str | None = None
    via: str = "blockchain.debug"

    def as_dict(self) -> dict[str, Any]:
        return {"block": self.block, "outcome": self.outcome, "reason": self.reason, "via": self.via}


@dataclass
class Facts:
    chain_id: int
    tx_hash: str
    block_number: int
    from_address: str
    to_address: str | None
    input_data: str
    gas_limit: int
    gas_used: int
    selector: str | None
    method: str | None = None
    signature: str | None = None
    contract_name: str | None = None
    abi_source: str | None = None
    arguments: list[dict[str, Any]] | None = None
    decoded_by: str = "none"
    revert_kind: str = "unknown"
    revert_reason: str | None = None
    revert_data: str | None = None
    revert_source: str = "none"
    simulations: list[Simulation] = field(default_factory=list)
    explorer_url: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class ModelVerdict:
    summary: str
    who: str
    who_address: str | None
    what_to_do: str


def _same_reason(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return a.strip().lower() == b.strip().lower()


def state_check(simulations: list[Simulation], reference: str | None) -> str:
    """Summarise the re-simulations against the failure's own revert reason."""
    if not simulations:
        return "not_attempted"
    at_block = [s for s in simulations if s.block != "latest"]
    latest = [s for s in simulations if s.block == "latest"]
    for sim in at_block:
        if sim.outcome == "reverted" and _same_reason(sim.reason, reference):
            return "confirmed_at_block"
    for sim in latest:
        if sim.outcome == "reverted":
            return "same_revert_at_latest" if _same_reason(sim.reason, reference) else "different_revert_at_latest"
        if sim.outcome == "succeeded":
            return "cleared_at_latest"
        if sim.outcome == "rpc_error":
            return "rpc_unavailable"
    if any(s.outcome == "state_missing" for s in at_block):
        return "state_pruned"
    if any(s.outcome == "rpc_error" for s in simulations):
        return "rpc_unavailable"
    return "not_attempted"


STATE_WORDING = {
    "confirmed_at_block": "Re-running the call on the state just before its block gave the same revert, which confirms the cause.",
    "same_revert_at_latest": "The state at the failure's block is no longer kept by the public RPC. Re-running the call now gives the same revert, so the condition still holds today; that it was also the cause then is inferred from the matching revert text.",
    "different_revert_at_latest": "The state at the failure's block is gone and re-running the call now fails for a different reason, so the original condition is not confirmed.",
    "cleared_at_latest": "The state at the failure's block is gone and the same call would succeed now, so the condition has cleared.",
    "state_pruned": "The public RPC no longer keeps the state at the failure's block, and the call was not re-run now.",
    "rpc_unavailable": "The re-simulation could not run because the RPC call failed.",
    "not_attempted": "No re-simulation was attempted.",
}


def _address_arguments(arguments: list[dict[str, Any]] | None) -> set[str]:
    found: set[str] = set()
    for argument in arguments or []:
        if argument.get("type") == "address" and isinstance(argument.get("value"), str):
            found.add(argument["value"].lower())
    return found


def check_model_claims(verdict: ModelVerdict, facts: Facts, state: str) -> str | None:
    """Return None if the model's text may be published, else the reason it may not."""
    for name, text, low, high in (
        ("summary", verdict.summary, 10, 600),
        ("what_to_do", verdict.what_to_do, 10, 600),
    ):
        if not isinstance(text, str) or not low <= len(text.strip()) <= high:
            return f"{name} length out of bounds"
        if re.search(r"https?://|www\.", text, re.IGNORECASE):
            return f"{name} contains a link"
        if re.search(r"\$\s?\d|\bUSD\b|\bdollars?\b", text, re.IGNORECASE):
            return f"{name} states a money amount"
        if state != "confirmed_at_block" and re.search(r"\bconfirm(s|ed)?\b", text, re.IGNORECASE):
            return f"{name} claims confirmation the evidence does not give"
    known = {facts.from_address.lower(), (facts.to_address or "").lower()} | _address_arguments(facts.arguments)
    for text in (verdict.summary, verdict.what_to_do):
        for address in _ADDRESS.findall(text):
            if address.lower() not in known:
                return "text names an address that is not in the transaction"
    if verdict.who not in WHO:
        return "who is not an allowed value"
    if verdict.who == "named_account":
        if not verdict.who_address or verdict.who_address.lower() not in _address_arguments(facts.arguments):
            return "named_account must be an address argument of the call"
    elif verdict.who_address and verdict.who_address.lower() not in known:
        return "who_address is not in the transaction"
    return None


def _rule_summary(facts: Facts, verdict: Verdict) -> str:
    call = facts.method or (f"method {facts.selector}" if facts.selector else "a plain transfer")
    where = f" on {facts.contract_name}" if facts.contract_name else ""
    because = f' with "{facts.revert_reason}"' if facts.revert_reason else " with no revert reason"
    return f"The call {call}{where} reverted{because}. Cause class: {verdict.cause.replace('_', ' ')}."


def build_report(
    facts: Facts,
    verdict: Verdict,
    *,
    model: ModelVerdict | None = None,
    model_error: str | None = None,
    provider: str | None = None,
    model_name: str | None = None,
    model_seconds: float | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    state = state_check(facts.simulations, facts.revert_reason)
    summary = _rule_summary(facts, verdict)
    who, who_address, what_to_do = verdict.who, None, verdict.what_to_do
    if who == "sender":
        who_address = facts.from_address.lower()
    mode = "rules"
    if model is not None:
        problem = check_model_claims(model, facts, state)
        if problem is None:
            mode = "model"
            summary = model.summary.strip()
            what_to_do = model.what_to_do.strip()
            who = model.who
            who_address = (model.who_address or "").lower() or (facts.from_address.lower() if who == "sender" else None)
        else:
            model_error = f"model answer dropped: {problem}"

    limits = [STATE_WORDING[state]]
    if facts.method is None and facts.selector:
        limits.append("The method ID matches no published ABI we hold, so the call is shown as a raw ID and its arguments are not decoded.")
    if facts.contract_name:
        limits.append("The contract name is inferred from matching method IDs; no protocol contract on this chain is verified on the explorer.")
    limits.append("Only the top-level call is examined; the public RPC offers no trace methods, so an inner call that reverted is not identified.")
    limits.extend(note[:300] for note in facts.notes)
    limits = limits[:10]

    return {
        "schema": SCHEMA_ID,
        "chain_id": facts.chain_id,
        "tx_hash": facts.tx_hash.lower(),
        "block_number": facts.block_number,
        "from": facts.from_address.lower(),
        "to": facts.to_address.lower() if facts.to_address else None,
        "call": {
            "selector": facts.selector,
            "method": facts.method,
            "signature": facts.signature,
            "contract_name": facts.contract_name,
            "abi_source": facts.abi_source,
            "arguments": facts.arguments,
            "decoded_by": facts.decoded_by,
        },
        "revert": {
            "kind": facts.revert_kind,
            "reason": facts.revert_reason,
            "data": facts.revert_data.lower() if facts.revert_data else None,
            "source": facts.revert_source,
        },
        "gas": {
            "limit": facts.gas_limit,
            "used": facts.gas_used,
            "all_used": facts.gas_used >= facts.gas_limit > 0,
        },
        "cause": {"class": verdict.cause, "rule": verdict.rule_id, "summary": summary},
        "evidence": {
            "state_check": state,
            "simulations": [s.as_dict() for s in facts.simulations],
            "explorer_url": facts.explorer_url,
            "tool_calls": facts.tool_calls,
        },
        "action": {"who": who, "who_address": who_address, "what_to_do": what_to_do},
        "written_by": {
            "mode": mode,
            "provider": provider,
            "model": model_name,
            "model_seconds": round(model_seconds, 1) if model_seconds is not None else None,
            "model_error": (model_error or None) and model_error[:400],
        },
        "limits": limits,
        "generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def to_markdown(report: dict[str, Any]) -> str:
    call = report["call"]
    lines = [
        f"### {report['tx_hash'][:10]}... block {report['block_number']}",
        "",
        f"- **What failed:** `{call['signature'] or call['selector'] or 'transfer'}`"
        + (f" on {call['contract_name']} (inferred)" if call["contract_name"] else "")
        + f" sent by `{report['from']}`",
        f"- **Revert:** {report['revert']['reason'] or report['revert']['kind']} (from {report['revert']['source']})",
        f"- **Cause:** {report['cause']['class']} ({report['cause']['rule']}). {report['cause']['summary']}",
        f"- **Who must act:** {report['action']['who']}"
        + (f" `{report['action']['who_address']}`" if report["action"]["who_address"] else ""),
        f"- **What to do:** {report['action']['what_to_do']}",
        f"- **State check:** {report['evidence']['state_check']}",
        f"- **Written by:** {report['written_by']['mode']}"
        + (f" ({report['written_by']['provider']}: {report['written_by']['model']}, {report['written_by']['model_seconds']} s)" if report["written_by"]["model"] else ""),
    ]
    if call["arguments"]:
        rendered = ", ".join(f"{a['name']}={a['value']}" for a in call["arguments"])
        lines.append(f"- **Arguments:** {rendered[:600]}")
    if report["written_by"]["model_error"]:
        lines.append(f"- **Model note:** {report['written_by']['model_error']}")
    tools = report["evidence"]["tool_calls"]
    if tools:
        lines.append("- **Tool calls:** " + ", ".join(f"{t['by']}:{t['tool']}/{t['action']}{'' if t['ok'] else ' (failed)'}" for t in tools))
    if report["evidence"]["explorer_url"]:
        lines.append(f"- **Explorer:** {report['evidence']['explorer_url']}")
    lines.append("")
    return "\n".join(lines)
