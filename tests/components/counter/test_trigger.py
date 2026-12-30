"""Test counter triggers."""

import pytest
from pytest_homeassistant.components.common import (
    BasicTriggerStateDescription,
    TargetSupport,
    arm_trigger,
    parametrize_target_entities,
    parametrize_trigger_states,
    set_or_remove_state,
    target_entities,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.counter import (
    CONF_INITIAL,
    CONF_MAXIMUM,
    CONF_MINIMUM,
    DOMAIN,
)
from homeassistant.components.counter.trigger import TRIGGERS
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant


@pytest.fixture
async def target_counters(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple counter entities associated with different targets."""
    return await target_entities(hass, DOMAIN)


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities(DOMAIN),
)
@pytest.mark.parametrize(
    ("trigger", "states"),
    [
        (
            "counter.decremented",
            [
                {"included_state": {"state": None, "attributes": {}}, "count": 0},
                {"included_state": {"state": "1", "attributes": {}}, "count": 0},
                {
                    "included_state": {"state": STATE_UNAVAILABLE, "attributes": {}},
                    "count": 0,
                },
                {"included_state": {"state": "1", "attributes": {}}, "count": 0},
                {
                    "included_state": {"state": STATE_UNKNOWN, "attributes": {}},
                    "count": 0,
                },
                {"included_state": {"state": "1", "attributes": {}}, "count": 0},
                {"included_state": {"state": "2", "attributes": {}}, "count": 0},
                {"included_state": {"state": "1", "attributes": {}}, "count": 1},
            ],
        ),
        (
            "counter.incremented",
            [
                {"included_state": {"state": None, "attributes": {}}, "count": 0},
                {"included_state": {"state": "2", "attributes": {}}, "count": 0},
                {
                    "included_state": {"state": STATE_UNAVAILABLE, "attributes": {}},
                    "count": 0,
                },
                {"included_state": {"state": "2", "attributes": {}}, "count": 0},
                {
                    "included_state": {"state": STATE_UNKNOWN, "attributes": {}},
                    "count": 0,
                },
                {"included_state": {"state": "2", "attributes": {}}, "count": 0},
                {"included_state": {"state": "1", "attributes": {}}, "count": 0},
                {"included_state": {"state": "2", "attributes": {}}, "count": 1},
            ],
        ),
    ],
)
async def test_counter_state_trigger(
    hass: HomeAssistant,
    target_counters: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    states: list[BasicTriggerStateDescription],
) -> None:
    """Test that the counter decrement and increment triggers fire correctly."""
    calls: list[str] = []
    other_entity_ids = set(target_counters["included_entities"]) - {entity_id}

    # Set all counters, including the tested one, to the initial state
    for eid in target_counters["included_entities"]:
        set_or_remove_state(hass, eid, states[0]["included_state"])
    await hass.async_block_till_done()

    await arm_trigger(hass, trigger, None, trigger_target_config, calls)

    for state in states[1:]:
        included_state = state["included_state"]
        set_or_remove_state(hass, entity_id, included_state)
        await hass.async_block_till_done()
        assert len(calls) == state["count"]
        for call in calls:
            assert call == entity_id
        calls.clear()

        # Check if changing other counters also triggers
        for other_entity_id in other_entity_ids:
            set_or_remove_state(hass, other_entity_id, included_state)
        await hass.async_block_till_done()
        assert len(calls) == (entities_in_target - 1) * state["count"]
        calls.clear()


class TestCounterTriggers(EntityTriggerTests):
    """Test the counter triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "decremented": TargetSupport.STANDARD,
        "incremented": TargetSupport.STANDARD,
        "maximum_reached": TargetSupport.STANDARD,
        "minimum_reached": TargetSupport.STANDARD,
        "reset": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("counter.incremented", {}, False, False),
        ("counter.decremented", {}, False, False),
        ("counter.maximum_reached", {}, True, True),
        ("counter.minimum_reached", {}, True, True),
        ("counter.reset", {}, True, True),
    ]
    TRIGGER_STATES = {
        DOMAIN: [
            *parametrize_trigger_states(
                trigger="counter.maximum_reached",
                target_states=[("2", {CONF_MAXIMUM: 2})],
                other_states=[("1", {CONF_MAXIMUM: 2})],
            ),
            *parametrize_trigger_states(
                trigger="counter.minimum_reached",
                target_states=[("1", {CONF_MINIMUM: 1})],
                other_states=[("2", {CONF_MINIMUM: 1})],
            ),
            *parametrize_trigger_states(
                trigger="counter.reset",
                target_states=[("2", {CONF_INITIAL: 2})],
                other_states=[("3", {CONF_INITIAL: 2})],
            ),
        ],
    }
