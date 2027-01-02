"""Static file handling for HTTP component."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final, override

from aiohttp.hdrs import CACHE_CONTROL, CONTENT_TYPE
from aiohttp.web import FileResponse, Request, StreamResponse
from aiohttp.web_fileresponse import CONTENT_TYPES, FALLBACK_CONTENT_TYPE
from aiohttp.web_urldispatcher import StaticResource
from lru import LRU

CACHE_TIME: Final = 31 * 86400  # = 1 month
CACHE_HEADER = f"public, max-age={CACHE_TIME}"
CACHE_HEADERS: Mapping[str, str] = {CACHE_CONTROL: CACHE_HEADER}
RESPONSE_CACHE: LRU[tuple[str, Path], tuple[Path, str]] = LRU(512)

_GUESSER = CONTENT_TYPES.guess_file_type


class CachedFileResponse(FileResponse):
    """File response that only allows long-lived caching for successful files."""

    def __init__(
        self,
        path: Path | str,
        *,
        chunk_size: int = 256 * 1024,
        headers: Mapping[str, str] | None = None,
        on_error: Callable[[], None] | None = None,
    ) -> None:
        """Initialize the response with a long-lived cache header."""
        super().__init__(path, chunk_size=chunk_size, headers=headers)
        self.headers[CACHE_CONTROL] = CACHE_HEADER
        self._on_error = on_error

    @override
    def set_status(self, status: int, reason: str | None = None) -> None:
        """Prevent browsers from caching error responses."""
        super().set_status(status, reason)
        if status >= 400:
            self.headers[CACHE_CONTROL] = "no-store"
            if self._on_error is not None:
                self._on_error()


class CachingStaticResource(StaticResource):
    """Static Resource handler that will add cache headers."""

    @override
    async def _handle(self, request: Request) -> StreamResponse:
        """Wrap base handler to cache file path resolution and content type guess."""
        rel_url = request.match_info["filename"]
        key = (rel_url, self._directory)

        if key in RESPONSE_CACHE:
            file_path, content_type = RESPONSE_CACHE[key]
            return CachedFileResponse(
                file_path,
                chunk_size=self._chunk_size,
                headers={CONTENT_TYPE: content_type},
                on_error=lambda: RESPONSE_CACHE.pop(key, None),
            )

        response = await super()._handle(request)
        if not isinstance(response, FileResponse):
            # Must be directory index; ignore caching
            return response

        file_path = response._path  # noqa: SLF001
        cached_response = CachedFileResponse(
            file_path,
            chunk_size=self._chunk_size,
            headers=dict(response.headers),
            on_error=lambda: RESPONSE_CACHE.pop(key, None),
        )
        cached_response.content_type = (
            _GUESSER(file_path)[0] or FALLBACK_CONTENT_TYPE
        )
        # Cache actual header after setter construction.
        content_type = cached_response.headers[CONTENT_TYPE]
        RESPONSE_CACHE[key] = (file_path, content_type)
        return cached_response
