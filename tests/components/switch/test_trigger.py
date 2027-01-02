"""Test switch triggers."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    arm_trigger,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.switch import DOMAIN
from homeassistant.components.switch.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant

_SWITCH_TRIGGER_STATES = [
    *parametrize_trigger_states(
        trigger="switch.turned_off",
        target_states=[STATE_OFF],
        other_states=[STATE_ON],
    ),
    *parametrize_trigger_states(
        trigger="switch.turned_on",
        target_states=[STATE_ON],
        other_states=[STATE_OFF],
    ),
]


class TestSwitchTriggers(EntityTriggerTests):
    """Test the switch triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "turned_on": TargetSupport.STANDARD,
        "turned_off": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("switch.turned_off", {}, True, True),
        ("switch.turned_on", {}, True, True),
    ]
    TRIGGER_STATES = {
        DOMAIN: _SWITCH_TRIGGER_STATES,
        "input_boolean": _SWITCH_TRIGGER_STATES,
    }


# --- Cross-domain test ---


async def test_switch_trigger_fires_for_both_domains(
    hass: HomeAssistant,
) -> None:
    """Test that the switch trigger fires for both switch and input_boolean entities."""
    calls: list[str] = []
    entity_id_switch = "switch.test_switch"
    entity_id_input_boolean = "input_boolean.test_input_boolean"

    hass.states.async_set(entity_id_switch, STATE_OFF)
    hass.states.async_set(entity_id_input_boolean, STATE_OFF)
    await hass.async_block_till_done()

    await arm_trigger(
        hass,
        "switch.turned_on",
        {},
        {TargetKey.ENTITY_ID: [entity_id_switch, entity_id_input_boolean]},
        calls,
    )

    # switch entity changes - should trigger
    hass.states.async_set(entity_id_switch, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0] == entity_id_switch
    calls.clear()

    # input_boolean entity changes - should also trigger
    hass.states.async_set(entity_id_input_boolean, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0] == entity_id_input_boolean
    calls.clear()
