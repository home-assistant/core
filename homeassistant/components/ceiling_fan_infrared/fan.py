"""Fan platform for the E27 Fan Light Infrared integration."""

import math
from typing import Any, Self, override

from infrared_protocols.codes.generic.e27_fan_light import E27FanLightCode

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.components.infrared import InfraredEmitterConsumerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util.percentage import (
    percentage_to_ranged_value,
    ranged_value_to_percentage,
)

from .const import CONF_INFRARED_ENTITY_ID
from .entity import CeilingFanIrBaseEntity

PARALLEL_UPDATES = 1

SPEED_COUNT = 3
SPEED_RANGE = (1, SPEED_COUNT)
SPEED_CODES = {
    1: E27FanLightCode.FAN_LOW,
    2: E27FanLightCode.FAN_MEDIUM,
    3: E27FanLightCode.FAN_HIGH,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the fan platform from a config entry."""
    async_add_entities(
        [CeilingFanIrFanEntity(entry, entry.data[CONF_INFRARED_ENTITY_ID])]
    )


class CeilingFanIrRestoreData(ExtraStoredData):
    """Assumed state of the fan, stored independently of availability."""

    def __init__(self, is_on: bool | None, percentage: int | None) -> None:
        """Initialize the stored state."""
        self.is_on = is_on
        self.percentage = percentage

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the stored state."""
        return {"is_on": self.is_on, "percentage": self.percentage}

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize the stored state from a dict."""
        try:
            is_on = restored["is_on"]
            percentage = restored["percentage"]
        except KeyError:
            return None
        if is_on is not None and not isinstance(is_on, bool):
            return None
        if percentage is not None and not isinstance(percentage, int):
            return None
        return cls(is_on, percentage)


class CeilingFanIrFanEntity(
    CeilingFanIrBaseEntity, InfraredEmitterConsumerEntity, FanEntity, RestoreEntity
):
    """Represents an E27 screw-in fan light controlled through infrared.

    The 14-key remote has a single key to toggle the fan on and off and dedicated
    keys for the three speeds, so the speed is known but the on and off state is
    assumed. Until the first command is sent, the on and off state is unknown.
    """

    _attr_assumed_state = True
    _attr_name = None
    _attr_speed_count = SPEED_COUNT
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )

    def __init__(self, entry: ConfigEntry, infrared_entity_id: str) -> None:
        """Initialize the entity."""
        super().__init__(entry)
        self._infrared_emitter_entity_id = infrared_entity_id
        self._attr_unique_id = entry.entry_id
        # The speed is unknown until a speed key is pressed. FanEntity defaults
        # the percentage to 0, which would report an unknown speed as off when
        # a scene is restored, so override the default with unknown.
        self._attr_percentage = None

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed state from the extra restore data."""
        await super().async_added_to_hass()
        if (extra_data := await self.async_get_last_extra_data()) is not None:
            if (
                restored := CeilingFanIrRestoreData.from_dict(extra_data.as_dict())
            ) is not None:
                self._attr_is_on = restored.is_on
                self._attr_percentage = restored.percentage

    @property
    @override
    def extra_restore_state_data(self) -> CeilingFanIrRestoreData:
        """Return the assumed state to restore, whatever the availability is."""
        return CeilingFanIrRestoreData(self._attr_is_on, self._attr_percentage)

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the assumed on/off state."""
        return self._attr_is_on

    @override
    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn the fan on, optionally at a given speed."""
        if percentage is not None:
            await self.async_set_percentage(percentage)
            return
        await self._send_command(E27FanLightCode.FAN_TOGGLE.to_command())
        self._attr_is_on = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the fan off."""
        await self._send_command(E27FanLightCode.FAN_TOGGLE.to_command())
        self._attr_is_on = False
        self.async_write_ha_state()

    @override
    async def async_set_percentage(self, percentage: int) -> None:
        """Set the fan speed."""
        if percentage == 0:
            await self.async_turn_off()
            return

        speed = math.ceil(percentage_to_ranged_value(SPEED_RANGE, percentage))
        await self._send_command(SPEED_CODES[speed].to_command())
        self._attr_percentage = ranged_value_to_percentage(SPEED_RANGE, speed)
        self._attr_is_on = True
        self.async_write_ha_state()
