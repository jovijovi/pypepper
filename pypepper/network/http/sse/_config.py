"""Shared SSE YAML configuration readers and positive/non-negative validators."""

from __future__ import annotations

import math
from typing import Final, TypeVar, cast

from pypepper.common.config import config
from pypepper.common.log import log

T = TypeVar("T")

UNKNOWN_CLIENT_IP: Final[str] = "__unknown__"


def sse_config_value(name: str, default: T) -> T:
    """Read an optional attribute from ``yml.sse`` with fallback ``default``."""
    try:
        yml = config.get_yml_config()
        if yml is None:
            return default
        sse = yml.sse
        value = getattr(sse, name, None)
        return default if value is None else cast(T, value)
    except Exception:
        return default


def sse_config_int(name: str, default: int, *, min_value: int) -> int:
    """Parse an integer ``yml.sse.<name>`` setting >= ``min_value``, warning on invalid inputs."""
    raw = sse_config_value(name, default)
    if isinstance(raw, bool):
        log.warn(f"Invalid sse.{name}={raw!r}; falling back to default {default}")
        return default
    try:
        parsed = int(raw)
    except (TypeError, ValueError, OverflowError):
        log.warn(f"Invalid sse.{name}={raw!r}; falling back to default {default}")
        return default
    if parsed < min_value:
        log.warn(f"Out-of-range sse.{name}={parsed} (< {min_value}); falling back to default {default}")
        return default
    return parsed


def sse_config_positive_float(name: str, default: float) -> float:
    """Parse a strictly positive finite float ``yml.sse.<name>``, warning on invalid inputs."""
    raw = sse_config_value(name, default)
    if isinstance(raw, bool):
        log.warn(f"Invalid sse.{name}={raw!r}; falling back to default {default}")
        return default
    try:
        parsed = float(raw)
    except (TypeError, ValueError, OverflowError):
        log.warn(f"Invalid sse.{name}={raw!r}; falling back to default {default}")
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        log.warn(f"Non-positive/non-finite sse.{name}={raw!r}; falling back to default {default}")
        return default
    return parsed
