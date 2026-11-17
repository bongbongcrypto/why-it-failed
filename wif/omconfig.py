"""Build the OpenMinion config used inside the Actions job.

The provider part is written by OpenMinion's own ``openminion setup`` command;
this module adds the read-only explicit blockchain network and the action
policy, then writes the result to a job-local path. No key is ever written: a
hosted provider is referenced by the name of an environment variable only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

CORTENSOR_RPC = "https://mainnet1-rpc.cortensor.org"
CORTENSOR_CHAIN_ID = 4485770

# provider id -> (setup preset, default model, base url or "", key variable or "")
PROVIDERS = {
    "local": ("custom-openai-compatible", "local-model", "http://127.0.0.1:8080/v1", "OPENAI_COMPATIBLE_API_KEY"),
    "gemini": ("gemini", "gemini-3.6-flash", "", "GEMINI_API_KEY"),
    "groq": ("groq", "llama-3.3-70b-versatile", "", "GROQ_API_KEY"),
    "cortensor-portal": ("cortensor-portal", "oss-20b", "", "CORTENSOR_API_KEY"),
}


def provider_settings(provider: str, model: str | None) -> dict[str, str]:
    if provider not in PROVIDERS:
        raise SystemExit(f"unknown provider {provider!r}; choose one of {sorted(PROVIDERS)}")
    preset, default_model, base_url, key_env = PROVIDERS[provider]
    return {
        "provider": provider,
        "preset": preset,
        "model": model or default_model,
        "base_url": base_url,
        "key_env": key_env,
    }


def run_setup(settings: dict[str, str], home: Path) -> Path:
    env = dict(os.environ)
    env["OPENMINION_HOME"] = str(home)
    env["OPENMINION_NO_UPDATE_CHECK"] = "1"
    if settings["provider"] == "local":
        # The runner-local server needs no key; the preset still asks for a variable.
        env.setdefault(settings["key_env"], "no-key-local-server")
    elif not env.get(settings["key_env"]):
        raise SystemExit(f"{settings['key_env']} is not set for provider {settings['provider']}")
    command = [
        sys.executable, "-m", "openminion", "setup",
        "--provider", settings["preset"],
        "--model", settings["model"],
        "--no-chat",
    ]
    if settings["base_url"]:
        command += ["--base-url", settings["base_url"]]
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=300)
    print("openminion setup exit", result.returncode)
    print(result.stdout[-4000:])
    if result.returncode != 0:
        print(result.stderr[-4000:], file=sys.stderr)
        raise SystemExit("openminion setup failed")
    written = home / ".openminion" / "agents.json"
    if not written.is_file():
        candidates = sorted(home.rglob("agents.json"))
        if not candidates:
            raise SystemExit("openminion setup wrote no agents.json")
        written = candidates[0]
    return written


def add_blockchain(config: dict, rpc_url: str, chain_id: int) -> dict:
    runtime = config.setdefault("runtime", {})
    tools = runtime.setdefault("tools", {})
    tools["blockchain"] = {
        "enabled": True,
        "rpc_url": rpc_url,
        "chain_id": chain_id,
        "writes_enabled": False,
    }
    config["action_policy"] = {
        "mode": "auto",
        "default_action": "require_confirm",
        "allow_read_only_without_prompt": True,
    }
    return config


def set_timeouts(config: dict, provider_seconds: int, turn_seconds: int) -> dict:
    """Give a slow model room: every provider request timeout and the runtime turn limits.

    The setup defaults (60 s per provider request, 90 s chat turn, 300 s brain turn) fit hosted
    models; a small model on a 2-CPU runner reads a 6000-token prompt in about four minutes.
    """

    def walk(value, under_provider: bool) -> None:
        if isinstance(value, dict):
            if under_provider and "timeout_seconds" in value:
                value["timeout_seconds"] = provider_seconds
            for key, child in value.items():
                walk(child, under_provider or key in ("providers", "provider_config_overrides"))
        elif isinstance(value, list):
            for child in value:
                walk(child, under_provider)

    walk(config, False)
    for entry in (config.get("providers") or {}).values():
        if isinstance(entry, dict):
            entry["timeout_seconds"] = provider_seconds
    runtime = config.setdefault("runtime", {})
    runtime["brain_turn_timeout_seconds"] = turn_seconds
    runtime["chat_turn_timeout_seconds"] = float(turn_seconds)
    return config


def redacted(config: dict) -> dict:
    """A copy safe to print: any inline key value is replaced."""

    def walk(value):
        if isinstance(value, dict):
            return {
                k: ("<redacted>" if k == "api_key" and v else walk(v))
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [walk(v) for v in value]
        return value

    return walk(config)


def build(provider: str, model: str | None, out_dir: Path, rpc_url: str = CORTENSOR_RPC,
          chain_id: int = CORTENSOR_CHAIN_ID, model_timeout: int = 900) -> tuple[Path, dict[str, str]]:
    settings = provider_settings(provider, model)
    if settings["provider"] == "local":
        # The runner-local server ignores keys, but the OpenAI-compatible adapter wants a value.
        os.environ.setdefault(settings["key_env"], "no-key-local-server")
    home = out_dir / "home"
    home.mkdir(parents=True, exist_ok=True)
    written = run_setup(settings, home)
    config = json.loads(written.read_text(encoding="utf-8"))
    config = add_blockchain(config, rpc_url, chain_id)
    config = set_timeouts(config, provider_seconds=model_timeout, turn_seconds=model_timeout + 120)
    target = out_dir / "agents.json"
    target.write_text(json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(target, 0o600)
    print(json.dumps(redacted(config), indent=1, sort_keys=True)[:6000])
    return target, settings
