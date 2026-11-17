"""Method-ID registry for chain 4485770, built from published ABIs.

Sources (licence notice in abi/cortensor/LICENSE.conomo-bot): two MIT-licensed ABI files from the
community conomo-bot, plus two function signatures matched by selector. A
method ID with no match is reported as the raw ID, never guessed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .abi import selector_of, signature

ABI_ROOT = Path(__file__).resolve().parents[1] / "abi"


@dataclass
class Entry:
    selector: str
    signature: str
    abi: dict[str, Any]
    source: str


@dataclass
class Registry:
    functions: dict[str, list[Entry]] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    contracts: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add_abi(self, items: list[dict[str, Any]], source: str) -> None:
        for item in items:
            if item.get("type") == "function":
                clean = {k: item[k] for k in ("type", "name", "inputs", "outputs", "stateMutability") if k in item}
                clean["inputs"] = [_strip(p) for p in clean.get("inputs", [])]
                clean["outputs"] = [_strip(p) for p in clean.get("outputs", [])]
                entry = Entry(selector_of(clean), signature(clean), clean, source)
                bucket = self.functions.setdefault(entry.selector, [])
                if all(e.signature != entry.signature for e in bucket):
                    bucket.append(entry)
            elif item.get("type") == "error":
                clean = {"type": "error", "name": item["name"], "inputs": [_strip(p) for p in item.get("inputs", [])]}
                if clean not in self.errors:
                    self.errors.append(clean)

    def lookup(self, selector: str, to_address: str | None = None) -> Entry | None:
        """Return the one matching function, preferring the ABI named for the target contract."""
        candidates = self.functions.get(selector.lower(), [])
        if not candidates:
            return None
        hint = self.contracts.get((to_address or "").lower())
        if hint:
            preferred = [c for c in candidates if c.source.endswith(hint["abi"])]
            if len(preferred) == 1:
                return preferred[0]
        if len({c.signature for c in candidates}) == 1:
            return candidates[0]
        return None

    def contract_name(self, address: str | None) -> dict[str, Any] | None:
        return self.contracts.get((address or "").lower())


def _strip(param: dict[str, Any]) -> dict[str, Any]:
    out = {"name": param.get("name", ""), "type": param["type"]}
    if "components" in param:
        out["components"] = [_strip(c) for c in param["components"]]
    return out


def load(root: Path = ABI_ROOT) -> Registry:
    registry = Registry()
    for path in sorted(root.rglob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        relative = path.relative_to(root).as_posix()
        if isinstance(data, list):
            registry.add_abi(data, relative)
        elif isinstance(data, dict) and "functions" in data:
            registry.add_abi(data["functions"] + data.get("errors", []), relative)
        elif isinstance(data, dict) and "contracts" in data:
            for address, info in data["contracts"].items():
                registry.contracts[address.lower()] = info
        elif isinstance(data, dict) and "abi" in data:
            registry.add_abi(data["abi"], relative)
    return registry
