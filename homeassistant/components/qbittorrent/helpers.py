"""Helper functions for qBittorrent."""

from collections.abc import Mapping
from datetime import UTC, datetime
import re
from typing import Any, cast

from qbittorrentapi import (
    APIConnectionError,
    Client,
    Forbidden403Error,
    TorrentDictionary,
    TorrentInfoList,
)
from yarl import URL

from homeassistant.const import (
    CONF_API_KEY,
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)


def setup_client(data: Mapping[str, Any]) -> Client:
    """Create a qBittorrent client and check that its credentials work."""
    if CONF_API_KEY in data:
        client = Client(
            data[CONF_URL],
            api_key=data[CONF_API_KEY],
            VERIFY_WEBUI_CERTIFICATE=data[CONF_VERIFY_SSL],
        )
        # With an API key, auth_log_in() also raises LoginFailed for connection errors
        if not re.match(r"v\d", client.app_version()):
            raise APIConnectionError("The server is not qBittorrent")
        return client

    client = Client(
        data[CONF_URL],
        username=data[CONF_USERNAME],
        password=data[CONF_PASSWORD],
        VERIFY_WEBUI_CERTIFICATE=data[CONF_VERIFY_SSL],
    )
    client.auth_log_in()
    return client


def is_login_rejected(data: Mapping[str, Any], err: Exception) -> bool:
    """Return if the error means that the stored credentials no longer work."""
    # A rejected API key gives a 403, but with a password a 403 means a banned IP address
    return CONF_API_KEY in data or not isinstance(err, Forbidden403Error)


def get_host_and_port(url: str) -> str:
    """Return the host and port of a URL, which may have no scheme."""
    parsed = URL(url if "://" in url else f"http://{url}")
    return f"{parsed.host_subcomponent}:{parsed.port}"


def seconds_to_hhmmss(seconds) -> str:
    """Convert seconds to HH:MM:SS format."""
    if seconds == 8640000:
        return "None"

    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{int(hours):02}:{int(minutes):02}:{int(seconds):02}"


def format_unix_timestamp(timestamp) -> str:
    """Format a UNIX timestamp to a human-readable date."""
    dt_object = datetime.fromtimestamp(timestamp, tz=UTC)
    return dt_object.isoformat()


def format_progress(torrent: TorrentDictionary) -> str:
    """Format the progress of a torrent."""
    progress = cast(float, torrent["progress"]) * 100
    return f"{progress:.2f}"


def format_torrents(
    torrents: TorrentInfoList,
) -> dict[str, dict[str, Any]]:
    """Format a list of torrents."""
    value = {}
    for torrent in torrents:
        value[str(torrent["name"])] = format_torrent(torrent)

    return value


def format_torrent(torrent: TorrentDictionary) -> dict[str, Any]:
    """Format a single torrent."""
    value = {}
    value["id"] = torrent["hash"]
    value["added_date"] = format_unix_timestamp(torrent["added_on"])
    value["percent_done"] = format_progress(torrent)
    value["status"] = torrent["state"]
    value["eta"] = seconds_to_hhmmss(torrent["eta"])
    ratio = cast(float, torrent["ratio"])
    value["ratio"] = f"{ratio:.2f}"

    return value
