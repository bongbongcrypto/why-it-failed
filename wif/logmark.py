"""Marked lines in the job log: how a run's reports and recorded shapes leave the runner.

The explain job has no artifact upload (it would be the repo's first third-party action), so it prints
one JSON object per line behind a marker, and the archive job reads the run's log back:

    WIF_NONCE <nonce>
    WIF_REPORT <nonce> {...}
    WIF_SUMMARY <nonce> {...}
    WIF_RECORD <nonce> {...}
    WIF_PART <nonce> <kind> <id> <i>/<n> <piece of the JSON text>

A marker counts only at the start of a log line (after the runner's timestamp, or the job and step
columns of ``gh run view --log``), so GitHub's echo of a step's ``env:`` values cannot plant one. The
nonce is drawn when the run starts, before any chain data is read, and the parser keeps only lines
carrying the first nonce it sees. Text written on chain (revert reasons, string arguments) reaches the
same log through other prints, but it was written before the run and cannot carry the nonce, so a
line planted that way is ignored. Values under key-like names are redacted. ``line`` replaces a line
longer than ``MAX_LINE`` by a stub that says so (used for records, which are diagnostics); ``lines``
splits a long report or summary into numbered base64 parts that ``parse`` joins back, so no report is lost
to its length. A payload of more than ``MAX_PARTS`` parts becomes the stub, and a split payload with a
part missing counts as unreadable.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
from typing import Any

KINDS = ("REPORT", "SUMMARY", "RECORD")
MAX_LINE = 60_000
MAX_PARTS = 40

_SECRET_KEY = re.compile(r"(api_?key|authorization|token|secret|password|private_?key|mnemonic)", re.IGNORECASE)
_LINE = re.compile(
    r"^(?:[^\t]*\t[^\t]*\t)?"  # job and step columns of `gh run view --log`
    r"(?:﻿)?(?:\d{4}-\d{2}-\d{2}T[0-9:.]+Z )?"  # the runner's timestamp
    r"WIF_(NONCE|REPORT|SUMMARY|RECORD|PART) ([0-9a-f]{16})(?: (.*))?$"
)
_PART = re.compile(r"^(REPORT|SUMMARY|RECORD) ([0-9a-f]{8}) ([0-9]{1,3})/([0-9]{1,3}) ([A-Za-z0-9+/=]+)$")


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


def _text(kind: str, payload: dict[str, Any]) -> str:
    if kind not in KINDS:
        raise ValueError(f"unknown marker kind {kind}")
    return json.dumps(redact(payload), sort_keys=True, default=str, ensure_ascii=True)


def _stub(text: str, payload: dict[str, Any]) -> str:
    return json.dumps({"cut": True, "chars": len(text), "kind": payload.get("kind"), "tool": payload.get("tool")}, sort_keys=True)


def line(kind: str, nonce: str, payload: dict[str, Any]) -> str:
    text = _text(kind, payload)
    if len(text) > MAX_LINE:
        text = _stub(text, payload)
    return f"WIF_{kind} {nonce} {text}"


def lines(kind: str, nonce: str, payload: dict[str, Any]) -> list[str]:
    """One ordinary line, or numbered parts when the JSON text is longer than ``MAX_LINE``."""
    text = _text(kind, payload)
    if len(text) <= MAX_LINE:
        return [f"WIF_{kind} {nonce} {text}"]
    # Base64 so that no piece starts or ends with a space a log viewer might trim.
    encoded = base64.b64encode(text.encode("ascii")).decode("ascii")
    pieces = [encoded[i:i + MAX_LINE] for i in range(0, len(encoded), MAX_LINE)]
    if len(pieces) > MAX_PARTS:
        return [f"WIF_{kind} {nonce} {_stub(text, payload)}"]
    part_id = secrets.token_hex(4)
    return [f"WIF_PART {nonce} {kind} {part_id} {i}/{len(pieces)} {piece}" for i, piece in enumerate(pieces, start=1)]


def parse(log_text: str) -> dict[str, Any]:
    """Reports, summary and records of one run from its log text (timestamps before the marker are fine)."""
    out: dict[str, Any] = {"nonce": None, "reports": [], "summaries": [], "records": [], "ignored": 0, "unreadable": 0}
    parts: dict[str, dict[str, Any]] = {}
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
        if kind == "PART":
            piece = _PART.match(body or "")
            if piece is None:
                out["unreadable"] += 1
                continue
            real_kind, part_id, index, total, chunk = piece.groups()
            entry = parts.setdefault(part_id, {"kind": real_kind, "total": int(total), "pieces": {}})
            bad = (entry["kind"] != real_kind or entry["total"] != int(total) or not 1 <= int(index) <= int(total)
                   or int(total) > MAX_PARTS or int(index) in entry["pieces"])
            if bad:
                entry["broken"] = True
                continue
            entry["pieces"][int(index)] = chunk
            if len(entry["pieces"]) < entry["total"] or entry.get("broken"):
                continue
            entry["done"] = True
            try:
                joined = "".join(entry["pieces"][i] for i in range(1, entry["total"] + 1))
                kind, body = real_kind, base64.b64decode(joined, validate=True).decode("ascii")
            except (binascii.Error, UnicodeDecodeError):
                out["unreadable"] += 1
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
    out["unreadable"] += sum(1 for entry in parts.values() if not entry.get("done"))
    return out
