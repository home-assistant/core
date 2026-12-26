"""Switch tests for the Goalzero integration."""

from unittest.mock import patch

from pytest_homeassistant.common import async_load_fixture, snapshot_platform
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.goalzero.const import DEFAULT_NAME, DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import async_init_integration


async def test_switches_states(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test we get sensor data."""
    with patch("homeassistant.components.goalzero.PLATFORMS", [Platform.SWITCH]):
        entry = await async_init_integration(hass, aioclient_mock)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
    entity_id = f"switch.{DEFAULT_NAME}_12v_port_status"
    aioclient_mock.post(
        "http://1.2.3.4/state",
        text=await async_load_fixture(hass, "state_change.json", DOMAIN),
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: [entity_id]},
        blocking=True,
    )
    assert hass.states.get(entity_id).state == STATE_ON
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        "http://1.2.3.4/state",
        text=await async_load_fixture(hass, "state_data.json", DOMAIN),
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: [entity_id]},
        blocking=True,
    )
    assert hass.states.get(entity_id).state == STATE_OFF
