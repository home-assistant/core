"""The TIS Control integration."""

from tis_smartbus import TISConnectionError, TISGateway

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICES, CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import DOMAIN
from .hub import TISHub

PLATFORMS: list[Platform] = [Platform.LIGHT]

type TISConfigEntry = ConfigEntry[TISHub]


async def async_setup_entry(hass: HomeAssistant, entry: TISConfigEntry) -> None:
    """Set up TIS Control from a config entry."""
    gateway = TISGateway(entry.data[CONF_HOST], entry.data[CONF_PORT])
    try:
        await gateway.connect()
    except TISConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": entry.data[CONF_HOST]},
        ) from err
    hub = TISHub(hass, entry, gateway, entry.data[CONF_DEVICES])
    # Registered before anything else can fail, so a failed or cancelled setup closes the
    # connection the same way an unload does.
    entry.async_on_unload(hub.async_stop)
    try:
        await hub.async_start()
    except TISConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": entry.data[CONF_HOST]},
        ) from err
    entry.runtime_data = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: TISConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
