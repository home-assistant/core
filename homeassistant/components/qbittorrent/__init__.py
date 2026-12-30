"""The qbittorrent component."""

import logging

from qbittorrentapi import (
    APIConnectionError,
    Forbidden403Error,
    LoginFailed,
    Unauthorized401Error,
)
from yarl import URL

from homeassistant.const import CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import QBittorrentConfigEntry, QBittorrentDataCoordinator
from .helpers import is_login_rejected, setup_client
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

PLATFORMS = [Platform.SENSOR, Platform.SWITCH]

CONF_ENTRY = "entry"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up qBittorrent services."""

    async_setup_services(hass)

    return True


async def async_setup_entry(
    hass: HomeAssistant, config_entry: QBittorrentConfigEntry
) -> None:
    """Set up qBittorrent from a config entry."""

    try:
        client = await hass.async_add_executor_job(setup_client, config_entry.data)
    except (LoginFailed, Forbidden403Error, Unauthorized401Error) as err:
        if is_login_rejected(config_entry.data, err):
            raise ConfigEntryAuthFailed("Invalid credentials") from err
        raise ConfigEntryNotReady(
            "Access to qBittorrent denied; check credentials and WebUI settings"
        ) from err
    except APIConnectionError as exc:
        raise ConfigEntryNotReady("Fail to connect to qBittorrent") from exc

    coordinator = QBittorrentDataCoordinator(hass, config_entry, client)

    await coordinator.async_config_entry_first_refresh()

    web_ui_url = URL(config_entry.data[CONF_URL])
    configuration_url = None
    # shortcut: entries without a scheme have no link until the client exposes its resolved URL.
    if web_ui_url.scheme in ("http", "https") and web_ui_url.host:
        configuration_url = (
            web_ui_url.with_user(None).with_query(None).with_fragment(None)
        )
    dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id,
        configuration_url=configuration_url,
        entry_type=dr.DeviceEntryType.SERVICE,
        identifiers={(DOMAIN, config_entry.entry_id)},
        manufacturer="QBittorrent",
    )

    config_entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: QBittorrentConfigEntry
) -> None:
    """Unload qBittorrent config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(config_entry, PLATFORMS)
