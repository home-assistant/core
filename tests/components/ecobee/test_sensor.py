"""Tests for ecobee sensor identity."""

from typing import Any
from unittest.mock import call, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_load_json_object_fixture
from requests_mock import Mocker

from homeassistant.components.ecobee.const import DOMAIN
from homeassistant.components.ecobee.services import (
    EcobeeService,
    EcobeeServiceArgument,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from .common import setup_platform


@pytest.fixture
async def same_name_thermostat(
    hass: HomeAssistant, requests_mock: Mocker
) -> dict[str, Any]:
    """Give the built-in sensor and room sensor the same name but different readings."""
    payload = await async_load_json_object_fixture(hass, "ecobee-data.json", "ecobee")
    thermostat = payload["thermostatList"][0]
    payload["thermostatList"] = [thermostat]
    wall, room = thermostat["remoteSensors"]
    room["name"] = wall["name"]
    wall["capability"][0]["value"] = "680"
    wall["capability"].append({"id": "3", "type": "occupancy", "value": "true"})
    wall["capability"].append({"id": "7", "type": "co2PPM", "value": "unknown"})
    thermostat["runtime"]["actualCO2"] = 550
    room["capability"][0]["value"] = "770"
    for climate in thermostat["program"]["climates"]:
        climate["sensors"] = [{"name": room["name"], "id": "rs:100:1"}]
    requests_mock.get("https://api.ecobee.com/1/thermostat", json=payload)

    return thermostat


async def test_same_name_sensors(
    hass: HomeAssistant,
    same_name_thermostat: dict[str, Any],
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A thermostat and a room sensor can have the same display name."""
    thermostat = same_name_thermostat
    room = thermostat["remoteSensors"][1]
    entry = await setup_platform(
        hass, [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.CLIMATE]
    )
    wall_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, thermostat["identifier"]), entry.entry_id
    )
    room_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, room["code"]), entry.entry_id
    )
    assert wall_device
    assert room_device
    for platform, unique_id, device, value in (
        (Platform.SENSOR, "8675309-ei:0-temperature", wall_device, "20.0"),
        (Platform.SENSOR, "8675309-ei:0-carbon_dioxide", wall_device, "550"),
        (Platform.SENSOR, "WKRP-temperature", room_device, "25.0"),
        (Platform.BINARY_SENSOR, "8675309-ei:0-occupancy", wall_device, STATE_ON),
        (Platform.BINARY_SENSOR, "WKRP-occupancy", room_device, STATE_OFF),
    ):
        entity_id = entity_registry.async_get_entity_id(platform, DOMAIN, unique_id)
        assert entity_id
        assert entity_registry.async_get(entity_id).device_id == device.id
        assert hass.states.get(entity_id).state == value

    device_registry.async_update_device(room_device.id, name_by_user="Window")
    thermostat["remoteSensors"][0]["capability"][0]["value"] = "unknown"
    room["name"] = "Renamed"
    room["capability"][0]["value"] = "716"
    room["capability"][1]["value"] = "true"
    thermostat["remoteSensors"].reverse()
    temperature = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, "WKRP-temperature"
    )
    occupancy = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, "WKRP-occupancy"
    )
    assert temperature
    assert occupancy
    wall_temperature = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, "8675309-ei:0-temperature"
    )
    assert wall_temperature
    freezer.tick(300)
    for entity_id in (temperature, occupancy, wall_temperature, "climate.ecobee"):
        await async_update_entity(hass, entity_id)
    assert hass.states.get(wall_temperature).state == STATE_UNKNOWN
    assert hass.states.get(temperature).state == "22.0"
    assert hass.states.get(occupancy).state == STATE_ON
    state = hass.states.get("climate.ecobee")
    assert state.attributes["active_sensors"] == ["Window"]
    assert state.attributes["available_sensors"] == [
        f"Window ({room_device.id})",
        f"ecobee ({wall_device.id})",
    ]


@pytest.mark.usefixtures("same_name_thermostat")
@pytest.mark.parametrize(
    ("identifier", "expected_calls"),
    [
        pytest.param("WKRP", [], id="keep-room-sensor"),
        pytest.param(
            "8675309", [call(0, "Home", sensor_ids=["ei:0"])], id="switch-to-thermostat"
        ),
    ],
)
async def test_same_name_sensor_selection(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    identifier: str,
    expected_calls: list,
) -> None:
    """Only a change of sensor should update a comfort setting."""
    entry = await setup_platform(hass, [Platform.SENSOR, Platform.CLIMATE])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, identifier), entry.entry_id
    )
    assert device
    with patch("pyecobee.Ecobee.update_climate_sensors") as update:
        await hass.services.async_call(
            DOMAIN,
            EcobeeService.SET_SENSORS_USED_IN_CLIMATE,
            {
                TargetKey.ENTITY_ID: "climate.ecobee",
                EcobeeServiceArgument.PRESET_MODE: "Home",
                EcobeeServiceArgument.DEVICE_IDS: [device.id],
            },
            blocking=True,
        )
        assert update.call_args_list == expected_calls


@pytest.mark.parametrize(
    ("field", "prefix"),
    [
        pytest.param("code", "WKRP", id="room-sensor"),
        pytest.param("id", "8675309-ei:0", id="onboard-sensor"),
        pytest.param("identifier", "8675309-ei:0", id="thermostat"),
    ],
)
async def test_sensor_replaced(
    hass: HomeAssistant,
    same_name_thermostat: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    field: str,
    prefix: str,
) -> None:
    """A replacement must not redirect an existing entity."""
    await setup_platform(hass, [Platform.SENSOR, Platform.BINARY_SENSOR])
    temperature = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{prefix}-temperature"
    )
    occupancy = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, f"{prefix}-occupancy"
    )
    assert temperature
    assert occupancy
    before = (hass.states.get(temperature).state, hass.states.get(occupancy).state)
    wall, room = same_name_thermostat["remoteSensors"]
    device = {"code": room, "id": wall, "identifier": same_name_thermostat}[field]
    original = device[field]
    device[field] = "ABCD"
    freezer.tick(300)
    await async_update_entity(hass, temperature)
    await async_update_entity(hass, occupancy)
    assert hass.states.get(temperature).state == STATE_UNAVAILABLE
    assert hass.states.get(occupancy).state == STATE_UNAVAILABLE

    device[field] = original
    freezer.tick(300)
    await async_update_entity(hass, temperature)
    await async_update_entity(hass, occupancy)
    assert (
        hass.states.get(temperature).state,
        hass.states.get(occupancy).state,
    ) == before
