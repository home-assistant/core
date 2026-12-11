"""Tests for the E3/DC integration."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, _patch, patch

from e3dc_ess_modbus.model import register
from modbus_connection import ModbusTcpParams
from modbus_connection.mock import MockModbusConnection, MockModbusUnit

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

MOCK_SERIAL = "S10-12345678912"
MOCK_MODEL = "S10 X"
MOCK_TITLE = f"E3/DC {MOCK_MODEL}"
MOCK_FIRMWARE = "S10_2026_04"

MOCK_ENTRY_DATA = {CONF_HOST: "192.168.1.100", CONF_PORT: 502}


def _ascii_words(text: str, length: int) -> list[int]:
    """Pack ASCII into ``length`` registers, two characters each."""
    padded = text.ljust(length * 2, "\0")
    return [(ord(padded[i]) << 8) | ord(padded[i + 1]) for i in range(0, length * 2, 2)]


def int32_words(value: int) -> list[int]:
    """An int32 as E3/DC sends it, low word first."""
    raw = value & 0xFFFFFFFF
    return [raw & 0xFFFF, raw >> 16]


def seed(unit: MockModbusUnit, holding: dict[int, int | list[int]]) -> None:
    """Load register values, given by the manual's numbering, into the mock."""
    for index, value in holding.items():
        unit.holding[register(index)] = value


def seed_identity(
    unit: MockModbusUnit, serial: str = MOCK_SERIAL, model: str = MOCK_MODEL
) -> None:
    """Seed the identification block: every firmware has it."""
    seed(
        unit,
        {
            40001: 0xE3DC,  # Marker for the E3/DC protocol
            40002: 0x0203,  # Modbus protocol version 2.3
            40003: 210,  # Number of registers the power station serves
            40004: _ascii_words("HagerEnergy GmbH", 16),  # Manufacturer
            40020: _ascii_words(model, 16),  # Model
            40036: _ascii_words(serial, 16),  # Serial number
            40052: _ascii_words(MOCK_FIRMWARE, 16),  # Firmware release
        },
    )


def seed_power_station(unit: MockModbusUnit) -> None:
    """Seed an S10 X on a firmware that serves every block."""
    seed_identity(unit)
    seed(
        unit,
        {
            # PV and the additional feeder supply what the battery, house, wallbox
            # and grid take
            40068: int32_words(5321),  # PV power
            40070: int32_words(1200),  # Battery power, charging
            40072: int32_words(870),  # House power
            40074: int32_words(-600),  # Grid power, feeding in
            40076: int32_words(300),  # Additional feeder power
            40078: int32_words(2951),  # Wallbox power
            40080: int32_words(2951),  # Wallbox solar power
            40082: (100 << 8) | 89,  # Self-sufficiency 100 %, self-consumption 89 %
            40083: 87,  # Battery state of charge, in %
            40084: 2,  # Emergency power not active
            40085: 0b0000100,  # EMS status: emergency power ready
            40088: 0b1,  # Wallbox 0 available
            40105: 1,  # Power meter slot 0 at the grid connection point
            40106: 0xFED4,  # Power meter slot 0 power L1, -300 W
            40107: 0xFF38,  # Power meter slot 0 power L2, -200 W
            40108: 0xFF9C,  # Power meter slot 0 power L3, -100 W
            40109: 2,  # Power meter slot 1 measures an additional feeder
            40110: 100,  # Power meter slot 1 power L1, in W
            40111: 100,  # Power meter slot 1 power L2, in W
            40112: 100,  # Power meter slot 1 power L3, in W
            40137: 1,  # SG Ready status
            40138: int32_words(-300),  # Power meter slot 0 power L1, 32 bit
            40140: int32_words(-200),  # Power meter slot 0 power L2, 32 bit
            40142: int32_words(-100),  # Power meter slot 0 power L3, 32 bit
            40144: int32_words(100),  # Power meter slot 1 power L1, 32 bit
            40146: int32_words(100),  # Power meter slot 1 power L2, 32 bit
            40148: int32_words(100),  # Power meter slot 1 power L3, 32 bit
            40194: 30,  # Active power failsafe timeout, in s
            40196: 30,  # Reactive power failsafe timeout, in s
            40201: 0,  # Inverter mode: normal
            40202: int32_words(9000),  # Battery max charge power, in W
            40204: int32_words(-9000),  # Battery max discharge power, in W
            40206: int32_words(9135),  # Battery remaining energy, in Wh
            40208: int32_words(10500),  # Battery full charge energy, in Wh
            41006: int32_words(1750),  # Inverter 0 active power L1, in W
            41018: 2301,  # Inverter 0 voltage L1, in 0.1 V
            41019: 2299,  # Inverter 0 voltage L2, in 0.1 V
            41020: 2310,  # Inverter 0 voltage L3, in 0.1 V
            41024: 5001,  # Inverter 0 frequency, in 0.01 Hz
            41025: 2754,  # Inverter 0 DC power 1, in W
            41027: 1210,  # Inverter 0 DC power 3, in W
        },
    )


def patch_temporary_unit(connection: MockModbusConnection) -> _patch[AsyncMock]:
    """Stand in for async_get_temporary_unit, handing out a unit on connection."""

    @asynccontextmanager
    async def _get_temporary_unit(
        hass: HomeAssistant, params: ModbusTcpParams, unit_id: int
    ) -> AsyncIterator[MockModbusUnit]:
        yield connection.for_unit(unit_id)

    return patch(
        "homeassistant.components.e3dc.config_flow.async_get_temporary_unit",
        side_effect=_get_temporary_unit,
    )
