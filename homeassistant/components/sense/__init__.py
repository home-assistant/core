"""Support for monitoring a Sense energy sensor."""

from dataclasses import dataclass
from datetime import datetime
from functools import partial

from sense_energy import (
    ASyncSenseable,
    SenseAPIException,
    SenseAuthenticationException,
    SenseMFARequiredException,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_TIMEOUT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_utc_time_change

from .const import (
    ACTIVE_UPDATE_RATE,
    DOMAIN,
    PROVISIONAL_IMPORT_MINUTE,
    SENSE_CONNECT_EXCEPTIONS,
    SENSE_TIMEOUT_EXCEPTIONS,
    SENSE_WEBSOCKET_EXCEPTIONS,
    TREND_UPDATE_MINUTES,
)
from .coordinator import SenseRealtimeCoordinator, SenseTrendCoordinator
from .statistics import statistics_store

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]
type SenseConfigEntry = ConfigEntry[SenseData]


@dataclass(kw_only=True, slots=True)
class SenseData:
    """Sense data type."""

    data: ASyncSenseable
    trends: SenseTrendCoordinator
    rt: SenseRealtimeCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: SenseConfigEntry) -> None:
    """Set up Sense from a config entry."""

    entry_data = entry.data
    timeout = entry_data[CONF_TIMEOUT]

    access_token = entry_data.get("access_token", "")
    user_id = entry_data.get("user_id", "")
    device_id = entry_data.get("device_id", "")
    refresh_token = entry_data.get("refresh_token", "")
    monitor_id = entry_data.get("monitor_id", "")

    client_session = async_get_clientsession(hass)

    # Creating the AsyncSenseable object loads
    # ssl certificates which does blocking IO
    gateway = await hass.async_add_executor_job(
        partial(
            ASyncSenseable,
            api_timeout=timeout,
            wss_timeout=timeout,
            client_session=client_session,
        )
    )
    gateway.rate_limit = ACTIVE_UPDATE_RATE

    try:
        gateway.load_auth(access_token, user_id, device_id, refresh_token)
        gateway.set_monitor_id(monitor_id)
        await gateway.get_monitor_data()
    except (SenseAuthenticationException, SenseMFARequiredException) as err:
        raise ConfigEntryAuthFailed(err) from err
    except SENSE_TIMEOUT_EXCEPTIONS as err:
        raise ConfigEntryNotReady(
            str(err) or "Timed out during authentication"
        ) from err
    except SENSE_CONNECT_EXCEPTIONS as err:
        raise ConfigEntryNotReady(str(err)) from err

    try:
        await gateway.fetch_devices()
        await gateway.update_realtime()
    except SENSE_TIMEOUT_EXCEPTIONS as err:
        raise ConfigEntryNotReady(
            str(err) or "Timed out during realtime update"
        ) from err
    except SENSE_WEBSOCKET_EXCEPTIONS as err:
        raise ConfigEntryNotReady(str(err) or "Error during realtime update") from err
    except SenseAPIException as err:
        raise ConfigEntryNotReady(
            str(err) or "API error retrieving realtime data"
        ) from err
    except SenseAuthenticationException as err:
        # We just authenticated, sense_energy also raises this for a 404 while
        # the monitor is reconnecting
        raise ConfigEntryNotReady(
            str(err) or "Monitor not available for realtime data"
        ) from err

    trends_coordinator = SenseTrendCoordinator(hass, entry, gateway)
    realtime_coordinator = SenseRealtimeCoordinator(hass, entry, gateway)

    async def _async_refresh_trends(now: datetime) -> None:
        await trends_coordinator.async_refresh()

    entry.async_on_unload(
        async_track_utc_time_change(
            hass, _async_refresh_trends, minute=TREND_UPDATE_MINUTES, second=0
        )
    )

    async def _async_import_provisional_hour(now: datetime) -> None:
        await trends_coordinator.async_import_provisional_hour()

    entry.async_on_unload(
        async_track_utc_time_change(
            hass,
            _async_import_provisional_hour,
            minute=PROVISIONAL_IMPORT_MINUTE,
            second=0,
        )
    )

    # This can take longer than 60s and we already know
    # sense is online since get_discovered_device_data was
    # successful so we do it later.
    entry.async_create_background_task(
        hass,
        trends_coordinator.async_request_refresh(),
        "sense.trends-coordinator-refresh",
    )
    entry.async_create_background_task(
        hass,
        realtime_coordinator.async_request_refresh(),
        "sense.realtime-coordinator-refresh",
    )

    entry.runtime_data = SenseData(
        data=gateway,
        trends=trends_coordinator,
        rt=realtime_coordinator,
    )

    # Register the monitor device up front so child devices can reference it via
    # via_device_id; child entities are added by concurrently-loaded platforms
    # before any of them registers the monitor device.
    sense_monitor_id = gateway.sense_monitor_id
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        name=f"Sense {sense_monitor_id}",
        identifiers={(DOMAIN, sense_monitor_id)},
        model="Sense",
        manufacturer="Sense Labs, Inc.",
        configuration_url="https://home.sense.com",
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: SenseConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: SenseConfigEntry) -> None:
    """Remove the statistics state of a config entry."""
    await statistics_store(hass, entry.entry_id).async_remove()
