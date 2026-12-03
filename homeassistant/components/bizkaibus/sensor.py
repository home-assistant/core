"""Support for Bizkaibus, Biscay (Basque Country, Spain) Bus service."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

import probatio

from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import UnitOfTime
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType, StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ATTRIBUTION,
    CONF_LEGACY_ENTITY_IDS,
    CONF_LINE_IDS,
    CONF_LINES,
    CONF_STOP_ID,
    DOMAIN,
    OLD_CONF_NAME,
    OLD_CONF_ROUTE_ID,
    OLD_CONF_STOP_ID,
    OLD_DEFAULT_NAME,
)
from .coordinator import ArrivalData, BizkaibusConfigEntry, BizkaibusUpdateCoordinator

PARALLEL_UPDATES = 0

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(OLD_CONF_STOP_ID): cv.string,
        probatio.Required(OLD_CONF_ROUTE_ID): cv.string,
        probatio.Optional(OLD_CONF_NAME, default=OLD_DEFAULT_NAME): cv.string,
    }
)


@dataclass(kw_only=True, frozen=True)
class BizkaibusSensorEntityDescription(SensorEntityDescription):
    """Describes bizkaibus transport sensor entity."""

    value_fn: Callable[[ArrivalData], StateType]
    icon: str | None = None


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import the legacy YAML configuration as a config entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data=config,
    )
    if result.get("type") is FlowResultType.ABORT and result.get("reason") not in {
        "already_configured",
        "import_updated",
    }:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_{result.get('reason')}",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="deprecated_yaml_import_issue",
        )
        return

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": "Bizkaibus",
        },
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BizkaibusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Bizkaibus public transport sensor."""

    coordinator = config_entry.runtime_data

    lines_ids = config_entry.options.get(CONF_LINE_IDS, [])
    lines = config_entry.options.get(CONF_LINES, {})
    legacy_entity_ids = config_entry.options.get(CONF_LEGACY_ENTITY_IDS, {})

    if not lines:
        async_add_entities([])
        return

    sensors = [
        BizkaibusSensor(
            coordinator=coordinator,
            entity_description=BizkaibusSensorEntityDescription(
                key="nearest_arrival",
                translation_key="nearest_arrival",
                native_unit_of_measurement=UnitOfTime.MINUTES,
                value_fn=lambda x: x.nearest_arrival,
                icon="mdi:bus",
            ),
            line_id=line,
            line_name=lines[line],
            legacy_entity_id=legacy_entity_ids.get(line),
        )
        for line in lines_ids
    ]

    async_add_entities(sensors)


class BizkaibusSensor(CoordinatorEntity[BizkaibusUpdateCoordinator], SensorEntity):
    """The class for handling the data."""

    line_id: str
    entity_description: BizkaibusSensorEntityDescription
    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(
        self,
        coordinator: BizkaibusUpdateCoordinator,
        entity_description: BizkaibusSensorEntityDescription,
        line_id: str,
        line_name: str,
        legacy_entity_id: str | None = None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)

        if not coordinator.config_entry:
            raise ValueError("Config entry data is empty")

        self.line_id = line_id
        self.line_name = line_name

        self._attr_name = f"{self.line_id} {self.line_name}"
        self.entity_description = entity_description
        self._attr_unique_id = f"{coordinator.config_entry.data[CONF_STOP_ID]}_{line_id}_{entity_description.key}"
        self._attr_icon = entity_description.icon
        # Only used on first registration; afterwards the registry keeps the ID
        if legacy_entity_id:
            self.entity_id = legacy_entity_id
        unique_id = f"{coordinator.config_entry.data[CONF_STOP_ID]}"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    @override
    def native_value(self) -> StateType | None:
        """Return the state of the sensor."""
        index = self._find_index_by_bus_id()

        if index is None or index < 0 or index >= len(self.coordinator.data):
            self._attr_extra_state_attributes = {}
            return None

        self._attr_extra_state_attributes = {
            "next_arrival": self.coordinator.data[index].next_arrival or None
        }
        return self.entity_description.value_fn(self.coordinator.data[index])

    def _find_index_by_bus_id(self) -> int | None:
        """Return the index of the element with the given bus_id."""
        if not self.coordinator.config_entry:
            return None

        if not self.coordinator.data:
            return None
        for idx, item in enumerate(self.coordinator.data):
            if getattr(item, "bus_id", None) == self.line_id:
                return idx
        return None

    @property
    @override
    def available(self) -> bool:
        """Return if sensor is available."""
        return (
            self.coordinator.last_update_success and self.coordinator.data is not None
        )
