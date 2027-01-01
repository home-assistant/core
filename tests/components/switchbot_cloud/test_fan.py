"""Tests for the SwitchBot Cloud fan platform."""

from unittest.mock import AsyncMock, call, patch

import pytest
from pytest_homeassistant.common import (
    async_load_json_object_fixture,
    snapshot_platform,
)
import switchbot_api
from switchbot_api import Device, SwitchBotAPI
from switchbot_api.fan import (
    BatteryCirculatorFan2ProCommands,
    BatteryCirculatorFanCommands,
    CirculatorFanCommands,
    StandingCirculatorFanCommands,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
)
from homeassistant.components.switchbot_cloud.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import (
    AIR_PURIFIER_INFO,
    BATTERY_CIRCULATOR_FAN_2_PRO_INFO,
    BATTERY_CIRCULATOR_FAN_INFO,
    CIRCULATOR_FAN_INFO,
    STANDING_FAN_INFO,
    configure_integration,
)

FAN_MODELS = (
    (CIRCULATOR_FAN_INFO, "fan.fan_1", CirculatorFanCommands, "baby"),
    (STANDING_FAN_INFO, "fan.standing_fan_1", StandingCirculatorFanCommands, "baby"),
    (
        BATTERY_CIRCULATOR_FAN_INFO,
        "fan.battery_fan_1",
        BatteryCirculatorFanCommands,
        "baby",
    ),
    (
        BATTERY_CIRCULATOR_FAN_2_PRO_INFO,
        "fan.device_1",
        BatteryCirculatorFan2ProCommands,
        "hurricane",
    ),
)
FAN_DEVICES = [(device, entity_id) for device, entity_id, _, _ in FAN_MODELS]


@pytest.mark.parametrize(
    ("device", "entity_id"),
    [*FAN_DEVICES, (AIR_PURIFIER_INFO, "fan.air_purifier_1")],
)
async def test_coordinator_data_is_none(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device: Device,
    entity_id: str,
) -> None:
    """Test that a device with no status is shown as unknown."""
    mock_list_devices.return_value = [device]
    mock_get_status.return_value = None

    entry = await configure_integration(hass)

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(("device", "entity_id"), FAN_DEVICES)
@pytest.mark.parametrize(
    ("status", "expected_state", "expected_percentage"),
    [
        ({"power": "on", "mode": "direct", "fanSpeed": "40"}, STATE_ON, 40),
        ({"powerState": "On", "mode": "natural", "fanSpeed": 40}, STATE_ON, None),
        ({"power": "off", "mode": "direct", "fanSpeed": 40}, STATE_OFF, None),
    ],
)
async def test_fan_status(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device: Device,
    entity_id: str,
    status: dict[str, str | int],
    expected_state: str,
    expected_percentage: int | None,
) -> None:
    """Test the power, preset, and speed reported in Home Assistant."""
    mock_list_devices.return_value = [device]
    mock_get_status.return_value = status
    await configure_integration(hass)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_state
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] == status["mode"]
    assert state.attributes.get("percentage") == expected_percentage


@pytest.mark.parametrize(("device", "entity_id", "commands", "preset"), FAN_MODELS)
async def test_fan_controls(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device: Device,
    entity_id: str,
    commands: type[
        CirculatorFanCommands
        | StandingCirculatorFanCommands
        | BatteryCirculatorFanCommands
        | BatteryCirculatorFan2ProCommands
    ],
    preset: str,
) -> None:
    """Test the cloud commands sent by each fan model."""
    mock_list_devices.return_value = [device]
    mock_get_status.return_value = {"power": "on", "mode": "direct", "fanSpeed": 40}
    await configure_integration(hass)

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        for service, data in (
            (FanService.TURN_ON, {}),
            (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 12}),
            (FanService.TURN_ON, {FanServiceArgument.PRESET_MODE: preset}),
            (FanService.SET_PERCENTAGE, {FanServiceArgument.PERCENTAGE: 32}),
            (FanService.SET_PRESET_MODE, {FanServiceArgument.PRESET_MODE: preset}),
            (FanService.TURN_OFF, {}),
            (FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 0}),
            (FanService.SET_PERCENTAGE, {FanServiceArgument.PERCENTAGE: 0}),
        ):
            await hass.services.async_call(
                FAN_DOMAIN,
                service,
                {TargetKey.ENTITY_ID: entity_id, **data},
                blocking=True,
            )

    device_id = device.device_id
    assert mock_send_command.await_args_list == [
        call(device_id, commands.ON, "command", "default"),
        call(device_id, commands.SET_WIND_MODE, "command", "direct"),
        call(device_id, commands.SET_WIND_SPEED, "command", "40"),
        call(device_id, commands.ON, "command", "default"),
        call(device_id, commands.SET_WIND_MODE, "command", "direct"),
        call(device_id, commands.SET_WIND_SPEED, "command", "12"),
        call(device_id, commands.ON, "command", "default"),
        call(device_id, commands.SET_WIND_MODE, "command", preset),
        call(device_id, commands.SET_WIND_SPEED, "command", "32"),
        call(device_id, commands.SET_WIND_MODE, "command", preset),
        call(device_id, commands.OFF, "command", "default"),
        call(device_id, commands.OFF, "command", "default"),
        call(device_id, commands.OFF, "command", "default"),
    ]


@pytest.mark.parametrize(("device", "entity_id", "commands", "preset"), FAN_MODELS)
async def test_turn_on_preserves_preset(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    device: Device,
    entity_id: str,
    commands: type[
        CirculatorFanCommands
        | StandingCirculatorFanCommands
        | BatteryCirculatorFanCommands
        | BatteryCirculatorFan2ProCommands
    ],
    preset: str,
) -> None:
    """Test that turning on without arguments preserves the current preset."""
    mock_list_devices.return_value = [device]
    mock_get_status.return_value = {"power": "off", "mode": preset, "fanSpeed": 40}
    await configure_integration(hass)

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            FAN_DOMAIN,
            FanService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert mock_send_command.await_args_list == [
        call(device.device_id, commands.ON, "command", "default"),
        call(device.device_id, commands.SET_WIND_MODE, "command", preset),
    ]


async def test_air_purifier(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
) -> None:
    """Test air purifier."""

    mock_list_devices.return_value = [AIR_PURIFIER_INFO]
    mock_get_status.return_value = await async_load_json_object_fixture(
        hass, "air_purifier_status.json", DOMAIN
    )

    with patch("homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.FAN]):
        entry = await configure_integration(hass)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_air_purifier_unknown_mode(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
) -> None:
    """Test an air purifier reporting a mode that is not one of its presets.

    An unplugged purifier reports mode 0, which no preset maps to.
    """
    mock_list_devices.return_value = [AIR_PURIFIER_INFO]
    status = await async_load_json_object_fixture(
        hass, "air_purifier_status.json", DOMAIN
    )
    mock_get_status.return_value = {**status, "power": "OFF", "mode": 0}

    with patch("homeassistant.components.switchbot_cloud.PLATFORMS", [Platform.FAN]):
        await configure_integration(hass)

    state = hass.states.get("fan.air_purifier_1")
    assert state.state == STATE_OFF
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] is None


@pytest.mark.parametrize(
    ("service", "service_data", "expected_call_args"),
    [
        (
            "turn_on",
            {},
            (
                "air-purifier-id-1",
                switchbot_api.CommonCommands.ON,
                "command",
                "default",
            ),
        ),
        (
            "turn_off",
            {},
            (
                "air-purifier-id-1",
                switchbot_api.CommonCommands.OFF,
                "command",
                "default",
            ),
        ),
        (
            "set_preset_mode",
            {"preset_mode": "sleep"},
            (
                "air-purifier-id-1",
                switchbot_api.AirPurifierCommands.SET_MODE,
                "command",
                {"mode": 3},
            ),
        ),
    ],
)
async def test_air_purifier_controller(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    service: str,
    service_data: dict,
    expected_call_args: tuple,
) -> None:
    """Test controlling the air purifier with mocked delay."""
    mock_list_devices.return_value = [AIR_PURIFIER_INFO]
    mock_get_status.return_value = {"power": "OFF", "mode": 2}

    await configure_integration(hass)
    fan_id = "fan.air_purifier_1"

    with (
        patch.object(SwitchBotAPI, "send_command") as mocked_send_command,
    ):
        await hass.services.async_call(
            FAN_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: fan_id},
            blocking=True,
        )

        mocked_send_command.assert_awaited_once_with(*expected_call_args)
