"""Temperature unit select for the Anova BLE integration."""

from typing import override

from pyanova_ble import TemperatureUnit

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AnovaBLEConfigEntry, AnovaBLECoordinator
from .entity import AnovaBLEEntity

PARALLEL_UPDATES = 1

OPTIONS = {
    "celsius": TemperatureUnit.CELSIUS,
    "fahrenheit": TemperatureUnit.FAHRENHEIT,
}
UNIT_OPTIONS = {unit: option for option, unit in OPTIONS.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AnovaBLEConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Anova temperature unit select."""
    async_add_entities([AnovaUnitSelect(entry.runtime_data)])


class AnovaUnitSelect(AnovaBLEEntity, SelectEntity):
    """The unit the cooker shows and is controlled in."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "temperature_unit"
    _attr_options = list(OPTIONS)

    def __init__(self, coordinator: AnovaBLECoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, "temperature_unit")

    @property
    @override
    def current_option(self) -> str:
        """Return the cooker's unit."""
        return UNIT_OPTIONS[self.coordinator.data.unit]

    @override
    async def async_select_option(self, option: str) -> None:
        """Switch the cooker's unit."""
        await self._async_command(
            self.coordinator.client.async_set_unit(OPTIONS[option])
        )
