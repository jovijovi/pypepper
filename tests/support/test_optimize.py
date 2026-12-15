"""Tests for -O assertion safety."""

from __future__ import annotations

import pytest
from tests.support.optimize import assert_valueerror_under_optimize


def test_assert_valueerror_under_optimize_detects_mismatched_message():
    assert_valueerror_under_optimize("raise ValueError('bad field db')", "db")

    with pytest.raises(AssertionError):
        assert_valueerror_under_optimize("raise ValueError('wrong message')", "COMPLETELY_UNMATCHED_NEEDLE")

    with pytest.raises(AssertionError):
        assert_valueerror_under_optimize("pass", "db")
