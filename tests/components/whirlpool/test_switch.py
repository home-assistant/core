"""Test the Whirlpool switch platform."""

from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import init_integration, snapshot_whirlpool_entities


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await init_integration(hass)
    snapshot_whirlpool_entities(hass, entity_registry, snapshot, Platform.SWITCH)


async def test_microwave_control_lock_switch(
    hass: HomeAssistant, mock_microwave_api
) -> None:
    """Test turning the microwave control lock on and off."""
    await init_integration(hass)

    state = hass.states.get("switch.microwave_control_lock")
    assert state is not None
    assert state.state == STATE_OFF

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: "switch.microwave_control_lock"},
        blocking=True,
    )
    mock_microwave_api.set_control_locked.assert_called_once_with(True)

    mock_microwave_api.set_control_locked.reset_mock()
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.microwave_control_lock"},
        blocking=True,
    )
    mock_microwave_api.set_control_locked.assert_called_once_with(False)
