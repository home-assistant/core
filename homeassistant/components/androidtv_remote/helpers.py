"""Helper functions for Android TV Remote integration."""

from androidtvremote2 import AndroidTVRemote

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import STORAGE_DIR

from .const import (
    CONF_ENABLE_IME,
    CONF_ENABLE_IME_DEFAULT_VALUE,
    CONF_WAKE_PORT,
    DEFAULT_WAKE_PORT,
)

AndroidTVRemoteConfigEntry = ConfigEntry[AndroidTVRemote]


def create_api(
    hass: HomeAssistant,
    host: str,
    enable_ime: bool,
    wake_port: int = DEFAULT_WAKE_PORT,
) -> AndroidTVRemote:
    """Create an AndroidTVRemote instance."""
    return AndroidTVRemote(
        client_name="Home Assistant",
        certfile=hass.config.path(STORAGE_DIR, "androidtv_remote_cert.pem"),
        keyfile=hass.config.path(STORAGE_DIR, "androidtv_remote_key.pem"),
        host=host,
        loop=hass.loop,
        enable_ime=enable_ime,
        wake_port=wake_port,
    )


def get_enable_ime(entry: AndroidTVRemoteConfigEntry) -> bool:
    """Get value of enable_ime option or its default value."""
    return bool(entry.options.get(CONF_ENABLE_IME, CONF_ENABLE_IME_DEFAULT_VALUE))


def get_wake_port(entry: AndroidTVRemoteConfigEntry) -> int:
    """Get discovered wake port or its default value."""
    return int(entry.data.get(CONF_WAKE_PORT, DEFAULT_WAKE_PORT))
