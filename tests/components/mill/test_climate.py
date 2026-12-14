"""Tests for Mill climate."""

import contextlib
from contextlib import nullcontext
from unittest.mock import MagicMock, call

from mill import Heater
from mill_local import OperationMode
import pytest

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.mill.const import CLOUD, LOCAL
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import CLOUD_HEATER_ID

CLOUD_CLIMATE = "climate.cloud_heater"
LOCAL_CLIMATE = "climate.mill_heatergen3panel"

TEST_SET_TEMPERATURE = 25
TEST_AMBIENT_TEMPERATURE = 20

NULL_EFFECT = nullcontext()


@pytest.fixture
def mock_mill_local_client(mock_mill_local_client: MagicMock) -> MagicMock:
    """Start the local heater switched off."""
    mock_mill_local_client.fetch_heater_and_sensor_data.return_value = {
        "ambient_temperature": TEST_AMBIENT_TEMPERATURE,
        "set_temperature": TEST_AMBIENT_TEMPERATURE,
        "current_power": 0,
        "control_signal": 0,
        "raw_ambient_temperature": TEST_AMBIENT_TEMPERATURE,
        "operation_mode": OperationMode.OFF.value,
    }
    return mock_mill_local_client


@pytest.fixture
def functional_cloud_heater(mock_mill_client: MagicMock) -> Heater:
    """Let the cloud client update its heater like the API would."""
    heater: Heater = mock_mill_client.devices[CLOUD_HEATER_ID]

    def calculate_heating() -> None:
        if heater.power_status and heater.set_temp > heater.current_temp:
            heater.is_heating = True

    def set_temperature(device_id: str, set_temp: float) -> None:
        assert device_id == CLOUD_HEATER_ID
        heater.set_temp = set_temp
        calculate_heating()

    def heater_control(device_id: str, power_status: bool) -> None:
        assert device_id == CLOUD_HEATER_ID
        # power_status says whether we want to heat, while is_heating
        # depends on the temperature and internal state.
        heater.power_status = power_status
        calculate_heating()

    mock_mill_client.set_heater_temp.side_effect = set_temperature
    mock_mill_client.heater_control.side_effect = heater_control
    return heater


@pytest.fixture
def functional_local_heater(mock_mill_local_client: MagicMock) -> dict:
    """Let the local client update its status like the API would."""
    status = mock_mill_local_client.fetch_heater_and_sensor_data.return_value

    def set_temperature(target_temperature: float) -> None:
        status["set_temperature"] = target_temperature

    def set_operation_mode(operation_mode: OperationMode) -> None:
        status["operation_mode"] = operation_mode.value

    mock_mill_local_client.set_target_temperature.side_effect = set_temperature
    mock_mill_local_client.set_operation_mode_control_individually.side_effect = (
        lambda: set_operation_mode(OperationMode.CONTROL_INDIVIDUALLY)
    )
    mock_mill_local_client.set_operation_mode_off.side_effect = lambda: (
        set_operation_mode(OperationMode.OFF)
    )
    return status


@pytest.mark.parametrize(
    (
        "before_state",
        "before_attrs",
        "service_name",
        "service_params",
        "effect",
        "heater_control_calls",
        "heater_set_temp_calls",
        "after_state",
        "after_attrs",
    ),
    [
        # set_hvac_mode
        (
            HVACMode.OFF,
            {},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            NULL_EFFECT,
            [call(CLOUD_HEATER_ID, power_status=True)],
            [],
            HVACMode.HEAT,
            {},
        ),
        (
            HVACMode.OFF,
            {},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            NULL_EFFECT,
            [call(CLOUD_HEATER_ID, power_status=False)],
            [],
            HVACMode.OFF,
            {},
        ),
        (
            HVACMode.OFF,
            {},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            pytest.raises(HomeAssistantError),
            [],
            [],
            HVACMode.OFF,
            {},
        ),
        # set_temperature (with hvac mode)
        (
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: TEST_SET_TEMPERATURE,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            NULL_EFFECT,
            [call(CLOUD_HEATER_ID, power_status=True)],
            [call(CLOUD_HEATER_ID, float(TEST_SET_TEMPERATURE))],
            HVACMode.HEAT,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_SET_TEMPERATURE},
        ),
        (
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: TEST_SET_TEMPERATURE,
                ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
            },
            NULL_EFFECT,
            [call(CLOUD_HEATER_ID, power_status=False)],
            [call(CLOUD_HEATER_ID, float(TEST_SET_TEMPERATURE))],
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_SET_TEMPERATURE},
        ),
        (
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: TEST_SET_TEMPERATURE},
            NULL_EFFECT,
            [],
            [call(CLOUD_HEATER_ID, float(TEST_SET_TEMPERATURE))],
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_SET_TEMPERATURE},
        ),
        (
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: TEST_SET_TEMPERATURE,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            pytest.raises(HomeAssistantError),
            # MillHeater will set the temperature before calling
            # async_handle_set_hvac_mode, meaning an invalid HVAC mode
            # will raise only after the temperature is set.
            [],
            [call(CLOUD_HEATER_ID, float(TEST_SET_TEMPERATURE))],
            HVACMode.OFF,
            # likewise, in this test, it hasn't had the chance to update
            # its ambient temperature, because the exception is raised
            # before a refresh can be requested from the coordinator
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
        ),
    ],
)
@pytest.mark.usefixtures("recorder_mock", "functional_cloud_heater", "init_integration")
@pytest.mark.parametrize("connection_type", [CLOUD])
async def test_cloud_heater(
    hass: HomeAssistant,
    mock_mill_client: MagicMock,
    before_state: HVACMode,
    before_attrs: dict,
    service_name: str,
    service_params: dict,
    effect: contextlib.AbstractContextManager,
    heater_control_calls: list,
    heater_set_temp_calls: list,
    after_state: HVACMode,
    after_attrs: dict,
) -> None:
    """Tests setting HVAC mode for a cloud heater."""

    state = hass.states.get(CLOUD_CLIMATE)
    assert state is not None
    assert state.state == before_state
    for attr, value in before_attrs.items():
        assert state.attributes.get(attr) == value

    with effect:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service_name,
            service_params | {TargetKey.ENTITY_ID: CLOUD_CLIMATE},
            blocking=True,
        )

    await hass.async_block_till_done()

    mock_mill_client.heater_control.assert_has_calls(heater_control_calls)
    mock_mill_client.set_heater_temp.assert_has_calls(heater_set_temp_calls)

    state = hass.states.get(CLOUD_CLIMATE)
    assert state is not None
    assert state.state == after_state
    for attr, value in after_attrs.items():
        assert state.attributes.get(attr) == value


@pytest.mark.parametrize(
    (
        "before_state",
        "before_attrs",
        "service_name",
        "service_params",
        "effect",
        "heater_mode_set_individually_calls",
        "heater_mode_set_off_calls",
        "heater_set_target_temperature_calls",
        "after_state",
        "after_attrs",
    ),
    [
        # set_hvac_mode
        (
            HVACMode.OFF,
            {},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            NULL_EFFECT,
            [call()],
            [],
            [],
            HVACMode.HEAT,
            {},
        ),
        (
            HVACMode.OFF,
            {},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            NULL_EFFECT,
            [],
            [call()],
            [],
            HVACMode.OFF,
            {},
        ),
        (
            HVACMode.OFF,
            {},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            pytest.raises(HomeAssistantError),
            [],
            [],
            [],
            HVACMode.OFF,
            {},
        ),
        # set_temperature (with hvac mode)
        (
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: TEST_SET_TEMPERATURE,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            NULL_EFFECT,
            [call()],
            [],
            [call(float(TEST_SET_TEMPERATURE))],
            HVACMode.HEAT,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_SET_TEMPERATURE},
        ),
        (
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: TEST_SET_TEMPERATURE,
                ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
            },
            NULL_EFFECT,
            [],
            [call()],
            [call(float(TEST_SET_TEMPERATURE))],
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_SET_TEMPERATURE},
        ),
        (
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: TEST_SET_TEMPERATURE},
            NULL_EFFECT,
            [],
            [],
            [call(float(TEST_SET_TEMPERATURE))],
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_SET_TEMPERATURE},
        ),
        (
            HVACMode.OFF,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: TEST_SET_TEMPERATURE,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            pytest.raises(HomeAssistantError),
            # LocalMillHeater will set the temperature before calling
            # async_handle_set_hvac_mode, meaning an invalid HVAC mode
            # will raise only after the temperature is set.
            [],
            [],
            [call(float(TEST_SET_TEMPERATURE))],
            HVACMode.OFF,
            # likewise, in this test, it hasn't had the chance to update
            # its ambient temperature, because the exception is raised
            # before a refresh can be requested from the coordinator
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: TEST_AMBIENT_TEMPERATURE},
        ),
    ],
)
@pytest.mark.usefixtures("functional_local_heater", "init_integration")
@pytest.mark.parametrize("connection_type", [LOCAL])
async def test_local_heater(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    before_state: HVACMode,
    before_attrs: dict,
    service_name: str,
    service_params: dict,
    effect: contextlib.AbstractContextManager,
    heater_mode_set_individually_calls: list,
    heater_mode_set_off_calls: list,
    heater_set_target_temperature_calls: list,
    after_state: HVACMode,
    after_attrs: dict,
) -> None:
    """Tests setting HVAC mode for a local heater."""

    state = hass.states.get(LOCAL_CLIMATE)
    assert state is not None
    assert state.state == before_state
    for attr, value in before_attrs.items():
        assert state.attributes.get(attr) == value

    with effect:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service_name,
            service_params | {TargetKey.ENTITY_ID: LOCAL_CLIMATE},
            blocking=True,
        )
    await hass.async_block_till_done()

    mock_mill_local_client.set_operation_mode_control_individually.assert_has_calls(
        heater_mode_set_individually_calls
    )
    mock_mill_local_client.set_operation_mode_off.assert_has_calls(
        heater_mode_set_off_calls
    )
    mock_mill_local_client.set_target_temperature.assert_has_calls(
        heater_set_target_temperature_calls
    )

    state = hass.states.get(LOCAL_CLIMATE)
    assert state is not None
    assert state.state == after_state
    for attr, value in after_attrs.items():
        assert state.attributes.get(attr) == value
