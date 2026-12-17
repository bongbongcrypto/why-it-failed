"""model_turn with a stand-in for OpenMinion's Agent: what is read back, and the format pass budget.

The stand-in writes tool results into a session store shaped like OpenMinion's messages table
(``state/openminion.db``), under the session id each Agent was given, as the real runtime does.
No OpenMinion, no model and no network are involved.
"""

import dataclasses
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.test_report import collect, local_values
from wif import agent


@dataclasses.dataclass
class Answer:
    summary: str
    who: str
    who_address: str | None
    what_to_do: str


GOOD = Answer(
    summary="reportTaskCompletion reverted because the node is not registered in CognitiveLevel.",
    who="sender",
    who_address=None,
    what_to_do="The sender should register the node before reporting tasks for it.",
)
PROSE = "openminion: The transaction reverted because the node is not registered."


class FakeValidationError(ValueError):
    def __init__(self, message, *, raw_text):
        super().__init__(message)
        self.raw_text = raw_text


class FakeProviderError(RuntimeError):
    pass


def store_row(data_root: Path, session_id: str, tool_results: list, extra: dict | None = None) -> None:
    database = data_root / "state" / "openminion.db"
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, body TEXT, metadata_json TEXT)"
    )
    connection.execute(
        "INSERT INTO messages (session_id, role, body, metadata_json) VALUES (?, 'outbound', '', ?)",
        (session_id, json.dumps({"tool_results": tool_results, **(extra or {})})),
    )
    connection.commit()
    connection.close()


def fake_openminion(data_root: Path, *, main_tools: list, format_tools: list, runs: list, main_meta: dict | None = None,
                    main_text: str = PROSE):
    """A module named openminion whose Agent answers prose first, then JSON in the format pass."""

    class Agent:
        def __init__(self, *, config_path, instructions, tools, output_type, session_id, forced_tools=None):
            self.session_id = session_id
            self.tools = tools

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def run(self, message, timeout_seconds):
            runs.append((self.session_id, list(self.tools), timeout_seconds))
            if self.session_id.endswith("-format"):
                store_row(data_root, self.session_id, format_tools)
                return types.SimpleNamespace(output=GOOD)
            store_row(data_root, self.session_id, main_tools, main_meta)
            raise FakeValidationError("Reply did not validate against Answer", raw_text=main_text)

    module = types.ModuleType("openminion")
    module.Agent = Agent
    module.AgentOutputValidationError = FakeValidationError
    module.ProviderError = FakeProviderError
    return module


RECEIPT = {"tool_name": "blockchain.inspect", "ok": True, "call_id": "c1", "arguments": {"action": "receipt"}}


class ModelTurnTest(unittest.TestCase):
    def turn(self, *, main_tools, format_tools, clock=None, main_meta=None, main_text=PROSE, **kwargs):
        facts, verdict, _ = collect("0x8b31a892", decode_with=local_values)
        runs: list = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module = fake_openminion(root, main_tools=main_tools, format_tools=format_tools, runs=runs,
                                     main_meta=main_meta, main_text=main_text)
            patches = [
                mock.patch.dict(sys.modules, {"openminion": module}),
                mock.patch.object(agent, "_pydantic_answer_type", lambda: Answer),
            ]
            if clock is not None:
                patches.append(mock.patch.object(agent.time, "monotonic", clock))
            for patch in patches:
                patch.start()
            try:
                result = agent.model_turn(Path(tmp) / "agents.json", facts, verdict, data_root=root,
                                          session_id="wif-8b31a892c3a0-0", **kwargs)
            finally:
                for patch in reversed(patches):
                    patch.stop()
        return result, runs, facts

    def test_the_message_asks_for_the_receipt_check_before_the_answer(self):
        facts, verdict, _ = collect("0x8b31a892", decode_with=local_values)
        message = agent.user_message(agent.evidence_bundle(facts, verdict))
        bundle, steps = message.split("\n\nStep 1", 1)
        self.assertEqual(json.loads(bundle)["transaction_hash"], facts.tx_hash)
        self.assertLess(steps.index(facts.tx_hash), steps.index("Step 2"))
        self.assertLess(steps.index("Step 2"), steps.index('"summary"'))

    def test_format_pass_rewrites_prose_and_main_calls_are_read_back(self):
        (verdict_out, error, _, calls, outside), runs, facts = self.turn(main_tools=[RECEIPT], format_tools=[], timeout_seconds=600)
        self.assertEqual(verdict_out.who, "sender")
        self.assertIsNone(error)
        self.assertEqual([(c["tool"], c["action"], c["ok"]) for c in calls], [("blockchain.inspect", "receipt", True)])
        self.assertEqual(outside, [])
        self.assertIn(agent.FORMAT_NOTE, facts.notes)
        self.assertEqual([(s, t) for s, t, _ in runs], [
            ("wif-8b31a892c3a0-0", ["blockchain.inspect", "blockchain.debug"]),
            ("wif-8b31a892c3a0-0-format", []),
        ])

    def test_a_tool_called_in_the_format_pass_is_read_back_and_drops_the_answer(self):
        # SPEC section 7: every model tool call is read back and checked. The format pass is a model
        # turn of its own, stored under its own session id.
        exec_call = {"tool_name": "exec.run", "ok": False, "call_id": "c9", "arguments": {"command": "env"}}
        (verdict_out, error, _, calls, outside), _, _ = self.turn(main_tools=[RECEIPT], format_tools=[exec_call], timeout_seconds=600)
        self.assertEqual(outside, ["exec.run"])
        self.assertIsNone(verdict_out)
        self.assertIn("outside the allowlist", error)
        self.assertEqual([c["tool"] for c in calls], ["blockchain.inspect", "exec.run"])

    def test_a_blockchain_tool_in_the_format_pass_is_outside_its_empty_allowlist(self):
        # The format pass is given no tools (SPEC section 6). A blockchain.inspect call stored under its
        # session is outside its own allowlist even though the first turn may use it (review 1118 finding 4).
        (verdict_out, error, _, calls, outside), _, _ = self.turn(main_tools=[RECEIPT], format_tools=[dict(RECEIPT, call_id="c5")],
                                                                timeout_seconds=600)
        self.assertEqual(outside, ["blockchain.inspect"])
        self.assertIsNone(verdict_out)
        self.assertIn("outside the allowlist", error)
        self.assertEqual(len(calls), 2)

    def test_a_turn_the_runtime_stopped_gets_no_format_pass(self):
        # Run 44210117835: OpenMinion stopped the first turn (repeated identical tool calls) and its stop
        # message came back as raw_text; the format pass then rewrote a runtime notice, not a model answer.
        stop = "openminion: [act] repeated identical tool calls detected without reaching a final answer."
        (verdict_out, error, _, calls, _), runs, facts = self.turn(
            main_tools=[RECEIPT], format_tools=[], timeout_seconds=600, main_text=stop,
            main_meta={"error_code": "act_adaptive_duplicate_tool_calls", "error_message": stop[12:]})
        self.assertIsNone(verdict_out)
        self.assertEqual([s for s, _, _ in runs], ["wif-8b31a892c3a0-0"])
        self.assertEqual(error, "the runtime stopped the turn before a final answer (act_adaptive_duplicate_tool_calls)")
        self.assertNotIn(agent.FORMAT_NOTE, facts.notes)
        self.assertEqual([c["action"] for c in calls], ["receipt"])

    def test_format_pass_keeps_its_own_budget_after_a_long_first_turn(self):
        # The first turn used 3550 of 3600 seconds; the format pass still needs room for a request,
        # which took more than a minute on the slow runner.
        ticks = iter([0.0, 3550.0, 3550.0, 3700.0, 3700.0, 3700.0])
        (verdict_out, _, _, _, _), runs, _ = self.turn(main_tools=[RECEIPT], format_tools=[],
                                                      clock=lambda: next(ticks, 3700.0), timeout_seconds=3600)
        self.assertEqual(verdict_out.who, "sender")
        self.assertGreaterEqual(runs[1][2], 600)
        self.assertEqual(runs[1][2], getattr(agent, "FORMAT_TIMEOUT_SECONDS", None))


if __name__ == "__main__":
    unittest.main()
