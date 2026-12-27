"""Tests for the Airobot VU coordinator."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from modbus_connection.mock import MockModbusConnection
from pyairobotmodbus.exceptions import (
    AirobotConnectionError,
    AirobotReadError,
    AirobotTimeoutError,
)
from pyairobotmodbus.models import AirobotData as VUData, AirobotIdentity
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.airobot.const import DOMAIN
from homeassistant.components.modbus import ModbusDeviceInUseError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir

CO2_ENTITY = "sensor.airobot_ventilation_01234567_carbon_dioxide"


async def _list_modbus_connections(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> list[dict]:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "modbus/connections/list"})
    return (await client.receive_json())["result"]["connections"]


@pytest.mark.usefixtures("init_vu_integration")
async def test_vu_setup_entry_success(
    hass: HomeAssistant, mock_vu_config_entry: MockConfigEntry
) -> None:
    """Test successful setup of a VU config entry."""
    assert mock_vu_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("init_vu_integration")
async def test_vu_shares_modbus_connection(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_vu_config_entry: MockConfigEntry,
) -> None:
    """Test the unit is reached over the Modbus integration's shared connection."""
    assert await _list_modbus_connections(hass, hass_ws_client) == [
        {
            "endpoint": ["tcp", "192.168.1.200", 502],
            "connected": False,
            "source": "config_entry",
            "units": {mock_vu_config_entry.entry_id: [1]},
        }
    ]

    await hass.config_entries.async_unload(mock_vu_config_entry.entry_id)
    await hass.async_block_till_done()

    # Unloading releases the unit, closing the connection behind it
    assert await _list_modbus_connections(hass, hass_ws_client) == []


@pytest.mark.parametrize(
    ("method_name", "exception"),
    [
        pytest.param(
            "async_get_identity",
            AirobotReadError("Illegal address"),
            id="identity_read_error",
        ),
        pytest.param(
            "async_get_identity",
            AirobotConnectionError("Connection failed"),
            id="identity_connection_error",
        ),
        pytest.param(
            "async_get_data",
            AirobotConnectionError("Connection failed"),
            id="data_connection_error",
        ),
        pytest.param(
            "async_get_data",
            AirobotTimeoutError("Timeout"),
            id="data_timeout",
        ),
    ],
)
async def test_vu_setup_entry_exceptions(
    hass: HomeAssistant,
    mock_vu_client: AsyncMock,
    mock_vu_config_entry: MockConfigEntry,
    method_name: str,
    exception: Exception,
) -> None:
    """Test VU setup fails with connection exceptions."""
    mock_vu_config_entry.add_to_hass(hass)
    getattr(mock_vu_client, method_name).side_effect = exception

    await hass.config_entries.async_setup(mock_vu_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_vu_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_vu_setup_fails_on_modbus_link_conflict(
    hass: HomeAssistant, mock_vu_config_entry: MockConfigEntry
) -> None:
    """Test setup stops when the unit is held over different link settings."""
    mock_vu_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.airobot.async_get_unit",
        side_effect=ModbusDeviceInUseError("Modbus device is already in use"),
    ):
        await hass.config_entries.async_setup(mock_vu_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_vu_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_vu_config_entry.error_reason_translation_key == "modbus_link_conflict"
    assert mock_vu_config_entry.error_reason_translation_placeholders == {
        "host": mock_vu_config_entry.data[CONF_HOST]
    }


@pytest.mark.parametrize(
    ("mac", "connections"),
    [
        pytest.param(
            "aa:bb:cc:dd:ee:ff",
            {(dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")},
            id="ethernet",
        ),
        pytest.param("00:00:00:00:00:00", set(), id="zero"),
        pytest.param("ff:ff:ff:ff:ff:ff", set(), id="broadcast"),
    ],
)
async def test_vu_device_serial_number(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_vu_config_entry: MockConfigEntry,
    mock_vu_client: AsyncMock,
    mac: str,
    connections: set[tuple[str, str]],
) -> None:
    """Test the serial identifies the device even without a usable MAC."""
    mock_vu_client.async_get_identity.return_value = AirobotIdentity(
        serial_number="01234567", mac_address=mac
    )
    mock_vu_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_vu_config_entry.entry_id)
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "01234567"), mock_vu_config_entry.entry_id
    )
    assert device is not None
    assert device.serial_number == "01234567"
    assert device.connections == connections


OTHER_UNIT = AirobotIdentity(serial_number="07654321", mac_address="11:22:33:44:55:66")


async def test_vu_setup_retries_when_another_unit_answers(
    hass: HomeAssistant,
    mock_vu_client: AsyncMock,
    mock_vu_config_entry: MockConfigEntry,
) -> None:
    """Test setup waits while a different unit answers at the entry's host."""
    mock_vu_client.async_get_identity.return_value = OTHER_UNIT
    mock_vu_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_vu_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_vu_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_vu_client.async_get_data.assert_not_called()


@pytest.mark.parametrize(
    ("serial_low", "serial_high", "expect_repair"),
    [
        pytest.param(0x1234, 0x0123, True, id="different_unit"),
        pytest.param(0, 0, False, id="zero_serial"),
    ],
)
async def test_vu_explicit_disconnect(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_vu_data: VUData,
    mock_vu_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    serial_low: int,
    serial_high: int,
    expect_repair: bool,
) -> None:
    """Test only a valid mismatched serial raises a repair after a silent disconnect."""
    connection = MockModbusConnection()
    unit = connection.for_unit(1)
    unit.input.update(
        {3000: 0x4567, 3001: 0x0123, 3002: 0xBBAA, 3003: 0xDDCC, 3004: 0xFFEE}
    )
    mock_vu_config_entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.airobot.async_get_unit", return_value=unit),
        patch(
            "pyairobotmodbus.AirobotModbusClient.async_get_data",
            return_value=mock_vu_data,
        ) as get_data,
    ):
        await hass.config_entries.async_setup(mock_vu_config_entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get(CO2_ENTITY).state == "450"
        await connection.disconnect()
        unit.input.update({3000: serial_low, 3001: serial_high})
        for _ in range(2):
            freezer.tick(timedelta(seconds=30))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)
            assert hass.states.get(CO2_ENTITY).state == STATE_UNAVAILABLE
        get_data.assert_awaited_once()
        issue_id = f"wrong_ventilation_unit_{mock_vu_config_entry.entry_id}"
        assert (
            issue_registry.async_get_issue(DOMAIN, issue_id) is not None
        ) is expect_repair

        unit.input.update({3000: 0x4567, 3001: 0x0123})
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(CO2_ENTITY).state == "450"
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_vu_identity_rechecked_after_link_drop(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_vu_client: AsyncMock,
    mock_vu_config_entry: MockConfigEntry,
) -> None:
    """Test the unit's identity is checked again once the link drops."""
    connection = MockModbusConnection()
    mock_vu_client.connected = True
    mock_vu_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.airobot.async_get_unit",
        return_value=connection.for_unit(1),
    ):
        await hass.config_entries.async_setup(mock_vu_config_entry.entry_id)
        await hass.async_block_till_done()

    async def _poll() -> None:
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert hass.states.get(CO2_ENTITY).state != STATE_UNAVAILABLE

    # While the link stays up, the identity is not read again
    await _poll()
    assert mock_vu_client.async_get_identity.call_count == 1

    def _drop_during_read() -> VUData:
        connection.simulate_connection_lost()
        return mock_vu_client.async_get_data.return_value

    mock_vu_client.async_get_data.side_effect = _drop_during_read
    await _poll()
    assert hass.states.get(CO2_ENTITY).state == STATE_UNAVAILABLE

    mock_vu_client.async_get_data.side_effect = None
    mock_vu_client.async_get_identity.return_value = OTHER_UNIT
    await _poll()
    assert mock_vu_client.async_get_identity.call_count == 2
    assert hass.states.get(CO2_ENTITY).state == STATE_UNAVAILABLE
    issue_id = f"wrong_ventilation_unit_{mock_vu_config_entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.config_entry_id == mock_vu_config_entry.entry_id

    # The same serial is accepted even if the network interface changed.
    mock_vu_client.async_get_identity.return_value = AirobotIdentity(
        serial_number="01234567", mac_address="11:22:33:44:55:66"
    )
    await _poll()
    assert hass.states.get(CO2_ENTITY).state != STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_vu_link_drop_during_identity_check(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_vu_client: AsyncMock,
    mock_vu_config_entry: MockConfigEntry,
) -> None:
    """Test readings are discarded if the link drops during the identity check."""
    connection = MockModbusConnection()
    mock_vu_client.connected = True
    mock_vu_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.airobot.async_get_unit",
        return_value=connection.for_unit(1),
    ):
        await hass.config_entries.async_setup(mock_vu_config_entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.get(CO2_ENTITY).state == "450"

    def _drop_during_check() -> AirobotIdentity:
        connection.simulate_connection_lost()
        return mock_vu_client.async_get_identity.return_value

    connection.simulate_connection_lost()
    mock_vu_client.async_get_identity.side_effect = _drop_during_check
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_vu_client.async_get_identity.call_count == 2
    assert hass.states.get(CO2_ENTITY).state == STATE_UNAVAILABLE

    mock_vu_client.async_get_identity.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_vu_client.async_get_identity.call_count == 3
    assert hass.states.get(CO2_ENTITY).state == "450"
