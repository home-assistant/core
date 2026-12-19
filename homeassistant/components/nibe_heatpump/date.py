"""The Nibe Heat Pump dates."""

from datetime import date
from typing import override

from nibe.coil import Coil, CoilData

from homeassistant.components.date import ENTITY_ID_FORMAT, DateEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import CoilCoordinator, NibeHeatpumpConfigEntry
from .entity import CoilEntity


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: NibeHeatpumpConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up platform."""

    coordinator = config_entry.runtime_data

    async_add_entities(
        Date(coordinator, coil)
        for coil in coordinator.coils
        if coil.is_writable and coil.is_date
    )


class Date(CoilEntity, DateEntity):
    """Date entity."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: CoilCoordinator, coil: Coil) -> None:
        """Initialize entity."""
        super().__init__(coordinator, coil, ENTITY_ID_FORMAT)
        self._attr_native_value = None

    @override
    def _async_read_coil(self, data: CoilData) -> None:
        if not isinstance(data.value, date):
            self._attr_native_value = None
            return

        self._attr_native_value = data.value

    @override
    async def async_set_value(self, value: date) -> None:
        """Set new value."""
        await self._async_write_coil(value)
