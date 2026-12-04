"""Canonical serialization and hashing shared by IDs, provenance and replay checks."""

from __future__ import annotations

import hashlib
import json
from typing import Any

HASH_PREFIX = "sha256:"


def canonical_json(obj: Any) -> str:
    """Stable JSON text: sorted keys, no whitespace, non-ASCII kept as-is.

    Used wherever bytes must be identical across runs and machines (IDs, fingerprints,
    the proposal hash).
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(text: str) -> str:
    """Hash in the ``sha256:<hex>`` form used by ``ContentHash`` fields."""
    return HASH_PREFIX + sha256_hex(text)
