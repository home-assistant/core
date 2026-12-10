"""Support for mill wifi-enabled home heaters."""

import math
from typing import cast, override

from aiohttp import ClientError
from mill import Heater, MillDevice
from mill_local import Mill as MillLocal

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfPower, UnitOfRatio
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CLOUD, CONNECTION_TYPE, DOMAIN, LOCAL, MANUFACTURER
from .coordinator import (
    MillConfigEntry,
    MillDataUpdateCoordinator,
    MillPowerUpdateCoordinator,
)
from .entity import MillBaseEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MillConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Mill Number."""
    if entry.data.get(CONNECTION_TYPE) == CLOUD:
        mill_data_coordinator = entry.runtime_data

        async_add_entities(
            MillNumber(mill_data_coordinator, mill_device)
            for mill_device in mill_data_coordinator.data.values()
            if isinstance(mill_device, Heater)
        )

    elif entry.data.get(CONNECTION_TYPE) == LOCAL:
        connection = cast(MillLocal, entry.runtime_data.mill_data_connection)
        if connection.name == "Mill HeaterGen3Panel" and connection.mac_address:
            async_add_entities([MillPowerNumber(hass, entry, connection)])


class MillNumber(MillBaseEntity, NumberEntity):
    """Representation of a Mill number device."""

    _attr_device_class = NumberDeviceClass.POWER
    _attr_native_max_value = 2000
    _attr_native_min_value = 0
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfPower.WATT

    def __init__(
        self,
        coordinator: MillDataUpdateCoordinator,
        mill_device: MillDevice,
    ) -> None:
        """Initialize the number."""
        self._attr_unique_id = f"{mill_device.device_id}_max_heating_power"
        super().__init__(coordinator, mill_device)

    @callback
    @override
    def _update_attr(self, device: MillDevice) -> None:
        self._attr_native_value = device.data["deviceSettings"]["reported"].get(
            "max_heater_power"
        )
        self._available = device.available and self._attr_native_value is not None

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        await self.coordinator.mill_data_connection.max_heating_power(self._id, value)


class MillPowerNumber(CoordinatorEntity[MillPowerUpdateCoordinator], NumberEntity):
    """Represent the local panel heater's percentage power limit."""

    _attr_has_entity_name = True
    _attr_translation_key = "limited_heating_power"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_native_min_value = 10
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfRatio.PERCENTAGE
    _attr_mode = NumberMode.BOX

    def __init__(
        self, hass: HomeAssistant, entry: MillConfigEntry, connection: MillLocal
    ) -> None:
        """Initialize the power limit entity."""
        super().__init__(MillPowerUpdateCoordinator(hass, entry, connection))
        self._attr_unique_id = f"{connection.mac_address}_limited_heating_power"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, connection.mac_address)},
            configuration_url=connection.url,
            manufacturer=MANUFACTURER,
            model="Generation 3",
            name=connection.name,
            sw_version=connection.version,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Start reading the optional endpoint only when the entity is enabled."""
        await super().async_added_to_hass()
        await self.coordinator.async_request_refresh()

    @property
    @override
    def native_value(self) -> int | None:
        """Return the configured power limit."""
        return self.coordinator.data

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set an integer percentage and confirm the heater's value."""
        # The number service validates bounds, but not the integer step.
        if not math.isfinite(value) or int(value) != value:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="non_integer_power_limit"
            )
        try:
            await self.coordinator.connection.set_limited_heating_power(int(value))
        except (ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="set_power_limit_failed"
            ) from err
        await self.coordinator.async_refresh()
        if not self.coordinator.last_update_success or self.native_value != value:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="power_limit_not_confirmed"
            )
