"""Tests for the E3/DC integration setup."""

from collections.abc import Callable
from datetime import timedelta
from unittest.mock import MagicMock, patch

from e3dc_ess_modbus.model import register
from freezegun.api import FrozenDateTimeFactory
from modbus_connection import (
    IllegalDataAddressError,
    ModbusConnectionError,
    ModbusTcpParams,
)
from modbus_connection.mock import MockModbusUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.e3dc.const import DOMAIN, SCAN_INTERVAL, UNIT_ID
from homeassistant.components.e3dc.coordinator import INVERTER_SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from . import MOCK_SERIAL, seed, seed_identity

PV_POWER = "sensor.e3_dc_s10_x_pv_power"
METER_2_POWER = "sensor.power_meter_2_power"


def _switch_to_sunspec(unit: MockModbusUnit) -> None:
    # SunSpec mode replaces the E3/DC marker in register 40001 with "Su"
    seed(unit, {40001: 0x5375})


def _swap_power_station(unit: MockModbusUnit) -> None:
    seed_identity(unit, serial="S10-99999999999")


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_setup_and_unload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_get_unit: MagicMock,
) -> None:
    """Test the entry connects through the modbus integration, sets up and unloads."""
    assert init_integration.state is ConfigEntryState.LOADED
    mock_get_unit.assert_called_once_with(
        hass,
        init_integration,
        ModbusTcpParams(host="192.168.1.100", port=502),
        UNIT_ID,
    )

    await hass.config_entries.async_unload(init_integration.entry_id)
    assert init_integration.state is ConfigEntryState.NOT_LOADED


async def test_device_info(
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
    init_integration: MockConfigEntry,
) -> None:
    """Test the power station is registered as a device with its identity."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL), init_integration.entry_id
    )
    assert device == snapshot


async def test_setup_retries_when_unreachable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
    mock_unit: MockModbusUnit,
) -> None:
    """Test setup is retried while the power station does not answer."""
    mock_unit.fail_requests(ModbusConnectionError())
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_fails_when_not_e3dc(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
    mock_unit: MockModbusUnit,
) -> None:
    """Test setup fails without retry after the power station is switched to SunSpec mode."""
    _switch_to_sunspec(mock_unit)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert (
        mock_config_entry.reason
        == "The device is not an E3/DC power station in E3/DC protocol mode"
    )


async def test_setup_fails_when_connection_is_in_use(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test setup fails with the modbus error when another integration uses the address with other settings."""
    mock_config_entry.add_to_hass(hass)
    placeholders = {
        "endpoint": "192.168.1.100:502",
        "existing_params": "port 503",
        "params": "port 502",
    }
    with patch(
        "homeassistant.components.e3dc.async_get_unit",
        side_effect=HomeAssistantError(
            translation_domain="modbus",
            translation_key="device_in_use",
            translation_placeholders=placeholders,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_domain == "modbus"
    assert mock_config_entry.error_reason_translation_key == "device_in_use"
    assert mock_config_entry.error_reason_translation_placeholders == placeholders


async def test_setup_fails_for_a_different_power_station(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
    mock_unit: MockModbusUnit,
) -> None:
    """Test setup fails when a different power station answers at the configured address."""
    # The config flow stored the serial number of the station it found as the unique ID
    seed_identity(mock_unit, serial="S10-99999999999")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "serial_mismatch"


async def test_refused_read_makes_sensors_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_unit: MockModbusUnit,
) -> None:
    """Test the sensors are unavailable while the power station refuses to read a value."""
    # Register 40068 holds the PV power
    mock_unit.fail_read(register(40068), IllegalDataAddressError())
    await _poll(hass, freezer)

    assert not init_integration.runtime_data.last_update_success
    assert hass.states.get(PV_POWER).state == STATE_UNAVAILABLE

    mock_unit.fail_read(register(40068), None)
    await _poll(hass, freezer)

    assert hass.states.get(PV_POWER).state == "5321"


@pytest.mark.parametrize(
    "delay",
    [
        pytest.param(timedelta(seconds=SCAN_INTERVAL), id="poll"),
        pytest.param(INVERTER_SCAN_INTERVAL, id="inverter_scan"),
    ],
)
async def test_lost_connection_makes_sensors_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_unit: MockModbusUnit,
    delay: timedelta,
) -> None:
    """Test the sensors are unavailable while the connection to the power station is down."""
    mock_unit.fail_requests(ModbusConnectionError())
    freezer.tick(delay)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(PV_POWER).state == STATE_UNAVAILABLE

    mock_unit.fail_requests(None)
    await _poll(hass, freezer)

    assert hass.states.get(PV_POWER).state == "5321"


@pytest.mark.parametrize(
    ("break_setup", "key", "fixable"),
    [
        # The user switches the protocol on the power station
        pytest.param(_switch_to_sunspec, "not_e3dc", False, id="not_e3dc"),
        # The repair flow opens the reconfigure flow
        pytest.param(
            _swap_power_station, "serial_mismatch", True, id="serial_mismatch"
        ),
    ],
)
@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_error_raises_repair_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_unit: MockModbusUnit,
    break_setup: Callable[[MockModbusUnit], None],
    key: str,
    fixable: bool,
) -> None:
    """Test a setup error the user has to fix raises a repair issue until it's fixed."""
    issue_id = f"{key}_{mock_config_entry.entry_id}"
    # Set up the entry while the power station fails the check
    break_setup(mock_unit)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    # The failed setup raises the issue, linked to the entry
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == key
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.is_fixable is fixable
    assert issue.config_entry_id == mock_config_entry.entry_id

    # The original power station answers again, in E3/DC protocol mode
    seed_identity(mock_unit)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)

    # The reload loads the entry and removes the issue
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("mock_get_unit")
async def test_removing_the_entry_removes_its_repair_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_unit: MockModbusUnit,
) -> None:
    """Test removing the entry removes the repair issue its setup raised."""
    issue_id = f"not_e3dc_{mock_config_entry.entry_id}"
    # Fail the setup with the protocol issue
    _switch_to_sunspec(mock_unit)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # Removing the entry deletes the issue with it
    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("mock_get_unit")
async def test_protocol_issue_cleared_when_another_station_answers(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_unit: MockModbusUnit,
) -> None:
    """Test fixing the protocol removes its issue, even if the serial number then mismatches."""
    # Fail the setup with the protocol issue
    _switch_to_sunspec(mock_unit)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert issue_registry.async_get_issue(
        DOMAIN, f"not_e3dc_{mock_config_entry.entry_id}"
    )

    # The protocol is E3/DC again, but another power station answers
    _swap_power_station(mock_unit)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)

    # Only the serial number issue remains
    assert (
        issue_registry.async_get_issue(DOMAIN, f"not_e3dc_{mock_config_entry.entry_id}")
        is None
    )
    assert issue_registry.async_get_issue(
        DOMAIN, f"serial_mismatch_{mock_config_entry.entry_id}"
    )


def _device(
    device_registry: dr.DeviceRegistry, entry: MockConfigEntry, identifier: str
) -> dr.AnyDeviceEntry | None:
    """Return the device or child device of the config entry with this identifier."""
    return device_registry.async_get_device_by_identifier(
        (DOMAIN, identifier), entry.entry_id
    ) or device_registry.async_get_child_device_by_identifier(
        (DOMAIN, identifier), entry.entry_id
    )


async def _remove_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entry: MockConfigEntry,
    identifier: str,
) -> bool:
    """Remove the device of the config entry with this identifier, and return whether that worked."""
    assert await async_setup_component(hass, "config", {})
    device = _device(device_registry, entry, identifier)
    assert device is not None
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    return response["success"]


@pytest.mark.parametrize(
    ("holding", "identifier", "removable"),
    [
        pytest.param({}, MOCK_SERIAL, False, id="power_station"),
        pytest.param({}, f"{MOCK_SERIAL}_inverter_1", False, id="own_inverter"),
        pytest.param({}, f"{MOCK_SERIAL}_power_meter_2", False, id="reported_meter"),
        pytest.param(
            {40109: 0},  # Power meter slot 1 not installed
            f"{MOCK_SERIAL}_power_meter_2",
            True,
            id="gone_meter",
        ),
        pytest.param(
            {41052: 0},  # Inverter slot 1 voltage L1, disconnected
            f"{MOCK_SERIAL}_inverter_2",
            True,
            id="gone_inverter",
        ),
    ],
)
@pytest.mark.usefixtures("mock_get_unit")
async def test_only_parts_no_longer_reported_can_be_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_unit: MockModbusUnit,
    mock_config_entry: MockConfigEntry,
    holding: dict[int, int | list[int]],
    identifier: str,
    removable: bool,
) -> None:
    """Test a power meter or additional inverter can be removed once the power station no longer reports it."""
    seed(mock_unit, {41052: 2302})  # Inverter slot 1 voltage L1, connected
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    seed(mock_unit, holding)
    await _poll(hass, freezer)

    assert (
        await _remove_device(
            hass, hass_ws_client, device_registry, mock_config_entry, identifier
        )
        is removable
    )
    assert (
        _device(device_registry, mock_config_entry, identifier) is None
    ) is removable


@pytest.mark.usefixtures("mock_get_unit")
async def test_a_removed_meter_comes_back_without_a_restart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_unit: MockModbusUnit,
    init_integration: MockConfigEntry,
) -> None:
    """Test removing a power meter does not bar it from being added again."""
    seed(mock_unit, {40109: 0})  # Power meter slot 1 not installed
    await _poll(hass, freezer)
    assert await _remove_device(
        hass,
        hass_ws_client,
        device_registry,
        init_integration,
        f"{MOCK_SERIAL}_power_meter_2",
    )
    assert entity_registry.async_get(METER_2_POWER) is None

    seed(mock_unit, {40109: 2})  # Power meter slot 1 measures an additional feeder
    await _poll(hass, freezer)

    assert entity_registry.async_get(METER_2_POWER) is not None
    assert hass.states.get(METER_2_POWER).state != STATE_UNAVAILABLE


async def test_a_part_is_removable_while_the_entry_is_unloaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test a power meter can be removed while the integration is not loaded."""
    await hass.config_entries.async_unload(init_integration.entry_id)

    assert await _remove_device(
        hass,
        hass_ws_client,
        device_registry,
        init_integration,
        f"{MOCK_SERIAL}_power_meter_2",
    )
