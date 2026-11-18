"""The kill check (plan section 11) passes only on a model-written report backed by tool calls that worked."""

import unittest

from tests.test_report import NOW, collect, local_values
import wif.__main__ as cli
from wif.report import ModelVerdict, build_report


def model_report(model_calls, provider="groq"):
    facts, verdict, _ = collect("0x8b31a892", decode_with=local_values)
    node = next(a["value"] for a in facts.arguments if a["type"] == "address")
    answer = ModelVerdict(
        summary=f"reportTaskCompletion reverted because node {node} is not registered in CognitiveLevel.",
        who="named_account",
        who_address=node,
        what_to_do="The node operator should register the node, or the reporter should stop reporting tasks for it.",
    )
    facts.tool_calls.extend(model_calls)
    report = build_report(facts, verdict, model=answer, provider=provider, model_name="m", model_seconds=3.0, now=NOW)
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

    def test_nothing_is_forced_on_the_runner_model(self):
        # llama.cpp drops the object form of tool_choice (logged "Wrong type supplied for parameter
        # 'tool_choice'"), so on provider local every model call was chosen by the model.
        result = cli.kill_check([model_report([call("blockchain.inspect", "receipt", True)], provider="local")])
        self.assertEqual((result["status"], result["model_calls_ok"], result["model_calls_chosen_ok"]), ("pass", 1, 1))
        self.assertIn("(0 forced, 1 chosen by the model)", result["reason"])

    def test_a_failed_check_still_counts_the_chosen_calls(self):
        # Run 44210117835: three model calls on the runner model, two worked, no model-written report.
        report = model_report([call("blockchain.inspect", "receipt", True), call("blockchain.debug", "decode_revert", True),
                               call("blockchain.inspect", "chain_read", False)], provider="local")
        report["written_by"]["mode"] = "rules"
        result = cli.kill_check([report])
        self.assertEqual((result["status"], result["model_calls_ok"], result["model_calls_chosen_ok"]), ("fail", 2, 2))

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


class ModelBudgetTest(unittest.TestCase):
    def test_the_kill_check_run_fits(self):
        self.assertIsNone(cli.model_budget_problem(no_model=False, max_failures=1, model_timeout=3600, format_timeout=900))

    def test_two_long_turns_do_not_fit(self):
        problem = cli.model_budget_problem(no_model=False, max_failures=2, model_timeout=2400, format_timeout=900)
        self.assertEqual(problem, "2 failure(s) x (2400 s turn + 900 s format pass) = 6600 s, over the job's 4500 s "
                                  "model budget; lower model_timeout or max_failures")

    def test_no_model_has_no_budget(self):
        self.assertIsNone(cli.model_budget_problem(no_model=True, max_failures=50, model_timeout=3600, format_timeout=900))

    def test_budget_matches_the_workflow_timeout(self):
        # 90 minutes in explain.yml minus about 5 for setup and the margin.
        from pathlib import Path
        text = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "explain.yml").read_text(encoding="utf-8")
        self.assertIn("timeout-minutes: 90", text)
        self.assertLessEqual(cli.JOB_MODEL_BUDGET_SECONDS + 5 * 60, 90 * 60)


if __name__ == "__main__":
    unittest.main()
