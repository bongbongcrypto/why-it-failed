"""Minimal Solidity ABI decoding: calldata, Error(string), Panic(uint256), custom errors.

Written for this project with the standard library only, so the decoder can be
tested on recorded fixtures without installing anything. In the agent run the
same calldata is also decoded by OpenMinion's ``blockchain.debug`` and the two
results are compared.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Any

from .keccak import selector as _selector

ERROR_STRING_SELECTOR = "0x08c379a0"
PANIC_SELECTOR = "0x4e487b71"

PANIC_CODES = {
    0x00: "generic compiler panic",
    0x01: "assert failed",
    0x11: "arithmetic overflow or underflow",
    0x12: "division or modulo by zero",
    0x21: "invalid enum value",
    0x22: "bad storage byte array encoding",
    0x31: "pop on an empty array",
    0x32: "array index out of bounds",
    0x41: "out of memory",
    0x51: "call to an uninitialised internal function",
}


class AbiDecodeError(ValueError):
    pass


# Calldata is written by whoever sent the call. Array elements may all point at the same long
# tail, so a few hundred kilobytes could decode to gigabytes. Every decode gets a budget.
MAX_DECODED_BYTES = 65_536
_budget = threading.local()


def _spend(size: int) -> None:
    left = getattr(_budget, "left", None)
    if left is None:
        return
    left -= size
    _budget.left = left
    if left < 0:
        raise AbiDecodeError(f"decoded arguments exceed {MAX_DECODED_BYTES} bytes")


def canonical_type(param: dict[str, Any]) -> str:
    kind = param["type"]
    if kind.startswith("tuple"):
        inner = ",".join(canonical_type(c) for c in param.get("components", []))
        return f"({inner}){kind[5:]}"
    return kind


def signature(item: dict[str, Any]) -> str:
    return f"{item['name']}(" + ",".join(canonical_type(p) for p in item.get("inputs", [])) + ")"


def selector_of(item: dict[str, Any]) -> str:
    return _selector(signature(item))


def _hex_to_bytes(data: str) -> bytes:
    text = data[2:] if data.startswith(("0x", "0X")) else data
    if len(text) % 2:
        raise AbiDecodeError("odd-length hex")
    try:
        return bytes.fromhex(text)
    except ValueError as exc:
        raise AbiDecodeError("not hex") from exc


_ARRAY = re.compile(r"^(.*)\[(\d*)\]$")


def _is_dynamic(param: dict[str, Any]) -> bool:
    kind = param["type"]
    match = _ARRAY.match(kind)
    if match:
        if match.group(2) == "":
            return True
        return _is_dynamic({**param, "type": match.group(1)})
    if kind in ("string", "bytes"):
        return True
    if kind == "tuple":
        return any(_is_dynamic(c) for c in param.get("components", []))
    return False


def _head_size(param: dict[str, Any]) -> int:
    if _is_dynamic(param):
        return 32
    kind = param["type"]
    match = _ARRAY.match(kind)
    if match:
        return int(match.group(2)) * _head_size({**param, "type": match.group(1)})
    if kind == "tuple":
        return sum(_head_size(c) for c in param.get("components", []))
    return 32


def _word(data: bytes, offset: int) -> bytes:
    if offset < 0 or offset + 32 > len(data):
        raise AbiDecodeError("read past end of data")
    return data[offset:offset + 32]


def _uint(data: bytes, offset: int) -> int:
    return int.from_bytes(_word(data, offset), "big")


def _decode_one(param: dict[str, Any], data: bytes, offset: int) -> Any:
    """Decode the value whose head sits at ``offset`` within ``data`` (the enclosing tuple's body)."""
    kind = param["type"]
    if _is_dynamic(param):
        pointer = _uint(data, offset)
        return _decode_tail(param, data, pointer)
    match = _ARRAY.match(kind)
    if match:
        element = {**param, "type": match.group(1)}
        size = _head_size(element)
        return [_decode_one(element, data, offset + i * size) for i in range(int(match.group(2)))]
    if kind == "tuple":
        return _decode_sequence(param.get("components", []), data[offset:])
    word = _word(data, offset)
    _spend(32)
    if kind == "address":
        if any(word[:12]):
            raise AbiDecodeError("address has dirty high bytes")
        return "0x" + word[12:].hex()
    if kind == "bool":
        value = int.from_bytes(word, "big")
        if value not in (0, 1):
            raise AbiDecodeError("bool out of range")
        return bool(value)
    if kind.startswith("uint"):
        bits = int(kind[4:] or 256)
        value = int.from_bytes(word, "big")
        if value >> bits:
            raise AbiDecodeError(f"{kind} out of range")
        return value
    if kind.startswith("int"):
        bits = int(kind[3:] or 256)
        value = int.from_bytes(word, "big", signed=True)
        if not -(1 << (bits - 1)) <= value < (1 << (bits - 1)):
            raise AbiDecodeError(f"{kind} out of range")
        return value
    if kind.startswith("bytes"):
        size = int(kind[5:])
        if any(word[size:]):
            raise AbiDecodeError(f"{kind} has dirty low bytes")
        return "0x" + word[:size].hex()
    raise AbiDecodeError(f"unsupported type {kind}")


def _decode_tail(param: dict[str, Any], data: bytes, pointer: int) -> Any:
    kind = param["type"]
    if kind in ("string", "bytes"):
        length = _uint(data, pointer)
        start = pointer + 32
        if start + length > len(data):
            raise AbiDecodeError("dynamic value runs past end of data")
        _spend(32 + length)
        raw = data[start:start + length]
        if kind == "bytes":
            return "0x" + raw.hex()
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AbiDecodeError("string is not UTF-8") from exc
    match = _ARRAY.match(kind)
    if match:
        element = {**param, "type": match.group(1)}
        if match.group(2) == "":
            count = _uint(data, pointer)
            body = data[pointer + 32:]
        else:
            count = int(match.group(2))
            body = data[pointer:]
        if count > 10_000:
            raise AbiDecodeError("array too long")
        _spend(32 * count)
        return _decode_sequence([element] * count, body)
    if kind == "tuple":
        return _decode_sequence(param.get("components", []), data[pointer:])
    raise AbiDecodeError(f"unsupported dynamic type {kind}")


def _decode_sequence(params: list[dict[str, Any]], data: bytes) -> list[Any]:
    values = []
    offset = 0
    for param in params:
        values.append(_decode_one(param, data, offset))
        offset += _head_size(param)
    return values


def decode_values(params: list[dict[str, Any]], data: bytes, limit: int = MAX_DECODED_BYTES) -> list[Any]:
    """Decode ``params`` from ``data``; refuses once the decoded values pass ``limit`` bytes."""
    outer = getattr(_budget, "left", None)
    _budget.left = limit if outer is None else outer
    try:
        return _decode_sequence(params, data)
    finally:
        if outer is None:
            _budget.left = None


@dataclass
class DecodedCall:
    selector: str
    signature: str
    arguments: list[dict[str, Any]]


def decode_calldata(function_abi: dict[str, Any], calldata: str) -> DecodedCall:
    raw = _hex_to_bytes(calldata)
    if len(raw) < 4:
        raise AbiDecodeError("calldata shorter than a selector")
    expected = selector_of(function_abi)
    if "0x" + raw[:4].hex() != expected:
        raise AbiDecodeError("selector does not match the function ABI")
    params = function_abi.get("inputs", [])
    values = decode_values(params, raw[4:])
    arguments = [
        {"name": p.get("name") or f"arg{i}", "type": canonical_type(p), "value": _jsonable(v)}
        for i, (p, v) in enumerate(zip(params, values))
    ]
    return DecodedCall(selector=expected, signature=signature(function_abi), arguments=arguments)


def _jsonable(value: Any) -> Any:
    """Integers above 2**53 lose precision in JSON readers, so every integer becomes a decimal string."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


@dataclass
class DecodedRevert:
    kind: str  # error_string | panic | custom_error | empty | unknown
    reason: str | None
    selector: str | None
    name: str | None = None
    arguments: list[dict[str, Any]] | None = None


def decode_revert(data: str | None, error_abis: list[dict[str, Any]] | None = None) -> DecodedRevert:
    if not data or data in ("0x", "0X"):
        return DecodedRevert(kind="empty", reason=None, selector=None)
    raw = _hex_to_bytes(data)
    if len(raw) < 4:
        return DecodedRevert(kind="unknown", reason=None, selector=None)
    head = "0x" + raw[:4].hex()
    if head == ERROR_STRING_SELECTOR:
        try:
            (text,) = decode_values([{"type": "string"}], raw[4:])
        except AbiDecodeError:
            return DecodedRevert(kind="unknown", reason=None, selector=head)
        return DecodedRevert(kind="error_string", reason=text, selector=head, name="Error")
    if head == PANIC_SELECTOR:
        try:
            (code,) = decode_values([{"type": "uint256"}], raw[4:])
        except AbiDecodeError:
            return DecodedRevert(kind="unknown", reason=None, selector=head)
        label = PANIC_CODES.get(code, "unknown panic code")
        return DecodedRevert(kind="panic", reason=f"Panic(0x{code:02x}): {label}", selector=head, name="Panic")
    for error in error_abis or []:
        if selector_of(error) == head:
            try:
                values = decode_values(error.get("inputs", []), raw[4:])
            except AbiDecodeError:
                continue
            arguments = [
                {"name": p.get("name") or f"arg{i}", "type": canonical_type(p), "value": _jsonable(v)}
                for i, (p, v) in enumerate(zip(error.get("inputs", []), values))
            ]
            rendered = ", ".join(f"{a['name']}={a['value']}" for a in arguments)
            return DecodedRevert(
                kind="custom_error",
                reason=f"{error['name']}({rendered})",
                selector=head,
                name=error["name"],
                arguments=arguments,
            )
    return DecodedRevert(kind="unknown", reason=None, selector=head)
