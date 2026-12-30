"""Support for the (unofficial) Tado API."""

from datetime import timedelta
import logging

import PyTado
import PyTado.exceptions
from PyTado.interface import Tado
from requests import HTTPError

from homeassistant.const import (
    APPLICATION_NAME,
    CONF_PASSWORD,
    CONF_USERNAME,
    Platform,
    __version__ as HA_VERSION,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import (
    CONF_FALLBACK,
    CONF_REFRESH_TOKEN,
    CONST_OVERLAY_MANUAL,
    CONST_OVERLAY_TADO_DEFAULT,
    CONST_OVERLAY_TADO_MODE,
    CONST_OVERLAY_TADO_OPTIONS,
    DOMAIN,
    TADO_BRIDGE_MODELS,
)
from .coordinator import (
    TadoConfigEntry,
    TadoDataUpdateCoordinator,
    rate_limit_retry_after,
)
from .services import async_setup_services

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.WATER_HEATER,
]

MIN_TIME_BETWEEN_UPDATES = timedelta(minutes=4)
SCAN_INTERVAL = timedelta(minutes=5)
SCAN_MOBILE_DEVICE_INTERVAL = timedelta(seconds=30)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Tado."""

    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TadoConfigEntry) -> None:
    """Set up Tado from a config entry."""
    if CONF_REFRESH_TOKEN not in entry.data:
        raise ConfigEntryAuthFailed

    _async_import_options_from_data_if_missing(hass, entry)

    _LOGGER.debug("Setting up Tado connection")
    _LOGGER.debug(
        "Creating tado instance with refresh token: %s",
        entry.data[CONF_REFRESH_TOKEN],
    )

    @callback
    def _async_save_refresh_token(refresh_token: str) -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_REFRESH_TOKEN: refresh_token}
        )

    def _save_refresh_token(refresh_token: str) -> None:
        hass.add_job(_async_save_refresh_token, refresh_token)

    def create_tado_instance() -> tuple[Tado, str]:
        """Create a Tado instance with a previously obtained refresh token."""
        tado = Tado(
            saved_refresh_token=entry.data[CONF_REFRESH_TOKEN],
            user_agent=f"{APPLICATION_NAME}/{HA_VERSION}",
            token_update_callback=_save_refresh_token,
        )
        return tado, tado.device_activation_status()

    try:
        tado, device_status = await hass.async_add_executor_job(create_tado_instance)
    except PyTado.exceptions.TadoWrongCredentialsException as err:
        raise ConfigEntryError(f"Invalid Tado credentials. Error: {err}") from err
    except HTTPError as err:
        if err.response is None or err.response.status_code != 429:
            raise
        raise ConfigEntryNotReady(
            "Tado API rate limit reached",
            retry_after=rate_limit_retry_after(
                dt_util.now(), SCAN_INTERVAL.total_seconds()
            ),
        ) from err
    except PyTado.exceptions.TadoException as err:
        raise ConfigEntryNotReady(f"Error during Tado setup: {err}") from err
    if device_status != "COMPLETED":
        raise ConfigEntryAuthFailed(
            f"Device login flow status is {device_status}. Starting re-authentication."
        )

    _LOGGER.debug("Tado connection established")

    coordinator = TadoDataUpdateCoordinator(hass, entry, tado)
    await coordinator.async_config_entry_first_refresh()

    # Pre-register the bridge device to ensure it exists
    # before other devices reference it
    device_registry = dr.async_get(hass)
    for device in coordinator.data["device"].values():
        if device["deviceType"] in TADO_BRIDGE_MODELS:
            _LOGGER.debug("Pre-registering Tado bridge: %s", device["shortSerialNo"])
            device_registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={(DOMAIN, device["shortSerialNo"])},
                manufacturer="Tado",
                model=device["deviceType"],
                name=device["serialNo"],
                sw_version=device["currentFwVersion"],
                configuration_url=f"https://app.tado.com/en/main/settings/rooms-and-devices/device/{device['serialNo']}",
            )

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: TadoConfigEntry) -> None:
    """Migrate old entry."""

    if entry.version < 2:
        _LOGGER.debug("Migrating Tado entry to version 2. Current data: %s", entry.data)
        data = dict(entry.data)
        data.pop(CONF_USERNAME, None)
        data.pop(CONF_PASSWORD, None)
        hass.config_entries.async_update_entry(entry=entry, data=data, version=2)
        _LOGGER.debug("Migration to version 2 successful")


@callback
def _async_import_options_from_data_if_missing(
    hass: HomeAssistant, entry: TadoConfigEntry
):
    options = dict(entry.options)
    if CONF_FALLBACK not in options:
        options[CONF_FALLBACK] = entry.data.get(
            CONF_FALLBACK, CONST_OVERLAY_TADO_DEFAULT
        )
        hass.config_entries.async_update_entry(entry, options=options)

    if options[CONF_FALLBACK] not in CONST_OVERLAY_TADO_OPTIONS:
        if options[CONF_FALLBACK]:
            options[CONF_FALLBACK] = CONST_OVERLAY_TADO_MODE
        else:
            options[CONF_FALLBACK] = CONST_OVERLAY_MANUAL
        hass.config_entries.async_update_entry(entry, options=options)


async def async_unload_entry(hass: HomeAssistant, entry: TadoConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
