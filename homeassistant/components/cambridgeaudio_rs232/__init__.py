"""The Cambridge Audio RS-232 integration."""

from cambridgeaudio_rs232 import AzurReceiver, AzurState

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady

from .const import DOMAIN, LOGGER, CambridgeAudioRS232ConfigEntry

PLATFORMS = [Platform.MEDIA_PLAYER]


async def async_setup_entry(
    hass: HomeAssistant, entry: CambridgeAudioRS232ConfigEntry
) -> bool:
    """Set up Cambridge Audio RS-232 from a config entry."""
    port = entry.data[CONF_DEVICE]
    receiver = AzurReceiver(port)

    try:
        await receiver.connect()
    except (ConnectionError, OSError, TimeoutError) as err:
        if receiver.connected:
            await receiver.disconnect()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            # An ESPHome proxy URL can carry the API key in its query string
            translation_placeholders={"port": port.split("?", 1)[0]},
        ) from err

    entry.runtime_data = receiver

    @callback
    def _on_disconnect(state: AzurState | None) -> None:
        # Only reload if the entry is still loaded. During entry removal,
        # disconnect() fires this callback but the entry is already gone.
        if state is None and entry.state is ConfigEntryState.LOADED:
            LOGGER.warning(
                "Cambridge Audio receiver disconnected, reloading config entry"
            )
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(receiver.subscribe(_on_disconnect))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: CambridgeAudioRS232ConfigEntry
) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.disconnect()
    return unloaded
