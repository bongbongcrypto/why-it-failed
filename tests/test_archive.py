"""The archive: reports read from a run's own log, kept on the data branch with an index, a board of the
last hour and a run ledger. The first tests replay a real no-model run (tests/fixtures/runs/)."""

import contextlib
import copy
import io
import json
import re
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path

import wif.__main__ as cli
from wif import archive, logmark

RUNS = Path(__file__).resolve().parent / "fixtures" / "runs"
LOG = RUNS / "44209554564.log.txt"
SAVED = json.loads((RUNS / "44209554564.json").read_text(encoding="utf-8"))
TX = "0x8b31a892c3a06b261516f6a6b370132415798827a2d6fb8b4129064b06fb0211"
BLOCK = 2840984
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")
NOW = datetime(2026, 11, 18, 1, 0, 0, tzinfo=timezone.utc)


def recorded():
    return logmark.parse(LOG.read_text(encoding="utf-8"))


def run_meta(run_id="44209554564", created="2026-11-18T00:39:04Z", completed="2026-11-18T00:39:52Z"):
    run = dict(SAVED["run"], id=int(run_id), created_at=created)
    job = dict(SAVED["job"], completed_at=completed)
    return run, job


def log_for(run_id, reports, *, nonce="0123456789abcdef", tx_hashes=None, extra=""):
    summary = copy.deepcopy(recorded()["summaries"][0])
    summary["run"]["id"] = str(run_id)
    summary["tx_hashes"] = [r["tx_hash"] for r in reports] if tx_hashes is None else tx_hashes
    lines = [logmark.nonce_line(nonce)] + [logmark.line("REPORT", nonce, r) for r in reports]
    lines.append(extra) if extra else None
    lines.append(logmark.line("SUMMARY", nonce, summary))
    return "\n".join(f"2026-11-18T00:40:00.0000000Z {line}" for line in lines) + "\n"


def model_written(report, generated_at):
    out = copy.deepcopy(report)
    out["written_by"] = {"mode": "model", "provider": "local", "model": "qwen3-1.7b", "model_seconds": 900.0, "model_error": None}
    out["generated_at"] = generated_at
    return out


class FakeRpc:
    def __init__(self, stamps):
        self.stamps, self.asked = stamps, []

    def batch(self, method, params_list):
        self.asked.append((method, params_list))
        return [{"timestamp": hex(self.stamps[int(p[0], 16)])} if int(p[0], 16) in self.stamps else RuntimeError("x")
                for p in params_list]


def files(root):
    return {name: json.loads((root / name).read_text(encoding="utf-8")) for name in ("index.json", "board.json", "runs.json")}


class RecordedRunTest(unittest.TestCase):
    def test_the_smoke_run_is_archived(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run, job = SAVED["run"], SAVED["job"]
            outcome = archive.archive_run(data_dir=root, run=run, job=job, log_text=LOG.read_text(encoding="utf-8"), now=NOW)
            self.assertEqual((outcome["added"], outcome["refused"], outcome["records"]), ([TX], [], 5))
            kept = json.loads((root / "reports" / f"{TX}.json").read_text(encoding="utf-8"))
            self.assertEqual(kept, recorded()["reports"][0])
            got = files(root)
            entry = got["index.json"]["entries"][0]
            self.assertEqual((entry["cause_class"], entry["written_by"], entry["block_number"]), ("not_registered", "rules", BLOCK))
            self.assertEqual(got["index.json"]["counts"]["failures_explained"], 1)
            ledger = got["runs.json"]["runs"]
            self.assertEqual(len(ledger), 1)
            self.assertEqual((ledger[0]["run_id"], ledger[0]["job_minutes"], ledger[0]["no_model"], ledger[0]["provider"]),
                             ("44209554564", 1, True, None))

    def test_index_board_and_ledger_name_no_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive.archive_run(data_dir=root, run=SAVED["run"], job=SAVED["job"], log_text=LOG.read_text(encoding="utf-8"),
                                rpc=FakeRpc({BLOCK: 1794962100}), now=NOW)
            for name in ("index.json", "board.json", "runs.json"):
                text = (root / name).read_text(encoding="utf-8")
                self.assertEqual(ADDRESS.findall(text), [], name)
                self.assertNotIn("who_address", text)

    def test_the_cli_replays_a_saved_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = cli.main(["archive", "--data", tmp, "--log-file", str(LOG), "--run-file", str(RUNS / "44209554564.json"), "--no-rpc"])
            self.assertEqual(code, 0)
            self.assertTrue((Path(tmp) / "reports" / f"{TX}.json").is_file())

    def test_the_cli_says_why_a_run_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_file = Path(tmp) / "run.json"
            run_file.write_text(json.dumps({"run": dict(SAVED["run"], id=1), "job": SAVED["job"]}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["archive", "--data", str(Path(tmp) / "data"), "--log-file", str(LOG), "--run-file", str(run_file), "--no-rpc"])
            self.assertEqual(code, 1)
            self.assertIn("not archived: the summary names run '44209554564', not 1", out.getvalue())
            self.assertFalse((Path(tmp) / "data" / "index.json").exists())


class TrustTest(unittest.TestCase):
    def setUp(self):
        self.report = recorded()["reports"][0]

    def test_a_summary_of_another_run_is_refused(self):
        with self.assertRaises(archive.ArchiveError):
            archive.check_run(logmark.parse(log_for("999", [self.report])), {"id": 44209554564})

    def test_a_log_without_marked_lines_is_refused(self):
        with self.assertRaises(archive.ArchiveError):
            archive.check_run(logmark.parse("2026-11-18T00:40:00Z REPORT {}\n"), {"id": 1})

    def test_two_summaries_are_refused(self):
        text = log_for("5", [self.report])
        summary_line = text.strip().splitlines()[-1]
        with self.assertRaises(archive.ArchiveError):
            archive.check_run(logmark.parse(text + summary_line + "\n"), {"id": 5})

    def test_a_planted_report_with_another_nonce_is_not_read(self):
        planted = copy.deepcopy(self.report)
        planted["tx_hash"] = "0x" + "ab" * 32
        line = logmark.line("REPORT", "fedcba9876543210", planted)
        reports, _, refused = archive.check_run(logmark.parse(log_for("5", [self.report], extra=line)), {"id": 5})
        self.assertEqual([r["tx_hash"] for r in reports], [TX])
        self.assertEqual(refused, [])

    def test_a_report_the_summary_does_not_name_is_refused(self):
        other = copy.deepcopy(self.report)
        other["tx_hash"] = "0x" + "cd" * 32
        reports, _, refused = archive.check_run(logmark.parse(log_for("5", [self.report, other], tx_hashes=[TX])), {"id": 5})
        self.assertEqual([r["tx_hash"] for r in reports], [TX])
        self.assertEqual(refused, [f"{other['tx_hash']}: not in the run's summary"])

    def test_a_report_that_fails_the_schema_is_refused(self):
        bad = copy.deepcopy(self.report)
        bad["cause"]["class"] = "blame_someone"
        reports, _, refused = archive.check_run(logmark.parse(log_for("5", [bad])), {"id": 5})
        self.assertEqual(reports, [])
        self.assertTrue(refused[0].startswith(f"{TX}: schema errors"))

    def test_the_same_transaction_twice_in_one_run_keeps_the_model_report(self):
        # Review 1118 finding 7: --tx-hashes TX,TX, the first turn model-written, the second rules.
        model = model_written(self.report, "2026-11-18T00:39:00Z")
        reports, _, refused = archive.check_run(logmark.parse(log_for("5", [model, self.report], tx_hashes=[TX, TX])), {"id": 5})
        self.assertEqual([r["written_by"]["mode"] for r in reports], ["model"])
        self.assertEqual(refused, [])

    def test_a_named_report_missing_from_the_log_is_listed(self):
        missing = "0x" + "ef" * 32
        _, _, refused = archive.check_run(logmark.parse(log_for("5", [self.report], tx_hashes=[TX, missing])), {"id": 5})
        self.assertEqual(refused, [f"{missing}: named in the summary but no marked report"])


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.report = recorded()["reports"][0]
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, run_id, report, created, completed, stamps=None):
        run, job = run_meta(run_id, created, completed)
        return archive.archive_run(data_dir=self.root, run=run, job=job, log_text=log_for(run_id, [report]),
                                   rpc=FakeRpc(stamps or {}), now=NOW)

    def test_a_model_report_replaces_a_rules_one_even_when_older(self):
        self.add("1", self.report, "2026-11-18T00:39:04Z", "2026-11-18T00:40:00Z")
        outcome = self.add("2", model_written(self.report, "2026-11-01T00:00:00Z"), "2026-11-18T00:50:00Z", "2026-11-18T00:55:00Z")
        self.assertEqual(outcome["replaced"], [TX])
        kept = json.loads((self.root / "reports" / f"{TX}.json").read_text(encoding="utf-8"))
        self.assertEqual(kept["written_by"]["mode"], "model")

    def test_a_rules_report_does_not_replace_a_model_one(self):
        self.add("1", model_written(self.report, "2026-11-18T00:30:00Z"), "2026-11-18T00:29:00Z", "2026-11-18T00:31:00Z")
        outcome = self.add("2", self.report, "2026-11-18T00:39:04Z", "2026-11-18T00:40:00Z")
        self.assertEqual(outcome["kept_older"], [TX])
        index = files(self.root)["index.json"]
        self.assertEqual(index["counts"]["written_by_model"], 1)
        self.assertEqual(len(files(self.root)["runs.json"]["runs"]), 2)

    def test_the_same_run_twice_keeps_one_ledger_line(self):
        self.add("1", self.report, "2026-11-18T00:39:04Z", "2026-11-18T00:40:00Z")
        outcome = self.add("1", self.report, "2026-11-18T00:39:04Z", "2026-11-18T00:40:00Z")
        self.assertEqual(outcome["kept_older"], [TX])
        self.assertEqual(len(files(self.root)["runs.json"]["runs"]), 1)

    def test_a_later_run_fills_a_block_time_left_unknown(self):
        self.add("1", self.report, "2026-11-18T00:39:04Z", "2026-11-18T00:40:00Z")
        self.assertIsNone(files(self.root)["index.json"]["entries"][0]["block_time"])
        self.add("2", self.report, "2026-11-18T00:41:00Z", "2026-11-18T00:42:00Z", stamps={BLOCK: 1794962100})
        self.assertEqual(files(self.root)["index.json"]["entries"][0]["block_time"], "2026-11-18T00:35:00Z")


    def test_the_board_ends_at_the_latest_finished_run_not_the_latest_created(self):
        # Review 1118 finding 8: run A created 00:00 and re-run until 03:00, run B created 01:00, done 01:05.
        self.add("2", self.report, "2026-11-18T01:00:00Z", "2026-11-18T01:05:00Z")
        self.add("1", self.report, "2026-11-18T00:00:00Z", "2026-11-18T03:00:00Z")
        self.assertEqual(files(self.root)["board.json"]["window_end"], "2026-11-18T03:00:00Z")
        self.assertEqual(files(self.root)["board.json"]["latest_run"]["run_id"], "1")


class CatchUpTest(unittest.TestCase):
    """Review 1118 finding 5: a cancelled archive run must not lose a run for good. Each archive run
    also archives the finished explain runs the ledger does not have yet."""

    class Hub:
        def __init__(self, runs):
            self.runs, self.asked = runs, []

        def get(self, path):
            self.asked.append(path)
            return {"workflow_runs": self.runs}

    def test_finished_explain_runs_missing_from_the_ledger(self):
        runs = [{"id": 3, "run_attempt": 1}, {"id": 2, "run_attempt": 1}, {"id": 1, "run_attempt": 2}]
        hub = self.Hub(runs)
        ledger = {"runs": [{"run_id": "2", "attempt": 1}, {"run_id": "1", "attempt": 1}]}
        self.assertEqual(archive.missing_runs(hub, ledger, limit=10), ["3", "1"])
        self.assertEqual(hub.asked, ["actions/workflows/explain.yml/runs?branch=main&status=completed&per_page=10"])

    def test_the_limit_is_kept_small(self):
        hub = self.Hub([])
        archive.missing_runs(hub, {"runs": []}, limit=500)
        self.assertTrue(hub.asked[0].endswith("per_page=20"))


class BoardTest(unittest.TestCase):
    def entry(self, tx, cause, block_time, number=1):
        return {"tx_hash": tx, "cause_class": cause, "block_time": block_time, "block_number": number,
                "report_path": f"reports/{tx}.json"}

    def test_empty_state_when_nothing_failed_in_the_hour(self):
        at = datetime(2026, 11, 18, 2, 0, 0, tzinfo=timezone.utc)
        got = archive.board([self.entry("0xa", "paused", "2026-11-18T00:59:59Z")], None, at=at)
        self.assertEqual((got["empty"], got["empty_text"], got["failures"], got["by_class"]), (True, "No failures in the last hour.", 0, []))

    def test_counts_by_class_inside_the_window_by_block_time(self):
        at = datetime(2026, 11, 18, 2, 0, 0, tzinfo=timezone.utc)
        entries = [
            self.entry("0xa", "not_registered", "2026-11-18T01:10:00Z", 10),
            self.entry("0xb", "not_registered", "2026-11-18T01:50:00Z", 20),
            self.entry("0xc", "paused", "2026-11-18T01:00:00Z", 5),
            self.entry("0xd", "paused", "2026-11-18T00:30:00Z", 1),
            self.entry("0xe", "slippage", None, 30),
        ]
        got = archive.board(entries, None, at=at)
        self.assertEqual(got["failures"], 3)
        self.assertEqual([(r["cause_class"], r["count"], r["newest_tx"]) for r in got["by_class"]],
                         [("not_registered", 2, "0xb"), ("paused", 1, "0xc")])
        self.assertEqual((got["empty"], got["empty_text"], got["block_time_unknown"]), (False, None, 1))

    def test_the_board_is_measured_from_the_latest_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run, job = run_meta(completed="2026-11-18T00:39:52Z")
            # Block time 00:35:00, four minutes before the run ended: inside the hour.
            archive.archive_run(data_dir=root, run=run, job=job, log_text=LOG.read_text(encoding="utf-8"),
                                rpc=FakeRpc({BLOCK: 1794962100}), now=NOW)
            got = files(root)["board.json"]
            self.assertEqual((got["failures"], got["window_end"]), (1, "2026-11-18T00:39:52Z"))
            self.assertEqual(got["latest_run"]["run_id"], "44209554564")


class BlockTimeTest(unittest.TestCase):
    def test_one_batch_and_unknown_on_error(self):
        rpc = FakeRpc({BLOCK: 1794962100})
        got = archive.block_times(rpc, [BLOCK, BLOCK, 7])
        self.assertEqual(got, {7: None, BLOCK: "2026-11-18T00:35:00Z"})
        self.assertEqual(rpc.asked, [("eth_getBlockByNumber", [["0x7", False], [hex(BLOCK), False]])])

    def test_transport_failure_leaves_all_unknown(self):
        class Down:
            def batch(self, method, params):
                raise OSError("down")
        self.assertEqual(archive.block_times(Down(), [1, 2]), {1: None, 2: None})


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class GitHubTest(unittest.TestCase):
    def redirecting(self, location):
        def opener(request, timeout):
            self.api_requests.append(request)
            headers = Message()
            headers["Location"] = location
            raise urllib.error.HTTPError(request.full_url, 302, "Found", headers, None)
        return opener

    def plain(self, request, timeout):
        self.plain_requests.append(request)
        return Response(b"2026-11-18T00:40:00Z line\n")

    def setUp(self):
        self.api_requests, self.plain_requests = [], []

    def test_the_log_redirect_is_fetched_without_the_token(self):
        hub = archive.GitHub("owner/repo", "t0ken", opener=self.redirecting("https://logs.example/signed?sig=1"), plain=self.plain)
        self.assertEqual(hub.job_log(42), "2026-11-18T00:40:00Z line\n")
        self.assertEqual(self.api_requests[0].full_url, "https://api.github.com/repos/owner/repo/actions/jobs/42/logs")
        self.assertEqual(self.api_requests[0].get_header("Authorization"), "Bearer t0ken")
        self.assertEqual(self.plain_requests[0].full_url, "https://logs.example/signed?sig=1")
        self.assertIsNone(self.plain_requests[0].get_header("Authorization"))

    def test_a_plain_http_redirect_is_refused(self):
        hub = archive.GitHub("owner/repo", "t0ken", opener=self.redirecting("http://logs.example/x"), plain=self.plain)
        with self.assertRaises(archive.ArchiveError):
            hub.job_log(42)
        self.assertEqual(self.plain_requests, [])

    def test_a_bad_repository_name_is_refused(self):
        with self.assertRaises(archive.ArchiveError):
            archive.GitHub("owner/repo/../x", "t")


class ExplainRunTest(unittest.TestCase):
    class Hub:
        def __init__(self, run, jobs):
            self.run, self.jobs, self.logs = run, jobs, []

        def get(self, path):
            return {"jobs": self.jobs} if "/jobs" in path else self.run

        def job_log(self, job_id):
            self.logs.append(job_id)
            return "log"

    def test_a_finished_explain_run_on_main_is_read(self):
        hub = self.Hub(SAVED["run"], [{"id": 9, "name": "explain"}])
        run, job, text = archive.explain_run(hub, "44209554564")
        self.assertEqual((job["id"], text, hub.logs), (9, "log", [9]))

    def test_other_runs_are_refused(self):
        cases = {
            "another workflow": dict(SAVED["run"], path=".github/workflows/ci.yml", name="ci"),
            "not finished": dict(SAVED["run"], status="in_progress"),
            "another branch": dict(SAVED["run"], head_branch="feature"),
        }
        for label, run in cases.items():
            with self.subTest(label):
                hub = self.Hub(run, [{"id": 9, "name": "explain"}])
                with self.assertRaises(archive.ArchiveError):
                    archive.explain_run(hub, "44209554564")
                self.assertEqual(hub.logs, [])

    def test_a_bad_run_id_is_refused_before_any_request(self):
        with self.assertRaises(archive.ArchiveError):
            archive.explain_run(None, "1; rm -rf /")


if __name__ == "__main__":
    unittest.main()
