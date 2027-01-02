"""The tests for the timer component."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
import logging
from types import ModuleType
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockUser,
    async_capture_events,
    async_fire_time_changed,
    import_and_test_deprecated_constant_enum,
    mock_restore_cache,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import timer
from homeassistant.components.timer import (
    CONF_DURATION,
    CONF_ICON,
    CONF_NAME,
    CONF_RESTORE,
    DEFAULT_DURATION,
    DOMAIN,
    Timer,
    TimerEntityStateAttribute,
)
from homeassistant.components.timer.const import (
    EVENT_TIMER_CANCELLED,
    EVENT_TIMER_CHANGED,
    EVENT_TIMER_FINISHED,
    EVENT_TIMER_PAUSED,
    EVENT_TIMER_RESTARTED,
    EVENT_TIMER_STARTED,
    STATUS_ACTIVE,
    STATUS_IDLE,
    STATUS_PAUSED,
    TimerService,
    TimerServiceArgument,
)
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_ID,
    EVENT_STATE_CHANGED,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import Context, CoreState, Event, HomeAssistant, State, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.restore_state import StoredState, async_get
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

_LOGGER = logging.getLogger(__name__)


@pytest.fixture
def storage_setup(hass: HomeAssistant, hass_storage: dict[str, Any]):
    """Storage setup."""

    async def _storage(items=None, config=None):
        if items is None:
            hass_storage[DOMAIN] = {
                "key": DOMAIN,
                "version": 1,
                "data": {
                    "items": [
                        {
                            CONF_ID: "from_storage",
                            CONF_NAME: "timer from storage",
                            CONF_DURATION: "0:00:00",
                            CONF_RESTORE: False,
                        }
                    ]
                },
            }
        else:
            hass_storage[DOMAIN] = {
                "key": DOMAIN,
                "version": 1,
                "data": {"items": items},
            }
        if config is None:
            config = {DOMAIN: {}}
        return await async_setup_component(hass, DOMAIN, config)

    return _storage


@pytest.mark.parametrize("invalid_config", [None, 1, {"name with space": None}])
async def test_config(hass: HomeAssistant, invalid_config) -> None:
    """Test config."""

    assert not await async_setup_component(hass, DOMAIN, {DOMAIN: invalid_config})


async def test_config_options(hass: HomeAssistant) -> None:
    """Test configuration options."""
    count_start = len(hass.states.async_entity_ids())

    _LOGGER.debug("ENTITIES @ start: %s", hass.states.async_entity_ids())

    config = {
        DOMAIN: {
            "test_1": {},
            "test_2": {
                CONF_NAME: "Hello World",
                CONF_ICON: "mdi:work",
                CONF_DURATION: 10,
            },
            "test_3": None,
        }
    }

    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    assert count_start + 3 == len(hass.states.async_entity_ids())
    await hass.async_block_till_done()

    state_1 = hass.states.get("timer.test_1")
    state_2 = hass.states.get("timer.test_2")
    state_3 = hass.states.get("timer.test_3")

    assert state_1 is not None
    assert state_2 is not None
    assert state_3 is not None

    assert state_1.state == STATUS_IDLE
    assert state_1.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:00",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    assert state_2.state == STATUS_IDLE
    assert state_2.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        EntityStateAttribute.FRIENDLY_NAME: "Hello World",
        EntityStateAttribute.ICON: "mdi:work",
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    assert state_3.state == STATUS_IDLE
    assert state_3.attributes == {
        TimerEntityStateAttribute.DURATION: str(cv.time_period(DEFAULT_DURATION)),
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }


@pytest.mark.freeze_time("2023-06-05 17:47:50")
async def test_methods_and_events(hass: HomeAssistant) -> None:
    """Test methods and events."""
    hass.set_state(CoreState.starting)

    await async_setup_component(hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 10}}})

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    results: list[tuple[Event, State | None]] = []

    @callback
    def fake_event_listener(event: Event):
        """Fake event listener for trigger."""
        results.append((event, hass.states.get("timer.test1")))

    hass.bus.async_listen(EVENT_TIMER_STARTED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_RESTARTED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_PAUSED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_FINISHED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_CANCELLED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_CHANGED, fake_event_listener)

    finish_10 = (utcnow() + timedelta(seconds=10)).isoformat()
    finish_5 = (utcnow() + timedelta(seconds=5)).isoformat()

    steps = [
        {
            "call": TimerService.START,
            "call_data": {},
            "expected_state": STATUS_ACTIVE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.FINISHES_AT: finish_10,
                TimerEntityStateAttribute.LAST_TRANSITION: "started",
                TimerEntityStateAttribute.REMAINING: "0:00:10",
            },
            "expected_event": EVENT_TIMER_STARTED,
        },
        {
            "call": TimerService.PAUSE,
            "call_data": {},
            "expected_state": STATUS_PAUSED,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.LAST_TRANSITION: "paused",
                TimerEntityStateAttribute.REMAINING: "0:00:10",
            },
            "expected_event": EVENT_TIMER_PAUSED,
        },
        {
            "call": TimerService.START,
            "call_data": {},
            "expected_state": STATUS_ACTIVE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.FINISHES_AT: finish_10,
                TimerEntityStateAttribute.LAST_TRANSITION: "restarted",
                TimerEntityStateAttribute.REMAINING: "0:00:10",
            },
            "expected_event": EVENT_TIMER_RESTARTED,
        },
        {
            "call": TimerService.CANCEL,
            "call_data": {},
            "expected_state": STATUS_IDLE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.LAST_TRANSITION: "cancelled"
            },
            "expected_event": EVENT_TIMER_CANCELLED,
        },
        {
            "call": TimerService.CANCEL,
            "call_data": {},
            "expected_state": STATUS_IDLE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.LAST_TRANSITION: "cancelled"
            },
            "expected_event": None,
        },
        {
            "call": TimerService.START,
            "call_data": {},
            "expected_state": STATUS_ACTIVE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.FINISHES_AT: finish_10,
                TimerEntityStateAttribute.LAST_TRANSITION: "started",
                TimerEntityStateAttribute.REMAINING: "0:00:10",
            },
            "expected_event": EVENT_TIMER_STARTED,
        },
        {
            "call": TimerService.FINISH,
            "call_data": {},
            "expected_state": STATUS_IDLE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.LAST_TRANSITION: "finished"
            },
            "expected_event": EVENT_TIMER_FINISHED,
        },
        {
            "call": TimerService.FINISH,
            "call_data": {},
            "expected_state": STATUS_IDLE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.LAST_TRANSITION: "finished"
            },
            "expected_event": None,
        },
        {
            "call": TimerService.START,
            "call_data": {},
            "expected_state": STATUS_ACTIVE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.FINISHES_AT: finish_10,
                TimerEntityStateAttribute.LAST_TRANSITION: "started",
                TimerEntityStateAttribute.REMAINING: "0:00:10",
            },
            "expected_event": EVENT_TIMER_STARTED,
        },
        {
            "call": TimerService.PAUSE,
            "call_data": {},
            "expected_state": STATUS_PAUSED,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.LAST_TRANSITION: "paused",
                TimerEntityStateAttribute.REMAINING: "0:00:10",
            },
            "expected_event": EVENT_TIMER_PAUSED,
        },
        {
            "call": TimerService.CANCEL,
            "call_data": {},
            "expected_state": STATUS_IDLE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.LAST_TRANSITION: "cancelled"
            },
            "expected_event": EVENT_TIMER_CANCELLED,
        },
        {
            "call": TimerService.START,
            "call_data": {},
            "expected_state": STATUS_ACTIVE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.FINISHES_AT: finish_10,
                TimerEntityStateAttribute.LAST_TRANSITION: "started",
                TimerEntityStateAttribute.REMAINING: "0:00:10",
            },
            "expected_event": EVENT_TIMER_STARTED,
        },
        {
            "call": TimerService.CHANGE,
            "call_data": {TimerServiceArgument.DURATION: -5},
            "expected_state": STATUS_ACTIVE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.FINISHES_AT: finish_5,
                TimerEntityStateAttribute.LAST_TRANSITION: "started",  # Change does not set last_transition
                TimerEntityStateAttribute.REMAINING: "0:00:05",
            },
            "expected_event": EVENT_TIMER_CHANGED,
        },
        {
            "call": TimerService.START,
            "call_data": {},
            "expected_state": STATUS_ACTIVE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.FINISHES_AT: finish_5,
                TimerEntityStateAttribute.LAST_TRANSITION: "restarted",
                TimerEntityStateAttribute.REMAINING: "0:00:05",
            },
            "expected_event": EVENT_TIMER_RESTARTED,
        },
        {
            "call": TimerService.PAUSE,
            "call_data": {},
            "expected_state": STATUS_PAUSED,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.LAST_TRANSITION: "paused",
                TimerEntityStateAttribute.REMAINING: "0:00:05",
            },
            "expected_event": EVENT_TIMER_PAUSED,
        },
        {
            "call": TimerService.FINISH,
            "call_data": {},
            "expected_state": STATUS_IDLE,
            "expected_extra_attributes": {
                TimerEntityStateAttribute.LAST_TRANSITION: "finished"
            },
            "expected_event": EVENT_TIMER_FINISHED,
        },
    ]

    expected_events = 0
    for step in steps:
        if step["call"] is not None:
            await hass.services.async_call(
                DOMAIN,
                step["call"],
                {CONF_ENTITY_ID: "timer.test1", **step["call_data"]},
                blocking=True,
            )
            await hass.async_block_till_done()

        state = hass.states.get("timer.test1")
        assert state
        if step["expected_state"] is not None:
            assert state.state == step["expected_state"]
            assert (
                state.attributes
                == {
                    TimerEntityStateAttribute.DURATION: "0:00:10",
                    TimerEntityStateAttribute.EDITABLE: False,
                }
                | step["expected_extra_attributes"]
            )

        if step["expected_event"] is not None:
            expected_events += 1
            last_result = results[-1]
            event, state = last_result
            assert event.event_type == step["expected_event"]
            assert state.state == step["expected_state"]
            assert (
                state.attributes
                == {
                    TimerEntityStateAttribute.DURATION: "0:00:10",
                    TimerEntityStateAttribute.EDITABLE: False,
                }
                | step["expected_extra_attributes"]
            )
            assert len(results) == expected_events


@pytest.mark.freeze_time("2023-06-05 17:47:50")
async def test_start_service(hass: HomeAssistant) -> None:
    """Test the start/stop service."""
    await async_setup_component(hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 10}}})

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=10)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "started",
        TimerEntityStateAttribute.REMAINING: "0:00:10",
    }

    await hass.services.async_call(
        DOMAIN, TimerService.CANCEL, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.LAST_TRANSITION: "cancelled",
    }

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            TimerService.CHANGE,
            {TargetKey.ENTITY_ID: "timer.test1", TimerServiceArgument.DURATION: 10},
            blocking=True,
        )

    await hass.services.async_call(
        DOMAIN,
        TimerService.START,
        {TargetKey.ENTITY_ID: "timer.test1", TimerServiceArgument.DURATION: 15},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.DURATION: "0:00:15",
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=15)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "started",
        TimerEntityStateAttribute.REMAINING: "0:00:15",
    }

    with pytest.raises(
        ServiceValidationError,
        match="Cannot change timer timer.test1 to a negative remaining time",
    ):
        await hass.services.async_call(
            DOMAIN,
            TimerService.CHANGE,
            {TargetKey.ENTITY_ID: "timer.test1", TimerServiceArgument.DURATION: -20},
            blocking=True,
        )

    await hass.services.async_call(
        DOMAIN,
        TimerService.CHANGE,
        {TargetKey.ENTITY_ID: "timer.test1", TimerServiceArgument.DURATION: -3},
        blocking=True,
    )
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert (
        state.attributes
        == {
            TimerEntityStateAttribute.EDITABLE: False,
            TimerEntityStateAttribute.DURATION: "0:00:15",
            TimerEntityStateAttribute.FINISHES_AT: (
                utcnow() + timedelta(seconds=12)
            ).isoformat(),
            TimerEntityStateAttribute.LAST_TRANSITION: "started",  # Change does not set last_transition
            TimerEntityStateAttribute.REMAINING: "0:00:12",
        }
    )

    await hass.services.async_call(
        DOMAIN,
        TimerService.CHANGE,
        {TargetKey.ENTITY_ID: "timer.test1", TimerServiceArgument.DURATION: 2},
        blocking=True,
    )
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert (
        state.attributes
        == {
            TimerEntityStateAttribute.EDITABLE: False,
            TimerEntityStateAttribute.DURATION: "0:00:15",
            TimerEntityStateAttribute.FINISHES_AT: (
                utcnow() + timedelta(seconds=14)
            ).isoformat(),
            TimerEntityStateAttribute.LAST_TRANSITION: "started",  # Change does not set last_transition
            TimerEntityStateAttribute.REMAINING: "0:00:14",
        }
    )

    await hass.services.async_call(
        DOMAIN,
        TimerService.CHANGE,
        {TargetKey.ENTITY_ID: "timer.test1", TimerServiceArgument.DURATION: 20},
        blocking=True,
    )
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    # Extending beyond the duration grows the duration to the new remaining time
    assert (
        state.attributes
        == {
            TimerEntityStateAttribute.EDITABLE: False,
            TimerEntityStateAttribute.DURATION: "0:00:34",
            TimerEntityStateAttribute.FINISHES_AT: (
                utcnow() + timedelta(seconds=34)
            ).isoformat(),
            TimerEntityStateAttribute.LAST_TRANSITION: "started",  # Change does not set last_transition
            TimerEntityStateAttribute.REMAINING: "0:00:34",
        }
    )

    await hass.services.async_call(
        DOMAIN, TimerService.CANCEL, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.LAST_TRANSITION: "cancelled",
    }

    with pytest.raises(
        ServiceValidationError,
        match="Timer timer.test1 is not running. Only active timers can be changed",
    ):
        await hass.services.async_call(
            DOMAIN,
            TimerService.CHANGE,
            {TargetKey.ENTITY_ID: "timer.test1", TimerServiceArgument.DURATION: 2},
            blocking=True,
        )

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert (
        state.attributes
        == {
            TimerEntityStateAttribute.EDITABLE: False,
            TimerEntityStateAttribute.DURATION: "0:00:10",
            TimerEntityStateAttribute.LAST_TRANSITION: "cancelled",  # Change does not set last_transition
        }
    )


@pytest.mark.freeze_time("2023-06-05 17:47:50")
async def test_wait_till_timer_expires(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test for a timer to end."""
    hass.set_state(CoreState.starting)

    await async_setup_component(hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 20}}})

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:20",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    results = []

    @callback
    def fake_event_listener(event):
        """Fake event listener for trigger."""
        results.append(event)

    hass.bus.async_listen(EVENT_TIMER_STARTED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_PAUSED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_FINISHED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_CANCELLED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_CHANGED, fake_event_listener)

    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:20",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=20)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "started",
        TimerEntityStateAttribute.REMAINING: "0:00:20",
    }

    assert results[-1].event_type == EVENT_TIMER_STARTED
    assert len(results) == 1

    await hass.services.async_call(
        DOMAIN,
        TimerService.CHANGE,
        {TargetKey.ENTITY_ID: "timer.test1", TimerServiceArgument.DURATION: -5},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:20",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=15)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "started",
        TimerEntityStateAttribute.REMAINING: "0:00:15",
    }

    assert results[-1].event_type == EVENT_TIMER_CHANGED
    assert len(results) == 2

    freezer.tick(10)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:20",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=5)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "started",
        TimerEntityStateAttribute.REMAINING: "0:00:15",
    }

    freezer.tick(20)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:20",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: "finished",
    }

    assert results[-1].event_type == EVENT_TIMER_FINISHED
    assert len(results) == 3


async def test_no_initial_state_and_no_restore_state(hass: HomeAssistant) -> None:
    """Ensure that entity is create without initial and restore feature."""
    hass.set_state(CoreState.starting)

    await async_setup_component(hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 10}}})

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }


async def test_config_reload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
    hass_read_only_user: MockUser,
) -> None:
    """Test reload service."""
    count_start = len(hass.states.async_entity_ids())

    _LOGGER.debug("ENTITIES @ start: %s", hass.states.async_entity_ids())

    config = {
        DOMAIN: {
            "test_1": {},
            "test_2": {
                CONF_NAME: "Hello World",
                CONF_ICON: "mdi:work",
                CONF_DURATION: 10,
            },
        }
    }

    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    assert count_start + 2 == len(hass.states.async_entity_ids())
    await hass.async_block_till_done()

    state_1 = hass.states.get("timer.test_1")
    state_2 = hass.states.get("timer.test_2")
    state_3 = hass.states.get("timer.test_3")

    assert state_1 is not None
    assert state_2 is not None
    assert state_3 is None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_1") is not None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_2") is not None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_3") is None

    assert state_1.state == STATUS_IDLE
    assert state_1.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:00",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    assert state_2.state == STATUS_IDLE
    assert state_2.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        EntityStateAttribute.FRIENDLY_NAME: "Hello World",
        EntityStateAttribute.ICON: "mdi:work",
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            DOMAIN: {
                "test_2": {
                    CONF_NAME: "Hello World reloaded",
                    CONF_ICON: "mdi:work-reloaded",
                    CONF_DURATION: 20,
                },
                "test_3": {},
            }
        },
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                DOMAIN,
                TimerService.RELOAD,
                blocking=True,
                context=Context(user_id=hass_read_only_user.id),
            )
        await hass.services.async_call(
            DOMAIN,
            TimerService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
        await hass.async_block_till_done()

    assert count_start + 2 == len(hass.states.async_entity_ids())

    state_1 = hass.states.get("timer.test_1")
    state_2 = hass.states.get("timer.test_2")
    state_3 = hass.states.get("timer.test_3")

    assert state_1 is None
    assert state_2 is not None
    assert state_3 is not None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_1") is None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_2") is not None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_3") is not None

    assert state_2.state == STATUS_IDLE
    assert state_2.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:20",
        TimerEntityStateAttribute.EDITABLE: False,
        EntityStateAttribute.FRIENDLY_NAME: "Hello World reloaded",
        EntityStateAttribute.ICON: "mdi:work-reloaded",
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    assert state_3.state == STATUS_IDLE
    assert state_3.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:00",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }


@pytest.mark.freeze_time("2023-06-05 17:47:50")
async def test_timer_restarted_event(hass: HomeAssistant) -> None:
    """Ensure restarted event is called after starting a paused or running timer."""
    hass.set_state(CoreState.starting)

    await async_setup_component(hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 10}}})

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    results = []

    @callback
    def fake_event_listener(event):
        """Fake event listener for trigger."""
        results.append(event)

    hass.bus.async_listen(EVENT_TIMER_STARTED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_RESTARTED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_PAUSED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_FINISHED, fake_event_listener)
    hass.bus.async_listen(EVENT_TIMER_CANCELLED, fake_event_listener)

    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=10)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "started",
        TimerEntityStateAttribute.REMAINING: "0:00:10",
    }

    assert results[-1].event_type == EVENT_TIMER_STARTED
    assert len(results) == 1

    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=10)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "restarted",
        TimerEntityStateAttribute.REMAINING: "0:00:10",
    }

    assert results[-1].event_type == EVENT_TIMER_RESTARTED
    assert len(results) == 2

    await hass.services.async_call(
        DOMAIN, TimerService.PAUSE, {TargetKey.ENTITY_ID: "timer.test1"}
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_PAUSED
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: "paused",
        TimerEntityStateAttribute.REMAINING: "0:00:10",
    }

    assert results[-1].event_type == EVENT_TIMER_PAUSED
    assert len(results) == 3

    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=10)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "restarted",
        TimerEntityStateAttribute.REMAINING: "0:00:10",
    }

    assert results[-1].event_type == EVENT_TIMER_RESTARTED
    assert len(results) == 4


@pytest.mark.freeze_time("2023-06-05 17:47:50")
async def test_state_changed_when_timer_restarted(hass: HomeAssistant) -> None:
    """Ensure timer's state changes when it restarted."""
    hass.set_state(CoreState.starting)

    await async_setup_component(hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 10}}})

    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    results = []

    @callback
    def fake_event_listener(event):
        """Fake event listener for trigger."""
        results.append(event)

    hass.bus.async_listen(EVENT_STATE_CHANGED, fake_event_listener)

    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=10)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "started",
        TimerEntityStateAttribute.REMAINING: "0:00:10",
    }

    assert results[-1].event_type == EVENT_STATE_CHANGED
    assert len(results) == 1

    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}
    )
    await hass.async_block_till_done()
    state = hass.states.get("timer.test1")
    assert state
    assert state.state == STATUS_ACTIVE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:10",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.FINISHES_AT: (
            utcnow() + timedelta(seconds=10)
        ).isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "restarted",
        TimerEntityStateAttribute.REMAINING: "0:00:10",
    }

    assert results[-1].event_type == EVENT_STATE_CHANGED
    assert len(results) == 2


@pytest.mark.freeze_time("2023-06-05 17:47:50")
async def test_last_transition_after_restarted_timer_expires(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test last_transition changes from restarted to finished on expiry."""
    hass.set_state(CoreState.starting)

    await async_setup_component(hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 10}}})

    # Start the timer
    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()

    # Restart the timer
    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state.state == STATUS_ACTIVE
    assert state.attributes[TimerEntityStateAttribute.LAST_TRANSITION] == "restarted"

    # Let the timer expire
    freezer.tick(15)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state.state == STATUS_IDLE
    assert state.attributes[TimerEntityStateAttribute.LAST_TRANSITION] == "finished"


@pytest.mark.freeze_time("2023-06-05 17:47:50")
async def test_last_transition_persists_across_config_update(
    hass: HomeAssistant,
) -> None:
    """Test that last_transition is preserved when the timer config is updated."""
    hass.set_state(CoreState.starting)

    await async_setup_component(hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 10}}})

    # Start and cancel to set last_transition to "cancelled"
    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.services.async_call(
        DOMAIN, TimerService.CANCEL, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state.state == STATUS_IDLE
    assert state.attributes[TimerEntityStateAttribute.LAST_TRANSITION] == "cancelled"

    # Reload with a new duration — last_transition should persist
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={DOMAIN: {"test1": {CONF_DURATION: 20}}},
    ):
        await hass.services.async_call(DOMAIN, TimerService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state.state == STATUS_IDLE
    assert state.attributes[TimerEntityStateAttribute.DURATION] == "0:00:20"
    assert state.attributes[TimerEntityStateAttribute.LAST_TRANSITION] == "cancelled"


async def test_load_from_storage(hass: HomeAssistant, storage_setup) -> None:
    """Test set up from storage."""
    assert await storage_setup()
    state = hass.states.get(f"{DOMAIN}.timer_from_storage")
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:00",
        TimerEntityStateAttribute.EDITABLE: True,
        EntityStateAttribute.FRIENDLY_NAME: "timer from storage",
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }


async def test_editable_state_attribute(hass: HomeAssistant, storage_setup) -> None:
    """Test editable attribute."""
    assert await storage_setup(config={DOMAIN: {"from_yaml": None}})

    state = hass.states.get(f"{DOMAIN}.{DOMAIN}_from_storage")
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:00",
        TimerEntityStateAttribute.EDITABLE: True,
        EntityStateAttribute.FRIENDLY_NAME: "timer from storage",
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }

    state = hass.states.get(f"{DOMAIN}.from_yaml")
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:00",
        TimerEntityStateAttribute.EDITABLE: False,
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }


async def test_ws_list(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, storage_setup
) -> None:
    """Test listing via WS."""
    assert await storage_setup(config={DOMAIN: {"from_yaml": None}})

    client = await hass_ws_client(hass)

    await client.send_json({"id": 6, "type": f"{DOMAIN}/list"})
    resp = await client.receive_json()
    assert resp["success"]

    storage_ent = "from_storage"
    yaml_ent = "from_yaml"
    result = {item["id"]: item for item in resp["result"]}

    assert len(result) == 1
    assert storage_ent in result
    assert yaml_ent not in result
    assert result[storage_ent][CONF_NAME] == "timer from storage"


async def test_ws_delete(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test WS delete cleans up entity registry."""
    assert await storage_setup()

    timer_id = "from_storage"
    timer_entity_id = f"{DOMAIN}.{DOMAIN}_{timer_id}"

    state = hass.states.get(timer_entity_id)
    assert state is not None
    from_reg = entity_registry.async_get_entity_id(DOMAIN, DOMAIN, timer_id)
    assert from_reg == timer_entity_id

    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 6, "type": f"{DOMAIN}/delete", f"{DOMAIN}_id": f"{timer_id}"}
    )
    resp = await client.receive_json()
    assert resp["success"]

    state = hass.states.get(timer_entity_id)
    assert state is None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, timer_id) is None


async def test_ws_delete_running_timer(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test deleting a running timer does not fire the finished event."""
    assert await storage_setup()
    timer_entity_id = f"{DOMAIN}.{DOMAIN}_from_storage"
    events = async_capture_events(hass, EVENT_TIMER_FINISHED)

    await hass.services.async_call(
        DOMAIN,
        TimerService.START,
        {TargetKey.ENTITY_ID: timer_entity_id, TimerServiceArgument.DURATION: 10},
        blocking=True,
    )

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 6, "type": f"{DOMAIN}/delete", f"{DOMAIN}_id": "from_storage"}
    )
    resp = await client.receive_json()
    assert resp["success"]

    async_fire_time_changed(hass, utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done()

    assert not events


async def test_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test updating timer entity."""

    assert await storage_setup()

    timer_id = "from_storage"
    timer_entity_id = f"{DOMAIN}.{DOMAIN}_{timer_id}"

    state = hass.states.get(timer_entity_id)
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:00",
        TimerEntityStateAttribute.EDITABLE: True,
        EntityStateAttribute.FRIENDLY_NAME: "timer from storage",
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }
    assert (
        entity_registry.async_get_entity_id(DOMAIN, DOMAIN, timer_id) == timer_entity_id
    )

    client = await hass_ws_client(hass)

    updated_settings = {
        CONF_NAME: "timer from storage",
        CONF_DURATION: 33,
        CONF_RESTORE: True,
    }
    await client.send_json(
        {
            "id": 6,
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": f"{timer_id}",
            **updated_settings,
        }
    )
    resp = await client.receive_json()
    assert resp["success"]
    assert resp["result"] == {
        "id": "from_storage",
        CONF_DURATION: "0:00:33",
        CONF_NAME: "timer from storage",
        CONF_RESTORE: True,
    }

    state = hass.states.get(timer_entity_id)
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:33",
        TimerEntityStateAttribute.EDITABLE: True,
        EntityStateAttribute.FRIENDLY_NAME: "timer from storage",
        TimerEntityStateAttribute.LAST_TRANSITION: None,
        TimerEntityStateAttribute.RESTORE: True,
    }


async def test_ws_create(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test create WS."""
    assert await storage_setup(items=[])

    timer_id = "new_timer"
    timer_entity_id = f"{DOMAIN}.{timer_id}"

    state = hass.states.get(timer_entity_id)
    assert state is None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, timer_id) is None

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 6,
            "type": f"{DOMAIN}/create",
            CONF_NAME: "New Timer",
            CONF_DURATION: 42,
        }
    )
    resp = await client.receive_json()
    assert resp["success"]

    state = hass.states.get(timer_entity_id)
    assert state.state == STATUS_IDLE
    assert state.attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:42",
        TimerEntityStateAttribute.EDITABLE: True,
        EntityStateAttribute.FRIENDLY_NAME: "New Timer",
        TimerEntityStateAttribute.LAST_TRANSITION: None,
    }
    assert (
        entity_registry.async_get_entity_id(DOMAIN, DOMAIN, timer_id) == timer_entity_id
    )


async def test_setup_no_config(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test component setup with no config."""
    count_start = len(hass.states.async_entity_ids())
    assert await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.config.load_yaml_config_file", autospec=True, return_value={}
    ):
        await hass.services.async_call(
            DOMAIN,
            TimerService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
        await hass.async_block_till_done()

    assert count_start == len(hass.states.async_entity_ids())


@pytest.mark.parametrize("last_transition", [None, "cancelled", "finished"])
async def test_restore_idle(hass: HomeAssistant, last_transition: str | None) -> None:
    """Test entity restore logic when timer is idle."""
    utc_now = utcnow()
    attrs: dict[str, Any] = {TimerEntityStateAttribute.DURATION: "0:00:30"}
    if last_transition is not None:
        attrs[TimerEntityStateAttribute.LAST_TRANSITION] = last_transition
    stored_state = StoredState(
        State("timer.test", STATUS_IDLE, attrs),
        None,
        utc_now,
    )

    data = async_get(hass)
    await data.store.async_save([stored_state.as_dict()])
    await data.async_load()

    entity = Timer.from_storage(
        {
            CONF_ID: "test",
            CONF_NAME: "test",
            CONF_DURATION: "0:01:00",
            CONF_RESTORE: True,
        }
    )
    entity.hass = hass
    entity.entity_id = "timer.test"

    await entity.async_added_to_hass()
    await hass.async_block_till_done()
    assert entity.state == STATUS_IDLE
    assert entity.extra_state_attributes == {
        # Idle timers reset to the configured duration, not the stored one
        TimerEntityStateAttribute.DURATION: "0:01:00",
        TimerEntityStateAttribute.EDITABLE: True,
        TimerEntityStateAttribute.LAST_TRANSITION: last_transition,
        TimerEntityStateAttribute.RESTORE: True,
    }


@pytest.mark.freeze_time("2023-06-05 17:47:50")
async def test_restore_paused(hass: HomeAssistant) -> None:
    """Test entity restore logic when timer is paused."""
    utc_now = utcnow()
    stored_state = StoredState(
        State(
            "timer.test",
            STATUS_PAUSED,
            {
                TimerEntityStateAttribute.DURATION: "0:00:30",
                TimerEntityStateAttribute.LAST_TRANSITION: "paused",
                TimerEntityStateAttribute.REMAINING: "0:00:15",
            },
        ),
        None,
        utc_now,
    )

    data = async_get(hass)
    await data.store.async_save([stored_state.as_dict()])
    await data.async_load()

    entity = Timer.from_storage(
        {
            CONF_ID: "test",
            CONF_NAME: "test",
            CONF_DURATION: "0:01:00",
            CONF_RESTORE: True,
        }
    )
    entity.hass = hass
    entity.entity_id = "timer.test"

    await entity.async_added_to_hass()
    await hass.async_block_till_done()
    assert entity.state == STATUS_PAUSED
    assert entity.extra_state_attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:30",
        TimerEntityStateAttribute.EDITABLE: True,
        TimerEntityStateAttribute.LAST_TRANSITION: "paused",
        TimerEntityStateAttribute.REMAINING: "0:00:15",
        TimerEntityStateAttribute.RESTORE: True,
    }


@pytest.mark.freeze_time("2023-06-05 17:47:50")
@pytest.mark.parametrize("last_transition", [None, "started", "restarted"])
async def test_restore_active_resume(
    hass: HomeAssistant, last_transition: str | None
) -> None:
    """Test entity restore logic when timer is active and end time is after startup."""
    events = async_capture_events(hass, EVENT_TIMER_RESTARTED)
    assert not events
    utc_now = utcnow()
    finish = utc_now + timedelta(seconds=30)
    simulated_utc_now = utc_now + timedelta(seconds=15)
    stored_state = StoredState(
        State(
            "timer.test",
            STATUS_ACTIVE,
            {
                TimerEntityStateAttribute.DURATION: "0:00:30",
                TimerEntityStateAttribute.FINISHES_AT: finish.isoformat(),
                TimerEntityStateAttribute.LAST_TRANSITION: last_transition,
            },
        ),
        None,
        utc_now,
    )

    data = async_get(hass)
    await data.store.async_save([stored_state.as_dict()])
    await data.async_load()

    entity = Timer.from_storage(
        {
            CONF_ID: "test",
            CONF_NAME: "test",
            CONF_DURATION: "0:01:00",
            CONF_RESTORE: True,
        }
    )
    entity.hass = hass
    entity.entity_id = "timer.test"

    # In patch make sure we ignore microseconds
    with patch(
        "homeassistant.components.timer.entity.dt_util.utcnow",
        return_value=simulated_utc_now.replace(microsecond=999),
    ):
        await entity.async_added_to_hass()
        await hass.async_block_till_done()

    assert entity.state == STATUS_ACTIVE
    assert entity.extra_state_attributes == {
        TimerEntityStateAttribute.DURATION: "0:00:30",
        TimerEntityStateAttribute.EDITABLE: True,
        TimerEntityStateAttribute.FINISHES_AT: finish.isoformat(),
        TimerEntityStateAttribute.LAST_TRANSITION: "restarted",
        TimerEntityStateAttribute.REMAINING: "0:00:15",
        TimerEntityStateAttribute.RESTORE: True,
    }
    assert len(events) == 1


@pytest.mark.parametrize("last_transition", [None, "started", "restarted"])
async def test_restore_active_finished_outside_grace(
    hass: HomeAssistant, last_transition: str | None
) -> None:
    """Test entity restore: timer active, ended while HA was stopped."""
    events = async_capture_events(hass, EVENT_TIMER_FINISHED)
    assert not events
    utc_now = utcnow()
    finish = utc_now + timedelta(seconds=30)
    simulated_utc_now = utc_now + timedelta(seconds=46)
    stored_state = StoredState(
        State(
            "timer.test",
            STATUS_ACTIVE,
            {
                TimerEntityStateAttribute.DURATION: "0:00:30",
                TimerEntityStateAttribute.FINISHES_AT: finish.isoformat(),
                TimerEntityStateAttribute.LAST_TRANSITION: last_transition,
            },
        ),
        None,
        utc_now,
    )

    data = async_get(hass)
    await data.store.async_save([stored_state.as_dict()])
    await data.async_load()

    entity = Timer.from_storage(
        {
            CONF_ID: "test",
            CONF_NAME: "test",
            CONF_DURATION: "0:01:00",
            CONF_RESTORE: True,
        }
    )
    entity.hass = hass
    entity.entity_id = "timer.test"

    with patch(
        "homeassistant.components.timer.entity.dt_util.utcnow",
        return_value=simulated_utc_now,
    ):
        await entity.async_added_to_hass()
        await hass.async_block_till_done()

    assert entity.state == STATUS_IDLE
    assert entity.extra_state_attributes == {
        TimerEntityStateAttribute.DURATION: "0:01:00",
        TimerEntityStateAttribute.EDITABLE: True,
        TimerEntityStateAttribute.LAST_TRANSITION: "finished",
        TimerEntityStateAttribute.RESTORE: True,
    }
    assert len(events) == 1


@pytest.mark.parametrize(
    ("saved_remaining", "restart_seconds"),
    [
        # Started normally: remaining is the full duration
        ("0:01:00", 60),
        # Changed with timer.change: remaining differs from the duration
        ("0:00:40", 40),
    ],
)
async def test_start_after_restoring_active_timer_uses_saved_remaining(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    saved_remaining: str,
    restart_seconds: int,
) -> None:
    """Starting a restored active timer again uses its remaining time from before."""
    freezer.move_to("2023-06-05 17:47:50+00:00")
    mock_restore_cache(
        hass,
        (
            State(
                "timer.test1",
                STATUS_ACTIVE,
                {
                    TimerEntityStateAttribute.DURATION: "0:01:00",
                    TimerEntityStateAttribute.FINISHES_AT: (
                        utcnow() + timedelta(seconds=15)
                    ).isoformat(),
                    TimerEntityStateAttribute.REMAINING: saved_remaining,
                },
            ),
        ),
    )
    hass.set_state(CoreState.starting)
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 60, CONF_RESTORE: True}}}
    )
    finished = async_capture_events(hass, EVENT_TIMER_FINISHED)

    # The deadline survives the restart, and so does the remaining time
    state = hass.states.get("timer.test1")
    assert state.state == STATUS_ACTIVE
    assert (
        state.attributes[TimerEntityStateAttribute.FINISHES_AT]
        == (utcnow() + timedelta(seconds=15)).isoformat()
    )
    assert state.attributes[TimerEntityStateAttribute.REMAINING] == saved_remaining

    freezer.tick(5)
    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state.state == STATUS_ACTIVE
    assert (
        state.attributes[TimerEntityStateAttribute.FINISHES_AT]
        == (utcnow() + timedelta(seconds=restart_seconds)).isoformat()
    )
    assert state.attributes[TimerEntityStateAttribute.REMAINING] == saved_remaining

    # The 15 seconds left at restore must not cut the new run short
    freezer.tick(30)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("timer.test1").state == STATUS_ACTIVE
    assert not finished


async def test_start_after_restoring_paused_timer_resumes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Starting a restored paused timer resumes it with its remaining time."""
    freezer.move_to("2023-06-05 17:47:50+00:00")
    mock_restore_cache(
        hass,
        (
            State(
                "timer.test1",
                STATUS_PAUSED,
                {
                    TimerEntityStateAttribute.DURATION: "0:01:00",
                    TimerEntityStateAttribute.REMAINING: "0:00:15",
                },
            ),
        ),
    )
    hass.set_state(CoreState.starting)
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 60, CONF_RESTORE: True}}}
    )
    assert hass.states.get("timer.test1").state == STATUS_PAUSED

    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()

    state = hass.states.get("timer.test1")
    assert state.state == STATUS_ACTIVE
    assert (
        state.attributes[TimerEntityStateAttribute.FINISHES_AT]
        == (utcnow() + timedelta(seconds=15)).isoformat()
    )
    assert state.attributes[TimerEntityStateAttribute.REMAINING] == "0:00:15"


# A consumer that answers the timer's own idle -> active transition with
# another timer.start. `to` is spelled out so that `match_all` is False and
# the trigger ignores the attribute-only churn of a restart.
RESTART_ON_OWN_START = {
    "automation": [
        {
            "alias": "Restart the timer when it starts",
            "trigger": {
                "platform": "state",
                "entity_id": "timer.test1",
                "to": STATUS_ACTIVE,
            },
            "action": {
                "service": "timer.start",
                "target": {"entity_id": "timer.test1"},
            },
        }
    ]
}


@contextmanager
def _recorded_expiries() -> Iterator[list[datetime]]:
    """Record every run of a timer's expiry callback, real behaviour intact."""
    expiries: list[datetime] = []
    original = Timer._async_finished

    @callback
    def _record(self: Timer, time: datetime) -> None:
        expiries.append(time)
        original(self, time)

    with patch.object(Timer, "_async_finished", _record):
        yield expiries


async def test_reentrant_start_does_not_orphan_the_expiry_callback(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """One active timer expires once, however it was restarted."""
    with _recorded_expiries() as expiries:
        assert await async_setup_component(
            hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 100}}}
        )
        assert await async_setup_component(hass, "automation", RESTART_ON_OWN_START)

        await hass.services.async_call(
            DOMAIN,
            TimerService.START,
            {TargetKey.ENTITY_ID: "timer.test1"},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert hass.states.get("timer.test1").state == STATUS_ACTIVE

        freezer.tick(101)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert hass.states.get("timer.test1").state == STATUS_IDLE
    assert len(expiries) == 1


async def test_timer_kept_alive_by_restarts_never_finishes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A timer restarted well inside its duration never expires."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 100}}}
    )
    assert await async_setup_component(hass, "automation", RESTART_ON_OWN_START)
    finished = async_capture_events(hass, EVENT_TIMER_FINISHED)

    await hass.services.async_call(
        DOMAIN, TimerService.START, {TargetKey.ENTITY_ID: "timer.test1"}, blocking=True
    )
    await hass.async_block_till_done()

    for _ in range(6):
        freezer.tick(20)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        await hass.services.async_call(
            DOMAIN,
            TimerService.START,
            {TargetKey.ENTITY_ID: "timer.test1"},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert hass.states.get("timer.test1").state == STATUS_ACTIVE

    assert not finished


# The same shape against async_change. `mode: parallel` matters: in single mode
# the automation is still running when its own action rewrites the state, so the
# reentrant run is dropped and the window never opens.
REARM_ON_DEADLINE_MOVE = {
    "automation": [
        {
            "alias": "Re-arm the timer when its deadline moves",
            "trigger": {
                "platform": "state",
                "entity_id": "timer.test1",
                "attribute": "finishes_at",
            },
            "mode": "parallel",
            "action": {
                "service": "timer.start",
                "target": {"entity_id": "timer.test1"},
            },
        }
    ]
}


async def test_change_does_not_orphan_the_expiry_callback(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Changing a timer a consumer answers with a start expires it once."""
    with _recorded_expiries() as expiries:
        assert await async_setup_component(
            hass, DOMAIN, {DOMAIN: {"test1": {CONF_DURATION: 100}}}
        )
        assert await async_setup_component(hass, "automation", REARM_ON_DEADLINE_MOVE)

        await hass.services.async_call(
            DOMAIN,
            TimerService.START,
            {TargetKey.ENTITY_ID: "timer.test1"},
            blocking=True,
        )
        await hass.async_block_till_done()

        await hass.services.async_call(
            DOMAIN,
            TimerService.CHANGE,
            {TargetKey.ENTITY_ID: "timer.test1", TimerServiceArgument.DURATION: -5},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert hass.states.get("timer.test1").state == STATUS_ACTIVE

        freezer.tick(101)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert len(expiries) == 1


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(timer, id="timer"),
        pytest.param(timer.const, id="timer.const"),
    ],
)
@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(TimerService.CANCEL, id="SERVICE_CANCEL"),
        pytest.param(TimerService.CHANGE, id="SERVICE_CHANGE"),
        pytest.param(TimerService.FINISH, id="SERVICE_FINISH"),
        pytest.param(TimerService.PAUSE, id="SERVICE_PAUSE"),
        pytest.param(TimerService.START, id="SERVICE_START"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: TimerService,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, "SERVICE_", "2028.2.0"
    )


def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, timer, TimerService.RELOAD, "SERVICE_", "2028.2.0"
    )
