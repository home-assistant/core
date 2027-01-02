"""The LG webOS TV integration."""

from urllib.parse import urlparse

from aiowebostv import WebOsClient

from homeassistant.components import notify as hass_notify, ssdp
from homeassistant.const import (
    CONF_CLIENT_SECRET,
    CONF_HOST,
    CONF_NAME,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import config_validation as cv, discovery
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
from homeassistant.helpers.typing import ConfigType

from .const import CONF_CONFIG_ENTRY_ID, DOMAIN, PLATFORMS
from .coordinator import WebOsTvConfigEntry, WebOsTvDataUpdateCoordinator
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the LG webOS TV platform."""
    async_setup_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: WebOsTvConfigEntry) -> None:
    """Set the config entry up."""
    host = entry.data[CONF_HOST]
    key = entry.data[CONF_CLIENT_SECRET]

    client = WebOsClient(host, key, client_session=async_get_clientsession(hass))
    entry.runtime_data = coordinator = WebOsTvDataUpdateCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    await client.register_state_update_callback(coordinator.async_handle_update)

    udn = f"uuid:{entry.unique_id}"

    async def _async_ssdp_update(
        _discovery_info: SsdpServiceInfo, change: ssdp.SsdpChange
    ) -> None:
        """Update the host when the TV announces a new address."""
        if change is ssdp.SsdpChange.BYEBYE:
            return
        # Headers are cached per service type and may hold an old location,
        # so use the most recently received one.
        latest = max(
            await ssdp.async_get_discovery_info_by_udn(hass, udn),
            key=lambda info: info.ssdp_headers["_timestamp"],
            default=None,
        )
        if latest is None or not latest.ssdp_location:
            return
        host = urlparse(latest.ssdp_location).hostname
        if not host or host == entry.data[CONF_HOST]:
            return
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_HOST: host}
        )
        hass.config_entries.async_schedule_reload(entry.entry_id)

    # Match on the UDN, as the discovery flow only sees the location change
    # if the TV first announces it for the webOS service type.
    entry.async_on_unload(
        await ssdp.async_register_callback(hass, _async_ssdp_update, {"_udn": udn})
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # set up notify platform, no entry support for notify component yet,
    # have to use discovery to load platform.
    hass.async_create_task(
        discovery.async_load_platform(
            hass,
            Platform.NOTIFY,
            DOMAIN,
            {
                CONF_NAME: entry.title,
                CONF_CONFIG_ENTRY_ID: entry.entry_id,
            },
            {},
        )
    )

    async def async_on_stop(_event: Event) -> None:
        """Cancel the wake check, unregister callbacks and disconnect."""
        coordinator.async_cancel_wake_check()
        client.clear_state_update_callbacks()
        await client.disconnect()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_on_stop)
    )


async def async_unload_entry(hass: HomeAssistant, entry: WebOsTvConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    client = entry.runtime_data.client
    await hass_notify.async_reload(hass, DOMAIN)
    client.clear_state_update_callbacks()
    await client.disconnect()
