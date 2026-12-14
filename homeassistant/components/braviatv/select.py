"""Select support for Bravia TV."""

from typing import TYPE_CHECKING, override

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import POWER_SAVING_MODE, POWER_SAVING_MODES
from .coordinator import BraviaTVConfigEntry, BraviaTVCoordinator
from .entity import BraviaTVEntity

PARALLEL_UPDATES = 1

POWER_SAVING_MODE_DESCRIPTION = SelectEntityDescription(
    key=POWER_SAVING_MODE,
    translation_key=POWER_SAVING_MODE,
    entity_category=EntityCategory.CONFIG,
    entity_registry_enabled_default=False,
    options=list(POWER_SAVING_MODES),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BraviaTVConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Bravia TV select entities."""

    coordinator = config_entry.runtime_data
    if not coordinator.power_saving_mode_supported:
        return

    unique_id = config_entry.unique_id
    if TYPE_CHECKING:
        assert unique_id is not None

    async_add_entities([BraviaTVPowerSavingModeSelect(coordinator, unique_id)])


class BraviaTVPowerSavingModeSelect(BraviaTVEntity, SelectEntity):
    """Representation of the Bravia TV power saving mode."""

    entity_description = POWER_SAVING_MODE_DESCRIPTION

    def __init__(self, coordinator: BraviaTVCoordinator, unique_id: str) -> None:
        """Initialize the select."""
        # The coordinator polls the mode only while this context is registered
        super().__init__(coordinator, unique_id, self.entity_description.key)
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
        return self.coordinator.power_saving_mode

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the power saving mode."""
        await self.coordinator.async_set_power_saving_mode(option)
