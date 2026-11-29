"""Test the Anova BLE climate entity."""

from dataclasses import replace
from typing import Any
from unittest.mock import MagicMock

from pyanova_ble import (
    AnovaBLEError,
    AnovaBLERejectedError,
    AnovaState,
    TemperatureUnit,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import RUNNING_STATE, STOPPED_STATE

ENTITY_ID = "climate.anova"


@pytest.mark.parametrize(
    "state",
    [
        pytest.param(STOPPED_STATE, id="stopped_celsius"),
        pytest.param(
            replace(
                RUNNING_STATE,
                unit=TemperatureUnit.FAHRENHEIT,
                target_temperature=135.0,
                current_temperature=134.6,
            ),
            id="running_fahrenheit",
        ),
    ],
)
async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    state: AnovaState,
) -> None:
    """Test the climate entity matches the snapshot."""
    mock_anova.async_get_state.return_value = state
    await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("service", "data", "method", "new_state", "expected"),
    [
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            "async_start",
            RUNNING_STATE,
            HVACMode.HEAT,
            id="heat",
        ),
        pytest.param(
            ClimateService.TURN_ON,
            {},
            "async_start",
            RUNNING_STATE,
            HVACMode.HEAT,
            id="turn_on",
        ),
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            "async_stop",
            STOPPED_STATE,
            HVACMode.OFF,
            id="off",
        ),
    ],
)
async def test_set_hvac_mode(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    service: ClimateService,
    data: dict[str, Any],
    method: str,
    new_state: AnovaState,
    expected: HVACMode,
) -> None:
    """Test starting and stopping the cooker reads back its state."""
    mock_anova.async_get_state.return_value = new_state
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **data},
        blocking=True,
    )
    getattr(mock_anova, method).assert_awaited_once_with()
    assert hass.states.get(ENTITY_ID).state == expected


async def test_set_temperature(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test setting the target temperature in the cooker's unit."""
    mock_anova.async_get_state.return_value = replace(
        STOPPED_STATE, target_temperature=60.0
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 60.0},
        blocking=True,
    )
    mock_anova.async_set_target_temperature.assert_awaited_once_with(
        60.0, TemperatureUnit.CELSIUS
    )
    mock_anova.async_start.assert_not_called()
    assert hass.states.get(ENTITY_ID).attributes["temperature"] == 60.0


async def test_set_temperature_and_mode(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test setting the temperature and starting in one call."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 60.0,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    mock_anova.async_set_target_temperature.assert_awaited_once()
    mock_anova.async_start.assert_awaited_once_with()


async def test_set_temperature_unsupported_mode(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test an unsupported mode is rejected before anything is sent."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 60.0,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "not_valid_hvac_mode"
    mock_anova.async_set_target_temperature.assert_not_called()
    mock_anova.async_stop.assert_not_called()


@pytest.mark.parametrize(
    ("method", "error", "service", "data", "expected", "translation_key"),
    [
        pytest.param(
            "async_start",
            AnovaBLEError("boom"),
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            HomeAssistantError,
            "communication_error",
            id="communication",
        ),
        pytest.param(
            "async_set_target_temperature",
            AnovaBLERejectedError("kept"),
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 60.0},
            ServiceValidationError,
            "value_rejected",
            id="rejected",
        ),
    ],
)
async def test_command_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    method: str,
    error: Exception,
    service: ClimateService,
    data: dict[str, Any],
    expected: type[HomeAssistantError],
    translation_key: str,
) -> None:
    """Test a failed command raises a translated error."""
    getattr(mock_anova, method).side_effect = error
    with pytest.raises(expected) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, **data},
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key
