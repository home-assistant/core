"""Binary sensor platform for the ENGIE Belgium integration."""

from datetime import timedelta
from typing import TYPE_CHECKING, override

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import ATTRIBUTION, BRUSSELS_TIME_ZONE, DOMAIN
from .coordinator import (
    EngieBeEpexCoordinator,
    EngieBeHappyHourCoordinator,
    epex_day_available,
)

if TYPE_CHECKING:
    from . import EngieBeConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up EPEX binary sensors for dynamic-tariff households."""
    runtime_data = entry.runtime_data

    @callback
    def _async_add_tomorrow_available_sensors(
        epex: EngieBeEpexCoordinator, bans: list[str]
    ) -> None:
        """Add the tomorrow-available binary sensors for the given households."""
        async_add_entities(
            EngieBeEpexTomorrowAvailableSensor(
                epex,
                ban=ban,
                device_info=runtime_data.households[ban].prices.device_info,
            )
            for ban in bans
        )

    runtime_data.async_add_epex_entities(_async_add_tomorrow_available_sensors)

    @callback
    def _async_add_happy_hours_sensors(bans: list[str]) -> None:
        """Add the Happy Hours active binary sensors for the given households."""
        async_add_entities(
            EngieBeHappyHoursActiveSensor(
                runtime_data.households[ban].happy_hours,
                device_info=runtime_data.households[ban].prices.device_info,
            )
            for ban in bans
        )

    @callback
    def _async_remove_happy_hours_sensors(bans: list[str]) -> None:
        """Remove the Happy Hours active binary sensors for the given households."""
        entity_registry = er.async_get(hass)
        for ban in bans:
            if entity_id := entity_registry.async_get_entity_id(
                Platform.BINARY_SENSOR, DOMAIN, f"{ban}_happy_hours_active"
            ):
                entity_registry.async_remove(entity_id)

    runtime_data.async_add_happy_hours_entities(
        entry, _async_add_happy_hours_sensors, _async_remove_happy_hours_sensors
    )


class EngieBeEpexTomorrowAvailableSensor(
    CoordinatorEntity[EngieBeEpexCoordinator], BinarySensorEntity
):
    """Binary sensor that is on when tomorrow's EPEX prices are available."""

    _attr_attribution = ATTRIBUTION
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_translation_key = "epex_tomorrow_available"

    def __init__(
        self,
        coordinator: EngieBeEpexCoordinator,
        *,
        ban: str,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the tomorrow-available binary sensor."""
        super().__init__(coordinator)
        self._attr_device_info = device_info
        self._attr_unique_id = f"{ban}_epex_tomorrow_available"

    @property
    @override
    def is_on(self) -> bool:
        """Return True when both granularities have slots for tomorrow."""
        tomorrow = dt_util.now(BRUSSELS_TIME_ZONE).date() + timedelta(days=1)
        return epex_day_available(self.coordinator.data, tomorrow)


class EngieBeHappyHoursActiveSensor(
    CoordinatorEntity[EngieBeHappyHourCoordinator], BinarySensorEntity
):
    """Binary sensor that is on while a Happy Hours window is active."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True
    _attr_translation_key = "happy_hours_active"

    def __init__(
        self,
        coordinator: EngieBeHappyHourCoordinator,
        *,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the Happy Hours active binary sensor."""
        super().__init__(coordinator)
        self._attr_device_info = device_info
        self._attr_unique_id = f"{coordinator.ban}_happy_hours_active"

    @property
    @override
    def is_on(self) -> bool:
        """Return True when a Happy Hours window is currently active."""
        return self.coordinator.data.is_active(dt_util.now(BRUSSELS_TIME_ZONE))
