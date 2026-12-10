"""Support for mill wifi-enabled home heaters."""

import math
from typing import cast, override

from aiohttp import ClientError
from mill import Heater, MillDevice
from mill_local import Mill as MillLocal

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfPower, UnitOfRatio
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CLOUD,
    CONNECTION_TYPE,
    DOMAIN,
    LIMITED_HEATING_POWER,
    LOCAL,
    MANUFACTURER,
)
from .coordinator import MillConfigEntry, MillDataUpdateCoordinator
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
        coordinator = entry.runtime_data
        connection = cast(MillLocal, coordinator.mill_data_connection)
        if not connection.mac_address:
            return

        remove_listener: CALLBACK_TYPE | None = None

        @callback
        def async_stop_listening() -> None:
            nonlocal remove_listener
            if remove_listener is not None:
                remove_listener()
                remove_listener = None

        @callback
        def async_add_power_number() -> None:
            if coordinator.supports_limited_heating_power is None:
                return
            async_stop_listening()
            if coordinator.supports_limited_heating_power:
                async_add_entities([MillPowerNumber(coordinator, connection)])

        remove_listener = coordinator.async_add_listener(async_add_power_number)
        entry.async_on_unload(async_stop_listening)
        async_add_power_number()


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


class MillPowerNumber(CoordinatorEntity[MillDataUpdateCoordinator], NumberEntity):
    """Represent the local panel heater's percentage power limit."""

    _attr_has_entity_name = True
    _attr_translation_key = LIMITED_HEATING_POWER
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_native_min_value = 10
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfRatio.PERCENTAGE
    _attr_mode = NumberMode.BOX

    def __init__(
        self, coordinator: MillDataUpdateCoordinator, connection: MillLocal
    ) -> None:
        """Initialize the power limit entity."""
        super().__init__(coordinator, context=LIMITED_HEATING_POWER)
        self._connection = connection
        self._attr_unique_id = f"{connection.mac_address}_{LIMITED_HEATING_POWER}"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, connection.mac_address)},
            configuration_url=connection.url,
            manufacturer=MANUFACTURER,
            model="Generation 3",
            name=connection.name,
            sw_version=connection.version,
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether a valid power limit was received."""
        return super().available and self.native_value is not None

    @property
    @override
    def native_value(self) -> int | None:
        """Return the configured power limit."""
        return self.coordinator.data[LIMITED_HEATING_POWER]

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set an integer percentage and confirm the heater's value."""
        # The number service validates bounds, but not the integer step.
        if not math.isfinite(value) or int(value) != value:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="non_integer_power_limit"
            )
        try:
            await self._connection.set_limited_heating_power(int(value))
        except (ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="set_power_limit_failed"
            ) from err
        await self.coordinator.async_refresh()
        if not self.available or self.native_value != value:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="power_limit_not_confirmed"
            )
