"""Fail loud, with the fix, when an optional extra is not installed."""

from __future__ import annotations

from importlib.util import find_spec


def require_extra(extra: str, modules: tuple[str, ...]) -> None:
    """Raise `ImportError` naming `zai-core-python[<extra>]` if a module is missing.

    Checks with `find_spec`, so it imports none of the heavy packages.
    """
    missing = [name for name in modules if find_spec(name) is None]
    if missing:
        raise ImportError(
            f"zai_core needs the optional {extra!r} extra, which is not installed "
            f"(missing: {', '.join(missing)}). "
            f"Install it with: pip install 'zai-core-python[{extra}]'"
        )
