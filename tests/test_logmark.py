"""Marked log lines: what the explain job prints and what the archive job accepts from a run's log."""

import json
import unittest

from wif import logmark

NONCE = "0123456789abcdef"
OTHER = "fedcba9876543210"
STAMP = "2026-11-18T01:02:03.4567890Z "


def as_job_log(lines):
    """The jobs/{id}/logs text: every line behind the runner's timestamp."""
    return "\n".join(STAMP + line for line in lines)


class RoundTripTest(unittest.TestCase):
    def test_report_summary_and_record_come_back(self):
        report = {"tx_hash": "0x" + "ab" * 32, "cause": {"class": "not_registered"}}
        lines = [
            logmark.nonce_line(NONCE),
            "2026-11-18 01:02:03,456 INFO openminion: tools_loaded 109",
            logmark.line("REPORT", NONCE, report),
            logmark.line("RECORD", NONCE, {"kind": "tool_response", "tool": "blockchain.debug"}),
            logmark.line("SUMMARY", NONCE, {"reports": 1}),
        ]
        parsed = logmark.parse(as_job_log(lines))
        self.assertEqual(parsed["nonce"], NONCE)
        self.assertEqual(parsed["reports"], [report])
        self.assertEqual(parsed["summaries"], [{"reports": 1}])
        self.assertEqual(parsed["records"], [{"kind": "tool_response", "tool": "blockchain.debug"}])
        self.assertEqual((parsed["ignored"], parsed["unreadable"]), (0, 0))

    def test_gh_run_view_columns_are_accepted(self):
        text = "explain\tExplain failures\t" + STAMP + logmark.nonce_line(NONCE) + "\n" \
            + "explain\tExplain failures\t" + STAMP + logmark.line("REPORT", NONCE, {"a": 1})
        self.assertEqual(logmark.parse(text)["reports"], [{"a": 1}])

    def test_new_nonce_has_the_parsed_shape(self):
        nonce = logmark.new_nonce()
        parsed = logmark.parse(as_job_log([logmark.nonce_line(nonce), logmark.line("REPORT", nonce, {"a": 1})]))
        self.assertEqual(parsed["reports"], [{"a": 1}])


class PlantedLinesTest(unittest.TestCase):
    def test_a_line_with_another_nonce_is_ignored(self):
        lines = [
            logmark.nonce_line(NONCE),
            logmark.nonce_line(OTHER),  # printed later, for example inside a revert text
            logmark.line("REPORT", OTHER, {"planted": True}),
            logmark.line("REPORT", NONCE, {"real": True}),
        ]
        parsed = logmark.parse(as_job_log(lines))
        self.assertEqual(parsed["reports"], [{"real": True}])
        self.assertEqual(parsed["ignored"], 2)

    def test_a_marker_inside_a_line_is_not_a_marker(self):
        # GitHub echoes a step's env: values before the step runs; an input holding a marker must not
        # become the run's nonce.
        lines = [
            "  INPUT_TX_HASHES: " + logmark.nonce_line(OTHER),
            logmark.nonce_line(NONCE),
            "openminion: revert text " + logmark.line("REPORT", NONCE, {"planted": True}),
            logmark.line("REPORT", NONCE, {"real": True}),
        ]
        parsed = logmark.parse(as_job_log(lines))
        self.assertEqual(parsed["nonce"], NONCE)
        self.assertEqual(parsed["reports"], [{"real": True}])

    def test_lines_before_any_nonce_are_ignored(self):
        parsed = logmark.parse(as_job_log([logmark.line("REPORT", NONCE, {"early": True})]))
        self.assertEqual(parsed["reports"], [])
        self.assertEqual(parsed["ignored"], 1)

    def test_broken_json_is_counted_not_raised(self):
        text = as_job_log([logmark.nonce_line(NONCE), f"WIF_REPORT {NONCE} {{not json", f"WIF_REPORT {NONCE} [1, 2]"])
        parsed = logmark.parse(text)
        self.assertEqual((parsed["reports"], parsed["unreadable"]), ([], 2))


class PrintedLineTest(unittest.TestCase):
    def test_key_like_values_are_redacted_at_any_depth(self):
        line = logmark.line("RECORD", NONCE, {"provider": {"api_key": "sk-live", "api_key_env": "GROQ_API_KEY",
                                                          "base_url": "u", "headers": [{"Authorization": "Bearer x"}]},
                                              "token": ""})
        value = json.loads(line.split(" ", 2)[2])
        self.assertEqual(value["provider"]["api_key"], "<redacted>")
        self.assertEqual(value["provider"]["api_key_env"], "<redacted>")
        self.assertEqual(value["provider"]["headers"][0]["Authorization"], "<redacted>")
        self.assertEqual(value["provider"]["base_url"], "u")
        self.assertEqual(value["token"], "")  # an empty value says nothing and is kept

    def test_a_stored_json_column_is_redacted_inside(self):
        row = {"metadata_json": json.dumps({"provider_api_key": "sk-1", "tool_results": "[]"}), "body_json": "{not json"}
        value = json.loads(logmark.line("RECORD", NONCE, {"row": row}).split(" ", 2)[2])
        self.assertEqual(json.loads(value["row"]["metadata_json"]), {"provider_api_key": "<redacted>", "tool_results": "[]"})
        self.assertEqual(value["row"]["body_json"], "{not json")

    def test_an_overlong_line_becomes_a_stub(self):
        line = logmark.line("RECORD", NONCE, {"kind": "tool_response", "tool": "blockchain.debug", "blob": "x" * 70000})
        self.assertLess(len(line), 200)
        value = json.loads(line.split(" ", 2)[2])
        self.assertEqual((value["cut"], value["tool"]), (True, "blockchain.debug"))
        self.assertGreater(value["chars"], 70000)

    def test_one_line_even_with_newlines_in_values(self):
        line = logmark.line("REPORT", NONCE, {"revert": "line one\nWIF_REPORT " + NONCE + " {}"})
        self.assertNotIn("\n", line)
        parsed = logmark.parse(as_job_log([logmark.nonce_line(NONCE), line]))
        self.assertEqual(len(parsed["reports"]), 1)

    def test_a_long_report_is_split_and_put_back_whole(self):
        # A string argument of 60,000 ASCII characters passes the decode budget and the schema; the
        # report must still reach the archive whole (review 1118 finding 1).
        report = {"tx_hash": "0x" + "ab" * 32, "call": {"arguments": [{"value": "a b " * 40000}]}}
        out = logmark.lines("REPORT", NONCE, report)
        self.assertGreater(len(out), 1)
        self.assertTrue(all(len(x) <= logmark.MAX_LINE + 100 for x in out))
        self.assertTrue(all(not x.endswith(" ") for x in out))
        parsed = logmark.parse(as_job_log([logmark.nonce_line(NONCE)] + out + logmark.lines("SUMMARY", NONCE, {"reports": 1})))
        self.assertEqual(parsed["reports"], [report])
        self.assertEqual(parsed["summaries"], [{"reports": 1}])
        self.assertEqual(parsed["unreadable"], 0)

    def test_a_short_payload_is_one_ordinary_line(self):
        self.assertEqual(logmark.lines("REPORT", NONCE, {"a": 1}), [logmark.line("REPORT", NONCE, {"a": 1})])

    def test_a_split_payload_with_a_missing_part_is_unreadable(self):
        out = logmark.lines("REPORT", NONCE, {"blob": "z" * 150000})
        parsed = logmark.parse(as_job_log([logmark.nonce_line(NONCE)] + out[:-1]))
        self.assertEqual((parsed["reports"], parsed["unreadable"]), ([], 1))

    def test_parts_with_another_nonce_are_ignored(self):
        out = logmark.lines("REPORT", OTHER, {"blob": "z" * 150000})
        parsed = logmark.parse(as_job_log([logmark.nonce_line(NONCE)] + out))
        self.assertEqual(parsed["reports"], [])
        self.assertEqual(parsed["ignored"], len(out))

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            logmark.line("NONCE", NONCE, {})


if __name__ == "__main__":
    unittest.main()
