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

from .const import ATTRIBUTION, BRUSSELS_TIME_ZONE
from .coordinator import (
    EngieBeEpexCoordinator,
    EngieBeHappyHoursCoordinator,
    epex_day_available,
)

if TYPE_CHECKING:
    from . import EngieBeConfigEntry

PARALLEL_UPDATES = 0

_HAPPY_HOURS_ACTIVE_KEY = "happy_hours_active"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the EPEX and Happy Hours binary sensors."""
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
                device_info=runtime_data.households[ban].ban_device_info,
            )
            for ban in bans
        )

    entry.async_on_unload(
        runtime_data.async_add_epex_entities(_async_add_tomorrow_available_sensors)
    )
    _async_setup_happy_hours_sensors(hass, entry, async_add_entities)


@callback
def _async_setup_happy_hours_sensors(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add and remove the Happy Hours binary sensors as households enroll and leave."""
    runtime_data = entry.runtime_data

    @callback
    def _async_add_happy_hours_sensors(bans: list[str]) -> None:
        """Add the Happy Hours active binary sensors for the given households."""
        async_add_entities(
            EngieBeHappyHoursActiveSensor(
                runtime_data.households[ban].happy_hours,
                device_info=runtime_data.households[ban].ban_device_info,
            )
            for ban in bans
        )

    entry.async_on_unload(
        runtime_data.async_add_happy_hours_entities(
            er.async_get(hass),
            Platform.BINARY_SENSOR,
            (_HAPPY_HOURS_ACTIVE_KEY,),
            _async_add_happy_hours_sensors,
        )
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
    CoordinatorEntity[EngieBeHappyHoursCoordinator], BinarySensorEntity
):
    """Binary sensor that is on while a Happy Hours window runs."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True
    _attr_translation_key = _HAPPY_HOURS_ACTIVE_KEY

    def __init__(
        self,
        coordinator: EngieBeHappyHoursCoordinator,
        *,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the Happy Hours active binary sensor."""
        super().__init__(coordinator)
        self._attr_device_info = device_info
        self._attr_unique_id = coordinator.unique_id(_HAPPY_HOURS_ACTIVE_KEY)

    @property
    @override
    def is_on(self) -> bool:
        """Return True while a Happy Hours window runs."""
        return self.coordinator.data.event.is_active(dt_util.utcnow())
