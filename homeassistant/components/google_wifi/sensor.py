"""Support for retrieving status info from Google Wifi/OnHub routers."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import override

from googlewifiapi import GoogleWifiStatus
import probatio

from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import (
    CONF_ENTITY_NAMESPACE,
    CONF_HOST,
    CONF_MONITORED_CONDITIONS,
    CONF_NAME,
    UnitOfTime,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import GoogleWifiConfigEntry
from .const import (
    ATTR_CURRENT_VERSION,
    ATTR_LAST_RESTART,
    ATTR_LOCAL_IP,
    ATTR_NEW_VERSION,
    ATTR_STATUS,
    ATTR_UPTIME,
    DEFAULT_HOST,
    DEFAULT_NAME,
    DOMAIN,
)
from .coordinator import GoogleWifiCoordinator

# Speakers report groupRole "none" and have no WAN address. Root and leaf
# radios keep the local IP sensor even when the address is temporarily missing.
_WAN_CAPABLE_ROLES = frozenset({"leaf", "root"})


@dataclass(frozen=True, kw_only=True)
class GoogleWifiSensorEntityDescription(SensorEntityDescription):
    """Describes GoogleWifi sensor entity."""

    value_fn: Callable[[GoogleWifiStatus], bool | datetime | float | str | None]
    supported_fn: Callable[[GoogleWifiStatus], bool] = lambda _: True


SENSOR_TYPES: tuple[GoogleWifiSensorEntityDescription, ...] = (
    GoogleWifiSensorEntityDescription(
        key=ATTR_CURRENT_VERSION,
        icon="mdi:checkbox-marked-circle-outline",
        value_fn=lambda status: status.software.software_version,
    ),
    GoogleWifiSensorEntityDescription(
        key=ATTR_NEW_VERSION,
        icon="mdi:update",
        value_fn=lambda status: (
            "Latest"
            if status.software.update_new_version == "0.0.0.0"
            else status.software.update_new_version
        ),
    ),
    # deprecated: The uptime sensor is deprecated and will be removed in 2027.4.0. Use last_restart instead.
    GoogleWifiSensorEntityDescription(
        key=ATTR_UPTIME,
        native_unit_of_measurement=UnitOfTime.DAYS,
        icon="mdi:timelapse",
        value_fn=lambda status: round(status.system.uptime / (3600 * 24), 2),
    ),
    GoogleWifiSensorEntityDescription(
        key=ATTR_LAST_RESTART,
        icon="mdi:restart",
        value_fn=lambda status: status.system.last_restart,
    ),
    GoogleWifiSensorEntityDescription(
        key=ATTR_LOCAL_IP,
        icon="mdi:access-point-network",
        value_fn=lambda status: (
            str(status.wan.local_ip_address)
            if status.wan.online and status.wan.local_ip_address is not None
            else None
        ),
        supported_fn=lambda status: status.system.group_role in _WAN_CAPABLE_ROLES,
    ),
    GoogleWifiSensorEntityDescription(
        key=ATTR_STATUS,
        icon="mdi:google",
        value_fn=lambda status: "Online" if status.wan.online else "Offline",
    ),
)

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Optional(CONF_HOST, default=DEFAULT_HOST): cv.string,
        # Kept so existing YAML still imports. The value is ignored.
        probatio.Optional(CONF_MONITORED_CONDITIONS): probatio.EnsureList(),
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
    }
)


async def async_setup_entry(
    _: HomeAssistant,
    entry: GoogleWifiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Google Wifi sensors."""
    coordinator = entry.runtime_data

    async_add_entities(
        GoogleWifiSensor(coordinator, description)
        for description in SENSOR_TYPES
        if description.supported_fn(coordinator.data)
    )


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    _: AddEntitiesCallback,
    _discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Migrate YAML sensor platform configuration to a config entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=dict(config)
    )
    if (
        result.get("type") is FlowResultType.ABORT
        and result["reason"] != "already_configured"
    ):
        reason = result["reason"]
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_{reason}",
            breaks_in_ha_version="2027.6.0",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"deprecated_yaml_import_issue_{reason}",
            translation_placeholders={
                "domain": DOMAIN,
                "integration_title": "Google Wifi",
            },
        )
        return

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2027.6.0",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={"domain": DOMAIN, "integration_title": "Google Wifi"},
    )


class GoogleWifiSensor(CoordinatorEntity[GoogleWifiCoordinator], SensorEntity):
    """Representation of a Google Wifi sensor."""

    # pyrefly: ignore[bad-override-mutable-attribute]
    entity_description: GoogleWifiSensorEntityDescription

    def __init__(
        self,
        coordinator: GoogleWifiCoordinator,
        description: GoogleWifiSensorEntityDescription,
    ) -> None:
        """Initialize a Google Wifi sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_name = (
            f"{coordinator.config_entry.title} "
            f"{description.key.replace('_', ' ').title()}"
        )
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{description.key}"

    @property
    @override
    def suggested_object_id(self) -> str | None:
        """Return the entity id, including a legacy YAML namespace."""
        if namespace := self.coordinator.config_entry.data.get(CONF_ENTITY_NAMESPACE):
            return (
                f"{namespace} {self.coordinator.config_entry.title}_"
                f"{self.entity_description.key}"
            )
        return super().suggested_object_id

    @property
    @override
    def available(self) -> bool:
        """Check if the entity is available."""
        return super().available and self.coordinator.data is not None

    @property
    @override
    def native_value(self) -> bool | datetime | float | str | None:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)
