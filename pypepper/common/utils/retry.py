import math
from collections.abc import Callable
from typing import TypeVar

from pypepper.common.log import log
from pypepper.common.utils import time
from pypepper.common.utils.random import random
from pypepper.exceptions import InternalException

DEFAULT_RETRY_TIMES: int = 3
DEFAULT_RETRY_INTERVAL: int = 3
DEFAULT_RETRY_MIN_INTERVAL: int = DEFAULT_RETRY_INTERVAL
DEFAULT_RETRY_MAX_INTERVAL: int = DEFAULT_RETRY_MIN_INTERVAL * 3

T = TypeVar("T")


def run(
    func: Callable[[], T],
    retry_times: int = DEFAULT_RETRY_TIMES,
    retry_interval: float = DEFAULT_RETRY_INTERVAL,
    verbose_log: bool = True,
) -> T:
    """
    Retry running ``func()`` up to ``retry_times`` with ``retry_interval`` seconds delay.
    :param func: zero-argument callable to run (wrap arguments with ``lambda`` or ``functools.partial``)
    :param retry_times: retry times, must be greater than 0
    :param retry_interval: retry interval in seconds, must be greater than or equal to 0
    :param verbose_log: log intermediate failures
    :return: function result
    """
    if not callable(func):
        raise InternalException("invalid function")

    if isinstance(retry_times, bool) or not isinstance(retry_times, int) or retry_times <= 0:
        raise InternalException("invalid retry times")

    if (
        isinstance(retry_interval, bool)
        or not isinstance(retry_interval, (int, float))
        or not math.isfinite(retry_interval)
        or retry_interval < 0
    ):
        raise InternalException("invalid retry interval")

    last_error: Exception | None = None
    for i in range(retry_times):
        try:
            return func()
        except Exception as e:
            last_error = e
            if verbose_log:
                log.error("Try times={}, error={}", i + 1, e)

            if i + 1 == retry_times:
                raise InternalException(e) from e

            time.sleep(second=retry_interval)

    raise InternalException(last_error) from last_error


def random_retry_interval(
    min_interval: int = DEFAULT_RETRY_MIN_INTERVAL,
    max_interval: int = DEFAULT_RETRY_MAX_INTERVAL,
) -> int:
    return random.rand_uint_between(min_interval, max_interval)
