"""Define services for the Transmission integration."""

from enum import StrEnum
from functools import partial
import logging
from typing import Any

import probatio
from transmission_rpc import Torrent

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, selector, service

from .const import DOMAIN, FILTER_MODES
from .coordinator import TransmissionConfigEntry, TransmissionDataUpdateCoordinator
from .helpers import filter_torrents, format_torrents

_LOGGER = logging.getLogger(__name__)
DEFAULT_DELETE_DATA = False
TORRENTS = "torrents"


class TransmissionService(StrEnum):
    """Service names for Transmission."""

    ADD_TORRENT = "add_torrent"
    GET_TORRENTS = "get_torrents"
    REMOVE_TORRENT = "remove_torrent"
    START_TORRENT = "start_torrent"
    STOP_TORRENT = "stop_torrent"


class TransmissionServiceArgument(StrEnum):
    """Service argument names for Transmission."""

    ID = "id"
    ENTRY_ID = "entry_id"
    DELETE_DATA = "delete_data"
    DOWNLOAD_PATH = "download_path"
    LABELS = "labels"
    TORRENT = "torrent"
    TORRENT_FILTER = "torrent_filter"


class TorrentFilter(StrEnum):
    """TorrentFilter model."""

    ALL = "all"
    STARTED = "started"
    COMPLETED = "completed"
    PAUSED = "paused"
    ACTIVE = "active"


SERVICE_BASE_SCHEMA = probatio.Schema(
    {
        probatio.Required(
            TransmissionServiceArgument.ENTRY_ID
        ): selector.ConfigEntrySelector({"integration": DOMAIN}),
    }
)

SERVICE_ADD_TORRENT_SCHEMA = probatio.All(
    SERVICE_BASE_SCHEMA.extend(
        {
            probatio.Required(TransmissionServiceArgument.TORRENT): cv.string,
            probatio.Optional(TransmissionServiceArgument.DOWNLOAD_PATH): cv.string,
            probatio.Optional(TransmissionServiceArgument.LABELS): cv.string,
        }
    ),
)

SERVICE_GET_TORRENTS_SCHEMA = probatio.All(
    SERVICE_BASE_SCHEMA.extend(
        {
            probatio.Required(TransmissionServiceArgument.TORRENT_FILTER): probatio.In(
                [x.lower() for x in TorrentFilter]
            ),
        }
    ),
)

SERVICE_REMOVE_TORRENT_SCHEMA = probatio.All(
    SERVICE_BASE_SCHEMA.extend(
        {
            probatio.Required(TransmissionServiceArgument.ID): cv.positive_int,
            probatio.Optional(
                TransmissionServiceArgument.DELETE_DATA, default=DEFAULT_DELETE_DATA
            ): cv.boolean,
        }
    )
)

SERVICE_START_TORRENT_SCHEMA = probatio.All(
    SERVICE_BASE_SCHEMA.extend(
        {probatio.Required(TransmissionServiceArgument.ID): cv.positive_int}
    ),
)

SERVICE_STOP_TORRENT_SCHEMA = probatio.All(
    SERVICE_BASE_SCHEMA.extend(
        {
            probatio.Required(TransmissionServiceArgument.ID): cv.positive_int,
        }
    )
)


def _get_coordinator_from_service_data(
    call: ServiceCall,
) -> TransmissionDataUpdateCoordinator:
    """Return coordinator for entry id."""
    entry: TransmissionConfigEntry = service.async_get_config_entry(
        call.hass, DOMAIN, call.data[TransmissionServiceArgument.ENTRY_ID]
    )
    return entry.runtime_data


async def _async_add_torrent(call: ServiceCall) -> None:
    """Add new torrent to download."""
    coordinator = _get_coordinator_from_service_data(call)
    torrent: str = call.data[TransmissionServiceArgument.TORRENT]
    download_path: str | None = call.data.get(TransmissionServiceArgument.DOWNLOAD_PATH)
    labels: list[str] | None = (
        call.data[TransmissionServiceArgument.LABELS].split(",")
        if TransmissionServiceArgument.LABELS in call.data
        else None
    )

    if not (
        torrent.startswith(("http", "ftp:", "magnet:"))
        or await call.hass.async_add_executor_job(
            call.hass.config.is_allowed_path, torrent
        )
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="could_not_add_torrent",
        )

    await call.hass.async_add_executor_job(
        partial(
            coordinator.api.add_torrent,
            torrent,
            labels=labels,
            download_dir=download_path,
        )
    )
    await coordinator.async_request_refresh()


async def _async_get_torrents(call: ServiceCall) -> dict[str, Any] | None:
    """Get torrents."""
    coordinator = _get_coordinator_from_service_data(call)
    torrent_filter: str = call.data[TransmissionServiceArgument.TORRENT_FILTER]

    def get_filtered_torrents() -> list[Torrent]:
        """Filter torrents based on the filter provided."""
        all_torrents = coordinator.api.get_torrents()
        return filter_torrents(all_torrents, FILTER_MODES[torrent_filter])

    torrents = await call.hass.async_add_executor_job(get_filtered_torrents)

    info = format_torrents(torrents)
    return {
        TORRENTS: info,
    }


async def _async_start_torrent(call: ServiceCall) -> None:
    """Start torrent."""
    coordinator = _get_coordinator_from_service_data(call)
    torrent_id = call.data[TransmissionServiceArgument.ID]
    await call.hass.async_add_executor_job(coordinator.api.start_torrent, torrent_id)
    await coordinator.async_request_refresh()


async def _async_stop_torrent(call: ServiceCall) -> None:
    """Stop torrent."""
    coordinator = _get_coordinator_from_service_data(call)
    torrent_id = call.data[TransmissionServiceArgument.ID]
    await call.hass.async_add_executor_job(coordinator.api.stop_torrent, torrent_id)
    await coordinator.async_request_refresh()


async def _async_remove_torrent(call: ServiceCall) -> None:
    """Remove torrent."""
    coordinator = _get_coordinator_from_service_data(call)
    torrent_id = call.data[TransmissionServiceArgument.ID]
    delete_data = call.data[TransmissionServiceArgument.DELETE_DATA]
    await call.hass.async_add_executor_job(
        partial(coordinator.api.remove_torrent, torrent_id, delete_data=delete_data)
    )
    await coordinator.async_request_refresh()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register services for the Transmission integration."""

    hass.services.async_register(
        DOMAIN,
        TransmissionService.ADD_TORRENT,
        _async_add_torrent,
        schema=SERVICE_ADD_TORRENT_SCHEMA,
    )

    hass.services.async_register(
        DOMAIN,
        TransmissionService.GET_TORRENTS,
        _async_get_torrents,
        schema=SERVICE_GET_TORRENTS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    hass.services.async_register(
        DOMAIN,
        TransmissionService.REMOVE_TORRENT,
        _async_remove_torrent,
        schema=SERVICE_REMOVE_TORRENT_SCHEMA,
    )

    hass.services.async_register(
        DOMAIN,
        TransmissionService.START_TORRENT,
        _async_start_torrent,
        schema=SERVICE_START_TORRENT_SCHEMA,
    )

    hass.services.async_register(
        DOMAIN,
        TransmissionService.STOP_TORRENT,
        _async_stop_torrent,
        schema=SERVICE_STOP_TORRENT_SCHEMA,
    )
