"""Tests for the Hisense AEH-W4A1 climate platform."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_BOOST,
    PRESET_ECO,
    PRESET_NONE,
    PRESET_SLEEP,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_component import async_update_entity

ENTITY_ID = "climate.1_2_3_4"


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the integration with a mocked device."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def sent_commands(client: AsyncMock) -> list[str]:
    """Return the commands sent to the device, without the status polls."""
    return [
        call.args[0]
        for call in client.command.await_args_list
        if call.args[0] != "status_102_0"
    ]


async def set_preset_mode(hass: HomeAssistant, preset_mode: str) -> None:
    """Call the set preset mode action on the entity."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: preset_mode,
        },
        blocking=True,
    )


@pytest.mark.parametrize(
    ("reported_status", "reported_preset", "expected_command"),
    [
        pytest.param({"efficient": "1"}, PRESET_BOOST, "turbo_off", id="boost"),
        pytest.param({"low_electricity": "1"}, PRESET_ECO, "energysave_off", id="eco"),
        pytest.param(
            {"sleep_status": "0000001"}, PRESET_SLEEP, "mode_heat", id="sleep"
        ),
        pytest.param({"sleep_status": "0000100"}, "sleep_4", "mode_heat", id="sleep_4"),
    ],
)
async def test_turn_off_preset_set_on_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_aehw4a1: AsyncMock,
    device_status: dict[str, str],
    reported_status: dict[str, str],
    reported_preset: str,
    expected_command: str,
) -> None:
    """Test turning off a preset that was set on the device, not by Home Assistant."""
    device_status.update(reported_status)
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == reported_preset
    mock_aehw4a1.command.reset_mock()

    await set_preset_mode(hass, PRESET_NONE)

    assert sent_commands(mock_aehw4a1) == [expected_command]


async def test_set_temperature_turns_off_boost_set_on_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_aehw4a1: AsyncMock,
    device_status: dict[str, str],
) -> None:
    """Test setting the temperature ends a boost that was set on the device."""
    device_status["efficient"] = "1"
    await setup_integration(hass, mock_config_entry)
    mock_aehw4a1.command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 20},
        blocking=True,
    )

    assert sent_commands(mock_aehw4a1) == ["turbo_off", "temp_20_C"]


async def test_turn_off_preset_set_by_home_assistant(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_aehw4a1: AsyncMock,
) -> None:
    """Test turning off a preset that Home Assistant set itself."""
    await setup_integration(hass, mock_config_entry)
    mock_aehw4a1.command.reset_mock()

    await set_preset_mode(hass, PRESET_ECO)
    await set_preset_mode(hass, PRESET_NONE)

    assert sent_commands(mock_aehw4a1) == ["energysave_on", "energysave_off"]


async def test_turn_off_preset_changed_on_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_aehw4a1: AsyncMock,
    device_status: dict[str, str],
) -> None:
    """Test the reported preset is turned off, not the one Home Assistant set."""
    await setup_integration(hass, mock_config_entry)
    device_status["low_electricity"] = "1"
    await set_preset_mode(hass, PRESET_ECO)

    device_status.update({"low_electricity": "0", "efficient": "1"})
    await async_update_entity(hass, ENTITY_ID)
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_BOOST
    mock_aehw4a1.command.reset_mock()

    await set_preset_mode(hass, PRESET_NONE)

    assert sent_commands(mock_aehw4a1) == ["turbo_off"]


async def test_turn_off_sleep_after_hvac_mode_changed_on_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_aehw4a1: AsyncMock,
    device_status: dict[str, str],
) -> None:
    """Test turning off sleep keeps an HVAC mode that was changed on the device."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == HVACMode.HEAT
    device_status["sleep_status"] = "0000001"
    await set_preset_mode(hass, PRESET_SLEEP)

    device_status["mode_status"] = "0010"
    await async_update_entity(hass, ENTITY_ID)
    assert hass.states.get(ENTITY_ID).state == HVACMode.COOL
    mock_aehw4a1.command.reset_mock()

    await set_preset_mode(hass, PRESET_NONE)

    assert sent_commands(mock_aehw4a1) == ["mode_cool"]


async def test_turn_off_preset_without_preset(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_aehw4a1: AsyncMock,
) -> None:
    """Test turning off the preset sends nothing when no preset is active."""
    await setup_integration(hass, mock_config_entry)
    mock_aehw4a1.command.reset_mock()

    await set_preset_mode(hass, PRESET_NONE)

    assert sent_commands(mock_aehw4a1) == []
