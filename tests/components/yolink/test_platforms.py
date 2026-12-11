"""Tests for YoLink device platforms."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from yolink.const import (
    ATTR_DEVICE_DIMMER,
    ATTR_DEVICE_DOOR_SENSOR,
    ATTR_DEVICE_LEAK_SENSOR,
    ATTR_DEVICE_LOCK,
    ATTR_DEVICE_MOTION_SENSOR,
    ATTR_DEVICE_SIREN,
    ATTR_DEVICE_SWITCH,
)
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.climate import PRESET_ECO, PRESET_NONE
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    (
        "device_type",
        "initial",
        "report",
        "entity_id",
        "initial_state",
        "reported_state",
    ),
    [
        pytest.param(
            ATTR_DEVICE_DOOR_SENSOR,
            "closed",
            "open",
            "binary_sensor.test_device_door",
            "off",
            "on",
            id="door",
        ),
        pytest.param(
            ATTR_DEVICE_MOTION_SENSOR,
            "normal",
            "alert",
            "binary_sensor.test_device_motion",
            "off",
            "on",
            id="motion",
        ),
        pytest.param(
            ATTR_DEVICE_LEAK_SENSOR,
            "normal",
            "alert",
            "binary_sensor.test_device_moisture",
            "off",
            "on",
            id="leak",
        ),
        pytest.param(
            ATTR_DEVICE_DIMMER,
            "close",
            "open",
            "light.test_device",
            "off",
            "on",
            id="dimmer",
        ),
        pytest.param(
            ATTR_DEVICE_LOCK,
            "unlocked",
            "locked",
            "lock.test_device",
            "unlocked",
            "locked",
            id="lock",
        ),
        pytest.param(
            ATTR_DEVICE_SIREN,
            "normal",
            "alert",
            "siren.test_device",
            "off",
            "on",
            id="siren",
        ),
        pytest.param(
            ATTR_DEVICE_SWITCH,
            "close",
            "open",
            "switch.test_device",
            "off",
            "on",
            id="switch",
        ),
    ],
)
async def test_device_report_updates_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    initial: str,
    report: str,
    entity_id: str,
    initial_state: str,
    reported_state: str,
) -> None:
    """Test a device report updates the entity exposed by Home Assistant."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={"state": {"state": initial}, "reportAt": dt_util.utcnow().isoformat()},
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="test-device", name="Test Device", token="token", type=device_type
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == initial_state

    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"state": report})
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == reported_state


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_switch_recovers_availability_on_button_report(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Restore switch availability when a button report has no relay state."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={"state": {"state": "close"}, "reportAt": dt_util.utcnow().isoformat()},
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="test-device",
            name="Test Device",
            token="token",
            type=ATTR_DEVICE_SWITCH,
            modelName="YS5708-UC",
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "switch.test_device"
    assert hass.states.get(entity_id).state == STATE_OFF

    freezer.tick(timedelta(seconds=device.keepalive_time + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    device.update_last_report_at(dt_util.utcnow())
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"event": {"type": "Press", "keyMask": 1}})
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_type", "domain", "initial", "action", "expected_state"),
    [
        pytest.param(
            ATTR_DEVICE_DIMMER, "light", "close", "turn_on", "on", id="light-on"
        ),
        pytest.param(
            ATTR_DEVICE_DIMMER, "light", "open", "turn_off", "off", id="light-off"
        ),
        pytest.param(
            ATTR_DEVICE_SWITCH, "switch", "close", "turn_on", "on", id="switch-on"
        ),
        pytest.param(
            ATTR_DEVICE_SWITCH, "switch", "open", "turn_off", "off", id="switch-off"
        ),
        pytest.param(ATTR_DEVICE_LOCK, "lock", "unlocked", "lock", "locked", id="lock"),
        pytest.param(
            ATTR_DEVICE_LOCK, "lock", "locked", "unlock", "unlocked", id="unlock"
        ),
        pytest.param(
            ATTR_DEVICE_SIREN, "siren", "normal", "turn_on", "on", id="siren-on"
        ),
        pytest.param(
            ATTR_DEVICE_SIREN, "siren", "alert", "turn_off", "off", id="siren-off"
        ),
    ],
)
async def test_device_actions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    domain: str,
    initial: str,
    action: str,
    expected_state: str,
) -> None:
    """Test entity actions send a device command and update the HA state."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={"state": {"state": initial}, "reportAt": dt_util.utcnow().isoformat()},
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="test-device", name="Test Device", token="token", type=device_type
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entity_id = f"{domain}.test_device"
    assert hass.states.get(entity_id) is not None
    client.execute.reset_mock()

    await hass.services.async_call(
        domain, action, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    client.execute.assert_awaited_once()
    assert (
        client.execute.await_args.kwargs["bsdp"]["method"] == f"{device_type}.setState"
    )
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == expected_state


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_thermostat_report_and_fan_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Test thermostat reports and fan control through Home Assistant."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={
            "state": {
                "state": {"mode": "heat", "temperature": 20, "fan": "auto"},
                "eco": {"mode": "on"},
            },
            "reportAt": dt_util.utcnow().isoformat(),
        },
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="thermostat", name="Thermostat", token="token", type="Thermostat"
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entity_id = "climate.thermostat"
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == "heat"
    assert state.attributes["current_temperature"] == 20

    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(
        device, {"state": {"mode": "cool", "temperature": 23, "fan": "auto"}}
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == "cool"
    assert state.attributes["current_temperature"] == 23

    client.execute.reset_mock()
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {ATTR_ENTITY_ID: entity_id, "fan_mode": "on"},
        blocking=True,
    )
    client.execute.assert_awaited_once()
    assert client.execute.await_args.kwargs["bsdp"]["method"] == "Thermostat.setState"
    assert (state := hass.states.get(entity_id)) is not None
    assert state.attributes["fan_mode"] == "on"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("eco_mode", "expected_preset"),
    [
        pytest.param("on", PRESET_NONE, id="normal"),
        pytest.param("off", PRESET_ECO, id="eco"),
    ],
)
async def test_thermostat_initial_report_without_eco(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    eco_mode: str,
    expected_preset: str,
) -> None:
    """Create a thermostat before its preset mode is reported."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={
            "state": {"state": {"mode": "heat", "temperature": 20, "fan": "auto"}},
            "reportAt": dt_util.utcnow().isoformat(),
        },
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="thermostat", name="Thermostat", token="token", type="Thermostat"
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "climate.thermostat"
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == "heat"
    assert state.attributes["preset_mode"] is None

    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"eco": {"mode": eco_mode}})
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.attributes["preset_mode"] == expected_preset
