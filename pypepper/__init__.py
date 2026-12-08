"""PyPepper microservice toolkit."""

from importlib.metadata import PackageNotFoundError as _PackageNotFoundError
from importlib.metadata import version as _pkg_version

_FALLBACK_VERSION = "0.8.0"

try:
    __version__: str = _pkg_version("pypepper")
except _PackageNotFoundError:  # pragma: no cover - source checkout without dist-info
    __version__ = _FALLBACK_VERSION

__all__ = ["__version__"]
