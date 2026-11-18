"""The archive on the data branch: every report kept, an index by cause class, a board of the last
hour, and the run ledger. Standard library only; it runs in the archive job, which has no model, no
key and no OpenMinion.

Layout of the data branch (the page reads these files; nothing on it is executed):

    reports/<tx_hash>.json   the report kept for each failed transaction
    index.json               one entry per report and the counts since the first archived run
    board.json               the last hour's failures by cause class, or the empty state
    runs.json                the run ledger, one entry per archived run

Rules:

- Reports come only from a finished ``explain`` run's own log (``wif/logmark.py``): the run's summary
  must name this run, every report must be in the summary and pass ``schema/report.schema.json``.
- Index entries and the board carry no account field (no sender, target or named address): the board
  is by cause class, never by account. The report files keep the addresses the explorer shows.
- A transaction explained again (in a later run, or twice in one run) keeps one report: a model-written
  one wins over a rules one, and otherwise the newer one wins.
- The board's hour ends where the last run to finish ended.
- A run that was never archived (its archive job cancelled by the next one) is picked up by
  ``missing_runs``; a finished run refused for good is listed in ``skipped.json`` and not fetched again.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import logmark, schema

INDEX_SCHEMA = "why-it-failed/archive-index/v1"
BOARD_SCHEMA = "why-it-failed/board/v1"
RUNS_SCHEMA = "why-it-failed/runs/v1"
WINDOW_MINUTES = 60
EMPTY_TEXT = "No failures in the last hour."
TX_HASH = re.compile(r"^0x[0-9a-f]{64}$")
USER_AGENT = "readonly-client/1.0"


class ArchiveError(RuntimeError):
    pass


def _time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- reading a run --------------------------------------------------------------------------------


def check_run(parsed: dict[str, Any], run: dict[str, Any]) -> tuple[list[dict], dict, list[str]]:
    """Reports and summary of one run from its parsed log, and what was refused (with the reason).

    Raises ArchiveError when the log cannot be trusted as this run's output at all."""
    run_id = str(run.get("id") or "")
    summaries = parsed.get("summaries") or []
    if parsed.get("nonce") is None or not summaries:
        raise ArchiveError("the log has no marked summary (a run from before wif/logmark.py, or one that did not finish)")
    if len(summaries) != 1:
        raise ArchiveError(f"the log has {len(summaries)} marked summaries, expected one")
    summary = summaries[0]
    if str((summary.get("run") or {}).get("id") or "") != run_id:
        raise ArchiveError(f"the summary names run {(summary.get('run') or {}).get('id')!r}, not {run_id}")
    named = [str(h) for h in summary.get("tx_hashes") or []]
    refused: list[str] = []
    kept: dict[str, dict] = {}
    for report in parsed.get("reports") or []:
        tx = str(report.get("tx_hash") or "")
        if not TX_HASH.match(tx):
            refused.append(f"{tx[:80]!r}: not a transaction hash")
            continue
        if tx not in named:
            refused.append(f"{tx}: not in the run's summary")
            continue
        errors = schema.validate(report)
        if errors:
            refused.append(f"{tx}: schema errors {errors[:3]}")
            continue
        # The same hash can be explained twice in one run (--tx-hashes TX,TX): the same rule as across runs.
        if tx not in kept or prefer(_ranked(report), _ranked(kept[tx])):
            kept[tx] = report
    missing = [h for h in named if h not in kept and not any(r.startswith(h) for r in refused)]
    refused.extend(f"{h}: named in the summary but no marked report" for h in missing)
    return list(kept.values()), summary, refused


# --- the files --------------------------------------------------------------------------------------


def entry(report: dict[str, Any], run: dict[str, Any], block_time: str | None) -> dict[str, Any]:
    """The index line for one report. No account field: see the module rules."""
    return {
        "tx_hash": report["tx_hash"],
        "block_number": report["block_number"],
        "block_time": block_time,
        "cause_class": report["cause"]["class"],
        "rule": report["cause"]["rule"],
        "state_check": report["evidence"]["state_check"],
        "written_by": report["written_by"]["mode"],
        "provider": report["written_by"]["provider"],
        "model": report["written_by"]["model"],
        "method": report["call"]["method"] or report["call"]["selector"],
        "contract_name": report["call"]["contract_name"],
        "who": report["action"]["who"],
        "revert_kind": report["revert"]["kind"],
        "explorer_url": report["evidence"]["explorer_url"],
        "report_generated_at": report["generated_at"],
        "report_path": f"reports/{report['tx_hash']}.json",
        "run_id": str(run.get("id") or ""),
        "run_url": run.get("html_url"),
    }


def _ranked(report: dict[str, Any]) -> dict[str, Any]:
    return {"written_by": report["written_by"]["mode"], "report_generated_at": report.get("generated_at")}


def prefer(new: dict[str, Any], old: dict[str, Any]) -> bool:
    """Whether a new index entry for the same transaction replaces the kept one."""
    if new["written_by"] != old["written_by"]:
        return new["written_by"] == "model"
    return str(new["report_generated_at"]) > str(old["report_generated_at"])


def counts(entries: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(entries)

    def tally(key: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for e in entries:
            out[e[key]] = out.get(e[key], 0) + 1
        return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))

    confirmed = sum(1 for e in entries if e["state_check"] == "confirmed_at_block")
    by_model = sum(1 for e in entries if e["written_by"] == "model")
    return {
        "failures_explained": total,
        "by_class": tally("cause_class"),
        "state_check": tally("state_check"),
        "confirmed_at_block": confirmed,
        "confirmed_at_block_share": round(confirmed / total, 3) if total else None,
        "written_by_model": by_model,
        "written_by_rules": total - by_model,
        "written_by_model_share": round(by_model / total, 3) if total else None,
    }


def board(entries: list[dict[str, Any]], latest_run: dict[str, Any] | None, *, at: datetime,
          window_minutes: int = WINDOW_MINUTES) -> dict[str, Any]:
    """The last hour's failures by cause class, measured by block time. A failure whose block time is
    unknown is not counted, and the board says how many those are."""
    start = at - timedelta(minutes=window_minutes)
    inside, unknown = [], 0
    for e in entries:
        moment = _time(e.get("block_time"))
        if moment is None:
            unknown += 1
        elif start <= moment <= at:
            inside.append(e)
    groups: dict[str, list[dict]] = {}
    for e in inside:
        groups.setdefault(e["cause_class"], []).append(e)
    rows = []
    for cause, items in groups.items():
        newest = max(items, key=lambda e: (e["block_time"], e["block_number"]))
        rows.append({"cause_class": cause, "count": len(items), "newest_tx": newest["tx_hash"],
                     "newest_block_time": newest["block_time"], "newest_report_path": newest["report_path"]})
    rows.sort(key=lambda r: (-r["count"], r["cause_class"]))
    return {
        "schema": BOARD_SCHEMA,
        "window_minutes": window_minutes,
        "window_start": _stamp(start),
        "window_end": _stamp(at),
        "failures": len(inside),
        "by_class": rows,
        "empty": not inside,
        "empty_text": EMPTY_TEXT if not inside else None,
        "block_time_unknown": unknown,
        "counts_only": "failures the archived runs explained, by the time of their block",
        "latest_run": latest_run,
    }


def ledger_entry(summary: dict[str, Any], run: dict[str, Any], job: dict[str, Any] | None,
                 *, archived: int, refused: list[str], now: datetime) -> dict[str, Any]:
    started, finished = _time((job or {}).get("started_at")), _time((job or {}).get("completed_at"))
    minutes = math.ceil((finished - started).total_seconds() / 60) if started and finished else None
    kill = summary.get("kill_check") or {}
    return {
        "run_id": str(run.get("id") or ""),
        "attempt": run.get("run_attempt"),
        "run_url": run.get("html_url"),
        "event": run.get("event"),
        "sha": run.get("head_sha"),
        "created_at": run.get("created_at"),
        "job_started_at": (job or {}).get("started_at"),
        "job_completed_at": (job or {}).get("completed_at"),
        "job_minutes": minutes,
        "conclusion": (job or {}).get("conclusion") or run.get("conclusion"),
        "head": summary.get("head"),
        "scan": summary.get("scan"),
        "provider": None if summary.get("no_model") else summary.get("provider"),
        "model": None if summary.get("no_model") else summary.get("model"),
        "no_model": bool(summary.get("no_model")),
        "reports": summary.get("reports"),
        "archived": archived,
        "refused": refused[:10],
        "written_by_model": summary.get("written_by_model"),
        "by_class": summary.get("by_class"),
        "kill_check": {"status": kill.get("status"), "reason": str(kill.get("reason") or "")[:300]},
        "problems": len(summary.get("problems") or []),
        "archived_at": _stamp(now),
    }


def _read(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def merge(data_dir: Path, *, reports: list[dict], summary: dict, run: dict, job: dict | None,
          refused: list[str], block_times: dict[int, str | None], now: datetime) -> dict[str, Any]:
    """Add one run to the data directory and rewrite the index, the board and the ledger."""
    index = _read(data_dir / "index.json", {"entries": []})
    entries = {e["tx_hash"]: e for e in index.get("entries", [])}
    outcome = {"added": [], "replaced": [], "kept_older": []}
    for report in reports:
        tx = report["tx_hash"]
        if not TX_HASH.match(tx):
            raise ArchiveError(f"refusing file name for {tx[:80]!r}")
        new = entry(report, run, block_times.get(report["block_number"]))
        old = entries.get(tx)
        if old is not None and not prefer(new, old):
            if old.get("block_time") is None and new["block_time"] is not None:
                old["block_time"] = new["block_time"]
            outcome["kept_older"].append(tx)
            continue
        if old is not None and new["block_time"] is None:
            new["block_time"] = old.get("block_time")
        entries[tx] = new
        _write(data_dir / new["report_path"], report)
        outcome["replaced" if old is not None else "added"].append(tx)

    runs = _read(data_dir / "runs.json", {"runs": []})
    line = ledger_entry(summary, run, job, archived=len(reports), refused=refused, now=now)
    ledger = [r for r in runs.get("runs", []) if (r["run_id"], r.get("attempt")) != (line["run_id"], line["attempt"])]
    ledger.append(line)
    ledger.sort(key=lambda r: (str(r.get("created_at") or ""), r["run_id"]))

    ordered = sorted(entries.values(), key=lambda e: (-int(e["block_number"]), e["tx_hash"]))
    since = ledger[0].get("created_at") if ledger else None
    _write(data_dir / "index.json", {
        "schema": INDEX_SCHEMA,
        "chain_id": summary.get("chain_id"),
        "since": since,
        "updated_at": _stamp(now),
        "counts": counts(ordered),
        "entries": ordered,
    })
    # The board ends where the last run to finish ended (a re-run can finish after a newer run).
    latest = max(ledger, key=lambda r: (str(r.get("job_completed_at") or r.get("created_at") or ""), r["run_id"]))
    at = _time(latest.get("job_completed_at")) or _time(latest.get("created_at")) or now
    latest_run = {k: latest.get(k) for k in ("run_id", "run_url", "job_completed_at", "provider", "model", "no_model", "written_by_model")}
    latest_run["kill_check"] = latest.get("kill_check", {}).get("status")
    _write(data_dir / "board.json", board(ordered, latest_run, at=at))
    _write(data_dir / "runs.json", {"schema": RUNS_SCHEMA, "runs": ledger})
    return outcome


# --- GitHub and the chain ----------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - urllib signature
        return None


class GitHub:
    """Read-only calls for one repository with the job's token. A log download answers with a
    redirect to a signed address on another host; that address is fetched without the token."""

    def __init__(self, repo: str, token: str, api: str = "https://api.github.com",
                 opener: Callable[..., Any] | None = None, plain: Callable[..., Any] | None = None) -> None:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ArchiveError(f"not a repository name: {repo!r}")
        self.repo, self.token, self.api = repo, token, api.rstrip("/")
        self._open = opener or urllib.request.build_opener(_NoRedirect).open
        self._plain = plain or urllib.request.urlopen

    def _request(self, path: str) -> urllib.request.Request:
        return urllib.request.Request(f"{self.api}/repos/{self.repo}/{path}", headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": USER_AGENT,
        })

    def get(self, path: str) -> Any:
        with self._open(self._request(path), timeout=30) as response:
            return json.loads(response.read())

    def job_log(self, job_id: int) -> str:
        try:
            with self._open(self._request(f"actions/jobs/{int(job_id)}/logs"), timeout=60) as response:
                return response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code not in (301, 302, 303, 307, 308):
                raise
            location = exc.headers.get("Location", "")
        if not location.startswith("https://"):
            raise ArchiveError("the log redirect is not an https address")
        request = urllib.request.Request(location, headers={"User-Agent": USER_AGENT})
        with self._plain(request, timeout=60) as response:
            return response.read().decode("utf-8", "replace")


def explain_run(github: GitHub, run_id: str) -> tuple[dict, dict | None, str]:
    """The run, its explain job and that job's log, after checking it is a finished explain run of
    this repository's main branch."""
    if not re.fullmatch(r"[0-9]{1,20}", str(run_id)):
        raise ArchiveError(f"not a run id: {str(run_id)[:40]!r}")
    run = github.get(f"actions/runs/{run_id}")
    if run.get("path") != ".github/workflows/explain.yml" or run.get("name") != "explain":
        raise ArchiveError(f"run {run_id} is not an explain run ({run.get('path')})")
    if run.get("status") != "completed":
        raise ArchiveError(f"run {run_id} has not finished ({run.get('status')})")
    if run.get("head_branch") != "main":
        raise ArchiveError(f"run {run_id} ran on {run.get('head_branch')!r}, not main")
    jobs = github.get(f"actions/runs/{run_id}/jobs?per_page=50").get("jobs") or []
    job = next((j for j in jobs if j.get("name") == "explain"), None)
    if job is None:
        raise ArchiveError(f"run {run_id} has no explain job")
    return run, job, github.job_log(job["id"])


CATCH_UP_LIMIT = 20


def missing_runs(github: Any, ledger: dict[str, Any], *, limit: int = 10,
                 skipped: list[dict[str, Any]] | None = None) -> list[str]:
    """Ids of the latest finished explain runs on main that the ledger does not hold yet (a later
    attempt of an archived run counts as missing), leaving out those already refused for good.

    An archive run that was cancelled by the next one (concurrency) loses nothing: the next archive
    run picks its explain run up here."""
    per_page = max(1, min(int(limit), CATCH_UP_LIMIT))
    runs = github.get(f"actions/workflows/explain.yml/runs?branch=main&status=completed&per_page={per_page}")
    have = {(str(r.get("run_id")), str(r.get("attempt"))) for r in ledger.get("runs", [])}
    have |= {(str(r.get("run_id")), str(r.get("attempt"))) for r in skipped or []}
    out = []
    for run in runs.get("workflow_runs") or []:
        key = (str(run.get("id")), str(run.get("run_attempt")))
        if key not in have and key[0] not in out:
            out.append(key[0])
    return out


def block_times(rpc: Any, numbers: list[int]) -> dict[int, str | None]:
    """Block number -> block time from the chain's own blocks (one batch, read only)."""
    numbers = sorted(set(int(n) for n in numbers))
    if not numbers:
        return {}
    out: dict[int, str | None] = {}
    try:
        results = rpc.batch("eth_getBlockByNumber", [[hex(n), False] for n in numbers])
    except Exception:  # noqa: BLE001 - the board says how many block times are unknown
        return {n: None for n in numbers}
    for number, block in zip(numbers, results):
        try:
            out[number] = _stamp(datetime.fromtimestamp(int(block["timestamp"], 16), tz=timezone.utc))
        except (TypeError, KeyError, ValueError):
            out[number] = None
    return out


def archive_run(*, data_dir: Path, run: dict, job: dict | None, log_text: str, rpc: Any = None,
                now: datetime | None = None) -> dict[str, Any]:
    parsed = logmark.parse(log_text)
    reports, summary, refused = check_run(parsed, run)
    times = block_times(rpc, [r["block_number"] for r in reports]) if rpc is not None else {}
    outcome = merge(data_dir, reports=reports, summary=summary, run=run, job=job, refused=refused,
                    block_times=times, now=now or datetime.now(timezone.utc))
    outcome.update({"refused": refused, "ignored_lines": parsed["ignored"], "unreadable_lines": parsed["unreadable"],
                    "records": len(parsed["records"])})
    return outcome
