import pytest
from cryptography.hazmat.primitives import serialization

from pypepper.common.security.crypto.elliptic.algorithm import (
    HashAlgorithmName,
    get_hash_algorithm,
    hash_algorithms,
)
from pypepper.common.security.crypto.elliptic.ecdsa import ecdsa
from pypepper.exceptions import InternalException

data = b"Hello, world!"


def test_ecdsa_sign_verify():
    # New key pair
    key = ecdsa.new_key_pair()

    # Load private key
    private_key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(b"Hello"),
    )
    print("## [ECDSA] private_key_pem=", private_key_pem)

    # Sign
    sig = ecdsa.sign(data, private_key_pem, HashAlgorithmName.SHA256, b"Hello")
    print("## [ECDSA] sig(hex)=", sig.hex())

    # Load public key
    public_key_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    print("## [ECDSA] public_key_pem=", public_key_pem)

    # Verify
    result = ecdsa.verify(
        data=data,
        certificate=public_key_pem,
        sig=sig,
        hash_alg="SHA256",
    )

    assert result is True


@pytest.mark.parametrize("alg", ["md5", "sha1", "MD5", "SHA1"])
def test_ecdsa_rejects_weak_hash(alg: str):
    with pytest.raises(InternalException):
        get_hash_algorithm(alg)


@pytest.mark.parametrize("name", ["MD5", "SHA1"])
def test_hash_algorithm_name_weak_attrs_removed(name: str):
    with pytest.raises(AttributeError):
        getattr(HashAlgorithmName, name)


def test_get_private_key_pem_encryption_handling():
    key = ecdsa.new_key_pair()

    unencrypted_pem = ecdsa.get_private_key_pem(key, passphrase=None)
    assert b"BEGIN PRIVATE KEY" in unencrypted_pem
    sig1 = ecdsa.sign(data, unencrypted_pem, HashAlgorithmName.SHA256)
    assert ecdsa.verify(data, ecdsa.get_public_key_pem(key), sig1, HashAlgorithmName.SHA256) is True

    encrypted_pem = ecdsa.get_private_key_pem(key, passphrase=b"secret-pass")
    assert b"BEGIN ENCRYPTED PRIVATE KEY" in encrypted_pem
    sig2 = ecdsa.sign(data, encrypted_pem, HashAlgorithmName.SHA256, b"secret-pass")
    assert ecdsa.verify(data, ecdsa.get_public_key_pem(key), sig2, HashAlgorithmName.SHA256) is True

    with pytest.raises(ValueError, match="non-empty bytes"):
        ecdsa.get_private_key_pem(key, passphrase=b"")

    with pytest.raises(ValueError, match="non-empty bytes"):
        ecdsa.get_private_key_pem(key, passphrase="bad-type")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="non-empty bytes"):
        ecdsa.get_private_key_pem(key, passphrase=bytearray(b"secret"))  # type: ignore[arg-type]


def test_hash_algorithms_mapping_is_immutable():
    with pytest.raises(TypeError):
        hash_algorithms["md5"] = object()  # type: ignore[index,assignment]


def test_get_hash_algorithm_rejects_non_string():
    with pytest.raises(InternalException):
        get_hash_algorithm(None)  # type: ignore[arg-type]


def test_ecdsa_rejects_non_elliptic_key_types():
    from cryptography.hazmat.primitives.asymmetric import rsa

    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_priv_pem = rsa_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    rsa_pub_pem = rsa_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    with pytest.raises(TypeError, match="elliptic curve private key"):
        ecdsa.sign(data, rsa_priv_pem, HashAlgorithmName.SHA256)
    with pytest.raises(TypeError, match="elliptic curve public key"):
        ecdsa.verify(data, rsa_pub_pem, b"sig", HashAlgorithmName.SHA256)


if __name__ == "__main__":
    pytest.main()
