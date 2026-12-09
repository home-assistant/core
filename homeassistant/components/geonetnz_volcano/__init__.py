"""The GeoNet NZ Volcano integration."""

from datetime import datetime
import logging

from aio_geojson_geonetnz_volcano import GeonetnzVolcanoFeedManager
import probatio

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_SCAN_INTERVAL,
    CONF_UNIT_SYSTEM,
    UnitOfLength,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.helpers import aiohttp_client, config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.unit_conversion import DistanceConverter
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .const import (
    DEFAULT_RADIUS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    IMPERIAL_UNITS,
    PLATFORMS,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Optional(CONF_LATITUDE): cv.latitude,
                probatio.Optional(CONF_LONGITUDE): cv.longitude,
                probatio.Optional(CONF_RADIUS, default=50): probatio.Coerce(float),
                probatio.Optional(
                    CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
                ): cv.time_period,
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)

type GeonetnzVolcanoConfigEntry = ConfigEntry[GeonetnzVolcanoFeedEntityManager]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the GeoNet NZ Volcano component."""
    if DOMAIN not in config:
        return True
    async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2027.6.0",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": "GeoNet NZ Volcano",
        },
    )
    conf = config[DOMAIN]

    hass.async_create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data={
                CONF_LOCATION: {
                    CONF_LATITUDE: conf.get(CONF_LATITUDE, hass.config.latitude),
                    CONF_LONGITUDE: conf.get(CONF_LONGITUDE, hass.config.longitude),
                    CONF_RADIUS: (
                        DistanceConverter.convert(
                            conf[CONF_RADIUS],
                            UnitOfLength.MILES
                            if hass.config.units is US_CUSTOMARY_SYSTEM
                            else UnitOfLength.KILOMETERS,
                            UnitOfLength.METERS,
                        )
                        if conf[CONF_RADIUS] != 50
                        else DEFAULT_RADIUS
                    ),
                }
            },
        )
    )

    return True


async def async_setup_entry(
    hass: HomeAssistant, config_entry: GeonetnzVolcanoConfigEntry
) -> None:
    """Set up the GeoNet NZ Volcano component as config entry."""
    # Create feed entity manager for all platforms.
    manager = GeonetnzVolcanoFeedEntityManager(hass, config_entry)
    config_entry.runtime_data = manager
    _LOGGER.debug("Feed entity manager added for %s", config_entry.entry_id)
    await manager.async_init()


async def async_unload_entry(
    hass: HomeAssistant, entry: GeonetnzVolcanoConfigEntry
) -> None:
    """Unload an GeoNet NZ Volcano component config entry."""
    await entry.runtime_data.async_stop()
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


class GeonetnzVolcanoFeedEntityManager:
    """Feed Entity Manager for GeoNet NZ Volcano feed."""

    def __init__(self, hass, config_entry):
        """Initialize the Feed Entity Manager."""
        self._hass = hass
        self._config_entry = config_entry
        coordinates = (
            config_entry.data[CONF_LOCATION][CONF_LATITUDE],
            config_entry.data[CONF_LOCATION][CONF_LONGITUDE],
        )
        websession = aiohttp_client.async_get_clientsession(hass)
        self._feed_manager = GeonetnzVolcanoFeedManager(
            websession,
            self._generate_entity,
            self._update_entity,
            self._remove_entity,
            coordinates,
            filter_radius=config_entry.data[CONF_LOCATION][CONF_RADIUS] / 1000,
        )
        self._config_entry_id = config_entry.entry_id
        self._unit_system = config_entry.data[CONF_UNIT_SYSTEM]
        self._track_time_remove_callback = None
        self.listeners = []

    async def async_init(self):
        """Schedule initial and regular updates based on configured time interval."""

        await self._hass.config_entries.async_forward_entry_setups(
            self._config_entry, PLATFORMS
        )

        async def update(event_time):
            """Update."""
            await self.async_update()

        # Trigger updates at regular intervals.
        self._track_time_remove_callback = async_track_time_interval(
            self._hass, update, DEFAULT_SCAN_INTERVAL
        )

        _LOGGER.debug("Feed entity manager initialized")

    async def async_update(self):
        """Refresh data."""
        await self._feed_manager.update()
        _LOGGER.debug("Feed entity manager updated")

    async def async_stop(self):
        """Stop this feed entity manager from refreshing."""
        for unsub_dispatcher in self.listeners:
            unsub_dispatcher()
        self.listeners = []
        if self._track_time_remove_callback:
            self._track_time_remove_callback()
        _LOGGER.debug("Feed entity manager stopped")

    @callback
    def async_event_new_entity(self):
        """Return manager specific event to signal new entity."""
        return f"geonetnz_volcano_new_sensor_{self._config_entry_id}"

    def get_entry(self, external_id):
        """Get feed entry by external id."""
        return self._feed_manager.feed_entries.get(external_id)

    def last_update(self) -> datetime | None:
        """Return the last update of this feed."""
        return self._feed_manager.last_update

    def last_update_successful(self) -> datetime | None:
        """Return the last successful update of this feed."""
        return self._feed_manager.last_update_successful

    async def _generate_entity(self, external_id):
        """Generate new entity."""
        async_dispatcher_send(
            self._hass,
            self.async_event_new_entity(),
            self,
            external_id,
            self._unit_system,
        )

    async def _update_entity(self, external_id):
        """Update entity."""
        async_dispatcher_send(self._hass, f"geonetnz_volcano_update_{external_id}")

    async def _remove_entity(self, external_id):
        """Ignore removing entity."""


async def async_migrate_entry(
    hass: HomeAssistant, entry: GeonetnzVolcanoConfigEntry
) -> None:
    """Migrate entry."""

    if entry.version < 2:
        data = dict(entry.data)
        radius = (
            DistanceConverter.convert(
                data.pop(CONF_RADIUS),
                UnitOfLength.MILES
                if data[CONF_UNIT_SYSTEM] == IMPERIAL_UNITS
                else UnitOfLength.KILOMETERS,
                UnitOfLength.METERS,
            )
            if CONF_RADIUS in data
            else DEFAULT_RADIUS
        )

        lon = data.pop(CONF_LONGITUDE)
        lat = data.pop(CONF_LATITUDE)

        data[CONF_LOCATION] = {
            CONF_LONGITUDE: lon,
            CONF_LATITUDE: lat,
            CONF_RADIUS: radius,
        }
        hass.config_entries.async_update_entry(
            entry, data=data, unique_id=f"{lat}, {lon}", version=2
        )
