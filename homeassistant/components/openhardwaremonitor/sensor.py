"""Support for Open Hardware Monitor Sensor Platform."""

from datetime import timedelta
import logging
from typing import override

import probatio
from pyopenhwmon import OHMClient, OHMError, Sensor

from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import Throttle

from .const import DEFAULT_PORT, DOMAIN, INTEGRATION_TITLE, REQUEST_TIMEOUT

type OpenHardwareMonitorConfigEntry = ConfigEntry[OpenHardwareMonitorData]

BREAKS_IN_HA_VERSION = "2027.7.0"

_LOGGER = logging.getLogger(__name__)

STATE_MIN_VALUE = "minimal_value"
STATE_MAX_VALUE = "maximum_value"

MIN_TIME_BETWEEN_UPDATES = timedelta(seconds=15)
SCAN_INTERVAL = timedelta(seconds=30)

PARALLEL_UPDATES = 1

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Optional(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
    }
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpenHardwareMonitorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Open Hardware Monitor sensors from a config entry."""
    async_add_entities(entry.runtime_data.devices)


def _has_active_import_issue(hass: HomeAssistant) -> bool:
    """Return True if any YAML import failure issue is active."""
    return any(
        issue.active
        and issue.domain == DOMAIN
        and issue.issue_id.startswith("deprecated_yaml_import_issue_")
        for issue in ir.async_get(hass).issues.values()
    )


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    _: AddEntitiesCallback,
    _discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Migrate YAML sensor platform configuration to a config entry."""
    # YAML blocks import concurrently; only publish the shared removal repair
    # once every block has finished so a slow failure cannot be masked.
    # pylint: disable=home-assistant-use-runtime-data
    state = hass.data.setdefault(DOMAIN, {})
    state["pending_imports"] = state.get("pending_imports", 0) + 1
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=config
        )
        if result["type"] is FlowResultType.ABORT and result["reason"] not in (
            "already_configured",
            "already_in_progress",
        ):
            reason = result["reason"]
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"deprecated_yaml_import_issue_{reason}",
                breaks_in_ha_version=BREAKS_IN_HA_VERSION,
                is_fixable=False,
                issue_domain=DOMAIN,
                severity=ir.IssueSeverity.WARNING,
                translation_key=f"deprecated_yaml_import_issue_{reason}",
                translation_placeholders={
                    "domain": DOMAIN,
                    "integration_title": INTEGRATION_TITLE,
                },
            )
            # The shared issue advises removing all YAML, which would drop this one.
            ir.async_delete_issue(
                hass, HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
            )
    finally:
        state["pending_imports"] -= 1
        if state["pending_imports"] == 0 and not _has_active_import_issue(hass):
            ir.async_create_issue(
                hass,
                HOMEASSISTANT_DOMAIN,
                f"deprecated_yaml_{DOMAIN}",
                breaks_in_ha_version=BREAKS_IN_HA_VERSION,
                is_fixable=False,
                issue_domain=DOMAIN,
                severity=ir.IssueSeverity.WARNING,
                translation_key="deprecated_yaml",
                translation_placeholders={
                    "domain": DOMAIN,
                    "integration_title": INTEGRATION_TITLE,
                },
            )


class OpenHardwareMonitorDevice(SensorEntity):
    """Device used to display information from OpenHardwareMonitor."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, data: OpenHardwareMonitorData, sensor: Sensor) -> None:
        """Initialize an OpenHardwareMonitor sensor."""
        self._data = data
        self._path = sensor.path
        self._attr_name = " ".join(sensor.name_path)
        self._apply_sensor(sensor)

    def _apply_sensor(self, sensor: Sensor | None) -> None:
        """Apply the latest sensor reading to the entity."""
        if sensor is None:
            self._attr_native_value = None
            self._attr_native_unit_of_measurement = None
            self._attr_extra_state_attributes = {}
            return
        parts = sensor.name_path
        self._attr_native_value = sensor.value
        self._attr_native_unit_of_measurement = sensor.unit
        self._attr_extra_state_attributes = {
            "name": sensor.name,
            STATE_MIN_VALUE: (
                str(sensor.min_value) if sensor.min_value is not None else None
            ),
            STATE_MAX_VALUE: (
                str(sensor.max_value) if sensor.max_value is not None else None
            ),
            **{f"level_{i}": part for i, part in enumerate(parts[:-1])},
        }

    @property
    @override
    def suggested_object_id(self) -> str | None:
        """Return the entity id, including a legacy YAML namespace."""
        if namespace := self._data.namespace:
            return f"{namespace} {self._attr_name}"
        return super().suggested_object_id

    async def async_update(self) -> None:
        """Update the device from a new data snapshot."""
        await self._data.async_refresh()
        self._apply_sensor(self._data.get_sensor(self._path))


class OpenHardwareMonitorData:
    """Class used to pull data from OHM and create sensors."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        port: int,
        namespace: str | None = None,
    ) -> None:
        """Initialize the Open Hardware Monitor data-handler."""
        self._client = OHMClient(
            host,
            port=port,
            session=async_get_clientsession(hass),
            timeout=REQUEST_TIMEOUT,
        )
        self._sensors: dict[tuple[int, ...], Sensor] = {}
        self.devices: list[OpenHardwareMonitorDevice] = []
        self.namespace = namespace

    async def async_initialize(self) -> None:
        """Fetch initial data and create the sensor entities."""
        await self.async_refresh()
        self.devices = [
            OpenHardwareMonitorDevice(self, sensor) for sensor in self._sensors.values()
        ]

    @Throttle(MIN_TIME_BETWEEN_UPDATES)
    async def async_refresh(self) -> None:
        """Download and parse data from OHM, keeping last-good data on transient errors."""
        try:
            data = await self._client.get_data()
        except OHMError as err:
            if err.transient:
                _LOGGER.debug("Unable to reach Open Hardware Monitor: %s", err)
            else:
                _LOGGER.warning("Open Hardware Monitor error: %s", err)
            if err.transient and self._sensors:
                return
            raise
        self._sensors = {sensor.path: sensor for sensor in data.sensors}

    def get_sensor(self, path: tuple[int, ...]) -> Sensor | None:
        """Return the latest sensor reading for a path."""
        return self._sensors.get(path)
