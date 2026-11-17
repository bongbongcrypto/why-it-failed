"""The kill check (plan section 11) passes only on a model-written report backed by tool calls that worked."""

import unittest

from tests.test_report import NOW, collect, local_values
import wif.__main__ as cli
from wif.report import ModelVerdict, build_report


def model_report(model_calls):
    facts, verdict, _ = collect("0x8b31a892", decode_with=local_values)
    node = next(a["value"] for a in facts.arguments if a["type"] == "address")
    answer = ModelVerdict(
        summary=f"reportTaskCompletion reverted because node {node} is not registered in CognitiveLevel.",
        who="named_account",
        who_address=node,
        what_to_do="The node operator should register the node, or the reporter should stop reporting tasks for it.",
    )
    facts.tool_calls.extend(model_calls)
    report = build_report(facts, verdict, model=answer, provider="local", model_name="m", model_seconds=3.0, now=NOW)
    assert report["written_by"]["mode"] == "model"
    return report


def call(tool, action, ok):
    return {"tool": tool, "action": action, "ok": ok, "by": "model"}


class KillCheckTest(unittest.TestCase):
    def test_passes_with_one_working_forced_call(self):
        result = cli.kill_check([model_report([call("blockchain.inspect", "receipt", True)])])
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["model_calls_ok"], 1)
        self.assertEqual(result["model_calls_chosen_ok"], 0)

    def test_fails_when_the_only_model_call_failed(self):
        result = cli.kill_check([model_report([call("blockchain.inspect", "receipt", False)])])
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["model_calls_ok"], 0)

    def test_counts_calls_the_model_chose_after_the_forced_one(self):
        result = cli.kill_check([model_report([
            call("blockchain.inspect", "receipt", True),
            call("blockchain.debug", "simulate_call", True),
            call("blockchain.debug", "simulate_call", False),
        ])])
        self.assertEqual((result["status"], result["model_calls_ok"], result["model_calls_chosen_ok"]), ("pass", 2, 1))

    def test_fails_on_a_rules_report(self):
        report = model_report([call("blockchain.inspect", "receipt", True)])
        report["written_by"]["mode"] = "rules"
        self.assertEqual(cli.kill_check([report])["status"], "fail")


class ExitCodeTest(unittest.TestCase):
    def setUp(self):
        self.reports = [model_report([call("blockchain.inspect", "receipt", True)])]
        self.passed = cli.kill_check(self.reports)

    def test_green_when_the_kill_check_passes(self):
        self.assertEqual(cli.exit_code(self.reports, [], self.passed, require_model=True), 0)

    def test_red_when_a_model_was_required_and_the_kill_check_failed(self):
        failed = {"status": "fail", "reason": "x"}
        self.assertEqual(cli.exit_code(self.reports, [], failed, require_model=True), 1)
        self.assertEqual(cli.exit_code(self.reports, [], failed, require_model=False), 0)

    def test_red_on_a_call_outside_the_allowlist(self):
        problems = ["0xabc: model called tools outside the allowlist: ['exec.run']"]
        self.assertEqual(cli.exit_code(self.reports, problems, self.passed, require_model=False), 1)

    def test_red_with_no_report(self):
        self.assertEqual(cli.exit_code([], [], {"status": "fail", "reason": "no report"}, require_model=False), 1)


if __name__ == "__main__":
    unittest.main()
