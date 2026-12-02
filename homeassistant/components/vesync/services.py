"""Support for VeSync Services."""

from enum import StrEnum

from pyvesync.utils.errors import VeSyncError

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import DOMAIN
from .coordinator import VesyncConfigEntry, async_add_new_devices


class VeSyncService(StrEnum):
    """Store keys for VeSync services."""

    UPDATE_DEVICES = "update_devices"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Handle for services."""

    hass.services.async_register(
        DOMAIN, VeSyncService.UPDATE_DEVICES, async_new_device_discovery
    )


async def async_new_device_discovery(call: ServiceCall) -> None:
    """Discover and add new devices."""

    entries = call.hass.config_entries.async_entries(DOMAIN)
    config_entry: VesyncConfigEntry | None = entries[0] if entries else None

    if not config_entry:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="entry_not_found"
        )
    if config_entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="entry_not_loaded"
        )
    try:
        await async_add_new_devices(call.hass, config_entry.runtime_data.manager)
    except VeSyncError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="api_response_error"
        ) from err
