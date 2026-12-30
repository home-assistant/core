"""Tests for Sonos binary sensors."""

from collections.abc import Callable, Coroutine
from typing import Any

import pytest
from soco.exceptions import NotSupportedException

from homeassistant.components.sonos.binary_sensor import ATTR_BATTERY_POWER_SOURCE
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_registry import EntityRegistry

from .conftest import MockSoCo, SonosMockEvent


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_microphone(
    hass: HomeAssistant, soco: MockSoCo, device_properties_event: SonosMockEvent
) -> None:
    """Update microphone state from a device properties event."""
    entity_id = "binary_sensor.zone_a_microphone"
    assert hass.states.get(entity_id).state == STATE_OFF
    soco.deviceProperties.subscribe.return_value.callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_ON


async def test_microphone_discovered_late(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    device_properties_event: SonosMockEvent,
) -> None:
    """Create the sensor when microphone support first appears in an event."""
    soco.mic_enabled = None
    await async_setup_sonos()
    entity_id = "binary_sensor.zone_a_microphone"
    assert hass.states.get(entity_id) is None
    soco.deviceProperties.subscribe.return_value.callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_ON


async def test_no_battery(
    soco: MockSoCo,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    entity_registry: EntityRegistry,
) -> None:
    """A speaker without a battery has no charging sensor."""
    soco.get_battery_info.side_effect = NotSupportedException
    await async_setup_sonos()
    assert "media_player.zone_a_zone_a" in entity_registry.entities
    assert (
        entity_registry.async_get_entity_id(
            "binary_sensor", "sonos", f"{soco.uid}-power"
        )
        is None
    )


async def test_s1_charging(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    device_properties_event: SonosMockEvent,
) -> None:
    """An S1 speaker reports its battery only through events."""
    soco.get_battery_info.return_value = {}
    await async_setup_sonos()
    entity_id = "binary_sensor.zone_a_zone_a_charging"
    assert hass.states.get(entity_id) is None
    soco.deviceProperties.subscribe.return_value.callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF
    assert state.attributes[ATTR_BATTERY_POWER_SOURCE] == "BATTERY"


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_charging(
    hass: HomeAssistant, soco: MockSoCo, device_properties_event: SonosMockEvent
) -> None:
    """Poll for the new power source only when charging resumes."""
    entity_id = "binary_sensor.zone_a_charging"
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_BATTERY_POWER_SOURCE] == "SONOS_CHARGING_RING"
    soco.get_battery_info.reset_mock()
    service = soco.deviceProperties
    callback = service.subscribe.return_value.callback
    callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_OFF
    callback(
        SonosMockEvent(
            soco,
            service,
            {"more_info": "BattChg:NOT_CHARGING,RawBattPct:58,BattPct:60,BattTmp:25"},
        )
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.zone_a_battery").state == "60"
    soco.get_battery_info.assert_not_called()
    soco.get_battery_info.return_value = {"Level": 60, "PowerSource": "USB_POWER"}
    callback(
        SonosMockEvent(
            soco,
            service,
            {"more_info": "BattChg:CHARGING,RawBattPct:58,BattPct:60,BattTmp:25"},
        )
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    soco.get_battery_info.assert_called_once_with()
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_BATTERY_POWER_SOURCE] == "USB_POWER"


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_power_source_lookup_failure(
    hass: HomeAssistant, soco: MockSoCo, device_properties_event: SonosMockEvent
) -> None:
    """Retain the last known power source if the charging source lookup fails."""
    service = soco.deviceProperties
    callback = service.subscribe.return_value.callback
    callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    soco.get_battery_info.reset_mock()
    soco.get_battery_info.side_effect = OSError("Offline")
    callback(
        SonosMockEvent(
            soco,
            service,
            {"more_info": "BattChg:CHARGING,RawBattPct:100,BattPct:100,BattTmp:25"},
        )
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    soco.get_battery_info.assert_called_once_with()
    state = hass.states.get("binary_sensor.zone_a_charging")
    assert state.state == STATE_OFF
    assert state.attributes[ATTR_BATTERY_POWER_SOURCE] == "BATTERY"
