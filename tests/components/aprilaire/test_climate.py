"""Tests for the Aprilaire climate platform."""

from unittest.mock import AsyncMock

import pytest

from homeassistant.components.aprilaire.const import DOMAIN
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

ENTITY_ID = "climate.aprilaire_thermostat"


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("preset_mode", "hold"),
    [
        pytest.param("none", 0, id="none"),
        pytest.param("away", 3, id="away"),
        pytest.param("Vacation", 4, id="vacation"),
    ],
)
async def test_set_preset_mode(
    hass: HomeAssistant, mock_client: AsyncMock, preset_mode: str, hold: int
) -> None:
    """Test setting a preset mode sets the matching hold."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: preset_mode,
        },
        blocking=True,
    )

    mock_client.set_hold.assert_awaited_once_with(hold)


@pytest.mark.usefixtures("init_integration")
async def test_set_preset_mode_not_settable(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Test setting the active temporary hold preset raises a validation error."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: "Temporary",
            },
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "preset_mode_not_settable"
    mock_client.set_hold.assert_not_awaited()
