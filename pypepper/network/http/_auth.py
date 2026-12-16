"""Shared API key extraction and constant-time comparison helpers for HTTP/SSE endpoints."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from hmac import compare_digest


def extract_bearer_or_api_key(headers: Mapping[str, str]) -> str | None:
    """Extract key from ``X-API-Key`` or ``Authorization: Bearer <key>`` headers."""
    authorization = headers.get("Authorization", "")
    bearer = ""
    if authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip()
    return headers.get("X-API-Key") or bearer or None


def normalize_valid_keys(raw_keys: object) -> list[str]:
    """Normalize a YAML key collection into non-empty strings without splitting scalar strings."""
    if not isinstance(raw_keys, Sequence) or isinstance(raw_keys, (str, bytes, bytearray)):
        return []
    return [k for k in raw_keys if isinstance(k, str) and k]


def matches_valid_key(api_key: str, valid_keys: Iterable[object]) -> bool:
    """Constant-time UTF-8 comparison of ``api_key`` against configured key entries."""
    api_key_bytes = api_key.encode("utf-8")
    matched = False
    for key in valid_keys:
        if isinstance(key, str) and key:
            matched |= compare_digest(api_key_bytes, key.encode("utf-8"))
    return matched
