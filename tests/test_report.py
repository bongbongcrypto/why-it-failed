import copy
import dataclasses
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from tests.fakes import FakeRpc, FixtureGateway, all_fixture_names, load
from wif import abi, pipeline, schema
from wif.registry import load as load_registry
from wif.report import ModelVerdict, build_report, check_model_claims, to_markdown

REGISTRY = load_registry()
NOW = datetime(2026, 11, 17, 12, 0, 0, tzinfo=timezone.utc)


def collect(name, decode_with=None):
    fixture = load(name)
    gateway = FixtureGateway(fixture, decode_with=decode_with)
    facts, verdict = pipeline.collect(
        fixture["transaction"]["hash"],
        gateway=gateway,
        registry=REGISTRY,
        chain_id=4485770,
        rpc=FakeRpc(fixture),
        explorer_detail=fixture["explorer"],
    )
    facts.explorer_url = f"https://explorer.cortensor.network/tx/{fixture['transaction']['hash']}"
    return facts, verdict, gateway


def local_values(function_abi, data):
    return [a["value"] for a in abi.decode_calldata(function_abi, data).arguments]


class PipelineOnRecordedFailuresTest(unittest.TestCase):
    def test_all_fixtures_give_valid_reports(self):
        for name in all_fixture_names():
            with self.subTest(name=name):
                facts, verdict, _ = collect(name)
                report = build_report(facts, verdict, now=NOW)
                self.assertEqual(schema.validate(report), [])
                self.assertEqual(report["written_by"]["mode"], "rules")
                self.assertIn(report["evidence"]["state_check"], {"same_revert_at_latest"})

    def test_newest_failure_end_to_end(self):
        facts, verdict, gateway = collect("0x8b31a892", decode_with=local_values)
        report = build_report(facts, verdict, now=NOW)
        self.assertEqual(report["call"]["method"], "reportTaskCompletion")
        self.assertEqual(report["call"]["contract_name"], "CognitiveLevel")
        self.assertEqual(report["call"]["decoded_by"], "blockchain.debug")
        self.assertEqual(report["revert"], {"kind": "error_string", "reason": "CL: Node not registered", "data": None, "source": "explorer"})
        self.assertEqual(report["cause"]["class"], "not_registered")
        self.assertEqual(report["action"]["who"], "sender")
        self.assertEqual(report["action"]["who_address"], "0x81a1fcd75d3ceb240011a3e8cfb04c2455aa6d1d")
        sims = report["evidence"]["simulations"]
        self.assertEqual([s["outcome"] for s in sims], ["state_missing", "reverted"])
        self.assertEqual(sims[1]["reason"], "CL: Node not registered")
        self.assertEqual(report["evidence"]["state_check"], "same_revert_at_latest")
        tools = [(t["tool"], t["action"]) for t in report["evidence"]["tool_calls"]]
        self.assertEqual(tools, [
            ("blockchain.inspect", "transaction"),
            ("blockchain.inspect", "receipt"),
            ("blockchain.debug", "decode_calldata"),
            ("blockchain.debug", "simulate_call"),
            ("blockchain.debug", "simulate_call"),
        ])
        self.assertEqual(report["gas"], {"limit": 15000000, "used": 66341, "all_used": False})
        self.assertIn("inferred from the matching revert text", report["limits"][0])
        self.assertIn("CL: Node not registered", to_markdown(report))

    def test_unknown_method_id_reported_raw(self):
        facts, verdict, gateway = collect("0xeaf75f38")
        report = build_report(facts, verdict, now=NOW)
        self.assertEqual(report["call"]["selector"], "0x1c0b04c7")
        self.assertIsNone(report["call"]["method"])
        self.assertIsNone(report["call"]["arguments"])
        self.assertEqual(report["call"]["decoded_by"], "none")
        self.assertNotIn("decode_calldata", [a.get("action") for _, a in gateway.calls])
        self.assertTrue(any("raw ID" in line for line in report["limits"]))

    def test_tool_decode_falls_back_to_local_decoder(self):
        facts, _, _ = collect("0x18b77ecc", decode_with=None)
        self.assertEqual(facts.decoded_by, "local")
        self.assertEqual([a["value"] for a in facts.arguments], ["172", "2166", False])


class SchemaRefusalTest(unittest.TestCase):
    """Starts from the valid report of the sibling test and breaks one field each time."""

    def setUp(self):
        facts, verdict, _ = collect("0x8b31a892", decode_with=local_values)
        self.report = build_report(facts, verdict, now=NOW)
        self.assertEqual(schema.validate(self.report), [])

    def broken(self, mutate):
        report = copy.deepcopy(self.report)
        mutate(report)
        return schema.validate(report)

    def test_unknown_cause_class(self):
        errors = self.broken(lambda r: r["cause"].__setitem__("class", "bad_luck"))
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("$.cause.class: 'bad_luck' is not one of"))

    def test_uppercase_hash(self):
        errors = self.broken(lambda r: r.__setitem__("tx_hash", r["tx_hash"].upper().replace("0X", "0x")))
        self.assertEqual(errors, ["$.tx_hash: does not match ^0x[0-9a-f]{64}$"])

    def test_extra_field(self):
        errors = self.broken(lambda r: r["action"].__setitem__("blame", "someone"))
        self.assertEqual(errors, ["$.action: unexpected field blame"])

    def test_missing_field(self):
        errors = self.broken(lambda r: r.pop("limits"))
        self.assertEqual(errors, ["$: missing limits"])

    def test_schema_file_is_the_contract(self):
        # The JSON file on disk is what the validator reads.
        raw = json.loads(Path(schema.SCHEMA_PATH).read_text(encoding="utf-8"))
        self.assertEqual(raw["$id"], "why-it-failed/report/v1")


class ModelClaimCheckTest(unittest.TestCase):
    """A model may write the summary, who and what to do, within the limits SPEC.md sets."""

    def setUp(self):
        self.facts, self.verdict, _ = collect("0x8b31a892", decode_with=local_values)
        self.node = next(a["value"] for a in self.facts.arguments if a["type"] == "address")
        self.good = ModelVerdict(
            summary=f"reportTaskCompletion reverted because node {self.node} is not registered in CognitiveLevel.",
            who="named_account",
            who_address=self.node,
            what_to_do="The node operator should register the node, or the reporter should stop reporting tasks for it.",
        )

    def test_accepted(self):
        self.assertIsNone(check_model_claims(self.good, self.facts, "same_revert_at_latest"))
        report = build_report(self.facts, self.verdict, model=self.good, provider="local", model_name="m", model_seconds=3.0, now=NOW)
        self.assertEqual(report["written_by"]["mode"], "model")
        self.assertEqual(report["action"]["who_address"], self.node)
        self.assertEqual(report["cause"]["class"], "not_registered")
        self.assertEqual(schema.validate(report), [])

    def test_nobody_against_the_rule_is_flagged(self):
        nobody = dataclasses.replace(self.good, who="nobody", who_address=None, what_to_do="No further action required.")
        report = build_report(self.facts, self.verdict, model=nobody, now=NOW)
        self.assertEqual((report["written_by"]["mode"], report["action"]["who"]), ("model", "nobody"))
        line = next(line for line in report["limits"] if "nobody has to act" in line)
        self.assertIn("points to sender", line)
        self.assertIn(self.verdict.what_to_do, line)
        self.assertEqual(schema.validate(report), [])
        agrees = build_report(self.facts, self.verdict, model=self.good, now=NOW)
        self.assertFalse(any("nobody has to act" in line for line in agrees["limits"]))

    def test_invented_address(self):
        bad = dataclasses.replace(self.good, summary=self.good.summary + " Funds went to 0x" + "ab" * 20 + ".")
        self.assertEqual(check_model_claims(bad, self.facts, "same_revert_at_latest"), "text names an address that is not in the transaction")
        report = build_report(self.facts, self.verdict, model=bad, now=NOW)
        self.assertEqual(report["written_by"]["mode"], "rules")
        self.assertEqual(report["written_by"]["model_error"], "model answer dropped: text names an address that is not in the transaction")

    def test_confirmation_not_backed_by_evidence(self):
        bad = dataclasses.replace(self.good, summary="The state read confirmed the node is not registered.")
        self.assertEqual(check_model_claims(bad, self.facts, "same_revert_at_latest"), "summary claims confirmation the evidence does not give")
        self.assertIsNone(check_model_claims(bad, self.facts, "confirmed_at_block"))

    def test_named_account_must_be_an_argument(self):
        bad = dataclasses.replace(self.good, who_address=self.facts.from_address)
        self.assertEqual(check_model_claims(bad, self.facts, "same_revert_at_latest"), "named_account must be an address argument of the call")

    def test_money_amount(self):
        bad = dataclasses.replace(self.good, what_to_do="Spend $5 to register the node again.")
        self.assertEqual(check_model_claims(bad, self.facts, "same_revert_at_latest"), "what_to_do states a money amount")

    def test_link(self):
        bad = dataclasses.replace(self.good, what_to_do="See https://example.org for how to register the node.")
        self.assertEqual(check_model_claims(bad, self.facts, "same_revert_at_latest"), "what_to_do contains a link")

class SampleReportTest(unittest.TestCase):
    """The sample in examples/ is the archived report of a real run, and its Markdown is what the code prints."""

    def setUp(self):
        folder = Path(__file__).resolve().parents[1] / "examples"
        self.report = json.loads((folder / "report-0x6410b9f3.json").read_text(encoding="utf-8"))
        self.markdown = (folder / "report-0x6410b9f3.md").read_text(encoding="utf-8")

    def test_markdown_matches_the_json(self):
        self.assertEqual(to_markdown(self.report), self.markdown)

    def test_a_replay_that_reverted_is_not_called_failed(self):
        self.assertIn("reverted on replay", self.markdown)
        self.report["evidence"]["simulations"][0]["outcome"] = "unavailable"
        self.assertNotIn("reverted on replay", to_markdown(self.report))


if __name__ == "__main__":
    unittest.main()
