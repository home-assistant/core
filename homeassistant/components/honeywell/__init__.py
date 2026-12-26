"""Support for Honeywell (US) Total Connect Comfort climate systems."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from aiohttp.client_exceptions import ClientConnectionError
import aiosomecomfort

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import CONF_COOL_AWAY_TEMPERATURE, CONF_HEAT_AWAY_TEMPERATURE, DOMAIN
from .repairs import async_create_null_cookie_issue, async_delete_null_cookie_issue
from .services import async_setup_services

UPDATE_LOOP_SLEEP_TIME = 5
PLATFORMS = [Platform.CLIMATE, Platform.HUMIDIFIER, Platform.SENSOR, Platform.SWITCH]

MIGRATE_OPTIONS_KEYS = {CONF_COOL_AWAY_TEMPERATURE, CONF_HEAT_AWAY_TEMPERATURE}

DATA_NULL_COOKIE_SINCE: HassKey[dict[str, datetime]] = HassKey(
    f"{DOMAIN}_null_cookie_since"
)
NULL_COOKIE_REPAIR_DELAY = timedelta(minutes=10)
CONNECTION_ERRORS = (
    aiosomecomfort.ConnectionError,
    aiosomecomfort.ConnectionTimeout,
    aiosomecomfort.SomeComfortError,
    ClientConnectionError,
    TimeoutError,
)

type HoneywellConfigEntry = ConfigEntry[HoneywellData]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Honeywell integration."""
    async_setup_services(hass)
    return True


@callback
def _async_migrate_data_to_options(
    hass: HomeAssistant, config_entry: HoneywellConfigEntry
) -> None:
    if not MIGRATE_OPTIONS_KEYS.intersection(config_entry.data):
        return
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            k: v for k, v in config_entry.data.items() if k not in MIGRATE_OPTIONS_KEYS
        },
        options={
            **config_entry.options,
            **{k: config_entry.data.get(k) for k in MIGRATE_OPTIONS_KEYS},
        },
    )


@callback
def _async_clear_null_cookie_state(
    hass: HomeAssistant, config_entry: HoneywellConfigEntry
) -> None:
    """Clear null-cookie failure tracking and any active repair issue."""
    if null_cookie_since := hass.data.get(DATA_NULL_COOKIE_SINCE):
        null_cookie_since.pop(config_entry.entry_id, None)
    async_delete_null_cookie_issue(hass, config_entry)


async def async_setup_entry(
    hass: HomeAssistant, config_entry: HoneywellConfigEntry
) -> None:
    """Set up the Honeywell thermostat."""
    _async_migrate_data_to_options(hass, config_entry)

    username = config_entry.data[CONF_USERNAME]
    password = config_entry.data[CONF_PASSWORD]

    # Always create a new session for Honeywell to prevent cookie injection
    # issues. Even with response_url handling in aiosomecomfort 0.0.33+,
    # cookies can still leak into other integrations when using the shared
    # session. See issue #147395.
    session = async_create_clientsession(hass)
    client = aiosomecomfort.AIOSomeComfort(username, password, session=session)
    try:
        await client.login()
    except aiosomecomfort.NullCookieError as ex:
        null_cookie_since = hass.data.setdefault(DATA_NULL_COOKIE_SINCE, {})
        now = dt_util.utcnow()
        first_failure = null_cookie_since.setdefault(config_entry.entry_id, now)
        if now - first_failure >= NULL_COOKIE_REPAIR_DELAY:
            async_create_null_cookie_issue(hass, config_entry)
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="null_cookie",
        ) from ex
    except aiosomecomfort.AuthError as ex:
        if not any(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})):
            _async_clear_null_cookie_state(hass, config_entry)
        raise ConfigEntryAuthFailed("Incorrect Password") from ex
    except CONNECTION_ERRORS as ex:
        raise ConfigEntryNotReady(
            "Failed to initialize the Honeywell client: Connection error"
        ) from ex

    _async_clear_null_cookie_state(hass, config_entry)
    for flow in config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}):
        hass.config_entries.flow.async_abort(flow["flow_id"])

    try:
        await client.discover()
    except CONNECTION_ERRORS as ex:
        raise ConfigEntryNotReady(
            "Failed to initialize the Honeywell client: Connection error"
        ) from ex

    devices = {}
    for location in client.locations_by_id.values():
        for device in location.devices_by_id.values():
            devices[device.deviceid] = device

    if len(devices) == 0:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="no_devices_found",
        )
    config_entry.runtime_data = HoneywellData(config_entry.entry_id, client, devices)
    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: HoneywellConfigEntry
) -> None:
    """Unload the config and platforms."""
    await hass.config_entries.async_unload_platforms_or_raise(config_entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, config_entry: HoneywellConfigEntry
) -> None:
    """Clean up state when a config entry is removed."""
    if null_cookie_since := hass.data.get(DATA_NULL_COOKIE_SINCE):
        null_cookie_since.pop(config_entry.entry_id, None)


@dataclass
class HoneywellData:
    """Shared data for Honeywell."""

    entry_id: str
    client: aiosomecomfort.AIOSomeComfort
    devices: dict[str, aiosomecomfort.device.Device]
