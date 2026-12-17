"""Where a failure started, from the call trace (wif/trace.py, SPEC.md section 3).

tests/fixtures/trace/ holds REAL answers of the public RPC recorded on 2026-12-17: three callTracer
traces of fresh failures on three contracts, and the two error answers (state no longer kept, unknown
hash). In the 50-odd failures traced that day every revert started in the top-level call, so no real
nested revert was recorded. Every case built in ``SyntheticTraceTest`` and below is SYNTHETIC: a call
tree written here, in the callTracer's shape, for one edge case each.
"""

import copy
import dataclasses
import http.server
import json
import threading
import time
import unittest
from pathlib import Path

from tests.fakes import FakeRpc
from tests.fakes import load as load_fixture
from tests.test_report import NOW, REGISTRY
from tests.test_state_and_text import error_string, synthetic
from wif import schema, trace
from wif.agent import evidence_bundle
from wif.chain import Rpc, RpcError
from wif.report import ModelVerdict, build_report, check_model_claims, to_markdown

TRACES = Path(__file__).resolve().parent / "fixtures" / "trace"

SENDER = "0x81a1fcd75d3ceb240011a3e8cfb04c2455aa6d1d"
LEVEL = "0xb9de2aa9b1e7f5615906e2ba1f9cdbf0b3edf175"  # CognitiveLevel in abi/cortensor/contracts.json
QUEUE = "0xa5d8cbcc8e4400eeb43aeabdd6f98ad390352c12"  # SessionQueue
IMPL = "0x" + "ab" * 20
INNER = "0x" + "cd" * 20
REGISTER = "0x4aa2289f" + "00" * 64  # registerNode on CognitiveLevel
END2 = "0x51e1ba76" + "00" * 32  # end2 on SessionQueue


def real(name):
    return json.loads((TRACES / f"{name}.json").read_text(encoding="utf-8"))


def analyse_real(name):
    fixture = real(name)
    tx = fixture["transaction"]
    return trace.analyse(fixture["reply"]["result"], tx_from=tx["from"], tx_to=tx["to"], tx_input=tx["input"], registry=REGISTRY)


def frame(kind, sender, to, data="0x", *, error=None, output="0x", calls=None):
    out = {"type": kind, "from": sender, "to": to, "input": data, "output": output, "gas": "0x1", "gasUsed": "0x1", "value": "0x0"}
    if error:
        out["error"] = error
    if calls:
        out["calls"] = calls
    return out


def analyse(top, *, tx_to=LEVEL, tx_input=REGISTER):
    return trace.analyse(top, tx_from=SENDER, tx_to=tx_to, tx_input=tx_input, registry=REGISTRY)


REVERTED = "execution reverted"


class RealTraceTest(unittest.TestCase):
    def test_recorded_traces_start_in_the_top_call_with_registry_names(self):
        expected = {
            "0x287e846a": ("registerNode", "CognitiveLevel", "CognitiveLevel: Invalid node address", 3),
            "0x4cd0d6d1": ("end2", "SessionQueue", "The task is not committed status", 7),
            "0x90c38e07": ("commit", "Cognitive", "Session is not in precommitted state", 2),
        }
        for name, (method, contract, reason, frames) in expected.items():
            with self.subTest(name=name):
                fixture = real(name)
                self.assertEqual(fixture["source"], "real")
                self.assertLess(fixture["age_blocks"], 400)
                out = analyse_real(name)
                self.assertEqual((out["state"], out["started_at"], out["path_length"]), ("traced", "top_call", 1))
                top = out["path"][0]
                self.assertEqual((top["method"], top["contract_name"], top["reason"], top["link"]), (method, contract, reason, "top"))
                self.assertEqual((out["frames_read"], out["other_failed_calls"], out["truncated"]), (frames, 0, False))

    def test_fee_transfers_are_not_frames(self):
        fixture = real("0x287e846a")
        self.assertIn("beforeEVMTransfers", fixture["reply"]["result"])
        self.assertEqual(analyse_real("0x287e846a")["frames_read"], 3)

    def test_recorded_error_answers_map_to_their_states(self):
        errors = real("errors")
        gone = RpcError("debug_traceTransaction", errors["state_gone"]["reply"]["error"])
        missing = RpcError("debug_traceTransaction", errors["not_found"]["reply"]["error"])
        self.assertEqual(trace.failed(gone)["state"], "state_not_kept")
        self.assertEqual(trace.failed(missing)["state"], "rpc_error")
        self.assertEqual(trace.failed(missing)["note"], "transaction not found")

    def test_a_trace_of_another_transaction_is_refused(self):
        fixture = real("0x287e846a")
        tx = fixture["transaction"]
        out = trace.analyse(fixture["reply"]["result"], tx_from=tx["from"], tx_to=tx["to"], tx_input=tx["input"] + "00", registry=REGISTRY)
        self.assertEqual((out["state"], out["path"]), ("rpc_error", []))


class SyntheticTraceTest(unittest.TestCase):
    """SYNTHETIC call trees, one edge case each."""

    def test_nested_bubble_through_a_proxy(self):
        data = error_string("inner says no")
        leaf = frame("CALL", IMPL, INNER, END2, error=REVERTED, output=data)
        impl = frame("DELEGATECALL", LEVEL, IMPL, REGISTER, error=REVERTED, output=data, calls=[leaf])
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=data, calls=[impl]))
        self.assertEqual((out["started_at"], out["path_length"], out["other_failed_calls"]), ("inner_call", 3, 0))
        self.assertEqual([f["link"] for f in out["path"]], ["top", "same_revert_data", "same_revert_data"])
        proxy = out["path"][1]
        # DELEGATECALL keeps both: the proxy whose storage is used, and the code address.
        self.assertEqual((proxy["type"], proxy["from"], proxy["to"]), ("DELEGATECALL", LEVEL, IMPL))
        self.assertEqual(proxy["method"], "registerNode")  # found through the proxy's own address
        self.assertEqual((out["path"][2]["method"], out["path"][2]["reason"]), ("end2", "inner says no"))

    def test_a_caught_inner_revert_is_not_the_origin(self):
        caught = frame("CALL", LEVEL, INNER, END2, error=REVERTED, output=error_string("caught"))
        later = frame("STATICCALL", LEVEL, QUEUE, END2, output="0x" + "00" * 32)
        top = frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=error_string("own check"), calls=[caught, later])
        out = analyse(top)
        # The contract may have reverted because of the caught failure, or not: no origin is claimed.
        self.assertEqual((out["started_at"], out["other_failed_calls"]), ("not_linked", 1))
        self.assertEqual(out["path"][0]["reason"], "own check")
        report = _report_with(out)
        self.assertTrue(any("no deeper" in line for line in report["limits"]))
        self.assertIn("**Traced as far as:**", to_markdown(report))

    def test_a_last_inner_revert_with_other_data_is_not_linked(self):
        inner = frame("CALL", LEVEL, INNER, END2, error=REVERTED, output=error_string("inner"))
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=error_string("outer"), calls=[inner]))
        self.assertEqual((out["started_at"], out["other_failed_calls"]), ("not_linked", 1))

    def test_empty_revert_data_is_not_a_link(self):
        inner = frame("CALL", LEVEL, INNER, END2, error=REVERTED)
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, calls=[inner]))
        self.assertEqual((out["started_at"], out["other_failed_calls"]), ("not_linked", 1))

    def test_a_caught_failure_above_the_end_of_the_path_keeps_the_origin(self):
        data = error_string("leaf")
        caught = frame("CALL", LEVEL, QUEUE, END2, error=REVERTED, output=error_string("caught"))
        leaf = frame("CALL", LEVEL, INNER, END2, error=REVERTED, output=data)
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=data, calls=[caught, leaf]))
        self.assertEqual((out["started_at"], out["path_length"], out["other_failed_calls"]), ("inner_call", 2, 1))

    def test_out_of_gas_with_no_revert_opcode(self):
        alone = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error="out of gas"))
        self.assertEqual((alone["started_at"], alone["path"][0]["error"], alone["path"][0]["reason"]), ("top_call", "out of gas", None))
        inner = frame("CALL", LEVEL, INNER, END2, error="out of gas")
        passed = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error="out of gas", calls=[inner]))
        self.assertEqual((passed["started_at"], passed["path"][1]["link"]), ("inner_call", "out_of_gas_passed_up"))

    def test_create_with_no_target_and_a_failed_inner_create2(self):
        child = frame("CREATE2", "0x" + "ee" * 20, None, "0x6080", error=REVERTED, output=error_string("ctor"))
        top = frame("CREATE", SENDER, "0x" + "ee" * 20, "0x60806040", error=REVERTED, output=error_string("ctor"), calls=[child])
        out = analyse(top, tx_to=None, tx_input="0x60806040")
        self.assertEqual((out["state"], out["started_at"]), ("traced", "inner_call"))
        self.assertEqual((out["path"][0]["selector"], out["path"][1]["to"], out["path"][1]["reason"]), (None, None, "ctor"))

    def test_precompiles_are_named_from_the_fixed_list_only(self):
        data = error_string("arbsys refused")
        sys_call = frame("CALL", LEVEL, "0x0000000000000000000000000000000000000064", "0xa3b1b31d", error=REVERTED, output=data)
        console = frame("STATICCALL", LEVEL, "0x000000000000000000636f6e736f6c652e6c6f67", "0x41304fac")
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=data, calls=[console, sys_call]))
        self.assertEqual(out["path"][1]["precompile"], "ArbSys")
        self.assertIsNone(trace.PRECOMPILES.get("0x000000000000000000636f6e736f6c652e6c6f67"))

    def test_top_call_without_error_shows_nothing(self):
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER))
        self.assertEqual((out["state"], out["started_at"], out["path"]), ("traced", "not_shown", []))

    def test_huge_trace_is_cut_and_says_so(self):
        children = [frame("STATICCALL", LEVEL, INNER, END2, error=REVERTED) for _ in range(trace.MAX_FRAMES + 50)]
        children.append(frame("STATICCALL", LEVEL, INNER, END2))
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=error_string("x"), calls=children))
        self.assertTrue(out["truncated"])
        self.assertEqual(out["frames_read"], trace.MAX_FRAMES)
        self.assertEqual(out["other_failed_calls"], trace.MAX_FRAMES - 1)

    def test_deep_path_keeps_the_deepest_frames(self):
        data = error_string("deep")
        node = frame("CALL", INNER, INNER, END2, error=REVERTED, output=data)
        for _ in range(29):
            node = frame("CALL", INNER, INNER, END2, error=REVERTED, output=data, calls=[node])
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=data, calls=[node]))
        self.assertEqual((out["path_length"], len(out["path"])), (31, trace.MAX_PATH))
        self.assertEqual([f["depth"] for f in out["path"]], list(range(31 - trace.MAX_PATH, 31)))

    def test_odd_values_do_not_break_the_walk(self):
        for reply in (None, [], "0x", 7, {"calls": "x"}):
            with self.subTest(reply=reply):
                self.assertEqual(analyse(reply)["state"], "rpc_error")
        top = frame("CALL", SENDER, LEVEL, REGISTER, error="x" * 500, output="0x" + "zz" * 10)
        top["calls"] = ["not a frame", 3, None]
        top["revertReason"] = "r" * 900
        out = analyse(top)
        self.assertEqual((len(out["path"][0]["error"]), len(out["path"][0]["reason"])), (100, 200))
        self.assertEqual(schema.validate(_report_with(out)), [])

    def test_malformed_addresses_and_selectors_are_dropped_not_reported(self):
        data = error_string("x")
        child = frame("CALL", "0x" + "zz" * 20, "0x" + "ZZ" * 20, "0xnothex!", error=REVERTED, output=data)
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=data, calls=[child]))
        self.assertEqual((out["path"][1]["from"], out["path"][1]["to"], out["path"][1]["selector"]), (None, None, None))
        self.assertEqual(schema.validate(_report_with(out)), [])

    def test_a_part_that_breaks_the_schema_becomes_an_rpc_error(self):
        from wif import pipeline
        bad = trace.not_attempted()
        bad["state"] = "something else"
        self.assertEqual(pipeline._checked(bad)["state"], "rpc_error")
        good = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED))
        self.assertIs(pipeline._checked(good), good)


class _Reply(http.server.BaseHTTPRequestHandler):
    body = b"{}"

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, *args):
        pass


class BoundedCallTest(unittest.TestCase):
    """Our own client against a local stand-in server (SYNTHETIC replies)."""

    def serve(self, body: bytes) -> Rpc:
        handler = type("H", (_Reply,), {"body": body})
        server = http.server.HTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return Rpc(f"http://127.0.0.1:{server.server_port}", retries=0)

    def outcome(self, body: bytes) -> dict:
        rpc = self.serve(body)
        return trace.trace_failure(rpc, "0x" + "11" * 32, tx_from=SENDER, tx_to=LEVEL, tx_input=REGISTER, registry=REGISTRY)

    def test_reply_over_the_byte_cap_is_not_read(self):
        out = self.outcome(b'{"result": "' + b"a" * (trace.MAX_REPLY_BYTES + 10) + b'"}')
        self.assertEqual(out["state"], "rpc_error")
        self.assertIn("larger than", out["note"])

    def test_deeply_nested_reply_is_refused(self):
        out = self.outcome(b'{"result": ' + b'{"calls": [' * 3000 + b"]}" * 3000 + b"}")
        self.assertEqual(out["state"], "rpc_error")

    def test_non_json_and_rpc_errors(self):
        self.assertEqual(self.outcome(b"<html>")["note"], "reply is not JSON")
        gone = self.outcome(b'{"error": {"code": -32000, "message": "required historical state unavailable (reexec=128)"}}')
        self.assertEqual(gone["state"], "state_not_kept")

    def test_a_good_reply_is_analysed(self):
        top = frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=error_string("ok"))
        out = self.outcome(json.dumps({"jsonrpc": "2.0", "id": 1, "result": top}).encode())
        self.assertEqual((out["state"], out["path"][0]["reason"]), ("traced", "ok"))

    def test_unreachable_server_is_an_rpc_error(self):
        out = trace.trace_failure(Rpc("http://127.0.0.1:9", retries=0), "0x" + "11" * 32, tx_from=SENDER, tx_to=LEVEL, tx_input=REGISTER)
        self.assertEqual(out["state"], "rpc_error")


class _Trickle(http.server.BaseHTTPRequestHandler):
    """Sends its reply one byte at a time, in the headers or in the body, until told to stop."""

    in_headers = False
    stop: threading.Event

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = b'{"jsonrpc": "2.0", "id": 1, "result": "' + b"a" * 200 + b'"}'
        head = b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n"
        if self.in_headers:
            data = head + b"X-Slow: " + b"b" * 200 + b"\r\n\r\n" + body
        else:
            self.wfile.write(head + b"\r\n")
            data = body
        for byte in data:
            if type(self).stop.wait(0.1):
                return
            try:
                self.wfile.write(bytes([byte]))
                self.wfile.flush()
            except OSError:
                return

    def log_message(self, *args):
        pass


class WallClockTest(unittest.TestCase):
    """SYNTHETIC: a server that trickles its reply must not hold one bounded call past its timeout
    (a socket timeout alone applies to each read separately)."""

    def elapsed(self, *, in_headers: bool) -> tuple[float, str]:
        stop = threading.Event()
        handler = type("T", (_Trickle,), {"in_headers": in_headers, "stop": stop})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(stop.set)
        rpc = Rpc(f"http://127.0.0.1:{server.server_port}", retries=0)
        start = time.monotonic()
        with self.assertRaises(RpcError) as caught:
            rpc.call_bounded(trace.TRACE_METHOD, ["0x" + "11" * 32, {}], max_bytes=10_000, timeout=1.0)
        return time.monotonic() - start, caught.exception.message

    def test_trickled_body_ends_at_the_timeout(self):
        seconds, message = self.elapsed(in_headers=False)
        self.assertLess(seconds, 2.0)
        self.assertEqual(message, "reply not complete within 1 s")

    def test_trickled_headers_end_at_the_timeout(self):
        seconds, message = self.elapsed(in_headers=True)
        self.assertLess(seconds, 2.0)
        self.assertEqual(message, "reply not complete within 1 s")


def synthetic_with_trace(part):
    from tests.fakes import FixtureGateway
    from tests.test_report import local_values
    from wif import pipeline
    fixture = load_fixture("0x8b31a892")
    return pipeline.collect(fixture["transaction"]["hash"], gateway=FixtureGateway(fixture, decode_with=local_values),
                            registry=REGISTRY, chain_id=4485770, rpc=FakeRpc(fixture),
                            explorer_detail=fixture["explorer"], call_trace=part)


def _report_with(trace_part):
    facts, verdict = synthetic("0x8b31a892")
    facts.trace = trace_part
    return build_report(facts, verdict, now=NOW)


class TracedRpc(FakeRpc):
    """SYNTHETIC: the recorded 2026-11-17 failure, as if its state were still kept, with a nested bubble."""

    def __init__(self, fixture):
        fixture = copy.deepcopy(fixture)
        tx = fixture["transaction"]
        data = error_string("CL: Node not registered")
        leaf = frame("STATICCALL", tx["to"], INNER, END2, error=REVERTED, output=data)
        fixture["trace_result"] = frame("CALL", tx["from"], tx["to"], tx["input"], error=REVERTED, output=data, calls=[leaf])
        super().__init__(fixture)


class BrokenRpc(FakeRpc):
    def call_bounded(self, *args, **kwargs):
        raise KeyError("boom")


class NoTraceRpc(FakeRpc):
    call_bounded = None


class ReportTraceTest(unittest.TestCase):
    def test_recorded_old_failure_says_state_not_kept_and_validates(self):
        facts, verdict = synthetic("0x8b31a892")
        report = build_report(facts, verdict, now=NOW)
        self.assertEqual(report["evidence"]["trace"]["state"], "state_not_kept")
        self.assertTrue(any("needed to trace" in line for line in report["limits"]))
        self.assertFalse(any("no trace methods" in line or "blocks old" in line for line in report["limits"]))
        self.assertEqual(schema.validate(report), [])
        self.assertIn("Call trace:** state\\_not\\_kept", to_markdown(report))

    def test_synthetic_nested_trace_reaches_report_markdown_and_bundle(self):
        facts, verdict = synthetic("0x8b31a892", rpc=TracedRpc)
        report = build_report(facts, verdict, now=NOW)
        self.assertEqual(schema.validate(report), [])
        part = report["evidence"]["trace"]
        self.assertEqual((part["state"], part["started_at"], part["path"][1]["to"]), ("traced", "inner_call", INNER))
        self.assertTrue(any("a call 1 deep" in line and "Inferred" in line for line in report["limits"]))
        self.assertIn("**Where it most likely started:** CALL to CognitiveLevel \\(inferred\\) \\(reportTaskCompletion\\) "
                      "> STATICCALL to " + INNER, to_markdown(report))
        bundle = evidence_bundle(facts, verdict)
        call_trace = bundle["transaction_data"]["call_trace"]
        self.assertEqual(call_trace["path"][1]["method"], "end2")
        self.assertNotIn(INNER, json.dumps(bundle))

    def test_trace_failures_never_fail_the_report(self):
        for rpc, state in ((BrokenRpc, "rpc_error"), (NoTraceRpc, "not_attempted")):
            with self.subTest(rpc=rpc.__name__):
                facts, verdict = synthetic("0x8b31a892", rpc=rpc)
                report = build_report(facts, verdict, now=NOW)
                self.assertEqual(report["evidence"]["trace"]["state"], state)
                self.assertEqual(schema.validate(report), [])

    def test_early_read_is_passed_into_collect(self):
        from wif import pipeline
        fixture = TracedRpc(load_fixture("0x8b31a892")).fixture
        raw, part = pipeline.read_trace(TracedRpc(load_fixture("0x8b31a892")), fixture["transaction"]["hash"], REGISTRY)
        self.assertEqual((raw["hash"], part["state"], part["started_at"]), (fixture["transaction"]["hash"], "traced", "inner_call"))
        # collect uses the early part and does not read the trace again (FakeRpc would answer state_not_kept).
        facts, _ = synthetic_with_trace(part)
        self.assertIs(facts.trace, part)
        _, gone = pipeline.read_trace(FakeRpc(load_fixture("0x8b31a892")), fixture["transaction"]["hash"], REGISTRY)
        self.assertEqual(gone["state"], "state_not_kept")

    def test_reports_archived_without_a_trace_still_validate(self):
        facts, verdict = synthetic("0x8b31a892")
        report = build_report(dataclasses.replace(facts, trace=None), verdict, now=NOW)
        self.assertNotIn("trace", report["evidence"])
        self.assertEqual(schema.validate(report), [])

    def test_markdown_escapes_traced_revert_text(self):
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=error_string("<b>[x](https://e.example)</b>")))
        text = to_markdown(_report_with(out))
        self.assertNotIn("<b>", text)
        self.assertNotIn("https://e.example", text)

    def test_claim_check_does_not_widen_to_traced_addresses(self):
        facts, verdict = synthetic("0x8b31a892", rpc=TracedRpc)
        answer = ModelVerdict(f"The inner contract {INNER} refused the call.", "sender", None, "Register the node before calling again.")
        self.assertEqual(check_model_claims(answer, facts, "same_revert_at_latest"), "text names an address that is not in the transaction")



class ReviewEdgeTest(unittest.TestCase):
    """SYNTHETIC cases from the review of the trace part."""

    def test_a_caught_child_with_identical_data_is_still_an_inference(self):
        # A contract that caught Error("nope") from its last call and then failed its own require with the
        # same text looks, in the callTracer, exactly like a bubbled revert. The code takes the step; the
        # report must word it as an inference, never as shown.
        data = error_string("nope")
        child = frame("CALL", LEVEL, INNER, END2, error=REVERTED, output=data)
        out = analyse(frame("CALL", SENDER, LEVEL, REGISTER, error=REVERTED, output=data, calls=[child]))
        self.assertEqual((out["started_at"], [f["link"] for f in out["path"]]), ("inner_call", ["top", "same_revert_data"]))
        facts, verdict = synthetic("0x8b31a892")
        facts.trace = out
        report = build_report(facts, verdict, now=NOW)
        line = next(line for line in report["limits"] if "a call 1 deep" in line)
        self.assertTrue(line.startswith("Inferred from the call trace"))
        self.assertIn("caught the failure", line)
        self.assertNotIn("shows the failure started", " ".join(report["limits"]))

    def test_lone_surrogates_cannot_break_a_utf8_write(self):
        raw = json.loads('{"type": "CALL", "from": "%s", "to": "%s", "input": "%s", "error": "bad\\ud800x",'
                         ' "revertReason": "a\\ud800b"}' % (SENDER, LEVEL, REGISTER))
        out = analyse(raw)
        text = json.dumps(out, ensure_ascii=False)
        text.encode("utf-8")
        self.assertEqual((out["path"][0]["reason"], out["path"][0]["error"]), ("a\ufffdb", "bad\ufffdx"))
        self.assertEqual(trace.failed(RpcError("debug_traceTransaction", {"message": "x\udfff"}))["note"], "x\ufffd")
        facts, verdict = synthetic("0x8b31a892")
        facts.trace = out
        to_markdown(build_report(facts, verdict, now=NOW)).encode("utf-8")

    def test_precompile_names_cover_osaka_p256_and_nitro(self):
        def name(number):
            return trace.PRECOMPILES.get("0x" + format(number, "040x"))

        self.assertEqual([name(n) for n in (0x0B, 0x11, 0x67, 0x71, 0x74, 0xC9, 0xFF, 0x100)],
                         ["bls12381G1Add", "bls12381MapG2", "ArbBLS", "ArbWasm", "ArbFilteredTransactionsManager",
                          "NodeInterfaceDebug", "ArbDebug", "p256Verify"])
        self.assertTrue(all(len(key) == 42 and key == key.lower() for key in trace.PRECOMPILES))
        self.assertIsNone(name(0x6A))

    def test_inner_contract_names_are_marked_inferred_and_precompiles_are_not(self):
        from wif.report import _frame_label
        self.assertEqual(_frame_label({"type": "CALL", "contract_name": "SessionQueue", "method": "end2"}),
                         "CALL to SessionQueue (inferred) (end2)")
        self.assertEqual(_frame_label({"type": "STATICCALL", "precompile": "ecrecover", "to": "0x" + "00" * 19 + "01"}),
                         "STATICCALL to ecrecover")


if __name__ == "__main__":
    unittest.main()
