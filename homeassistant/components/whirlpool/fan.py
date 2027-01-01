"""Fan platform for the Whirlpool Appliances integration."""

from typing import Any, override

from whirlpool.microwave import HoodFanSpeed, Microwave

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.percentage import (
    ordered_list_item_to_percentage,
    percentage_to_ordered_list_item,
)

from . import WhirlpoolConfigEntry
from .entity import WhirlpoolEntity

PARALLEL_UPDATES = 1

HOOD_FAN_SPEEDS: tuple[HoodFanSpeed, ...] = (
    HoodFanSpeed.Low,
    HoodFanSpeed.Medium,
    HoodFanSpeed.MediumHigh,
    HoodFanSpeed.High,
    HoodFanSpeed.Boost,
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WhirlpoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the fan platform."""
    appliances_manager = config_entry.runtime_data
    async_add_entities(
        WhirlpoolMicrowaveHoodFan(microwave)
        for microwave in appliances_manager.microwaves
        if microwave.supports_hood_fan()
    )


class WhirlpoolMicrowaveHoodFan(WhirlpoolEntity, FanEntity):
    """Hood fan for a microwave."""

    _appliance: Microwave
    _attr_translation_key = "microwave_hood_fan"
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the microwave hood fan."""
        super().__init__(appliance, unique_id_suffix="-hood_fan")
        self._ordered_speeds = [
            speed.value
            for speed in HOOD_FAN_SPEEDS
            if speed in appliance.get_hood_fan_speeds()
        ]

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the hood fan is on."""
        speed = self._appliance.get_hood_fan_speed()
        if speed is None:
            return None
        return speed is not HoodFanSpeed.Off

    @property
    @override
    def percentage(self) -> int | None:
        """Return the current speed percentage."""
        speed = self._appliance.get_hood_fan_speed()
        if speed is None or speed is HoodFanSpeed.Off:
            return 0 if speed is HoodFanSpeed.Off else None
        if speed.value not in self._ordered_speeds:
            return None
        return ordered_list_item_to_percentage(self._ordered_speeds, speed.value)

    @property
    @override
    def speed_count(self) -> int:
        """Return the number of hood fan speeds."""
        return len(self._ordered_speeds)

    @override
    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn the hood fan on."""
        speed = HoodFanSpeed.Low
        if percentage:
            speed = HoodFanSpeed(
                percentage_to_ordered_list_item(self._ordered_speeds, percentage)
            )
        elif self._ordered_speeds:
            speed = HoodFanSpeed(self._ordered_speeds[0])
        WhirlpoolMicrowaveHoodFan._check_service_request(
            await self._appliance.set_hood_fan_speed(speed)
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the hood fan off."""
        WhirlpoolMicrowaveHoodFan._check_service_request(
            await self._appliance.set_hood_fan_speed(HoodFanSpeed.Off)
        )

    @override
    async def async_set_percentage(self, percentage: int) -> None:
        """Set the hood fan speed."""
        if percentage == 0:
            await self.async_turn_off()
            return
        await self.async_turn_on(percentage=percentage)
