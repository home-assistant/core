"""Support for SwitchBot Cloud fans."""

import asyncio
import logging
from typing import Any, override

from switchbot_api import (
    AirPurifierCommands,
    AirPurifierModeV2,
    Commands,
    CommonCommands,
    Device,
    SwitchBotAPI,
)
from switchbot_api.fan import (
    BATTERY_CIRCULATOR_FAN,
    BATTERY_CIRCULATOR_FAN_2_PRO,
    CIRCULATOR_FAN,
    STANDING_FAN,
    BatteryCirculatorFan2ProCommands,
    BatteryCirculatorFan2ProMode,
    BatteryCirculatorFanCommands,
    CirculatorFanCommands,
    CirculatorFanMode,
    StandingCirculatorFanCommands,
    fan_wind_speed_parameter,
)

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SwitchbotCloudConfigEntry
from .const import AFTER_COMMAND_REFRESH
from .coordinator import SwitchBotCoordinator
from .entity import SwitchBotCloudEntity

_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config: SwitchbotCloudConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up SwitchBot Cloud entry."""
    data = config.runtime_data
    async_add_entities(
        _async_make_entity(data.api, device, coordinator)
        for device, coordinator in data.devices.fans
    )


class SwitchBotCloudFan(SwitchBotCloudEntity, FanEntity):
    """Represent a Circulator Fan and provide shared fan behavior."""

    _attr_name = None

    _api: SwitchBotAPI
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.PRESET_MODE
        | FanEntityFeature.TURN_OFF
        | FanEntityFeature.TURN_ON
    )

    _speed_setting_mode: str = CirculatorFanMode.DIRECT.value
    _turn_on_command: Commands = CirculatorFanCommands.ON
    _turn_off_command: Commands = CirculatorFanCommands.OFF
    _set_wind_speed: Commands = CirculatorFanCommands.SET_WIND_SPEED
    _set_wind_mode: Commands = CirculatorFanCommands.SET_WIND_MODE
    _attr_preset_modes = [mode.value for mode in CirculatorFanMode]

    _attr_is_on: bool | None = None

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the entity is on."""
        return self._attr_is_on

    @override
    def _set_attributes(self) -> None:
        """Set attributes from coordinator data."""
        if self.coordinator.data is None:
            return

        power: str | None = self.coordinator.data.get(
            "power"
        ) or self.coordinator.data.get("powerState")
        fan_speed: str | int = self.coordinator.data["fanSpeed"]
        self._attr_is_on = power.lower() == STATE_ON if power is not None else None
        self._attr_preset_mode = self.coordinator.data["mode"]
        self._attr_percentage = int(fan_speed)
        self._attr_supported_features = (
            FanEntityFeature.PRESET_MODE
            | FanEntityFeature.TURN_OFF
            | FanEntityFeature.TURN_ON
        )
        if self.is_on and self.preset_mode == self._speed_setting_mode:
            self._attr_supported_features |= FanEntityFeature.SET_SPEED

    @override
    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn on the fan."""
        if percentage == 0:
            await self.async_turn_off()
            return
        if preset_mode is None:
            current_preset = self.preset_mode
            if (
                not percentage
                and current_preset is not None
                and current_preset in self._attr_preset_modes
            ):
                preset_mode = current_preset
            else:
                preset_mode = self._speed_setting_mode
        percentage = percentage or self.percentage
        await self.send_api_command(self._turn_on_command)
        await self.send_api_command(
            command=self._set_wind_mode,
            parameters=preset_mode,
        )
        if preset_mode == self._speed_setting_mode and percentage:
            await self.send_api_command(
                command=self._set_wind_speed,
                parameters=fan_wind_speed_parameter(percentage),
            )
        await asyncio.sleep(AFTER_COMMAND_REFRESH)
        await self.coordinator.async_request_refresh()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the fan."""
        await self.send_api_command(self._turn_off_command)
        await asyncio.sleep(AFTER_COMMAND_REFRESH)
        await self.coordinator.async_request_refresh()

    @override
    async def async_set_percentage(self, percentage: int) -> None:
        """Set the speed of the fan, as a percentage."""
        if percentage == 0:
            await self.async_turn_off()
            return
        await self.send_api_command(
            command=self._set_wind_speed,
            parameters=fan_wind_speed_parameter(percentage),
        )
        await asyncio.sleep(AFTER_COMMAND_REFRESH)
        await self.coordinator.async_request_refresh()

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode."""
        await self.send_api_command(
            command=self._set_wind_mode,
            parameters=preset_mode,
        )
        await asyncio.sleep(AFTER_COMMAND_REFRESH)
        await self.coordinator.async_request_refresh()


class SwitchBotCloudStandingFan(SwitchBotCloudFan):
    """Represent a Standing Fan."""

    _turn_on_command = StandingCirculatorFanCommands.ON
    _turn_off_command = StandingCirculatorFanCommands.OFF
    _set_wind_speed = StandingCirculatorFanCommands.SET_WIND_SPEED
    _set_wind_mode = StandingCirculatorFanCommands.SET_WIND_MODE


class SwitchBotCloudBatteryCirculatorFan(SwitchBotCloudFan):
    """Represent a Battery Circulator Fan."""

    _turn_on_command = BatteryCirculatorFanCommands.ON
    _turn_off_command = BatteryCirculatorFanCommands.OFF
    _set_wind_speed = BatteryCirculatorFanCommands.SET_WIND_SPEED
    _set_wind_mode = BatteryCirculatorFanCommands.SET_WIND_MODE


class SwitchBotCloudBatteryCirculatorFan2Pro(SwitchBotCloudFan):
    """Represent a Battery Circulator Fan 2 Pro."""

    _turn_on_command = BatteryCirculatorFan2ProCommands.ON
    _turn_off_command = BatteryCirculatorFan2ProCommands.OFF
    _set_wind_speed = BatteryCirculatorFan2ProCommands.SET_WIND_SPEED
    _set_wind_mode = BatteryCirculatorFan2ProCommands.SET_WIND_MODE
    _attr_preset_modes = [mode.value for mode in BatteryCirculatorFan2ProMode]


_AIR_PURIFIER_PRESET_MODES = {
    mode.value: mode.name.lower() for mode in AirPurifierModeV2
}


class SwitchBotAirPurifierEntity(SwitchBotCloudEntity, FanEntity):
    """Representation of a Switchbot air purifier."""

    _api: SwitchBotAPI
    _attr_supported_features = (
        FanEntityFeature.PRESET_MODE
        | FanEntityFeature.TURN_OFF
        | FanEntityFeature.TURN_ON
    )
    _attr_preset_modes = AirPurifierModeV2.get_modes()
    _attr_translation_key = "air_purifier"
    _attr_name = None
    _attr_is_on: bool | None = None

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if device is on."""
        return self._attr_is_on

    @override
    def _set_attributes(self) -> None:
        """Set attributes from coordinator data."""
        if self.coordinator.data is None:
            return

        self._attr_is_on = self.coordinator.data.get("power") == STATE_ON.upper()
        # An unplugged purifier reports a mode of its own that is none of these
        self._attr_preset_mode = _AIR_PURIFIER_PRESET_MODES.get(
            self.coordinator.data.get("mode")
        )

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the preset mode of the air purifier."""

        _LOGGER.debug(
            "Switchbot air purifier to set preset mode %s %s",
            preset_mode,
            self._attr_unique_id,
        )
        await self.send_api_command(
            AirPurifierCommands.SET_MODE,
            parameters={"mode": AirPurifierModeV2[preset_mode.upper()].value},
        )
        await asyncio.sleep(AFTER_COMMAND_REFRESH)
        await self.coordinator.async_request_refresh()

    @override
    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn on the air purifier."""

        _LOGGER.debug(
            "Switchbot air purifier to set turn on %s %s %s",
            percentage,
            preset_mode,
            self._attr_unique_id,
        )
        await self.send_api_command(CommonCommands.ON)
        await asyncio.sleep(AFTER_COMMAND_REFRESH)
        await self.coordinator.async_request_refresh()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the air purifier."""

        _LOGGER.debug("Switchbot air purifier to set turn off %s", self._attr_unique_id)
        await self.send_api_command(CommonCommands.OFF)
        await asyncio.sleep(AFTER_COMMAND_REFRESH)
        await self.coordinator.async_request_refresh()


@callback
def _async_make_entity(
    api: SwitchBotAPI, device: Device, coordinator: SwitchBotCoordinator
) -> SwitchBotCloudFan | SwitchBotAirPurifierEntity:
    """Create the fan-platform entity for the device."""
    if device.device_type == CIRCULATOR_FAN:
        return SwitchBotCloudFan(api, device, coordinator)
    if device.device_type == STANDING_FAN:
        return SwitchBotCloudStandingFan(api, device, coordinator)
    if device.device_type == BATTERY_CIRCULATOR_FAN:
        return SwitchBotCloudBatteryCirculatorFan(api, device, coordinator)
    if device.device_type == BATTERY_CIRCULATOR_FAN_2_PRO:
        return SwitchBotCloudBatteryCirculatorFan2Pro(api, device, coordinator)
    return SwitchBotAirPurifierEntity(api, device, coordinator)
