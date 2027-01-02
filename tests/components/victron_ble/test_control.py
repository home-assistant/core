"""Test the paired connection: the options flow and the number platform."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from home_assistant_bluetooth import BluetoothServiceInfo
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
from victron_ble_control import PairingError, VictronNotPaired, VictronSmartError

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberEntityCapabilityAttribute,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.victron_ble.const import CONF_ALLOW_CONTROL
from homeassistant.components.victron_ble.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState, ConfigFlowResult
from homeassistant.const import CONF_PIN, STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .fixtures import VICTRON_SOLAR_CHARGER_SERVICE_INFO, VICTRON_SOLAR_CHARGER_TOKEN

PIN = "123456"


@pytest.fixture
def service_info() -> BluetoothServiceInfo:
    """Return the service info of a charger."""
    return VICTRON_SOLAR_CHARGER_SERVICE_INFO


@pytest.fixture
def access_token() -> str:
    """Return the key of a charger."""
    return VICTRON_SOLAR_CHARGER_TOKEN


@pytest.fixture(autouse=True)
def bluetooth(enable_bluetooth: None) -> None:
    """Enable Bluetooth."""


@pytest.fixture(autouse=True)
def mock_charger(mock_config_entry: MockConfigEntry) -> Generator[MagicMock]:
    """Mock the library's charger."""
    charger = MagicMock(
        address=mock_config_entry.unique_id,
        charge_current_limit=20.0,
        max_charge_current=70.0,
        connect=AsyncMock(),
        read=AsyncMock(),
    )

    async def set_limit(value: float) -> None:
        charger.charge_current_limit = value

    charger.set_charge_current_limit = AsyncMock(side_effect=set_limit)
    with (
        patch(
            "homeassistant.components.victron_ble.coordinator.Charger",
            return_value=charger,
        ),
        patch(
            "homeassistant.components.victron_ble.config_flow.Charger",
            return_value=charger,
        ),
    ):
        yield charger


async def setup_entry(
    hass: HomeAssistant, entry: MockConfigEntry, control: bool
) -> None:
    """Set up the entry with control on or off."""
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_CONTROL: control})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def submit(
    hass: HomeAssistant, entry: MockConfigEntry, user_input: dict[str, Any]
) -> ConfigFlowResult:
    """Open the options and submit them."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


def number_entity(hass: HomeAssistant) -> str:
    """Return the entity ID of the only number."""
    (entity_id,) = hass.states.async_entity_ids(NUMBER_DOMAIN)
    return entity_id


async def test_no_connection_without_control(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_charger: MagicMock
) -> None:
    """Test the charger is not connected to unless control is allowed."""
    await setup_entry(hass, mock_config_entry, False)

    assert not hass.states.async_entity_ids(NUMBER_DOMAIN)
    mock_charger.read.assert_not_called()


async def test_change_limit(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_charger: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test reading and changing the limit."""
    await setup_entry(hass, mock_config_entry, True)
    inject_bluetooth_service_info(hass, VICTRON_SOLAR_CHARGER_SERVICE_INFO)
    await hass.async_block_till_done()

    entity_id = number_entity(hass)
    state = hass.states.get(entity_id)
    assert state.state == "20.0"
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == 70
    assert (
        entity_registry.async_get(entity_id).unique_id
        == f"{mock_config_entry.unique_id}-charge_current_limit"
    )

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 15},
        blocking=True,
    )
    mock_charger.set_charge_current_limit.assert_awaited_once_with(15)
    assert hass.states.get(entity_id).state == "15.0"

    # The broadcast sensors and the number are on the same device
    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert {
        entity.domain
        for entity in er.async_entries_for_device(entity_registry, device.id)
    } == {NUMBER_DOMAIN, SENSOR_DOMAIN}

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_refused_change(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_charger: MagicMock
) -> None:
    """Test a refused change is reported and the old limit stays."""
    await setup_entry(hass, mock_config_entry, True)
    entity_id = number_entity(hass)
    mock_charger.set_charge_current_limit.side_effect = VictronSmartError("refused")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 15},
            blocking=True,
        )
    assert exc_info.value.translation_key == "write_failed"
    assert hass.states.get(entity_id).state == "20.0"


async def test_unreachable_charger(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_charger: MagicMock
) -> None:
    """Test the number appears after the first reading and follows the connection."""
    mock_charger.read.side_effect = VictronSmartError("no answer")
    mock_charger.charge_current_limit = None
    await setup_entry(hass, mock_config_entry, True)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not hass.states.async_entity_ids(NUMBER_DOMAIN)

    mock_charger.read.side_effect = None
    mock_charger.charge_current_limit = 20.0
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL * 1.1)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(number_entity(hass)).state == "20.0"

    mock_charger.read.side_effect = VictronSmartError("no answer")
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL * 2.3)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(number_entity(hass)).state == STATE_UNAVAILABLE


async def test_allow_control(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_charger: MagicMock
) -> None:
    """Test pairing with a PIN, which is not saved, and turning control off again."""
    await setup_entry(hass, mock_config_entry, False)

    result = await submit(
        hass, mock_config_entry, {CONF_ALLOW_CONTROL: True, CONF_PIN: PIN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_ALLOW_CONTROL: True}
    mock_charger.connect.assert_awaited_once_with(PIN)
    assert hass.states.get(number_entity(hass)).state == "20.0"

    # Already paired, so without a PIN
    result = await submit(hass, mock_config_entry, {CONF_ALLOW_CONTROL: True})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_charger.connect.assert_awaited_with(None)

    mock_charger.connect.reset_mock()
    result = await submit(hass, mock_config_entry, {CONF_ALLOW_CONTROL: False})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_ALLOW_CONTROL: False}
    mock_charger.connect.assert_not_called()


@pytest.mark.parametrize(
    ("pin", "side_effect", "error"),
    [
        ("12", None, "pin_format"),
        (PIN, PairingError("invalid_pin"), "invalid_pin"),
        (PIN, PairingError("not_in_range"), "not_in_range"),
        (PIN, PairingError("pairing_failed", "no agent"), "pairing_failed"),
        (PIN, VictronNotPaired("no"), "not_paired"),
        (PIN, VictronSmartError("no"), "cannot_connect"),
    ],
)
async def test_allow_control_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_charger: MagicMock,
    pin: str,
    side_effect: Exception | None,
    error: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test errors while pairing or connecting, and recovering from them."""
    await setup_entry(hass, mock_config_entry, False)
    mock_charger.connect.side_effect = side_effect

    result = await submit(
        hass, mock_config_entry, {CONF_ALLOW_CONTROL: True, CONF_PIN: pin}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    # Only this error sends the user to the log
    assert ("no agent" in caplog.text) is (error == "pairing_failed")
    assert mock_config_entry.options == {CONF_ALLOW_CONTROL: False}

    mock_charger.connect.side_effect = None
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_ALLOW_CONTROL: True, CONF_PIN: PIN}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
