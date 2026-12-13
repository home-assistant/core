"""Support for Bizkaibus, Biscay (Basque Country, Spain) Bus service."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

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
    if result["type"] is FlowResultType.ABORT and result["reason"] not in {
        "already_configured",
        "import_updated",
    }:
        stop_id = config[OLD_CONF_STOP_ID]
        line_id = config[OLD_CONF_ROUTE_ID]
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_{stop_id}_{line_id}",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"deprecated_yaml_import_issue_{result['reason']}",
            translation_placeholders={"stop_id": stop_id, "line_id": line_id},
        )
        # The shared issue tells users to remove all YAML, which would drop this one.
        ir.async_delete_issue(hass, HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}")
        return

    ir.async_delete_issue(
        hass,
        DOMAIN,
        f"deprecated_yaml_import_issue_{config[OLD_CONF_STOP_ID]}_{config[OLD_CONF_ROUTE_ID]}",
    )

    # Each YAML sensor imports on its own, so another one may already have failed.
    if any(
        issue.active
        and issue.domain == DOMAIN
        and issue.issue_id.startswith("deprecated_yaml_import_issue_")
        for issue in ir.async_get(hass).issues.values()
    ):
        return

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2027.7.0",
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

    sensors = [
        BizkaibusSensor(
            coordinator=coordinator,
            entity_description=BizkaibusSensorEntityDescription(
                key="nearest_arrival",
                translation_key="nearest_arrival",
                native_unit_of_measurement=UnitOfTime.MINUTES,
                value_fn=lambda x: x.nearest_arrival,
            ),
            line_id=line,
            line_name=lines[line],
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
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)

        self.line_id = line_id

        self._attr_name = f"{line_id} {line_name}"
        self.entity_description = entity_description
        self._attr_unique_id = f"{coordinator.config_entry.data[CONF_STOP_ID]}_{line_id}_{entity_description.key}"
        unique_id = f"{coordinator.config_entry.data[CONF_STOP_ID]}"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def _arrival(self) -> ArrivalData | None:
        """Return the arrival data of this line."""
        return next(
            (item for item in self.coordinator.data if item.bus_id == self.line_id),
            None,
        )

    @property
    @override
    def native_value(self) -> StateType | None:
        """Return the state of the sensor."""
        if (arrival := self._arrival) is None:
            return None
        return self.entity_description.value_fn(arrival)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the sensor."""
        if (arrival := self._arrival) is None:
            return {}
        return {"next_arrival": arrival.next_arrival}
