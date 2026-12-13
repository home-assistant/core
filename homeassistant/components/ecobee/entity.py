"""Base classes shared among Ecobee entities."""

import logging
from typing import Any, override

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from . import EcobeeData
from .const import DOMAIN, ECOBEE_MODEL_TO_NAME, MANUFACTURER

_LOGGER = logging.getLogger(__name__)


class EcobeeBaseEntity(Entity):
    """Base methods for Ecobee entities."""

    _attr_has_entity_name = True

    def __init__(self, data: EcobeeData, thermostat_index: int) -> None:
        """Initiate base methods for Ecobee entities."""
        self.data = data
        self.thermostat_index = thermostat_index
        thermostat = self.thermostat
        self.base_unique_id = thermostat["identifier"]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, thermostat["identifier"])},
            manufacturer=MANUFACTURER,
            model=ECOBEE_MODEL_TO_NAME.get(thermostat["modelNumber"]),
            name=thermostat["name"],
        )

    @property
    def thermostat(self) -> dict[str, Any]:
        """Return the thermostat data for the entity."""
        return self.data.ecobee.get_thermostat(self.thermostat_index)

    @property
    @override
    def available(self) -> bool:
        """Return if device is available."""
        return self.thermostat["runtime"]["connected"]


class EcobeeRemoteSensor(EcobeeBaseEntity):
    """A capability of a thermostat's built-in sensor or paired room sensor."""

    def __init__(
        self, data: EcobeeData, index: int, sensor: dict[str, Any], capability: str
    ) -> None:
        """Bind to a physical sensor independently of its display name."""
        super().__init__(data, index)
        self._capability = capability
        self._sensor_id = sensor["id"]
        self._code = sensor.get("code")
        self._present = True

        # Keep the existing entity registry keys for both kinds of sensor.
        key = self._code or f"{self.base_unique_id}-{self._sensor_id}"
        self._attr_unique_id = f"{key}-{self.device_class}"
        if self._code:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, self._code)},
                manufacturer=MANUFACTURER,
                model="ecobee Room Sensor",
                name=sensor["name"],
            )

    @property
    @override
    def available(self) -> bool:
        """Return whether the sensor is present on a connected thermostat."""
        return super().available and self._present

    async def _async_update_capability(self) -> dict[str, Any] | None:
        """Find the current reading even if the cloud reordered or renamed sensors."""
        await self.data.update()
        self._present = False
        thermostat = self.thermostat
        if thermostat["identifier"] != self.base_unique_id:
            return None
        for sensor in thermostat.get("remoteSensors", []):
            if sensor.get("code") != self._code:
                continue
            if not self._code and sensor["id"] != self._sensor_id:
                continue
            for item in sensor["capability"]:
                if item["type"] == self._capability:
                    self._present = True
                    return item
        return None
