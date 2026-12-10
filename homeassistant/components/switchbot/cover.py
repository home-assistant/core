"""Support for SwitchBot curtains."""

import logging
from typing import Any, override

import switchbot

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
    CoverEntityStateAttribute,
    CoverServiceArgument,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    CONF_CURTAIN_SPEED,
    CURTAIN_3_MODEL_FRIENDLY_NAME,
    CURTAIN_SPEED_TO_VALUE,
    DEFAULT_CURTAIN_SPEED,
    ROLLER_SHADE_SPEED_PERFORMANCE,
    ROLLER_SHADE_SPEED_TO_MODE,
)
from .coordinator import SwitchbotConfigEntry, SwitchbotDataUpdateCoordinator
from .entity import SwitchbotEntity, exception_handler

# Initialize the logger
_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SwitchbotConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Switchbot curtain based on a config entry."""
    coordinator = entry.runtime_data
    if isinstance(coordinator.device, switchbot.SwitchbotGarageDoorOpener):
        async_add_entities([SwitchbotGarageDoorOpenerEntity(coordinator)])
    elif isinstance(coordinator.device, switchbot.SwitchbotBlindTilt):
        async_add_entities([SwitchBotBlindTiltEntity(coordinator)])
    elif isinstance(coordinator.device, switchbot.SwitchbotRollerShade):
        async_add_entities([SwitchBotRollerShadeEntity(coordinator)])
    else:
        async_add_entities([SwitchBotCurtainEntity(coordinator)])


class SwitchBotCurtainEntity(SwitchbotEntity, CoverEntity, RestoreEntity):
    """Representation of a Switchbot."""

    _device: switchbot.SwitchbotCurtain
    _attr_device_class = CoverDeviceClass.CURTAIN
    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
    )
    _attr_translation_key = "cover"
    _attr_name = None

    def __init__(self, coordinator: SwitchbotDataUpdateCoordinator) -> None:
        """Initialize the Switchbot."""
        super().__init__(coordinator)
        self._attr_is_closed = None
        self._async_update_speed_support()

    @callback
    def _async_update_speed_support(self) -> None:
        """Expose cover speeds once the device is identified as a Curtain 3.

        Only the Curtain 3 honours the speed byte. An advertisement without
        service data is parsed as the configured model, so a Curtain 3 added
        as a curtain may only be identified by a later advertisement.
        """
        if (
            not self.supported_features & CoverEntityFeature.SPEED
            and self._device.data.get("modelFriendlyName")
            == CURTAIN_3_MODEL_FRIENDLY_NAME
        ):
            self._attr_supported_features |= CoverEntityFeature.SPEED
            self._attr_supported_speeds = list(CURTAIN_SPEED_TO_VALUE)

    @callback
    def _get_curtain_speed(self, kwargs: dict[str, Any]) -> int:
        """Return the movement speed for the requested cover speed.

        A speed passed to the action takes precedence; otherwise the speed
        configured in the options flow is used.
        """
        if (speed := kwargs.get(CoverServiceArgument.SPEED)) is not None:
            # The cover entity validated the speed against _attr_supported_speeds.
            return CURTAIN_SPEED_TO_VALUE[speed]
        return int(
            self.coordinator.config_entry.options.get(
                CONF_CURTAIN_SPEED, DEFAULT_CURTAIN_SPEED
            )
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if (
            not last_state
            or CoverEntityStateAttribute.CURRENT_POSITION not in last_state.attributes
        ):
            return

        self._attr_current_cover_position = last_state.attributes.get(
            CoverEntityStateAttribute.CURRENT_POSITION
        )
        self._last_run_success = last_state.attributes.get("last_run_success")
        if self._attr_current_cover_position is not None:
            self._attr_is_closed = self._attr_current_cover_position <= 20

    @exception_handler
    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the curtain."""

        _LOGGER.debug("Switchbot to open curtain %s", self._address)
        speed = self._get_curtain_speed(kwargs)
        self._last_run_success = bool(await self._device.open(speed))
        self._attr_is_opening = self._device.is_opening()
        self._attr_is_closing = self._device.is_closing()
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the curtain."""

        _LOGGER.debug("Switchbot to close the curtain %s", self._address)
        speed = self._get_curtain_speed(kwargs)
        self._last_run_success = bool(await self._device.close(speed))
        self._attr_is_opening = self._device.is_opening()
        self._attr_is_closing = self._device.is_closing()
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the moving of this device."""

        _LOGGER.debug("Switchbot to stop %s", self._address)
        self._last_run_success = bool(await self._device.stop())
        self._attr_is_opening = self._device.is_opening()
        self._attr_is_closing = self._device.is_closing()
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover shutter to a specific position."""
        position = kwargs[CoverServiceArgument.POSITION]

        _LOGGER.debug("Switchbot to move at %d %s", position, self._address)
        speed = self._get_curtain_speed(kwargs)
        self._last_run_success = bool(await self._device.set_position(position, speed))
        self._attr_is_opening = self._device.is_opening()
        self._attr_is_closing = self._device.is_closing()
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._async_update_speed_support()
        self._attr_is_closing = self._device.is_closing()
        self._attr_is_opening = self._device.is_opening()
        self._attr_current_cover_position = self.parsed_data["position"]
        self._attr_is_closed = self.parsed_data["position"] <= 20

        self.async_write_ha_state()


class SwitchBotBlindTiltEntity(SwitchbotEntity, CoverEntity, RestoreEntity):
    """Representation of a Switchbot."""

    _device: switchbot.SwitchbotBlindTilt
    _attr_device_class = CoverDeviceClass.BLIND
    _attr_supported_features = (
        CoverEntityFeature.OPEN_TILT
        | CoverEntityFeature.CLOSE_TILT
        | CoverEntityFeature.STOP_TILT
        | CoverEntityFeature.SET_TILT_POSITION
    )
    _attr_tilt_start_angle = -90
    _attr_tilt_end_angle = 90
    _attr_name = None
    _attr_translation_key = "cover"
    CLOSED_UP_THRESHOLD = 80
    CLOSED_DOWN_THRESHOLD = 20

    def __init__(self, coordinator: SwitchbotDataUpdateCoordinator) -> None:
        """Initialize the Switchbot."""
        super().__init__(coordinator)
        self._attr_is_closed = None

    @override
    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if (
            not last_state
            or CoverEntityStateAttribute.CURRENT_TILT_POSITION
            not in last_state.attributes
        ):
            return

        self._attr_current_cover_tilt_position = last_state.attributes.get(
            CoverEntityStateAttribute.CURRENT_TILT_POSITION
        )
        self._last_run_success = last_state.attributes.get("last_run_success")
        if (_tilt := self._attr_current_cover_tilt_position) is not None:
            self._attr_is_closed = (_tilt < self.CLOSED_DOWN_THRESHOLD) or (
                _tilt > self.CLOSED_UP_THRESHOLD
            )

    @exception_handler
    @override
    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open the tilt."""

        _LOGGER.debug("Switchbot to open blind tilt %s", self._address)
        self._last_run_success = bool(await self._device.open())
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close the tilt."""

        _LOGGER.debug("Switchbot to close the blind tilt %s", self._address)
        self._last_run_success = bool(await self._device.close())
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        """Stop the moving of this device."""

        _LOGGER.debug("Switchbot to stop %s", self._address)
        self._last_run_success = bool(await self._device.stop())
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        """Move the cover tilt to a specific position."""
        position = kwargs.get(CoverServiceArgument.TILT_POSITION)

        _LOGGER.debug("Switchbot to move at %d %s", position, self._address)
        self._last_run_success = bool(await self._device.set_position(position))
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        _tilt = self.parsed_data["tilt"]
        self._attr_current_cover_tilt_position = _tilt
        self._attr_is_closed = (_tilt < self.CLOSED_DOWN_THRESHOLD) or (
            _tilt > self.CLOSED_UP_THRESHOLD
        )
        self._attr_is_opening = self._device.is_opening()
        self._attr_is_closing = self._device.is_closing()
        self.async_write_ha_state()


class SwitchBotRollerShadeEntity(SwitchbotEntity, CoverEntity, RestoreEntity):
    """Representation of a Switchbot."""

    _device: switchbot.SwitchbotRollerShade
    _attr_device_class = CoverDeviceClass.SHADE
    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.SPEED
    )
    _attr_supported_speeds = list(ROLLER_SHADE_SPEED_TO_MODE)

    _attr_translation_key = "roller_shade"
    _attr_name = None

    def __init__(self, coordinator: SwitchbotDataUpdateCoordinator) -> None:
        """Initialize the switchbot."""
        super().__init__(coordinator)
        self._attr_is_closed = None

    @callback
    def _motor_mode(self, kwargs: dict[str, Any]) -> int:
        """Return the motor mode for the requested speed."""
        # The cover entity validated the speed against _attr_supported_speeds.
        return ROLLER_SHADE_SPEED_TO_MODE[
            kwargs.get(CoverServiceArgument.SPEED, ROLLER_SHADE_SPEED_PERFORMANCE)
        ]

    @override
    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if (
            not last_state
            or CoverEntityStateAttribute.CURRENT_POSITION not in last_state.attributes
        ):
            return

        self._attr_current_cover_position = last_state.attributes.get(
            CoverEntityStateAttribute.CURRENT_POSITION
        )
        self._last_run_success = last_state.attributes.get("last_run_success")
        if self._attr_current_cover_position is not None:
            self._attr_is_closed = self._attr_current_cover_position <= 20

    @exception_handler
    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the roller shade."""

        _LOGGER.debug("Switchbot to open roller shade %s", self._address)
        self._last_run_success = bool(await self._device.open(self._motor_mode(kwargs)))
        self._attr_is_opening = self._device.is_opening()
        self._attr_is_closing = self._device.is_closing()
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the roller shade."""

        _LOGGER.debug("Switchbot to close roller shade %s", self._address)
        self._last_run_success = bool(
            await self._device.close(self._motor_mode(kwargs))
        )
        self._attr_is_opening = self._device.is_opening()
        self._attr_is_closing = self._device.is_closing()
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the moving of roller shade."""

        _LOGGER.debug("Switchbot to stop roller shade %s", self._address)
        self._last_run_success = bool(await self._device.stop())
        self._attr_is_opening = self._device.is_opening()
        self._attr_is_closing = self._device.is_closing()
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position."""

        position = kwargs[CoverServiceArgument.POSITION]
        _LOGGER.debug("Switchbot to move at %d %s", position, self._address)
        self._last_run_success = bool(
            await self._device.set_position(position, self._motor_mode(kwargs))
        )
        self._attr_is_opening = self._device.is_opening()
        self._attr_is_closing = self._device.is_closing()
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._attr_is_closing = self._device.is_closing()
        self._attr_is_opening = self._device.is_opening()
        self._attr_current_cover_position = self.parsed_data["position"]
        self._attr_is_closed = self.parsed_data["position"] <= 20

        self.async_write_ha_state()


class SwitchbotGarageDoorOpenerEntity(SwitchbotEntity, CoverEntity):
    """Representation of a Switchbot garage door."""

    _device: switchbot.SwitchbotGarageDoorOpener
    _attr_device_class = CoverDeviceClass.GARAGE
    _attr_supported_features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
    _attr_translation_key = "garage_door"
    _attr_name = None

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return true if cover is closed, else False."""
        return not self._device.door_open()

    @exception_handler
    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the garage door."""
        await self._device.open()
        self.async_write_ha_state()

    @exception_handler
    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the garage door."""
        await self._device.close()
        self.async_write_ha_state()
