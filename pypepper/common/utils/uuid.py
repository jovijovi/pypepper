import uuid

from pypepper.exceptions import InternalException


def new_uuid() -> str:
    """
    Generate a new UUID(v4)
    :return: a new UUID(v4) string
    """

    return str(uuid.uuid4())


def new_uuid_32bits() -> str:
    """
    Generate a 32-hex-character (128-bit) UUID(v4) string without ``"-"``.
    :return: a 32-char hexadecimal UUID(v4) string
    """

    return uuid.uuid4().hex


def custom_uuid(length: int = 6) -> str:
    """
    Generate a hexadecimal UUID(v4)-based identifier of exact length ``length``.
    :param length: requested output length (>= 1)
    :return: hexadecimal identifier with length ``length``
    """

    if not isinstance(length, int) or isinstance(length, bool) or length <= 0:
        raise InternalException("invalid length")

    chunks = (length + 31) // 32
    return "".join(new_uuid_32bits() for _ in range(chunks))[:length]
