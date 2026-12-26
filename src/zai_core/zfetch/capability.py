"""Declared zcap capability for standalone source fetching.

Experimental: may change in a minor release.
"""

from __future__ import annotations

import os
from dataclasses import asdict
from pathlib import Path

from pydantic import BaseModel, Field

from zai_core._extras import require_extra
from zai_core.errors import FetchQualityError, IoError, ValidationError

# Each import fails with the name of the extra that is missing.
from zai_core.fetch import HeadedFetch, fetch_url

require_extra("cli", ("zcap",))

from zcap import Capability, OperationOutcome  # noqa: E402
from zcap.errors import ConfigError, VendorError, ZcapError  # noqa: E402
from zcap.runtime import CapabilityConfiguration  # noqa: E402

from zai_core.site import discover_site, inspect_site  # noqa: E402
from zai_core.zfetch.config import ZfetchConfig  # noqa: E402
from zai_core.zfetch.store import (  # noqa: E402
    get_by_url,
    get_source,
    list_sources,
    store_result,
)

zfetch = Capability(
    "zfetch",
    config=ZfetchConfig,
    description="Fetch and inspect bounded source inventories.",
    exit_codes={"fetch_quality": 11},
)


class FetchArgs(BaseModel):
    url: str
    data_dir: Path | None = None
    refresh: bool = Field(
        default=False,
        description=(
            "Fetch again although the URL is stored. A stored result with an "
            "error_kind is fetched again without it."
        ),
    )
    headed: bool = Field(
        default=False,
        description=(
            "If a bot wall refuses the render, retry this URL's host in headed "
            "Chrome (Xvfb, persistent profile). Off by default."
        ),
    )
    human_captcha_seconds: int = Field(
        default=0,
        description=(
            "With --headed and a DISPLAY: show an unsolved captcha on screen and "
            "wait this many seconds for the operator to solve it."
        ),
    )


def _headed_policy(args: FetchArgs) -> HeadedFetch | None:
    if not args.headed:
        if args.human_captcha_seconds:
            raise ConfigError("--human-captcha-seconds needs --headed.")
        return None
    try:
        return HeadedFetch.for_url(
            args.url, human_captcha_seconds=args.human_captcha_seconds
        )
    except ValidationError as error:
        raise ConfigError(error.message) from error


class SourceArgs(BaseModel):
    id: int
    data_dir: Path | None = None


class ListArgs(BaseModel):
    limit: int = 50
    data_dir: Path | None = None


class SiteInspectArgs(BaseModel):
    url: str
    data_dir: Path | None = None


class SiteDiscoverArgs(BaseModel):
    url: str
    limit: int = 500
    bfs: bool = False
    path_prefix: str | None = None
    keywords: str | None = None
    data_dir: Path | None = None


def _data_dir(
    requested: Path | None, binding: CapabilityConfiguration[ZfetchConfig]
) -> Path:
    value = requested or binding.value.data_dir or os.environ.get("ZFETCH_DATA_DIR")
    if value is None:
        raise ConfigError(
            "A workspace is required. Pass --data-dir or set ZFETCH_DATA_DIR."
        )
    return Path(value).expanduser().resolve()


def _translate_store_error(error: Exception) -> ZcapError:
    if isinstance(error, IoError):
        return VendorError(error.message)
    if isinstance(error, ValidationError) and error.code == "source-not-found":
        return ZcapError(
            error.message,
            code="not_found",
            valid_values=error.valid_values,
            suggestion=error.suggestion,
            help_command=error.help_command,
        )
    if isinstance(error, ValidationError):
        return ConfigError(
            error.message,
            valid_values=error.valid_values,
            suggestion=error.suggestion,
            help_command=error.help_command,
        )
    raise error


@zfetch.mutation(
    path=("fetch",),
    examples=(
        "zfetch fetch --url https://example.com --data-dir /tmp/zfetch "
        "--dry-run --json",
    ),
    noncanonical_reason="fetch is the zfetch core concept.",
)
def fetch(
    args: FetchArgs, binding: CapabilityConfiguration[ZfetchConfig]
) -> dict[str, object] | OperationOutcome:
    """Fetch and store one URL in the standalone workspace."""
    data_dir = _data_dir(args.data_dir, binding)
    headed = _headed_policy(args)
    try:
        existing = get_by_url(data_dir, args.url)
        if existing is not None and not (args.refresh or existing["error_kind"]):
            return existing
        return store_result(data_dir, args.url, fetch_url(args.url, headed=headed))
    except FetchQualityError as error:
        return OperationOutcome(error.payload, status="fetch_quality")
    except (IoError, ValidationError) as error:
        raise _translate_store_error(error) from error


@zfetch.read(path=("get",))
def get(
    args: SourceArgs, binding: CapabilityConfiguration[ZfetchConfig]
) -> dict[str, object]:
    """Get one stored source by identifier."""
    try:
        return get_source(_data_dir(args.data_dir, binding), args.id)
    except (IoError, ValidationError) as error:
        raise _translate_store_error(error) from error


@zfetch.read(path=("list",), paginated=True)
def list(
    args: ListArgs, binding: CapabilityConfiguration[ZfetchConfig]
) -> dict[str, object]:
    """List stored source summaries."""
    try:
        return list_sources(_data_dir(args.data_dir, binding), limit=args.limit)
    except (IoError, ValidationError) as error:
        raise _translate_store_error(error) from error


@zfetch.read(noncanonical_reason="inspect reports site discovery signals.")
def site_inspect(args: SiteInspectArgs) -> dict[str, object]:
    """Inspect a site's discovery signals without enumeration."""
    return asdict(inspect_site(args.url))


@zfetch.read(
    paginated=True,
    noncanonical_reason="discover enumerates a bounded site inventory.",
)
def site_discover(args: SiteDiscoverArgs) -> dict[str, object]:
    """Enumerate a site's URL inventory from sitemaps and feeds."""
    keywords = tuple(
        item.strip() for item in (args.keywords or "").split(",") if item.strip()
    )
    payload = asdict(
        discover_site(
            args.url,
            limit=args.limit,
            bfs=args.bfs,
            path_prefix=args.path_prefix,
            keywords=keywords,
        )
    )
    if payload["truncated"]:
        payload["hint"] = (
            "Narrow the inventory with --path-prefix or comma-separated --keywords."
        )
    return payload


main = zfetch.run


if __name__ == "__main__":
    main()
