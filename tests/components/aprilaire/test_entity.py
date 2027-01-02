"""Tests for the Aprilaire base entity."""

from typing import Any
from unittest.mock import AsyncMock

from pyaprilaire.const import Attribute
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.aprilaire.const import DOMAIN
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.humidifier import (
    DOMAIN as HUMIDIFIER_DOMAIN,
    HumidifierService,
    HumidifierServiceArgument,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

CLIMATE_ENTITY_ID = "climate.aprilaire_thermostat"
HUMIDIFIER_ENTITY_ID = "humidifier.aprilaire_humidifier"
SELECT_ENTITY_ID = "select.aprilaire_air_cleaning_mode"


@pytest.mark.parametrize(
    ("domain", "service", "data", "client_method"),
    [
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: CLIMATE_ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 21,
            },
            "update_setpoint",
            id="climate_set_temperature",
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_HUMIDITY,
            {
                TargetKey.ENTITY_ID: CLIMATE_ENTITY_ID,
                ClimateServiceArgument.HUMIDITY: 35,
            },
            "set_humidification_setpoint",
            id="climate_set_humidity",
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: CLIMATE_ENTITY_ID,
                ClimateServiceArgument.FAN_MODE: "on",
            },
            "update_fan_mode",
            id="climate_set_fan_mode",
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: CLIMATE_ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            "update_mode",
            id="climate_set_hvac_mode",
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: CLIMATE_ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: "away",
            },
            "set_hold",
            id="climate_set_preset_mode",
        ),
        pytest.param(
            HUMIDIFIER_DOMAIN,
            HumidifierService.SET_HUMIDITY,
            {
                TargetKey.ENTITY_ID: HUMIDIFIER_ENTITY_ID,
                HumidifierServiceArgument.HUMIDITY: 35,
            },
            "set_humidification_setpoint",
            id="humidifier_set_humidity",
        ),
        pytest.param(
            HUMIDIFIER_DOMAIN,
            HumidifierService.TURN_ON,
            {TargetKey.ENTITY_ID: HUMIDIFIER_ENTITY_ID},
            "set_humidification_setpoint",
            id="humidifier_turn_on",
        ),
        pytest.param(
            HUMIDIFIER_DOMAIN,
            HumidifierService.TURN_OFF,
            {TargetKey.ENTITY_ID: HUMIDIFIER_ENTITY_ID},
            "set_humidification_setpoint",
            id="humidifier_turn_off",
        ),
        pytest.param(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: SELECT_ENTITY_ID,
                SelectServiceArgument.OPTION: "automatic",
            },
            "set_air_cleaning",
            id="select_option",
        ),
    ],
)
async def test_action_not_connected(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    domain: str,
    service: str,
    data: dict[str, Any],
    client_method: str,
) -> None:
    """Test actions raise instead of queueing a write that would be dropped."""
    # The entities stay available while the client reconnects
    init_integration.runtime_data.async_set_updated_data(
        {Attribute.CONNECTED: False, Attribute.RECONNECTING: True}
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(domain, service, data, blocking=True)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "not_connected"
    getattr(mock_client, client_method).assert_not_awaited()
