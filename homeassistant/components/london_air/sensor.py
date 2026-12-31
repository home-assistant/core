"""Sensor for checking the status of London air."""

import logging
from typing import Any, override

import probatio
from pylondonair import NO_SPECIES_DATA, Site

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    AUTHORITIES,
    CONF_LOCATIONS,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    INTEGRATION_TITLE,
)
from .coordinator import LondonAirConfigEntry, LondonAirCoordinator
from .entity import SitePollutantEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

BREAKS_IN_HA_VERSION = "2027.6.0"

MANUFACTURER = "Imperial College London"

AIR_QUALITY_BANDS = ["Low", "Moderate", "High", "Very high"]

BAND_STATE_MAP = {
    "Low": "low",
    "Moderate": "moderate",
    "High": "high",
    "Very high": "very_high",
}

KNOWN_POLLUTANT_CODES = {"NO2", "PM10", "PM25", "O3", "SO2", "CO"}

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Optional(CONF_LOCATIONS, default=AUTHORITIES): probatio.All(
            probatio.EnsureList(), [probatio.In(AUTHORITIES)]
        )
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the London Air sensor platform from YAML."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=config
    )
    if result["type"] is FlowResultType.ABORT:
        if (reason := result["reason"]) == "single_instance_allowed":
            # Additional YAML blocks abort as single-instance; merge their locations.
            # The entry may not be migrated to v2 yet (YAML and config entry setup
            # run concurrently), so read/write the field for its version.
            entry = hass.config_entries.async_entries(DOMAIN)[0]
            migrated = entry.version >= CONFIG_ENTRY_VERSION
            if migrated:
                existing = entry.options[CONF_LOCATIONS]
            else:
                existing = entry.data[CONF_LOCATIONS]
            additional = [loc for loc in config[CONF_LOCATIONS] if loc not in existing]
            if additional:
                if migrated:
                    hass.config_entries.async_update_entry(
                        entry,
                        options={
                            **entry.options,
                            CONF_LOCATIONS: existing + additional,
                        },
                    )
                else:
                    hass.config_entries.async_update_entry(
                        entry,
                        data={**entry.data, CONF_LOCATIONS: existing + additional},
                    )
                await hass.config_entries.async_reload(entry.entry_id)
        else:
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"deprecated_yaml_import_issue_{reason}",
                breaks_in_ha_version=BREAKS_IN_HA_VERSION,
                is_fixable=False,
                issue_domain=DOMAIN,
                severity=ir.IssueSeverity.WARNING,
                translation_key="deprecated_yaml_import_issue",
                translation_placeholders={
                    "domain": DOMAIN,
                    "integration_title": INTEGRATION_TITLE,
                },
            )
            return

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


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LondonAirConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up London Air sensors from a config entry."""
    coordinator = entry.runtime_data
    # Add the borough sensors first so their devices are registered before
    # the site sensors resolve them as their parent.
    async_add_entities(
        [AirSensor(coordinator, name) for name in entry.options[CONF_LOCATIONS]]
    )
    entities: list[SensorEntity] = []
    for name in entry.options[CONF_LOCATIONS]:
        authority = coordinator.data.authorities.get(name)
        if authority is None:
            continue
        for site in authority.sites:
            for pollutant in site.pollutants:
                entities.append(
                    SiteIndexSensor(
                        coordinator,
                        name,
                        site.site_code,
                        site.site_name,
                        pollutant.code,
                    )
                )
                entities.append(
                    SiteBandSensor(
                        coordinator,
                        name,
                        site.site_code,
                        site.site_name,
                        pollutant.code,
                    )
                )
    async_add_entities(entities)
    setup_site_discovery(hass, entry, coordinator, async_add_entities)


class AirSensor(CoordinatorEntity[LondonAirCoordinator], SensorEntity):
    """Single authority air sensor."""

    _attr_has_entity_name = True
    _attr_translation_key = "air_quality"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = AIR_QUALITY_BANDS

    def __init__(self, coordinator: LondonAirCoordinator, name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._key = name
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, name)},
            manufacturer=MANUFACTURER,
            name=name,
        )
        self._attr_unique_id = name

    @property
    @override
    def native_value(self) -> str | None:
        """Return the current air quality status."""
        authority = self.coordinator.data.authorities.get(self._key)
        if authority is None:
            return None
        return authority.status or None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return other details about the sensor state."""
        authority = self.coordinator.data.authorities.get(self._key)
        sites = authority.sites if authority is not None else ()
        site_data = [_site_to_dict(site) for site in sites]
        return {
            "updated": (
                sites[0].updated.strftime("%Y-%m-%d %H:%M:%S") if sites else None
            ),
            "sites": len(site_data),
            "data": site_data,
        }


def _site_to_dict(site: Site) -> dict[str, Any]:
    """Convert a library site into the attribute dict format."""
    pollutants: list[dict[str, str] | str] = [
        {
            "description": pollutant.description,
            "code": pollutant.code,
            "quality": pollutant.quality,
            "index": pollutant.index,
            "summary": pollutant.summary,
        }
        for pollutant in site.pollutants
    ]
    if not pollutants:
        pollutants = [NO_SPECIES_DATA]
    return {
        "updated": site.updated.strftime("%Y-%m-%d %H:%M:%S"),
        "latitude": site.latitude,
        "longitude": site.longitude,
        "site_code": site.site_code,
        "site_name": site.site_name,
        "site_type": site.site_type,
        "pollutants": pollutants,
        "pollutants_status": site.status,
        "number_of_pollutants": site.number_of_pollutants,
    }


class SiteIndexSensor(SitePollutantEntity, SensorEntity):
    """Numeric air quality index for a single pollutant at a monitoring site."""

    _attr_device_class = SensorDeviceClass.AQI
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: LondonAirCoordinator,
        name: str,
        site_code: str,
        site_name: str,
        code: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, name, site_code, site_name, code)
        self._attr_unique_id = f"{name}_{site_code}_{code}"
        if code in KNOWN_POLLUTANT_CODES:
            self._attr_translation_key = code.lower()
        else:
            self._attr_translation_key = "unknown"
            self._attr_translation_placeholders = {"code": code}

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current air quality index."""
        pollutant = self.coordinator.find_pollutant(
            self._name, self._site_code, self._code
        )
        if pollutant is None or not pollutant.index:
            return None
        try:
            return float(pollutant.index)
        except ValueError:
            return None


class SiteBandSensor(SitePollutantEntity, SensorEntity):
    """Air quality band for a single pollutant at a monitoring site."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(BAND_STATE_MAP.values())

    def __init__(
        self,
        coordinator: LondonAirCoordinator,
        name: str,
        site_code: str,
        site_name: str,
        code: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, name, site_code, site_name, code)
        self._attr_unique_id = f"{name}_{site_code}_{code}_band"
        if code in KNOWN_POLLUTANT_CODES:
            self._attr_translation_key = f"{code.lower()}_band"
        else:
            self._attr_translation_key = "unknown_band"
            self._attr_translation_placeholders = {"code": code}

    @property
    @override
    def native_value(self) -> str | None:
        """Return the current air quality band."""
        pollutant = self.coordinator.find_pollutant(
            self._name, self._site_code, self._code
        )
        if pollutant is None:
            return None
        return BAND_STATE_MAP.get(pollutant.quality)


@callback
def setup_site_discovery(
    hass: HomeAssistant,
    entry: LondonAirConfigEntry,
    coordinator: LondonAirCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add and remove site sensors as pollutants appear and disappear."""
    known_pollutants: set[tuple[str, str, str]] = set()
    known_sites: set[tuple[str, str]] = set()
    logged_unknown_codes: set[str] = set()

    def _current_state() -> tuple[
        set[tuple[str, str, str]], set[tuple[str, str]], dict[tuple[str, str], str]
    ]:
        """Return the current pollutants, sites, and site names."""
        pollutants: set[tuple[str, str, str]] = set()
        sites: set[tuple[str, str]] = set()
        site_names: dict[tuple[str, str], str] = {}
        for name in entry.options[CONF_LOCATIONS]:
            authority = coordinator.data.authorities.get(name)
            if authority is None:
                continue
            for site in authority.sites:
                site_key = (name, site.site_code)
                site_names[site_key] = site.site_name
                if site.pollutants:
                    sites.add(site_key)
                for pollutant in site.pollutants:
                    pollutants.add((name, site.site_code, pollutant.code))
        return pollutants, sites, site_names

    def _log_unknown_codes(pollutants: set[tuple[str, str, str]]) -> None:
        """Log a warning for pollutant codes without a known name."""
        for name, site_code, code in pollutants:
            if code not in KNOWN_POLLUTANT_CODES and code not in logged_unknown_codes:
                logged_unknown_codes.add(code)
                _LOGGER.warning(
                    "Unknown pollutant code '%s' reported by site %s (%s). "
                    "Please report this at https://github.com/home-assistant/core/issues "
                    "so a name can be added",
                    code,
                    site_code,
                    name,
                )

    known_pollutants, known_sites, _ = _current_state()
    _log_unknown_codes(known_pollutants)
    _reconcile_stale_site_entities(hass, entry, known_pollutants, known_sites)

    @callback
    def _sync_site_sensors() -> None:
        """Add sensors for new pollutants and remove sensors for gone ones."""
        nonlocal known_pollutants, known_sites
        current_pollutants, current_sites, current_site_names = _current_state()
        _log_unknown_codes(current_pollutants)
        new_pollutants = current_pollutants - known_pollutants
        if new_pollutants:
            device_registry = dr.async_get(hass)
            entities: list[SensorEntity] = []
            for name, site_code, code in new_pollutants:
                if (
                    device_registry.async_get_device_by_identifier(
                        (DOMAIN, name), config_entry_id=entry.entry_id
                    )
                    is None
                ):
                    # Not retried until the code reappears or the entry reloads.
                    continue
                site_name = current_site_names.get((name, site_code), site_code)
                entities.append(
                    SiteIndexSensor(coordinator, name, site_code, site_name, code)
                )
                entities.append(
                    SiteBandSensor(coordinator, name, site_code, site_name, code)
                )
            if entities:
                async_add_entities(entities)
        for name, site_code, code in known_pollutants - current_pollutants:
            _remove_site_sensors(hass, entry, name, site_code, code)
        for name, site_code in known_sites - current_sites:
            _remove_site_device(hass, entry, name, site_code)
        known_pollutants = current_pollutants
        known_sites = current_sites

    entry.async_on_unload(coordinator.async_add_listener(_sync_site_sensors))


def _remove_site_sensors(
    hass: HomeAssistant,
    entry: LondonAirConfigEntry,
    name: str,
    site_code: str,
    code: str,
) -> None:
    """Remove the index and band sensors for a pollutant."""
    entity_registry = er.async_get(hass)
    for unique_id in (
        f"{name}_{site_code}_{code}",
        f"{name}_{site_code}_{code}_band",
    ):
        if (
            entity_id := entity_registry.async_get_entity_id(
                SENSOR_DOMAIN, DOMAIN, unique_id
            )
        ) is not None:
            entity_registry.async_remove(entity_id)


def _remove_site_device(
    hass: HomeAssistant,
    entry: LondonAirConfigEntry,
    name: str,
    site_code: str,
) -> None:
    """Remove the site device if it no longer has any pollutants."""
    device_registry = dr.async_get(hass)
    child_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, f"{name}_{site_code}"), config_entry_id=entry.entry_id
    )
    if child_device is not None:
        device_registry.async_remove_device(child_device.id)


def _reconcile_stale_site_entities(
    hass: HomeAssistant,
    entry: LondonAirConfigEntry,
    pollutants: set[tuple[str, str, str]],
    sites: set[tuple[str, str]],
) -> None:
    """Remove site sensors and devices that are no longer in the data."""
    expected_unique_ids = {
        f"{name}_{site_code}_{code}{suffix}"
        for name, site_code, code in pollutants
        for suffix in ("", "_band")
    } | set(entry.options[CONF_LOCATIONS])
    entity_registry = er.async_get(hass)
    stale_entity_ids = [
        entity_entry.entity_id
        for entity_entry in er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        )
        if (
            entity_entry.domain == SENSOR_DOMAIN
            and entity_entry.platform == DOMAIN
            and entity_entry.unique_id not in expected_unique_ids
        )
    ]
    for entity_id in stale_entity_ids:
        entity_registry.async_remove(entity_id)
    expected_identifiers = {f"{name}_{site_code}" for name, site_code in sites} | set(
        entry.options[CONF_LOCATIONS]
    )
    device_registry = dr.async_get(hass)
    stale_device_ids = [
        device_entry.id
        for device_entry in dr.async_child_entries_for_config_entry(
            device_registry, entry.entry_id
        )
        if not any(
            identifier in expected_identifiers
            for domain, identifier in device_entry.identifiers
            if domain == DOMAIN
        )
    ]
    for device_id in stale_device_ids:
        device_registry.async_remove_device(device_id)
