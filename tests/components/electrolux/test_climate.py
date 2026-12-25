"""Climate tests of Electrolux integration."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, call, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import get_appliance_id, merge_dict_recursive, setup_integration


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with patch("homeassistant.components.electrolux.PLATFORMS", [Platform.CLIMATE]):
        yield


@pytest.mark.usefixtures("appliances")
async def test_climate(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test states of the climate."""
    await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    (
        "appliance_fixture",
        "entity_id",
        "appliance_state",
        "service",
        "data",
        "commands",
    ),
    [
        # set temperature command tests
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {},
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 20},
            [{"targetTemperatureC": 20}],
        ),
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"temperatureRepresentation": "FAHRENHEIT", "targetTemperatureF": 70},
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 26.6},
            [{"targetTemperatureF": 80.0}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {},
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 20},
            [{"airConditioner": {"targetTemperature": 20}}],
        ),
        # turn on/off command tests
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {},
            ClimateService.TURN_ON,
            {},
            [{"executeCommand": "ON"}],
        ),
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {},
            ClimateService.TURN_OFF,
            {},
            [{"executeCommand": "OFF"}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {},
            ClimateService.TURN_ON,
            {},
            [{"airConditioner": {"executeCommand": "on"}}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {},
            ClimateService.TURN_OFF,
            {},
            [{"airConditioner": {"executeCommand": "off"}}],
        ),
        # set HVAC mode command tests
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"applianceState": "RUNNING", "mode": "COOL"},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [],
        ),
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"applianceState": "RUNNING"},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [{"mode": "COOL"}],
        ),
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"applianceState": "RUNNING"},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.FAN_ONLY},
            [{"mode": "FANONLY"}],
        ),
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"applianceState": "RUNNING"},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            [{"executeCommand": "OFF"}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running", "mode": "cool"}},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running", "mode": "dry"}},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [{"airConditioner": {"mode": "cool"}}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running"}},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO},
            [{"airConditioner": {"mode": "auto"}}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running"}},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.DRY},
            [{"airConditioner": {"mode": "dry"}}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running"}},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.FAN_ONLY},
            [{"airConditioner": {"mode": "fanOnly"}}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running"}},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            [{"airConditioner": {"executeCommand": "off"}}],
        ),
        # set HVAC mode while appliance off command tests
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"applianceState": "OFF"},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [{"executeCommand": "ON", "mode": "COOL"}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "off", "mode": None}},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [{"airConditioner": {"executeCommand": "on", "mode": "cool"}}],
        ),
        # set fan mode command tests
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"applianceState": "RUNNING"},
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_LOW},
            [{"fanSpeedSetting": "LOW"}],
        ),
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"applianceState": "RUNNING"},
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_MEDIUM},
            [{"fanSpeedSetting": "MIDDLE"}],
        ),
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"applianceState": "RUNNING"},
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_HIGH},
            [{"fanSpeedSetting": "HIGH"}],
        ),
        (
            "electrolux_ac",
            "climate.air_conditioner",
            {"applianceState": "RUNNING"},
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_AUTO},
            [{"fanSpeedSetting": "AUTO"}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running"}},
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_LOW},
            [{"airConditioner": {"fanMode": "low"}}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running"}},
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_MEDIUM},
            [{"airConditioner": {"fanMode": "medium"}}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running"}},
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_HIGH},
            [{"airConditioner": {"fanMode": "high"}}],
        ),
        (
            "electrolux_dam_ac",
            "climate.portable_air_conditioner",
            {"airConditioner": {"applianceState": "running"}},
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_AUTO},
            [{"airConditioner": {"fanMode": "auto"}}],
        ),
    ],
)
async def test_commands(
    hass: HomeAssistant,
    appliances: AsyncMock,
    appliance_fixture: str,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    appliance_state: dict[str, Any],
    service: str,
    data: dict[str, Any],
    commands: list[dict[str, Any]],
) -> None:
    """Test climate set temperature command."""

    appliance_id = get_appliance_id(appliance_fixture)

    state = await appliances.get_appliance_state(appliance_id)
    state.properties["reported"] = merge_dict_recursive(
        state.properties["reported"], appliance_state
    )

    appliances.get_appliance_state.side_effect = None
    appliances.get_appliance_state.return_value = state

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id} | data,
        blocking=True,
    )
    assert appliances.send_command.mock_calls == [
        call(appliance_id, command) for command in commands
    ]
