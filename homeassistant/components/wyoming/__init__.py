"""The Wyoming integration."""

import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.typing import ConfigType

from .const import ATTR_SPEAKER, DOMAIN, WyomingTextToSpeechOption
from .coordinator import WyomingInfoCoordinator
from .data import WyomingService
from .devices import SatelliteDevice
from .models import DomainDataItem, WyomingConfigEntry
from .websocket_api import async_register_websocket_api

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

SATELLITE_BREAKS_IN_HA_VERSION = "2027.7.0"
LINUX_VOICE_ASSISTANT_URL = "https://github.com/OHF-Voice/linux-voice-assistant"

SATELLITE_PLATFORMS = [
    Platform.ASSIST_SATELLITE,
    Platform.BINARY_SENSOR,
    Platform.SELECT,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.TIMER_LIST,
]

__all__ = [
    "ATTR_SPEAKER",
    "DOMAIN",
    "WyomingTextToSpeechOption",
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Wyoming integration."""
    async_register_websocket_api(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: WyomingConfigEntry) -> None:
    """Load Wyoming."""
    service = await WyomingService.create(entry.data["host"], entry.data["port"])

    if service is None:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={
                "host": entry.data["host"],
                "port": str(entry.data["port"]),
            },
        )

    coordinator = WyomingInfoCoordinator(
        hass, entry, entry.data["host"], entry.data["port"]
    )

    @callback
    def _async_update_service_info() -> None:
        service.info = coordinator.data

    # The coordinator only schedules refreshes while it has listeners, so this
    # also keeps it polling for platforms that read info without listening.
    entry.async_on_unload(coordinator.async_add_listener(_async_update_service_info))
    coordinator.async_set_updated_data(service.info)

    item = DomainDataItem(service=service, coordinator=coordinator)
    entry.runtime_data = item

    await hass.config_entries.async_forward_entry_setups(entry, service.platforms)
    entry.async_on_unload(entry.add_update_listener(update_listener))

    issue_id = f"deprecated_satellite_{entry.entry_id}"
    if (satellite_info := service.info.satellite) is None:
        # A reconfigured entry can point at a service instead of a satellite
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    else:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            breaks_in_ha_version=SATELLITE_BREAKS_IN_HA_VERSION,
            learn_more_url=LINUX_VOICE_ASSISTANT_URL,
            translation_key="deprecated_satellite",
            translation_placeholders={
                "name": satellite_info.name,
                "linux_voice_assistant_url": LINUX_VOICE_ASSISTANT_URL,
            },
            config_entry_id=entry.entry_id,
        )

        # Create satellite device
        dev_reg = dr.async_get(hass)

        # Use config entry id since only one satellite per entry is supported
        satellite_id = entry.entry_id
        device = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, satellite_id)},
            name=satellite_info.name,
            suggested_area=satellite_info.area,
        )

        item.device = SatelliteDevice(
            satellite_id=satellite_id,
            device_id=device.id,
        )

        # Set up satellite entity, sensors, switches, etc.
        await hass.config_entries.async_forward_entry_setups(entry, SATELLITE_PLATFORMS)


async def update_listener(hass: HomeAssistant, entry: WyomingConfigEntry) -> None:
    """Handle options update."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: WyomingConfigEntry) -> None:
    """Unload Wyoming."""
    item = entry.runtime_data

    platforms = list(item.service.platforms)
    if item.device is not None:
        platforms += SATELLITE_PLATFORMS

    await hass.config_entries.async_unload_platforms_or_raise(entry, platforms)
