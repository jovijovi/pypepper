import pytest

from pypepper.errors import (
    ERROR_INVALID_LOADER,
    ERROR_INVALID_MODULE_NAME,
    ERROR_NOT_FOUND_MODULE,
)
from pypepper.exceptions import InternalException
from pypepper.loader import Loader, loader


def foo_loader():
    return "foo"


def bar_loader():
    return "bar"


def test_load():
    assert loader.load("foo", foo_loader) == "foo"
    # Re-register same name is ignored
    loader.register("foo", bar_loader)
    assert loader.load("foo") == "foo"
    assert loader.load("bar", bar_loader) == "bar"


def test_invalid_module_name():
    with pytest.raises(InternalException) as exc:
        loader.register("", bar_loader)
    assert str(exc.value) == ERROR_INVALID_MODULE_NAME

    with pytest.raises(InternalException):
        loader.load("")

    with pytest.raises(InternalException):
        loader.load(None)


def test_invalid_loader():
    with pytest.raises(InternalException) as exc:
        loader.register("bar_invalid", None)
    assert str(exc.value) == ERROR_INVALID_LOADER


def test_load_not_existed_module():
    with pytest.raises(InternalException) as exc:
        loader.load("not_existed_module")
    assert str(exc.value) == ERROR_NOT_FOUND_MODULE


def test_loader_is_singleton():
    assert Loader() is loader


def test_loader_concurrent_register_and_nested_load():
    from concurrent.futures import ThreadPoolExecutor

    def _register_and_load(idx: int):
        loader.register("concurrent-mod", lambda v=idx: v)
        return loader.load("concurrent-mod")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_register_and_load, range(16)))
    assert len(set(results)) == 1

    # Loader releases lock before calling loader function, allowing nested register/load.
    def _outer():
        loader.register("inner-nested", lambda: "inner-ok")
        return loader.load("inner-nested")

    assert loader.load("outer-nested", _outer) == "inner-ok"


def test_loader_rejects_whitespace_and_non_callable_and_supports_reset():
    with pytest.raises(InternalException, match=ERROR_INVALID_MODULE_NAME):
        loader.register("   ", foo_loader)

    with pytest.raises(InternalException, match=ERROR_INVALID_LOADER):
        loader.register("not-callable-mod", "not-callable")  # type: ignore[arg-type]

    with pytest.raises(InternalException, match=ERROR_INVALID_LOADER):
        loader.load("not-callable-load", "not-callable")  # type: ignore[arg-type]

    assert loader.load("reset-target", foo_loader) == "foo"
    loader.reset()
    with pytest.raises(InternalException, match=ERROR_NOT_FOUND_MODULE):
        loader.load("reset-target")
