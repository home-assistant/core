"""Support for retrieving status info from Google Wifi/OnHub routers."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, override

from googlewifiapi import GoogleWifiStatus
import probatio

from homeassistant.components.automation import automations_with_entity
from homeassistant.components.script import scripts_with_entity
from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import (
    CONF_HOST,
    CONF_MONITORED_CONDITIONS,
    CONF_NAME,
    Platform,
    UnitOfTime,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    CoreState,
    HomeAssistant,
    callback,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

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
from .entity import GoogleWifiEntity

PARALLEL_UPDATES = 0  # Coordinator fetches the data

_DEPRECATED_REMOVAL_VERSION = "2027.7.0"


@dataclass(frozen=True, kw_only=True)
class GoogleWifiSensorEntityDescription(SensorEntityDescription):
    """Describes GoogleWifi sensor entity."""

    value_fn: Callable[[GoogleWifiStatus], bool | datetime | float | str | None]


SENSOR_TYPES: tuple[GoogleWifiSensorEntityDescription, ...] = (
    # deprecated: The uptime sensor is deprecated and will be removed in 2027.4.0. Use last_restart instead.
    GoogleWifiSensorEntityDescription(
        key=ATTR_UPTIME,
        translation_key=ATTR_UPTIME,
        native_unit_of_measurement=UnitOfTime.DAYS,
        icon="mdi:timelapse",
        value_fn=lambda status: round(status.system.uptime / (3600 * 24), 2),
    ),
    GoogleWifiSensorEntityDescription(
        key=ATTR_LAST_RESTART,
        translation_key=ATTR_LAST_RESTART,
        icon="mdi:restart",
        value_fn=lambda status: status.system.last_restart,
    ),
    GoogleWifiSensorEntityDescription(
        key=ATTR_LOCAL_IP,
        translation_key=ATTR_LOCAL_IP,
        icon="mdi:access-point-network",
        value_fn=lambda status: (
            str(status.wan.local_ip_address) if status.wan.online else None
        ),
    ),
    GoogleWifiSensorEntityDescription(
        key=ATTR_STATUS,
        translation_key=ATTR_STATUS,
        icon="mdi:google",
        value_fn=lambda status: "Online" if status.wan.online else "Offline",
    ),
)

# deprecated: The current_version and new_version sensors are deprecated and will be removed in 2027.7.0. Use the firmware update entity instead.
DEPRECATED_SENSOR_TYPES: tuple[GoogleWifiSensorEntityDescription, ...] = (
    GoogleWifiSensorEntityDescription(
        key=ATTR_CURRENT_VERSION,
        translation_key=ATTR_CURRENT_VERSION,
        icon="mdi:checkbox-marked-circle-outline",
        value_fn=lambda status: status.software.software_version,
    ),
    GoogleWifiSensorEntityDescription(
        key=ATTR_NEW_VERSION,
        translation_key=ATTR_NEW_VERSION,
        icon="mdi:update",
        value_fn=lambda status: (
            "Latest"
            if status.software.update_new_version == "0.0.0.0"
            else status.software.update_new_version
        ),
    ),
)
_DEPRECATED_SENSOR_KEYS = frozenset(
    description.key for description in DEPRECATED_SENSOR_TYPES
)

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Optional(CONF_HOST, default=DEFAULT_HOST): cv.string,
        # Kept so existing YAML still imports. The value is ignored.
        probatio.Optional(CONF_MONITORED_CONDITIONS): probatio.EnsureList(),
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
    }
)


@callback
def _async_check_deprecated_version_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry_id: str,
    key: str,
) -> bool:
    """Return whether a deprecated version sensor should still be created."""
    unique_id = f"{entry_id}_{key}"
    issue_id = f"deprecated_{key}_sensor_{entry_id}"
    entity_id = entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
    if entity_id is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return False

    items = [
        f"- `{item}`"
        for item in (
            *automations_with_entity(hass, entity_id),
            *scripts_with_entity(hass, entity_id),
        )
    ]
    entity_entry = entity_registry.async_get(entity_id)

    if TYPE_CHECKING:
        assert entity_entry is not None

    if (
        entity_entry.disabled_by
        in (er.RegistryEntryDisabler.INTEGRATION, er.RegistryEntryDisabler.USER)
        and not items
    ):
        entity_registry.async_remove(entity_id)
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return False

    placeholders = {"entity_id": entity_id}
    if items:
        placeholders["items"] = "\n".join(items)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        breaks_in_ha_version=_DEPRECATED_REMOVAL_VERSION,
        config_entry_id=entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=(
            "deprecated_version_sensor_used" if items else "deprecated_version_sensor"
        ),
        translation_placeholders=placeholders,
    )
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoogleWifiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Google Wifi sensors."""
    coordinator = entry.runtime_data
    entity_registry = er.async_get(hass)
    starting = hass.state is not CoreState.running
    deferred: list[str] = []

    entities = [
        GoogleWifiSensor(coordinator, description) for description in SENSOR_TYPES
    ]
    for description in DEPRECATED_SENSOR_TYPES:
        if starting:
            create = (
                entity_registry.async_get_entity_id(
                    Platform.SENSOR, DOMAIN, f"{entry.entry_id}_{description.key}"
                )
                is not None
            )
            if create:
                deferred.append(description.key)
        else:
            create = _async_check_deprecated_version_sensor(
                hass, entity_registry, entry.entry_id, description.key
            )
        if create:
            entities.append(GoogleWifiSensor(coordinator, description))

    async_add_entities(entities)

    if deferred:
        # Automations and scripts are only reliably known once Home Assistant has started.
        @callback
        def _async_check_deferred(_: HomeAssistant) -> None:
            for key in deferred:
                _async_check_deprecated_version_sensor(
                    hass, entity_registry, entry.entry_id, key
                )

        entry.async_on_unload(async_at_started(hass, _async_check_deferred))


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
        result["type"] is FlowResultType.ABORT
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


class GoogleWifiSensor(GoogleWifiEntity, SensorEntity):
    """Representation of a Google Wifi sensor."""

    # pyrefly: ignore[bad-override-mutable-attribute]
    entity_description: GoogleWifiSensorEntityDescription

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Handle removal of the entity."""
        # Core does not reload the config entry when an entity is disabled or
        # deleted. It clears the registry entry before a deletion calls this.
        if self.entity_description.key in _DEPRECATED_SENSOR_KEYS and (
            self.registry_entry is None
            or self.registry_entry.disabled_by is er.RegistryEntryDisabler.USER
        ):
            _async_check_deprecated_version_sensor(
                self.hass,
                er.async_get(self.hass),
                self.coordinator.config_entry.entry_id,
                self.entity_description.key,
            )
        await super().async_will_remove_from_hass()

    @property
    @override
    def native_value(self) -> bool | datetime | float | str | None:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)
