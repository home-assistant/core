"""Diagnostics support for System Bridge."""

from dataclasses import asdict
from typing import Any

from systembridgeconnector.exceptions import (
    BadRequestException,
    ConnectionClosedException,
    ConnectionErrorException,
)

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_TOKEN
from homeassistant.core import HomeAssistant

from .coordinator import SystemBridgeConfigEntry

TO_REDACT = {
    CONF_API_KEY,
    CONF_HOST,
    CONF_TOKEN,
    "address",
    "album_artist",
    "album_title",
    "artist",
    "broadcast",
    "camera_usage",
    "device",
    "discovery_keys",
    "fqdn",
    "hostname",
    "ip_address_4",
    "ip_address_6",
    "mac_address",
    "microphone_usage",
    "mount_point",
    "ptp",
    "serial",
    "ssid",
    "subtitle",
    "thumbnail",
    "title",
    "unique_id",
    "users",
    "uuid",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SystemBridgeConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = asdict(coordinator.data)
    # The process and connection lists are long and say a lot about the user
    data.pop("processes")
    if data["networks"] is not None:
        data["networks"].pop("connections")
        # Interface names such as enx001122aabbcc can hold the MAC address
        data["networks"] = async_redact_data(data["networks"], {"name"})
    if data["battery"] is not None:
        # Bluetooth battery names such as hid-AA:BB:CC:DD:EE:FF-battery hold the MAC
        data["battery"] = async_redact_data(data["battery"], {"name"})
    if data["disks"] is not None:
        # Disks are named after their device path, and mount options can hold paths
        data["disks"] = async_redact_data(data["disks"], {"name", "options"})
    if data["audio"] is not None:
        # Bluetooth device IDs hold the MAC, and app names can fall back to the title
        data["audio"] = async_redact_data(data["audio"], {"id", "name", "output"})
    if data["commands"] is not None:
        # Command lines can hold paths, hostnames or secrets
        data["commands"] = async_redact_data(
            data["commands"], {"arguments", "command", "workingDir"}
        )
    if data["services"] is not None:
        # Free text and the IDs providers choose can be private, such as backup paths
        for item in data["services"]["items"]:
            item["lists"] = async_redact_data(item["lists"], {"value"})
            item["actions"] = async_redact_data(
                item["actions"], {"confirm", "disabled"}
            )
            item["stats"] = [
                async_redact_data(stat, {"value"})
                if isinstance(stat["value"], str)
                else stat
                for stat in item["stats"]
            ]
        data["services"] = async_redact_data(
            data["services"],
            {
                "error",
                "id",
                "item",
                "label",
                "message",
                "notes",
                "provider",
                "source",
                "summary",
            },
        )
    if data["system"] is not None and data["system"]["failed_units"] is not None:
        # Unit names and descriptions can hold paths, such as for mount units
        data["system"]["failed_units"] = async_redact_data(
            data["system"]["failed_units"], {"description", "name"}
        )

    listen_task = coordinator.listen_task

    bundle: dict[str, Any] | None = None
    missing_reason: str | None = None
    # Responses only arrive through the listener, so without it the request
    # would wait for the connector's timeout
    if (
        not coordinator.websocket_client.connected
        or listen_task is None
        or listen_task.done()
    ):
        missing_reason = "not_connected"
    else:
        try:
            app_diagnostics = await coordinator.websocket_client.get_diagnostics()
        except ConnectionClosedException, ConnectionResetError:
            missing_reason = "not_connected"
        except ConnectionErrorException:
            # A response lost to a disconnect also ends in the connector's timeout
            listen_task = coordinator.listen_task
            missing_reason = (
                "timeout"
                if coordinator.websocket_client.connected
                and listen_task is not None
                and not listen_task.done()
                else "not_connected"
            )
        except BadRequestException:
            # Backends from before the request answer it with an error
            missing_reason = "not_supported"
        else:
            # Error text can hold addresses or device names the app doesn't mask
            bundle = async_redact_data(asdict(app_diagnostics), {"error", "last_error"})

    # The connection can drop during the request, so read its state afterwards
    listen_task = coordinator.listen_task
    last_exception = coordinator.last_exception
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "last_update_success": coordinator.last_update_success,
        "connection": {
            "websocket_connected": coordinator.websocket_client.connected,
            "listening": listen_task is not None and not listen_task.done(),
            # The message can contain the host, so only the type is kept
            "last_exception": (
                type(last_exception).__name__ if last_exception else None
            ),
        },
        "data": async_redact_data(data, TO_REDACT),
        "app": {"bundle": bundle, "missing_reason": missing_reason},
    }
