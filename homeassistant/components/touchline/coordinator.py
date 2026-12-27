"""Data update coordinator for the Roth Touchline integration."""

from dataclasses import dataclass, field
from datetime import timedelta
import logging
from typing import override

from pytouchline_extended import (
    ControllerStatus,
    RoomStatus,
    TouchlineConnectionError,
    TouchlineController,
    TouchlineError,
    TouchlineErrorCode,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(minutes=1)

type TouchlineConfigEntry = ConfigEntry[TouchlineCoordinator]


@dataclass(frozen=True)
class TouchlineData:
    """The state of the controller and its thermostats, keyed by unique ID."""

    rooms: dict[str, RoomStatus]
    error_code: TouchlineErrorCode | int | None
    # Left out of the comparison, as its clock changes on every poll.
    controller: ControllerStatus = field(compare=False)


class TouchlineCoordinator(DataUpdateCoordinator[TouchlineData]):
    """Poll a Touchline controller and all its thermostats."""

    config_entry: TouchlineConfigEntry

    def __init__(self, hass: HomeAssistant, entry: TouchlineConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
            always_update=False,
        )
        self.controller = TouchlineController(
            url=entry.data[CONF_HOST], client=get_async_client(hass, verify_ssl=False)
        )

    @override
    async def _async_update_data(self) -> TouchlineData:
        """Fetch the state of the controller and all thermostats."""
        try:
            state = await self.controller.fetch_async()
        except TouchlineConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"url": self.controller.url},
            ) from err
        except TouchlineError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="communication_error",
                translation_placeholders={"url": self.controller.url},
            ) from err

        rooms: dict[str, RoomStatus] = {}
        for room in state.rooms:
            if room.controller_id is None or room.device_id is None:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="missing_device_id",
                    translation_placeholders={
                        "url": self.controller.url,
                        "index": str(room.index),
                    },
                )
            rooms[f"{room.controller_id}_{room.device_id}"] = room
        return TouchlineData(
            rooms=rooms,
            error_code=state.controller.error_code,
            controller=state.controller,
        )
