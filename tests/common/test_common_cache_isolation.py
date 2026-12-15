from concurrent.futures import ThreadPoolExecutor

from pypepper.common import cache


def test_cache_sets_are_isolated():
    cs1 = cache.new_cache_set()
    cs2 = cache.new_cache_set()

    cs1.new("x").set("k", 1)
    cs2.clear()

    assert cs1.get("x") is not None
    assert cs1.get("x").get("k") == 1
    assert cs2.get("x") is None


def test_cache_set_clear_is_local():
    cs1 = cache.new_cache_set()
    cs2 = cache.new_cache_set()

    cs1.new("a").set("k", "v1")
    cs2.new("a").set("k", "v2")

    cs1.clear()
    assert cs1.get("a") is None
    assert cs2.get("a").get("k") == "v2"


def test_cache_instances_have_independent_locks():
    c1 = cache.new_cache()
    c2 = cache.new_cache()
    assert c1._lock is not c2._lock


def test_cache_set_concurrent_new_returns_same_instance():
    cs = cache.new_cache_set()

    def create(_i: int):
        return cs.new("shared")

    with ThreadPoolExecutor(max_workers=8) as pool:
        caches = list(pool.map(create, range(32)))

    assert all(c is caches[0] for c in caches)
    assert cs.get("shared") is caches[0]


def test_cache_set_new_ignores_params_on_hit():
    cs = cache.new_cache_set()
    first = cs.new("named", maxsize=8, ttl=30)
    second = cs.new("named", maxsize=128, ttl=1)
    assert second is first
    assert first.maxsize == 8
    assert first.ttl == 30


def test_cache_and_cache_set_clear_are_thread_safe():
    cs = cache.new_cache_set()
    shared = cs.new("race", maxsize=64, ttl=60)

    # Direct MutableMapping operations are locked as well.
    shared["k0"] = "v0"
    assert shared.setdefault("k0", "ignored") == "v0"
    assert shared.setdefault("k1", "v1") == "v1"
    shared.update({"k2": "v2"}, k3="v3")
    assert shared.currsize == 4
    assert set(shared) == {"k0", "k1", "k2", "k3"}
    assert set(shared.keys()) == {"k0", "k1", "k2", "k3"}
    assert set(shared.values()) == {"v0", "v1", "v2", "v3"}
    assert dict(shared.items()) == {"k0": "v0", "k1": "v1", "k2": "v2", "k3": "v3"}
    assert "Cache(" in repr(shared)
    assert len(shared) == 4
    assert shared.pop("k0") == "v0"
    assert shared.pop("missing", "fallback") == "fallback"

    errors: list[BaseException] = []

    def _worker(tid: int) -> None:
        try:
            for i in range(40):
                c = cs.new("race")
                key = f"k-{tid}-{i}"
                c.set(key, i)
                c.setdefault(f"sd-{tid}-{i}", i)
                _ = c.get(key)
                _ = key in c
                _ = list(c)
                _ = list(c.items())
                _ = c.currsize
                _ = repr(c)
                if i % 10 == 0:
                    cs.clear()
        except BaseException as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_worker, range(8)))

    assert errors == []
