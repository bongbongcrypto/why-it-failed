"""State-check outcomes, chain text in the output, and the model claim check.

The fixtures under tests/fixtures/cortensor/ are real failures that all end in
``same_revert_at_latest``. The variants here are SYNTHETIC: one recorded fixture
with one simulation answer replaced, so every state-check outcome runs through
``pipeline.collect`` at least once. They are labelled as synthetic in each test.
"""

import copy
import dataclasses
import unittest

from tests.fakes import FakeRpc, FixtureGateway, load
from tests.test_report import NOW, REGISTRY, local_values
from wif import pipeline, schema
from wif.chain import RpcError
from wif.report import ModelVerdict, build_report, check_model_claims, state_check, to_markdown


def error_string(text: str) -> str:
    raw = text.encode("utf-8")
    padded = raw + b"\0" * (-len(raw) % 32)
    return "0x08c379a0" + (32).to_bytes(32, "big").hex() + len(raw).to_bytes(32, "big").hex() + padded.hex()


def reverts(text: str) -> dict:
    return {"ok": False, "error": {"code": 3, "data": error_string(text), "message": f"execution reverted: {text}"}}


SUCCEEDS = {"ok": True, "result": "0x"}


class OutageRpc(FakeRpc):
    """The balance read at the block fails for a reason other than pruned state."""

    def call(self, method, params):
        if method == "eth_getBalance":
            raise RpcError(method, {"code": -32603, "message": "upstream timeout"})
        return super().call(method, params)


def synthetic(name, *, block_before=None, latest=None, explorer_text=None, rpc=FakeRpc, decode_with=local_values):
    fixture = copy.deepcopy(load(name))
    if block_before is not None:
        fixture["eth_call_block_before"] = block_before
    if latest is not None:
        fixture["eth_call_latest"] = latest
    if explorer_text is not None:
        fixture["explorer"]["revert_reason"]["parameters"][0]["value"] = explorer_text
    facts, verdict = pipeline.collect(
        fixture["transaction"]["hash"],
        gateway=FixtureGateway(fixture, decode_with=decode_with),
        registry=REGISTRY,
        chain_id=4485770,
        rpc=rpc(fixture),
        explorer_detail=fixture["explorer"],
    )
    return facts, verdict


def report_of(facts, verdict, **kwargs):
    report = build_report(facts, verdict, now=NOW, **kwargs)
    return report


GONE = "no longer kept"


class StateCheckOutcomesTest(unittest.TestCase):
    """Every outcome of SPEC.md section 3, each from a synthetic variant of the newest recorded failure."""

    def test_recorded_case_says_state_gone(self):
        report = report_of(*synthetic("0x8b31a892"))
        self.assertEqual(report["evidence"]["state_check"], "same_revert_at_latest")
        self.assertIn(GONE, report["limits"][0])

    def test_synthetic_confirmed_at_block(self):
        same = load("0x8b31a892")["eth_call_latest"]
        report = report_of(*synthetic("0x8b31a892", block_before=same))
        self.assertEqual(report["evidence"]["state_check"], "confirmed_at_block")
        self.assertEqual([s["outcome"] for s in report["evidence"]["simulations"]], ["reverted"])
        self.assertNotIn(GONE, report["limits"][0])

    def test_synthetic_call_succeeded_before_its_block(self):
        # An earlier transaction in the same block (or the new block's time) made the call fail.
        report = report_of(*synthetic("0x8b31a892", block_before=SUCCEEDS))
        self.assertEqual(report["evidence"]["state_check"], "succeeded_before_block")
        self.assertNotIn(GONE, report["limits"][0])
        self.assertIn("succeeded", report["limits"][0])
        self.assertEqual(schema.validate(report), [])

    def test_synthetic_race_on_a_wrong_state_failure_needs_nobody(self):
        report = report_of(*synthetic("0x65094ca9", block_before=SUCCEEDS))
        self.assertEqual(report["cause"]["class"], "wrong_state")
        self.assertEqual(report["evidence"]["state_check"], "succeeded_before_block")
        self.assertEqual((report["action"]["who"], report["action"]["who_address"]), ("nobody", None))

    def test_synthetic_different_revert_at_block(self):
        report = report_of(*synthetic("0x8b31a892", block_before=reverts("CL: Session closed")))
        self.assertEqual(report["evidence"]["state_check"], "different_revert_at_block")
        self.assertNotIn(GONE, report["limits"][0])
        self.assertEqual(schema.validate(report), [])

    def test_synthetic_cleared_at_latest(self):
        report = report_of(*synthetic("0x8b31a892", latest=SUCCEEDS))
        self.assertEqual(report["evidence"]["state_check"], "cleared_at_latest")
        self.assertIn(GONE, report["limits"][0])

    def test_synthetic_different_revert_at_latest(self):
        report = report_of(*synthetic("0x8b31a892", latest=reverts("CL: Session closed")))
        self.assertEqual(report["evidence"]["state_check"], "different_revert_at_latest")
        self.assertIn(GONE, report["limits"][0])

    def test_synthetic_outage_at_block_is_not_called_pruned(self):
        report = report_of(*synthetic("0x8b31a892", rpc=OutageRpc))
        self.assertEqual([s["outcome"] for s in report["evidence"]["simulations"]], ["rpc_error", "reverted"])
        self.assertEqual(report["evidence"]["state_check"], "same_revert_at_latest")
        self.assertNotIn(GONE, report["limits"][0])
        self.assertIn("RPC error", report["limits"][0])

    def test_no_simulation(self):
        self.assertEqual(state_check([], "x"), "not_attempted")


class DecoderCrossCheckTest(unittest.TestCase):
    def test_synthetic_disagreement_is_noted(self):
        def wrong_values(function_abi, data):
            values = local_values(function_abi, data)
            values[-1] = "999999"
            return values

        facts, _ = synthetic("0x8b31a892", decode_with=wrong_values)
        self.assertEqual(facts.decoded_by, "blockchain.debug")
        self.assertIn("Our own decoder and blockchain.debug disagree on the arguments; the blockchain.debug values are shown.", facts.notes)

    def test_agreement_adds_no_note(self):
        facts, _ = synthetic("0x8b31a892")
        self.assertFalse(any("disagree" in note for note in facts.notes))


class ChainTextTest(unittest.TestCase):
    """Revert text and string arguments are written by whoever sent the failing call."""

    def test_synthetic_long_revert_text_still_gives_a_valid_report(self):
        facts, verdict = synthetic("0x8b31a892", explorer_text="CL: Node not registered " + "x" * 700)
        report = report_of(facts, verdict)
        self.assertEqual(schema.validate(report), [])
        self.assertLessEqual(len(report["revert"]["reason"]), 500)
        self.assertTrue(any("shortened" in line for line in report["limits"]))

    def test_synthetic_markdown_and_html_in_revert_text_are_escaped(self):
        facts, verdict = synthetic("0x8b31a892", explorer_text="Node not registered [claim your COR](https://claim.example/x) <img src=x onerror=alert(1)>")
        rendered = to_markdown(report_of(facts, verdict))
        self.assertNotIn("](https://", rendered)
        self.assertNotIn("<img", rendered)
        self.assertNotIn("https://claim.example", rendered)


class ClaimCheckWideningTest(unittest.TestCase):
    """Starts from the answer accepted in test_report.ModelClaimCheckTest.test_accepted."""

    def setUp(self):
        self.facts, self.verdict = synthetic("0x8b31a892")
        self.node = next(a["value"] for a in self.facts.arguments if a["type"] == "address")
        self.good = ModelVerdict(
            summary=f"reportTaskCompletion reverted because node {self.node} is not registered in CognitiveLevel.",
            who="named_account",
            who_address=self.node,
            what_to_do="The node operator should register the node, or the reporter should stop reporting tasks for it.",
        )
        self.assertIsNone(check_model_claims(self.good, self.facts, "same_revert_at_latest"))

    def refused(self, **change):
        return check_model_claims(dataclasses.replace(self.good, **change), self.facts, "same_revert_at_latest")

    def test_token_amounts(self):
        for text in ("Send 5 ETH to register the node again.", "Stake 100 COR before reporting again.",
                     "Fund the node with 1e18 wei first.", "Top up 0.5 ether, then retry the report."):
            with self.subTest(text=text):
                self.assertEqual(self.refused(what_to_do=text), "what_to_do states a money amount")

    def test_bare_domains(self):
        for text in ("Register the node at explorer.example.xyz/claim first.", "Read cortensor.network for the steps."):
            with self.subTest(text=text):
                self.assertEqual(self.refused(what_to_do=text), "what_to_do contains a link")

    def test_other_confirmation_words(self):
        for text in ("The re-run verified that the node is not registered.", "This proves the node is not registered."):
            with self.subTest(text=text):
                self.assertEqual(self.refused(summary=text), "summary claims confirmation the evidence does not give")

    def test_negated_confirmation_is_allowed(self):
        self.assertIsNone(self.refused(summary="The cause is not verified at the failure's block; the node looks unregistered now."))

    def test_instructions_to_verify_are_allowed(self):
        for text in ("Verify the node is registered, then retry the report.",
                     "Confirm the node registration before reporting again."):
            with self.subTest(text=text):
                self.assertIsNone(self.refused(what_to_do=text))

    def test_token_counts_are_not_money(self):
        self.assertIsNone(self.refused(summary="reportTaskCompletion reverted after the node reported 0 tokens of work; it is not registered."))

    def test_method_names_with_dots_are_not_links(self):
        self.assertIsNone(self.refused(summary="reportTaskCompletion reverted: blockchain.debug shows the node is not registered."))

    def test_named_account_is_marked_as_named_in_the_call(self):
        report = build_report(self.facts, self.verdict, model=self.good, provider="local", model_name="m", model_seconds=1.0, now=NOW)
        self.assertEqual(report["action"]["who"], "named_account")
        self.assertTrue(any("named in the call" in line for line in report["limits"]))


if __name__ == "__main__":
    unittest.main()
