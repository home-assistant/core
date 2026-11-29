"""Diagnostics support for Velbus."""

from typing import Any

from velbusaio.channels import Channel as VelbusChannel
from velbusaio.module import Module as VelbusModule

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_PORT
from homeassistant.core import HomeAssistant

from . import VelbusConfigEntry

TO_REDACT = {CONF_ACCESS_TOKEN}


def _redact_port_credentials(port: str) -> str:
    """Redact a password embedded in CONF_PORT (e.g. tls://secret@192.168.0.1:27015)."""
    tls = port.startswith("tls://")
    rest = port.removeprefix("tls://")
    if "@" not in rest:
        return port
    _, host_port = rest.rsplit("@", 1)
    return f"{'tls://' if tls else ''}{REDACTED}@{host_port}"


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: VelbusConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    controller = entry.runtime_data.controller
    entry_data = async_redact_data(entry.as_dict(), TO_REDACT)
    if CONF_PORT in entry_data.get("data", {}):
        entry_data["data"][CONF_PORT] = _redact_port_credentials(
            entry_data["data"][CONF_PORT]
        )
    data: dict[str, Any] = {
        "entry": entry_data,
        "modules": [],
    }
    for module in controller.get_modules().values():
        data["modules"].append(await _build_module_diagnostics_info(module))
    return data


async def _build_module_diagnostics_info(module: VelbusModule) -> dict[str, Any]:
    """Build per module diagnostics info."""
    data: dict[str, Any] = {
        "type": module.get_type_name(),
        "address": module.get_addresses(),
        "name": module.get_name(),
        "sw_version": module.get_sw_version(),
        "is_loaded": await module.is_loaded(),
        "serial": module.get_serial(),
        "channels": _build_channels_diagnostics_info(module.get_channels()),
    }
    return data


def _build_channels_diagnostics_info(
    channels: dict[int, VelbusChannel],
) -> dict[str, Any]:
    """Build diagnostics info for all channels."""
    data: dict[str, Any] = {}
    for channel in channels.values():
        data[str(channel.get_channel_number())] = channel.get_channel_info()
    return data
