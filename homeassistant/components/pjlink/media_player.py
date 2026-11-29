"""Support for controlling projector via the PJLink protocol."""

from collections.abc import Awaitable, Callable
import logging
from typing import override

from aiopjlink2 import PJLink, PJLinkError, PJLinkNotReadyError, Power, Sources

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PJLinkConfigEntry

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PJLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up PJLink media player."""
    async_add_entities([PjLinkDevice(entry)], update_before_add=True)


def _format_input_source(input_source: tuple[Sources.Mode, str]) -> str:
    """Format input source for display in UI."""
    return f"{input_source[0].name} {input_source[1]}"


class PjLinkDevice(MediaPlayerEntity):
    """Representation of a PJLink device."""

    _attr_device_class = MediaPlayerDeviceClass.PROJECTOR
    _attr_supported_features = (
        MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.SELECT_SOURCE
    )

    def __init__(self, entry: PJLinkConfigEntry) -> None:
        """Initialize the PJLink device."""
        self._projector = entry.runtime_data
        self._source_name_mapping: dict[str, tuple[Sources.Mode, str]] = {}

        self._attr_name = entry.title
        self._attr_is_volume_muted = False
        self._attr_state = MediaPlayerState.OFF
        self._attr_source = None
        self._attr_source_list = []
        self._attr_available = False
        self._attr_unique_id = entry.entry_id

    def _force_off(self):
        self._attr_state = MediaPlayerState.OFF
        self._attr_is_volume_muted = False
        self._attr_source = None

    async def _async_setup_projector(self):
        try:
            if not self._attr_name:
                self._attr_name = await self._projector.info.projector_name()
            inputs = await self._projector.sources.available()
        except PJLinkError as err:
            _LOGGER.debug("Unable to initialize projector: %r", err)
            return False

        self._source_name_mapping = {_format_input_source(x): x for x in inputs}
        self._attr_source_list = sorted(self._source_name_mapping)
        return True

    async def async_update(self) -> None:
        """Get the latest state from the device."""

        if not self._attr_available:
            self._attr_available = await self._async_setup_projector()

        if not self._attr_available:
            self._force_off()
            return

        try:
            pwstate = await self._projector.power.get()
        except PJLinkNotReadyError:
            self._force_off()
            return
        except PJLinkError as err:
            _LOGGER.debug("Unable to update projector: %r", err)
            self._attr_available = False
            return

        if pwstate not in (Power.State.ON, Power.State.WARMING):
            self._force_off()
            return

        self._attr_state = MediaPlayerState.ON
        if pwstate is Power.State.WARMING:
            return

        try:
            mute_status = await self._projector.mute.status()
            self._attr_is_volume_muted = mute_status[1]
            self._attr_source = _format_input_source(
                await self._projector.sources.get()
            )
        except PJLinkNotReadyError:
            return
        except PJLinkError as err:
            _LOGGER.debug("Unable to update projector: %r", err)
            self._attr_available = False

    async def _async_run_command(
        self, command: Callable[[PJLink], Awaitable[None]]
    ) -> None:
        """Run a projector command and surface failures as HomeAssistantError."""
        try:
            await command(self._projector)
        except PJLinkError as err:
            raise HomeAssistantError("PJLink command failed") from err

    @override
    async def async_turn_off(self) -> None:
        """Turn projector off."""
        await self._async_run_command(lambda projector: projector.power.turn_off())

    @override
    async def async_turn_on(self) -> None:
        """Turn projector on."""
        await self._async_run_command(lambda projector: projector.power.turn_on())

    @override
    async def async_mute_volume(self, mute: bool) -> None:
        """Mute (true) of unmute (false) media player."""
        await self._async_run_command(lambda projector: projector.mute.audio(mute))

    @override
    async def async_select_source(self, source: str) -> None:
        """Set the input source."""
        mode, index = self._source_name_mapping[source]
        await self._async_run_command(
            lambda projector: projector.sources.set(mode, index)
        )
