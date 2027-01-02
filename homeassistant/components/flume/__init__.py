"""The flume integration."""

from pyflumeng import AsyncFlumeClient, FlumeAuthError, FlumeRateLimitError
from pyflumeng.types import FlumeToken

from homeassistant.const import CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HassJob, HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.json import load_json_object

from .const import BASE_TOKEN_FILENAME, DOMAIN, FLUME_ERRORS, PLATFORMS
from .coordinator import (
    FlumeConfigEntry,
    FlumeNotificationDataUpdateCoordinator,
    FlumeRuntimeData,
)
from .services import async_setup_services
from .util import create_auth

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Flume."""
    async_setup_services(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: FlumeConfigEntry) -> None:
    """Import the PyFlume token cache once for existing accounts."""
    if entry.minor_version < 2:
        data = dict(entry.data)
        username = data[CONF_USERNAME]
        if not any(char in username for char in ("/", "\\", "\0")):
            path = hass.config.path(f"{BASE_TOKEN_FILENAME}-{username}")
            try:
                if token := await hass.async_add_executor_job(load_json_object, path):
                    data[CONF_TOKEN] = token
            except HomeAssistantError:
                # A missing or corrupt cache can be replaced by a password login.
                pass
        hass.config_entries.async_update_entry(entry, data=data, minor_version=2)


async def async_setup_entry(hass: HomeAssistant, entry: FlumeConfigEntry) -> None:
    """Set up flume from a config entry."""

    token = entry.data.get(CONF_TOKEN)

    async def async_save_token(new_token: FlumeToken) -> None:
        """Ignore late refreshes from a login superseded by reauthentication."""
        nonlocal token
        if entry.data.get(CONF_TOKEN) != token:
            return
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_TOKEN: new_token}
        )
        token = new_token

    try:
        client = AsyncFlumeClient(
            create_auth(hass, entry.data, on_token_change=async_save_token)
        )
        devices = await client.list_devices()
    except FlumeAuthError as err:
        raise ConfigEntryAuthFailed from err
    except FlumeRateLimitError as err:
        raise ConfigEntryNotReady(retry_after=err.retry_after_seconds) from err
    except FLUME_ERRORS as err:
        raise ConfigEntryNotReady from err

    entry.runtime_data = FlumeRuntimeData(
        client=client,
        devices=devices,
        notifications_coordinator=FlumeNotificationDataUpdateCoordinator(
            hass=hass, config_entry=entry
        ),
    )
    entry.async_on_unload(
        hass.async_add_shutdown_job(HassJob(entry.runtime_data.async_shutdown))
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: FlumeConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.async_shutdown()
