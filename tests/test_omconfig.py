"""The config edits made on top of `openminion setup` output."""

import unittest

from wif import omconfig


def setup_like():
    # Trimmed copy of the structure `openminion setup` wrote on the runner.
    return {
        "gateway": {"api_turn_timeout_seconds": 45},
        "providers": {
            "openai": {"base_url": "http://127.0.0.1:8080/v1", "timeout_seconds": 60},
            "cortensor": {"timeout_seconds": 420, "precommit_timeout_seconds": 300},
            "groq": {"model": "m"},
        },
        "agents": {"main": {"provider_config_overrides": {"timeout_seconds": 60}}},
        "runtime": {"brain_turn_timeout_seconds": 300, "chat_turn_timeout_seconds": 90.0},
    }


class TimeoutTest(unittest.TestCase):
    def test_every_provider_request_and_turn_limit_is_raised(self):
        config = omconfig.set_timeouts(setup_like(), provider_seconds=900, turn_seconds=1020)
        self.assertEqual({k: v["timeout_seconds"] for k, v in config["providers"].items()},
                         {"openai": 900, "cortensor": 900, "groq": 900})
        self.assertEqual(config["agents"]["main"]["provider_config_overrides"]["timeout_seconds"], 900)
        self.assertEqual(config["runtime"]["brain_turn_timeout_seconds"], 1020)
        self.assertEqual(config["runtime"]["chat_turn_timeout_seconds"], 1020.0)

    def test_unrelated_timeouts_are_left_alone(self):
        config = omconfig.set_timeouts(setup_like(), provider_seconds=900, turn_seconds=1020)
        self.assertEqual(config["gateway"]["api_turn_timeout_seconds"], 45)
        self.assertEqual(config["providers"]["cortensor"]["precommit_timeout_seconds"], 300)


class BlockchainTest(unittest.TestCase):
    def test_explicit_network_is_read_only(self):
        config = omconfig.add_blockchain({}, omconfig.CORTENSOR_RPC, omconfig.CORTENSOR_CHAIN_ID)
        self.assertEqual(config["runtime"]["tools"]["blockchain"], {
            "enabled": True, "rpc_url": "https://mainnet1-rpc.cortensor.org", "chain_id": 4485770, "writes_enabled": False,
        })

    def test_unknown_provider_is_refused(self):
        self.assertEqual(omconfig.provider_settings("groq", None)["model"], "llama-3.3-70b-versatile")
        with self.assertRaises(SystemExit) as caught:
            omconfig.provider_settings("openai-paid", None)
        self.assertEqual(str(caught.exception), "unknown provider 'openai-paid'; choose one of ['cortensor-portal', 'gemini', 'groq', 'local']")


if __name__ == "__main__":
    unittest.main()
