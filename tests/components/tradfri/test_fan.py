"""Tradfri fan (recognised as air purifiers in the IKEA ecosystem) platform tests."""

from typing import Any

import pytest
from pytradfri.const import (
    ATTR_AIR_PURIFIER_FAN_SPEED,
    ATTR_AIR_PURIFIER_MODE,
    ATTR_REACHABLE_STATE,
    ROOT_AIR_PURIFIER,
)
from pytradfri.device import Device

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanEntityCapabilityAttribute,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant

from .common import CommandStore, setup_integration


@pytest.mark.parametrize("device", ["air_purifier"], indirect=True)
async def test_fan_available(
    hass: HomeAssistant,
    command_store: CommandStore,
    device: Device,
) -> None:
    """Test fan available property."""
    entity_id = "fan.test"
    await setup_integration(hass)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 18
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE_STEP] == pytest.approx(
        2.040816
    )
    assert state.attributes[FanEntityCapabilityAttribute.PRESET_MODES] == ["Auto"]
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] is None
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 57

    await command_store.trigger_observe_callback(
        hass, device, {ATTR_REACHABLE_STATE: 0}
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("device", ["air_purifier"], indirect=True)
@pytest.mark.parametrize(
    (
        "service",
        "service_data",
        "device_state",
        "expected_state",
        "expected_percentage",
        "expected_preset_mode",
    ),
    [
        (
            FanService.SET_PERCENTAGE,
            {FanServiceArgument.PERCENTAGE: 50},
            {
                ATTR_AIR_PURIFIER_FAN_SPEED: 25,
                ATTR_AIR_PURIFIER_MODE: 25,
            },
            STATE_ON,
            49,
            None,
        ),
        (
            FanService.SET_PERCENTAGE,
            {FanServiceArgument.PERCENTAGE: 0},
            {
                ATTR_AIR_PURIFIER_FAN_SPEED: 0,
                ATTR_AIR_PURIFIER_MODE: 0,
            },
            STATE_OFF,
            None,
            None,
        ),
        (
            FanService.TURN_ON,
            {FanServiceArgument.PERCENTAGE: 50},
            {
                ATTR_AIR_PURIFIER_FAN_SPEED: 25,
                ATTR_AIR_PURIFIER_MODE: 25,
            },
            STATE_ON,
            49,
            None,
        ),
        (
            FanService.TURN_ON,
            {FanServiceArgument.PRESET_MODE: "Auto"},
            {
                ATTR_AIR_PURIFIER_MODE: 1,
            },
            STATE_ON,
            18,
            "Auto",
        ),
        (
            FanService.TURN_ON,
            {},
            {
                ATTR_AIR_PURIFIER_MODE: 1,
            },
            STATE_ON,
            18,
            "Auto",
        ),
        (
            FanService.SET_PRESET_MODE,
            {FanServiceArgument.PRESET_MODE: "Auto"},
            {
                ATTR_AIR_PURIFIER_MODE: 1,
            },
            STATE_ON,
            18,
            "Auto",
        ),
        (
            FanService.TURN_OFF,
            {},
            {
                ATTR_AIR_PURIFIER_FAN_SPEED: 0,
                ATTR_AIR_PURIFIER_MODE: 0,
            },
            STATE_OFF,
            None,
            None,
        ),
    ],
)
async def test_services(
    hass: HomeAssistant,
    command_store: CommandStore,
    device: Device,
    service: str,
    service_data: dict[str, Any],
    device_state: dict[str, Any],
    expected_state: str,
    expected_percentage: int | None,
    expected_preset_mode: str | None,
) -> None:
    """Test fan services."""
    entity_id = "fan.test"
    await setup_integration(hass)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 18
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE_STEP] == pytest.approx(
        2.040816
    )
    assert state.attributes[FanEntityCapabilityAttribute.PRESET_MODES] == ["Auto"]
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] is None
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 57

    await hass.services.async_call(
        FAN_DOMAIN,
        service,
        {"entity_id": entity_id, **service_data},
        blocking=True,
    )
    await hass.async_block_till_done()

    await command_store.trigger_observe_callback(
        hass,
        device,
        {ROOT_AIR_PURIFIER: [device_state]},
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == expected_percentage
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] == expected_preset_mode


@pytest.mark.parametrize("device", ["air_purifier_without_values"], indirect=True)
@pytest.mark.usefixtures("device")
async def test_fan_without_values(hass: HomeAssistant) -> None:
    """Test a fan whose control reports no values."""
    await setup_integration(hass)

    state = hass.states.get("fan.test")
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] is None
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] is None
