"""Run a snippet under ``python -O`` and require a ``ValueError``."""

from __future__ import annotations

import subprocess
import sys


def assert_valueerror_under_optimize(code: str, match: str) -> None:
    """``code`` must raise ``ValueError`` containing ``match`` even with ``-O``."""
    # Do NOT use `assert` inside the -O subprocess; -O strips assert statements completely.
    snippet = (
        f"expected = {match!r}\n"
        "try:\n"
        f"    {code}\n"
        "except ValueError as e:\n"
        "    if expected not in str(e):\n"
        '        raise SystemExit(f"expected {expected!r} in {str(e)!r}")\n'
        "    raise SystemExit(0)\n"
        "raise SystemExit('expected ValueError')\n"
    )
    result = subprocess.run(
        [sys.executable, "-O", "-c", snippet],
        capture_output=True,
        text=True,
        cwd=".",
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
