"""Data update coordinator for the Control4 integration."""

from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any, override

from pyControl4.error_handling import C4CorruptResponse, C4Exception

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .director_utils import (
    get_scenes_for_config_entry,
    update_variables_for_config_entry,
)

if TYPE_CHECKING:
    from . import Control4ConfigEntry

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=5)


class Control4DataUpdateCoordinator(DataUpdateCoordinator[dict[int, dict[str, Any]]]):
    """Poll a set of variables for all items from the Control4 director."""

    config_entry: Control4ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: Control4ConfigEntry,
        name: str,
        variable_names: set[str],
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=name,
            update_interval=SCAN_INTERVAL,
        )
        self._variable_names = variable_names

    @override
    async def _async_update_data(self) -> dict[int, dict[str, Any]]:
        """Fetch data from the Control4 director."""
        try:
            return await update_variables_for_config_entry(
                self.hass, self.config_entry, self._variable_names
            )
        except C4CorruptResponse as err:
            # The message includes the full response body, so keep it out of the log
            raise UpdateFailed(
                "Could not parse the response from the Control4 director"
            ) from err
        except C4Exception as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err


class Control4SceneDataUpdateCoordinator(
    DataUpdateCoordinator[dict[int, dict[str, Any]]]
):
    """Poll Advanced Lighting scenes from the Control4 director.

    Scenes are not Director items, so they are fetched from the Advanced
    Lighting agent rather than through item variables. One request returns
    every scene, keyed here by its `scene_id`.
    """

    config_entry: Control4ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: Control4ConfigEntry,
        agent_id: int,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="scene",
            update_interval=SCAN_INTERVAL,
        )
        self._agent_id = agent_id

    @override
    async def _async_update_data(self) -> dict[int, dict[str, Any]]:
        """Fetch scenes from the Control4 director."""
        try:
            return await get_scenes_for_config_entry(
                self.hass, self.config_entry, self._agent_id
            )
        except C4CorruptResponse:
            # The message holds the whole response body, so leave it and the
            # traceback that carries it out of the log
            raise UpdateFailed(
                "Could not parse the scenes from the Control4 director"
            ) from None
        except C4Exception as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err
