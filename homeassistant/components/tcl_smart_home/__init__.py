"""The TCL Smart Home integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import aiohttp_client, config_validation as cv
from homeassistant.helpers.typing import ConfigType

from tcl_iot_cloud import TCLAuthError, TCLConnectionError, create_api, get_country_route

from .const import (
    CONF_ACCESS_TOKEN,
    CONF_COUNTRY_CODE,
    CONF_REFRESH_TOKEN,
    CONF_TOKEN_EXPIRES,
    CONF_VERIFY_SSL,
    DOMAIN,
    NAME,
    PLATFORMS,
)
from .coordinator import TCLCoordinator
from .credentials import application_secret
from .qr_frontend import async_setup_qr_frontend
from .registry import apply_capability_policy

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type TCLConfigEntry = ConfigEntry[TCLCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the TCL Smart Home integration."""
    await async_setup_qr_frontend(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TCLConfigEntry) -> None:
    """Set up TCL Smart Home from a config entry."""
    # Entries created by the former domestic-only plugin had no country code.
    # Treat them as mainland China so an upgrade keeps their tokens and IDs.
    if not entry.data.get(CONF_COUNTRY_CODE):
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_COUNTRY_CODE: "CN"},
            title=f"{NAME} (CN)",
        )
    try:
        route = get_country_route(str(entry.data.get(CONF_COUNTRY_CODE, "")))
    except ValueError as err:
        raise ConfigEntryNotReady("TCL country routing is not configured") from err

    secret = application_secret(route.code)
    if route.code == "CN" and not secret:
        raise ConfigEntryNotReady(
            "Mainland China setup needs the built-in domestic app secret"
        )
    if entry.data.get(CONF_VERIFY_SSL) is False:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_VERIFY_SSL: True}
        )
    session = aiohttp_client.async_get_clientsession(hass, verify_ssl=True)
    api = create_api(
        session,
        route,
        access_token=entry.data.get(CONF_ACCESS_TOKEN),
        refresh_token=entry.data.get(CONF_REFRESH_TOKEN),
        token_expires=entry.data.get(CONF_TOKEN_EXPIRES, 0),
        application_secret=secret,
        verify_ssl=True,
    )
    coordinator = TCLCoordinator(hass, entry, api)
    try:
        await coordinator.async_config_entry_first_refresh()
    except TCLAuthError as err:
        raise ConfigEntryNotReady("TCL authorization is required") from err
    except TCLConnectionError as err:
        raise ConfigEntryNotReady("TCL service is not reachable") from err

    entry.runtime_data = coordinator
    apply_capability_policy(hass, entry, coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: TCLConfigEntry) -> None:
    """Unload a TCL Smart Home config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
