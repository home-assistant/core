"""Select platform for Zendure devices."""

from collections.abc import Mapping
from typing import override

from zendure.catalog import control

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ZendureConfigEntry, ZendureDataUpdateCoordinator
from .entity import ZendureEntity

PARALLEL_UPDATES = 1

SELECTS: tuple[SelectEntityDescription, ...] = (
    SelectEntityDescription(
        key="acMode",
        translation_key="ac_mode",
    ),
    SelectEntityDescription(
        key="gridOffMode",
        translation_key="off_grid_mode",
        entity_category=EntityCategory.CONFIG,
    ),
    SelectEntityDescription(
        key="gridReverse",
        translation_key="grid_feed_in",
        entity_category=EntityCategory.CONFIG,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZendureConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Zendure selects based on a config entry."""
    coordinator = entry.runtime_data
    reported = coordinator.data.properties
    async_add_entities(
        ZendureSelectEntity(coordinator, description, options)
        for description in SELECTS
        if description.key in reported
        and (ctrl := control(description.key)) is not None
        and (options := ctrl.options)
    )


class ZendureSelectEntity(ZendureEntity, SelectEntity):
    """A writable mode setting of the Zendure device."""

    def __init__(
        self,
        coordinator: ZendureDataUpdateCoordinator,
        description: SelectEntityDescription,
        options: Mapping[int, str],
    ) -> None:
        """Initialize the select."""
        super().__init__(coordinator, description)
        self._options_by_raw = options
        self._attr_options = list(options.values())
        self._raw_by_option = {option: raw for raw, option in options.items()}

    @property
    @override
    def current_option(self) -> str | None:
        """Return the current mode, or unknown for an unrecognized code."""
        value = self.raw_value
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return self._options_by_raw.get(value)

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the mode."""
        await self.coordinator.async_set(
            self.entity_description.key, self._raw_by_option[option]
        )
