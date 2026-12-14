"""Tests for Mill climate."""

from typing import Any
from unittest.mock import MagicMock, call

from mill_local import OperationMode
import pytest
from pytest_homeassistant.common import MockConfigEntry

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
from homeassistant.exceptions import ServiceValidationError

from . import CLOUD_HEATER_ID, setup_integration

CLOUD_CLIMATE = "climate.cloud_heater"
LOCAL_CLIMATE = "climate.mill_heatergen3panel"


async def call_climate_service(
    hass: HomeAssistant, entity_id: str, service: str, data: dict[str, Any]
) -> None:
    """Call a climate action on a Mill heater."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        data | {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )


@pytest.mark.usefixtures("recorder_mock", "init_integration")
@pytest.mark.parametrize("connection_type", [CLOUD])
@pytest.mark.parametrize(
    (
        "service",
        "service_data",
        "reported_power_status",
        "reported_set_temp",
        "heater_control_calls",
        "set_heater_temp_calls",
        "expected_mode",
        "expected_temperature",
    ),
    [
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            True,
            20.0,
            [call(CLOUD_HEATER_ID, power_status=True)],
            [],
            HVACMode.HEAT,
            20,
            id="hvac_mode_heat",
        ),
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            False,
            20.0,
            [call(CLOUD_HEATER_ID, power_status=False)],
            [],
            HVACMode.OFF,
            20,
            id="hvac_mode_off",
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: 25,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            True,
            25.0,
            [call(CLOUD_HEATER_ID, power_status=True)],
            [call(CLOUD_HEATER_ID, 25.0)],
            HVACMode.HEAT,
            25,
            id="temperature_and_heat",
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: 25,
                ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
            },
            False,
            25.0,
            [call(CLOUD_HEATER_ID, power_status=False)],
            [call(CLOUD_HEATER_ID, 25.0)],
            HVACMode.OFF,
            25,
            id="temperature_and_off",
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 25},
            False,
            25.0,
            [],
            [call(CLOUD_HEATER_ID, 25.0)],
            HVACMode.OFF,
            25,
            id="temperature",
        ),
    ],
)
async def test_cloud_heater(
    hass: HomeAssistant,
    mock_mill_client: MagicMock,
    service: str,
    service_data: dict[str, Any],
    reported_power_status: bool,
    reported_set_temp: float,
    heater_control_calls: list,
    set_heater_temp_calls: list,
    expected_mode: HVACMode,
    expected_temperature: float,
) -> None:
    """Test controlling a cloud heater."""
    state = hass.states.get(CLOUD_CLIMATE)
    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20

    # What the API reports on the refresh after the action
    heater = mock_mill_client.devices[CLOUD_HEATER_ID]
    heater.power_status = reported_power_status
    heater.set_temp = reported_set_temp

    await call_climate_service(hass, CLOUD_CLIMATE, service, service_data)

    assert mock_mill_client.heater_control.mock_calls == heater_control_calls
    assert mock_mill_client.set_heater_temp.mock_calls == set_heater_temp_calls
    state = hass.states.get(CLOUD_CLIMATE)
    assert state.state == expected_mode
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == expected_temperature
    )


@pytest.mark.usefixtures("recorder_mock", "init_integration")
@pytest.mark.parametrize("connection_type", [CLOUD])
@pytest.mark.parametrize(
    ("service", "service_data", "set_heater_temp_calls"),
    [
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [],
            id="hvac_mode",
        ),
        # The temperature is set before the HVAC mode is validated
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: 25,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            [call(CLOUD_HEATER_ID, 25.0)],
            id="temperature_and_hvac_mode",
        ),
    ],
)
async def test_cloud_heater_unsupported_hvac_mode(
    hass: HomeAssistant,
    mock_mill_client: MagicMock,
    service: str,
    service_data: dict[str, Any],
    set_heater_temp_calls: list,
) -> None:
    """Test an unsupported HVAC mode does not refresh the cloud heater."""
    mock_mill_client.devices[CLOUD_HEATER_ID].set_temp = 25.0

    with pytest.raises(ServiceValidationError):
        await call_climate_service(hass, CLOUD_CLIMATE, service, service_data)

    mock_mill_client.heater_control.assert_not_called()
    assert mock_mill_client.set_heater_temp.mock_calls == set_heater_temp_calls
    state = hass.states.get(CLOUD_CLIMATE)
    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20


@pytest.mark.parametrize("connection_type", [LOCAL])
@pytest.mark.parametrize(
    (
        "service",
        "service_data",
        "reported",
        "control_individually_calls",
        "mode_off_calls",
        "set_target_temperature_calls",
        "expected_mode",
        "expected_temperature",
    ),
    [
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            {"operation_mode": OperationMode.CONTROL_INDIVIDUALLY.value},
            [call()],
            [],
            [],
            HVACMode.HEAT,
            22,
            id="hvac_mode_heat",
        ),
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            {},
            [],
            [call()],
            [],
            HVACMode.OFF,
            22,
            id="hvac_mode_off",
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: 25,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            {
                "operation_mode": OperationMode.CONTROL_INDIVIDUALLY.value,
                "set_temperature": 25,
            },
            [call()],
            [],
            [call(25.0)],
            HVACMode.HEAT,
            25,
            id="temperature_and_heat",
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: 25,
                ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
            },
            {"set_temperature": 25},
            [],
            [call()],
            [call(25.0)],
            HVACMode.OFF,
            25,
            id="temperature_and_off",
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 25},
            {"set_temperature": 25},
            [],
            [],
            [call(25.0)],
            HVACMode.OFF,
            25,
            id="temperature",
        ),
    ],
)
async def test_local_heater(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    service_data: dict[str, Any],
    reported: dict[str, Any],
    control_individually_calls: list,
    mode_off_calls: list,
    set_target_temperature_calls: list,
    expected_mode: HVACMode,
    expected_temperature: float,
) -> None:
    """Test controlling a local heater."""
    status = mock_mill_local_client.fetch_heater_and_sensor_data.return_value
    status["operation_mode"] = OperationMode.OFF.value
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(LOCAL_CLIMATE)
    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22

    # What the heater reports on the refresh after the action
    mock_mill_local_client.fetch_heater_and_sensor_data.return_value = status | reported

    await call_climate_service(hass, LOCAL_CLIMATE, service, service_data)

    assert (
        mock_mill_local_client.set_operation_mode_control_individually.mock_calls
        == control_individually_calls
    )
    assert mock_mill_local_client.set_operation_mode_off.mock_calls == mode_off_calls
    assert (
        mock_mill_local_client.set_target_temperature.mock_calls
        == set_target_temperature_calls
    )
    state = hass.states.get(LOCAL_CLIMATE)
    assert state.state == expected_mode
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == expected_temperature
    )


@pytest.mark.parametrize("connection_type", [LOCAL])
@pytest.mark.parametrize(
    ("service", "service_data", "set_target_temperature_calls"),
    [
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [],
            id="hvac_mode",
        ),
        # The temperature is set before the HVAC mode is validated
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TEMPERATURE: 25,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            [call(25.0)],
            id="temperature_and_hvac_mode",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_local_heater_unsupported_hvac_mode(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    service: str,
    service_data: dict[str, Any],
    set_target_temperature_calls: list,
) -> None:
    """Test an unsupported HVAC mode does not refresh the local heater."""
    status = mock_mill_local_client.fetch_heater_and_sensor_data.return_value
    mock_mill_local_client.fetch_heater_and_sensor_data.return_value = status | {
        "set_temperature": 25
    }

    with pytest.raises(ServiceValidationError):
        await call_climate_service(hass, LOCAL_CLIMATE, service, service_data)

    mock_mill_local_client.set_operation_mode_control_individually.assert_not_called()
    mock_mill_local_client.set_operation_mode_off.assert_not_called()
    assert (
        mock_mill_local_client.set_target_temperature.mock_calls
        == set_target_temperature_calls
    )
    state = hass.states.get(LOCAL_CLIMATE)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22
