"""The Emby integration."""

from typing import TYPE_CHECKING

from pyemby import EmbyAuthError, EmbyConnectionError, EmbyError, EmbyServer

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.core import HassJob, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN, PLATFORMS

type EmbyConfigEntry = ConfigEntry[EmbyServer]


async def async_setup_entry(hass: HomeAssistant, entry: EmbyConfigEntry) -> None:
    """Set up Emby from a config entry."""
    emby = EmbyServer(
        entry.data[CONF_HOST],
        entry.data[CONF_API_KEY],
        entry.data[CONF_PORT],
        entry.data[CONF_SSL],
        session=async_get_clientsession(hass),
        device_id=entry.entry_id,
    )
    try:
        server_info = await emby.get_server_info()
    except EmbyAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except EmbyConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err
    except EmbyError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="server_error"
        ) from err

    entry.runtime_data = emby

    if TYPE_CHECKING:
        assert entry.unique_id is not None
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.unique_id)},
        entry_type=dr.DeviceEntryType.SERVICE,
        model="Emby Server",
        name=server_info.get("ServerName") or entry.title,
        sw_version=server_info.get("Version"),
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    emby.start()
    entry.async_on_unload(emby.stop)
    # Config entries are not unloaded when Home Assistant stops.
    entry.async_on_unload(hass.async_add_shutdown_job(HassJob(emby.stop)))


async def async_unload_entry(hass: HomeAssistant, entry: EmbyConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
