"""Tests for the BLUETTI Modbus diagnostics."""

from unittest.mock import AsyncMock, patch

from bluetti_modbus_lib import Balco260
from modbus_connection import ModbusTimeoutError
from modbus_connection.mock import MockModbusUnit
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.core import HomeAssistant

from . import setup_integration

# Registers 50206, 51206 and 53007 hold the serials of the device, its battery
# pack and its IoT module, four registers each.
SERIAL_ADDRESSES = [
    base + offset for base in (50206, 51206, 53007) for offset in range(4)
]
DISCHARGE_LIMIT_ADDRESS = 57016


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test generating diagnostics for a config entry."""
    await setup_integration(hass, mock_config_entry)

    diag = await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)

    assert diag == snapshot


async def test_diagnostics_list_active_codes(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """Test the active fault and warning codes are listed by name."""
    # E001 and E026 in 50027-50028, E116 and E130 in 50023-50024.
    mock_modbus_unit.holding.update({50027: 1, 50028: 512, 50023: 8, 50024: 2})
    await setup_integration(hass, mock_config_entry)

    diag = await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)

    assert diag["active_codes"] == {
        "d_inverter_fault": ["E001", "E026"],
        "d_inverter_warning": ["E116", "E130"],
    }


async def test_diagnostics_locate_unnamed_bits(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """Test a bit BLUETTI's table leaves out is listed by its register."""
    # 50023 bit 14 was read on a Balco 260 off the grid while the app showed
    # E127. 50028 bit 12 is reserved in BLUETTI's table too.
    mock_modbus_unit.holding.update({50023: 1 << 14, 50028: 1 << 12})
    await setup_integration(hass, mock_config_entry)

    diag = await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)

    assert diag["active_codes"] == {
        "d_inverter_fault": ["50028 bit 12"],
        "d_inverter_warning": ["50023 bit 14"],
    }


async def test_diagnostics_leave_out_serial_registers(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test no register holding a serial number is in the raw dump."""
    await setup_integration(hass, mock_config_entry)

    # The read plan covers only the device serial, so the raw read is mocked
    # to return all three ranges and their neighbours.
    raw = {"holding": dict.fromkeys(SERIAL_ADDRESSES, 1)}
    raw["holding"] |= {50205: 1, 50210: 1, 51205: 1, 51210: 1, 53006: 1, 53011: 1}
    with patch.object(Balco260, "async_read_raw", AsyncMock(return_value=raw)):
        diag = await get_diagnostics_for_config_entry(
            hass, hass_client, mock_config_entry
        )

    kept = ["50205", "50210", "51205", "51210", "53006", "53011"]
    assert diag["values"]["d_serial"] == "**REDACTED**"
    assert sorted(diag["raw"]["holding"]) == kept
    assert diag["settings"]["values"]["d_serial"] == "**REDACTED**"
    assert sorted(diag["settings"]["raw"]["holding"]) == kept


async def test_diagnostics_when_device_does_not_answer(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """Test diagnostics still return the last values without a raw dump."""
    await setup_integration(hass, mock_config_entry)
    mock_modbus_unit.fail_requests(ModbusTimeoutError("timed out"))

    diag = await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)

    assert diag["raw"] is None
    assert diag["raw_error"] == "timed out"
    assert diag["values"]["d_serial"] == "**REDACTED**"
    assert diag["settings"]["raw"] is None
    assert diag["settings"]["raw_error"] == "timed out"
    assert diag["settings"]["values"]["d_serial"] == "**REDACTED**"


async def test_diagnostics_when_settings_could_not_be_read(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """Test diagnostics show why the numbers are unavailable."""
    mock_modbus_unit.fail_read(DISCHARGE_LIMIT_ADDRESS, ModbusTimeoutError("timed out"))
    await setup_integration(hass, mock_config_entry)

    diag = await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)

    assert diag["last_update_success"] is True
    assert diag["raw"] is not None
    assert diag["settings"] == {
        "last_update_success": False,
        "values": None,
        "raw": None,
        "raw_error": "timed out",
    }
