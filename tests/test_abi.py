import unittest

from tests.fakes import load
from wif import abi
from wif.registry import load as load_registry

REGISTRY = load_registry()


class CalldataDecodingTest(unittest.TestCase):
    """Decoding recorded calldata of real failures on chain 4485770."""

    def decode(self, name):
        fixture = load(name)
        tx = fixture["transaction"]
        entry = REGISTRY.lookup(tx["input"][:10], tx["to"])
        self.assertIsNotNone(entry, name)
        return entry, abi.decode_calldata(entry.abi, tx["input"])

    def test_report_task_completion(self):
        entry, call = self.decode("0x8b31a892")
        self.assertEqual(call.signature, "reportTaskCompletion(address,uint8,bool,uint256)")
        self.assertEqual(entry.source, "cortensor/cor_cognetive_level.json")
        self.assertEqual([a["type"] for a in call.arguments], ["address", "uint8", "bool", "uint256"])
        address = call.arguments[0]["value"]
        self.assertRegex(address, r"^0x[0-9a-f]{40}$")
        self.assertIsInstance(call.arguments[2]["value"], bool)

    def test_register_node(self):
        _, call = self.decode("0x6b87fb29")
        self.assertEqual(call.signature, "registerNode(address,uint8)")
        self.assertEqual(len(call.arguments), 2)

    def test_commit_with_dynamic_string_and_bytes(self):
        _, call = self.decode("0x65094ca9")
        self.assertEqual(call.signature, "commit(uint256,string,bytes,uint256)")
        types = [a["type"] for a in call.arguments]
        self.assertEqual(types, ["uint256", "string", "bytes", "uint256"])
        self.assertIsInstance(call.arguments[1]["value"], str)
        self.assertTrue(call.arguments[2]["value"].startswith("0x"))

    def test_precommit(self):
        _, call = self.decode("0x9daca36c")
        self.assertEqual(call.signature, "precommit(uint256,bytes32,bytes,uint256)")
        self.assertRegex(call.arguments[1]["value"], r"^0x[0-9a-f]{64}$")

    def test_session_queue_signatures(self):
        _, end2 = self.decode("0x18b77ecc")
        self.assertEqual(end2.signature, "end2(uint256,uint256,bool)")
        self.assertEqual(end2.arguments[0]["value"], "172")
        self.assertEqual(end2.arguments[1]["value"], "2166")
        self.assertIs(end2.arguments[2]["value"], False)
        _, end_precommit = self.decode("0x28962603")
        self.assertEqual(end_precommit.signature, "endPrecommit(uint256,uint256,bool)")

    def test_unknown_method_id_is_not_guessed(self):
        fixture = load("0xeaf75f38")
        self.assertIsNone(REGISTRY.lookup(fixture["transaction"]["input"][:10], fixture["transaction"]["to"]))


class CalldataRefusalTest(unittest.TestCase):
    """Each refusal starts from the end2 call that decodes in the sibling test and changes one thing."""

    def setUp(self):
        fixture = load("0x18b77ecc")
        self.data = fixture["transaction"]["input"]
        self.entry = REGISTRY.lookup(self.data[:10], fixture["transaction"]["to"])
        abi.decode_calldata(self.entry.abi, self.data)  # the sibling success case

    def test_wrong_selector(self):
        mutated = self.data[:2] + "00" + self.data[4:]
        with self.assertRaises(abi.AbiDecodeError) as caught:
            abi.decode_calldata(self.entry.abi, mutated)
        self.assertEqual(str(caught.exception), "selector does not match the function ABI")

    def test_bool_out_of_range(self):
        mutated = self.data[:-1] + "2"
        with self.assertRaises(abi.AbiDecodeError) as caught:
            abi.decode_calldata(self.entry.abi, mutated)
        self.assertEqual(str(caught.exception), "bool out of range")

    def test_truncated(self):
        with self.assertRaises(abi.AbiDecodeError) as caught:
            abi.decode_calldata(self.entry.abi, self.data[:-64])
        self.assertEqual(str(caught.exception), "read past end of data")


class RevertDecodingTest(unittest.TestCase):
    def test_error_string_from_recorded_eth_call(self):
        data = load("0x8b31a892")["eth_call_latest"]["error"]["data"]
        decoded = abi.decode_revert(data)
        self.assertEqual((decoded.kind, decoded.reason), ("error_string", "CL: Node not registered"))

    def test_panic(self):
        data = "0x4e487b71" + format(0x11, "064x")
        decoded = abi.decode_revert(data)
        self.assertEqual(decoded.kind, "panic")
        self.assertEqual(decoded.reason, "Panic(0x11): arithmetic overflow or underflow")

    def test_custom_error_with_abi(self):
        error = {"type": "error", "name": "DeadlinePassed", "inputs": [{"name": "deadline", "type": "uint256"}, {"name": "nowTime", "type": "uint256"}]}
        data = abi.selector_of(error) + format(100, "064x") + format(250, "064x")
        decoded = abi.decode_revert(data, [error])
        self.assertEqual(decoded.kind, "custom_error")
        self.assertEqual(decoded.reason, "DeadlinePassed(deadline=100, nowTime=250)")

    def test_custom_error_without_abi_stays_unknown(self):
        error = {"type": "error", "name": "DeadlinePassed", "inputs": [{"name": "deadline", "type": "uint256"}, {"name": "nowTime", "type": "uint256"}]}
        data = abi.selector_of(error) + format(100, "064x") + format(250, "064x")
        decoded = abi.decode_revert(data, [])
        self.assertEqual((decoded.kind, decoded.reason, decoded.selector), ("unknown", None, abi.selector_of(error)))

    def test_empty(self):
        self.assertEqual(abi.decode_revert("0x").kind, "empty")
        self.assertEqual(abi.decode_revert(None).kind, "empty")


class NestedTypesTest(unittest.TestCase):
    def test_dynamic_array_of_tuples_with_strings(self):
        fn = {"type": "function", "name": "f", "inputs": [
            {"name": "items", "type": "tuple[]", "components": [{"name": "id", "type": "uint256"}, {"name": "label", "type": "string"}]},
            {"name": "flag", "type": "bool"},
        ]}
        self.assertEqual(abi.signature(fn), "f((uint256,string)[],bool)")
        # Hand-encoded: offset to array, flag, then the array.
        words = [
            0x40, 1,              # head: offset of items, flag=true
            2,                    # items length
            0x40, 0xC0,           # offsets of the two tuples (relative to the element area)
            7, 0x40, 2,           # tuple 0: id=7, offset of label, label length
            None,                 # "hi"
            9, 0x40, 0,           # tuple 1: id=9, offset of label, empty label
        ]
        body = ""
        for word in words:
            body += ("6869" + "00" * 30) if word is None else format(word, "064x")
        call = abi.decode_calldata(fn, abi.selector_of(fn) + body)
        self.assertEqual(call.arguments[0]["value"], [["7", "hi"], ["9", ""]])
        self.assertIs(call.arguments[1]["value"], True)


if __name__ == "__main__":
    unittest.main()
