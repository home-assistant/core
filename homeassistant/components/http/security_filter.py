"""Middleware to add some basic security filtering to requests."""

from collections.abc import Awaitable, Callable
from functools import lru_cache
import logging
import re
from typing import Final
from urllib.parse import unquote

from aiohttp.web import Application, HTTPBadRequest, Request, StreamResponse, middleware

from homeassistant.core import callback

_LOGGER = logging.getLogger(__name__)

# fmt: off
# `.*` between literals would make the engine rescan once per start position.
# The atomic scans and line anchors keep this linear in the request line length.
FILTERS: Final = re.compile(
    r"(?:"

    # Common exploits
    r"proc/self/environ"
    r"|(?m:^(?>[^\n]*?(?:<|%3C))(?>[^\n]*?script)(?>[^\n]*?(?:>|%3E)))"

    # File Injections
    # Match 2+ dot traversal path segments followed by "/" without blocking
    # directory names ending in dots (query strings still check "../" strictly).
    r"|(?:\A|(?<=[/\\]))(?>\.{2,})/"  # ../../anywhere
    r"|[a-zA-Z0-9_]=/([a-z0-9_.]//?)+"  # .html?v=/.//test

    # SQL Injections
    r"|(?m:^(?>[^\n]*?union)(?>[^\n]*?select)(?>[^\n]*?\())"
    r"|(?m:^(?>[^\n]*?union)(?>[^\n]*?all)(?>[^\n]*?select))"
    r"|(?m:^(?>[^\n]*?concat)(?>[^\n]*?\())"

    r")",
    flags=re.IGNORECASE,
)
# fmt: on

# Unsafe bytes to be removed per WHATWG spec
UNSAFE_URL_BYTES = ["\t", "\r", "\n"]


@callback
def setup_security_filter(app: Application) -> None:
    """Create security filter middleware for the app."""

    @lru_cache
    def _recursive_unquote(value: str) -> str:
        """Handle values that are encoded multiple times."""
        if (unquoted := unquote(value)) != value:
            unquoted = _recursive_unquote(unquoted)
        return unquoted

    @middleware
    async def security_filter_middleware(
        request: Request, handler: Callable[[Request], Awaitable[StreamResponse]]
    ) -> StreamResponse:
        """Process request and block commonly known exploit attempts."""
        query_string = request.query_string
        # Most requests (WebSocket/API traffic) have no query string; avoid the
        # concat and only scan the path in that case.
        if query_string:
            path_with_query_string = f"{request.path}?{query_string}"
        else:
            path_with_query_string = request.path

        for unsafe_byte in UNSAFE_URL_BYTES:
            if unsafe_byte in path_with_query_string:
                if unsafe_byte in query_string:
                    _LOGGER.warning(
                        "Filtered a request with unsafe byte query string from %s: %s",
                        request.remote or "unknown",
                        request.raw_path,
                    )
                    raise HTTPBadRequest
                _LOGGER.warning(
                    "Filtered a request with an unsafe byte in path from %s: %s",
                    request.remote or "unknown",
                    request.raw_path,
                )
                raise HTTPBadRequest

        unquoted_query = ""
        if query_string:
            unquoted_query = _recursive_unquote(query_string)
            if "../" in unquoted_query:
                _LOGGER.warning(
                    "Filtered a request with a potential harmful query string from %s: %s",
                    request.remote or "unknown",
                    request.raw_path,
                )
                raise HTTPBadRequest

        if FILTERS.search(_recursive_unquote(path_with_query_string)):
            # Check the full path with query string first, if its
            # a hit, than check just the query string to give a more
            # specific warning.
            if unquoted_query and FILTERS.search(unquoted_query):
                _LOGGER.warning(
                    "Filtered a request with a potential harmful query string from %s: %s",
                    request.remote or "unknown",
                    request.raw_path,
                )
                raise HTTPBadRequest

            _LOGGER.warning(
                "Filtered a potential harmful request from %s: %s",
                request.remote or "unknown",
                request.raw_path,
            )
            raise HTTPBadRequest

        return await handler(request)

    app.middlewares.append(security_filter_middleware)
