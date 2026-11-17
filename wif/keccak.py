"""Keccak-256 as used by Ethereum (original Keccak padding, not NIST SHA3).

Pure Python so the decoder and its tests need nothing outside the standard
library. Fast enough for selectors and short revert data.
"""

from __future__ import annotations

_RATE = 136  # bytes, for a 256-bit output
_MASK = (1 << 64) - 1

_ROUND_CONSTANTS = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)

_ROTATIONS = (
    (0, 36, 3, 41, 18),
    (1, 44, 10, 45, 2),
    (62, 6, 43, 15, 61),
    (28, 55, 25, 21, 56),
    (27, 20, 39, 8, 14),
)


def _rotl(value: int, shift: int) -> int:
    shift %= 64
    return ((value << shift) | (value >> (64 - shift))) & _MASK


def _permute(lanes: list[list[int]]) -> None:
    for constant in _ROUND_CONSTANTS:
        # theta
        columns = [lanes[x][0] ^ lanes[x][1] ^ lanes[x][2] ^ lanes[x][3] ^ lanes[x][4] for x in range(5)]
        for x in range(5):
            d = columns[(x - 1) % 5] ^ _rotl(columns[(x + 1) % 5], 1)
            for y in range(5):
                lanes[x][y] ^= d
        # rho and pi
        moved = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                moved[y][(2 * x + 3 * y) % 5] = _rotl(lanes[x][y], _ROTATIONS[x][y])
        # chi
        for x in range(5):
            for y in range(5):
                lanes[x][y] = moved[x][y] ^ ((~moved[(x + 1) % 5][y]) & moved[(x + 2) % 5][y])
        # iota
        lanes[0][0] ^= constant


def keccak256(data: bytes, _delimiter: int = 0x01) -> bytes:
    """Return the 32-byte Keccak-256 digest of ``data``.

    ``_delimiter=0x06`` gives NIST SHA3-256 instead, which the tests compare
    with ``hashlib.sha3_256`` to check the permutation on long inputs.
    """
    padded = bytearray(data)
    padded.append(_delimiter)
    while len(padded) % _RATE:
        padded.append(0)
    padded[-1] |= 0x80

    lanes = [[0] * 5 for _ in range(5)]
    for offset in range(0, len(padded), _RATE):
        block = padded[offset:offset + _RATE]
        for index in range(_RATE // 8):
            x, y = index % 5, index // 5
            lanes[x][y] ^= int.from_bytes(block[index * 8:index * 8 + 8], "little")
        _permute(lanes)

    out = bytearray()
    for index in range(4):
        x, y = index % 5, index // 5
        out += lanes[x][y].to_bytes(8, "little")
    return bytes(out)


def selector(signature: str) -> str:
    """Return the 4-byte function or error selector of a canonical signature as 0x-hex."""
    return "0x" + keccak256(signature.encode("ascii"))[:4].hex()
