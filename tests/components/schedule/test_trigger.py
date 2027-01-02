"""Test schedule triggers."""

from collections.abc import Callable, Coroutine
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.components.common import (
    TargetSupport,
    arm_trigger,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.schedule.const import (
    CONF_FROM,
    CONF_SUNDAY,
    CONF_TO,
    DOMAIN,
    ScheduleEntityStateAttribute,
)
from homeassistant.components.schedule.trigger import TRIGGERS
from homeassistant.const import CONF_ICON, CONF_NAME, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant


class TestScheduleTriggers(EntityTriggerTests):
    """Test the schedule triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "block_started": TargetSupport.STANDARD,
        "block_ended": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("schedule.block_ended", {}, True, True),
        ("schedule.block_started", {}, True, True),
    ]
    TRIGGER_STATES = {
        DOMAIN: [
            *parametrize_trigger_states(
                trigger="schedule.block_ended",
                target_states=[
                    (
                        STATE_OFF,
                        {
                            ScheduleEntityStateAttribute.NEXT_EVENT: "2022-08-30T13:20:00-07:00"
                        },
                    )
                ],
                other_states=[
                    (
                        STATE_ON,
                        {
                            ScheduleEntityStateAttribute.NEXT_EVENT: "2022-08-30T13:30:00-07:00"
                        },
                    )
                ],
            ),
            *parametrize_trigger_states(
                trigger="schedule.block_started",
                target_states=[
                    (
                        STATE_ON,
                        {
                            ScheduleEntityStateAttribute.NEXT_EVENT: "2022-08-30T13:20:00-07:00"
                        },
                    )
                ],
                other_states=[
                    (
                        STATE_OFF,
                        {
                            ScheduleEntityStateAttribute.NEXT_EVENT: "2022-08-30T13:30:00-07:00"
                        },
                    )
                ],
            ),
        ],
    }


async def test_schedule_state_trigger_back_to_back(
    hass: HomeAssistant,
    schedule_setup: Callable[..., Coroutine[Any, Any, bool]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test trigger fires when transitioning between back-to-back blocks."""
    calls: list[str] = []
    freezer.move_to("2022-08-30 13:20:00-07:00")
    entity_id = "schedule.from_yaml"

    assert await schedule_setup(
        config={
            DOMAIN: {
                "from_yaml": {
                    CONF_NAME: "from yaml",
                    CONF_ICON: "mdi:party-popper",
                    CONF_SUNDAY: [
                        {CONF_FROM: "22:00:00", CONF_TO: "22:30:00"},
                        {CONF_FROM: "22:30:00", CONF_TO: "23:00:00"},
                    ],
                }
            }
        },
        items=[],
    )

    await arm_trigger(
        hass,
        "schedule.block_started",
        {},
        {"entity_id": [entity_id]},
        calls,
    )

    # initial state
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[ScheduleEntityStateAttribute.NEXT_EVENT].isoformat()
        == "2022-09-04T22:00:00-07:00"
    )

    # move time into first block
    freezer.move_to(state.attributes[ScheduleEntityStateAttribute.NEXT_EVENT])
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert (
        state.attributes[ScheduleEntityStateAttribute.NEXT_EVENT].isoformat()
        == "2022-09-04T22:30:00-07:00"
    )

    assert len(calls) == 1
    assert calls[0] == entity_id
    calls.clear()

    # move time into second block (back-to-back)
    freezer.move_to(state.attributes[ScheduleEntityStateAttribute.NEXT_EVENT])
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert (
        state.attributes[ScheduleEntityStateAttribute.NEXT_EVENT].isoformat()
        == "2022-09-04T23:00:00-07:00"
    )

    assert len(calls) == 1
    assert calls[0] == entity_id
    calls.clear()

    # move time to after second block to ensure it turns off
    freezer.move_to(state.attributes[ScheduleEntityStateAttribute.NEXT_EVENT])
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[ScheduleEntityStateAttribute.NEXT_EVENT].isoformat()
        == "2022-09-11T22:00:00-07:00"
    )

    assert len(calls) == 0
