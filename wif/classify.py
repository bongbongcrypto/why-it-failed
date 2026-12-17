"""Cause classes and the rules that assign them.

The rules run on facts only: the revert kind and text (or custom error name),
and the gas numbers. Rules are tried in order and the first match wins. A
failure that no rule matches is ``unknown``; the report then says so instead
of guessing. See SPEC.md for the meaning of every class.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CAUSE_CLASSES = (
    "not_registered",
    "access_denied",
    "invalid_argument",
    "wrong_state",
    "insufficient_funds",
    "insufficient_allowance",
    "deadline_passed",
    "paused",
    "slippage",
    "out_of_gas",
    "panic",
    "custom_error",
    "unknown",
)

WHO = ("sender", "contract_admin", "named_account", "nobody", "unknown")


@dataclass(frozen=True)
class Rule:
    rule_id: str
    cause: str
    who: str
    pattern: re.Pattern[str]
    what_to_do: str


def _r(text: str) -> re.Pattern[str]:
    return re.compile(text, re.IGNORECASE)


# Order matters: more specific rules first.
RULES: tuple[Rule, ...] = (
    Rule("R01-not-registered", "not_registered", "sender", _r(r"not\s+registered|unregistered|not\s+a\s+(member|node)"),
         "Register the account the call names (or the sender) before calling again, or stop sending this call for an account that is not registered."),
    Rule("R02-access", "access_denied", "sender", _r(r"caller is not|not (the )?owner|unauthori[sz]ed|access ?control|forbidden|only ?owner|not allowed|missing role|AccessControlUnauthorizedAccount|OwnableUnauthorizedAccount"),
         "Send the call from an account that holds the required role, or ask the contract admin to grant it."),
    Rule("R03-allowance", "insufficient_allowance", "sender", _r(r"allowance|ERC20InsufficientAllowance|transfer amount exceeds allowance"),
         "Approve the contract to spend at least the amount needed, then send the call again."),
    Rule("R04-deadline", "deadline_passed", "sender", _r(r"deadline|expired|too late|DeadlinePassed"),
         "Send the call again with a deadline later than the current block time."),
    Rule("R05-paused", "paused", "contract_admin", _r(r"\bpaused\b|EnforcedPause|whenNotPaused|is paused"),
         "Wait until the contract admin unpauses the contract; the call itself is fine."),
    Rule("R06-slippage", "slippage", "sender", _r(r"slippage|min(imum)?\s*(amount\s*)?out|insufficient output|too little received|SlippageExceeded|PriceMoved"),
         "Lower the minimum amount out (accept more slippage) or retry when the price is back in range."),
    Rule("R07-funds", "insufficient_funds", "sender", _r(r"insufficient (balance|funds|credit|pending credit|deposit)|exceeds balance|ERC20InsufficientBalance|balance\s*too\s*low|not enough"),
         "Top up the balance or credit the call draws on, then send it again."),
    Rule("R08-invalid-arg", "invalid_argument", "sender", _r(r"\binvalid\b|zero address|out of range|wrong (length|id)|does not exist|not found|mismatch|\bover max|exceeds? (the )?max|\bmax\w* limit"),
         "Correct the argument the revert names; the call as encoded can never succeed."),
    Rule("R09-wrong-state", "wrong_state", "sender", _r(r"not in .*state|state|status|already|not (yet )?(started|open|active|committed|ready|ended)|too early|phase|round"),
         "The call arrived when the contract was in another phase. If this happens once, nobody needs to act; if it repeats, the sender's software is acting on stale state and should re-read it before sending."),
)


@dataclass
class Verdict:
    cause: str
    rule_id: str
    who: str
    what_to_do: str


def classify(
    *,
    revert_kind: str,
    revert_text: str | None,
    error_name: str | None = None,
    gas_used: int | None = None,
    gas_limit: int | None = None,
) -> Verdict:
    """Assign one cause class. ``revert_kind`` is error_string | panic | custom_error | empty | unknown."""
    if revert_kind == "empty" and gas_used is not None and gas_limit and gas_used >= gas_limit:
        return Verdict("out_of_gas", "R10-out-of-gas", "sender",
                       "Send the call again with a higher gas limit; it used all the gas it was given.")
    if revert_kind == "panic":
        return Verdict("panic", "R11-panic", "contract_admin",
                       "The contract hit an internal check (a Panic). Report it to the contract's maintainers with this transaction.")
    text = " ".join(t for t in (error_name, revert_text) if t)
    if text:
        for rule in RULES:
            if rule.pattern.search(text):
                return Verdict(rule.cause, rule.rule_id, rule.who, rule.what_to_do)
    if revert_kind == "custom_error":
        return Verdict("custom_error", "R12-custom-error", "sender",
                       "Read the custom error's name and arguments; they say which condition the call did not meet.")
    return Verdict("unknown", "R00-no-rule", "unknown",
                   "No rule matched this failure. The report gives the raw facts only.")
