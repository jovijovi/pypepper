"""Hash digest helpers (bytes and hex)."""

from __future__ import annotations

import hashlib

BinaryLike = str | bytes | bytearray | memoryview

ALLOWED_DIGEST_ALGS = frozenset(
    {
        "sha224",
        "sha256",
        "sha384",
        "sha512",
        "sha3_224",
        "sha3_256",
        "sha3_384",
        "sha3_512",
        "blake2b",
        "blake2s",
    }
)


def get(data: BinaryLike, alg: str) -> bytes:
    """
    Get hash (bytes)

    :param data: data in BinaryLike style
    :param alg: algorithm name in ``ALLOWED_DIGEST_ALGS`` (e.g. ``sha256``, ``sha512``, ``blake2b``)
    :return: hash (bytes)
    :raises ValueError: if ``alg`` is not in ``ALLOWED_DIGEST_ALGS``
    """
    if not isinstance(alg, str) or alg.lower() not in ALLOWED_DIGEST_ALGS:
        raise ValueError(f"digest algorithm {alg!r} is not allowed; use sha256 or stronger")

    h = hashlib.new(alg.lower())

    if isinstance(data, str):
        h.update(bytes(data, "UTF-8"))
    else:
        h.update(data)

    return h.digest()


def get_hex_str(data: BinaryLike, alg: str) -> str:
    """
    Get hash string (hex)

    :param data: data in BinaryLike style
    :param alg: algorithm name in ``ALLOWED_DIGEST_ALGS`` (e.g. ``sha256``, ``sha512``, ``blake2b``)
    :return: hash string (hex)
    :raises ValueError: if ``alg`` is not in ``ALLOWED_DIGEST_ALGS``
    """

    return get(data, alg).hex()
