"""Tool answers recorded in Actions, replayed through unwrap and the pipeline.

tests/fixtures/runs/44209554564.log.txt holds the marked lines of a no-model explain run (2026-11-18, commit
5a1d27c) on 0x8b31a892...: the five tool requests with the runtime's raw answers (WIF_RECORD), the
report and the summary. tests/fixtures/openminion/decode_calldata_0x8b31a892.json is the decode_calldata
record from that run on its own. tests/fixtures/openminion/model_turn_44210117835.json holds the session
store rows of a model run on the runner model (same transaction). These are real answers, so the fakes in tests/fakes.py are checked
against them here instead of against shapes read from the source.
"""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from tests.fakes import FakeRpc, FixtureGateway, load
from tests.test_report import REGISTRY, local_values
from wif import logmark, omtrace, pipeline, schema
from wif.agent import split_model_calls, unwrap
from wif.report import build_report

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TX = "0x8b31a892c3a06b261516f6a6b370132415798827a2d6fb8b4129064b06fb0211"


def recorded_run():
    return logmark.parse((FIXTURES / "runs" / "44209554564.log.txt").read_text(encoding="utf-8"))


def key(tool, args):
    return tool, args.get("action"), args.get("block_identifier")


class ReplayGateway:
    """Answers each request with the runtime answer recorded for the same tool, action and block."""

    def __init__(self, records):
        self.answers = {key(r["tool"], r["arguments"]): r["response"] for r in records}
        self.calls = []

    def __call__(self, tool, args):
        self.calls.append(key(tool, args))
        return unwrap(json.loads(json.dumps(self.answers[key(tool, args)])))


class RecordedDecodeTest(unittest.TestCase):
    def setUp(self):
        self.record = json.loads((FIXTURES / "openminion" / "decode_calldata_0x8b31a892.json").read_text(encoding="utf-8"))

    def test_the_values_sit_in_tool_data_arguments(self):
        tool = self.record["response"]["tool"]
        self.assertNotIn("arguments", self.record["response"])
        self.assertEqual(tool["data"]["function_signature"], "reportTaskCompletion(address,uint8,bool,uint256)")
        self.assertEqual(unwrap(self.record["response"])["data"]["arguments"],
                         ["0x0000000000000000000000000000000000000000", "0", False, "0"])

    def test_the_fake_answers_in_the_recorded_shape(self):
        fixture = load("0x8b31a892")
        fake = FixtureGateway(fixture, decode_with=local_values)
        args = {"action": "decode_calldata", "function_abi": REGISTRY.lookup("0xbf419393", fixture["transaction"]["to"]).abi, "data": fixture["transaction"]["input"]}
        got, real = fake("blockchain.debug", args), unwrap(self.record["response"])
        self.assertEqual(sorted(got), sorted(real))
        self.assertEqual(sorted(got["data"]), sorted(real["data"]))
        self.assertEqual([str(v).lower() for v in got["data"]["arguments"]],
                         [str(v).lower() for v in real["data"]["arguments"]])

    def test_the_recorded_one_is_the_one_in_the_run_log(self):
        records = recorded_run()["records"]
        self.assertEqual([r for r in records if r["arguments"]["action"] == "decode_calldata"], [self.record])


class ReplayTest(unittest.TestCase):
    def test_replayed_answers_give_the_report_the_run_printed(self):
        parsed = recorded_run()
        fixture = load("0x8b31a892")
        gateway = ReplayGateway(parsed["records"])
        facts, verdict = pipeline.collect(TX, gateway=gateway, registry=REGISTRY, chain_id=4485770,
                                          rpc=FakeRpc(fixture), explorer_detail=fixture["explorer"])
        facts.explorer_url = f"https://explorer.cortensor.network/tx/{TX}"
        report = build_report(facts, verdict, now=datetime(2026, 11, 18, 0, 39, 49, tzinfo=timezone.utc))
        printed = parsed["reports"][0]
        self.assertEqual(schema.validate(report), [])
        self.assertEqual(len(gateway.calls), 5)
        for field in ("call", "cause", "revert"):
            self.assertEqual(report[field], printed[field], field)
        self.assertEqual(report["evidence"]["simulations"], printed["evidence"]["simulations"])
        self.assertEqual(report["evidence"]["state_check"], printed["evidence"]["state_check"])
        self.assertEqual(report["call"]["decoded_by"], "blockchain.debug")

    def test_the_recorded_receipt_is_a_failure(self):
        receipt = next(r for r in recorded_run()["records"] if r["arguments"]["action"] == "receipt")
        result = unwrap(receipt["response"])
        self.assertIs(result["ok"], True)
        self.assertEqual((result["data"]["status"], result["data"]["state"]), (0, "reverted"))

    def test_recorded_simulations_are_failures_with_their_codes(self):
        sims = [unwrap(r["response"]) for r in recorded_run()["records"] if r["arguments"]["action"] == "simulate_call"]
        self.assertEqual([(s["ok"], s["error"]["code"]) for s in sims],
                         [(False, "RPC_UNAVAILABLE"), (False, "SIMULATION_REVERTED")])
        self.assertEqual(sims[1]["error"]["details"]["revert"]["reason"], "CL: Node not registered")


MAIN, FORMAT = "wif-8b31a892c3a0-0", "wif-8b31a892c3a0-0-format"


def rebuilt_store(root):
    """The session store of run 44210117835, rebuilt from the rows it printed (WIF_RECORD store_row)."""
    recorded = json.loads((FIXTURES / "openminion" / "model_turn_44210117835.json").read_text(encoding="utf-8"))
    for record in recorded["rows"]:
        database = root / record["database"]
        database.parent.mkdir(parents=True, exist_ok=True)
        row = record["row"]
        columns = sorted(row)
        connection = sqlite3.connect(database)
        connection.execute(f"CREATE TABLE IF NOT EXISTS {record['table']} ({', '.join(columns)})")
        connection.execute(f"INSERT INTO {record['table']} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                           [row[c] for c in columns])
        connection.commit()
        connection.close()
    return recorded["rows"]


class RecordedModelTurnTest(unittest.TestCase):
    """A real model turn on the runner model: three tool calls the model chose, then a runtime stop."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.rows = rebuilt_store(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_model_calls_are_read_back_with_their_actions(self):
        calls, outside = split_model_calls(omtrace.tool_results(self.root, session_id=MAIN, prefix=None))
        # The failed call carries no action; its data names the operation that failed.
        self.assertEqual([(c["tool"], c["action"], c["ok"]) for c in calls], [
            ("blockchain.inspect", "receipt", True),
            ("blockchain.debug", "decode_revert", True),
            ("blockchain.inspect", "chain_read", False),
        ])
        self.assertEqual(outside, [])

    def test_the_format_session_stored_no_tool_call(self):
        self.assertEqual(omtrace.tool_results(self.root, session_id=FORMAT, prefix=None), [])

    def test_the_runtime_stop_is_read_from_the_store(self):
        self.assertEqual(omtrace.stop_reasons(self.root, MAIN), ["act_adaptive_duplicate_tool_calls"])
        self.assertEqual(omtrace.stop_reasons(self.root, FORMAT), [])


if __name__ == "__main__":
    unittest.main()
