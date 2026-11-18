"""Marked lines in the job log: how a run's reports and recorded shapes leave the runner.

The explain job has no artifact upload (it would be the repo's first third-party action), so it prints
one JSON object per line behind a marker, and the archive job reads the run's log back:

    WIF_NONCE <nonce>
    WIF_REPORT <nonce> {...}
    WIF_SUMMARY <nonce> {...}
    WIF_RECORD <nonce> {...}

A marker counts only at the start of a log line (after the runner's timestamp, or the job and step
columns of ``gh run view --log``), so GitHub's echo of a step's ``env:`` values cannot plant one. The
nonce is drawn when the run starts, before any chain data is read, and the parser keeps only lines
carrying the first nonce it sees. Text written on chain (revert reasons, string arguments) reaches the
same log through other prints, but it was written before the run and cannot carry the nonce, so a
line planted that way is ignored. Values under key-like names are redacted, and a line longer than
``MAX_LINE`` is replaced by a stub that says so.
"""

from __future__ import annotations

import json
import re
import secrets
from typing import Any

KINDS = ("REPORT", "SUMMARY", "RECORD")
MAX_LINE = 60_000

_SECRET_KEY = re.compile(r"(api_?key|authorization|token|secret|password|private_?key|mnemonic)", re.IGNORECASE)
_LINE = re.compile(
    r"^(?:[^\t]*\t[^\t]*\t)?"  # job and step columns of `gh run view --log`
    r"(?:﻿)?(?:\d{4}-\d{2}-\d{2}T[0-9:.]+Z )?"  # the runner's timestamp
    r"WIF_(NONCE|REPORT|SUMMARY|RECORD) ([0-9a-f]{16})(?: (.*))?$"
)


def new_nonce() -> str:
    return secrets.token_hex(8)


def redact(value: Any) -> Any:
    """A copy with every non-empty value under a key-like name replaced. A string stored as JSON (a
    ``*_json`` column of the session store) is read, redacted and written back."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if _SECRET_KEY.search(str(k)) and v not in (None, "", [], {}):
                out[k] = "<redacted>"
            elif str(k).endswith("_json") and isinstance(v, str):
                try:
                    out[k] = json.dumps(redact(json.loads(v)), sort_keys=True)
                except json.JSONDecodeError:
                    out[k] = v
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def nonce_line(nonce: str) -> str:
    return f"WIF_NONCE {nonce}"


def line(kind: str, nonce: str, payload: dict[str, Any]) -> str:
    if kind not in KINDS:
        raise ValueError(f"unknown marker kind {kind}")
    text = json.dumps(redact(payload), sort_keys=True, default=str, ensure_ascii=True)
    if len(text) > MAX_LINE:
        stub = {"cut": True, "chars": len(text), "kind": payload.get("kind"), "tool": payload.get("tool")}
        text = json.dumps(stub, sort_keys=True)
    return f"WIF_{kind} {nonce} {text}"


def parse(log_text: str) -> dict[str, Any]:
    """Reports, summary and records of one run from its log text (timestamps before the marker are fine)."""
    out: dict[str, Any] = {"nonce": None, "reports": [], "summaries": [], "records": [], "ignored": 0, "unreadable": 0}
    for raw in log_text.splitlines():
        match = _LINE.match(raw.rstrip("\r"))
        if not match:
            continue
        kind, nonce, body = match.groups()
        if kind == "NONCE":
            if out["nonce"] is None:
                out["nonce"] = nonce
            elif nonce != out["nonce"]:
                out["ignored"] += 1
            continue
        if out["nonce"] is None or nonce != out["nonce"]:
            out["ignored"] += 1
            continue
        try:
            value = json.loads(body or "")
        except json.JSONDecodeError:
            out["unreadable"] += 1
            continue
        if not isinstance(value, dict):
            out["unreadable"] += 1
            continue
        out[{"REPORT": "reports", "SUMMARY": "summaries", "RECORD": "records"}[kind]].append(value)
    return out
