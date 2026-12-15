import pytest

from pypepper.common.utils.random import random


def test_rand_int_between():
    for _i in range(10):
        result = random.rand_int_between(-3, 3)
        assert -3 <= result < 3


def test_rand_uint_between():
    from pypepper.exceptions import InternalException

    for _i in range(10):
        result = random.rand_uint_between(0, 3)
        assert 0 <= result < 3

    with pytest.raises(InternalException, match="invalid range"):
        random.rand_uint_between(-1, 1)


def test_rand_boolean():
    for _i in range(10):
        result = random.rand_boolean()
        assert result in (True, False)


def test_rand_case():
    src = 'a0b1c2d3e4f5. TEST"测试'
    for _i in range(10):
        result = random.rand_case(src)
        assert len(result) == len(src)
        assert result.lower() == src.lower()


def test_rand_uppercase():
    src = 'a0b1c2d3e4f5. тест"テスト'
    for _i in range(10):
        result = random.rand_uppercase(src)
        assert len(result) == len(src)
        assert all(ch in (orig, orig.upper()) for orig, ch in zip(src, result, strict=True))


def test_rand_lowercase():
    src = 'A0B1C2D3E4F5. Ensayo"테스트'
    for _i in range(10):
        result = random.rand_lowercase(src)
        assert len(result) == len(src)
        assert all(ch in (orig, orig.lower()) for orig, ch in zip(src, result, strict=True))


def test_rand_int_seed():
    for _i in range(10):
        result = random.rand_int_seed(4)
        assert 0 <= result < 10000


def test_rand_hex_seed():
    for _i in range(10):
        result = random.rand_hex_seed()
        assert len(result) == random.DEFAULT_ENTROPY * 2


def test_rand_int_seed_covers_full_digit_range_and_large_k():
    from pypepper.exceptions import InternalException

    samples_2_digits = [random.rand_int_seed(2) for _ in range(400)]
    assert all(0 <= val < 100 for val in samples_2_digits)
    # Previously capped at [0, 31]; 400 uniform draws in [0, 100) reliably exceed 31.
    assert any(val >= 32 for val in samples_2_digits)

    big = random.rand_int_seed(350)
    assert 0 <= big < 10**350

    for bad in (0, -3, True):
        with pytest.raises(InternalException, match="positive integer"):
            random.rand_int_seed(bad)  # type: ignore[arg-type]


if __name__ == "__main__":
    pytest.main()
