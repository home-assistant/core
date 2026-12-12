"""Diagnostics support for Intesis Modbus gateways."""

from typing import Any

from modbus_connection import ModbusError

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE, CONF_HOST
from homeassistant.core import HomeAssistant

from .coordinator import IntesisConfigEntry

TO_REDACT = {CONF_HOST}


def _network_address(entry: IntesisConfigEntry) -> str | None:
    """Return where on the network the gateway is reached, if it is.

    A serial port can be a URL such as ``socket://192.168.1.50:4196``, which
    gives away an address just like the host of a Modbus TCP bridge does.
    A local path such as ``/dev/ttyUSB0`` does not.
    """
    if host := entry.data.get(CONF_HOST):
        return str(host)
    _, _, address = entry.data.get(CONF_DEVICE, "").partition("://")
    return address or None


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: IntesisConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry.

    The raw register map is included because it loads straight into
    ``modbus_connection.mock``, which reproduces a reported problem without
    the hardware.
    """
    address = _network_address(entry)
    data = async_redact_data(entry.data, TO_REDACT)
    if address and CONF_DEVICE in data:
        data[CONF_DEVICE] = data[CONF_DEVICE].replace(address, REDACTED)
    diagnostics: dict[str, Any] = {
        "entry": data,
        "options": dict(entry.options),
        "state": entry.state.value,
        "updated": None,
        "failed": None,
        "read_error": None,
        "registers": None,
    }
    # An entry that is not set up, one waiting to retry included, has no
    # coordinator: the download then says so instead of failing.
    if entry.state is not ConfigEntryState.LOADED:
        return diagnostics
    coordinator = entry.runtime_data.gateway
    # The most recent poll, also when it failed; none if nothing answered
    if (report := coordinator.last_report) is not None:
        diagnostics["updated"] = sorted(report.updated)
        # An error of the link can name the address it could not reach
        diagnostics["failed"] = {
            name: str(err).replace(address, REDACTED) if address else str(err)
            for name, err in report.failed.items()
        }
    try:
        diagnostics["registers"] = await coordinator.device.async_read_raw()
    except ModbusError as err:
        diagnostics["read_error"] = type(err).__name__
    return diagnostics
