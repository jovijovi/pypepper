import pytest

from pypepper.common.utils import uuid


def test_new_uuid():
    for _i in range(10):
        result = uuid.new_uuid()
        print("UUID=", result)
        assert len(result) == 32 + 4


def test_new_uuid_32bits():
    for _i in range(10):
        result = uuid.new_uuid_32bits()
        print("UUID=", result)
        assert len(result) == 32


def test_custom_uuid():
    from pypepper.exceptions import InternalException

    for _i in range(10):
        result = uuid.custom_uuid(6)
        assert len(result) == 6
        int(result, 16)

    for length in (1, 32, 48, 64):
        token = uuid.custom_uuid(length)
        assert len(token) == length
        int(token, 16)

    for invalid in (0, -4, True):
        with pytest.raises(InternalException, match="invalid length"):
            uuid.custom_uuid(invalid)  # type: ignore[arg-type]


if __name__ == "__main__":
    pytest.main()
