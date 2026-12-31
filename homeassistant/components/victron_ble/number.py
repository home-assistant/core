"""Support for Victron BLE charger settings."""

from typing import override

from victron_ble_control import VictronSmartError

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import VictronBLEConfigEntry
from .const import DOMAIN
from .coordinator import VictronControlCoordinator

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VictronBLEConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the charge current limit once the charger is known to have one."""
    coordinator = entry.runtime_data.control
    assert coordinator is not None  # the platform is only set up with control on
    added = False

    @callback
    def add_when_read() -> None:
        nonlocal added
        charger = coordinator.charger
        if (
            not added
            and charger.charge_current_limit is not None
            and charger.max_charge_current is not None
        ):
            added = True
            async_add_entities([VictronChargeCurrentLimit(coordinator)])

    entry.async_on_unload(coordinator.async_add_listener(add_when_read))
    add_when_read()


class VictronChargeCurrentLimit(
    CoordinatorEntity[VictronControlCoordinator], NumberEntity
):
    """The charge current limit, which the charger saves."""

    _attr_device_class = NumberDeviceClass.CURRENT
    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_translation_key = "charge_current_limit"

    def __init__(self, coordinator: VictronControlCoordinator) -> None:
        """Initialize the number."""
        super().__init__(coordinator)
        address = coordinator.charger.address
        self._attr_unique_id = f"{address}-charge_current_limit"
        self._attr_native_max_value = coordinator.charger.max_charge_current or 1
        # The same device as the broadcast sensors
        self._attr_device_info = DeviceInfo(
            identifiers={(CONNECTION_BLUETOOTH, address)},
            connections={(CONNECTION_BLUETOOTH, address)},
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the limit."""
        return self.coordinator.charger.charge_current_limit

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Change the limit."""
        try:
            await self.coordinator.charger.set_charge_current_limit(value)
        except VictronSmartError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        self.async_write_ha_state()
