"""Tests for the Intesis Modbus integration setup."""

from unittest.mock import MagicMock

from modbus_connection import ModbusSerialParams, ModbusTcpParams, ModbusTimeoutError
from modbus_connection.mock import MockModbusConnection
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.intesis_modbus.const import DOMAIN
from homeassistant.components.modbus import ModbusDeviceInUseError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_TYPE, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from . import (
    INITIALISING_REGISTERS,
    MOCK_ENTRY_DATA,
    MOCK_ENTRY_OPTIONS,
    MOCK_TCP_ENTRY_DATA,
)


async def test_setup_and_unload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The entry loads, registers the gateway and its unit, and unloads cleanly."""
    assert init_integration.state is ConfigEntryState.LOADED
    entry_id = init_integration.entry_id
    gateway = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry_id), entry_id
    )
    assert gateway is not None
    assert gateway.manufacturer == "Intesis (HMS Networks)"
    assert gateway.model == "INMBSMHI001R000"
    assert gateway.name == "INMBSMHI001R000"
    assert gateway.sw_version == "20"
    unit = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry_id}_unit"), entry_id
    )
    assert unit is not None
    assert unit.manufacturer == "Mitsubishi Heavy Industries"
    assert unit.name == "INMBSMHI001R000 air conditioner"
    assert unit.via_device_id == gateway.id
    assert dr.async_entries_for_config_entry(device_registry, entry_id) == [
        gateway,
        unit,
    ]
    await hass.config_entries.async_unload(entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_integration.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "registers",
    [
        pytest.param({11: 65535}, id="unreachable"),
        pytest.param(INITIALISING_REGISTERS, id="gateway_initialising"),
    ],
)
async def test_setup_with_unreachable_unit(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A gateway that cannot reach its unit still loads, the unit unavailable."""
    assert init_integration.state is ConfigEntryState.LOADED
    assert (
        len(
            dr.async_entries_for_config_entry(
                device_registry, init_integration.entry_id
            )
        )
        == 2
    )
    state = hass.states.get("climate.inmbsmhi001r000_air_conditioner")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_setup_retries_when_silent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
    mock_connection: MockModbusConnection,
) -> None:
    """A gateway that does not answer puts the entry in setup retry."""
    mock_connection.for_unit(1).fail_requests(ModbusTimeoutError())
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_wrong_model_is_setup_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
    mock_connection: MockModbusConnection,
) -> None:
    """A gateway of another brand than the entry says is a setup error."""
    mock_connection.for_unit(1).holding[49] = 0x0801
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_connection_in_use_with_other_settings_is_setup_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
) -> None:
    """A connection another entry holds with other link settings is a setup error."""
    placeholders = {
        "endpoint": "/dev/ttyUSB0",
        "existing_params": "19200 8E1",
        "params": "9600 8N2",
    }
    mock_get_unit.side_effect = ModbusDeviceInUseError(
        translation_domain="modbus",
        translation_key="device_in_use",
        translation_placeholders=placeholders,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "device_in_use"
    assert mock_config_entry.error_reason_translation_placeholders == placeholders
    assert mock_config_entry.reason is not None
    assert "/dev/ttyUSB0" in mock_config_entry.reason


async def test_unrelated_error_is_not_reported_as_connection_in_use(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
) -> None:
    """Only the dedicated error is reported as a connection in use."""
    mock_get_unit.side_effect = HomeAssistantError("other")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key is None
    assert not issue_registry.async_get_issue(
        DOMAIN, f"device_in_use_{mock_config_entry.entry_id}"
    )


async def test_entry_from_before_the_connection_type_is_migrated(
    hass: HomeAssistant, mock_get_unit: MagicMock
) -> None:
    """An entry made before network links existed is marked as a serial one."""
    data = {k: v for k, v in MOCK_ENTRY_DATA.items() if k != CONF_TYPE}
    entry = MockConfigEntry(
        domain=DOMAIN, data=data, options=MOCK_ENTRY_OPTIONS, minor_version=1
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    assert entry.data == MOCK_ENTRY_DATA
    assert mock_get_unit.call_args.args[2] == ModbusSerialParams(
        device="/dev/ttyUSB0", baudrate=9600, bytesize=8, parity="N", stopbits=2
    )


@pytest.mark.parametrize("entry_data", [MOCK_TCP_ENTRY_DATA])
async def test_setup_through_a_tcp_bridge(
    init_integration: MockConfigEntry, mock_get_unit: MagicMock
) -> None:
    """An entry for a gateway behind a bridge connects to its host and port."""
    assert init_integration.state is ConfigEntryState.LOADED
    assert mock_get_unit.call_args.args[2] == ModbusTcpParams(
        host="192.168.1.50", port=502
    )
