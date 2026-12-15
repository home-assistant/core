"""Diagnostics support for AVM FRITZ!Box."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .coordinator import FritzConfigEntry
from .profile import DEFAULT_PROFILE_NAMES, GUEST_PROFILE_UID

TO_REDACT = {CONF_USERNAME, CONF_PASSWORD}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: FritzConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    avm_wrapper = entry.runtime_data

    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "device_info": {
            "model": avm_wrapper.model,
            "unique_id": avm_wrapper.unique_id.replace(
                avm_wrapper.unique_id[6:11], "XX:XX"
            ),
            "device_uptime_hours": await avm_wrapper.async_get_device_uptime_hours(),
            "current_firmware": avm_wrapper.current_firmware,
            "latest_firmware": avm_wrapper.latest_firmware,
            "update_available": avm_wrapper.update_available,
            "firmware_extra_infos": await avm_wrapper.async_get_firmware_extra_infos(),
            "connection_type": avm_wrapper.device_conn_type,
            "is_router": avm_wrapper.device_is_router,
            "mesh_role": avm_wrapper.mesh_role,
            "last_update success": avm_wrapper.last_update_success,
            "last_exception": avm_wrapper.last_exception,
            "discovered_services": list(avm_wrapper.connection.services),
            "current_user_rights": await avm_wrapper.async_get_current_user_rights(),
            "client_devices": [
                {
                    "connected_to": device.connected_to,
                    "connection_type": device.connection_type,
                    "hostname": device.hostname,
                    "is_connected": device.is_connected,
                    "last_activity": device.last_activity,
                    "profile": (
                        avm_wrapper.profiles.get(
                            avm_wrapper.device_profiles[dr.format_mac(mac)]
                        )
                        if dr.format_mac(mac) in avm_wrapper.device_profiles
                        else (
                            avm_wrapper.profiles.get(
                                GUEST_PROFILE_UID,
                                DEFAULT_PROFILE_NAMES[GUEST_PROFILE_UID],
                            )
                            if dr.format_mac(mac) in avm_wrapper.guest_wlan_macs
                            and avm_wrapper.profiles
                            else None
                        )
                    ),
                    "wan_access": device.wan_access,
                }
                for mac, device in avm_wrapper.devices.items()
            ],
            "profiles": avm_wrapper.profiles,
            "cpu_temperatures": await hass.async_add_executor_job(
                avm_wrapper.fritz_status.get_cpu_temperatures
            ),
            "wan_link_properties": await avm_wrapper.async_get_wan_link_properties(),
        },
    }
