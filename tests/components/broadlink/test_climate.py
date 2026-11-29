"""Tests for Broadlink climate."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock

from broadlink_async.exceptions import BroadlinkException
import pytest

from homeassistant.components.broadlink.climate import SensorMode
from homeassistant.components.broadlink.const import DOMAIN
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from . import get_device


@pytest.mark.parametrize(
    (
        "api_return_value",
        "expected_state",
        "expected_current_temperature",
        "expected_temperature",
        "expected_hvac_action",
    ),
    [
        (
            {
                "sensor": SensorMode.INNER_SENSOR_CONTROL.value,
                "power": 1,
                "auto_mode": 0,
                "active": 1,
                "room_temp": 22,
                "thermostat_temp": 23,
                "external_temp": 30,
            },
            HVACMode.HEAT,
            22,
            23,
            HVACAction.HEATING,
        ),
        (
            {
                "sensor": SensorMode.OUTER_SENSOR_CONTROL.value,
                "power": 1,
                "auto_mode": 1,
                "active": 0,
                "room_temp": 22,
                "thermostat_temp": 23,
                "external_temp": 30,
            },
            HVACMode.AUTO,
            30,
            23,
            HVACAction.IDLE,
        ),
        (
            {
                "sensor": SensorMode.INNER_SENSOR_CONTROL.value,
                "power": 0,
                "auto_mode": 0,
                "active": 0,
                "room_temp": 22,
                "thermostat_temp": 23,
                "external_temp": 30,
            },
            HVACMode.OFF,
            22,
            23,
            HVACAction.OFF,
        ),
        (
            {
                "sensor": SensorMode.INNER_SENSOR_CONTROL.value,
                "power": 0,
                "auto_mode": 1,
                "active": 1,
                "heating_cooling": 1,
                "room_temp": 22,
                "thermostat_temp": 23,
                "external_temp": 30,
            },
            HVACMode.OFF,
            22,
            23,
            HVACAction.OFF,
        ),
    ],
)
async def test_climate(
    api_return_value: dict[str, Any],
    expected_state: HVACMode,
    expected_current_temperature: int,
    expected_temperature: int,
    expected_hvac_action: HVACAction,
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Broadlink climate."""

    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    mock_api.get_full_status.return_value = api_return_value
    mock_setup = await device.setup_entry(hass, mock_api=mock_api)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_setup.entry.unique_id), mock_setup.entry.entry_id
    )
    entries = er.async_entries_for_device(entity_registry, device_entry.id)
    climates = [entry for entry in entries if entry.domain == Platform.CLIMATE]
    assert len(climates) == 1

    climate = climates[0]

    await async_update_entity(hass, climate.entity_id)
    assert mock_setup.api.get_full_status.call_count == 2
    state = hass.states.get(climate.entity_id)
    assert state.state == expected_state
    assert state.attributes["current_temperature"] == expected_current_temperature
    assert state.attributes["temperature"] == expected_temperature
    assert state.attributes["hvac_action"] == expected_hvac_action


async def test_climate_set_temperature_turn_off_turn_on(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Broadlink climate."""

    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    mock_api.get_full_status.return_value = {
        "remote_lock": 0,
        "heating_cooling": 0,
        "sensor": SensorMode.INNER_SENSOR_CONTROL.value,
        "power": 1,
        "auto_mode": 0,
        "active": 1,
        "room_temp": 22,
        "thermostat_temp": 23,
        "external_temp": 30,
    }
    mock_setup = await device.setup_entry(hass, mock_api=mock_api)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_setup.entry.unique_id), mock_setup.entry.entry_id
    )
    entries = er.async_entries_for_device(entity_registry, device_entry.id)
    climates = [entry for entry in entries if entry.domain == Platform.CLIMATE]
    assert len(climates) == 1

    climate = climates[0]

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: climate.entity_id,
            ClimateServiceArgument.TEMPERATURE: "24",
        },
        blocking=True,
    )
    state = hass.states.get(climate.entity_id)

    assert mock_setup.api.set_temp.call_count == 1
    assert mock_setup.api.set_power.call_count == 0
    assert mock_setup.api.set_mode.call_count == 0
    assert state.attributes["temperature"] == 24

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: climate.entity_id,
        },
        blocking=True,
    )
    state = hass.states.get(climate.entity_id)

    assert mock_setup.api.set_temp.call_count == 1
    assert mock_setup.api.set_power.call_count == 1
    assert mock_setup.api.set_mode.call_count == 0
    assert state.state == HVACMode.OFF

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {
            TargetKey.ENTITY_ID: climate.entity_id,
        },
        blocking=True,
    )
    state = hass.states.get(climate.entity_id)

    assert mock_setup.api.set_temp.call_count == 1
    assert mock_setup.api.set_power.call_count == 2
    assert mock_setup.api.set_mode.call_count == 1
    assert state.state == HVACMode.HEAT


async def test_climate_setpoint_limits(hass: HomeAssistant) -> None:
    """Test the climate entity uses the device setpoint limits."""
    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    mock_api.get_full_status.return_value = {
        "sensor": SensorMode.INNER_SENSOR_CONTROL.value,
        "power": 1,
        "auto_mode": 0,
        "active": 0,
        "room_temp": 22,
        "thermostat_temp": 23,
        "svl": 10,
        "svh": 28,
    }
    await device.setup_entry(hass, mock_api=mock_api)

    state = hass.states.get("climate.guest_room")
    assert state.attributes["min_temp"] == 10
    assert state.attributes["max_temp"] == 28


@pytest.mark.parametrize(
    ("mode", "power", "direction"),
    [
        pytest.param(HVACMode.OFF, 0, 1, id="off"),
        pytest.param(HVACMode.AUTO, 1, 1, id="auto"),
        pytest.param(HVACMode.HEAT, 1, 0, id="heat"),
    ],
)
@pytest.mark.parametrize("remote_lock", [0, 1])
async def test_climate_preserves_fresh_power_settings(  # noqa: D103
    hass: HomeAssistant,
    mode: HVACMode,
    power: int,
    direction: int,
    remote_lock: int,
) -> None:
    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    status = {
        "sensor": 0,
        "power": 1,
        "auto_mode": 0,
        "active": 0,
        "remote_lock": 0,
        "heating_cooling": 0,
    }
    mock_api.get_full_status.return_value = status
    await device.setup_entry(hass, mock_api=mock_api)
    mock_api.get_full_status.return_value = {
        **status,
        "remote_lock": remote_lock,
        "heating_cooling": 1,
    }

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: "climate.guest_room",
            ClimateServiceArgument.HVAC_MODE: mode,
        },
        blocking=True,
    )

    mock_api.set_power.assert_awaited_once_with(
        power, remote_lock=remote_lock, heating_cooling=direction
    )


@pytest.mark.parametrize(
    ("direction", "active", "expected_action"),
    [
        pytest.param(0, 1, HVACAction.HEATING, id="heating"),
        pytest.param(1, 1, HVACAction.COOLING, id="cooling"),
        pytest.param(0, 0, HVACAction.IDLE, id="heating-idle"),
        pytest.param(1, 0, HVACAction.IDLE, id="cooling-idle"),
    ],
)
async def test_climate_auto_reports_preserved_direction(  # noqa: D103
    hass: HomeAssistant,
    direction: int,
    active: int,
    expected_action: HVACAction,
) -> None:
    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    status = {
        "sensor": 0,
        "power": 1,
        "auto_mode": 0,
        "active": active,
        "remote_lock": 1,
        "heating_cooling": direction,
    }
    mock_api.get_full_status.return_value = status
    await device.setup_entry(hass, mock_api=mock_api)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: "climate.guest_room",
            ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO,
        },
        blocking=True,
    )
    mock_api.set_power.assert_awaited_once_with(
        1, remote_lock=1, heating_cooling=direction
    )
    mock_api.get_full_status.return_value = {**status, "auto_mode": 1}
    await async_update_entity(hass, "climate.guest_room")

    state = hass.states.get("climate.guest_room")
    assert state.state == HVACMode.AUTO
    assert state.attributes["hvac_action"] == expected_action


async def test_climate_read_failure_does_not_write(hass: HomeAssistant) -> None:  # noqa: D103
    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    mock_api.get_full_status.return_value = {
        "sensor": 0,
        "power": 1,
        "active": 0,
        "auto_mode": 0,
    }
    await device.setup_entry(hass, mock_api=mock_api)
    mock_api.get_full_status = AsyncMock(side_effect=BroadlinkException("offline"))

    with pytest.raises(BroadlinkException, match="offline"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {TargetKey.ENTITY_ID: "climate.guest_room"},
            blocking=True,
        )

    mock_api.set_power.assert_not_awaited()
    assert hass.states.get("climate.guest_room").state == HVACMode.HEAT


async def test_climate_write_failure_keeps_state_and_releases_lock(  # noqa: D103
    hass: HomeAssistant,
) -> None:
    device = get_device("Guest room")
    mock_api = device.get_mock_api()
    mock_api.get_full_status.return_value = {
        "sensor": 0,
        "power": 1,
        "auto_mode": 0,
        "active": 0,
        "remote_lock": 1,
        "heating_cooling": 0,
    }
    await device.setup_entry(hass, mock_api=mock_api)
    mock_api.set_power.side_effect = [BroadlinkException("offline"), None]

    with pytest.raises(BroadlinkException, match="offline"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {TargetKey.ENTITY_ID: "climate.guest_room"},
            blocking=True,
        )

    assert hass.states.get("climate.guest_room").state == HVACMode.HEAT
    mock_api.set_mode.assert_not_awaited()

    async with asyncio.timeout(1):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {TargetKey.ENTITY_ID: "climate.guest_room"},
            blocking=True,
        )

    assert hass.states.get("climate.guest_room").state == HVACMode.OFF
    assert mock_api.set_power.await_count == 2
