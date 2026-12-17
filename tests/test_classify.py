import unittest

from tests.fakes import all_fixture_names, load
from wif.chain import explorer_revert
from wif.classify import CAUSE_CLASSES, classify


def explorer_text(name):
    return explorer_revert(load(name)["explorer"])["text"]


class RecordedFailuresTest(unittest.TestCase):
    """Every recorded real failure gets the class a person reading the revert would give it."""

    EXPECTED = {
        "0x8b31a892": ("CL: Node not registered", "not_registered", "R01-not-registered"),
        "0x6b87fb29": ("CognitiveLevel: Invalid node address", "invalid_argument", "R08-invalid-arg"),
        "0x65094ca9": ("Session is not in precommitted state", "wrong_state", "R09-wrong-state"),
        "0x9daca36c": ("Session is not in start/submit state", "wrong_state", "R09-wrong-state"),
        "0x18b77ecc": ("The task is not committed status", "wrong_state", "R09-wrong-state"),
        "0x28962603": ("Task is already validated", "wrong_state", "R09-wrong-state"),
        "0xeaf75f38": ("Session has insufficient pending credit", "insufficient_funds", "R07-funds"),
    }

    def test_argument_over_a_maximum(self):
        # Seen live on 2026-12-17: prepare() with 11 prompts (0xabb12ad2...).
        verdict = classify(revert_kind="error_string", revert_text="Prompts is over maxPrompts limit",
                           error_name=None, gas_used=1, gas_limit=2)
        self.assertEqual((verdict.cause, verdict.rule_id), ("invalid_argument", "R08-invalid-arg"))

    def test_every_fixture_is_covered(self):
        self.assertEqual(sorted(self.EXPECTED), all_fixture_names())

    def test_recorded_failures(self):
        for name, (text, cause, rule) in self.EXPECTED.items():
            with self.subTest(name=name):
                self.assertEqual(explorer_text(name), text)
                verdict = classify(revert_kind="error_string", revert_text=text, gas_used=1, gas_limit=10)
                self.assertEqual((verdict.cause, verdict.rule_id), (cause, rule))


class DesignedFailuresTest(unittest.TestCase):
    """The designed failures of the Arbitrum Sepolia test contract (contracts/src/FailureLab.sol), with its error names."""

    def test_allowance(self):
        v = classify(revert_kind="custom_error", revert_text="DeskAllowanceTooLow(spender=0x1, allowance=0, needed=5)", error_name="DeskAllowanceTooLow")
        self.assertEqual((v.cause, v.who), ("insufficient_allowance", "sender"))

    def test_balance(self):
        # The seventh way a swap fails: approved, but the visitor holds too little LAB.
        v = classify(revert_kind="custom_error", revert_text="DeskBalanceTooLow(account=0x1, balance=0, needed=5)", error_name="DeskBalanceTooLow")
        self.assertEqual((v.cause, v.rule_id, v.who), ("insufficient_funds", "R07-funds", "sender"))

    def test_deadline(self):
        v = classify(revert_kind="custom_error", revert_text="DeadlinePassed(deadline=1, nowTime=2)", error_name="DeadlinePassed")
        self.assertEqual(v.cause, "deadline_passed")

    def test_custom_error_without_a_known_meaning(self):
        v = classify(revert_kind="custom_error", revert_text="QuotaExceeded(requested=51000000000000000000, maxPerSwap=50000000000000000000)", error_name="QuotaExceeded")
        self.assertEqual((v.cause, v.rule_id), ("custom_error", "R12-custom-error"))

    def test_paused(self):
        v = classify(revert_kind="custom_error", revert_text="EnforcedPause(desk=1)", error_name="EnforcedPause")
        self.assertEqual((v.cause, v.who), ("paused", "contract_admin"))

    def test_slippage(self):
        v = classify(revert_kind="custom_error", revert_text="SlippageExceeded(amountOut=90, minOut=95)", error_name="SlippageExceeded")
        self.assertEqual(v.cause, "slippage")

    def test_out_of_gas_needs_all_gas_used(self):
        v = classify(revert_kind="empty", revert_text=None, gas_used=50_000, gas_limit=50_000)
        self.assertEqual((v.cause, v.rule_id), ("out_of_gas", "R10-out-of-gas"))

    def test_empty_revert_with_gas_left_is_not_out_of_gas(self):
        # Sibling of the case above: one unit of gas left over.
        v = classify(revert_kind="empty", revert_text=None, gas_used=49_999, gas_limit=50_000)
        self.assertEqual((v.cause, v.rule_id), ("unknown", "R00-no-rule"))


class FallbackTest(unittest.TestCase):
    def test_panic(self):
        v = classify(revert_kind="panic", revert_text="Panic(0x11): arithmetic overflow or underflow")
        self.assertEqual((v.cause, v.who), ("panic", "contract_admin"))

    def test_unmatched_text_is_unknown(self):
        v = classify(revert_kind="error_string", revert_text="xyzzy")
        self.assertEqual((v.cause, v.rule_id, v.who), ("unknown", "R00-no-rule", "unknown"))

    def test_classes_are_closed(self):
        self.assertIn("unknown", CAUSE_CLASSES)
        self.assertEqual(len(set(CAUSE_CLASSES)), len(CAUSE_CLASSES))


if __name__ == "__main__":
    unittest.main()
