"""Everything the video shows is read here, from files. Nothing is written by hand except captions.

Inputs: the explain run's job log (marked lines, see ``wif/logmark.py``), optionally the report JSON the
run produced and the run's metadata JSON, plus ``docs/BUILDING-BLOCKS-TESTED.md`` and ``README.md``.
``final_problems`` lists why this input may not be used for the final video; the build refuses a final
render while the list is not empty.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from wif import logmark, schema

CUT_SECONDS = 5.0  # a gap in the log longer than this is shown as a stated time cut
MAX_ROWS = 14

_EVENT = re.compile(
    r"^(?:[^\t]*\t[^\t]*\t)?\ufeff?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?Z "
    r"WIF_(NONCE|REPORT|SUMMARY|RECORD|PART) ([0-9a-f]{16})(?: (.*))?$"
)


class InputError(RuntimeError):
    pass


def _moment(text: str, fraction: str | None) -> datetime:
    base = datetime.strptime(text, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    micro = int((fraction or "0")[:6].ljust(6, "0"))
    return base.replace(microsecond=micro)


def _iso(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        base, fraction = re.match(r"(.{19})(?:\.(\d+))?", str(text)).groups()
        return _moment(base, fraction)
    except (ValueError, AttributeError):
        return None


def events(log_text: str, nonce: str) -> list[dict[str, Any]]:
    """Marked lines of the run (first nonce only) with the runner's own timestamp, in log order."""
    out: list[dict[str, Any]] = []
    split_seen: set[str] = set()
    for raw in log_text.splitlines():
        match = _EVENT.match(raw.rstrip("\r"))
        if not match:
            continue
        stamp, fraction, kind, line_nonce, body = match.groups()
        if line_nonce != nonce:
            continue
        payload = None
        if kind == "PART":
            piece = re.match(r"^(REPORT|SUMMARY|RECORD) ([0-9a-f]{8}) ([0-9]{1,3})/", body or "")
            if not piece or piece.group(2) in split_seen:
                continue
            split_seen.add(piece.group(2))
            kind = piece.group(1)
        elif kind in ("RECORD", "REPORT", "SUMMARY"):
            try:
                payload = json.loads(body or "")
            except json.JSONDecodeError:
                payload = None
        out.append({"time": _moment(stamp, fraction), "kind": kind, "payload": payload})
    return out


def fmt_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 60:
        return f"{seconds:.0f} s" if seconds >= 10 else f"{seconds:.1f} s"
    whole = int(round(seconds))
    if whole < 3600:
        return f"{whole // 60} min {whole % 60:02d} s"
    return f"{whole // 3600} h {(whole % 3600) // 60:02d} min"


def _content(record: dict[str, Any]) -> dict[str, Any]:
    try:
        tool = (record.get("response") or {}).get("tool") or {}
        value = json.loads(tool.get("content") or "")
        return value if isinstance(value, dict) else {}
    except (json.JSONDecodeError, TypeError, AttributeError):
        return {}


def _record_row(record: dict[str, Any]) -> dict[str, Any]:
    args = record.get("arguments") or {}
    action = args.get("action") or "call"
    where = ""
    if args.get("block_identifier") is not None:
        block = str(args["block_identifier"])
        where = f" @ {block}" if block == "latest" else f" @ block {block}"
    refs = (record.get("response") or {}).get("artifact_refs") or []
    ref_text = str(refs[0].get("ref")) if refs and isinstance(refs[0], dict) else ""
    actor = "pipeline" if "/wif-pipeline/" in ref_text else ""
    ok = (record.get("response") or {}).get("ok")
    code = _content(record).get("error_code")
    status = record.get("status")
    result = "ok" if ok else (f"error {code} ({status})" if code else f"error ({status})")
    if code == "SIMULATION_REVERTED":
        ok, result = None, "reverted again, as on chain"  # the answer a replay of a failure should give
    return {"type": "row", "text": f"{record.get('tool')} \u00b7 {action}{where}", "result": result, "ok": ok if ok is None else bool(ok), "actor": actor}


def _store_rows(record: dict[str, Any], fallback: datetime) -> list[tuple[datetime, dict[str, Any]]]:
    """What one stored message of the model's session says, at the time the store gives it.

    The run prints the store after the turn, so the log's own time would put every model step at the end.
    """
    row = record.get("row") or {}
    moment = _iso(row.get("created_at")) or fallback
    rewrite = str(row.get("session_id") or "").endswith("-format")
    if row.get("role") == "inbound":
        text = "first answer sent back for rewriting, no tools" if rewrite else "evidence and instructions sent to the model"
        return [(moment, {"type": "row", "text": text, "result": "", "ok": None, "actor": "agent"})]
    if row.get("role") != "outbound":
        return []
    meta = row.get("metadata_json")
    try:
        meta = json.loads(meta) if isinstance(meta, str) else (meta or {})
        results = meta.get("tool_results") or []
        results = json.loads(results) if isinstance(results, str) else results
    except (json.JSONDecodeError, AttributeError):
        results = []
    out = []
    for call in results if isinstance(results, list) else []:
        action = (call.get("data") or {}).get("action") or "call"
        out.append((moment, {"type": "row", "text": f"{call.get('tool_name')} \u00b7 {action}", "result": "ok" if call.get("ok") else "error",
                             "ok": bool(call.get("ok")), "actor": "model"}))
    out.append((moment, {"type": "row", "text": "typed answer" if rewrite else "answer", "result": "", "ok": None, "actor": "model"}))
    return out


def timeline(evs: list[dict[str, Any]], run: dict[str, Any]) -> list[dict[str, Any]]:
    """Rows of the agent-run scene: the log's own events, with every gap over CUT_SECONDS stated."""
    items: list[tuple[datetime, dict[str, Any]]] = []
    for ev in evs:
        kind, payload = ev["kind"], ev["payload"]
        if kind == "RECORD" and isinstance(payload, dict):
            if payload.get("kind") == "store_row":
                items.extend(_store_rows(payload, ev["time"]))
                continue
            row = _record_row(payload)
        elif kind == "REPORT":
            mode = ((payload or {}).get("written_by") or {}).get("mode")
            row = {"type": "row", "text": "report written" + (f" \u00b7 mode {mode}" if mode else ""), "result": "", "ok": None, "actor": ""}
        else:
            continue
        items.append((ev["time"], row))
    items.sort(key=lambda pair: pair[0])
    if not items:
        return []
    origin = items[0][0]
    rows: list[dict[str, Any]] = []
    previous = None
    for moment, row in items:
        if previous is not None and (moment - previous).total_seconds() > CUT_SECONDS:
            rows.append({"type": "cut", "text": f"{fmt_duration((moment - previous).total_seconds())} of log time not shown", "seconds": (moment - previous).total_seconds()})
        row = dict(row)
        row["clock"] = moment.strftime("%H:%M:%S.") + f"{moment.microsecond // 100000}"
        row["since"] = f"+{(moment - origin).total_seconds():.1f} s"
        row["_at"] = moment
        rows.append(row)
        previous = moment
    return _compress(rows)


def _compress(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(rows) <= MAX_ROWS:
        return rows
    # Cut at event rows only: a stated time cut ("cut" row) carries no time of its own.
    start, stop = 5, len(rows) - 6
    while start > 0 and rows[start - 1]["type"] != "row":
        start -= 1
    while stop < len(rows) and rows[stop]["type"] != "row":
        stop += 1
    head, tail, hidden = rows[:start], rows[stop:], rows[start:stop]
    real = [r for r in hidden if r["type"] == "row"]
    span = tail[0]["_at"] - head[-1]["_at"] if head and tail else None
    text = f"{len(real)} more log events and {fmt_duration(span.total_seconds()) if span else 'some time'} not shown"
    return head + [{"type": "cut", "text": text, "seconds": span.total_seconds() if span else 0.0}] + tail


def tool_counts(report: dict[str, Any]) -> dict[str, int]:
    calls = (report.get("evidence") or {}).get("tool_calls") or []
    out = {"total": len(calls), "pipeline": 0, "model": 0, "ok": 0, "error": 0}
    for call in calls:
        out["model" if call.get("by") == "model" else "pipeline"] += 1
        out["ok" if call.get("ok") else "error"] += 1
    return out


# --- docs ---------------------------------------------------------------------------------------------


def _plain(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    return text.replace("`", "").replace("**", "").strip()


def finding(doc_text: str, finding_id: str) -> dict[str, Any]:
    """One ``### BB-n.`` section of the tested-blocks file: its title and its ``- **Label:** text`` bullets."""
    match = re.search(rf"^### ({re.escape(finding_id)})\. (.+)$", doc_text, re.M)
    if not match:
        raise InputError(f"finding {finding_id} not found in the building-blocks file")
    rest = doc_text[match.end():]
    nxt = re.search(r"^#{2,3} ", rest, re.M)
    body = rest[: nxt.start()] if nxt else rest
    fields: dict[str, str] = {}
    for label, value in re.findall(r"^- \*\*([^*]+?):\*\* (.+)$", body, re.M):
        fields[label.strip()] = _plain(value)
    return {"id": match.group(1), "title": _plain(match.group(2)), "fields": fields}


def first_sentence(text: str) -> str:
    match = re.search(r"(?<=[a-z0-9\)])\.(?:\s|$)", text)
    return text[: match.start() + 1] if match else text


def readme_parts(readme: str) -> dict[str, Any]:
    intro = re.search(r"^# .+\n\n((?:.+\n)+)", readme, re.M)
    intro_text = " ".join(intro.group(1).split()) if intro else ""
    intro_text = first_sentence(intro_text) if intro_text else ""
    run = re.search(r"^## Run it\n\n(.*?)(?=^## )", readme, re.M | re.S)
    run_text = run.group(1) if run else ""
    lead = re.match(r"([^\n]+\.)\n", run_text)
    steps: dict[str, str] = {}
    for name, rest in re.findall(r"^- `([a-z\-]+)` (.+(?:\n  .+)*)", run_text, re.M):
        steps[name] = first_sentence(_plain(" ".join(rest.split())))
    return {"intro": intro_text, "lead": lead.group(1) if lead else "", "steps": steps}


# --- the whole input ----------------------------------------------------------------------------------


def load(log_path: Path, repo: Path, report_path: Path | None = None, run_path: Path | None = None,
         finding_id: str = "BB-1") -> dict[str, Any]:
    text = log_path.read_text(encoding="utf-8")
    parsed = logmark.parse(text)
    if parsed["nonce"] is None:
        raise InputError("the log has no marked lines")
    if len(parsed["summaries"]) != 1:
        raise InputError(f"the log has {len(parsed['summaries'])} summaries, expected one")
    if not parsed["reports"]:
        raise InputError("the log has no report")
    summary = parsed["summaries"][0]
    reports = parsed["reports"]
    report = next((r for r in reports if (r.get("written_by") or {}).get("mode") == "model"), reports[0])
    problems: list[str] = []
    reasons: list[str] = []

    if report_path is not None:
        given = json.loads(report_path.read_text(encoding="utf-8"))
        if given.get("tx_hash") != report.get("tx_hash") and not any(r.get("tx_hash") == given.get("tx_hash") for r in reports):
            raise InputError("the report file is for a transaction the log does not contain")
        same = next(r for r in reports if r.get("tx_hash") == given.get("tx_hash"))
        if given != same:
            problems.append("the report file differs from the report printed in the log")
        report = given
    errors = schema.validate(report)
    if errors:
        problems.append(f"the report does not pass the schema: {errors[:2]}")

    run: dict[str, Any] = {"id": str((summary.get("run") or {}).get("id") or ""), "url": (summary.get("run") or {}).get("url") or "",
                           "sha": (summary.get("run") or {}).get("sha") or "", "started": None, "completed": None, "conclusion": None}
    if run_path is None:
        guess = log_path.with_name(log_path.name.replace(".log.txt", ".json"))
        run_path = guess if guess.exists() and guess != log_path else None
    if run_path is not None:
        meta = json.loads(run_path.read_text(encoding="utf-8"))
        run["started"] = (meta.get("job") or {}).get("started_at")
        run["completed"] = (meta.get("job") or {}).get("completed_at")
        run["conclusion"] = (meta.get("run") or {}).get("conclusion")
        if str((meta.get("run") or {}).get("id")) != run["id"]:
            problems.append("run metadata names another run than the log's summary")
        if run["conclusion"] != "success":
            problems.append(f"the run's conclusion is {run['conclusion']!r}, not 'success'")
    else:
        problems.append("no run metadata file (conclusion and job times unknown)")

    written = report.get("written_by") or {}
    counts = tool_counts(report)
    if "fixtures" in log_path.parts:
        reasons.append("recorded test fixture")
        problems.append("the input is a recorded test fixture")
    if summary.get("no_model"):
        reasons.append("no-model run")
        problems.append("the run was started with no_model")
    if written.get("mode") != "model" or not written.get("model"):
        reasons.append("report by rules")
        problems.append("the report is not written by a model")
    if int(summary.get("written_by_model") or 0) < 1:
        problems.append("the summary counts no model-written report")
    if (summary.get("kill_check") or {}).get("status") not in (None, "pass"):
        problems.append(f"kill check status is {(summary.get('kill_check') or {}).get('status')!r}")
    if not any(c.get("by") == "model" and c.get("ok") for c in (report.get("evidence") or {}).get("tool_calls") or []):
        problems.append("no working tool call made by the model is listed in the report")

    doc_text = (repo / "docs" / "BUILDING-BLOCKS-TESTED.md").read_text(encoding="utf-8")
    if re.search(r"^TODO: model run result", doc_text, re.M):
        problems.append("docs/BUILDING-BLOCKS-TESTED.md still has the 'TODO: model run result' line")
    evs = events(text, parsed["nonce"])
    return {
        "report": report, "summary": summary, "run": run, "rows": timeline(evs, run), "counts": counts,
        "events": evs, "finding": finding(doc_text, finding_id), "repro": repro_rows(repo),
        "readme": readme_parts((repo / "README.md").read_text(encoding="utf-8")),
        "final_problems": problems, "rehearsal_reasons": reasons, "log_name": log_path.name,
    }


def repro_rows(repo: Path) -> list[dict[str, str]]:
    """The three answers printed by ``repro/pruned_block.py``, from its recorded output on 0.1.27."""
    text = (repo / "repro" / "pruned_block-0.1.27.txt").read_text(encoding="utf-8")
    rows = [{"name": n, "ok": ok, "code": code, "details": details} for n, ok, code, details in
            re.findall(r"^([a-zA-Z ]+): ok=(True|False) error_code=(\S+) details=(.+)$", text, re.M)]
    if len(rows) != 3 or "look the same: True" not in text:
        raise InputError("the recorded repro output does not show the three answers")
    return rows
