"""Integration tests for YoLink actions and device errors."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from yolink.const import (
    ATTR_DEVICE_DIMMER,
    ATTR_DEVICE_LOCK_V2,
    ATTR_DEVICE_MULTI_CAPS_LEAK_SENSOR,
    ATTR_DEVICE_SPEAKER_HUB,
    ATTR_DEVICE_SPRINKLER,
    ATTR_DEVICE_SPRINKLER_V2,
    ATTR_DEVICE_SWITCH,
)
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.exception import (
    YoLinkAuthFailError,
    YoLinkClientError,
    YoLinkConnectionError,
)
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.yolink.const import DOMAIN, YOLINK_EVENT
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


async def setup_device(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    home: MagicMock,
    device_type: str,
    state: dict[str, Any],
) -> tuple[MagicMock, str]:
    """Set up a real device backed by a mocked YoLink client."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={"state": state, "reportAt": dt_util.utcnow().isoformat()},
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="device", name="Device", token="token", type=device_type
        ),
        client,
    )
    home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = dr.async_get(hass)
    device_entry = registry.async_get_device_by_identifier(
        (DOMAIN, device.id), entry.entry_id
    )
    assert device_entry is not None
    client.execute.reset_mock()
    return client, device_entry.id


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_play(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Play a message on a registered SpeakerHub."""
    client, device_id = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPEAKER_HUB,
        {"options": {"volume": 8}},
    )
    await hass.services.async_call(
        DOMAIN,
        "play_on_speaker_hub",
        {
            "target_device": device_id,
            "message": "hello",
            "repeat": 2,
            "volume": 5,
            "tone": "alarm",
        },
        blocking=True,
    )
    client.execute.assert_awaited_once()
    request = client.execute.await_args.kwargs["bsdp"]
    assert request["method"] == "SpeakerHub.playAudio"
    assert request["params"] == {
        "message": "hello",
        "repeat": 2,
        "volume": 5,
        "tone": "Alarm",
    }


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_service_rejects_non_speaker(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Reject a valid YoLink device that is not a speaker."""
    client, device_id = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "play_on_speaker_hub",
            {"target_device": device_id, "message": "hello"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "invalid_speaker_hub"
    client.execute.assert_not_awaited()


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(YoLinkConnectionError("offline"), id="connection"),
        pytest.param(YoLinkClientError("000202", "failed"), id="client"),
    ],
)
async def test_command_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    error: Exception,
) -> None:
    """A device command failure reaches the caller without changing state."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    client.execute.side_effect = error
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch", "turn_on", {ATTR_ENTITY_ID: "switch.device"}, blocking=True
        )
    assert hass.states.get("switch.device").state == "off"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_volume(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Change the default SpeakerHub volume."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPEAKER_HUB,
        {"online": True, "options": {"volume": 8}},
    )
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: "number.device_volume", "value": 5},
        blocking=True,
    )
    client.execute.assert_awaited_once()
    request = client.execute.await_args.kwargs["bsdp"]
    assert request["method"] == "SpeakerHub.setOption"
    assert request["params"] == {"volume": 5}
    assert hass.states.get("number.device_volume").state == "5.0"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_sprinkler_mode(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Change the sprinkler operating mode."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPRINKLER,
        {"state": {"mode": "manual"}},
    )
    client.execute.return_value = BRDP(code="000000", data={"state": {"mode": "auto"}})
    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: "select.device_mode", "option": "auto"},
        blocking=True,
    )
    client.execute.assert_awaited_once()
    request = client.execute.await_args.kwargs["bsdp"]
    assert request["method"] == "Sprinkler.setState"
    assert request["params"] == {"state": {"mode": "auto"}}
    assert hass.states.get("select.device_mode").state == "auto"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    "action",
    [pytest.param("open_cover", id="open"), pytest.param("close_cover", id="close")],
)
async def test_garage_door_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    action: str,
) -> None:
    """The garage controller toggles while the paired sensor supplies its state."""
    garage_client = MagicMock(spec=YoLinkHttpClient)
    sensor_client = MagicMock(spec=YoLinkHttpClient)
    garage_client.execute.return_value = BRDP(
        code="000000",
        data={"state": {"state": "open"}, "reportAt": dt_util.utcnow().isoformat()},
    )
    sensor_client.execute.return_value = BRDP(
        code="000000",
        data={"state": {"state": "closed"}, "reportAt": dt_util.utcnow().isoformat()},
    )
    garage = create_device(
        YoLinkDeviceMode(
            deviceId="garage", name="Garage", token="token", type="GarageDoor"
        ),
        garage_client,
    )
    sensor = create_device(
        YoLinkDeviceMode(
            deviceId="sensor",
            name="Door",
            token="token",
            type="DoorSensor",
            parentDeviceId="garage",
        ),
        sensor_client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [garage, sensor]
    mock_yolink_home.return_value.get_device.return_value = sensor
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("cover.garage").state == "closed"
    garage_client.execute.reset_mock()
    await hass.services.async_call(
        "cover", action, {ATTR_ENTITY_ID: "cover.garage"}, blocking=True
    )
    garage_client.execute.assert_awaited_once()
    assert (
        garage_client.execute.await_args.kwargs["bsdp"]["method"] == "GarageDoor.toggle"
    )
    assert hass.states.get("cover.garage").state == "closed"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_garage_without_paired_sensor(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A garage door with no paired sensor has an unknown state."""
    await setup_device(
        hass, mock_config_entry, mock_yolink_home, "GarageDoor", {"state": "open"}
    )
    assert hass.states.get("cover.device").state == "unknown"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("action", "parameters", "method", "expected"),
    [
        pytest.param(
            "set_hvac_mode",
            {"hvac_mode": "cool"},
            "Thermostat.setState",
            [{"mode": "cool"}],
            id="mode",
        ),
        pytest.param(
            "set_temperature",
            {"target_temp_low": 18, "target_temp_high": 24},
            "Thermostat.setState",
            [{"lowTemp": 18}, {"highTemp": 24}],
            id="temperature",
        ),
        pytest.param(
            "set_preset_mode",
            {"preset_mode": "eco"},
            "Thermostat.setECO",
            [{"mode": "on"}],
            id="preset",
        ),
    ],
)
async def test_thermostat_actions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    action: str,
    parameters: dict[str, Any],
    method: str,
    expected: list[dict[str, Any]],
) -> None:
    """Test thermostat action requests through HA services."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        "Thermostat",
        {
            "state": {"mode": "heat", "temperature": 20, "fan": "auto"},
            "eco": {"mode": "on"},
        },
    )
    await hass.services.async_call(
        "climate",
        action,
        {ATTR_ENTITY_ID: "climate.device", **parameters},
        blocking=True,
    )
    requests = [call.kwargs["bsdp"] for call in client.execute.await_args_list]
    assert [
        request["params"] for request in requests if request["method"] == method
    ] == expected


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_service_rejects_unloaded_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Reject a speaker whose config entry is not loaded."""
    _, device_id = await setup_device(
        hass, mock_config_entry, mock_yolink_home, ATTR_DEVICE_SPEAKER_HUB, {}
    )
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "play_on_speaker_hub",
            {"target_device": device_id, "message": "hello"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "invalid_config_entry"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_refresh_connection_error(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A failed device refresh makes the entity unavailable."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    client.execute.side_effect = YoLinkConnectionError("offline")
    assert await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {ATTR_ENTITY_ID: "switch.device"},
        blocking=True,
    )
    assert hass.states.get("switch.device").state == "unavailable"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("report", "expected_state"),
    [
        pytest.param({"state": {"waterDetection": "leak"}}, "on", id="leak"),
        pytest.param(
            {"state": {"waterDetection": "normal"}, "waterDetectionMode": "WaterPeak"},
            "on",
            id="water-peak",
        ),
        pytest.param(
            {"state": {"waterDetection": "leak"}, "alarm": ["Alert.DetectorError"]},
            "unavailable",
            id="detector-error",
        ),
        pytest.param(
            {
                "state": {"waterDetection": "leak"},
                "alarmState": {"detectorError": True},
            },
            "unavailable",
            id="alarm-state-error",
        ),
    ],
)
async def test_leak_sensor_reports(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    report: dict[str, Any],
    expected_state: str,
) -> None:
    """Test water detection modes and detector errors."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_MULTI_CAPS_LEAK_SENSOR,
        {"state": {"waterDetection": "normal"}},
    )
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, report)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.device_moisture").state == expected_state


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_command_authentication_failure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A rejected device command starts reauthentication."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    client.execute.side_effect = YoLinkAuthFailError("010104", "expired")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch", "turn_on", {ATTR_ENTITY_ID: "switch.device"}, blocking=True
        )
    await hass.async_block_till_done()
    assert (
        len(list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1
    )
    assert hass.states.get("switch.device").state == "off"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_refresh_authentication_failure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A rejected device refresh starts reauthentication."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    client.execute.side_effect = YoLinkAuthFailError("010104", "expired")
    assert await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {ATTR_ENTITY_ID: "switch.device"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        len(list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1
    )


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_dimmer_brightness(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Convert brightness between YoLink and Home Assistant scales."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_DIMMER,
        {"state": "open", "brightness": 50},
    )
    assert hass.states.get("light.device").attributes["brightness"] == 128
    await hass.services.async_call(
        "light",
        "turn_on",
        {ATTR_ENTITY_ID: "light.device", "brightness": 204},
        blocking=True,
    )
    client.execute.assert_awaited_once()
    assert client.execute.await_args.kwargs["bsdp"]["params"] == {
        "state": "open",
        "brightness": 80,
    }
    assert hass.states.get("light.device").attributes["brightness"] == 204


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_lock_v2_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Update a second-generation lock from its nested state."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_LOCK_V2,
        {"state": {"lock": "unlocked"}},
    )
    assert hass.states.get("lock.device").state == "unlocked"
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"state": {"lock": "locked"}})
    await hass.async_block_till_done()
    assert hass.states.get("lock.device").state == "locked"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("action", "running", "expected_state"),
    [
        pytest.param("open_valve", True, "open", id="open"),
        pytest.param("close_valve", False, "closed", id="close"),
    ],
)
async def test_sprinkler_v2_valve(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    action: str,
    running: bool,
    expected_state: str,
) -> None:
    """Operate a second-generation sprinkler valve."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPRINKLER_V2,
        {"state": {"running": False}},
    )
    await hass.services.async_call(
        "valve", action, {ATTR_ENTITY_ID: "valve.device_valve"}, blocking=True
    )
    client.execute.assert_awaited_once()
    request = client.execute.await_args.kwargs["bsdp"]
    assert request["method"] == "SprinklerV2.setState"
    assert request["params"] == {"running": running}
    assert hass.states.get("valve.device_valve").state == expected_state


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_sprinkler_missing_mode_and_recovery(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Mark the sprinkler unavailable without its mode and restore it on a report."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPRINKLER,
        {"state": {"mode": "manual", "watering": {"left": 1, "total": 1}}},
    )
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"valve": True})
    await hass.async_block_till_done()
    assert hass.states.get("valve.device_valve").state == "unavailable"
    listener.on_message(device, {"valve": True, "state": {"mode": "manual"}})
    await hass.async_block_till_done()
    assert hass.states.get("valve.device_valve").state == "open"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_empty_battery_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A zero battery report maps to zero percent."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        "THSensor",
        {"temperature": 20, "battery": 0},
    )
    assert hass.states.get("sensor.device_battery").state == "0"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_volume_partial_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Retain the speaker volume when an unrelated report omits options."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPEAKER_HUB,
        {"online": True, "options": {"volume": 8}},
    )
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"online": True})
    await hass.async_block_till_done()
    assert hass.states.get("number.device_volume").state == "8"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_multi_outlet_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Expose separate switch states for the outlets."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        "MultiOutlet",
        {"state": ["open", "close"]},
    )
    assert hass.states.get("switch.device_plug_1").state == "on"
    assert hass.states.get("switch.device_plug_2").state == "off"
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"state": ["close", "open"]})
    await hass.async_block_till_done()
    assert hass.states.get("switch.device_plug_1").state == "off"
    assert hass.states.get("switch.device_plug_2").state == "on"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_garage_partial_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A garage report without a door state keeps the previous state."""
    await setup_device(
        hass, mock_config_entry, mock_yolink_home, "GarageDoor", {"state": "open"}
    )
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"battery": 3})
    await hass.async_block_till_done()
    assert hass.states.get("cover.device").state == "unknown"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_water_meter_valve_not_operable_in_mode_a(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Reject valve commands when a water meter is in network mode A."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={
            "state": {"state": {"valve": "closed"}, "loraInfo": {"devNetType": "A"}},
            "reportAt": dt_util.utcnow().isoformat(),
        },
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="meter",
            name="Meter",
            token="token",
            type="WaterMeterController",
            modelName="YS5009-UC",
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client.execute.reset_mock()
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            "valve",
            "open_valve",
            {ATTR_ENTITY_ID: "valve.meter_valve_state"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "valve_inoperable_currently"
    client.execute.assert_not_awaited()


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_report_after_device_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Ignore button reports after the remote's device registry entry is removed."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000", data={"state": {}, "reportAt": dt_util.utcnow().isoformat()}
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="remote",
            name="Remote",
            token="token",
            type="SmartRemoter",
            modelName="YS3604-UC",
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "remote"), mock_config_entry.entry_id
    )
    assert entry is not None
    device_registry.async_remove_device(entry.id)
    events = async_capture_events(hass, YOLINK_EVENT)
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"event": {"type": "Press", "keyMask": 1}})
    await hass.async_block_till_done()
    assert not events
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    listener.on_message(device, {"event": {"type": "Press", "keyMask": 1}})
    await hass.async_block_till_done()
    assert not events
