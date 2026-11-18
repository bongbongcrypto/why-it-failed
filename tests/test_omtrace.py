"""Reading tool calls back from a session store shaped like OpenMinion's messages table."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from wif import omtrace
from wif.agent import split_model_calls


def store(root: Path) -> None:
    connection = sqlite3.connect(root / "sessions.db")
    connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, body TEXT, metadata_json TEXT)")
    rows = [
        ("wif-a", "user", "{}", "{}"),
        ("wif-a", "assistant", "", json.dumps({"tool_results": json.dumps([
            {"tool_name": "blockchain.inspect", "ok": True, "call_id": "c1", "arguments": {"action": "receipt"}},
            {"tool_name": "fetch.url", "ok": True, "call_id": "c2"},
        ])})),
        ("wif-b", "assistant", "", json.dumps({"tool_results": [{"tool_name": "blockchain.debug", "ok": True, "call_id": "c3"}]})),
    ]
    connection.executemany("INSERT INTO messages (session_id, role, body, metadata_json) VALUES (?, ?, ?, ?)", rows)
    connection.commit()
    connection.close()


class TraceTest(unittest.TestCase):
    def test_tool_results_of_one_session_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store(root)
            # Every tool the model called is read back, not only the blockchain ones: a call outside
            # the allowlist must show up in the evidence, never be filtered away.
            found = omtrace.tool_results(root, session_id="wif-a")
            self.assertEqual([r["tool_name"] for r in found], ["blockchain.inspect", "fetch.url"])
            self.assertEqual([r["tool_name"] for r in omtrace.tool_results(root, session_id="wif-b")], ["blockchain.debug"])

    def test_blockchain_prefix_still_narrows_when_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store(root)
            found = omtrace.tool_results(root, session_id="wif-a", prefix="blockchain.")
            self.assertEqual([r["tool_name"] for r in found], ["blockchain.inspect"])

    def test_calls_outside_the_allowlist_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store(root)
            calls, outside = split_model_calls(omtrace.tool_results(root, session_id="wif-a"))
            self.assertEqual([(c["tool"], c["action"], c["ok"], c["by"]) for c in calls], [
                ("blockchain.inspect", "receipt", True, "model"),
                ("fetch.url", "unknown", True, "model"),
            ])
            self.assertEqual(outside, ["fetch.url"])

    def test_stored_rows_of_the_asked_sessions_as_stored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store(root)
            rows = omtrace.stored_rows(root, ["wif-b", "wif-missing"])
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["kind"], rows[0]["database"], rows[0]["table"]), ("store_row", "sessions.db", "messages"))
            self.assertEqual(rows[0]["row"]["role"], "assistant")
            self.assertEqual(json.loads(rows[0]["row"]["metadata_json"])["tool_results"][0]["tool_name"], "blockchain.debug")

    def test_stored_rows_cut_long_text_and_mark_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            connection = sqlite3.connect(root / "brain.db")
            connection.execute("CREATE TABLE turns (turn_id TEXT, session_id TEXT, role TEXT, content TEXT, meta_json TEXT)")
            connection.execute("INSERT INTO turns VALUES ('t1', 'wif-a', 'assistant', ?, ?)", ("y" * 5000, json.dumps({"k": "z" * 60})))
            connection.commit()
            connection.close()
            rows = omtrace.stored_rows(root, ["wif-a"], text_limit=100, json_limit=50)
            self.assertEqual(rows[0]["table"], "turns")
            self.assertEqual(rows[0]["row"]["content"], "y" * 100 + "[cut, 5000 chars]")
            self.assertTrue(rows[0]["row"]["meta_json"].endswith("[cut, 69 chars]"))

    def test_describe_shows_shape_not_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store(root)
            lines = omtrace.describe(root, session_id="wif-a")
            self.assertEqual(lines[0], "sessions.db messages rows=3 columns=['id', 'session_id', 'role', 'body', 'metadata_json']")
            self.assertEqual(len(lines), 3)
            self.assertIn("tools=['tool_results:blockchain.inspect', 'tool_results:fetch.url']", lines[2])


if __name__ == "__main__":
    unittest.main()
