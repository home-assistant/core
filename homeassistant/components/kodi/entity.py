"""The device of the Kodi entities."""

from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT, CONF_SSL
from homeassistant.helpers.device_registry import DeviceInfo

from .connection import KodiConfigEntry
from .const import DOMAIN


def kodi_device_info(entry: KodiConfigEntry) -> DeviceInfo:
    """Return the Kodi device of the config entry."""
    host = entry.data[CONF_HOST]
    url = None
    # Browsers do not take the zone ID of a link-local IPv6 address in a URL
    if "%" not in host:
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        scheme = "https" if entry.data[CONF_SSL] else "http"
        url = f"{scheme}://{host}:{entry.data[CONF_PORT]}"
    device_info = DeviceInfo(
        identifiers={
            (DOMAIN, entry.entry_id if entry.unique_id is None else entry.unique_id)
        },
        manufacturer="Kodi",
        name=entry.data[CONF_NAME] or entry.title,
        # None removes a link stored for an earlier host
        configuration_url=url,
    )
    # Unset until read, as None would remove the stored version
    if (version := entry.runtime_data.version) is not None:
        device_info.sw_version = version
    return device_info
