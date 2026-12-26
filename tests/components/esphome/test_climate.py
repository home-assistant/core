"""Test ESPHome climates."""

import math
from unittest.mock import AsyncMock, call

from aioesphomeapi import (
    APIClient,
    ClimateAction,
    ClimateFanMode,
    ClimateFeature,
    ClimateInfo,
    ClimateMode,
    ClimatePreset,
    ClimateState,
    ClimateSwingMode,
    TemperatureUnit,
)
import pytest
from pytest_homeassistant.common import mock_restore_cache_with_extra_data
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_HIGH,
    SWING_BOTH,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import STATE_UNKNOWN, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .conftest import MockESPHomeDeviceType, MockGenericDeviceEntryType


async def test_climate_entity(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a generic climate entity."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            supports_current_temperature=True,
            supports_action=True,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.COOL,
            action=ClimateAction.COOLING,
            current_temperature=30,
            target_temperature=20,
            fan_mode=ClimateFanMode.AUTO,
            swing_mode=ClimateSwingMode.BOTH,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.COOL

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.TEMPERATURE: 25,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [call(key=1, target_temperature=25.0, device_id=0)]
    )
    mock_client.climate_command.reset_mock()


@pytest.mark.parametrize(
    ("action", "hvac_action"),
    [
        (ClimateAction.OFF, HVACAction.OFF),
        (ClimateAction.COOLING, HVACAction.COOLING),
        (ClimateAction.HEATING, HVACAction.HEATING),
        (ClimateAction.IDLE, HVACAction.IDLE),
        (ClimateAction.DRYING, HVACAction.DRYING),
        (ClimateAction.FAN, HVACAction.FAN),
        (ClimateAction.DEFROSTING, HVACAction.DEFROSTING),
    ],
)
async def test_climate_entity_hvac_action(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
    action: ClimateAction,
    hvac_action: HVACAction,
) -> None:
    """Test every ESPHome climate action is mapped to an HVAC action."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            supported_modes=[ClimateMode.HEAT],
            feature_flags=ClimateFeature.SUPPORTS_ACTION,
        )
    ]
    states = [ClimateState(key=1, mode=ClimateMode.HEAT, action=action)]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == hvac_action


async def test_climate_entity_with_step_and_two_point(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a generic climate entity."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
            | ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE,
            visual_target_temperature_step=2,
            visual_current_temperature_step=2,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            supported_modes=[ClimateMode.COOL, ClimateMode.HEAT, ClimateMode.AUTO],
            supported_presets=[ClimatePreset.AWAY, ClimatePreset.ACTIVITY],
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.COOL,
            current_temperature=30,
            target_temperature=20,
            fan_mode=ClimateFanMode.AUTO,
            swing_mode=ClimateSwingMode.BOTH,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.COOL

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.TEMPERATURE: 25,
        },
        blocking=True,
    )

    mock_client.climate_command.assert_has_calls(
        [
            call(
                key=1,
                target_temperature_high=25.0,
                device_id=0,
            )
        ]
    )
    mock_client.climate_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO,
            ClimateServiceArgument.TARGET_TEMP_LOW: 20,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 30,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [
            call(
                key=1,
                mode=ClimateMode.AUTO,
                target_temperature_low=20.0,
                target_temperature_high=30.0,
                device_id=0,
            )
        ]
    )
    mock_client.climate_command.reset_mock()


async def test_climate_entity_with_step_and_target_temp(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a generic climate entity."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            supports_current_temperature=True,
            visual_target_temperature_step=2,
            visual_current_temperature_step=2,
            supports_action=True,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            supported_fan_modes=[ClimateFanMode.LOW, ClimateFanMode.HIGH],
            supported_modes=[ClimateMode.COOL, ClimateMode.HEAT, ClimateMode.AUTO],
            supported_presets=[ClimatePreset.AWAY, ClimatePreset.ACTIVITY],
            supported_custom_presets=["preset1", "preset2"],
            supported_custom_fan_modes=["fan1", "fan2"],
            supported_swing_modes=[ClimateSwingMode.BOTH, ClimateSwingMode.OFF],
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.COOL,
            action=ClimateAction.COOLING,
            current_temperature=30,
            target_temperature=20,
            fan_mode=ClimateFanMode.AUTO,
            swing_mode=ClimateSwingMode.BOTH,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.COOL

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO,
            ClimateServiceArgument.TEMPERATURE: 25,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [call(key=1, mode=ClimateMode.AUTO, target_temperature=25.0, device_id=0)]
    )
    mock_client.climate_command.reset_mock()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: "climate.test_my_climate",
                ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO,
                ClimateServiceArgument.TARGET_TEMP_LOW: 20,
                ClimateServiceArgument.TARGET_TEMP_HIGH: 30,
            },
            blocking=True,
        )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [
            call(
                key=1,
                mode=ClimateMode.HEAT,
                device_id=0,
            )
        ]
    )
    mock_client.climate_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.PRESET_MODE: "away",
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [
            call(
                key=1,
                preset=ClimatePreset.AWAY,
                device_id=0,
            )
        ]
    )
    mock_client.climate_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.PRESET_MODE: "preset1",
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [call(key=1, custom_preset="preset1", device_id=0)]
    )
    mock_client.climate_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.FAN_MODE: FAN_HIGH,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [call(key=1, fan_mode=ClimateFanMode.HIGH, device_id=0)]
    )
    mock_client.climate_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.FAN_MODE: "fan2",
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [call(key=1, custom_fan_mode="fan2", device_id=0)]
    )
    mock_client.climate_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_MODE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.SWING_MODE: SWING_BOTH,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [call(key=1, swing_mode=ClimateSwingMode.BOTH, device_id=0)]
    )
    mock_client.climate_command.reset_mock()


async def test_climate_entity_with_humidity(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a generic climate entity with humidity."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
            | ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE
            | ClimateFeature.SUPPORTS_CURRENT_HUMIDITY
            | ClimateFeature.SUPPORTS_TARGET_HUMIDITY
            | ClimateFeature.SUPPORTS_ACTION,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            visual_min_humidity=10.1,
            visual_max_humidity=29.7,
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.AUTO,
            action=ClimateAction.COOLING,
            current_temperature=30,
            target_temperature=20,
            fan_mode=ClimateFanMode.AUTO,
            swing_mode=ClimateSwingMode.BOTH,
            current_humidity=20.1,
            target_humidity=25.7,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.AUTO
    attributes = state.attributes
    assert attributes[ClimateEntityStateAttribute.CURRENT_HUMIDITY] == 20
    assert attributes[ClimateEntityStateAttribute.TARGET_HUMIDITY] == 26
    assert attributes[ClimateEntityCapabilityAttribute.MAX_HUMIDITY] == 30
    assert attributes[ClimateEntityCapabilityAttribute.MIN_HUMIDITY] == 10

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HUMIDITY,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.HUMIDITY: 23,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [call(key=1, target_humidity=23, device_id=0)]
    )
    mock_client.climate_command.reset_mock()


async def test_climate_entity_with_heat(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a generic climate entity with heat."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
            | ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE
            | ClimateFeature.SUPPORTS_ACTION,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            supported_modes=[ClimateMode.COOL, ClimateMode.HEAT, ClimateMode.AUTO],
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.HEAT,
            action=ClimateAction.HEATING,
            current_temperature=18,
            target_temperature=22,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.HEAT

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.TEMPERATURE: 23,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [call(key=1, target_temperature_low=23, device_id=0)]
    )
    mock_client.climate_command.reset_mock()


async def test_climate_entity_with_heat_cool(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a generic climate entity with heat."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
            | ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE
            | ClimateFeature.SUPPORTS_ACTION,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            supported_modes=[ClimateMode.COOL, ClimateMode.HEAT, ClimateMode.HEAT_COOL],
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.HEAT_COOL,
            action=ClimateAction.HEATING,
            current_temperature=18,
            target_temperature=22,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.HEAT_COOL

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.TARGET_TEMP_HIGH: 23,
            ClimateServiceArgument.TARGET_TEMP_LOW: 20,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [
            call(
                key=1,
                target_temperature_high=23,
                target_temperature_low=20,
                device_id=0,
            )
        ]
    )
    mock_client.climate_command.reset_mock()


async def test_climate_set_temperature_unsupported_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test setting temp in unsupported mode with two-point support."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE,
            supported_modes=[ClimateMode.HEAT, ClimateMode.COOL, ClimateMode.AUTO],
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.AUTO,
            target_temperature=20,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )

    with pytest.raises(
        ServiceValidationError,
        match="Setting target_temperature is only supported in heat or cool modes",
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: "climate.test_my_climate",
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    mock_client.climate_command.assert_not_called()


@pytest.mark.parametrize(
    "mode",
    [
        pytest.param(ClimateMode.OFF, id="off"),
        pytest.param(ClimateMode.AUTO, id="auto"),
        pytest.param(ClimateMode.HEAT_COOL, id="heat_cool"),
    ],
)
async def test_climate_set_temperature_with_range_in_any_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
    mode: ClimateMode,
) -> None:
    """Test a single target is ignored when a full range is also given."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE,
            supported_modes=[
                ClimateMode.OFF,
                ClimateMode.HEAT,
                ClimateMode.COOL,
                ClimateMode.AUTO,
                ClimateMode.HEAT_COOL,
            ],
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=mode,
            target_temperature_low=18,
            target_temperature_high=24,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.TEMPERATURE: 21,
            ClimateServiceArgument.TARGET_TEMP_LOW: 20,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 23,
        },
        blocking=True,
    )

    mock_client.climate_command.assert_called_once_with(
        key=1,
        target_temperature_low=20,
        target_temperature_high=23,
        device_id=0,
    )


async def test_climate_entity_with_inf_value(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a generic climate entity with infinite temp."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
            | ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE
            | ClimateFeature.SUPPORTS_CURRENT_HUMIDITY
            | ClimateFeature.SUPPORTS_TARGET_HUMIDITY
            | ClimateFeature.SUPPORTS_ACTION,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            visual_min_humidity=10.1,
            visual_max_humidity=29.7,
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.AUTO,
            action=ClimateAction.COOLING,
            current_temperature=math.inf,
            target_temperature=math.inf,
            fan_mode=ClimateFanMode.AUTO,
            swing_mode=ClimateSwingMode.BOTH,
            current_humidity=math.inf,
            target_humidity=25.7,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.AUTO
    attributes = state.attributes
    assert ClimateEntityStateAttribute.CURRENT_HUMIDITY not in attributes
    assert attributes[ClimateEntityStateAttribute.TARGET_HUMIDITY] == 26
    assert attributes[ClimateEntityCapabilityAttribute.MAX_HUMIDITY] == 30
    assert attributes[ClimateEntityCapabilityAttribute.MIN_HUMIDITY] == 10
    assert attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None
    assert attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] is None


async def test_climate_entity_attributes(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a climate entity sets correct attributes."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
            | ClimateFeature.SUPPORTS_ACTION,
            visual_target_temperature_step=2,
            visual_current_temperature_step=2,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            supported_fan_modes=[ClimateFanMode.LOW, ClimateFanMode.HIGH],
            supported_modes=[
                ClimateMode.COOL,
                ClimateMode.HEAT,
                ClimateMode.AUTO,
                ClimateMode.OFF,
            ],
            supported_presets=[ClimatePreset.AWAY, ClimatePreset.ACTIVITY],
            supported_custom_presets=["preset1", "preset2"],
            supported_custom_fan_modes=["fan1", "fan2"],
            supported_swing_modes=[ClimateSwingMode.BOTH, ClimateSwingMode.OFF],
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.COOL,
            action=ClimateAction.COOLING,
            current_temperature=30,
            target_temperature=20,
            fan_mode=ClimateFanMode.AUTO,
            swing_mode=ClimateSwingMode.BOTH,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.COOL
    assert state.attributes == snapshot(name="climate-entity-attributes")


async def test_climate_entity_attribute_current_temperature_unsupported(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a climate entity with current temperature unsupported."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            supports_current_temperature=False,
        )
    ]
    states = [
        ClimateState(
            key=1,
            current_temperature=30,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] is None


async def test_climate_entity_single_setpoint_target_temp_in_auto_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a single-setpoint climate entity target temperature in auto mode."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            supports_current_temperature=True,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            supported_modes=[ClimateMode.COOL, ClimateMode.HEAT, ClimateMode.AUTO],
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.AUTO,
            current_temperature=26.5,
            target_temperature=24.0,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.AUTO
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 24.0

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.TEMPERATURE: 22.5,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_has_calls(
        [call(key=1, target_temperature=22.5, device_id=0)]
    )


async def test_climate_entity_two_point_target_temp_in_auto_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a two point climate entity exposes the range in auto mode."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
            | ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            supported_modes=[
                ClimateMode.HEAT,
                ClimateMode.COOL,
                ClimateMode.HEAT_COOL,
                ClimateMode.AUTO,
            ],
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.AUTO,
            current_temperature=22.0,
            target_temperature_low=20.0,
            target_temperature_high=26.0,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.AUTO
    # The device uses both set points in auto mode, so the range is exposed
    # and no single set point is reported
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_LOW] == 20.0
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_HIGH] == 26.0


async def test_climate_entity_two_point_target_temp_in_heat_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a two point climate entity reports a single set point in heat mode."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
            | ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE,
            visual_min_temperature=10.0,
            visual_max_temperature=30.0,
            supported_modes=[
                ClimateMode.HEAT,
                ClimateMode.COOL,
                ClimateMode.HEAT_COOL,
                ClimateMode.AUTO,
            ],
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.HEAT,
            current_temperature=22.0,
            target_temperature_low=20.0,
            target_temperature_high=26.0,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20.0


async def test_climate_entity_requires_two_point_keeps_range(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a climate entity that requires two set points keeps the range."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            feature_flags=ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
            | ClimateFeature.REQUIRES_TWO_POINT_TARGET_TEMPERATURE,
            visual_min_temperature=-1.0,
            visual_max_temperature=10.0,
            supported_modes=[ClimateMode.COOL],
        )
    ]
    states = [
        ClimateState(
            key=1,
            mode=ClimateMode.COOL,
            current_temperature=5.2,
            target_temperature_low=3.5,
            target_temperature_high=4.0,
        )
    ]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert state.state == HVACMode.COOL
    # Devices that require two set points never expose a single one
    assert ClimateEntityStateAttribute.TARGET_TEMPERATURE not in state.attributes
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_LOW] == 3.5
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_HIGH] == 4.0


@pytest.mark.parametrize(
    ("temperature_unit", "expected_temperature"),
    [
        pytest.param(TemperatureUnit.CELSIUS, 22.0, id="celsius"),
        pytest.param(TemperatureUnit.FAHRENHEIT, -5.6, id="fahrenheit"),
        pytest.param(TemperatureUnit.KELVIN, -251.1, id="kelvin"),
        pytest.param(None, 22.0, id="none_falls_back_to_celsius"),
    ],
)
async def test_climate_entity_temperature_unit(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
    temperature_unit: TemperatureUnit | int | None,
    expected_temperature: float,
) -> None:
    """Test that the temperature unit is passed through correctly."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            temperature_unit=temperature_unit,
        )
    ]
    states = [ClimateState(key=1, mode=ClimateMode.COOL, target_temperature=22)]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == expected_temperature
    )


async def test_climate_entity_fahrenheit_unit(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test that a Fahrenheit climate entity converts temperatures correctly."""
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            temperature_unit=TemperatureUnit.FAHRENHEIT,
            visual_min_temperature=32.0,
            visual_max_temperature=212.0,
        )
    ]
    states = [ClimateState(key=1, mode=ClimateMode.COOL, target_temperature=32.0)]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    # 32 °F and 212 °F displayed in the HA system unit (°C)
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 0.0
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 100.0
    # 32 °F target displayed in °C
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 0.0

    # set_temperature is called in °C; ESPHome must receive the °F equivalent
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.TEMPERATURE: 10,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_called_once_with(
        key=1, target_temperature=50.0, device_id=0
    )


async def test_climate_entity_fahrenheit_unit_fahrenheit_system(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_generic_device_entry: MockGenericDeviceEntryType,
) -> None:
    """Test a Fahrenheit climate entity under a Fahrenheit HA system passes through unchanged."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            temperature_unit=TemperatureUnit.FAHRENHEIT,
            visual_min_temperature=32.0,
            visual_max_temperature=212.0,
        )
    ]
    states = [ClimateState(key=1, mode=ClimateMode.COOL, target_temperature=72.0)]
    await mock_generic_device_entry(
        mock_client=mock_client,
        entity_info=entity_info,
        states=states,
    )
    state = hass.states.get("climate.test_my_climate")
    assert state is not None
    # No conversion — device and system are both °F
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 32.0
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 212.0
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 72.0

    # set_temperature is called in °F; ESPHome must receive the same value
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_my_climate",
            ClimateServiceArgument.TEMPERATURE: 86,
        },
        blocking=True,
    )
    mock_client.climate_command.assert_called_once_with(
        key=1, target_temperature=86.0, device_id=0
    )


_TURN_ON_MODES = [
    ClimateMode.OFF,
    ClimateMode.HEAT_COOL,
    ClimateMode.HEAT,
    ClimateMode.COOL,
    ClimateMode.DRY,
]


async def _setup_turn_on_entity(
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    mode: ClimateMode | None,
):
    """Set up a climate entity with several modes for turn_on tests."""
    return await mock_esphome_device(
        mock_client=mock_client,
        entity_info=[
            ClimateInfo(
                object_id="myclimate",
                key=1,
                name="my climate",
                supported_modes=_TURN_ON_MODES,
            )
        ],
        states=[] if mode is None else [ClimateState(key=1, mode=mode)],
    )


async def _turn_on(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: "climate.test_my_climate"},
        blocking=True,
    )


async def test_climate_turn_on_restores_last_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test turn_on restores the last non-off mode instead of heat_cool."""
    mock_device = await _setup_turn_on_entity(
        mock_client, mock_esphome_device, ClimateMode.COOL
    )
    assert hass.states.get("climate.test_my_climate").state == HVACMode.COOL

    mock_device.set_state(ClimateState(key=1, mode=ClimateMode.OFF))
    await hass.async_block_till_done()
    assert hass.states.get("climate.test_my_climate").state == HVACMode.OFF

    await _turn_on(hass)
    mock_client.climate_command.assert_called_once_with(
        key=1, mode=ClimateMode.COOL, device_id=0
    )
    mock_client.climate_command.reset_mock()

    # A mode changed on the device itself is remembered too
    mock_device.set_state(ClimateState(key=1, mode=ClimateMode.DRY))
    await hass.async_block_till_done()
    mock_device.set_state(ClimateState(key=1, mode=ClimateMode.OFF))
    await hass.async_block_till_done()

    await _turn_on(hass)
    mock_client.climate_command.assert_called_once_with(
        key=1, mode=ClimateMode.DRY, device_id=0
    )


async def test_climate_turn_on_without_last_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test turn_on falls back to the default when no mode has been seen."""
    await _setup_turn_on_entity(mock_client, mock_esphome_device, ClimateMode.OFF)
    assert hass.states.get("climate.test_my_climate").state == HVACMode.OFF

    await _turn_on(hass)
    mock_client.climate_command.assert_called_once_with(
        key=1, mode=ClimateMode.HEAT_COOL, device_id=0
    )


async def test_climate_turn_on_keeps_running_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test turn_on does not change the mode when the entity is already on."""
    await _setup_turn_on_entity(mock_client, mock_esphome_device, ClimateMode.COOL)

    await _turn_on(hass)
    mock_client.climate_command.assert_not_called()


@pytest.mark.parametrize(
    ("stored_mode", "expected_mode"),
    [
        pytest.param(HVACMode.COOL, ClimateMode.COOL, id="restored"),
        pytest.param(HVACMode.OFF, ClimateMode.HEAT_COOL, id="off_ignored"),
        pytest.param(HVACMode.FAN_ONLY, ClimateMode.HEAT_COOL, id="unsupported"),
        pytest.param(None, ClimateMode.HEAT_COOL, id="none_stored"),
    ],
)
async def test_climate_turn_on_restored_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    stored_mode: HVACMode | None,
    expected_mode: ClimateMode,
) -> None:
    """Test the last running mode survives a restart, ignoring invalid values."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("climate.test_my_climate", HVACMode.OFF),
                {"last_hvac_mode": stored_mode},
            )
        ],
    )
    await _setup_turn_on_entity(mock_client, mock_esphome_device, ClimateMode.OFF)
    mock_client.climate_command.assert_not_called()

    await _turn_on(hass)
    mock_client.climate_command.assert_called_once_with(
        key=1, mode=expected_mode, device_id=0
    )


async def test_climate_turn_on_device_mode_overrides_restored(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test a mode reported by the device wins over the restored one."""
    mock_restore_cache_with_extra_data(
        hass,
        [(State("climate.test_my_climate", HVACMode.OFF), {"last_hvac_mode": "cool"})],
    )
    mock_device = await _setup_turn_on_entity(
        mock_client, mock_esphome_device, ClimateMode.HEAT
    )
    mock_device.set_state(ClimateState(key=1, mode=ClimateMode.OFF))
    await hass.async_block_till_done()

    await _turn_on(hass)
    mock_client.climate_command.assert_called_once_with(
        key=1, mode=ClimateMode.HEAT, device_id=0
    )


async def test_climate_turn_on_unsupported_reported_mode_keeps_last_mode(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test a reported mode the entity does not support does not replace history."""
    mock_device = await _setup_turn_on_entity(
        mock_client, mock_esphome_device, ClimateMode.COOL
    )
    mock_device.set_state(ClimateState(key=1, mode=ClimateMode.FAN_ONLY))
    await hass.async_block_till_done()
    mock_device.set_state(ClimateState(key=1, mode=ClimateMode.OFF))
    await hass.async_block_till_done()

    await _turn_on(hass)
    mock_client.climate_command.assert_called_once_with(
        key=1, mode=ClimateMode.COOL, device_id=0
    )


async def test_climate_turn_on_after_reload(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test reload keeps the entity off until turn_on restores its last mode."""
    mock_device = await _setup_turn_on_entity(
        mock_client, mock_esphome_device, ClimateMode.COOL
    )
    mock_device.set_state(ClimateState(key=1, mode=ClimateMode.OFF))
    await hass.async_block_till_done()
    # The device is still off when it reconnects
    mock_device.states = [ClimateState(key=1, mode=ClimateMode.OFF)]

    assert await hass.config_entries.async_reload(mock_device.entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("climate.test_my_climate").state == HVACMode.OFF
    mock_client.climate_command.assert_not_called()

    await _turn_on(hass)
    mock_client.climate_command.assert_called_once_with(
        key=1, mode=ClimateMode.COOL, device_id=0
    )


async def test_climate_turn_on_after_supported_modes_change(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test turn_on falls back when the last mode is no longer supported."""
    mock_device = await _setup_turn_on_entity(
        mock_client, mock_esphome_device, ClimateMode.COOL
    )
    mock_device.set_state(ClimateState(key=1, mode=ClimateMode.OFF))
    await hass.async_block_till_done()
    mock_device.states = [ClimateState(key=1, mode=ClimateMode.OFF)]
    entry = mock_device.entry
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    entity_info = [
        ClimateInfo(
            object_id="myclimate",
            key=1,
            name="my climate",
            supported_modes=[ClimateMode.OFF, ClimateMode.HEAT_COOL, ClimateMode.HEAT],
        )
    ]
    mock_device.client.list_entities_services = AsyncMock(
        return_value=(entity_info, [])
    )
    mock_device.client.device_info_and_list_entities = AsyncMock(
        return_value=(mock_device.device_info, entity_info, [])
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("climate.test_my_climate").state == HVACMode.OFF

    await _turn_on(hass)
    mock_client.climate_command.assert_called_once_with(
        key=1, mode=ClimateMode.HEAT_COOL, device_id=0
    )


@pytest.mark.parametrize(
    ("stored_mode", "expected_mode"),
    [
        pytest.param(HVACMode.COOL, ClimateMode.COOL, id="restored"),
        pytest.param(None, ClimateMode.HEAT_COOL, id="none_stored"),
    ],
)
async def test_climate_turn_on_before_first_state(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    stored_mode: HVACMode | None,
    expected_mode: ClimateMode,
) -> None:
    """Test turn_on is not dropped while the mode is still unknown."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("climate.test_my_climate", HVACMode.OFF),
                {"last_hvac_mode": stored_mode},
            )
        ],
    )
    await _setup_turn_on_entity(mock_client, mock_esphome_device, None)
    assert hass.states.get("climate.test_my_climate").state == STATE_UNKNOWN

    await _turn_on(hass)
    mock_client.climate_command.assert_called_once_with(
        key=1, mode=expected_mode, device_id=0
    )
