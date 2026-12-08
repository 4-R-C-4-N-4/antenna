"""Bit packing and string forms (spec section 7). Phase 0 uses the 1-bit rung."""

from __future__ import annotations


def bits_to_str(bits: list[int]) -> str:
    return "".join("1" if b else "0" for b in bits)


def str_to_bits(s: str) -> list[int]:
    if any(c not in "01" for c in s):
        raise ValueError("bit string may only contain 0 and 1")
    return [1 if c == "1" else 0 for c in s]


def pack_bits(bits: list[int]) -> bytes:
    """MSB first; the final byte is zero-padded on the right."""
    out = bytearray()
    for i in range(0, len(bits), 8):
        chunk = bits[i : i + 8]
        v = 0
        for b in chunk:
            v = (v << 1) | (1 if b else 0)
        v <<= 8 - len(chunk)
        out.append(v)
    return bytes(out)


def unpack_bits(data: bytes, n: int | None = None) -> list[int]:
    bits = [(byte >> (7 - i)) & 1 for byte in data for i in range(8)]
    return bits if n is None else bits[:n]


def msb_bits(data: bytes) -> list[int]:
    """One bit per byte: the most significant bit (OsEntropySource rule)."""
    return [b >> 7 for b in data]
