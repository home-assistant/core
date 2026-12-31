"""Test the Whirlpool Sixth Sense climate domain."""

from unittest.mock import MagicMock, call

import pytest
from syrupy.assertion import SnapshotAssertion
import whirlpool.aircon
from whirlpool.types import CommandResult, CommandStatus

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_MIDDLE,
    FAN_OFF,
    SWING_HORIZONTAL,
    SWING_OFF,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import init_integration, snapshot_whirlpool_entities, trigger_attr_callback


@pytest.fixture(
    params=[
        ("climate.aircon_said1", "mock_aircon1_api"),
        ("climate.aircon_said2", "mock_aircon2_api"),
    ]
)
def multiple_climate_entities(request: pytest.FixtureRequest) -> tuple[str, str]:
    """Fixture for multiple climate entities."""
    entity_id, mock_fixture = request.param
    return entity_id, mock_fixture


async def update_ac_state(
    hass: HomeAssistant,
    entity_id: str,
    mock_aircon_api_instance: MagicMock,
):
    """Simulate an update trigger from the API."""
    await trigger_attr_callback(hass, mock_aircon_api_instance)
    return hass.states.get(entity_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await init_integration(hass)
    snapshot_whirlpool_entities(hass, entity_registry, snapshot, Platform.CLIMATE)


async def test_dynamic_attributes(
    hass: HomeAssistant,
    multiple_climate_entities: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """Test dynamic attributes."""
    entity_id, mock_fixture = multiple_climate_entities
    mock_instance = request.getfixturevalue(mock_fixture)
    await init_integration(hass)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == HVACMode.COOL

    mock_instance.get_power_on.return_value = None
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.state == STATE_UNKNOWN

    mock_instance.get_power_on.return_value = False
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.state == HVACMode.OFF

    mock_instance.get_online.return_value = False
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.state == STATE_UNAVAILABLE

    mock_instance.get_power_on.return_value = True
    mock_instance.get_online.return_value = True
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.state == HVACMode.COOL

    mock_instance.get_mode.return_value = None
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.state == STATE_UNKNOWN

    mock_instance.get_mode.return_value = whirlpool.aircon.Mode.Heat
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.state == HVACMode.HEAT

    mock_instance.get_mode.return_value = whirlpool.aircon.Mode.Fan
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.state == HVACMode.FAN_ONLY

    mock_instance.get_fanspeed.return_value = None
    mock_instance.get_h_louver_swing.return_value = None
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.state == HVACMode.FAN_ONLY
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] is None
    assert state.attributes[ClimateEntityStateAttribute.SWING_MODE] is None

    mock_instance.get_fanspeed.return_value = whirlpool.aircon.FanSpeed.Auto
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == HVACMode.AUTO

    mock_instance.get_fanspeed.return_value = whirlpool.aircon.FanSpeed.Low
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == FAN_LOW

    mock_instance.get_fanspeed.return_value = whirlpool.aircon.FanSpeed.Medium
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == FAN_MEDIUM

    mock_instance.get_fanspeed.return_value = whirlpool.aircon.FanSpeed.High
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == FAN_HIGH

    mock_instance.get_fanspeed.return_value = whirlpool.aircon.FanSpeed.Off
    state = await update_ac_state(hass, entity_id, mock_instance)
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == FAN_OFF

    mock_instance.get_current_temp.return_value = 15
    mock_instance.get_temp.return_value = 20
    mock_instance.get_current_humidity.return_value = 80
    mock_instance.get_h_louver_swing.return_value = True
    attributes = (await update_ac_state(hass, entity_id, mock_instance)).attributes
    assert attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 15
    assert attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20
    assert attributes[ClimateEntityStateAttribute.CURRENT_HUMIDITY] == 80
    assert attributes[ClimateEntityStateAttribute.SWING_MODE] == SWING_HORIZONTAL

    mock_instance.get_current_temp.return_value = 16
    mock_instance.get_temp.return_value = 21
    mock_instance.get_current_humidity.return_value = 70
    mock_instance.get_h_louver_swing.return_value = False
    attributes = (await update_ac_state(hass, entity_id, mock_instance)).attributes
    assert attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 16
    assert attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 21
    assert attributes[ClimateEntityStateAttribute.CURRENT_HUMIDITY] == 70
    assert attributes[ClimateEntityStateAttribute.SWING_MODE] == SWING_OFF


@pytest.mark.parametrize(
    ("service", "service_data", "expected_call", "expected_args"),
    [
        (ClimateService.TURN_OFF, {}, "set_power_on", [False]),
        (ClimateService.TURN_ON, {}, "set_power_on", [True]),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            "set_mode",
            [whirlpool.aircon.Mode.Cool],
        ),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            "set_mode",
            [whirlpool.aircon.Mode.Heat],
        ),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.FAN_ONLY},
            "set_mode",
            [whirlpool.aircon.Mode.Fan],
        ),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            "set_power_on",
            [False],
        ),
        (
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 20},
            "set_temp",
            [20],
        ),
        (
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_AUTO},
            "set_fanspeed",
            [whirlpool.aircon.FanSpeed.Auto],
        ),
        (
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_LOW},
            "set_fanspeed",
            [whirlpool.aircon.FanSpeed.Low],
        ),
        (
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_MEDIUM},
            "set_fanspeed",
            [whirlpool.aircon.FanSpeed.Medium],
        ),
        (
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_HIGH},
            "set_fanspeed",
            [whirlpool.aircon.FanSpeed.High],
        ),
        (
            ClimateService.SET_SWING_MODE,
            {ClimateServiceArgument.SWING_MODE: SWING_HORIZONTAL},
            "set_h_louver_swing",
            [True],
        ),
        (
            ClimateService.SET_SWING_MODE,
            {ClimateServiceArgument.SWING_MODE: SWING_OFF},
            "set_h_louver_swing",
            [False],
        ),
    ],
)
async def test_service_calls(
    hass: HomeAssistant,
    service: str,
    service_data: dict,
    expected_call: str,
    expected_args: list,
    multiple_climate_entities: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """Test controlling the entity through service calls."""
    await init_integration(hass)
    entity_id, mock_fixture = multiple_climate_entities
    mock_instance = request.getfixturevalue(mock_fixture)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id, **service_data},
        blocking=True,
    )
    assert getattr(mock_instance, expected_call).call_count == 1
    getattr(mock_instance, expected_call).assert_called_once_with(*expected_args)


@pytest.mark.parametrize("sixth_sense", [False, True])
async def test_set_temperature_with_hvac_mode(
    hass: HomeAssistant,
    multiple_climate_entities: tuple[str, str],
    request: pytest.FixtureRequest,
    sixth_sense: bool,
) -> None:
    """Test setting mode and temperature in one action, including leaving Auto."""
    entity_id, mock_fixture = multiple_climate_entities
    mock_instance = request.getfixturevalue(mock_fixture)
    if sixth_sense:
        mock_instance.get_supported_modes.return_value = set(whirlpool.aircon.Mode)
        mock_instance.get_sixthsense_mode.return_value = True
    await init_integration(hass)
    mock_instance.set_mode.return_value = CommandResult(CommandStatus.OK)
    mock_instance.set_temp.return_value = CommandResult(CommandStatus.OK)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.TEMPERATURE: 23,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )

    mock_instance.assert_has_calls(
        [call.set_mode(whirlpool.aircon.Mode.Heat), call.set_temp(23)]
    )
    mock_instance.set_power_on.assert_not_awaited()


async def test_set_temperature_refused_while_off(
    hass: HomeAssistant,
    multiple_climate_entities: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """Test that a refused temperature does not start the air conditioner."""
    await init_integration(hass)
    entity_id, mock_fixture = multiple_climate_entities
    mock_instance = request.getfixturevalue(mock_fixture)
    mock_instance.get_power_on.return_value = False
    mock_instance.set_temp.return_value = CommandResult(CommandStatus.REFUSED)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ClimateServiceArgument.TEMPERATURE: 23,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )

    mock_instance.set_mode.assert_awaited_once_with(whirlpool.aircon.Mode.Heat)
    mock_instance.set_temp.assert_awaited_once_with(23)
    mock_instance.set_power_on.assert_not_awaited()


@pytest.mark.parametrize(
    ("service", "service_data", "request_method"),
    [
        (ClimateService.TURN_OFF, {}, "set_power_on"),
        (ClimateService.TURN_ON, {}, "set_power_on"),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            "set_mode",
        ),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            "set_power_on",
        ),
        (
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 20},
            "set_temp",
        ),
        (
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_AUTO},
            "set_fanspeed",
        ),
        (
            ClimateService.SET_SWING_MODE,
            {ClimateServiceArgument.SWING_MODE: SWING_OFF},
            "set_h_louver_swing",
        ),
    ],
)
async def test_service_request_failure(
    hass: HomeAssistant,
    service: str,
    service_data: dict,
    request_method: str,
    multiple_climate_entities: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """Test controlling the entity through service calls."""
    await init_integration(hass)
    entity_id, mock_fixture = multiple_climate_entities
    mock_instance = request.getfixturevalue(mock_fixture)
    getattr(mock_instance, request_method).return_value = CommandResult(
        CommandStatus.REFUSED
    )

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id, **service_data},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("service", "service_data"),
    [
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
        ),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
        ),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.FAN_ONLY},
        ),
        (
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: 23,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
        ),
    ],
)
async def test_service_hvac_mode_turn_on(
    hass: HomeAssistant,
    service: str,
    service_data: dict,
    multiple_climate_entities: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """Test that the HVAC mode service call turns on the entity, if it is off."""
    await init_integration(hass)
    entity_id, mock_fixture = multiple_climate_entities
    mock_instance = request.getfixturevalue(mock_fixture)

    mock_instance.get_power_on.return_value = False
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id, **service_data},
        blocking=True,
    )
    mock_instance.set_power_on.assert_called_once_with(True)

    # Test that set_power_on is not called if the device is already on
    mock_instance.set_power_on.reset_mock()
    mock_instance.get_power_on.return_value = True

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id, **service_data},
        blocking=True,
    )
    mock_instance.set_power_on.assert_not_called()


@pytest.mark.parametrize(
    ("service", "service_data", "exception"),
    [
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO},
            ServiceValidationError,
        ),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.DRY},
            ServiceValidationError,
        ),
        (
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: 23,
                ClimateServiceArgument.HVAC_MODE: HVACMode.DRY,
            },
            ServiceValidationError,
        ),
        (
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_MIDDLE},
            ServiceValidationError,
        ),
    ],
)
async def test_service_unsupported(
    hass: HomeAssistant,
    service: str,
    service_data: dict,
    exception: type[Exception],
    multiple_climate_entities: tuple[str, str],
) -> None:
    """Test that unsupported service calls are handled properly."""
    await init_integration(hass)
    entity_id, _ = multiple_climate_entities

    with pytest.raises(exception):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id, **service_data},
            blocking=True,
        )


@pytest.mark.parametrize("has_mode_discovery", [False, True])
async def test_sixth_sense_state(
    hass: HomeAssistant,
    mock_aircon1_api: MagicMock,
    mock_aircon2_api: MagicMock,
    has_mode_discovery: bool,
) -> None:
    """Only models offering 6th Sense report Auto, regardless of the active cycle."""
    mock_aircon1_api.get_supported_modes.return_value = set(whirlpool.aircon.Mode)
    mock_aircon1_api.get_sixthsense_mode.return_value = True
    if has_mode_discovery:
        mock_aircon2_api.get_supported_modes.return_value = {whirlpool.aircon.Mode.Cool}
    else:
        del mock_aircon2_api.get_supported_modes
    await init_integration(hass)
    entity_id = "climate.aircon_said1"
    first = hass.states.get(entity_id)
    second = hass.states.get("climate.aircon_said2")
    assert first is not None and second is not None
    assert (
        HVACMode.AUTO in first.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )
    assert (
        HVACMode.AUTO
        not in second.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )
    assert first.state == HVACMode.AUTO
    assert first.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None

    mock_aircon1_api.get_mode.return_value = whirlpool.aircon.Mode.Heat
    assert (
        await update_ac_state(hass, entity_id, mock_aircon1_api)
    ).state == HVACMode.AUTO

    mock_aircon1_api.get_power_on.return_value = None
    state = await update_ac_state(hass, entity_id, mock_aircon1_api)
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None
    mock_aircon1_api.get_power_on.return_value = False
    state = await update_ac_state(hass, entity_id, mock_aircon1_api)
    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None

    mock_aircon1_api.get_power_on.return_value = True
    mock_aircon1_api.get_sixthsense_mode.return_value = False
    state = await update_ac_state(hass, entity_id, mock_aircon1_api)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20


async def test_set_sixth_sense(
    hass: HomeAssistant, mock_aircon1_api: MagicMock
) -> None:
    """Select 6th Sense before turning on, without sending a manual setpoint."""
    mock_aircon1_api.get_supported_modes.return_value = set(whirlpool.aircon.Mode)
    mock_aircon1_api.get_power_on.return_value = False
    mock_aircon1_api.set_mode.return_value = CommandResult(CommandStatus.OK)
    mock_aircon1_api.set_power_on.return_value = CommandResult(CommandStatus.OK)
    await init_integration(hass)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: "climate.aircon_said1",
            ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO,
        },
        blocking=True,
    )
    mock_aircon1_api.assert_has_calls(
        [
            call.set_mode(whirlpool.aircon.Mode.SixthSense),
            call.get_power_on(),
            call.set_power_on(True),
        ]
    )
    mock_aircon1_api.set_temp.assert_not_awaited()


@pytest.mark.parametrize("power_on", [True, False, None])
@pytest.mark.parametrize(
    ("sixth_sense", "mode_data"),
    [
        pytest.param(
            False, {ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO}, id="select_auto"
        ),
        pytest.param(True, {}, id="already_auto"),
        pytest.param(True, {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF}, id="off"),
    ],
)
async def test_sixth_sense_rejects_temperature(
    hass: HomeAssistant,
    mock_aircon1_api: MagicMock,
    power_on: bool | None,
    sixth_sense: bool,
    mode_data: dict[str, HVACMode],
) -> None:
    """Reject manual targets before changing mode, temperature or power."""
    mock_aircon1_api.get_supported_modes.return_value = set(whirlpool.aircon.Mode)
    mock_aircon1_api.get_power_on.return_value = power_on
    mock_aircon1_api.get_sixthsense_mode.return_value = sixth_sense
    await init_integration(hass)
    data: dict[str, str | int] = {
        TargetKey.ENTITY_ID: "climate.aircon_said1",
        ClimateServiceArgument.TEMPERATURE: 23,
        **mode_data,
    }
    with pytest.raises(ServiceValidationError, match="6th Sense"):
        await hass.services.async_call(
            CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE, data, blocking=True
        )
    mock_aircon1_api.set_mode.assert_not_awaited()
    mock_aircon1_api.set_temp.assert_not_awaited()
    mock_aircon1_api.set_power_on.assert_not_awaited()
