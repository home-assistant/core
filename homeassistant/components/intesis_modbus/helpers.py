"""Helpers shared by the config flow and the entry setup."""

from collections.abc import Mapping
from typing import Any

from modbus_connection import ModbusSerialParams, ModbusTcpParams

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_PORT, CONF_TYPE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import CONF_BAUDRATE, CONF_UNIT_ID, DOMAIN, TYPE_SERIAL


def create_modbus_params(
    data: Mapping[str, Any],
) -> ModbusSerialParams | ModbusTcpParams:
    """Build the Modbus link parameters from config entry data.

    On a serial link the gateway always uses 8 data bits, no parity and 2
    stop bits.
    """
    if data[CONF_TYPE] == TYPE_SERIAL:
        return ModbusSerialParams(
            device=data[CONF_DEVICE],
            baudrate=data[CONF_BAUDRATE],
            bytesize=8,
            parity="N",
            stopbits=2,
        )
    return ModbusTcpParams(host=data[CONF_HOST], port=data[CONF_PORT])


def link_match(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return the entry data that tells which gateway these link settings reach."""
    if data[CONF_TYPE] == TYPE_SERIAL:
        return {CONF_DEVICE: data[CONF_DEVICE], CONF_UNIT_ID: data[CONF_UNIT_ID]}
    return {
        CONF_HOST: data[CONF_HOST],
        CONF_PORT: data[CONF_PORT],
        CONF_UNIT_ID: data[CONF_UNIT_ID],
    }


@callback
def async_create_reconfigure_issue(
    hass: HomeAssistant,
    entry: ConfigEntry,
    issue: str,
    placeholders: Mapping[str, str] | None = None,
) -> None:
    """Raise a repair issue that is fixed by reconfiguring the entry."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{issue}_{entry.entry_id}",
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=issue,
        translation_placeholders={"name": entry.title, **(placeholders or {})},
    )
