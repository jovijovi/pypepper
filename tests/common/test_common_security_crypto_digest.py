import pytest

from pypepper.common.security.crypto import digest

message = "1234567890"
mock_hash_string = "c775e7b757ede630cd0aa1113bd102661ab38829ca52a6422ab782862f268646"


def test_get():
    result = digest.get(bytes(message, "UTF-8"), "sha256")
    assert isinstance(result, bytes)
    assert len(result) == 32


def test_get_hex_str():
    result = digest.get_hex_str(message, "sha256")
    assert result == mock_hash_string


@pytest.mark.parametrize(
    "alg",
    [
        "md5",
        "MD5",
        "sha1",
        "SHA1",
        "sha-1",
        "SHA-1",
        "ssl3-sha1",
        "ssl3-md5",
        "md5-sha1",
        "1.3.14.3.2.26",
        "1.2.840.113549.2.5",
        "ripemd160",
        "shake_128",
        "shake_256",
        " sha256 ",
        "",
        "  ",
    ],
)
def test_weak_digest_rejected(alg: str):
    with pytest.raises(ValueError, match="not allowed"):
        digest.get(b"x", alg)
    with pytest.raises(ValueError, match="not allowed"):
        digest.get_hex_str(b"x", alg)


@pytest.mark.parametrize(
    ("alg", "expected_len"),
    [
        ("sha224", 28),
        ("sha256", 32),
        ("SHA256", 32),
        ("sha384", 48),
        ("sha512", 64),
        ("sha3_224", 28),
        ("sha3_256", 32),
        ("sha3_384", 48),
        ("sha3_512", 64),
        ("blake2b", 64),
        ("blake2s", 32),
    ],
)
def test_allowed_strong_digests(alg: str, expected_len: int):
    out = digest.get(b"abc", alg)
    assert isinstance(out, bytes)
    assert len(out) == expected_len
    assert digest.get_hex_str(b"abc", alg) == out.hex()


def test_non_string_digest_alg_rejected():
    with pytest.raises(ValueError, match="not allowed"):
        digest.get(b"x", None)  # type: ignore[arg-type]
