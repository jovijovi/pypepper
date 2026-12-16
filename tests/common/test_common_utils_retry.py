import pytest

from pypepper.common.utils import retry
from pypepper.exceptions import InternalException


def transistor(in_voltage: int) -> int:
    voltage = 1
    delta = in_voltage - voltage
    if delta > 0:
        raise Exception("too high")
    elif delta < 0:
        raise Exception("too low")
    return in_voltage


def hello_world() -> str:
    return "Hello, world!"


def answer(arg: int = 42) -> int:
    return arg


def test_retry_simple():
    assert retry.run(func=hello_world, retry_times=1, retry_interval=0) == "Hello, world!"


def test_retry_with_default_params():
    result = retry.run(func=answer, retry_times=3, retry_interval=0, verbose_log=False)
    assert isinstance(result, int)
    assert result == 42


def test_retry_lambda():
    def say(words: str) -> str:
        return words

    assert retry.run(func=lambda: say("hi"), retry_times=1, retry_interval=0) == "hi"
    assert retry.run(func=lambda: answer(0), retry_times=1, retry_interval=0) == 0


def test_transistor():
    with pytest.raises(InternalException):
        retry.run(func=lambda: transistor(0), retry_times=2, retry_interval=0, verbose_log=False)

    with pytest.raises(InternalException):
        retry.run(
            func=lambda: transistor(2),
            retry_times=2,
            retry_interval=0,
            verbose_log=False,
        )

    assert retry.run(func=lambda: transistor(1), retry_times=1, retry_interval=0) == 1


def test_invalid_func():
    with pytest.raises(InternalException, match="invalid function"):
        retry.run(None)


def test_invalid_params():
    with pytest.raises(InternalException, match="invalid retry times"):
        retry.run(func=hello_world, retry_times=0)

    with pytest.raises(InternalException, match="invalid retry interval"):
        retry.run(func=hello_world, retry_interval=-1)


def test_retry_accepts_partial_and_mypy_rejects_non_zero_arg(tmp_path):
    from functools import partial

    from mypy import api

    def combine(prefix: str, count: int = 1, *, suffix: str = "!") -> str:
        return f"{prefix}:{count}{suffix}"

    assert retry.run(partial(combine, "ok", count=2, suffix="."), retry_times=1, retry_interval=0) == "ok:2."
    assert retry.run(hello_world, retry_times=1, retry_interval=0.0) == "Hello, world!"

    with pytest.raises(InternalException, match="invalid retry times"):
        retry.run(hello_world, retry_times=True)  # type: ignore[arg-type]

    with pytest.raises(InternalException, match="invalid retry interval"):
        retry.run(hello_world, retry_interval=True)  # type: ignore[arg-type]

    for bad_interval in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(InternalException, match="invalid retry interval"):
            retry.run(hello_world, retry_interval=bad_interval)

    mypy_cfg = tmp_path / "mypy.ini"
    mypy_cfg.write_text("[mypy]\n", encoding="utf-8")
    out, err, rc = api.run(
        [
            "--config-file",
            str(mypy_cfg),
            "--show-error-codes",
            "-c",
            (
                "from functools import partial\n"
                "from pypepper.common.utils import retry\n"
                "def needs_two(a: int, b: str) -> str:\n"
                "    return f'{a}:{b}'\n"
                "_ok = retry.run(partial(needs_two, 1, 'x'), retry_times=1, retry_interval=0)\n"
                "_bad = retry.run(needs_two, retry_times=1, retry_interval=0)\n"
            ),
        ]
    )
    assert rc == 1, err
    assert "arg-type" in out


def test_retry_verbose_logging_and_random_interval(monkeypatch):
    from pypepper.common.log import log

    logged: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(log, "error", lambda msg, *a: logged.append((str(msg), a)))

    attempts = {"n": 0}

    def _flaky() -> str:
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise RuntimeError("boom")
        return "recovered"

    assert retry.run(_flaky, retry_times=2, retry_interval=0, verbose_log=True) == "recovered"
    assert len(logged) == 1
    assert "Try times=" in logged[0][0]

    val = retry.random_retry_interval(min_interval=1, max_interval=3)
    assert 1 <= val <= 3
