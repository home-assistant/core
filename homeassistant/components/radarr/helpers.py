"""Helper functions for Radarr."""

from collections.abc import Mapping
from typing import Any

from aiopyarr import RadarrMovie, RadarrQueue
from aiopyarr.models.host_configuration import PyArrHostConfiguration
from yarl import URL

from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_VERIFY_SSL


def create_host_configuration(data: Mapping[str, Any]) -> PyArrHostConfiguration:
    """Create the aiopyarr host configuration from config entry data.

    aiopyarr corrupts URLs with a hyphenated or IPv6 host, so pass the URL in
    parts. URLs without a port or with another scheme are left to aiopyarr.
    """
    url = URL(data[CONF_URL])
    api_token = data.get(CONF_API_KEY, "")
    verify_ssl = data[CONF_VERIFY_SSL]
    if url.scheme not in ("http", "https") or url.explicit_port is None:
        return PyArrHostConfiguration(
            api_token=api_token, verify_ssl=verify_ssl, url=data[CONF_URL]
        )
    return PyArrHostConfiguration(
        api_token=api_token,
        verify_ssl=verify_ssl,
        # Keeps any credentials and the brackets of an IPv6 address
        hostname=url.with_port(None).raw_authority,
        port=url.explicit_port,
        ssl=url.scheme == "https",
        base_api_path=url.raw_path.rstrip("/"),
    )


def format_queue_item(item: Any, base_url: str | None = None) -> dict[str, Any]:
    """Format a single queue item."""

    remaining = 1 if item.size == 0 else item.sizeleft / item.size
    remaining_pct = 100 * (1 - remaining)

    movie = item.movie

    result: dict[str, Any] = {
        "id": item.id,
        "movie_id": item.movieId,
        "title": movie["title"],
        "download_title": item.title,
        "progress": f"{remaining_pct:.2f}%",
        "size": item.size,
        "size_left": item.sizeleft,
        "status": item.status,
        "tracked_download_status": getattr(item, "trackedDownloadStatus", None),
        "tracked_download_state": getattr(item, "trackedDownloadState", None),
        "download_client": getattr(item, "downloadClient", None),
        "download_id": getattr(item, "downloadId", None),
        "indexer": getattr(item, "indexer", None),
        "protocol": str(getattr(item, "protocol", None)),
        "estimated_completion_time": str(
            getattr(item, "estimatedCompletionTime", None)
        ),
        "time_left": str(getattr(item, "timeleft", None)),
    }

    if quality := getattr(item, "quality", None):
        result["quality"] = quality.quality.name

    if languages := getattr(item, "languages", None):
        result["languages"] = [lang.name for lang in languages]

    if custom_format_score := getattr(item, "customFormatScore", None):
        result["custom_format_score"] = custom_format_score

    # Add movie images if available
    # Note: item.movie is a dict (not object), so images are also dicts
    if images := movie.get("images"):
        result["images"] = {}
        for image in images:
            cover_type = image.get("coverType")
            # Prefer remoteUrl (public TMDB URL) over local path
            if remote_url := image.get("remoteUrl"):
                result["images"][cover_type] = remote_url
            elif base_url and (url := image.get("url")):
                result["images"][cover_type] = f"{base_url.rstrip('/')}{url}"

    return result


def format_queue(
    queue: RadarrQueue, base_url: str | None = None
) -> dict[str, dict[str, Any]]:
    """Format queue for service response."""
    movies = {}

    for item in queue.records:
        movies[item.title] = format_queue_item(item, base_url)

    return movies


def format_movie_item(
    movie: RadarrMovie, base_url: str | None = None
) -> dict[str, Any]:
    """Format a single movie item."""
    result: dict[str, Any] = {
        "id": movie.id,
        "title": movie.title,
        "year": movie.year,
        "tmdb_id": movie.tmdbId,
        "imdb_id": getattr(movie, "imdbId", None),
        "status": movie.status,
        "monitored": movie.monitored,
        "has_file": movie.hasFile,
        "size_on_disk": getattr(movie, "sizeOnDisk", None),
    }

    # Add path if available
    if path := getattr(movie, "path", None):
        result["path"] = path

    # Add movie statistics if available
    if statistics := getattr(movie, "statistics", None):
        result["movie_file_count"] = getattr(statistics, "movieFileCount", None)
        result["size_on_disk"] = getattr(statistics, "sizeOnDisk", None)

    # Add movie images if available
    if images := getattr(movie, "images", None):
        images_dict: dict[str, str] = {}
        for image in images:
            cover_type = image.coverType
            # Prefer remoteUrl (public TMDB URL) over local path
            if remote_url := getattr(image, "remoteUrl", None):
                images_dict[cover_type] = remote_url
            elif base_url and (url := getattr(image, "url", None)):
                images_dict[cover_type] = f"{base_url.rstrip('/')}{url}"
        result["images"] = images_dict

    return result


def format_movies(
    movies: list[RadarrMovie], base_url: str | None = None
) -> dict[str, dict[str, Any]]:
    """Format movies list for service response."""
    formatted_movies = {}

    for movie in movies:
        formatted_movies[movie.title] = format_movie_item(movie, base_url)

    return formatted_movies
