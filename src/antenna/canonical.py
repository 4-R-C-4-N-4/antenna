"""Canonical JSON encoding and record hashing (spec section 21.6)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

ZERO_HASH = "0" * 64
SCHEMA_VERSION = 1


class CanonicalError(ValueError):
    """A value cannot be canonically encoded or a line is not canonical."""


def check_no_floats(obj: Any, path: str = "$") -> None:
    """Records may only contain str, int, bool, None, list and dict."""
    if isinstance(obj, bool) or obj is None or isinstance(obj, (int, str)):
        return
    if isinstance(obj, float):
        raise CanonicalError(f"float not allowed in records at {path}")
    if isinstance(obj, list):
        for i, v in enumerate(obj):
            check_no_floats(v, f"{path}[{i}]")
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise CanonicalError(f"non-string key at {path}")
            check_no_floats(v, f"{path}.{k}")
        return
    raise CanonicalError(f"unsupported type {type(obj).__name__} at {path}")


def canonical(obj: Any) -> bytes:
    check_no_floats(obj)
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def record_hash(record: dict) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    return sha256_hex(canonical(body))


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    out: dict = {}
    for k, v in pairs:
        if k in out:
            raise CanonicalError(f"duplicate key {k!r}")
        out[k] = v
    return out


def parse_line(line: bytes) -> dict:
    """Parse one stored line (without its trailing newline), strictly.

    The line must decode, contain no duplicate keys, and be byte-identical
    to the canonical encoding of what it parses to.
    """
    try:
        obj = json.loads(line.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except CanonicalError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # incl. JSONDecodeError, huge ints
        raise CanonicalError(f"unparseable line: {type(exc).__name__}") from exc
    if not isinstance(obj, dict):
        raise CanonicalError("record is not an object")
    try:
        enc = canonical(obj)
    except (UnicodeEncodeError, ValueError, RecursionError) as exc:
        raise CanonicalError(f"cannot re-encode record: {type(exc).__name__}") from exc
    if enc != line:
        raise CanonicalError("line is not canonical")
    return obj


def commitment(nonce: str, slots: list) -> str:
    return sha256_hex(canonical({"nonce": nonce, "slots": slots}))
