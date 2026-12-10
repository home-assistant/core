"""Support for Mill select entities."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import cast, override

from mill_local import DisplayUnit, Mill as MillLocal, PredictiveHeatingType

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONNECTION_TYPE, LOCAL, MANUFACTURER
from .coordinator import MillConfigEntry, MillDataUpdateCoordinator


@dataclass(frozen=True, kw_only=True)
class MillLocalSelectEntityDescription(SelectEntityDescription):
    """Describes a Mill local select entity."""

    options_map: dict[str, Enum]
    set_fn: Callable[[MillLocal, Enum], Awaitable[None]]


LOCAL_SELECT_TYPES: tuple[MillLocalSelectEntityDescription, ...] = (
    MillLocalSelectEntityDescription(
        key="predictive_heating_type",
        translation_key="predictive_heating_type",
        entity_category=EntityCategory.CONFIG,
        options_map={
            "off": PredictiveHeatingType.OFF,
            "simple": PredictiveHeatingType.SIMPLE,
            "advanced": PredictiveHeatingType.ADVANCED,
        },
        set_fn=lambda conn, value: conn.set_predictive_heating_type(value),
    ),
    MillLocalSelectEntityDescription(
        key="display_unit",
        translation_key="display_unit",
        entity_category=EntityCategory.CONFIG,
        options_map={
            "celsius": DisplayUnit.CELSIUS,
            "fahrenheit": DisplayUnit.FAHRENHEIT,
        },
        set_fn=lambda conn, value: conn.set_display_unit(value),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MillConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Mill select entities."""
    if entry.data.get(CONNECTION_TYPE) != LOCAL:
        return

    async_add_entities(
        LocalMillSelect(entry.runtime_data, entity_description)
        for entity_description in LOCAL_SELECT_TYPES
    )


class LocalMillSelect(CoordinatorEntity[MillDataUpdateCoordinator], SelectEntity):
    """Representation of a Mill local select entity."""

    _attr_has_entity_name = True
    entity_description: MillLocalSelectEntityDescription

    def __init__(
        self,
        coordinator: MillDataUpdateCoordinator,
        entity_description: MillLocalSelectEntityDescription,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator)

        self.entity_description = entity_description
        self._attr_options = list(entity_description.options_map)
        if mac := coordinator.mill_data_connection.mac_address:
            self._attr_unique_id = f"{mac}_{entity_description.key}"
            self._attr_device_info = DeviceInfo(
                connections={(CONNECTION_NETWORK_MAC, mac)},
                configuration_url=self.coordinator.mill_data_connection.url,
                manufacturer=MANUFACTURER,
                model="Generation 3",
                name=coordinator.mill_data_connection.name,
                sw_version=coordinator.mill_data_connection.version,
            )

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected option."""
        value = self.coordinator.data[self.entity_description.key]
        for option, enum_value in self.entity_description.options_map.items():
            if enum_value == value:
                return option
        return None

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        await self.entity_description.set_fn(
            cast(MillLocal, self.coordinator.mill_data_connection),
            self.entity_description.options_map[option],
        )
        await self.coordinator.async_request_refresh()
