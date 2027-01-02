"""Velbus climate platform tests."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from velbusaio.exceptions import VelbusMemoryTimeout
from velbusaio.temp_settings import TemperatureSettings

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_AWAY,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_HOME,
    ClimateEntityCapabilityAttribute,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import get_entity_id, init_integration


async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.CLIMATE]):
        await init_integration(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_set_target_temperature(
    hass: HomeAssistant,
    mock_temperature: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the target temperature climate action."""
    await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, CLIMATE_DOMAIN, "asdfghjk-3")

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.TEMPERATURE: 29,
        },
        blocking=True,
    )
    mock_temperature.set_temp.assert_called_once_with(29)


async def test_device_temperature_limits(
    hass: HomeAssistant,
    mock_temperature: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Use the thermostat's configured limits as its HVAC mode changes."""
    mock_temperature.get_cool_mode.return_value = False
    mock_temperature.get_temp_settings.return_value = TemperatureSettings(
        88, AsyncMock(), layout="gp"
    )
    settings_ready = asyncio.Event()

    async def refresh_settings(*, force: bool) -> dict[str, float]:
        assert force is False
        await settings_ready.wait()
        return {
            "heat_lower": 5.0,
            "heat_upper": 28.5,
            "cool_lower": 16.0,
            "cool_upper": 36.0,
        }

    mock_temperature.refresh_temp_settings.side_effect = refresh_settings
    with patch("homeassistant.components.velbus.PLATFORMS", [Platform.CLIMATE]):
        await init_integration(hass, config_entry)

    entity_id = get_entity_id(entity_registry, CLIMATE_DOMAIN, "asdfghjk-3")
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 7

    settings_ready.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 5
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 28.5

    service_data = {
        TargetKey.ENTITY_ID: entity_id,
        ClimateServiceArgument.TEMPERATURE: 5,
    }
    await hass.services.async_call(
        CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE, service_data, blocking=True
    )

    mock_temperature.get_cool_mode.return_value = True
    await mock_temperature.on_status_update.call_args.args[0]()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 16
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 36
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE, service_data, blocking=True
        )

    assert err.value.translation_key == "temp_out_of_range"
    mock_temperature.set_temp.assert_awaited_once_with(5)
    mock_temperature.refresh_temp_settings.assert_awaited_once_with(force=False)


@pytest.mark.parametrize(
    ("layout", "values", "error"),
    [
        pytest.param("gp", {"heat_upper": 30.0}, None, id="incomplete"),
        pytest.param(
            "gp", {"heat_lower": 30.0, "heat_upper": 5.0}, None, id="reversed"
        ),
        pytest.param(
            "classic", {"heat_lower": 0.0, "heat_upper": 30.0}, None, id="classic"
        ),
        pytest.param(
            "gp", {}, VelbusMemoryTimeout(88, operation="temp settings"), id="timeout"
        ),
    ],
)
async def test_default_temperature_limits(
    hass: HomeAssistant,
    mock_temperature: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    layout: str,
    values: dict[str, float],
    error: VelbusMemoryTimeout | None,
) -> None:
    """Keep the default range when a thermostat cannot supply both limits."""
    mock_temperature.get_temp_settings.return_value = TemperatureSettings(
        88, AsyncMock(), layout=layout
    )
    mock_temperature.refresh_temp_settings.return_value = values
    mock_temperature.refresh_temp_settings.side_effect = error
    await init_integration(hass, config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = get_entity_id(entity_registry, CLIMATE_DOMAIN, "asdfghjk-3")
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 7
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 35


async def test_manager_uses_default_temperature_limits(
    hass: HomeAssistant,
    controller: AsyncMock,
    mock_temperature: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Keep the default range when connected through Velbus Manager."""
    controller.return_value.raw_backend = None
    mock_temperature.get_temp_settings.return_value = TemperatureSettings(
        88, AsyncMock(), layout="gp"
    )
    await init_integration(hass, config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = get_entity_id(entity_registry, CLIMATE_DOMAIN, "asdfghjk-3")
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 7
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 35
    mock_temperature.refresh_temp_settings.assert_not_awaited()


@pytest.mark.parametrize(
    ("set_mode", "expected_mode"),
    [
        (PRESET_AWAY, "night"),
        (PRESET_COMFORT, "comfort"),
        (PRESET_ECO, "safe"),
        (PRESET_HOME, "day"),
    ],
)
async def test_set_preset_mode(
    hass: HomeAssistant,
    mock_temperature: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    set_mode: str,
    expected_mode: str,
) -> None:
    """Test the preset mode climate action."""
    await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, CLIMATE_DOMAIN, "asdfghjk-3")
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: set_mode,
        },
        blocking=True,
    )
    mock_temperature.set_preset.assert_called_once_with(expected_mode)


@pytest.mark.parametrize(
    ("set_mode"),
    [
        ("heat"),
        ("cool"),
    ],
)
async def test_set_hvac_mode(
    hass: HomeAssistant,
    mock_temperature: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    set_mode: str,
) -> None:
    """Test the hvac mode climate action."""
    await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, CLIMATE_DOMAIN, "asdfghjk-3")
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: set_mode,
        },
        blocking=True,
    )
    mock_temperature.set_mode.assert_called_once_with(set_mode)


async def test_set_hvac_mode_invalid(
    hass: HomeAssistant,
    mock_temperature: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the hvac mode climate action with an invalid mode."""
    await init_integration(hass, config_entry)
    entity_id = get_entity_id(entity_registry, CLIMATE_DOMAIN, "asdfghjk-3")
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ClimateServiceArgument.HVAC_MODE: "auto",
            },
            blocking=True,
        )
    mock_temperature.set_mode.assert_not_called()
