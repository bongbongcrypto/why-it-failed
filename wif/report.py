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
    trace: dict[str, Any] | None = None  # wif/trace.py; None only for facts built without collect()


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
    """Summarise the re-simulations against the failure's own revert reason.

    A result at the block before the failure wins over one at ``latest``: if that state was there,
    it says more about the failure than today's state does.
    """
    if not simulations:
        return "not_attempted"
    at_block = [s for s in simulations if s.block != "latest"]
    latest = [s for s in simulations if s.block == "latest"]
    for sim in at_block:
        if sim.outcome == "reverted":
            return "confirmed_at_block" if _same_reason(sim.reason, reference) else "different_revert_at_block"
        if sim.outcome == "succeeded":
            return "succeeded_before_block"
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
    "different_revert_at_block": "Re-running the call on the state just before its block reverted with a different reason, so the recorded reason is not confirmed by the re-run.",
    "succeeded_before_block": "Re-running the call on the state just before its block succeeded, so something inside its own block made it fail: most likely an earlier transaction in that block, or the new block's time or number. Which one is not shown: a trace shows only this transaction's own calls.",
    "same_revert_at_latest": "Re-running the call now gives the same revert, so the condition still holds today; that it was also the cause then is inferred from the matching revert text.",
    "different_revert_at_latest": "Re-running the call now fails for a different reason, so the original condition is not confirmed.",
    "cleared_at_latest": "The same call would succeed now, so the condition has cleared.",
    "state_pruned": "The public RPC no longer keeps the state at the failure's block (it keeps a window of about 10 to 30 minutes), and the call was not re-run now.",
    "rpc_unavailable": "The re-simulation could not run because the RPC call failed.",
    "not_attempted": "No re-simulation was attempted.",
}

_AT_BLOCK_FIRST = {
    "state_missing": "The state at the failure's block is no longer kept by the public RPC (it keeps a window of about 10 to 30 minutes).",
    "rpc_error": "The re-simulation at the failure's block failed with an RPC error, so the state there was not read.",
}


def state_wording(simulations: list[Simulation], state: str) -> str:
    """The plain sentence for a state-check outcome. For the outcomes decided at ``latest`` it first
    says why the block itself gave no answer, from what the block simulation really returned."""
    text = STATE_WORDING[state]
    if state in ("same_revert_at_latest", "different_revert_at_latest", "cleared_at_latest"):
        block_outcomes = [s.outcome for s in simulations if s.block != "latest"]
        first = _AT_BLOCK_FIRST.get(block_outcomes[0] if block_outcomes else "", "")
        text = f"{first} {text}".strip()
    return text


RACE_WHAT_TO_DO = (
    "Nobody needs to act for this one failure: the call would have passed on the state before its block. "
    "If it keeps happening, the sender's software should re-read the state right before sending."
)


def _frame_label(frame: dict[str, Any]) -> str:
    """A plain label for one traced frame: the registry's names where known, else the raw values. A
    contract name from the registry is inferred, as on the top line."""
    name = frame.get("contract_name")
    where = f"{name} (inferred)" if name else (frame.get("precompile") or frame.get("to") or "a new contract")
    what = frame.get("method") or frame.get("selector")
    return f"{frame.get('type')} to {where}" + (f" ({what})" if what else "")


def trace_limits(trace: dict[str, Any] | None) -> list[str]:
    """Plain sentences on what the call trace showed and what it could not show."""
    state = (trace or {}).get("state", "not_attempted")
    if state == "state_not_kept":
        return ["The public RPC no longer keeps the state needed to trace this transaction (it keeps a window of about 10 to 30 minutes), so an inner call that reverted is not identified."]
    if state == "rpc_error":
        note = (trace or {}).get("note") or "no reason given"
        return [_clip(f"The call trace could not be read ({note}), so an inner call that reverted is not identified.", 300)]
    if state != "traced":
        return ["No call trace was read, so an inner call that reverted is not identified."]
    out = []
    started = trace.get("started_at")
    if started == "top_call":
        out.append("The call trace shows the failure started in the top-level call itself.")
    elif started == "inner_call":
        out.append(
            f"Inferred from the call trace: the failure most likely started in a call {trace.get('path_length', 0) - 1} "
            "deep, as each caller's last call returned the same revert data or also ran out of gas. A caller that "
            "caught the failure and reverted with identical data looks the same, and why it refused is not shown."
        )
    elif started == "not_linked":
        deepest = "the top-level call" if trace.get("path_length", 0) <= 1 else f"a call {trace.get('path_length', 0) - 1} deep"
        out.append(
            f"The call trace follows the failure to {deepest} and no deeper: a call made from there also failed, and "
            "the trace does not show whether that failure caused it (its revert data was not passed on unchanged)."
        )
    else:
        out.append("The call trace shows no error in the top-level call, so where the failure started is not shown.")
    if trace.get("other_failed_calls"):
        out.append(
            f"{trace['other_failed_calls']} other inner call(s) failed, but the trace does not show that they caused "
            "the failure (a contract can catch an inner failure and go on)."
        )
    if trace.get("truncated"):
        out.append("The call trace was too long to read in full, so the count of other failed calls is a lower bound.")
    return out


def _clip(text: str | None, limit: int) -> str | None:
    if text is None or len(text) <= limit:
        return text
    return text[: limit - 1] + "\u2026"


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+!|~>])")


def md(text: Any) -> str:
    """Escape text that came from the chain before it is rendered as Markdown (step summary, page):
    HTML is neutralised, Markdown syntax is escaped, line breaks become spaces, and ``://`` is broken
    so no link is rendered."""
    value = str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    value = _MD_SPECIAL.sub(r"\\\1", value)
    value = re.sub(r"[\r\n]+", " ", value)
    return value.replace("://", ":&#47;&#47;").replace("www.", "www&#46;")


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
        if _LINK.search(text):
            return f"{name} contains a link"
        if _MONEY.search(text):
            return f"{name} states a money amount"
        if state != "confirmed_at_block" and _claims_confirmation(text):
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


_LINK = re.compile(
    r"https?://|www\.|\b[\w-]+(\.[\w-]+)*\.(com|org|net|io|xyz|network|app|dev|co|ai|gg|me|finance|exchange|link|info|site|online|top)\b"
    r"|\b[\w-]+\.[a-z]{2,}/",
    re.IGNORECASE,
)
_MONEY = re.compile(
    r"\$\s?\d|\bUSD\b|\bdollars?\b"
    r"|\d(\.\d+)?(e\d+)?\s*(eth|ether|wei|gwei|cor|usdc|usdt|dai|lab)\b",
    re.IGNORECASE,
)
# Claim forms only: an instruction such as "verify the node is registered" is allowed.
_CONFIRM = re.compile(r"\b(confirm(s|ed|ing)|verified|verifies|prove(s|n|d))\b", re.IGNORECASE)
_NEGATION = re.compile(r"\b(not|cannot|can't|isn't|wasn't|no|never|without)\s+(\w+\s+)?$", re.IGNORECASE)


def _claims_confirmation(text: str) -> bool:
    for match in _CONFIRM.finditer(text):
        if not _NEGATION.search(text[max(0, match.start() - 24):match.start()]):
            return True
    return False


def _rule_summary(facts: Facts, verdict: Verdict) -> str:
    call = facts.method or (f"method {facts.selector}" if facts.selector else "a plain transfer")
    where = f" on {facts.contract_name}" if facts.contract_name else ""
    because = f' with "{_clip(facts.revert_reason, 200)}"' if facts.revert_reason else " with no revert reason"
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
    if state == "succeeded_before_block" and verdict.cause == "wrong_state":
        who, what_to_do = "nobody", RACE_WHAT_TO_DO
    if who == "sender":
        who_address = facts.from_address.lower()
    rule_who, rule_action = who, what_to_do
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

    limits = [state_wording(facts.simulations, state)]
    if mode == "model" and who == "nobody" and rule_who != "nobody":
        limits.append(f"The model says nobody has to act. The fixed rule for this cause disagrees and points to {rule_who}: {rule_action}")
    if who == "named_account":
        limits.append("The account named as the one to act is an address argument of the call: it is named in the call, not verified as responsible.")
    if facts.revert_reason and len(facts.revert_reason) > 500:
        limits.append(f"The revert text was {len(facts.revert_reason)} characters long; it is shortened here.")
    if facts.method is None and facts.selector:
        limits.append("The method ID matches no published ABI we hold, so the call is shown as a raw ID and its arguments are not decoded.")
    if facts.contract_name:
        limits.append("The contract name is inferred from matching method IDs; no protocol contract on this chain is verified on the explorer.")
    limits.extend(note[:300] for note in facts.notes)
    limits.extend(trace_limits(facts.trace))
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
            "reason": _clip(facts.revert_reason, 500),
            "data": facts.revert_data.lower() if facts.revert_data and len(facts.revert_data) <= 4098 else None,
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
            "simulations": [{**s.as_dict(), "reason": _clip(s.reason, 500)} for s in facts.simulations],
            "explorer_url": facts.explorer_url,
            "tool_calls": facts.tool_calls,
            **({"trace": facts.trace} if facts.trace is not None else {}),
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
    """Markdown view of one report. Every value that came from the chain or from a model is passed
    through ``md`` first: revert text and string arguments are written by whoever sent the call."""
    call = report["call"]
    written = report["written_by"]
    lines = [
        f"### {report['tx_hash'][:10]}... block {report['block_number']}",
        "",
        f"- **What failed:** {md(call['signature'] or call['selector'] or 'transfer')}"
        + (f" on {md(call['contract_name'])} (inferred)" if call["contract_name"] else "")
        + f" sent by {md(report['from'])}",
        f"- **Revert:** {md(report['revert']['reason'] or report['revert']['kind'])} (from {report['revert']['source']})",
        f"- **Cause:** {report['cause']['class']} ({report['cause']['rule']}). {md(report['cause']['summary'])}",
        f"- **Who must act:** {report['action']['who']}"
        + (f" {md(report['action']['who_address'])}" if report["action"]["who_address"] else ""),
        f"- **What to do:** {md(report['action']['what_to_do'])}",
        f"- **State check:** {report['evidence']['state_check']}",
        f"- **Written by:** {written['mode']}"
        + (f" ({md(written['provider'])}: {md(written['model'])}, {written['model_seconds']} s)" if written["model"] else ""),
    ]
    trace = report["evidence"].get("trace")
    if trace and trace.get("state") == "traced" and trace.get("path"):
        steps = " > ".join(md(_frame_label(f)) for f in trace["path"])
        end = trace["path"][-1]
        why = end.get("reason") or end.get("error")
        label = {"top_call": "Where it started", "inner_call": "Where it most likely started"}.get(
            trace.get("started_at"), "Traced as far as")
        lines.append(f"- **{label}:** {steps}" + (f": {md(why)}" if why else ""))
    elif trace:
        lines.append(f"- **Call trace:** {md(trace.get('state'))}")
    if call["arguments"]:
        rendered = ", ".join(f"{a['name']}={a['value']}" for a in call["arguments"])
        lines.append(f"- **Arguments:** {md(rendered[:600])}")
    if written["model_error"]:
        lines.append(f"- **Model note:** {md(written['model_error'])}")
    tools = report["evidence"]["tool_calls"]
    if tools:
        # A replay that reverts comes back as a tool failure, but it is the answer we want: name it so. Only when
        # every replay reverted, because the tool list does not say which one a failed entry belongs to.
        outcomes = {s["outcome"] for s in report["evidence"]["simulations"]}
        notes = {"simulate_call": "reverted on replay"} if outcomes == {"reverted"} else {}
        shown = [f"{t['by']}:{t['tool']}/{t['action']}" + ("" if t["ok"] else f" ({notes.get(t['action'], 'failed')})") for t in tools]
        lines.append("- **Tool calls:** " + md(", ".join(shown)))
    if report["evidence"]["explorer_url"]:
        lines.append(f"- **Explorer:** {report['evidence']['explorer_url']}")
    lines.append("")
    return "\n".join(lines)
