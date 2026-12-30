"""Tests for the BLUETTI Modbus config-entry setup."""

import logging
from unittest.mock import patch

from bluetti_modbus_lib import AGGREGATE_SLAVE_ID, get_device
from freezegun.api import FrozenDateTimeFactory
from modbus_connection import (
    AcknowledgeError,
    ModbusConnectionError,
    ModbusProtocolError,
    ModbusTimeoutError,
    ServerDeviceFailureError,
)
from modbus_connection.mock import MockModbusConnection, MockModbusUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.bluetti_modbus.const import DOMAIN, SCAN_INTERVAL
from homeassistant.components.modbus import ModbusDeviceInUseError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration
from .conftest import HOST, SERIAL, SERIAL_ADDRESS

VOLTAGE_ENTITY = "sensor.balco_260_built_in_battery_voltage"
COORDINATOR_LOGGER = "homeassistant.components.bluetti_modbus.coordinator"
UNREACHABLE_LOG = (
    "Balco 260 readings is unavailable: The BLUETTI power station cannot be reached"
)
COMMUNICATION_ERROR_LOG = (
    "Error fetching Balco 260 readings data: "
    "An error occurred while communicating with the BLUETTI power station"
)
BMS_COUNT_ADDRESS = 51210
PACK_SUMMARY_ENTITIES = {
    "sensor.balco_260_battery_pack_count",
    "sensor.balco_260_battery_status",
    "sensor.balco_260_time_to_empty",
    "sensor.balco_260_time_to_full_charge",
    "sensor.balco_260_total_battery_soc",
    "sensor.balco_260_total_battery_soh",
}


def _unavailable_entities(hass: HomeAssistant) -> set[str]:
    """Return the entities that are unavailable."""
    return {
        state.entity_id
        for state in hass.states.async_all()
        if state.state == STATE_UNAVAILABLE
    }


async def test_load_unload_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """The entry loads, produces entities, and unloads cleanly."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(VOLTAGE_ENTITY)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("bms_count", "sw_version"),
    [
        pytest.param(
            1,
            "ARM 50011.01.12, DSP 50014.01.10, IoT 50012.01.19, BMS 50008.01.10",
            id="bms",
        ),
        pytest.param(
            0, "ARM 50011.01.12, DSP 50014.01.10, IoT 50012.01.19", id="no_bms"
        ),
    ],
)
async def test_device_info(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
    bms_count: int,
    sw_version: str,
) -> None:
    """The device carries its identity, firmware and a link to its web page."""
    mock_modbus_unit.holding[BMS_COUNT_ADDRESS] = bms_count
    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, SERIAL), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry.manufacturer == "BLUETTI"
    assert device_entry.model == "Balco 260"
    assert device_entry.model_id == "Balco260"
    assert device_entry.name == "Balco 260"
    assert device_entry.configuration_url == f"http://{HOST}"
    assert device_entry.serial_number == SERIAL
    assert device_entry.sw_version == sw_version


async def test_built_in_battery_is_a_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The built-in battery's readings are on a child device of the power station."""
    await setup_integration(hass, mock_config_entry)

    parent = device_registry.async_get_device_by_identifier(
        (DOMAIN, SERIAL), mock_config_entry.entry_id
    )
    assert parent is not None
    battery = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, f"{SERIAL}_battery"), mock_config_entry.entry_id
    )
    assert battery is not None
    assert battery.parent_device_id == parent.id
    assert battery.name == "Built-in battery"
    entity = entity_registry.async_get(VOLTAGE_ENTITY)
    assert entity is not None
    assert entity.device_id == battery.id


async def test_built_in_battery_entity_keeps_its_entity_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An entity set up on the power station moves to the battery as it was."""
    mock_config_entry.add_to_hass(hass)
    power_station = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, SERIAL)}
    )
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{SERIAL}_b_v",
        config_entry=mock_config_entry,
        device_id=power_station.id,
        suggested_object_id="balco_260_battery_voltage",
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity = entity_registry.async_get("sensor.balco_260_battery_voltage")
    assert entity is not None
    battery = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, f"{SERIAL}_battery"), mock_config_entry.entry_id
    )
    assert battery is not None
    assert entity.device_id == battery.id
    assert hass.states.get(VOLTAGE_ENTITY) is None


async def test_setup_retry_when_device_unresponsive(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A device that answers nothing puts the entry in setup retry."""
    mock_modbus_unit.fail_requests(ModbusTimeoutError("timed out"))

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "device_unreachable"


async def test_setup_retry_when_bms_version_unreadable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A BMS version that can't be read puts the entry in setup retry."""
    mock_modbus_unit.fail_read(BMS_COUNT_ADDRESS, ModbusTimeoutError("timed out"))

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == (
        "battery_firmware_unreadable"
    )
    assert mock_config_entry.error_reason_translation_placeholders is None


async def test_setup_error_when_link_settings_are_in_use(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Another integration holding the device on other link settings is fatal."""
    with patch(
        "homeassistant.components.bluetti_modbus.async_get_unit",
        side_effect=ModbusDeviceInUseError(
            "already in use with different link settings"
        ),
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "link_settings_in_use"
    assert mock_config_entry.error_reason_translation_placeholders is None


async def test_setup_error_for_an_unrelated_error_is_not_link_settings_in_use(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Only the dedicated error is reported as link settings in use."""
    with patch(
        "homeassistant.components.bluetti_modbus.async_get_unit",
        side_effect=HomeAssistantError("other"),
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key is None


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _readings_logs(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == COORDINATOR_LOGGER
        and record.levelno >= logging.INFO
        and "readings" in record.getMessage()
    ]


@pytest.mark.parametrize(
    ("request_error", "teardown_error", "failure_log"),
    [
        pytest.param(
            ModbusTimeoutError("link died"),
            None,
            (logging.INFO, UNREACHABLE_LOG),
            id="dead_link",
        ),
        pytest.param(
            ModbusConnectionError("connection lost"),
            None,
            (logging.INFO, UNREACHABLE_LOG),
            id="connection_lost",
        ),
        pytest.param(
            ModbusProtocolError("garbled reply"),
            None,
            (logging.INFO, UNREACHABLE_LOG),
            id="garbled_reply",
        ),
        pytest.param(
            TimeoutError(),
            None,
            (logging.INFO, UNREACHABLE_LOG),
            id="read_budget_expired",
        ),
        pytest.param(
            ModbusTimeoutError("link died"),
            ModbusConnectionError("teardown failed"),
            (logging.INFO, UNREACHABLE_LOG),
            id="teardown_fails",
        ),
        pytest.param(
            AcknowledgeError(),
            None,
            (logging.ERROR, COMMUNICATION_ERROR_LOG),
            id="still_busy",
        ),
        pytest.param(
            ServerDeviceFailureError(),
            None,
            (logging.ERROR, COMMUNICATION_ERROR_LOG),
            id="device_failure",
        ),
    ],
)
async def test_failed_refresh_goes_unavailable_then_recovers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
    request_error: Exception,
    teardown_error: Exception | None,
    failure_log: tuple[int, str],
) -> None:
    """A device that can't be read goes unavailable, then recovers.

    The failure is logged once, at info level when the device cannot be
    reached, and the recovery once at info level.
    """
    await setup_integration(hass, mock_config_entry)

    mock_modbus_unit.fail_requests(request_error)
    with patch.object(mock_modbus_unit, "disconnect", side_effect=teardown_error):
        await _tick(hass, freezer)
        await _tick(hass, freezer)

    state = hass.states.get(VOLTAGE_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert _readings_logs(caplog) == [failure_log]

    mock_modbus_unit.fail_requests(None)
    await _tick(hass, freezer)

    state = hass.states.get(VOLTAGE_ENTITY)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE
    assert _readings_logs(caplog) == [
        failure_log,
        (logging.INFO, "Fetching Balco 260 readings data recovered"),
    ]


async def test_transient_busy_response_is_retried(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A device that asks for a retry once does not fail the refresh."""
    read_holding_registers = mock_modbus_unit.read_holding_registers
    attempts = 0

    async def busy_once(address: int, count: int) -> list[int]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise AcknowledgeError
        return await read_holding_registers(address, count)

    with patch.object(mock_modbus_unit, "read_holding_registers", busy_once):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(VOLTAGE_ENTITY)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


async def test_dead_link_on_the_retry_still_fails_the_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A device that goes fully silent right after asking for a retry still fails."""
    attempts = 0

    async def busy_then_dead(address: int, count: int) -> list[int]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise AcknowledgeError
        raise ModbusTimeoutError("link died")

    with patch.object(mock_modbus_unit, "read_holding_registers", busy_then_dead):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_identity_mismatch_goes_unavailable_until_resolved(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A different device at the address leaves the entities unavailable."""
    await setup_integration(hass, mock_config_entry)

    mock_modbus_unit.holding[SERIAL_ADDRESS] = 1
    await _tick(hass, freezer)

    state = hass.states.get(VOLTAGE_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert _readings_logs(caplog) == [
        (
            logging.ERROR,
            "Error fetching Balco 260 readings data: The device at this address "
            "is a different device than the one this entry was set up for",
        )
    ]

    mock_modbus_unit.holding[SERIAL_ADDRESS] = int(SERIAL)
    await _tick(hass, freezer)

    state = hass.states.get(VOLTAGE_ENTITY)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


async def test_excluded_fields_are_dropped_from_the_read_plan(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A field with no entity yet is not polled either, not just not created."""
    await setup_integration(hass, mock_config_entry)

    protection = get_device("balco260").get_field("b_protect")
    assert protection is not None
    assert mock_modbus_unit.read_events
    assert not any(
        event.address <= protection.address < event.address + event.count
        for event in mock_modbus_unit.read_events
    )


async def test_pack_summary_is_read_at_the_aggregate_unit(
    hass: HomeAssistant,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """The pack summary is read at unit 250, and not at the device's own."""
    await setup_integration(hass, mock_config_entry)

    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    assert [(event.address, event.count) for event in summary.read_events] == [
        (51001, 8)
    ]
    assert not any(
        event.address <= 51008 and event.address + event.count > 51001
        for event in mock_modbus_unit.read_events
    )


async def test_pack_summary_failure_leaves_only_its_sensors_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The readings and controls stay available without the pack summary."""
    await setup_integration(hass, mock_config_entry)
    assert _unavailable_entities(hass) == set()

    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    summary.fail_requests(ModbusTimeoutError("timed out"))
    await _tick(hass, freezer)
    await _tick(hass, freezer)

    assert _unavailable_entities(hass) == PACK_SUMMARY_ENTITIES
    # Logged once, however many polls miss the summary.
    assert caplog.text.count("The battery pack summary is unavailable") == 1

    summary.fail_requests(None)
    await _tick(hass, freezer)
    await _tick(hass, freezer)

    assert _unavailable_entities(hass) == set()
    assert caplog.text.count("The battery pack summary is back online") == 1


async def test_setup_without_the_pack_summary(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The entry loads without the pack summary, read once it answers."""
    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    summary.fail_requests(ModbusTimeoutError("timed out"))
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert _unavailable_entities(hass) == PACK_SUMMARY_ENTITIES

    summary.fail_requests(None)
    await _tick(hass, freezer)

    assert _unavailable_entities(hass) == set()


@pytest.mark.parametrize(
    ("error", "attempts"),
    [
        pytest.param(ModbusTimeoutError("timed out"), 1, id="timeout"),
        pytest.param(ModbusProtocolError("truncated"), 2, id="protocol"),
        pytest.param(ModbusConnectionError("lost"), 2, id="connection"),
        pytest.param(AcknowledgeError(), 2, id="busy"),
    ],
)
async def test_pack_summary_is_retried_once_without_disconnecting(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    error: Exception,
    attempts: int,
) -> None:
    """A failing summary is read again once, unless it timed out, on the same link."""
    await setup_integration(hass, mock_config_entry)
    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    summary.fail_requests(error)
    summary.read_events.clear()

    await _tick(hass, freezer)

    assert len(summary.read_events) == attempts
    assert summary.connected
    assert _unavailable_entities(hass) == PACK_SUMMARY_ENTITIES


async def test_wrong_device_is_reported_without_the_pack_summary(
    hass: HomeAssistant,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """Another device at the address is reported before its summary is read."""
    mock_modbus_unit.holding[SERIAL_ADDRESS] = 1
    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    summary.fail_requests(ModbusTimeoutError("timed out"))
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "wrong_device"
    assert summary.read_events == []
