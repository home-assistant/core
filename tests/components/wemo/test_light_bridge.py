"""Tests for the Wemo light entity via the bridge."""

from unittest.mock import create_autospec

import pytest
from pytest_homeassistant.common import async_get_device_automations
from pytest_homeassistant.typing import WebSocketGenerator
import pywemo

from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.homeassistant import (
    DOMAIN as HA_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
)
from homeassistant.components.wemo.const import DOMAIN as WEMO_DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, CommonServiceArgument
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from . import entity_test_helpers
from .conftest import async_create_wemo_entity


@pytest.fixture
def pywemo_model():
    """Pywemo Bridge models use the light platform (WemoLight class)."""
    return "Bridge"


# Note: The ordering of where the pywemo_bridge_light comes in test arguments matters.
# In test methods, the pywemo_bridge_light fixture argument must come before the
# wemo_entity fixture argument.
@pytest.fixture(name="pywemo_bridge_light")
def pywemo_bridge_light_fixture(pywemo_device):
    """Fixture for Bridge.Light WeMoDevice instances."""
    light = create_autospec(pywemo.ouimeaux_device.bridge.Light, instance=True)
    light.uniqueID = pywemo_device.serial_number
    light.name = pywemo_device.name
    light.bridge = pywemo_device
    light.state = {"onoff": 0, "available": True}
    light.capabilities = ["onoff", "levelcontrol", "colortemperature"]
    pywemo_device.Lights = {pywemo_device.serial_number: light}
    return light


async def test_async_update_locked_callback_and_update(
    hass: HomeAssistant, pywemo_bridge_light, wemo_entity, pywemo_device
) -> None:
    """Test callback and state update can't both happen at once."""
    await entity_test_helpers.test_async_update_locked_callback_and_update(
        hass,
        pywemo_device,
        wemo_entity,
    )


async def test_async_update_locked_multiple_updates(
    hass: HomeAssistant, pywemo_bridge_light, wemo_entity, pywemo_device
) -> None:
    """Test that two state updates do not proceed at the same time."""
    await entity_test_helpers.test_async_update_locked_multiple_updates(
        hass,
        pywemo_device,
        wemo_entity,
    )


async def test_async_update_locked_multiple_callbacks(
    hass: HomeAssistant, pywemo_bridge_light, wemo_entity, pywemo_device
) -> None:
    """Test that two device callback state updates do not proceed at the same time."""
    await entity_test_helpers.test_async_update_locked_multiple_callbacks(
        hass,
        pywemo_device,
        wemo_entity,
    )


async def test_available_after_update(
    hass: HomeAssistant,
    pywemo_registry,
    pywemo_device,
    pywemo_bridge_light,
    wemo_entity,
) -> None:
    """Test the availability when an On call fails and after an update."""
    pywemo_bridge_light.turn_on.side_effect = pywemo.exceptions.ActionException
    pywemo_bridge_light.state["onoff"] = 1
    await entity_test_helpers.test_avaliable_after_update(
        hass,
        pywemo_registry,
        pywemo_device,
        wemo_entity,
        LIGHT_DOMAIN,
        LightService.TURN_ON,
    )


async def test_turn_off_state(
    hass: HomeAssistant, pywemo_bridge_light, wemo_entity
) -> None:
    """Test that the device state is updated after turning off."""
    await entity_test_helpers.test_turn_off_state(
        hass, wemo_entity, LIGHT_DOMAIN, LightService.TURN_OFF
    )


async def test_light_update_entity(
    hass: HomeAssistant, pywemo_registry, pywemo_bridge_light, wemo_entity
) -> None:
    """Verify that the light performs state updates."""
    await async_setup_component(hass, HA_DOMAIN, {})

    # On state.
    pywemo_bridge_light.state["onoff"] = 1
    pywemo_bridge_light.state["temperature_mireds"] = 432
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: [wemo_entity.entity_id]},
        blocking=True,
    )
    state = hass.states.get(wemo_entity.entity_id)
    assert state.attributes.get(LightEntityStateAttribute.COLOR_TEMP_KELVIN) == 2314
    assert state.attributes.get(
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ) == [ColorMode.COLOR_TEMP]
    assert (
        state.attributes.get(LightEntityStateAttribute.COLOR_MODE)
        == ColorMode.COLOR_TEMP
    )
    assert state.state == STATE_ON

    # Off state.
    pywemo_bridge_light.state["onoff"] = 0
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: [wemo_entity.entity_id]},
        blocking=True,
    )
    assert hass.states.get(wemo_entity.entity_id).state == STATE_OFF


async def test_bridge_light_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    pywemo_device: pywemo.WeMoDevice,
) -> None:
    """A light the bridge reports can't be removed and has no WeMo triggers."""
    light = create_autospec(pywemo.ouimeaux_device.bridge.Light, instance=True)
    light.uniqueID = "light_unique_id"
    light.name = "Light"
    light.bridge = pywemo_device
    light.state = {"onoff": 0, "available": True}
    light.capabilities = ["onoff"]
    pywemo_device.Lights = {light.uniqueID: light}
    assert await async_setup_component(hass, "config", {})
    await async_create_wemo_entity(hass, pywemo_device, "")
    entry = hass.config_entries.async_entries(WEMO_DOMAIN)[0]
    light_device = device_registry.async_get_device_by_identifier(
        (WEMO_DOMAIN, light.uniqueID), entry.entry_id
    )
    assert light_device is not None
    client = await hass_ws_client(hass)

    assert not (await client.remove_device(light_device.id))["success"]
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, light_device.id
    )
    assert [trigger for trigger in triggers if trigger["domain"] == WEMO_DOMAIN] == []
