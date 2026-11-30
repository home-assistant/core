"""Select support for Bravia TV."""

from typing import TYPE_CHECKING, override

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import BraviaTVConfigEntry, BraviaTVCoordinator
from .entity import BraviaTVEntity

PARALLEL_UPDATES = 1

# State keys must be snake_case, the TV API uses camelCase
POWER_SAVING_MODES: dict[str, str] = {
    "off": "off",
    "low": "low",
    "high": "high",
    "picture_off": "pictureOff",
}
POWER_SAVING_OPTIONS: dict[str, str] = {
    mode: option for option, mode in POWER_SAVING_MODES.items()
}

POWER_SAVING_MODE_DESCRIPTION = SelectEntityDescription(
    key="power_saving_mode",
    translation_key="power_saving_mode",
    entity_category=EntityCategory.CONFIG,
    options=list(POWER_SAVING_MODES),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BraviaTVConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Bravia TV select entities."""

    coordinator = config_entry.runtime_data
    unique_id = config_entry.unique_id
    if TYPE_CHECKING:
        assert unique_id is not None

    async_add_entities([BraviaTVPowerSavingModeSelect(coordinator, unique_id)])


class BraviaTVPowerSavingModeSelect(BraviaTVEntity, SelectEntity):
    """Representation of the Bravia TV power saving mode."""

    entity_description = POWER_SAVING_MODE_DESCRIPTION

    def __init__(self, coordinator: BraviaTVCoordinator, unique_id: str) -> None:
        """Initialize the select."""
        super().__init__(coordinator, unique_id)
        self._attr_unique_id = f"{unique_id}_{self.entity_description.key}"

    @property
    @override
    def available(self) -> bool:
        """Return if the entity is available."""
        # The TV reports the power saving mode only while it is on
        return super().available and self.coordinator.is_on

    @property
    @override
    def current_option(self) -> str | None:
        """Return the current power saving mode."""
        return POWER_SAVING_OPTIONS.get(self.coordinator.power_saving_mode)

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the power saving mode."""
        await self.coordinator.async_set_power_saving_mode(POWER_SAVING_MODES[option])
