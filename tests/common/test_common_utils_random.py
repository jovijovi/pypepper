import pytest

from pypepper.common.utils.random import random


def test_rand_int_between():
    for i in range(10):
        result = random.rand_int_between(-3, 3)
        print("rand_int_between(-3, 3)=", result)
        assert result != 3


def test_rand_uint_between():
    for i in range(10):
        result = random.rand_uint_between(0, 3)
        print("rand_uint_between(0, 3)=", result)
        assert result != 3

    try:
        print(random.rand_uint_between(-1, 1))
    except Exception as e:
        print("Expected error=", e)


def test_rand_boolean():
    for i in range(10):
        result = random.rand_boolean()
        print("rand_boolean()=", result)
        assert result in [True, False]


def test_rand_case():
    for i in range(10):
        result = random.rand_case('a0b1c2d3e4f5. TEST"测试')
        print(result)


def test_rand_uppercase():
    for i in range(10):
        result = random.rand_uppercase('a0b1c2d3e4f5. тест"テスト')
        print(result)


def test_rand_lowercase():
    for i in range(10):
        result = random.rand_lowercase('A0B1C2D3E4F5. Ensayo"테스트')
        print(result)


def test_rand_int_seed():
    for i in range(10):
        result = random.rand_int_seed(4)
        print("rand_int_seed()=", result)
        assert result < 10000


def test_rand_hex_seed():
    for i in range(10):
        result = random.rand_hex_seed()
        print("rand_str_seed()=", result)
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


if __name__ == '__main__':
    pytest.main()
