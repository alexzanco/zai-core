"""Environment lookup with the deprecated pre-0.8 ``ZANCO_*`` names.

zai-core 0.8.0 renamed every ``ZANCO_*`` variable to ``ZAI_CORE_*``. Readers go
through :func:`getenv`, which prefers the new name and falls back to the old
one. The fallback is deprecated and is removed at 1.0.
"""

from __future__ import annotations

import os

_PREFIX = "ZAI_CORE_"
_LEGACY_PREFIX = "ZANCO_"


def legacy_name(name: str) -> str:
    """The deprecated ``ZANCO_*`` spelling of a ``ZAI_CORE_*`` variable."""
    if not name.startswith(_PREFIX):
        raise ValueError(f"not a zai-core variable: {name!r}")
    return _LEGACY_PREFIX + name[len(_PREFIX) :]


def getenv(name: str, default: str | None = None) -> str | None:
    """``os.environ.get(name)``, then the deprecated ``ZANCO_*`` spelling.

    An empty new-style value counts as unset, like the readers this replaced.
    """
    legacy_key = legacy_name(name)
    value = os.environ.get(name)
    if value:
        return value
    legacy = os.environ.get(legacy_key)
    if legacy:
        return legacy
    return value if value is not None else default
