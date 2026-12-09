"""Support for AdGuard Home sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import (
    AdGuardConfigEntry,
    AdGuardHomeStateCoordinator,
    AdGuardHomeStatistics,
    AdGuardHomeStatisticsCoordinator,
)
from .entity import AdGuardHomeEntity

PARALLEL_UPDATES = 0

# AdGuard Home reports how long a pause still lasts, so every poll places its
# end a little differently. A change smaller than this is that jitter.
PROTECTION_RESUMES_TOLERANCE = timedelta(seconds=5)


@dataclass(frozen=True, kw_only=True)
class AdGuardHomeEntityDescription(SensorEntityDescription):
    """Describes AdGuard Home sensor entity."""

    value_fn: Callable[[AdGuardHomeStatistics], int | float]


SENSORS: tuple[AdGuardHomeEntityDescription, ...] = (
    AdGuardHomeEntityDescription(
        key="dns_queries",
        translation_key="dns_queries",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="queries",
        value_fn=lambda data: data.stats.dns_queries,
    ),
    AdGuardHomeEntityDescription(
        key="blocked_filtering",
        translation_key="dns_queries_blocked",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="queries",
        value_fn=lambda data: data.stats.blocked_filtering,
    ),
    AdGuardHomeEntityDescription(
        key="blocked_percentage",
        translation_key="dns_queries_blocked_ratio",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=2,
        value_fn=lambda data: data.stats.blocked_percentage,
    ),
    AdGuardHomeEntityDescription(
        key="blocked_parental",
        translation_key="parental_control_blocked",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="requests",
        value_fn=lambda data: data.stats.blocked_parental,
    ),
    AdGuardHomeEntityDescription(
        key="blocked_safebrowsing",
        translation_key="safe_browsing_blocked",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="requests",
        value_fn=lambda data: data.stats.blocked_safebrowsing,
    ),
    AdGuardHomeEntityDescription(
        key="enforced_safesearch",
        translation_key="safe_searches_enforced",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="requests",
        value_fn=lambda data: data.stats.enforced_safesearch,
    ),
    AdGuardHomeEntityDescription(
        key="average_speed",
        translation_key="average_processing_speed",
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        suggested_display_precision=2,
        value_fn=lambda data: (
            data.stats.avg_processing_time / timedelta(milliseconds=1)
        ),
    ),
    AdGuardHomeEntityDescription(
        key="rules_count",
        translation_key="rules_count",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="rules",
        value_fn=lambda data: sum(
            blocklist.rules_count for blocklist in data.blocklists
        ),
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AdGuardConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AdGuard Home sensor based on a config entry."""
    coordinator = entry.runtime_data.statistics

    entities: list[SensorEntity] = [
        AdGuardHomeSensor(coordinator, description) for description in SENSORS
    ]
    entities.append(AdGuardHomeProtectionResumesSensor(entry.runtime_data.state))
    async_add_entities(entities)


class AdGuardHomeSensor(
    AdGuardHomeEntity[AdGuardHomeStatisticsCoordinator], SensorEntity
):
    """Defines a AdGuard Home sensor."""

    entity_description: AdGuardHomeEntityDescription

    def __init__(
        self,
        coordinator: AdGuardHomeStatisticsCoordinator,
        description: AdGuardHomeEntityDescription,
    ) -> None:
        """Initialize AdGuard Home sensor."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"

    @property
    @override
    def native_value(self) -> int | float:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)


class AdGuardHomeProtectionResumesSensor(
    AdGuardHomeEntity[AdGuardHomeStateCoordinator], SensorEntity
):
    """Defines the sensor for when paused protection resumes."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "protection_resumes"

    def __init__(self, coordinator: AdGuardHomeStateCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_protection_resumes"
        self._attr_native_value = self._resumes_at()

    def _resumes_at(self) -> datetime | None:
        """Return when protection resumes, or None while it is not paused."""
        status = self.coordinator.data.status
        if status.protection_enabled or status.protection_resumes_in is None:
            return None

        resumes_at = dt_util.utcnow() + status.protection_resumes_in
        previous = self._attr_native_value
        if (
            isinstance(previous, datetime)
            and abs(resumes_at - previous) < PROTECTION_RESUMES_TOLERANCE
        ):
            return previous
        return resumes_at

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._attr_native_value = self._resumes_at()
        super()._handle_coordinator_update()
