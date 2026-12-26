"""Support for Duotecno binary sensors."""

from datetime import datetime, timedelta
from typing import Final, override

from duotecno.unit import BaseUnit, ControlUnit, VirtualUnit

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util.enum import try_parse_enum

from . import DuotecnoConfigEntry
from .entity import DuotecnoEntity

# A motion input only pulses, so a detection is held on for this long.
MOTION_HOLD: Final = timedelta(minutes=1)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DuotecnoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Duotecno binary sensor on config_entry."""
    async_add_entities(
        DuotecnoMotionSensor(channel)
        if channel.device_class == BinarySensorDeviceClass.MOTION
        else DuotecnoBinarySensor(channel)
        for channel in entry.runtime_data.get_units(["ControlUnit", "VirtualUnit"])
    )


class DuotecnoBinarySensor(DuotecnoEntity, BinarySensorEntity):
    """Representation of a DuotecnoBinarySensor."""

    _unit: ControlUnit | VirtualUnit

    def __init__(self, unit: BaseUnit) -> None:
        """Initialize the binary sensor."""
        super().__init__(unit)
        self._attr_device_class = try_parse_enum(
            BinarySensorDeviceClass, unit.device_class
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the binary sensor is on."""
        return self._unit.is_on()


class DuotecnoMotionSensor(DuotecnoBinarySensor):
    """Representation of a motion input, which pulses off when it sees motion."""

    _motion_seen = False
    _cancel_hold: CALLBACK_TYPE | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """Hold motion that is already seen, and stop the timer on removal."""
        await super().async_added_to_hass()
        self.async_on_remove(self._stop_hold)
        if self.available:
            self._update_hold()

    @override
    async def _on_update(self) -> None:
        """Update the hold before the new state is written."""
        self._update_hold()
        await super()._on_update()

    def _update_hold(self) -> None:
        """Start the hold when the input starts to see motion."""
        motion_seen = self._sees_motion()
        if motion_seen and not self._motion_seen:
            self._stop_hold()
            self._cancel_hold = async_call_later(
                self.hass, MOTION_HOLD, self._hold_ended
            )
        self._motion_seen = motion_seen

    def _sees_motion(self) -> bool:
        """Return whether the input is off; an input in error is not."""
        return not self._unit.is_on() and not self._unit.is_error()

    @callback
    def _stop_hold(self) -> None:
        """Stop the hold timer."""
        if self._cancel_hold is not None:
            self._cancel_hold()
            self._cancel_hold = None

    @callback
    def _hold_ended(self, _now: datetime) -> None:
        """Write the state once the hold is over."""
        self._cancel_hold = None
        self.async_write_ha_state()

    @property
    @override
    def is_on(self) -> bool:
        """Return true while motion is seen, and for the hold time after it."""
        return self._sees_motion() or self._cancel_hold is not None
