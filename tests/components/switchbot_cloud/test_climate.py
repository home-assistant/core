"""Test for the switchbot_cloud climate."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import (
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from switchbot_api import Device, Remote, SmartRadiatorThermostatCommands, SwitchBotAPI

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import TargetKey, UnitOfTemperature
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from . import configure_integration


async def test_air_conditioner_set_hvac_mode(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test setting HVAC mode for air conditioner."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="DIY Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "climate.climate_1"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.HVAC_MODE: "cool"},
            blocking=True,
        )
        mock_send_command.assert_called_once()
        assert "21,2,1,on" in str(mock_send_command.call_args)

    assert hass.states.get(entity_id).state == "cool"

    # Test turning off
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.HVAC_MODE: "off"},
            blocking=True,
        )
        mock_send_command.assert_called_once()
        assert "21,2,1,off" in str(mock_send_command.call_args)

    assert hass.states.get(entity_id).state == "off"


async def test_air_conditioner_set_fan_mode(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test setting fan mode for air conditioner."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "climate.climate_1"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.FAN_MODE: "high"},
            blocking=True,
        )
        mock_send_command.assert_called_once()
        assert "21,4,4,on" in str(mock_send_command.call_args)

    assert (
        hass.states.get(entity_id).attributes[ClimateEntityStateAttribute.FAN_MODE]
        == "high"
    )


async def test_air_conditioner_set_temperature(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test setting temperature for air conditioner."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "climate.climate_1"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
        mock_send_command.assert_called_once()
        assert "25,4,1,on" in str(mock_send_command.call_args)

    assert (
        hass.states.get(entity_id).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 25
    )


@pytest.mark.parametrize(
    ("service_data", "expected_command", "expected_state"),
    [
        pytest.param(
            {
                ClimateServiceArgument.TEMPERATURE: 27,
                ClimateServiceArgument.HVAC_MODE: HVACMode.DRY,
            },
            "27,3,1,on",
            HVACMode.DRY,
            id="with_hvac_mode",
        ),
        pytest.param(
            {ClimateServiceArgument.TEMPERATURE: 27},
            "27,4,1,off",
            HVACMode.OFF,
            id="without_hvac_mode",
        ),
    ],
)
async def test_air_conditioner_set_temperature_while_off(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    service_data: dict[str, float | HVACMode],
    expected_command: str,
    expected_state: HVACMode,
) -> None:
    """Test setting the temperature of an air conditioner that is off."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    entity_id = "climate.climate_1"
    mock_restore_cache(hass, (State(entity_id, HVACMode.OFF),))

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id).state == HVACMode.OFF

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: entity_id, **service_data},
            blocking=True,
        )
        mock_send_command.assert_called_once()
        assert expected_command in str(mock_send_command.call_args)

    state = hass.states.get(entity_id)
    assert state.state == expected_state
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 27


async def test_air_conditioner_set_temperature_unsupported_hvac_mode(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
) -> None:
    """Test setting the temperature with an hvac mode the air conditioner lacks."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "climate.climate_1"

    with (
        patch.object(SwitchBotAPI, "send_command") as mock_send_command,
        pytest.raises(ServiceValidationError),
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ClimateServiceArgument.TEMPERATURE: 27,
                ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO,
            },
            blocking=True,
        )

    mock_send_command.assert_not_called()
    assert hass.states.get(entity_id).state == HVACMode.FAN_ONLY


async def test_air_conditioner_restore_state(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test restoring state for air conditioner."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_state = State(
        "climate.climate_1",
        "cool",
        {
            ClimateEntityStateAttribute.FAN_MODE: "high",
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 25,
        },
    )

    mock_restore_cache(hass, (mock_state,))
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    entity_id = "climate.climate_1"
    state = hass.states.get(entity_id)
    assert state.state == "cool"
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == "high"
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 25


@pytest.mark.parametrize(
    ("restored_temperature", "extra_data", "expected_temperature"),
    [
        pytest.param(75, None, 75, id="restored_as_published"),
        pytest.param(
            19381607032619749376, None, 70, id="corrupted_falls_back_to_default"
        ),
        pytest.param(
            99,
            {
                "native_current_temperature": None,
                "native_target_temperature": 25,
                "native_target_temperature_high": None,
                "native_target_temperature_low": None,
                "native_temperature_unit": UnitOfTemperature.CELSIUS,
            },
            77,
            id="extra_data",
        ),
    ],
)
async def test_air_conditioner_restore_state_in_fahrenheit(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    restored_temperature: float,
    extra_data: dict[str, Any] | None,
    expected_temperature: float,
) -> None:
    """Test the target temperature is restored in the unit it was published in."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    entity_id = "climate.climate_1"
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(
                    entity_id,
                    HVACMode.COOL,
                    {
                        ClimateEntityStateAttribute.TARGET_TEMPERATURE: restored_temperature
                    },
                ),
                extra_data,
            ),
        ),
    )

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == expected_temperature
    )


@pytest.mark.parametrize(
    ("restored_attributes", "unit_system", "expected_temperature"),
    [
        pytest.param(
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 17,
                "temperature_unit": UnitOfTemperature.CELSIUS,
            },
            METRIC_SYSTEM,
            17,
            id="celsius_to_celsius",
        ),
        pytest.param(
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 17,
                "temperature_unit": UnitOfTemperature.CELSIUS,
            },
            US_CUSTOMARY_SYSTEM,
            63,
            id="celsius_to_fahrenheit",
        ),
        pytest.param(
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 63,
                "temperature_unit": UnitOfTemperature.FAHRENHEIT,
            },
            METRIC_SYSTEM,
            17,
            id="fahrenheit_to_celsius",
        ),
        pytest.param(
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 63,
                "temperature_unit": UnitOfTemperature.FAHRENHEIT,
            },
            US_CUSTOMARY_SYSTEM,
            63,
            id="fahrenheit_to_fahrenheit",
        ),
        pytest.param(
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 17},
            METRIC_SYSTEM,
            17,
            id="legacy_celsius",
        ),
        pytest.param(
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 63},
            US_CUSTOMARY_SYSTEM,
            63,
            id="legacy_fahrenheit",
        ),
    ],
)
async def test_air_conditioner_restore_temperature_unit(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    restored_attributes: dict[str, int | str],
    unit_system: UnitSystem,
    expected_temperature: int,
) -> None:
    """Test restoration uses the saved unit, falling back to the configured unit."""
    hass.config.units = unit_system
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    entity_id = "climate.climate_1"
    mock_restore_cache(hass, (State(entity_id, HVACMode.COOL, restored_attributes),))

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == expected_temperature
    )

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )
    mock_send_command.assert_called_once()
    assert "17,2,1,on" in str(mock_send_command.call_args)


async def test_air_conditioner_no_last_state(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test behavior when no previous state exists."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "climate.climate_1"
    state = hass.states.get(entity_id)
    assert state.state == "fan_only"
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == "auto"
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 21


async def test_air_conditioner_turn_off(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test the climate.turn_off service."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="DIY Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "climate.climate_1"
    assert hass.states.get(entity_id).state == "fan_only"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once()
        assert "21,4,1,off" in str(mock_send_command.call_args)

    assert hass.states.get(entity_id).state == "off"


async def test_air_conditioner_turn_on(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test turning on a climate entity that has a non-off HVAC_STATE."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="DIY Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_state = State(
        "climate.climate_1",
        "cool",
        {
            ClimateEntityStateAttribute.FAN_MODE: "high",
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 25,
        },
    )
    mock_restore_cache(hass, (mock_state,))
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "climate.climate_1"
    assert hass.states.get(entity_id).state == "cool"

    with patch.object(SwitchBotAPI, "send_command") as mock_turn_on_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_turn_on_command.assert_called_once()
        assert "25,2,4,on" in str(mock_turn_on_command.call_args)

    assert hass.states.get(entity_id).state == "cool"


async def test_air_conditioner_turn_on_from_hvac_mode_off(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test turning on a climate entity that has an off HVAC_STATE."""
    mock_list_devices.return_value = [
        Remote(
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            remoteType="DIY Air Conditioner",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_state = State(
        "climate.climate_1",
        "off",
        {
            ClimateEntityStateAttribute.FAN_MODE: "high",
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 25,
        },
    )
    mock_restore_cache(hass, (mock_state,))
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "climate.climate_1"
    assert hass.states.get(entity_id).state == "off"

    with patch.object(SwitchBotAPI, "send_command") as mock_turn_on_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_turn_on_command.assert_called_once()
        assert "25,4,4,on" in str(mock_turn_on_command.call_args)

    assert hass.states.get(entity_id).state == "fan_only"


async def test_smart_radiator_thermostat_set_temperature(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test smart radiator thermostat set temperature."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            deviceType="Smart Radiator Thermostat",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.side_effect = [
        {
            "mode": 1,
            "temperature": 27.5,
        },
        {
            "mode": 1,
            "temperature": 27.5,
        },
        {
            "mode": 2,
            "temperature": 27.5,
        },
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "climate.climate_1"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: entity_id, "temperature": 27},
        )
    mock_send_command.assert_called_once_with(
        "ac-device-id-1",
        SmartRadiatorThermostatCommands.SET_MANUAL_MODE_TEMPERATURE,
        "command",
        "27.0",
    )


async def test_smart_radiator_thermostat_set_preset_mode(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test smart radiator thermostat set preset mode."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            deviceType="Smart Radiator Thermostat",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.side_effect = [
        {
            "mode": 1,
            "temperature": 27.5,
        },
        {
            "mode": 1,
            "temperature": 27.5,
        },
        {
            "mode": 2,
            "temperature": 27.5,
        },
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "climate.climate_1"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {TargetKey.ENTITY_ID: entity_id, "preset_mode": "none"},
        )
    mock_send_command.assert_called_once_with(
        "ac-device-id-1",
        SmartRadiatorThermostatCommands.SET_MODE,
        "command",
        2,
    )

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {TargetKey.ENTITY_ID: entity_id, "preset_mode": "home"},
        )
    mock_send_command.assert_called_once_with(
        "ac-device-id-1",
        SmartRadiatorThermostatCommands.SET_MODE,
        "command",
        1,
    )


async def test_smart_radiator_thermostat_set_hvac_mode(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test smart radiator thermostat set hvac mode."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            deviceType="Smart Radiator Thermostat",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.side_effect = [
        {
            "mode": 2,
            "temperature": 27.5,
        },
        {
            "mode": 2,
            "temperature": 27.5,
        },
        {
            "mode": 2,
            "temperature": 27.5,
        },
    ]
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "climate.climate_1"

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {TargetKey.ENTITY_ID: entity_id, "hvac_mode": HVACMode.OFF},
        )
    mock_send_command.assert_called_once_with(
        "ac-device-id-1",
        SmartRadiatorThermostatCommands.SET_MODE,
        "command",
        2,
    )

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {TargetKey.ENTITY_ID: entity_id, "hvac_mode": HVACMode.HEAT},
        )
    mock_send_command.assert_called_once_with(
        "ac-device-id-1",
        SmartRadiatorThermostatCommands.SET_MODE,
        "command",
        5,
    )


async def test_smart_radiator_thermostat_target_temperature(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test smart radiator thermostat uses targetTemperature from coordinator data."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="ac-device-id-1",
            deviceName="climate-1",
            deviceType="Smart Radiator Thermostat",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.return_value = {
        "mode": 1,
        "temperature": 23.5,
        "targetTemperature": 20.0,
    }
    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    state = hass.states.get("climate.climate_1")
    assert state is not None
    assert state.attributes["current_temperature"] == 23.5
    assert state.attributes["temperature"] == 20.0
