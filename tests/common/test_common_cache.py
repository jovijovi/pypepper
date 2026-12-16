import pytest
from cachetools import cached

from pypepper.common import cache
from pypepper.common.utils import time


@cached(cache={})
def fib(n):
    return n if n < 2 else fib(n - 1) + fib(n - 2)


def non_cache_fib(n):
    return n if n < 2 else non_cache_fib(n - 1) + non_cache_fib(n - 2)


_fib_n = 32
_result = 2178309


def test_cache_func():
    print(time.get_utc_datetime())
    x = fib(_fib_n)
    print(time.get_utc_datetime())
    print("Fib=", x)
    assert x == _result


def test_non_cache_func():
    print(time.get_utc_datetime())
    x = non_cache_fib(_fib_n)
    print(time.get_utc_datetime())
    print("Fib(NonCache)=", x)
    assert x == _result


def test_cache_set():
    # New cache-set
    cache_set = cache.new_cache_set()

    # New cache1
    cache1a = cache_set.new("cache1")
    cache1a.set("key1", "value1")
    value1 = cache1a.get("key1")
    print(f"cache1a.key=key1, value={value1}")
    assert value1 == "value1"

    # Get cache1
    cache1b = cache_set.get("cache1")
    print(f"cache1b.key=key1, value={cache1b.get('key1')}")
    assert cache1b.get("key1") == "value1"

    # New cache2
    cache2 = cache_set.new(
        name="cache2",
        ttl=2,
        maxsize=4,
    )
    cache2.set("key2", "value2")
    cache2.set("key3", "value3")
    cache2.set("key4", "value4")
    assert cache2.get("key2") == "value2"
    time.sleep(second=1)
    assert cache2.get("key2") == "value2"
    time.sleep(second=1.1)
    assert cache2.get("key2") is None
    assert cache2.get("key3") is None
    assert cache2.get("key4") is None

    # Clear cache-set
    cache_set.clear()
    assert cache1a.get("key1") is None
    assert cache1b.get("key1") is None


def test_empty_cache_set():
    cache_set = cache.new_cache_set()

    none_cache_set = cache_set.get("NOT_EXISTED")
    assert none_cache_set is None

    cache1 = cache_set.new("cache1")

    nothing1 = cache1.get("foo")
    assert nothing1 is None

    nothing2 = cache1.get(None)
    assert nothing2 is None


def test_cache_falsy_keys_are_readable():
    c = cache.new_cache()
    c.set(0, "zero")
    c.set("", "empty")
    assert c.get(0) == "zero"
    assert c.get("") == "empty"
    assert c.get(1, "missing") == "missing"
    # bool False hashes equal to 0 in Python dicts; still readable as a key.
    c2 = cache.new_cache()
    c2.set(False, "false")
    assert c2.get(False) == "false"
    assert c2.get(0) == "false"


def test_new_cache_forwards_maxsize_and_ttl():
    c = cache.new_cache(maxsize=2, ttl=5)
    assert c.maxsize == 2
    assert c.ttl == 5
    c.set("a", 1)
    c.set("b", 2)
    c.set("c", 3)
    assert len(c) == 2
    assert c.get("a") is None
    assert c.get("c") == 3


def test_cache_set_ignores_value_exceeding_maxsize():
    from pypepper.common.cache import Cache

    zero_cap = Cache(maxsize=0, ttl=60)
    zero_cap.set("too-big", "value")
    assert zero_cap.get("too-big") is None


if __name__ == "__main__":
    pytest.main()
