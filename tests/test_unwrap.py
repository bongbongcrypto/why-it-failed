"""unwrap: the /v1/tools/run response shape seen on the runner, back to the tool's own shape."""

import copy
import unittest

from wif.agent import RuntimeGateway, unwrap

RUNTIME_META = {
    "model_tool_name": "blockchain.inspect",
    "runtime_binding_id": "blockchain.inspect",
    "runtime_tool_name": "blockchain.inspect",
    "runtime_fallback_chain": ["blockchain.inspect"],
    "runtime_fallback_used": False,
    "runtime_resolution_source": "manifest",
    "tool_blast_radius": "read_only",
    "tool_min_scope": "READ_ONLY",
}

# Shape recorded from a direct blockchain.inspect receipt request in Actions (values shortened).
RECEIPT_OK = {
    "ok": True,
    "tool": {
        "name": "blockchain.inspect",
        "ok": True,
        "verified": True,
        "content": '{"block_number": "2840984", "chain_id": 4485770, "state": "reverted", "status": 0}',
        "error": "",
        "data": {"block_number": "2840984", "chain_id": 4485770, "state": "reverted", "status": 0, "gas_used": "52011", **RUNTIME_META},
        "source": "daemon_api",
    },
}

# The runtime turns a handler error {"ok": False, "error": {"code", "message", "details"}} into this.
SIM_REVERTED = {
    "ok": True,
    "tool": {
        "name": "blockchain.debug",
        "ok": False,
        "verified": False,
        "content": "",
        "error": "Transaction simulation reverted.",
        "data": {
            "state": "failed",
            "error_code": "SIMULATION_REVERTED",
            "details": {"stage": "debug", "revert": {"kind": "error_string", "reason": "CL: Node not registered"}},
            **RUNTIME_META,
        },
    },
}


class GatewayRecordTest(unittest.TestCase):
    def gateway(self, payload):
        gateway = object.__new__(RuntimeGateway)  # no OpenMinion runtime: _execute is replaced
        gateway._execute = lambda **kwargs: (200, copy.deepcopy(payload), None)
        gateway.runtime, gateway.session_id, gateway.count, gateway.records = None, "wif-pipeline", 0, []
        return gateway

    def test_every_request_and_its_raw_response_are_kept(self):
        gateway = self.gateway(SIM_REVERTED)
        result = gateway("blockchain.debug", {"action": "simulate_call", "block_identifier": "latest", "error_abis": [{}, {}, {}]})
        self.assertEqual(result["error"]["code"], "SIMULATION_REVERTED")
        self.assertEqual(gateway.records, [{
            "kind": "tool_response",
            "tool": "blockchain.debug",
            "arguments": {"action": "simulate_call", "block_identifier": "latest", "error_abis": 3},
            "status": 200,
            "response": SIM_REVERTED,
        }])

    def test_a_tool_outside_the_two_is_refused_before_any_request(self):
        gateway = self.gateway(RECEIPT_OK)
        with self.assertRaises(ValueError):
            gateway("exec.run", {"command": "env"})
        self.assertEqual((gateway.count, gateway.records), (0, []))


class UnwrapTest(unittest.TestCase):
    def test_success_keeps_tool_data_and_drops_runtime_metadata(self):
        result = unwrap(copy.deepcopy(RECEIPT_OK))
        self.assertIs(result["ok"], True)
        self.assertEqual(result["data"]["status"], 0)
        self.assertEqual(result["data"]["gas_used"], "52011")
        self.assertFalse(any(k.startswith("runtime_") or k in {"model_tool_name", "tool_min_scope", "tool_blast_radius"} for k in result["data"]))

    def test_same_response_marked_failed_is_a_failure(self):
        payload = copy.deepcopy(RECEIPT_OK)
        payload["tool"]["ok"] = False
        payload["tool"]["error"] = "Blockchain RPC operation failed."
        payload["tool"]["data"]["error_code"] = "RPC_UNAVAILABLE"
        payload["tool"]["data"]["details"] = {"operation": "receipt"}
        result = unwrap(payload)
        self.assertIs(result["ok"], False)
        self.assertEqual(result["error"], {"code": "RPC_UNAVAILABLE", "message": "Blockchain RPC operation failed.", "details": {"operation": "receipt"}})
        self.assertNotIn("error_code", result["data"])

    def test_simulation_revert_keeps_the_decoded_revert(self):
        result = unwrap(copy.deepcopy(SIM_REVERTED))
        self.assertIs(result["ok"], False)
        self.assertEqual(result["error"]["code"], "SIMULATION_REVERTED")
        self.assertEqual(result["error"]["details"]["revert"]["reason"], "CL: Node not registered")

    def test_response_without_tool_result_is_a_gateway_failure(self):
        result = unwrap({"ok": False, "error": {"code": "TOOL_NOT_ALLOWED", "message": "blockchain.send_transaction is not allowed"}})
        self.assertIs(result["ok"], False)
        self.assertEqual(result["error"]["code"], "TOOL_NOT_ALLOWED")
        self.assertEqual(result["error"]["message"], "blockchain.send_transaction is not allowed")


if __name__ == "__main__":
    unittest.main()
