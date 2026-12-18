"""The tests for the automation component."""

import asyncio
from collections.abc import Callable, Coroutine
import copy
from datetime import timedelta
from enum import StrEnum
import logging
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockUser,
    assert_setup_component,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
    import_and_test_deprecated_constant_enum,
    mock_integration,
    mock_platform,
    mock_restore_cache,
)
from pytest_homeassistant.components.repairs import get_repairs
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import automation, input_boolean, script
from homeassistant.components.automation import (
    ATTR_SOURCE,
    DOMAIN,
    EVENT_AUTOMATION_RELOADED,
    EVENT_AUTOMATION_TRIGGERED,
    AutomationEntity,
    AutomationEntityStateAttribute,
)
from homeassistant.components.automation.const import (
    AutomationService,
    AutomationServiceArgument,
)
from homeassistant.components.automation.entity import BaseAutomationEntity
from homeassistant.config import async_hass_config_yaml
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_NAME,
    CONF_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    CoreState,
    Event,
    HomeAssistant,
    ServiceCall,
    State,
    callback,
)
from homeassistant.exceptions import (
    ConfigValidationError,
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    trigger as trigger_helper,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.script import (
    SCRIPT_MODE_CHOICES,
    SCRIPT_MODE_PARALLEL,
    SCRIPT_MODE_QUEUED,
    SCRIPT_MODE_RESTART,
    SCRIPT_MODE_SINGLE,
    _async_stop_scripts_at_shutdown,
)
from homeassistant.helpers.trigger import (
    NotTriggeredInfo,
    Trigger,
    TriggerActionRunner,
    TriggerNotTriggeredReporter,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util, yaml as yaml_util

from tests.components.logbook.common import MockRow, mock_humanify, mock_recorder_loaded


@pytest.fixture
def calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Track calls to a mock service."""
    return async_mock_service(hass, "test", "automation")


async def test_service_data_not_a_dict(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, calls: list[ServiceCall]
) -> None:
    """Test service data not dict."""
    with assert_setup_component(1, automation.DOMAIN):
        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: {
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "action": {"action": "test.automation", "data": 100},
                }
            },
        )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0
    assert "Result is not a Dictionary" in caplog.text


async def test_service_data_single_template(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test service data not dict."""
    with assert_setup_component(1, automation.DOMAIN):
        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: {
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "action": {
                        "action": "test.automation",
                        "data": "{{ { 'foo': 'bar' } }}",
                    },
                }
            },
        )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].data["foo"] == "bar"


async def test_service_specify_data(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test service data."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {
                    "action": "test.automation",
                    "data_template": {
                        "some": (
                            "{{ trigger.platform }} - {{ trigger.event.event_type }}"
                        )
                    },
                },
            }
        },
    )

    time = dt_util.utcnow()

    with patch("homeassistant.helpers.script.utcnow", return_value=time):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data["some"] == "event - test_event"
    state = hass.states.get("automation.hello")
    assert state is not None
    assert state.attributes.get("last_triggered") == time


async def test_service_specify_entity_id(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test service data."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].data.get(ATTR_ENTITY_ID) == ["hello.world"]


async def test_service_specify_entity_id_list(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test service data."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {
                    "action": "test.automation",
                    "entity_id": ["hello.world", "hello.world2"],
                },
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].data.get(ATTR_ENTITY_ID) == ["hello.world", "hello.world2"]


async def test_two_triggers(hass: HomeAssistant, calls: list[ServiceCall]) -> None:
    """Test triggers."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": [
                    {"platform": "event", "event_type": "test_event"},
                    {"platform": "state", "entity_id": "test.entity"},
                ],
                "action": {"action": "test.automation"},
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    hass.states.async_set("test.entity", "hello")
    await hass.async_block_till_done()
    assert len(calls) == 2


async def test_trigger_service_ignoring_condition(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, calls: list[ServiceCall]
) -> None:
    """Test triggers."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "test",
                "trigger": [{"platform": "event", "event_type": "test_event"}],
                "conditions": {
                    "condition": "numeric_state",
                    "entity_id": "non.existing",
                    "above": "1",
                },
                "action": {"action": "test.automation"},
            }
        },
    )

    caplog.clear()
    caplog.set_level(logging.WARNING)

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0

    assert len(caplog.record_tuples) == 1
    assert caplog.record_tuples[0][1] == logging.WARNING

    await hass.services.async_call(
        DOMAIN,
        AutomationService.TRIGGER,
        {"entity_id": "automation.test"},
        blocking=True,
    )
    assert len(calls) == 1

    await hass.services.async_call(
        DOMAIN,
        AutomationService.TRIGGER,
        {
            "entity_id": "automation.test",
            AutomationServiceArgument.SKIP_CONDITION: True,
        },
        blocking=True,
    )
    assert len(calls) == 2

    await hass.services.async_call(
        DOMAIN,
        AutomationService.TRIGGER,
        {
            "entity_id": "automation.test",
            AutomationServiceArgument.SKIP_CONDITION: False,
        },
        blocking=True,
    )
    assert len(calls) == 2


async def test_two_conditions_with_and(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test two and conditions."""
    entity_id = "test.entity"
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "triggers": [{"platform": "event", "event_type": "test_event"}],
                "conditions": [
                    {"condition": "state", "entity_id": entity_id, "state": "100"},
                    {
                        "condition": "numeric_state",
                        "entity_id": entity_id,
                        "below": 150,
                    },
                ],
                "actions": {"action": "test.automation"},
            }
        },
    )

    hass.states.async_set(entity_id, 100)
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1

    hass.states.async_set(entity_id, 101)
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1

    hass.states.async_set(entity_id, 151)
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_conditions_with_options(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test old-style conditions with their fields in options."""
    entity_id = "test.entity"
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "triggers": [
                    {"platform": "event", "event_type": "test_event", "id": "event"}
                ],
                "conditions": [
                    {"condition": "trigger", "options": {"id": "event"}},
                    {
                        "or": [
                            {
                                "condition": "state",
                                "options": {"entity_id": entity_id, "state": "100"},
                            },
                            {
                                "condition": "template",
                                "enabled": "{{ false }}",
                                "options": {"value_template": "{{ true }}"},
                            },
                        ]
                    },
                ],
                "actions": [
                    {
                        "condition": "numeric_state",
                        "options": {"entity_id": entity_id, "below": 150},
                    },
                    {
                        "if": [
                            {
                                "condition": "time",
                                "options": {"after": "00:00:00"},
                            }
                        ],
                        "then": [{"action": "test.automation"}],
                    },
                ],
            }
        },
    )

    hass.states.async_set(entity_id, 100)
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1

    hass.states.async_set(entity_id, 101)
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_shorthand_conditions_template(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test shorthand nation form in conditions."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "triggers": [{"platform": "event", "event_type": "test_event"}],
                "conditions": "{{ is_state('test.entity', 'hello') }}",
                "actions": {"action": "test.automation"},
            }
        },
    )

    hass.states.async_set("test.entity", "hello")
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1

    hass.states.async_set("test.entity", "goodbye")
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_automation_list_setting(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Event is not a valid condition."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "action": {"action": "test.automation"},
                },
                {
                    "trigger": {"platform": "event", "event_type": "test_event_2"},
                    "action": {"action": "test.automation"},
                },
            ]
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1

    hass.bus.async_fire("test_event_2")
    await hass.async_block_till_done()
    assert len(calls) == 2


async def test_automation_calling_two_actions(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test if we can call two actions from automation async definition."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": [
                    {"action": "test.automation", "data": {"position": 0}},
                    {"action": "test.automation", "data": {"position": 1}},
                ],
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()

    assert len(calls) == 2
    assert calls[0].data["position"] == 0
    assert calls[1].data["position"] == 1


async def test_shared_context(hass: HomeAssistant, calls: list[ServiceCall]) -> None:
    """Test that the shared context is passed down the chain."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "alias": "hello",
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "action": {"event": "test_event2"},
                },
                {
                    "alias": "bye",
                    "trigger": {"platform": "event", "event_type": "test_event2"},
                    "action": {"action": "test.automation"},
                },
            ]
        },
    )

    context = Context()
    first_automation_events = async_capture_events(hass, "test_event2")
    triggered_events = async_capture_events(hass, EVENT_AUTOMATION_TRIGGERED)
    hass.bus.async_fire("test_event", context=context)
    await hass.async_block_till_done()
    # Event triggers schedule their action with call_soon, so wait for 'bye' as well
    await hass.async_block_till_done()

    # Ensure events was fired
    assert len(first_automation_events) == 1
    assert len(triggered_events) == 2

    # Verify automation triggered evenet for 'hello' automation
    event = triggered_events[0]
    first_trigger_context = event.context
    assert first_trigger_context.parent_id == context.id
    # Ensure event data has all attributes set
    assert event.data.get(ATTR_NAME) is not None
    assert event.data.get(ATTR_ENTITY_ID) is not None
    assert event.data.get(ATTR_SOURCE) is not None

    # Ensure context set correctly for event fired by 'hello' automation
    assert first_automation_events[0].context is first_trigger_context

    # Ensure the 'hello' automation state has the right context
    state = hass.states.get("automation.hello")
    assert state is not None
    assert state.context is first_trigger_context

    # Verify automation triggered evenet for 'bye' automation
    event = triggered_events[1]
    second_trigger_context = event.context
    assert second_trigger_context.parent_id == first_trigger_context.id
    # Ensure event data has all attributes set
    assert event.data.get(ATTR_NAME) is not None
    assert event.data.get(ATTR_ENTITY_ID) is not None
    assert event.data.get(ATTR_SOURCE) is not None

    # Ensure the service call from the second automation
    # shares the same context
    assert len(calls) == 1
    assert calls[0].context is second_trigger_context


async def test_automation_triggered_event_trace_ids(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the automation triggered event identifies the trace of its run."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "id": "with_id",
                    "alias": "with id",
                    "triggers": {"trigger": "event", "event_type": "test_event"},
                    "actions": {"event": "test_event2"},
                },
                {
                    "alias": "without id",
                    "triggers": {"trigger": "event", "event_type": "test_event"},
                    "actions": {"event": "test_event2"},
                },
            ]
        },
    )
    triggered_events = async_capture_events(hass, EVENT_AUTOMATION_TRIGGERED)

    hass.bus.async_fire("test_event")
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "trace/list", "domain": automation.DOMAIN, "item_id": "with_id"}
    )
    response = await client.receive_json()
    assert response["success"]
    run_ids = [trace["run_id"] for trace in response["result"]]
    assert len(run_ids) == 2

    assert [
        event.data
        for event in triggered_events
        if event.data[ATTR_ENTITY_ID] == "automation.with_id"
    ] == [
        {
            ATTR_NAME: "with id",
            ATTR_ENTITY_ID: "automation.with_id",
            ATTR_SOURCE: "event 'test_event'",
            "item_id": "with_id",
            "run_id": run_id,
        }
        for run_id in run_ids
    ]
    # Without an id there is no item id to look up the trace by
    assert [
        event.data
        for event in triggered_events
        if event.data[ATTR_ENTITY_ID] == "automation.without_id"
    ] == [
        {
            ATTR_NAME: "without id",
            ATTR_ENTITY_ID: "automation.without_id",
            ATTR_SOURCE: "event 'test_event'",
        }
    ] * 2


async def test_services(hass: HomeAssistant, calls: list[ServiceCall]) -> None:
    """Test the automation services for turning entities on/off."""
    entity_id = "automation.hello"

    assert hass.states.get(entity_id) is None
    assert not automation.is_on(hass, entity_id)

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation"},
            }
        },
    )

    assert hass.states.get(entity_id) is not None
    assert automation.is_on(hass, entity_id)

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: entity_id,
        },
        blocking=True,
    )

    assert not automation.is_on(hass, entity_id)
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TOGGLE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert automation.is_on(hass, entity_id)
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 2

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TOGGLE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert not automation.is_on(hass, entity_id)
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 2

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TOGGLE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TRIGGER,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert len(calls) == 3

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TRIGGER,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert len(calls) == 4

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert automation.is_on(hass, entity_id)


async def test_reload_config_service(
    hass: HomeAssistant,
    calls: list[ServiceCall],
    hass_admin_user: MockUser,
    hass_read_only_user: MockUser,
) -> None:
    """Test the reload config service."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {
                    "action": "test.automation",
                    "data_template": {"event": "{{ trigger.event.event_type }}"},
                },
            }
        },
    )
    assert hass.states.get("automation.hello") is not None
    assert hass.states.get("automation.bye") is None
    listeners = hass.bus.async_listeners()
    assert listeners.get("test_event") == 1
    assert listeners.get("test_event2") is None

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data.get("event") == "test_event"

    test_reload_event = async_capture_events(hass, EVENT_AUTOMATION_RELOADED)

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            automation.DOMAIN: {
                "alias": "bye",
                "trigger": {"platform": "event", "event_type": "test_event2"},
                "action": {
                    "action": "test.automation",
                    "data_template": {"event": "{{ trigger.event.event_type }}"},
                },
            }
        },
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                context=Context(user_id=hass_read_only_user.id),
                blocking=True,
            )
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.RELOAD,
            context=Context(user_id=hass_admin_user.id),
            blocking=True,
        )
        # De-flake ?!
        await hass.async_block_till_done()

    assert len(test_reload_event) == 1

    assert hass.states.get("automation.hello") is None
    assert hass.states.get("automation.bye") is not None
    listeners = hass.bus.async_listeners()
    assert listeners.get("test_event") is None
    assert listeners.get("test_event2") == 1

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1

    hass.bus.async_fire("test_event2")
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert calls[1].data.get("event") == "test_event2"


@pytest.mark.parametrize(
    "reload_data",
    [pytest.param({}, id="all"), pytest.param({"id": "reload_self"}, id="single")],
)
async def test_reload_from_changed_automation(
    hass: HomeAssistant,
    calls: list[ServiceCall],
    reload_data: dict[str, str],
) -> None:
    """A running automation can reload its own changed configuration."""
    config = {
        automation.DOMAIN: [
            {
                "id": "reload_self",
                "alias": "reload_self",
                "triggers": [{"trigger": "event", "event_type": "reload_self"}],
                "actions": [{"action": "automation.reload", "data": reload_data}],
            },
            {
                "id": "bystander",
                "alias": "bystander",
                "triggers": [{"trigger": "event", "event_type": "bystander"}],
                "actions": [{"action": "test.automation"}],
            },
        ]
    }
    assert await async_setup_component(hass, automation.DOMAIN, config)
    reloaded = async_capture_events(hass, EVENT_AUTOMATION_RELOADED)
    new_config = {
        automation.DOMAIN: [
            {
                **config[automation.DOMAIN][0],
                "alias": "reloaded_self",
                "actions": [{"action": "test.automation"}],
            },
            config[automation.DOMAIN][1],
        ]
    }
    with patch("homeassistant.config.load_yaml_config_file", return_value=new_config):
        hass.bus.async_fire("reload_self")
        await hass.async_block_till_done()

    assert len(reloaded) == 1
    assert hass.states.get("automation.reload_self").state == STATE_ON
    assert hass.states.get("automation.reload_self").name == "reloaded_self"
    assert hass.states.get("automation.bystander").state == STATE_ON
    hass.bus.async_fire("reload_self")
    hass.bus.async_fire("bystander")
    await hass.async_block_till_done()
    assert len(calls) == 2


async def test_reload_when_an_automation_fails_to_unload(
    hass: HomeAssistant,
    calls: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An automation failing to unload does not stop the others from reloading."""
    config = {
        automation.DOMAIN: [
            {
                "id": automation_id,
                "alias": automation_id,
                "triggers": [{"trigger": "event", "event_type": automation_id}],
                "actions": [
                    {
                        "action": "test.automation",
                        "data": {"event": "{{ trigger.event.event_type }}"},
                    }
                ],
            }
            for automation_id in ("failing", "bystander")
        ]
    }
    assert await async_setup_component(hass, automation.DOMAIN, config)
    failing = hass.data[automation.DATA_COMPONENT].get_entity("automation.failing")
    new_config = {
        automation.DOMAIN: [
            {**automation_config, "description": "changed"}
            for automation_config in config[automation.DOMAIN]
        ]
    }

    with (
        patch("homeassistant.config.load_yaml_config_file", return_value=new_config),
        patch.object(
            failing.action_script, "async_unload", side_effect=RuntimeError("boom")
        ),
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )

    assert hass.states.get("automation.failing").state == STATE_ON
    assert hass.states.get("automation.bystander").state == STATE_ON
    assert "Error unloading automation.failing" in caplog.text
    assert "boom" in caplog.text

    hass.bus.async_fire("failing")
    hass.bus.async_fire("bystander")
    await hass.async_block_till_done()
    assert [call.data["event"] for call in calls] == ["failing", "bystander"]


async def test_reload_cancellation_preserves_serialization(hass: HomeAssistant) -> None:
    """Cancelling a caller must not interrupt a reload or allow overlapping reloads."""
    config = {automation.DOMAIN: []}
    assert await async_setup_component(hass, automation.DOMAIN, config)
    reloaded = async_capture_events(hass, EVENT_AUTOMATION_RELOADED)
    started = asyncio.Event()
    finish = asyncio.Event()

    async def async_process_config(
        hass: HomeAssistant,
        config: ConfigType,
        component: EntityComponent[BaseAutomationEntity],
    ) -> None:
        started.set()
        await finish.wait()

    with (
        patch("homeassistant.config.load_yaml_config_file", return_value=config),
        patch(
            "homeassistant.components.automation.services.async_process_config",
            side_effect=async_process_config,
        ) as process_config,
    ):
        first_reload = hass.async_create_task(
            hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            )
        )
        await started.wait()
        first_reload.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first_reload

        second_reload = hass.async_create_task(
            hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            ),
            eager_start=True,
        )
        assert process_config.await_count == 1
        assert not second_reload.done()
        assert not reloaded

        finish.set()
        await second_reload
        await hass.async_block_till_done()

    assert process_config.await_count == 2
    assert len(reloaded) == 2


async def test_reload_config_when_invalid_config(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test the reload config service handling invalid config."""
    with assert_setup_component(1, automation.DOMAIN):
        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: {
                    "alias": "hello",
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "action": {
                        "action": "test.automation",
                        "data_template": {"event": "{{ trigger.event.event_type }}"},
                    },
                }
            },
        )
    assert hass.states.get("automation.hello") is not None

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data.get("event") == "test_event"

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={automation.DOMAIN: "not valid"},
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )

    assert hass.states.get("automation.hello") is None

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_reload_config_handles_load_fails(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test the reload config service."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {
                    "action": "test.automation",
                    "data_template": {"event": "{{ trigger.event.event_type }}"},
                },
            }
        },
    )
    assert hass.states.get("automation.hello") is not None

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data.get("event") == "test_event"

    with (
        patch(
            "homeassistant.config.load_yaml_config_file",
            side_effect=HomeAssistantError("bla"),
        ),
        pytest.raises(
            ServiceValidationError, match="Failed to load configuration: bla"
        ),
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )

    assert hass.states.get("automation.hello") is not None

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 2

    with (
        patch(
            "homeassistant.config.load_yaml_config_file",
        ),
        patch(
            "homeassistant.config.async_process_component_and_handle_errors",
            side_effect=ConfigValidationError(
                "config_schema_unknown_err",
                [Exception("bla")],
                translation_domain="homeassistant",
                translation_placeholders={"domain": "bla", "error": "bla"},
            ),
        ),
        pytest.raises(
            ServiceValidationError,
            match="Unknown error calling bla CONFIG_SCHEMA - bla",
        ) as exc_info,
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )
    assert exc_info.value.translation_domain == "homeassistant"
    assert exc_info.value.translation_key == "config_schema_unknown_err"
    assert exc_info.value.translation_placeholders == {"domain": "bla", "error": "bla"}

    assert hass.states.get("automation.hello") is not None

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 3


@pytest.mark.parametrize(
    "service", ["turn_off_stop", "turn_off_no_stop", "reload", "reload_single"]
)
async def test_automation_stops(
    hass: HomeAssistant, calls: list[ServiceCall], service: str
) -> None:
    """Test that turning off / reloading stops any running actions as appropriate."""
    entity_id = "automation.hello"
    test_entity = "test.entity"

    config = {
        automation.DOMAIN: {
            "id": "sun",
            "alias": "hello",
            "trigger": {"platform": "event", "event_type": "test_event"},
            "action": [
                {"event": "running"},
                {"wait_template": "{{ is_state('test.entity', 'goodbye') }}"},
                {"action": "test.automation"},
            ],
        }
    }
    assert await async_setup_component(hass, automation.DOMAIN, config)

    running = asyncio.Event()

    @callback
    def running_cb(event):
        running.set()

    hass.bus.async_listen_once("running", running_cb)
    hass.states.async_set(test_entity, "hello")

    hass.bus.async_fire("test_event")
    await running.wait()

    if service == "turn_off_stop":
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    elif service == "turn_off_no_stop":
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.TURN_OFF,
            {
                TargetKey.ENTITY_ID: entity_id,
                AutomationServiceArgument.STOP_ACTIONS: False,
            },
            blocking=True,
        )
    elif service == "reload":
        config[automation.DOMAIN]["alias"] = "goodbye"
        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value=config,
        ):
            await hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            )
    else:  # service == "reload_single"
        config[automation.DOMAIN]["alias"] = "goodbye"
        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value=config,
        ):
            await hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: "sun"},
                blocking=True,
            )

    hass.states.async_set(test_entity, "goodbye")
    await hass.async_block_till_done()

    assert len(calls) == (1 if service == "turn_off_no_stop" else 0)


@pytest.mark.parametrize("extra_config", [{}, {"id": "sun"}])
async def test_reload_unchanged_does_not_stop(
    hass: HomeAssistant, calls: list[ServiceCall], extra_config: dict[str, str]
) -> None:
    """Test that reloading stops any running actions as appropriate."""
    test_entity = "test.entity"

    config = {
        automation.DOMAIN: {
            "alias": "hello",
            "triggers": {"platform": "event", "event_type": "test_event"},
            "actions": [
                {"event": "running"},
                {"wait_template": "{{ is_state('test.entity', 'goodbye') }}"},
                {"action": "test.automation"},
            ],
        }
    }
    config[automation.DOMAIN].update(**extra_config)
    assert await async_setup_component(hass, automation.DOMAIN, config)

    running = asyncio.Event()

    @callback
    def running_cb(event):
        running.set()

    hass.bus.async_listen_once("running", running_cb)
    hass.states.async_set(test_entity, "hello")

    hass.bus.async_fire("test_event")
    await running.wait()
    assert len(calls) == 0

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=config,
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )

    hass.states.async_set(test_entity, "goodbye")
    await hass.async_block_till_done()

    assert len(calls) == 1


async def test_reload_single_unchanged_does_not_stop(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test that reloading stops any running actions as appropriate."""
    test_entity = "test.entity"

    config = {
        automation.DOMAIN: {
            "id": "sun",
            "alias": "hello",
            "triggers": {"platform": "event", "event_type": "test_event"},
            "actions": [
                {"event": "running"},
                {"wait_template": "{{ is_state('test.entity', 'goodbye') }}"},
                {"action": "test.automation"},
            ],
        }
    }
    assert await async_setup_component(hass, automation.DOMAIN, config)

    running = asyncio.Event()

    @callback
    def running_cb(event):
        running.set()

    hass.bus.async_listen_once("running", running_cb)
    hass.states.async_set(test_entity, "hello")

    hass.bus.async_fire("test_event")
    await running.wait()
    assert len(calls) == 0

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=config,
    ):
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.RELOAD,
            {CONF_ID: "sun"},
            blocking=True,
        )

    hass.states.async_set(test_entity, "goodbye")
    await hass.async_block_till_done()

    assert len(calls) == 1


async def test_reload_single_add_automation(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test that reloading a single automation."""
    config1 = {automation.DOMAIN: {}}
    config2 = {
        automation.DOMAIN: {
            "id": "sun",
            "alias": "hello",
            "trigger": {"platform": "event", "event_type": "test_event"},
            "action": [{"action": "test.automation"}],
        }
    }
    assert await async_setup_component(hass, automation.DOMAIN, config1)

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=config2,
    ):
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.RELOAD,
            {CONF_ID: "sun"},
            blocking=True,
        )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_reload_single_parallel_calls(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test reloading single automations in parallel."""
    config1 = {automation.DOMAIN: {}}
    config2 = {
        automation.DOMAIN: [
            {
                "id": "sun",
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event_sun"},
                "action": [{"action": "test.automation"}],
            },
            {
                "id": "moon",
                "alias": "goodbye",
                "trigger": {"platform": "event", "event_type": "test_event_moon"},
                "action": [{"action": "test.automation"}],
            },
            {
                "id": "mars",
                "alias": "goodbye",
                "trigger": {"platform": "event", "event_type": "test_event_mars"},
                "action": [{"action": "test.automation"}],
            },
            {
                "id": "venus",
                "alias": "goodbye",
                "trigger": {"platform": "event", "event_type": "test_event_venus"},
                "action": [{"action": "test.automation"}],
            },
        ]
    }
    assert await async_setup_component(hass, automation.DOMAIN, config1)

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Trigger multiple reload service calls, each automation is reloaded twice.
    # This tests the logic in the `ReloadServiceHelper` which avoids redundant
    # reloads of the same target automation.
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=config2,
    ):
        tasks = [
            hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: "sun"},
                blocking=False,
            ),
            hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: "moon"},
                blocking=False,
            ),
            hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: "mars"},
                blocking=False,
            ),
            hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: "venus"},
                blocking=False,
            ),
            hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: "sun"},
                blocking=False,
            ),
            hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: "moon"},
                blocking=False,
            ),
            hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: "mars"},
                blocking=False,
            ),
            hass.services.async_call(
                automation.DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: "venus"},
                blocking=False,
            ),
        ]
        await asyncio.gather(*tasks)
        await hass.async_block_till_done()

    # Sanity check to ensure all automations are correctly setup
    hass.bus.async_fire("test_event_sun")
    await hass.async_block_till_done()
    assert len(calls) == 1
    hass.bus.async_fire("test_event_moon")
    await hass.async_block_till_done()
    assert len(calls) == 2
    hass.bus.async_fire("test_event_mars")
    await hass.async_block_till_done()
    assert len(calls) == 3
    hass.bus.async_fire("test_event_venus")
    await hass.async_block_till_done()
    assert len(calls) == 4


async def test_reload_single_remove_automation(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test that reloading a single automation."""
    config1 = {
        automation.DOMAIN: {
            "id": "sun",
            "alias": "hello",
            "trigger": {"platform": "event", "event_type": "test_event"},
            "action": [{"action": "test.automation"}],
        }
    }
    config2 = {automation.DOMAIN: {}}
    assert await async_setup_component(hass, automation.DOMAIN, config1)

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=config2,
    ):
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.RELOAD,
            {CONF_ID: "sun"},
            blocking=True,
        )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_reload_moved_automation_without_alias(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test that changing the order of automations without alias triggers reload."""
    with patch(
        "homeassistant.components.automation.util.AutomationEntity",
        wraps=AutomationEntity,
    ) as automation_entity_init:
        config = {
            automation.DOMAIN: [
                {
                    "triggers": {"platform": "event", "event_type": "test_event"},
                    "actions": [{"action": "test.automation"}],
                },
                {
                    "alias": "automation_with_alias",
                    "triggers": {"platform": "event", "event_type": "test_event2"},
                    "actions": [{"action": "test.automation"}],
                },
            ]
        }
        assert await async_setup_component(hass, automation.DOMAIN, config)
        assert automation_entity_init.call_count == 2
        automation_entity_init.reset_mock()

        assert hass.states.get("automation.automation_0")
        assert not hass.states.get("automation.automation_1")
        assert hass.states.get("automation.automation_with_alias")

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 1

        # Reverse the order of the automations
        config[automation.DOMAIN].reverse()
        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value=config,
        ):
            await hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            )

        assert automation_entity_init.call_count == 1
        automation_entity_init.reset_mock()

        assert not hass.states.get("automation.automation_0")
        assert hass.states.get("automation.automation_1")
        assert hass.states.get("automation.automation_with_alias")

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 2


async def test_reload_identical_automations_without_id(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test reloading of identical automations without id."""
    with patch(
        "homeassistant.components.automation.util.AutomationEntity",
        wraps=AutomationEntity,
    ) as automation_entity_init:
        config = {
            automation.DOMAIN: [
                {
                    "alias": "dolly",
                    "triggers": {"platform": "event", "event_type": "test_event"},
                    "actions": [{"action": "test.automation"}],
                },
                {
                    "alias": "dolly",
                    "triggers": {"platform": "event", "event_type": "test_event"},
                    "actions": [{"action": "test.automation"}],
                },
                {
                    "alias": "dolly",
                    "triggers": {"platform": "event", "event_type": "test_event"},
                    "actions": [{"action": "test.automation"}],
                },
            ]
        }
        assert await async_setup_component(hass, automation.DOMAIN, config)
        assert automation_entity_init.call_count == 3
        automation_entity_init.reset_mock()

        assert hass.states.get("automation.dolly")
        assert hass.states.get("automation.dolly_2")
        assert hass.states.get("automation.dolly_3")

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 3

        # Reload the automations without any change
        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value=config,
        ):
            await hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            )

        assert automation_entity_init.call_count == 0
        automation_entity_init.reset_mock()

        assert hass.states.get("automation.dolly")
        assert hass.states.get("automation.dolly_2")
        assert hass.states.get("automation.dolly_3")

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 6

        # Remove two clones
        del config[automation.DOMAIN][-1]
        del config[automation.DOMAIN][-1]
        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value=config,
        ):
            await hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            )

        assert automation_entity_init.call_count == 0
        automation_entity_init.reset_mock()

        assert hass.states.get("automation.dolly")

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 7

        # Add two clones
        config[automation.DOMAIN].append(config[automation.DOMAIN][-1])
        config[automation.DOMAIN].append(config[automation.DOMAIN][-1])
        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value=config,
        ):
            await hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            )

        assert automation_entity_init.call_count == 2
        automation_entity_init.reset_mock()

        assert hass.states.get("automation.dolly")
        assert hass.states.get("automation.dolly_2")
        assert hass.states.get("automation.dolly_3")

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 10


@pytest.mark.parametrize(
    "automation_config",
    [
        {
            "triggers": {"platform": "event", "event_type": "test_event"},
            "actions": [{"action": "test.automation"}],
        },
        # An automation using templates
        {
            "triggers": {"platform": "event", "event_type": "test_event"},
            "actions": [{"action": "{{ 'test.automation' }}"}],
        },
        # An automation using blueprint
        {
            "use_blueprint": {
                "path": "test_event_service.yaml",
                "input": {
                    "trigger_event": "test_event",
                    "service_to_call": "test.automation",
                    "a_number": 5,
                },
            }
        },
        # An automation using blueprint with templated input
        {
            "use_blueprint": {
                "path": "test_event_service.yaml",
                "input": {
                    "trigger_event": "{{ 'test_event' }}",
                    "service_to_call": "{{ 'test.automation' }}",
                    "a_number": 5,
                },
            }
        },
        {
            "id": "sun",
            "triggers": {"platform": "event", "event_type": "test_event"},
            "actions": [{"action": "test.automation"}],
        },
        # An automation using templates
        {
            "id": "sun",
            "triggers": {"platform": "event", "event_type": "test_event"},
            "actions": [{"action": "{{ 'test.automation' }}"}],
        },
        # An automation using blueprint
        {
            "id": "sun",
            "use_blueprint": {
                "path": "test_event_service.yaml",
                "input": {
                    "trigger_event": "test_event",
                    "service_to_call": "test.automation",
                    "a_number": 5,
                },
            },
        },
        # An automation using blueprint with templated input
        {
            "id": "sun",
            "use_blueprint": {
                "path": "test_event_service.yaml",
                "input": {
                    "trigger_event": "{{ 'test_event' }}",
                    "service_to_call": "{{ 'test.automation' }}",
                    "a_number": 5,
                },
            },
        },
    ],
)
async def test_reload_unchanged_automation(
    hass: HomeAssistant, calls: list[ServiceCall], automation_config: dict[str, Any]
) -> None:
    """Test an unmodified automation is not reloaded."""
    with patch(
        "homeassistant.components.automation.util.AutomationEntity",
        wraps=AutomationEntity,
    ) as automation_entity_init:
        config = {automation.DOMAIN: [automation_config]}
        assert await async_setup_component(hass, automation.DOMAIN, config)
        assert automation_entity_init.call_count == 1
        automation_entity_init.reset_mock()

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 1

        # Reload the automations without any change
        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value=config,
        ):
            await hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            )

        assert automation_entity_init.call_count == 0
        automation_entity_init.reset_mock()

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 2


@pytest.mark.parametrize("extra_config", [{}, {"id": "sun"}])
async def test_reload_automation_when_blueprint_changes(
    hass: HomeAssistant, calls: list[ServiceCall], extra_config: dict[str, str]
) -> None:
    """Test an automation is updated at reload if the blueprint has changed."""
    with patch(
        "homeassistant.components.automation.util.AutomationEntity",
        wraps=AutomationEntity,
    ) as automation_entity_init:
        config = {
            automation.DOMAIN: [
                {
                    "use_blueprint": {
                        "path": "test_event_service.yaml",
                        "input": {
                            "trigger_event": "test_event",
                            "service_to_call": "test.automation",
                            "a_number": 5,
                        },
                    }
                }
            ]
        }
        config[automation.DOMAIN][0].update(**extra_config)
        assert await async_setup_component(hass, automation.DOMAIN, config)
        assert automation_entity_init.call_count == 1
        automation_entity_init.reset_mock()

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 1

        # Reload the automations without any change, but with updated blueprint
        blueprint_path = automation.async_get_blueprints(hass).blueprint_folder
        blueprint_config = yaml_util.load_yaml(
            blueprint_path / "test_event_service.yaml"
        )
        blueprint_config["actions"] = [blueprint_config["actions"]]
        blueprint_config["actions"].append(blueprint_config["actions"][-1])

        with (
            patch(
                "homeassistant.config.load_yaml_config_file",
                autospec=True,
                return_value=config,
            ),
            patch(
                "homeassistant.components.blueprint.models.yaml_util.load_yaml_dict",
                autospec=True,
                return_value=blueprint_config,
            ),
        ):
            await hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            )

        assert automation_entity_init.call_count == 1
        automation_entity_init.reset_mock()

        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(calls) == 3


async def test_automation_restore_state(hass: HomeAssistant) -> None:
    """Ensure states are restored on startup."""
    time = dt_util.utcnow()

    mock_restore_cache(
        hass,
        (
            State("automation.hello", STATE_ON),
            State("automation.bye", STATE_OFF, {"last_triggered": time}),
        ),
    )

    config = {
        automation.DOMAIN: [
            {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event_hello"},
                "action": {"action": "test.automation"},
            },
            {
                "alias": "bye",
                "trigger": {"platform": "event", "event_type": "test_event_bye"},
                "action": {"action": "test.automation"},
            },
        ]
    }

    assert await async_setup_component(hass, automation.DOMAIN, config)

    state = hass.states.get("automation.hello")
    assert state
    assert state.state == STATE_ON
    assert state.attributes["last_triggered"] is None

    state = hass.states.get("automation.bye")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes["last_triggered"] == time

    calls = async_mock_service(hass, "test", "automation")

    assert automation.is_on(hass, "automation.bye") is False

    hass.bus.async_fire("test_event_bye")
    await hass.async_block_till_done()
    assert len(calls) == 0

    assert automation.is_on(hass, "automation.hello")

    hass.bus.async_fire("test_event_hello")
    await hass.async_block_till_done()

    assert len(calls) == 1


async def test_initial_value_off(hass: HomeAssistant) -> None:
    """Test initial value off."""
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "initial_state": "off",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation", "entity_id": "hello.world"},
            }
        },
    )
    assert not automation.is_on(hass, "automation.hello")

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_initial_value_on(hass: HomeAssistant) -> None:
    """Test initial value on."""
    hass.set_state(CoreState.not_running)
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "initial_state": "on",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {
                    "action": "test.automation",
                    "entity_id": ["hello.world", "hello.world2"],
                },
            }
        },
    )
    assert automation.is_on(hass, "automation.hello")

    await hass.async_start()
    await hass.async_block_till_done()
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_initial_value_off_but_restore_on(hass: HomeAssistant) -> None:
    """Test initial value off and restored state is turned on."""
    hass.set_state(CoreState.not_running)
    calls = async_mock_service(hass, "test", "automation")
    mock_restore_cache(hass, (State("automation.hello", STATE_ON),))

    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "initial_state": "off",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation", "entity_id": "hello.world"},
            }
        },
    )
    assert not automation.is_on(hass, "automation.hello")

    await hass.async_start()
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_initial_value_on_but_restore_off(hass: HomeAssistant) -> None:
    """Test initial value on and restored state is turned off."""
    calls = async_mock_service(hass, "test", "automation")
    mock_restore_cache(hass, (State("automation.hello", STATE_OFF),))

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "initial_state": "on",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation", "entity_id": "hello.world"},
            }
        },
    )
    assert automation.is_on(hass, "automation.hello")

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_no_initial_value_and_restore_off(hass: HomeAssistant) -> None:
    """Test initial value off and restored state is turned on."""
    calls = async_mock_service(hass, "test", "automation")
    mock_restore_cache(hass, (State("automation.hello", STATE_OFF),))

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation", "entity_id": "hello.world"},
            }
        },
    )
    assert not automation.is_on(hass, "automation.hello")

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_automation_is_on_if_no_initial_state_or_restore(
    hass: HomeAssistant,
) -> None:
    """Test initial value is on when no initial state or restored state."""
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation", "entity_id": "hello.world"},
            }
        },
    )
    assert automation.is_on(hass, "automation.hello")

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_automation_not_trigger_on_bootstrap(hass: HomeAssistant) -> None:
    """Test if automation is not trigger on bootstrap."""
    hass.set_state(CoreState.not_running)
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation", "entity_id": "hello.world"},
            }
        },
    )
    assert automation.is_on(hass, "automation.hello")

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Triggers are armed by a startup job which runs during async_start, before
    # EVENT_HOMEASSISTANT_STARTED is fired.
    await hass.async_start()
    await hass.async_block_till_done()
    assert automation.is_on(hass, "automation.hello")

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data.get(ATTR_ENTITY_ID) == ["hello.world"]


def _error_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the errors which were logged by the automation integration."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == automation.LOGGER.name and record.levelno == logging.ERROR
    ]


@pytest.mark.parametrize(
    ("broken_config", "problem", "details", "issue"),
    [
        (
            {},
            "could not be validated",
            "required key not provided at 'triggers'. Got None\n"
            "required key not provided at 'actions'. Got None",
            "validation_failed_schema",
        ),
        (
            {
                "triggers": {"platform": "automation"},
                "actions": [],
            },
            "failed to setup triggers",
            "Integration 'automation' does not provide trigger support"
            " at 'triggers'. Got {'platform': 'automation'}",
            "validation_failed_triggers",
        ),
        (
            {
                "triggers": [
                    {"platform": "event", "event_type": "test_event"},
                    {"platform": "automation"},
                ],
                "actions": [],
            },
            "failed to setup triggers",
            "Integration 'automation' does not provide trigger support"
            " at 'triggers[1]'. Got {'platform': 'automation'}",
            "validation_failed_triggers",
        ),
        (
            {
                "triggers": {"platform": "event", "event_type": "test_event"},
                "conditions": {
                    "condition": "state",
                    # The UUID will fail being resolved to en entity_id
                    "entity_id": "abcdabcdabcdabcdabcdabcdabcdabcd",
                    "state": "blah",
                },
                "actions": [],
            },
            "failed to setup conditions",
            "Unknown entity registry entry abcdabcdabcdabcdabcdabcdabcdabcd"
            " at 'conditions'. Got {'condition': 'state',"
            " 'entity_id': 'abcdabcdabcdabcdabcdabcdabcdabcd', 'state': 'blah'}",
            "validation_failed_conditions",
        ),
        (
            {
                "triggers": {"platform": "event", "event_type": "test_event"},
                "actions": {
                    "condition": "state",
                    # The UUID will fail being resolved to en entity_id
                    "entity_id": "abcdabcdabcdabcdabcdabcdabcdabcd",
                    "state": "blah",
                },
            },
            "failed to setup actions",
            "Unknown entity registry entry abcdabcdabcdabcdabcdabcdabcdabcd"
            " at 'actions'. Got {'condition': 'state',"
            " 'entity_id': 'abcdabcdabcdabcdabcdabcdabcdabcd', 'state': 'blah'}",
            "validation_failed_actions",
        ),
        (
            {
                "triggers": {"platform": "event", "event_type": "test_event"},
                "actions": {
                    "wait_for_trigger": [
                        {"platform": "event", "event_type": "valid"},
                        {"platform": "not_a_platform"},
                    ],
                },
            },
            "failed to setup actions",
            "Invalid trigger 'not_a_platform' specified"
            " at 'actions.wait_for_trigger[1]'. Got {'platform': 'not_a_platform'}",
            "validation_failed_actions",
        ),
        (
            # Errors in all sections, the issue is about the first one
            {
                "trigger": [
                    {"trigger": "event", "event_type": "test_event"},
                    {"trigger": "not_a_platform"},
                ],
                "conditions": [
                    {
                        "condition": "state",
                        "entity_id": "abcdabcdabcdabcdabcdabcdabcdabcd",
                        "state": "blah",
                    },
                ],
                "actions": [
                    {"delay": 1},
                    {
                        "device_id": "unknown_device",
                        "domain": "light",
                        "type": "turn_on",
                        "entity_id": "light.kitchen",
                    },
                    {"if": [{"condition": "not_a_platform"}], "then": []},
                ],
            },
            "failed to setup triggers",
            "Invalid trigger 'not_a_platform' specified at 'trigger[1]'."
            " Got {'trigger': 'not_a_platform'}\n"
            "Unknown entity registry entry abcdabcdabcdabcdabcdabcdabcdabcd"
            " at 'conditions[0]'. Got {'condition': 'state',"
            " 'entity_id': 'abcdabcdabcdabcdabcdabcdabcdabcd', 'state': 'blah'}\n"
            "Unknown device 'unknown_device' at 'actions[1]'."
            " Got {'device_id': 'unknown_device', 'domain': 'light',"
            " 'type': 'turn_on', 'entity_id': 'light.kitchen'}\n"
            'Invalid condition "not_a_platform" specified'
            " at 'actions[2].if[0]'. Got {'condition': 'not_a_platform'}",
            "validation_failed_triggers",
        ),
        (
            # Errors of the schema and of triggers and actions
            {
                "triggers": {"trigger": "not_a_platform"},
                "actions": [
                    {"not_an_action": 1},
                    {
                        "device_id": "unknown_device",
                        "domain": "light",
                        "type": "turn_on",
                        "entity_id": "light.kitchen",
                    },
                ],
            },
            "could not be validated",
            "Unable to determine action at 'actions[0]'. Got {'not_an_action': 1}\n"
            "Invalid trigger 'not_a_platform' specified at 'triggers'."
            " Got {'trigger': 'not_a_platform'}\n"
            "Unknown device 'unknown_device' at 'actions[1]'."
            " Got {'device_id': 'unknown_device', 'domain': 'light',"
            " 'type': 'turn_on', 'entity_id': 'light.kitchen'}",
            "validation_failed_schema",
        ),
        (
            # More errors than are listed
            {
                "triggers": [],
                "actions": [
                    {"delay": {"seconds": index}, "not_a_key": index}
                    for index in range(12)
                ],
            },
            "could not be validated",
            "".join(
                f"not a valid option at 'actions[{index}].not_a_key'. Got {index}\n"
                for index in range(10)
            )
            + "… and 2 more errors",
            "validation_failed_schema",
        ),
        (
            # A key and the key it is renamed to, no other error is reported
            {
                "trigger": {"trigger": "not_a_platform"},
                "triggers": {"trigger": "not_a_platform"},
                "actions": [{"not_an_action": 1}],
            },
            "could not be validated",
            "Cannot specify both 'trigger' and 'triggers'."
            " Please use 'triggers' only.. Got {'alias': 'bad_automation',"
            " 'trigger': {'trigger': 'not_a_platform'},"
            " 'triggers': {'trigger': 'not_a_platform'},"
            " 'actions': [{'not_an_action': 1}]}",
            "validation_failed_schema",
        ),
        (
            # The same for a key which is checked after another was renamed
            {
                "trigger": {"trigger": "not_a_platform"},
                "action": [{"not_an_action": 1}],
                "actions": [{"not_an_action": 1}],
            },
            "could not be validated",
            "Cannot specify both 'action' and 'actions'."
            " Please use 'actions' only.. Got {'alias': 'bad_automation',"
            " 'trigger': {'trigger': 'not_a_platform'},"
            " 'action': [{'not_an_action': 1}],"
            " 'actions': [{'not_an_action': 1}]}",
            "validation_failed_schema",
        ),
        (
            # The legacy key service is reported as it was written
            {
                "triggers": [],
                "actions": [
                    {"service": 5},
                    {"if": [], "then": [{"service": "not_a_service"}]},
                ],
            },
            "could not be validated",
            "Service 5 does not match format <domain>.<name> at"
            " 'actions[0].service'. Got 5\n"
            "Service not_a_service does not match format <domain>.<name> at"
            " 'actions[1].then[0].service'. Got 'not_a_service'",
            "validation_failed_schema",
        ),
        (
            # Old-style conditions with their fields in options
            {
                "triggers": [],
                "conditions": [
                    {"condition": "state", "options": {"state": "on"}},
                    {
                        "and": [
                            {
                                "condition": "numeric_state",
                                "options": {
                                    "entity_id": "sensor.test",
                                    "above": "invalid",
                                },
                            }
                        ]
                    },
                ],
                "actions": [
                    {
                        "if": [{"condition": "template", "options": {}}],
                        "then": [
                            {"condition": "time", "options": {"after": "invalid"}}
                        ],
                    }
                ],
            },
            "could not be validated",
            "required key not provided at 'conditions[0].options.entity_id'."
            " Got None\n"
            "expected float at 'conditions[1].and[0].options.above'. Got 'invalid'\n"
            "required key not provided at"
            " 'actions[0].if[0].options.value_template'. Got None\n"
            "Invalid time specified: invalid at"
            " 'actions[0].then[0].options.after'. Got 'invalid'",
            "validation_failed_schema",
        ),
        (
            # A null key, which YAML gives for `~:`, next to a renamed key
            {
                None: "oops",
                "trigger": {"trigger": "not_a_platform"},
                "actions": [],
            },
            "could not be validated",
            "not a valid option at '[None]'. Got 'oops'\n"
            "Invalid trigger 'not_a_platform' specified at 'trigger'."
            " Got {'trigger': 'not_a_platform'}",
            "validation_failed_schema",
        ),
    ],
)
async def test_automation_bad_config_validation(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    hass_admin_user: MockUser,
    broken_config: dict[str, Any],
    problem: str,
    details: str,
    issue: str,
) -> None:
    """Test bad automation configuration which can be detected during validation."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {"alias": "bad_automation", **broken_config},
                {
                    "alias": "good_automation",
                    "triggers": {"platform": "event", "event_type": "test_event"},
                    "actions": {
                        "action": "test.automation",
                        "entity_id": "hello.world",
                    },
                },
            ]
        },
    )

    # Check we get the expected error message and issue, with all errors
    assert _error_messages(caplog) == [
        f"Automation with alias 'bad_automation' {problem} and has been disabled:"
        f" {details}"
    ]
    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 1
    assert issues[0]["issue_id"] == f"automation.bad_automation_{issue}"
    assert issues[0]["translation_key"] == issue
    assert issues[0]["translation_placeholders"] == {
        "edit": "/config/automation/edit/None",
        "entity_id": "automation.bad_automation",
        "error": details,
        "name": "bad_automation",
    }

    # Make sure both automations are setup
    assert set(hass.states.async_entity_ids(DOMAIN)) == {
        "automation.bad_automation",
        "automation.good_automation",
    }
    # The automation failing validation should be unavailable
    assert hass.states.get("automation.bad_automation").state == STATE_UNAVAILABLE

    # Reloading the automation with fixed config should clear the issue
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            automation.DOMAIN: {
                "alias": "bad_automation",
                "trigger": {"platform": "event", "event_type": "test_event2"},
                "action": {
                    "action": "test.automation",
                    "data_template": {"event": "{{ trigger.event.event_type }}"},
                },
            }
        },
    ):
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.RELOAD,
            context=Context(user_id=hass_admin_user.id),
            blocking=True,
        )
    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 0


_FILE_AND_LINE_YAML_FILES = {
    "configuration.yaml": """\
homeassistant:
  packages:
    my_package:
      automation:
        - alias: in_package
          triggers:
            - trigger: event
              event_type: test_event
          actions:
            - not_an_action: 1

automation:
  - alias: two_sections
    triggers:
      - trigger: event
        event_type: test_event
      - trigger: not_a_platform
    conditions:
      - condition: or
        conditions:
          - condition: state
            entity_id: light.kitchen
            state: "on"
          - condition: not_a_condition
    actions:
      - delay: 1
      - choose:
          - conditions: []
            sequence:
              - delay: not_a_delay

  - alias: string_value
    triggers:
      - trigger: event
        event_type: "{{ broken"
    actions: []

  - !include included_automation.yaml

  - alias: blueprint_instance
    use_blueprint:
      path: bad_blueprint.yaml
      input:
        trigger_event: test_event
        a_delay: not_a_delay

  - alias: missing_key
    triggers:
      - trigger: event
    actions: []

  - alias: missing_section
    triggers:
      - trigger: event
        event_type: test_event

  - alias: blueprint_inputs
    use_blueprint:
      path: input_blueprint.yaml
      input:
        a_delay: -1
        an_action:
          dict: not allowed

  - alias: blueprint_key_conflict
    use_blueprint:
      path: input_blueprint.yaml
      input:
        a_delay: 1
        an_action: test.automation
    trigger:
      - trigger: event
        event_type: test_event
    triggers:
      - trigger: event
        event_type: test_event

  - alias: included_action
    triggers: []
    actions: !include bad_action.yaml

  - alias: blueprint_item
    use_blueprint:
      path: item_blueprint.yaml
""",
    "bad_action.yaml": """\
# An action
not_an_action: 1
""",
    "included_automation.yaml": """\
alias: included
trigger:
  trigger: event
  event_type: test_event
action:
  - delay: 1
  - not_an_action: 1
""",
    "blueprints/automation/bad_blueprint.yaml": """\
blueprint:
  name: Bad blueprint
  domain: automation
  input:
    trigger_event:
    a_delay:
triggers:
  - trigger: event
    event_type: !input trigger_event
actions:
  - delay: !input a_delay
  - not_an_action: 1
""",
    "blueprints/automation/input_blueprint.yaml": """\
blueprint:
  name: Input blueprint
  domain: automation
  input:
    a_delay:
    an_action:
    a_default:
      default: -1
triggers:
  - trigger: event
    event_type: test_event
actions:
  - delay: !input a_delay
  - action: !input an_action
  - delay: !input a_default
""",
    "blueprints/automation/item_blueprint.yaml": """\
blueprint:
  name: Item blueprint
  domain: automation
triggers:
  - trigger: event
    event_type: test_event
actions:
  - delay: 1
  - choose:
      - conditions: []
        sequence:
          - delay: 1
          - not_an_action: 1
""",
}


@pytest.mark.parametrize("hass_config_yaml_files", [_FILE_AND_LINE_YAML_FILES])
@pytest.mark.usefixtures("mock_hass_config_yaml")
async def test_automation_bad_config_validation_file_and_line(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the errors of a config loaded from YAML have the file and the line."""
    config = await async_hass_config_yaml(hass)
    assert await async_setup_component(hass, automation.DOMAIN, config)

    assert _error_messages(caplog) == snapshot(name="log")
    issues = await get_repairs(hass, hass_ws_client)
    assert {
        issue["issue_id"]: issue["translation_placeholders"]["error"]
        for issue in issues
    } == snapshot(name="issues")


_NOT_A_MAPPING_PARAMS = [
    pytest.param(None, "None", id="none"),
    pytest.param("abc", "'abc'", id="string"),
    pytest.param(["ab"], "['ab']", id="list_of_string"),
    pytest.param([1], "[1]", id="list_of_int"),
    pytest.param(5, "5", id="int"),
    pytest.param(True, "True", id="bool"),
]


@pytest.mark.parametrize(("broken_config", "got"), _NOT_A_MAPPING_PARAMS)
async def test_automation_config_not_a_mapping(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    broken_config: Any,
    got: str,
) -> None:
    """Test an automation which is not a mapping does not fail the others."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                broken_config,
                {
                    "alias": "good_automation",
                    "triggers": {"trigger": "event", "event_type": "test_event"},
                    "actions": [],
                },
            ]
        },
    )

    assert _error_messages(caplog) == [
        "Unnamed automation could not be validated and has been disabled:"
        f" expected a mapping. Got {got}"
    ]
    # It has no ID or alias to create an entity from
    assert await get_repairs(hass, hass_ws_client) == []
    assert hass.states.async_entity_ids(DOMAIN) == ["automation.good_automation"]
    assert hass.states.get("automation.good_automation").state == STATE_ON


@pytest.mark.parametrize(
    "hass_config_yaml_files",
    [
        {
            "configuration.yaml": """\
automation:
  -
  - abc
  - alias: good_automation
    triggers:
      - trigger: event
        event_type: test_event
    actions: []
"""
        }
    ],
)
@pytest.mark.usefixtures("mock_hass_config_yaml")
async def test_automation_empty_yaml_item(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an empty or string automation in YAML does not fail the others."""
    config = await async_hass_config_yaml(hass)
    assert await async_setup_component(hass, automation.DOMAIN, config)

    assert _error_messages(caplog) == [
        "Unnamed automation could not be validated and has been disabled:"
        " expected a mapping. Got None",
        "Unnamed automation could not be validated and has been disabled:"
        " expected a mapping (configuration.yaml, line 3). Got 'abc'",
    ]
    assert await get_repairs(hass, hass_ws_client) == []
    assert hass.states.async_entity_ids(DOMAIN) == ["automation.good_automation"]
    assert hass.states.get("automation.good_automation").state == STATE_ON


async def test_automation_valid_config_does_not_collect_errors(
    hass: HomeAssistant,
) -> None:
    """Test the errors of a config are only collected if it is not valid."""
    with patch(
        "homeassistant.components.automation.config._async_collect_errors",
        wraps=automation.config._async_collect_errors,
    ) as mock_collect_errors:
        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: [
                    {
                        "alias": "good_automation",
                        "triggers": {"trigger": "event", "event_type": "test_event"},
                        "conditions": {"condition": "template", "value_template": "1"},
                        "actions": {"action": "test.automation"},
                    },
                ]
            },
        )
        assert hass.states.get("automation.good_automation").state == STATE_ON
        mock_collect_errors.assert_not_called()

        with patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value={
                automation.DOMAIN: {"alias": "bad_automation", "triggers": []}
            },
        ):
            await hass.services.async_call(
                automation.DOMAIN, AutomationService.RELOAD, blocking=True
            )
        assert hass.states.get("automation.bad_automation").state == STATE_UNAVAILABLE
        mock_collect_errors.assert_called_once()


async def test_automation_trigger_validation_home_assistant_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test trigger validation raising HomeAssistantError doesn't crash."""
    with patch(
        "homeassistant.components.automation.config.async_validate_trigger_config",
        side_effect=HomeAssistantError("trigger validator went boom"),
    ):
        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: {
                    "alias": "bad_automation",
                    "triggers": {"platform": "event", "event_type": "test_event"},
                    "actions": [],
                }
            },
        )

    assert (
        "Automation with alias 'bad_automation' failed to setup triggers"
        " and has been disabled: trigger validator went boom"
    ) in caplog.text
    assert hass.states.get("automation.bad_automation").state == STATE_UNAVAILABLE


@pytest.fixture
def broken_items(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> dict[str, dict[str, str]]:
    """Mock an integration with validators raising an exception they must not raise.

    Return a trigger, condition or action for each validator.
    """
    validate = AsyncMock(side_effect=KeyError("subtype"))
    item_class = Mock(async_validate_complete_config=validate)
    mock_integration(hass, MockModule("test"))
    hass.config.components.add("test")
    mock_platform(
        hass,
        "test.trigger",
        Mock(
            spec=[
                "async_attach_trigger",
                "async_get_triggers",
                "async_validate_trigger_config",
            ],
            async_attach_trigger=AsyncMock(),
            async_get_triggers=AsyncMock(return_value={"new_style": item_class}),
            async_validate_trigger_config=validate,
        ),
    )
    mock_platform(
        hass,
        "test.condition",
        Mock(async_get_conditions=AsyncMock(return_value={"_": item_class})),
    )
    for platform, validator in (
        ("device_trigger", "async_validate_trigger_config"),
        ("device_condition", "async_validate_condition_config"),
        ("device_action", "async_validate_action_config"),
    ):
        mock_platform(
            hass, f"test.{platform}", Mock(spec=[validator], **{validator: validate})
        )

    config_entry = MockConfigEntry(domain="test")
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "device")}
    )
    device_item = {"domain": "test", "device_id": device.id}
    return {
        "device_trigger": {"trigger": "device", **device_item},
        "device_condition": {"condition": "device", **device_item},
        "device_action": device_item,
        "legacy_trigger": {"trigger": "test"},
        "trigger": {"trigger": "test.new_style"},
        "condition": {"condition": "test"},
    }


_GOOD_AUTOMATION = {
    "alias": "good_automation",
    "triggers": [{"trigger": "event", "event_type": "test_event"}],
    "actions": [{"action": "test.automation"}],
}


def _logged_exceptions(
    caplog: pytest.LogCaptureFixture,
) -> list[tuple[str, str, type[BaseException] | None]]:
    """Return the logger, the message and the class of each logged exception."""
    return [
        (record.name, record.getMessage(), record.exc_info[0])
        for record in caplog.records
        if record.exc_info
    ]


def _unexpected_error(key: str, item: dict[str, str]) -> str:
    """Return the error of an item whose validator raised an unexpected exception."""
    return (
        "Unexpected error during validation: KeyError('subtype')"
        f" at '{key}[0]'. Got {item}"
    )


async def _assert_only_bad_automation_is_disabled(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    calls: list[ServiceCall],
    key: str,
    error: str,
) -> None:
    """Assert the bad automation is disabled with the error, and the good one works."""
    assert (
        f"Automation with alias 'bad_automation' failed to setup {key} and has been"
        f" disabled: {error}"
    ) in _error_messages(caplog)
    assert hass.states.get("automation.bad_automation").state == STATE_UNAVAILABLE
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"automation.bad_automation_validation_failed_{key}"
    )
    assert issue.translation_placeholders["error"] == error

    assert hass.states.get("automation.good_automation").state == STATE_ON
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("key", "item_name"),
    [
        pytest.param("triggers", "device_trigger", id="device_trigger"),
        pytest.param("conditions", "device_condition", id="device_condition"),
        pytest.param("actions", "device_action", id="device_action"),
        pytest.param("triggers", "legacy_trigger", id="legacy_trigger"),
        pytest.param("triggers", "trigger", id="trigger"),
        pytest.param("conditions", "condition", id="condition"),
        pytest.param("actions", "condition", id="condition_action"),
    ],
)
async def test_automation_validator_unexpected_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    calls: list[ServiceCall],
    broken_items: dict[str, dict[str, str]],
    key: str,
    item_name: str,
) -> None:
    """Test a validator raising an unexpected exception only fails its automation."""
    item = broken_items[item_name]
    error = _unexpected_error(key, item)

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {**_GOOD_AUTOMATION, "alias": "bad_automation", key: [item]},
                _GOOD_AUTOMATION,
            ]
        },
    )

    await _assert_only_bad_automation_is_disabled(hass, caplog, calls, key, error)


async def test_reload_automation_validator_unexpected_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    calls: list[ServiceCall],
    broken_items: dict[str, dict[str, str]],
) -> None:
    """Test a validator raising an unexpected exception does not fail the reload."""
    item = broken_items["device_trigger"]
    error = _unexpected_error("triggers", item)
    assert await async_setup_component(hass, automation.DOMAIN, {})

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            automation.DOMAIN: [
                {**_GOOD_AUTOMATION, "alias": "bad_automation", "triggers": [item]},
                _GOOD_AUTOMATION,
            ]
        },
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )

    await _assert_only_bad_automation_is_disabled(
        hass, caplog, calls, "triggers", error
    )


@pytest.mark.parametrize(
    ("items", "logged_items"),
    [
        pytest.param(
            {"triggers": ["device_trigger", "device_trigger"]},
            [("trigger", "device_trigger"), ("trigger", "device_trigger")],
            id="trigger",
        ),
        pytest.param(
            {"conditions": ["condition", "condition"]},
            [("condition", "condition"), ("condition", "condition")],
            id="condition",
        ),
        pytest.param(
            {"actions": ["device_action", "device_action"]},
            [("action", "device_action"), ("action", "device_action")],
            id="action",
        ),
        pytest.param(
            {"triggers": ["missing_event_type", "legacy_trigger"]},
            [("trigger", "legacy_trigger")],
            id="after_schema_error",
        ),
        pytest.param(
            {"triggers": ["missing_event_type"], "conditions": ["condition"]},
            [("condition", "condition")],
            id="after_error_in_other_block",
        ),
    ],
)
async def test_automation_validator_unexpected_error_logged_once(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    broken_items: dict[str, dict[str, str]],
    items: dict[str, list[str]],
    logged_items: list[tuple[str, str]],
) -> None:
    """Test each unexpected exception is logged once each time the config is loaded."""
    known_items = {**broken_items, "missing_event_type": {"trigger": "event"}}
    config = {
        automation.DOMAIN: [
            {
                **_GOOD_AUTOMATION,
                "alias": "bad_automation",
                **{
                    key: [known_items[name] for name in names]
                    for key, names in items.items()
                },
            }
        ]
    }
    expected = [
        (
            "homeassistant.helpers.script",
            f"Unexpected error validating {item_kind}: {broken_items[name]}",
            KeyError,
        )
        for item_kind, name in logged_items
    ]

    assert await async_setup_component(hass, automation.DOMAIN, config)

    # The automation is validated again to collect all its errors
    assert _logged_exceptions(caplog) == expected

    caplog.clear()
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=config,
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )

    assert _logged_exceptions(caplog) == expected


async def test_automation_with_error_in_script(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test automation with an error in script."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert "Service not found" in caplog.text
    assert "Traceback" not in caplog.text

    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 1
    assert issues[0]["issue_id"] == "automation.hello_service_not_found_test.automation"


@pytest.mark.parametrize("ignored", [False, True])
async def test_automation_changed_entity_id_moves_service_not_found_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    ignored: bool,
) -> None:
    """Test service not found issues follow an entity_id change."""
    entry = entity_registry.async_get_or_create(
        "automation", "automation", "hello", suggested_object_id="hello"
    )
    entity_registry.async_get_or_create(
        "automation", "automation", "hello_2", suggested_object_id="hello_2"
    )
    # Left by a deleted automation which had the same entity_id
    deleted_issue_id = "automation.hello_service_not_found_test.other"
    ir.async_create_issue(
        hass,
        automation.DOMAIN,
        deleted_issue_id,
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="service_not_found",
        translation_placeholders={
            "service": "test.other",
            "entity_id": "automation.hello",
            "name": "Deleted",
            "edit": "/config/automation/edit/deleted",
        },
    )
    deleted_issue = issue_registry.async_get_issue(automation.DOMAIN, deleted_issue_id)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "id": "hello",
                    "alias": "Hello",
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "action": {"action": "test.automation"},
                },
                {
                    "id": "hello_2",
                    "alias": "Hello 2",
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "action": {"action": "test.automation"},
                },
            ]
        },
    )
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    old_issue_id = "automation.hello_service_not_found_test.automation"
    other_issue_id = "automation.hello_2_service_not_found_test.automation"
    assert issue_registry.async_get_issue(automation.DOMAIN, old_issue_id)
    other_issue = issue_registry.async_get_issue(automation.DOMAIN, other_issue_id)
    assert other_issue
    ir.async_ignore_issue(hass, automation.DOMAIN, old_issue_id, ignored)

    entity_registry.async_update_entity(
        entry.entity_id, new_entity_id="automation.renamed"
    )
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(automation.DOMAIN, old_issue_id) is None
    issue = issue_registry.async_get_issue(
        automation.DOMAIN, "automation.renamed_service_not_found_test.automation"
    )
    assert issue
    assert issue.is_persistent
    assert (issue.dismissed_version is not None) is ignored
    assert issue.translation_placeholders == {
        "service": "test.automation",
        "entity_id": "automation.renamed",
        "name": "Hello",
        "edit": "/config/automation/edit/hello",
    }
    # Another automation's issue is not moved, its id starts with the old entity_id
    assert (
        issue_registry.async_get_issue(automation.DOMAIN, other_issue_id) == other_issue
    )
    # A deleted automation's issue is not moved, it has the old entity_id
    assert (
        issue_registry.async_get_issue(automation.DOMAIN, deleted_issue_id)
        == deleted_issue
    )
    assert (
        issue_registry.async_get_issue(
            automation.DOMAIN, "automation.renamed_service_not_found_test.other"
        )
        is None
    )


@pytest.mark.parametrize("ignored", [False, True])
@pytest.mark.parametrize("destination_ignored", [False, True])
async def test_automation_changed_entity_id_moves_service_not_found_issue_onto_stale(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    ignored: bool,
    destination_ignored: bool,
) -> None:
    """Test a moved issue keeps its ignored state over a stale issue at its new id."""
    entry = entity_registry.async_get_or_create(
        "automation", "automation", "hello", suggested_object_id="hello"
    )
    new_issue_id = "automation.renamed_service_not_found_test.automation"
    # Left by a deleted automation which had the new entity_id
    ir.async_create_issue(
        hass,
        automation.DOMAIN,
        new_issue_id,
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="service_not_found",
        translation_placeholders={
            "service": "test.automation",
            "entity_id": "automation.renamed",
            "name": "Deleted",
            "edit": "/config/automation/edit/deleted",
        },
    )
    ir.async_ignore_issue(hass, automation.DOMAIN, new_issue_id, destination_ignored)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "hello",
                "alias": "Hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation"},
            }
        },
    )
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    old_issue_id = "automation.hello_service_not_found_test.automation"
    ir.async_ignore_issue(hass, automation.DOMAIN, old_issue_id, ignored)

    entity_registry.async_update_entity(
        entry.entity_id, new_entity_id="automation.renamed"
    )
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(automation.DOMAIN, old_issue_id) is None
    issue = issue_registry.async_get_issue(automation.DOMAIN, new_issue_id)
    assert issue
    assert (issue.dismissed_version is not None) is ignored
    assert issue.translation_placeholders == {
        "service": "test.automation",
        "entity_id": "automation.renamed",
        "name": "Hello",
        "edit": "/config/automation/edit/hello",
    }


async def test_automation_with_error_in_script_2(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test automation with an error in script."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": None, "entity_id": "hello.world"},
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert "string value is None" in caplog.text


@pytest.mark.parametrize(
    ("side_effect", "expected_error", "expect_traceback"),
    [
        (
            HomeAssistantError("boom"),
            "Error while executing automation automation.hello: boom",
            False,
        ),
        (
            probatio.Invalid("not valid"),
            "Error while executing automation automation.hello: not valid",
            False,
        ),
        (
            ValueError("unexpected"),
            "Unexpected error while executing automation automation.hello",
            True,
        ),
    ],
    ids=["home_assistant_error", "probatio_invalid", "unexpected_exception"],
)
async def test_automation_with_error_in_action_script(
    hass: HomeAssistant,
    calls: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
    hass_ws_client: WebSocketGenerator,
    side_effect: Exception,
    expected_error: str,
    expect_traceback: bool,
) -> None:
    """Test errors raised while running the action script are handled and traced."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "hello",
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation"},
            }
        },
    )

    with patch(
        "homeassistant.helpers.script.Script.async_run",
        side_effect=side_effect,
    ):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()

    assert len(calls) == 0
    assert expected_error in caplog.text
    # A HomeAssistantError/probatio error is logged without a traceback, an
    # unexpected error is logged with a traceback.
    assert ("Traceback" in caplog.text) is expect_traceback

    # The error is recorded on the automation trace.
    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "trace/list", "domain": "automation", "item_id": "hello"}
    )
    response = await client.receive_json()
    assert response["success"]
    traces = response["result"]
    assert len(traces) == 1
    assert traces[0]["error"] == str(side_effect)


@pytest.mark.parametrize(
    ("side_effect", "expected_error", "expect_traceback"),
    [
        (
            HomeAssistantError("boom"),
            "Error while checking conditions of automation automation.hello: boom",
            False,
        ),
        (
            probatio.Invalid("not valid"),
            "Error while checking conditions of automation automation.hello: not valid",
            False,
        ),
        (
            ValueError("unexpected"),
            "Unexpected error while checking conditions of automation automation.hello",
            True,
        ),
    ],
    ids=["home_assistant_error", "probatio_invalid", "unexpected_exception"],
)
async def test_automation_with_error_in_condition(
    hass: HomeAssistant,
    calls: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
    hass_ws_client: WebSocketGenerator,
    side_effect: Exception,
    expected_error: str,
    expect_traceback: bool,
) -> None:
    """Test errors raised while checking conditions are handled and traced."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "hello",
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "state",
                    "entity_id": "test.entity",
                    "state": "on",
                },
                "action": {"action": "test.automation"},
            }
        },
    )

    with patch(
        "homeassistant.helpers.condition.ConditionsChecker.async_check",
        side_effect=side_effect,
    ):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()

    # The action must not run when the condition check raises.
    assert len(calls) == 0
    assert expected_error in caplog.text
    # A HomeAssistantError/probatio error is logged without a traceback, an
    # unexpected error is logged with a traceback.
    assert ("Traceback" in caplog.text) is expect_traceback

    # The error is recorded on the automation trace.
    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "trace/list", "domain": "automation", "item_id": "hello"}
    )
    response = await client.receive_json()
    assert response["success"]
    traces = response["result"]
    assert len(traces) == 1
    assert traces[0]["error"] == str(side_effect)


async def test_automation_with_error_in_condition_continues_after_recovery(
    hass: HomeAssistant,
    calls: list[ServiceCall],
) -> None:
    """Test the automation still runs once the condition stops raising."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "state",
                    "entity_id": "test.entity",
                    "state": "on",
                },
                "action": {"action": "test.automation"},
            }
        },
    )
    hass.states.async_set("test.entity", "on")

    with patch(
        "homeassistant.helpers.condition.ConditionsChecker.async_check",
        side_effect=HomeAssistantError("boom"),
    ):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
    assert len(calls) == 0

    # Without the error, the condition passes and the action runs.
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_automation_restore_last_triggered_with_initial_state(
    hass: HomeAssistant,
) -> None:
    """Ensure last_triggered is restored, even when initial state is set."""
    time = dt_util.utcnow()

    mock_restore_cache(
        hass,
        (
            State("automation.hello", STATE_ON),
            State("automation.bye", STATE_ON, {"last_triggered": time}),
            State("automation.solong", STATE_OFF, {"last_triggered": time}),
        ),
    )

    config = {
        automation.DOMAIN: [
            {
                "alias": "hello",
                "initial_state": "off",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation"},
            },
            {
                "alias": "bye",
                "initial_state": "off",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation"},
            },
            {
                "alias": "solong",
                "initial_state": "on",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"action": "test.automation"},
            },
        ]
    }

    await async_setup_component(hass, automation.DOMAIN, config)

    state = hass.states.get("automation.hello")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes["last_triggered"] is None

    state = hass.states.get("automation.bye")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes["last_triggered"] == time

    state = hass.states.get("automation.solong")
    assert state
    assert state.state == STATE_ON
    assert state.attributes["last_triggered"] == time


async def test_extraction_functions_not_setup(hass: HomeAssistant) -> None:
    """Test extraction functions when automation is not setup."""
    assert automation.automations_with_area(hass, "area-in-both") == []
    assert automation.areas_in_automation(hass, "automation.test") == []
    assert automation.automations_with_blueprint(hass, "blabla.yaml") == []
    assert automation.blueprint_in_automation(hass, "automation.test") is None
    assert automation.automations_with_device(hass, "device-in-both") == []
    assert automation.devices_in_automation(hass, "automation.test") == []
    assert automation.automations_with_entity(hass, "light.in_both") == []
    assert automation.entities_in_automation(hass, "automation.test") == []
    assert automation.automations_with_floor(hass, "floor-in-both") == []
    assert automation.floors_in_automation(hass, "automation.test") == []
    assert automation.automations_with_label(hass, "label-in-both") == []
    assert automation.labels_in_automation(hass, "automation.test") == []


async def test_extraction_functions_unknown_automation(hass: HomeAssistant) -> None:
    """Test extraction functions for an unknown automation."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert automation.areas_in_automation(hass, "automation.unknown") == []
    assert automation.blueprint_in_automation(hass, "automation.unknown") is None
    assert automation.devices_in_automation(hass, "automation.unknown") == []
    assert automation.entities_in_automation(hass, "automation.unknown") == []
    assert automation.floors_in_automation(hass, "automation.unknown") == []
    assert automation.labels_in_automation(hass, "automation.unknown") == []


async def test_extraction_functions_unavailable_automation(hass: HomeAssistant) -> None:
    """Test extraction functions for an unknown automation."""
    entity_id = "automation.test1"
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: [
                {
                    "alias": "test1",
                }
            ]
        },
    )
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert automation.automations_with_area(hass, "area-in-both") == []
    assert automation.areas_in_automation(hass, entity_id) == []
    assert automation.automations_with_blueprint(hass, "blabla.yaml") == []
    assert automation.blueprint_in_automation(hass, entity_id) is None
    assert automation.automations_with_device(hass, "device-in-both") == []
    assert automation.devices_in_automation(hass, entity_id) == []
    assert automation.automations_with_entity(hass, "light.in_both") == []
    assert automation.entities_in_automation(hass, entity_id) == []
    assert automation.automations_with_floor(hass, "floor-in-both") == []
    assert automation.floors_in_automation(hass, entity_id) == []
    assert automation.automations_with_label(hass, "label-in-both") == []
    assert automation.labels_in_automation(hass, entity_id) == []


async def test_extraction_functions(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test extraction functions."""
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)

    condition_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:01")},
    )
    device_in_both = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:02")},
    )
    device_in_last = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:03")},
    )
    trigger_device_2 = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:04")},
    )

    await async_setup_component(hass, "homeassistant", {})
    await async_setup_component(hass, "calendar", {"calendar": {"platform": "demo"}})
    # Ensure the calendar entities are setup before attaching triggers
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: [
                {
                    "alias": "test1",
                    "triggers": [
                        {"trigger": "state", "entity_id": "sensor.trigger_state"},
                        {
                            "trigger": "numeric_state",
                            "entity_id": "sensor.trigger_numeric_state",
                            "above": 10,
                        },
                        {
                            "trigger": "calendar",
                            "entity_id": "calendar.trigger_calendar",
                            "event": "start",
                        },
                        {
                            "trigger": "event",
                            "event_type": "state_changed",
                            "event_data": {"entity_id": "sensor.trigger_event"},
                        },
                        # entity_id is a list of strings (not supported)
                        {
                            "trigger": "event",
                            "event_type": "state_changed",
                            "event_data": {"entity_id": ["sensor.trigger_event2"]},
                        },
                        # entity_id is not a valid entity ID
                        {
                            "trigger": "event",
                            "event_type": "state_changed",
                            "event_data": {"entity_id": "abc"},
                        },
                        # entity_id is not a string
                        {
                            "trigger": "event",
                            "event_type": "state_changed",
                            "event_data": {"entity_id": 123},
                        },
                    ],
                    "conditions": {
                        "condition": "state",
                        "entity_id": "light.condition_state",
                        "state": "on",
                    },
                    "actions": [
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.in_both"},
                        },
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.in_first"},
                        },
                        {
                            "domain": "light",
                            "device_id": device_in_both.id,
                            "entity_id": "light.bla",
                            "type": "turn_on",
                        },
                        {
                            "action": "test.test",
                            "target": {"area_id": "area-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"floor_id": "floor-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"label_id": "label-in-both"},
                        },
                    ],
                },
                {
                    "alias": "test2",
                    "triggers": [
                        {
                            "trigger": "device",
                            "domain": "light",
                            "type": "turned_on",
                            "entity_id": "light.trigger_2",
                            "device_id": trigger_device_2.id,
                        },
                        {
                            "trigger": "tag",
                            "tag_id": "1234",
                            "device_id": "device-trigger-tag1",
                        },
                        {
                            "trigger": "tag",
                            "tag_id": "1234",
                            "device_id": ["device-trigger-tag2", "device-trigger-tag3"],
                        },
                        {
                            "trigger": "event",
                            "event_type": "esphome.button_pressed",
                            "event_data": {"device_id": "device-trigger-event"},
                        },
                        # device_id is a list of strings (not supported)
                        {
                            "trigger": "event",
                            "event_type": "esphome.button_pressed",
                            "event_data": {"device_id": ["device-trigger-event2"]},
                        },
                        # device_id is not a string
                        {
                            "trigger": "event",
                            "event_type": "esphome.button_pressed",
                            "event_data": {"device_id": 123},
                        },
                    ],
                    "conditions": {
                        "condition": "device",
                        "device_id": condition_device.id,
                        "domain": "light",
                        "type": "is_on",
                        "entity_id": "light.bla",
                    },
                    "actions": [
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.in_both"},
                        },
                        {
                            "condition": "state",
                            "entity_id": "sensor.condition",
                            "state": "100",
                        },
                        {"scene": "scene.hello"},
                        {
                            "domain": "light",
                            "device_id": device_in_both.id,
                            "entity_id": "light.bla",
                            "type": "turn_on",
                        },
                        {
                            "domain": "light",
                            "device_id": device_in_last.id,
                            "entity_id": "light.bla",
                            "type": "turn_on",
                        },
                    ],
                },
                {
                    "alias": "test3",
                    "triggers": [
                        {
                            "trigger": "event",
                            "event_type": "esphome.button_pressed",
                            "event_data": {"area_id": "area-trigger-event"},
                        },
                        # area_id is a list of strings (not supported)
                        {
                            "trigger": "event",
                            "event_type": "esphome.button_pressed",
                            "event_data": {"area_id": ["area-trigger-event2"]},
                        },
                        # area_id is not a string
                        {
                            "trigger": "event",
                            "event_type": "esphome.button_pressed",
                            "event_data": {"area_id": 123},
                        },
                    ],
                    "conditions": {
                        "condition": "device",
                        "device_id": condition_device.id,
                        "domain": "light",
                        "type": "is_on",
                        "entity_id": "light.bla",
                    },
                    "actions": [
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.in_both"},
                        },
                        {
                            "condition": "state",
                            "entity_id": "sensor.condition",
                            "state": "100",
                        },
                        {"scene": "scene.hello"},
                        {
                            "action": "test.test",
                            "target": {"area_id": "area-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"area_id": "area-in-last"},
                        },
                        {
                            "action": "test.test",
                            "target": {"floor_id": "floor-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"floor_id": "floor-in-last"},
                        },
                        {
                            "action": "test.test",
                            "target": {"label_id": "label-in-both"},
                        },
                        {
                            "action": "test.test",
                            "target": {"label_id": "label-in-last"},
                        },
                    ],
                },
            ]
        },
    )

    assert set(automation.automations_with_entity(hass, "light.in_both")) == {
        "automation.test1",
        "automation.test2",
        "automation.test3",
    }
    assert set(automation.entities_in_automation(hass, "automation.test1")) == {
        "calendar.trigger_calendar",
        "sensor.trigger_state",
        "sensor.trigger_numeric_state",
        "sensor.trigger_event",
        "light.bla",
        "light.condition_state",
        "light.in_both",
        "light.in_first",
    }
    assert set(automation.automations_with_device(hass, device_in_both.id)) == {
        "automation.test1",
        "automation.test2",
    }
    assert set(automation.devices_in_automation(hass, "automation.test2")) == {
        trigger_device_2.id,
        condition_device.id,
        device_in_both.id,
        device_in_last.id,
        "device-trigger-event",
        "device-trigger-tag1",
        "device-trigger-tag2",
        "device-trigger-tag3",
    }
    assert set(automation.automations_with_area(hass, "area-in-both")) == {
        "automation.test1",
        "automation.test3",
    }
    assert set(automation.areas_in_automation(hass, "automation.test3")) == {
        "area-in-both",
        "area-in-last",
    }
    assert set(automation.automations_with_floor(hass, "floor-in-both")) == {
        "automation.test1",
        "automation.test3",
    }
    assert set(automation.floors_in_automation(hass, "automation.test3")) == {
        "floor-in-both",
        "floor-in-last",
    }
    assert set(automation.automations_with_label(hass, "label-in-both")) == {
        "automation.test1",
        "automation.test3",
    }
    assert set(automation.labels_in_automation(hass, "automation.test3")) == {
        "label-in-both",
        "label-in-last",
    }
    assert automation.blueprint_in_automation(hass, "automation.test3") is None


async def test_extraction_functions_with_trigger_targets(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test extraction functions with targets in triggers.

    This test verifies that targets specified in trigger configurations
    (using new-style triggers that support target) are properly extracted for
    entity, device, area, floor, and label references.
    """
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)

    trigger_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:01")},
    )

    await async_setup_component(hass, "homeassistant", {})
    await async_setup_component(
        hass, "scene", {"scene": {"name": "test", "entities": {}}}
    )
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: [
                {
                    "alias": "test1",
                    "triggers": [
                        # Single entity_id in target
                        {
                            "trigger": "scene.activated",
                            "target": {"entity_id": "scene.target_entity"},
                        },
                        # Multiple entity_ids in target
                        {
                            "trigger": "scene.activated",
                            "target": {
                                "entity_id": [
                                    "scene.target_entity_list1",
                                    "scene.target_entity_list2",
                                ]
                            },
                        },
                        # Single device_id in target
                        {
                            "trigger": "scene.activated",
                            "target": {"device_id": trigger_device.id},
                        },
                        # Multiple device_ids in target
                        {
                            "trigger": "scene.activated",
                            "target": {
                                "device_id": [
                                    "target-device-1",
                                    "target-device-2",
                                ]
                            },
                        },
                        # Single area_id in target
                        {
                            "trigger": "scene.activated",
                            "target": {"area_id": "area-target-single"},
                        },
                        # Multiple area_ids in target
                        {
                            "trigger": "scene.activated",
                            "target": {"area_id": ["area-target-1", "area-target-2"]},
                        },
                        # Single floor_id in target
                        {
                            "trigger": "scene.activated",
                            "target": {"floor_id": "floor-target-single"},
                        },
                        # Multiple floor_ids in target
                        {
                            "trigger": "scene.activated",
                            "target": {
                                "floor_id": ["floor-target-1", "floor-target-2"]
                            },
                        },
                        # Single label_id in target
                        {
                            "trigger": "scene.activated",
                            "target": {"label_id": "label-target-single"},
                        },
                        # Multiple label_ids in target
                        {
                            "trigger": "scene.activated",
                            "target": {
                                "label_id": ["label-target-1", "label-target-2"]
                            },
                        },
                        # Combined targets
                        {
                            "trigger": "scene.activated",
                            "target": {
                                "entity_id": "scene.combined_entity",
                                "device_id": "combined-device",
                                "area_id": "combined-area",
                                "floor_id": "combined-floor",
                                "label_id": "combined-label",
                            },
                        },
                        # Exclude block in target
                        {
                            "trigger": "scene.activated",
                            "target": {
                                "area_id": "combined-area",
                                "exclude": {
                                    "entity_id": "scene.excluded_entity",
                                    "device_id": "excluded-device",
                                    "area_id": "excluded-area",
                                    "floor_id": "excluded-floor",
                                    "label_id": "excluded-label",
                                },
                            },
                        },
                    ],
                    "conditions": [],
                    "actions": [
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.action_entity"},
                        },
                        {
                            "action": "test.script",
                            "target": {
                                "area_id": "combined-area",
                                "exclude": {
                                    "entity_id": "light.action_excluded_entity",
                                    "device_id": "action-excluded-device",
                                    "area_id": "action-excluded-area",
                                    "floor_id": "action-excluded-floor",
                                    "label_id": "action-excluded-label",
                                },
                            },
                        },
                    ],
                },
            ]
        },
    )

    # Test entity extraction from trigger targets
    assert set(automation.entities_in_automation(hass, "automation.test1")) == {
        "scene.target_entity",
        "scene.target_entity_list1",
        "scene.target_entity_list2",
        "scene.combined_entity",
        "scene.excluded_entity",
        "light.action_entity",
        "light.action_excluded_entity",
    }

    # Test device extraction from trigger targets
    assert set(automation.devices_in_automation(hass, "automation.test1")) == {
        trigger_device.id,
        "target-device-1",
        "target-device-2",
        "combined-device",
        "excluded-device",
        "action-excluded-device",
    }

    # Test area extraction from trigger targets
    assert set(automation.areas_in_automation(hass, "automation.test1")) == {
        "area-target-single",
        "area-target-1",
        "area-target-2",
        "combined-area",
        "excluded-area",
        "action-excluded-area",
    }

    # Test floor extraction from trigger targets
    assert set(automation.floors_in_automation(hass, "automation.test1")) == {
        "floor-target-single",
        "floor-target-1",
        "floor-target-2",
        "combined-floor",
        "excluded-floor",
        "action-excluded-floor",
    }

    # Test label extraction from trigger targets
    assert set(automation.labels_in_automation(hass, "automation.test1")) == {
        "label-target-single",
        "label-target-1",
        "label-target-2",
        "combined-label",
        "excluded-label",
        "action-excluded-label",
    }

    # Test automations_with_* functions
    assert set(automation.automations_with_entity(hass, "scene.target_entity")) == {
        "automation.test1"
    }
    assert set(automation.automations_with_device(hass, trigger_device.id)) == {
        "automation.test1"
    }
    assert set(automation.automations_with_area(hass, "area-target-single")) == {
        "automation.test1"
    }
    assert set(automation.automations_with_floor(hass, "floor-target-single")) == {
        "automation.test1"
    }
    assert set(automation.automations_with_label(hass, "label-target-single")) == {
        "automation.test1"
    }


async def test_extraction_functions_with_condition_targets(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test extraction functions with targets in conditions."""
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)

    condition_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:02")},
    )

    await async_setup_component(hass, "homeassistant", {})
    await async_setup_component(hass, "light", {"light": {"platform": "demo"}})
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: [
                {
                    "alias": "test1",
                    "triggers": [
                        {"trigger": "state", "entity_id": "sensor.trigger_state"},
                    ],
                    "conditions": [
                        # Single entity_id in target
                        {
                            "condition": "light.is_on",
                            "target": {"entity_id": "light.condition_entity"},
                            "options": {"behavior": "any"},
                        },
                        # Multiple entity_ids in target
                        {
                            "condition": "light.is_on",
                            "target": {
                                "entity_id": [
                                    "light.condition_entity_list1",
                                    "light.condition_entity_list2",
                                ]
                            },
                            "options": {"behavior": "any"},
                        },
                        # Single device_id in target
                        {
                            "condition": "light.is_on",
                            "target": {"device_id": condition_device.id},
                            "options": {"behavior": "any"},
                        },
                        # Multiple device_ids in target
                        {
                            "condition": "light.is_on",
                            "target": {
                                "device_id": [
                                    "target-device-1",
                                    "target-device-2",
                                ]
                            },
                            "options": {"behavior": "any"},
                        },
                        # Single area_id in target
                        {
                            "condition": "light.is_on",
                            "target": {"area_id": "area-condition-single"},
                            "options": {"behavior": "any"},
                        },
                        # Multiple area_ids in target
                        {
                            "condition": "light.is_on",
                            "target": {
                                "area_id": ["area-condition-1", "area-condition-2"]
                            },
                            "options": {"behavior": "any"},
                        },
                        # Single floor_id in target
                        {
                            "condition": "light.is_on",
                            "target": {"floor_id": "floor-condition-single"},
                            "options": {"behavior": "any"},
                        },
                        # Multiple floor_ids in target
                        {
                            "condition": "light.is_on",
                            "target": {
                                "floor_id": ["floor-condition-1", "floor-condition-2"]
                            },
                            "options": {"behavior": "any"},
                        },
                        # Single label_id in target
                        {
                            "condition": "light.is_on",
                            "target": {"label_id": "label-condition-single"},
                            "options": {"behavior": "any"},
                        },
                        # Multiple label_ids in target
                        {
                            "condition": "light.is_on",
                            "target": {
                                "label_id": ["label-condition-1", "label-condition-2"]
                            },
                            "options": {"behavior": "any"},
                        },
                        # Combined targets
                        {
                            "condition": "light.is_on",
                            "target": {
                                "entity_id": "light.combined_entity",
                                "device_id": "combined-device",
                                "area_id": "combined-area",
                                "floor_id": "combined-floor",
                                "label_id": "combined-label",
                            },
                            "options": {"behavior": "any"},
                        },
                        # Exclude block in target
                        {
                            "condition": "light.is_on",
                            "target": {
                                "area_id": "combined-area",
                                "exclude": {
                                    "entity_id": "light.excluded_entity",
                                    "device_id": "excluded-device",
                                    "area_id": "excluded-area",
                                    "floor_id": "excluded-floor",
                                    "label_id": "excluded-label",
                                },
                            },
                            "options": {"behavior": "any"},
                        },
                    ],
                    "actions": [
                        {
                            "action": "test.script",
                            "data": {"entity_id": "light.action_entity"},
                        },
                    ],
                },
            ]
        },
    )

    # Test entity extraction from condition targets
    assert set(automation.entities_in_automation(hass, "automation.test1")) == {
        "sensor.trigger_state",
        "light.condition_entity",
        "light.condition_entity_list1",
        "light.condition_entity_list2",
        "light.combined_entity",
        "light.excluded_entity",
        "light.action_entity",
    }

    # Test device extraction from condition targets
    assert set(automation.devices_in_automation(hass, "automation.test1")) == {
        condition_device.id,
        "target-device-1",
        "target-device-2",
        "combined-device",
        "excluded-device",
    }

    # Test area extraction from condition targets
    assert set(automation.areas_in_automation(hass, "automation.test1")) == {
        "area-condition-single",
        "area-condition-1",
        "area-condition-2",
        "combined-area",
        "excluded-area",
    }

    # Test floor extraction from condition targets
    assert set(automation.floors_in_automation(hass, "automation.test1")) == {
        "floor-condition-single",
        "floor-condition-1",
        "floor-condition-2",
        "combined-floor",
        "excluded-floor",
    }

    # Test label extraction from condition targets
    assert set(automation.labels_in_automation(hass, "automation.test1")) == {
        "label-condition-single",
        "label-condition-1",
        "label-condition-2",
        "combined-label",
        "excluded-label",
    }

    # Test automations_with_* functions
    assert set(automation.automations_with_entity(hass, "light.condition_entity")) == {
        "automation.test1"
    }
    assert set(automation.automations_with_device(hass, condition_device.id)) == {
        "automation.test1"
    }
    assert set(automation.automations_with_area(hass, "area-condition-single")) == {
        "automation.test1"
    }
    assert set(automation.automations_with_floor(hass, "floor-condition-single")) == {
        "automation.test1"
    }
    assert set(automation.automations_with_label(hass, "label-condition-single")) == {
        "automation.test1"
    }


async def test_logbook_humanify_automation_triggered_event(hass: HomeAssistant) -> None:
    """Test humanifying Automation Trigger event."""
    mock_recorder_loaded(hass)
    await async_setup_component(hass, automation.DOMAIN, {})
    await async_setup_component(hass, "logbook", {})
    await hass.async_block_till_done()

    event1, event2 = mock_humanify(
        hass,
        [
            MockRow(
                EVENT_AUTOMATION_TRIGGERED,
                {ATTR_ENTITY_ID: "automation.hello", ATTR_NAME: "Hello Automation"},
            ),
            MockRow(
                EVENT_AUTOMATION_TRIGGERED,
                {
                    ATTR_ENTITY_ID: "automation.bye",
                    ATTR_NAME: "Bye Automation",
                    ATTR_SOURCE: "source of trigger",
                },
            ),
        ],
    )

    assert event1["name"] == "Hello Automation"
    assert event1["domain"] == "automation"
    assert event1["message"] == "triggered"
    assert event1["entity_id"] == "automation.hello"

    assert event2["name"] == "Bye Automation"
    assert event2["domain"] == "automation"
    assert event2["message"] == "triggered by source of trigger"
    assert event2["entity_id"] == "automation.bye"


async def test_automation_variables(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test automation variables."""
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "variables": {
                        "test_var": "defined_in_config",
                        "event_type": "{{ trigger.event.event_type }}",
                        "this_variables": "{{this.entity_id}}",
                    },
                    "triggers": {"trigger": "event", "event_type": "test_event"},
                    "actions": {
                        "action": "test.automation",
                        "data": {
                            "value": "{{ test_var }}",
                            "event_type": "{{ event_type }}",
                            "this_template": "{{this.entity_id}}",
                            "this_variables": "{{this_variables}}",
                        },
                    },
                },
                {
                    "variables": {
                        "test_var": "defined_in_config",
                    },
                    "trigger": {"trigger": "event", "event_type": "test_event_2"},
                    "conditions": {
                        "condition": "template",
                        "value_template": "{{ trigger.event.data.pass_condition }}",
                    },
                    "actions": {
                        "action": "test.automation",
                    },
                },
                {
                    "variables": {
                        "test_var": "{{ trigger.event.data.break + 1 }}",
                    },
                    "triggers": {"trigger": "event", "event_type": "test_event_3"},
                    "actions": {
                        "action": "test.automation",
                    },
                },
            ]
        },
    )
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].data["value"] == "defined_in_config"
    assert calls[0].data["event_type"] == "test_event"
    # Verify this available to all templates
    assert calls[0].data.get("this_template") == "automation.automation_0"
    # Verify this available during variables rendering
    assert calls[0].data.get("this_variables") == "automation.automation_0"
    assert "Error rendering variables" not in caplog.text

    hass.bus.async_fire("test_event_2")
    await hass.async_block_till_done()
    assert len(calls) == 1

    hass.bus.async_fire("test_event_2", {"pass_condition": True})
    await hass.async_block_till_done()
    assert len(calls) == 2

    assert "Error rendering variables" not in caplog.text
    hass.bus.async_fire("test_event_3")
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert "Error rendering variables" in caplog.text

    hass.bus.async_fire("test_event_3", {"break": 0})
    await hass.async_block_till_done()
    assert len(calls) == 3


async def test_automation_trigger_variables(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test automation trigger variables."""
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "variables": {
                        "event_type": "{{ trigger.event.event_type }}",
                    },
                    "trigger_variables": {
                        "test_var": "defined_in_config",
                    },
                    "trigger": {"trigger": "event", "event_type": "test_event"},
                    "action": {
                        "action": "test.automation",
                        "data": {
                            "value": "{{ test_var }}",
                            "event_type": "{{ event_type }}",
                        },
                    },
                },
                {
                    "variables": {
                        "event_type": "{{ trigger.event.event_type }}",
                        "test_var": "overridden_in_config",
                    },
                    "trigger_variables": {
                        "test_var": "defined_in_config",
                        "this_trigger_variables": "{{this.entity_id}}",
                    },
                    "trigger": {"trigger": "event", "event_type": "test_event_2"},
                    "action": {
                        "action": "test.automation",
                        "data": {
                            "value": "{{ test_var }}",
                            "event_type": "{{ event_type }}",
                            "this_template": "{{this.entity_id}}",
                            "this_trigger_variables": "{{this_trigger_variables}}",
                        },
                    },
                },
            ]
        },
    )
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].data["value"] == "defined_in_config"
    assert calls[0].data["event_type"] == "test_event"

    hass.bus.async_fire("test_event_2")
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert calls[1].data["value"] == "overridden_in_config"
    assert calls[1].data["event_type"] == "test_event_2"
    # Verify this available to all templates
    assert calls[1].data.get("this_template") == "automation.automation_1"
    # Verify this available during trigger variables rendering
    assert calls[1].data.get("this_trigger_variables") == "automation.automation_1"
    assert "Error rendering variables" not in caplog.text


async def test_automation_bad_trigger_variables(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test automation trigger variables accessing hass is rejected."""
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger_variables": {
                        "test_var": "{{ states('foo.bar') }}",
                    },
                    "trigger": {"trigger": "event", "event_type": "test_event"},
                    "action": {
                        "action": "test.automation",
                    },
                },
            ]
        },
    )
    hass.bus.async_fire("test_event")
    assert "Use of 'states' is not supported in limited templates" in caplog.text

    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_automation_this_var_always(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test automation always has reference to this, even without variables."""
    calls = async_mock_service(hass, "test", "automation")

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {"trigger": "event", "event_type": "test_event"},
                    "action": {
                        "action": "test.automation",
                        "data": {
                            "this_template": "{{this.entity_id}}",
                        },
                    },
                },
            ]
        },
    )
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    # Verify this available to all templates
    assert calls[0].data.get("this_template") == "automation.automation_0"
    assert "Error rendering variables" not in caplog.text


async def test_blueprint_automation(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test blueprint automation."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "automation": {
                "use_blueprint": {
                    "path": "test_event_service.yaml",
                    "input": {
                        "trigger_event": "blueprint_event",
                        "service_to_call": "test.automation",
                        "a_number": 5,
                    },
                }
            }
        },
    )
    hass.bus.async_fire("blueprint_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert automation.entities_in_automation(hass, "automation.automation_0") == [
        "light.kitchen"
    ]
    assert (
        automation.blueprint_in_automation(hass, "automation.automation_0")
        == "test_event_service.yaml"
    )
    assert automation.automations_with_blueprint(hass, "test_event_service.yaml") == [
        "automation.automation_0"
    ]


async def test_blueprint_automation_legacy_schema(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test blueprint automation where the blueprint is using legacy schema."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "automation": {
                "use_blueprint": {
                    "path": "test_event_service_legacy_schema.yaml",
                    "input": {
                        "trigger_event": "blueprint_event",
                        "service_to_call": "test.automation",
                        "a_number": 5,
                    },
                }
            }
        },
    )
    hass.bus.async_fire("blueprint_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert automation.entities_in_automation(hass, "automation.automation_0") == [
        "light.kitchen"
    ]
    assert (
        automation.blueprint_in_automation(hass, "automation.automation_0")
        == "test_event_service_legacy_schema.yaml"
    )
    assert automation.automations_with_blueprint(
        hass, "test_event_service_legacy_schema.yaml"
    ) == ["automation.automation_0"]


@pytest.mark.parametrize(
    ("blueprint", "override"),
    [
        # Override a blueprint with modern schema with legacy schema
        (
            "test_event_service.yaml",
            {"trigger": {"platform": "event", "event_type": "override"}},
        ),
        # Override a blueprint with modern schema with modern schema
        (
            "test_event_service.yaml",
            {"triggers": {"platform": "event", "event_type": "override"}},
        ),
        # Override a blueprint with legacy schema with legacy schema
        (
            "test_event_service_legacy_schema.yaml",
            {"trigger": {"platform": "event", "event_type": "override"}},
        ),
        # Override a blueprint with legacy schema with modern schema
        (
            "test_event_service_legacy_schema.yaml",
            {"triggers": {"platform": "event", "event_type": "override"}},
        ),
    ],
)
async def test_blueprint_automation_override(
    hass: HomeAssistant, calls: list[ServiceCall], blueprint: str, override: dict
) -> None:
    """Test blueprint automation where the automation config overrides the blueprint."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "automation": {
                "use_blueprint": {
                    "path": blueprint,
                    "input": {
                        "trigger_event": "blueprint_event",
                        "service_to_call": "test.automation",
                        "a_number": 5,
                    },
                },
            }
            | override
        },
    )

    hass.bus.async_fire("blueprint_event")
    await hass.async_block_till_done()
    assert len(calls) == 0

    hass.bus.async_fire("override")
    await hass.async_block_till_done()
    assert len(calls) == 1

    assert automation.entities_in_automation(hass, "automation.automation_0") == [
        "light.kitchen"
    ]
    assert (
        automation.blueprint_in_automation(hass, "automation.automation_0") == blueprint
    )
    assert automation.automations_with_blueprint(hass, blueprint) == [
        "automation.automation_0"
    ]


@pytest.mark.parametrize(
    ("blueprint_inputs", "problem", "details"),
    [
        (
            # No input
            {},
            "Failed to generate automation from blueprint",
            "Missing input a_number, service_to_call, trigger_event",
        ),
        (
            # Missing input
            {"trigger_event": "blueprint_event", "a_number": 5},
            "Failed to generate automation from blueprint",
            "Missing input service_to_call",
        ),
        (
            # Wrong input
            {
                "trigger_event": "blueprint_event",
                "service_to_call": {"dict": "not allowed"},
                "a_number": 5,
            },
            "Blueprint 'Call service based on event' generated invalid automation"
            " with inputs {'trigger_event': 'blueprint_event',"
            " 'service_to_call': {'dict': 'not allowed'}, 'a_number': 5}",
            "value should be a string at 'actions.service'"
            " (blueprints/automation/test_event_service.yaml, line 19)."
            " Got {'dict': 'not allowed'}",
        ),
        (
            # Wrong inputs, used in triggers and actions
            {
                "trigger_event": {"dict": "not allowed"},
                "service_to_call": {"dict": "not allowed"},
                "a_number": 5,
            },
            "Blueprint 'Call service based on event' generated invalid automation"
            " with inputs {'trigger_event': {'dict': 'not allowed'},"
            " 'service_to_call': {'dict': 'not allowed'}, 'a_number': 5}",
            "value should be a string at 'actions.service'"
            " (blueprints/automation/test_event_service.yaml, line 19)."
            " Got {'dict': 'not allowed'}\n"
            "template value should be a string at 'triggers.event_type[0]'"
            " (blueprints/automation/test_event_service.yaml, line 17). Got None",
        ),
    ],
)
async def test_blueprint_automation_bad_config(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    blueprint_inputs: dict[str, Any],
    problem: str,
    details: str,
) -> None:
    """Test blueprint automation with bad inputs."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "automation": {
                "use_blueprint": {
                    "path": "test_event_service.yaml",
                    "input": blueprint_inputs,
                }
            }
        },
    )
    assert _error_messages(caplog) == [f"{problem}: {details}"]

    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 1
    issue = "validation_failed_blueprint"
    assert issues[0]["issue_id"] == f"automation.automation_0_{issue}"
    assert issues[0]["translation_key"] == issue
    assert issues[0]["translation_placeholders"] == {
        "edit": "/config/automation/edit/None",
        "entity_id": "automation.automation_0",
        "error": details,
        "name": "automation 0",
    }

    # The automation is broken, but still listed under its blueprint
    assert automation.automations_with_blueprint(hass, "test_event_service.yaml") == [
        "automation.automation_0"
    ]


@pytest.mark.parametrize(
    "conflicting_config",
    [
        pytest.param(
            {
                "trigger": {"trigger": "event", "event_type": "test_event"},
                "triggers": {"trigger": "event", "event_type": "test_event"},
            },
            id="trigger_and_triggers",
        ),
        pytest.param(
            {
                "condition": {"condition": "template", "value_template": "1"},
                "conditions": {"condition": "template", "value_template": "1"},
            },
            id="condition_and_conditions",
        ),
        pytest.param(
            {
                "action": {"action": "test.automation"},
                "actions": {"action": "test.automation"},
            },
            id="action_and_actions",
        ),
    ],
)
async def test_blueprint_automation_key_conflict(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    snapshot: SnapshotAssertion,
    conflicting_config: dict[str, Any],
) -> None:
    """Test blueprint automation with both a key and the key it is renamed to."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "automation": [
                {
                    "alias": "bad_automation",
                    "use_blueprint": {
                        "path": "test_event_service.yaml",
                        "input": {
                            "trigger_event": "blueprint_event",
                            "service_to_call": "test.automation",
                            "a_number": 5,
                        },
                    },
                    **conflicting_config,
                },
                {
                    "alias": "good_automation",
                    "triggers": {"trigger": "event", "event_type": "test_event"},
                    "actions": {"action": "test.automation"},
                },
            ]
        },
    )
    assert _error_messages(caplog) == snapshot(name="log")

    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 1
    issue = "validation_failed_blueprint"
    assert issues[0]["issue_id"] == f"automation.bad_automation_{issue}"
    assert issues[0]["translation_key"] == issue
    assert issues[0]["translation_placeholders"] == snapshot(name="issue")

    assert set(hass.states.async_entity_ids(DOMAIN)) == {
        "automation.bad_automation",
        "automation.good_automation",
    }
    assert hass.states.get("automation.bad_automation").state == STATE_UNAVAILABLE
    assert hass.states.get("automation.good_automation").state == STATE_ON

    # The automation is broken, but still listed under its blueprint
    assert automation.automations_with_blueprint(hass, "test_event_service.yaml") == [
        "automation.bad_automation"
    ]


async def test_blueprint_automation_fails_substitution(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test blueprint automation with bad inputs."""
    with patch(
        "homeassistant.components.blueprint.models.BlueprintInputs.async_substitute",
        side_effect=yaml_util.UndefinedSubstitution("blah"),
    ):
        assert await async_setup_component(
            hass,
            DOMAIN,
            {
                "automation": {
                    "use_blueprint": {
                        "path": "test_event_service.yaml",
                        "input": {
                            "trigger_event": "test_event",
                            "service_to_call": "test.automation",
                            "a_number": 5,
                        },
                    }
                }
            },
        )
    assert (
        "Blueprint 'Call service based on event' failed to generate automation with"
        " inputs {'trigger_event': 'test_event', 'service_to_call': 'test.automation',"
        " 'a_number': 5}: No substitution found for input blah"
    ) in caplog.text

    issues = await get_repairs(hass, hass_ws_client)
    assert len(issues) == 1
    issue = "validation_failed_blueprint"
    assert issues[0]["issue_id"] == f"automation.automation_0_{issue}"
    assert issues[0]["translation_key"] == issue
    assert issues[0]["translation_placeholders"] == {
        "edit": "/config/automation/edit/None",
        "entity_id": "automation.automation_0",
        "error": "No substitution found for input blah",
        "name": "automation 0",
    }


async def test_trigger_service(hass: HomeAssistant, calls: list[ServiceCall]) -> None:
    """Test the automation trigger service."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"trigger": "event", "event_type": "test_event"},
                "action": {
                    "action": "test.automation",
                    "data_template": {"trigger": "{{ trigger }}"},
                },
            }
        },
    )
    context = Context()
    await hass.services.async_call(
        DOMAIN,
        AutomationService.TRIGGER,
        {"entity_id": "automation.hello"},
        blocking=True,
        context=context,
    )

    assert len(calls) == 1
    assert calls[0].data.get("trigger") == {"platform": None}
    assert calls[0].context.parent_id is context.id


async def test_trigger_condition_implicit_id(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test triggers."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": [
                    {"trigger": "event", "event_type": "test_event1"},
                    {"trigger": "event", "event_type": "test_event2"},
                    {"trigger": "event", "event_type": "test_event3"},
                ],
                "action": {
                    "choose": [
                        {
                            "conditions": {"condition": "trigger", "id": [0, "2"]},
                            "sequence": {
                                "action": "test.automation",
                                "data": {"param": "one"},
                            },
                        },
                        {
                            "conditions": {"condition": "trigger", "id": "1"},
                            "sequence": {
                                "action": "test.automation",
                                "data": {"param": "two"},
                            },
                        },
                    ]
                },
            }
        },
    )

    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[-1].data.get("param") == "one"

    hass.bus.async_fire("test_event2")
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert calls[-1].data.get("param") == "two"

    hass.bus.async_fire("test_event3")
    await hass.async_block_till_done()
    assert len(calls) == 3
    assert calls[-1].data.get("param") == "one"


async def test_trigger_condition_explicit_id(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test triggers."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": [
                    {"trigger": "event", "event_type": "test_event1", "id": "one"},
                    {"trigger": "event", "event_type": "test_event2", "id": "two"},
                ],
                "action": {
                    "choose": [
                        {
                            "conditions": {"condition": "trigger", "id": "one"},
                            "sequence": {
                                "action": "test.automation",
                                "data": {"param": "one"},
                            },
                        },
                        {
                            "conditions": {"condition": "trigger", "id": "two"},
                            "sequence": {
                                "action": "test.automation",
                                "data": {"param": "two"},
                            },
                        },
                    ]
                },
            }
        },
    )

    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[-1].data.get("param") == "one"

    hass.bus.async_fire("test_event2")
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert calls[-1].data.get("param") == "two"


@pytest.mark.parametrize(
    ("automation_mode", "automation_runs"),
    [
        (SCRIPT_MODE_PARALLEL, 2),
        (SCRIPT_MODE_QUEUED, 2),
        (SCRIPT_MODE_RESTART, 2),
        (SCRIPT_MODE_SINGLE, 1),
    ],
)
@pytest.mark.parametrize(
    ("script_mode", "script_warning_msg"),
    [
        (SCRIPT_MODE_PARALLEL, "script1: Maximum number of runs exceeded"),
        (SCRIPT_MODE_QUEUED, "script1: Disallowed recursion detected"),
        (SCRIPT_MODE_RESTART, "script1: Disallowed recursion detected"),
        (SCRIPT_MODE_SINGLE, "script1: Already running"),
    ],
)
@pytest.mark.parametrize("wait_for_stop_scripts_after_shutdown", [True])
async def test_recursive_automation_starting_script(
    hass: HomeAssistant,
    automation_mode,
    automation_runs,
    script_mode,
    script_warning_msg,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test starting automations does not interfere with script deadlock prevention."""

    # Fail if additional script modes are added to
    # make sure we cover all script modes in tests
    assert [
        SCRIPT_MODE_PARALLEL,
        SCRIPT_MODE_QUEUED,
        SCRIPT_MODE_RESTART,
        SCRIPT_MODE_SINGLE,
    ] == SCRIPT_MODE_CHOICES

    stop_scripts_at_shutdown_called = asyncio.Event()
    real_stop_scripts_at_shutdown = _async_stop_scripts_at_shutdown

    async def mock_stop_scripts_at_shutdown(*args):
        await real_stop_scripts_at_shutdown(*args)
        stop_scripts_at_shutdown_called.set()

    with patch(
        "homeassistant.helpers.script._async_stop_scripts_at_shutdown",
        wraps=mock_stop_scripts_at_shutdown,
    ):
        assert await async_setup_component(
            hass,
            "script",
            {
                "script": {
                    "script1": {
                        "mode": script_mode,
                        "sequence": [
                            {"event": "trigger_automation"},
                            {
                                "wait_template": (
                                    "{{ float(states('sensor.test'), 0) >="
                                    f" {automation_runs} }}}}"
                                )
                            },
                            {"action": "script.script1"},
                            {"action": "test.script_done"},
                        ],
                    },
                }
            },
        )

        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: {
                    "mode": automation_mode,
                    "trigger": [
                        {"trigger": "event", "event_type": "trigger_automation"},
                    ],
                    "action": [
                        {"action": "test.automation_started"},
                        {"delay": 0.001},
                        {"action": "script.script1"},
                    ],
                }
            },
        )

        script_done_event = asyncio.Event()
        script_done = []
        automation_started = []
        automation_triggered = []

        async def async_service_handler(service: ServiceCall):
            if service.service == "automation_started":
                automation_started.append(service)
            elif service.service == "script_done":
                script_done.append(service)
                if len(script_done) == 1:
                    script_done_event.set()

        async def async_automation_triggered(event):
            """Listen to automation_triggered event from the automation integration."""
            automation_triggered.append(event)
            await asyncio.sleep(0)  # Yield to allow other tasks to run
            hass.states.async_set("sensor.test", str(len(automation_triggered)))

        hass.services.async_register("test", "script_done", async_service_handler)
        hass.services.async_register(
            "test", "automation_started", async_service_handler
        )
        hass.bus.async_listen("automation_triggered", async_automation_triggered)

        hass.bus.async_fire("trigger_automation")
        await asyncio.wait_for(script_done_event.wait(), 10)

        # Trigger 1st stage script shutdown
        hass.set_state(CoreState.stopping)
        hass.bus.async_fire("homeassistant_stop")
        await asyncio.wait_for(stop_scripts_at_shutdown_called.wait(), 10)

        # Trigger 2nd stage script shutdown
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done()

        assert script_warning_msg in caplog.text


@pytest.mark.parametrize(
    "automation_mode",
    [mode for mode in SCRIPT_MODE_CHOICES if mode != SCRIPT_MODE_RESTART],
)
@pytest.mark.parametrize("wait_for_stop_scripts_after_shutdown", [True])
async def test_recursive_automation(
    hass: HomeAssistant, automation_mode, caplog: pytest.LogCaptureFixture
) -> None:
    """Test automation triggering itself.

    - Illegal recursion detection should not be triggered
    - Home Assistant should not hang on shut down
    """
    stop_scripts_at_shutdown_called = asyncio.Event()
    real_stop_scripts_at_shutdown = _async_stop_scripts_at_shutdown

    async def stop_scripts_at_shutdown(*args):
        await real_stop_scripts_at_shutdown(*args)
        stop_scripts_at_shutdown_called.set()

    with patch(
        "homeassistant.helpers.script._async_stop_scripts_at_shutdown",
        wraps=stop_scripts_at_shutdown,
    ):
        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: {
                    "mode": automation_mode,
                    "trigger": [
                        {"trigger": "event", "event_type": "trigger_automation"},
                    ],
                    "action": [
                        {"event": "trigger_automation"},
                        {"action": "test.automation_done"},
                    ],
                }
            },
        )

        service_called = asyncio.Event()

        async def async_service_handler(service):
            if service.service == "automation_done":
                service_called.set()

        hass.services.async_register("test", "automation_done", async_service_handler)

        hass.bus.async_fire("trigger_automation")
        await asyncio.wait_for(service_called.wait(), 1)

        # Trigger 1st stage script shutdown
        hass.set_state(CoreState.stopping)
        hass.bus.async_fire("homeassistant_stop")
        await asyncio.wait_for(stop_scripts_at_shutdown_called.wait(), 1)

        # Trigger 2nd stage script shutdown
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=90))
        await hass.async_block_till_done()

        assert "Disallowed recursion detected" not in caplog.text


@pytest.mark.parametrize("wait_for_stop_scripts_after_shutdown", [True])
async def test_recursive_automation_restart_mode(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test automation restarting itself.

    The automation is an infinite loop since it keeps restarting itself

    - Illegal recursion detection should not be triggered
    - Home Assistant should not hang on shut down
    """
    stop_scripts_at_shutdown_called = asyncio.Event()
    real_stop_scripts_at_shutdown = _async_stop_scripts_at_shutdown

    async def stop_scripts_at_shutdown(*args):
        await real_stop_scripts_at_shutdown(*args)
        stop_scripts_at_shutdown_called.set()

    with patch(
        "homeassistant.helpers.script._async_stop_scripts_at_shutdown",
        wraps=stop_scripts_at_shutdown,
    ):
        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: {
                    "mode": SCRIPT_MODE_RESTART,
                    "trigger": [
                        {"trigger": "event", "event_type": "trigger_automation"},
                    ],
                    "action": [
                        {"event": "trigger_automation"},
                        {"action": "test.automation_done"},
                    ],
                }
            },
        )

        service_called = asyncio.Event()

        async def async_service_handler(service):
            if service.service == "automation_done":
                service_called.set()

        hass.services.async_register("test", "automation_done", async_service_handler)

        hass.bus.async_fire("trigger_automation")
        await asyncio.sleep(0)

        # Trigger 1st stage script shutdown
        hass.set_state(CoreState.stopping)
        hass.bus.async_fire("homeassistant_stop")
        await asyncio.wait_for(stop_scripts_at_shutdown_called.wait(), 1)

        # Trigger 2nd stage script shutdown
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=90))
        await hass.async_block_till_done()

        assert "Disallowed recursion detected" not in caplog.text


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(
            {
                "alias": "hello",
                "triggers": {"trigger": "event", "event_type": "test_event"},
                "actions": {"action": "test.automation", "data": 100},
            },
            id="plural_keys",
        ),
        pytest.param(
            {
                "alias": "hello",
                "trigger": {"trigger": "event", "event_type": "test_event"},
                "condition": [],
                "action": {"action": "test.automation", "data": 100},
            },
            id="singular_keys",
        ),
        pytest.param(
            {
                "alias": "hello",
                "triggers": {"trigger": "event", "event_type": "test_event"},
                "actions": [
                    {"service": "test.automation", "data": 100},
                    {"if": [], "then": [{"service": "test.automation"}]},
                ],
            },
            id="legacy_service",
        ),
    ],
)
async def test_websocket_config(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, config: dict[str, Any]
) -> None:
    """Test config command returns the config as it is written."""
    assert await async_setup_component(
        hass, automation.DOMAIN, {automation.DOMAIN: copy.deepcopy(config)}
    )
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 5,
            "type": "automation/config",
            "entity_id": "automation.hello",
        }
    )

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"config": config}

    await client.send_json(
        {
            "id": 6,
            "type": "automation/config",
            "entity_id": "automation.not_exist",
        }
    )

    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "not_found"


async def test_websocket_config_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test config command requires admin."""
    config = {
        "alias": "hello",
        "triggers": {"trigger": "event", "event_type": "test_event"},
        "actions": {"action": "test.automation", "data": 100},
    }
    assert await async_setup_component(
        hass, automation.DOMAIN, {automation.DOMAIN: config}
    )
    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json(
        {
            "id": 5,
            "type": "automation/config",
            "entity_id": "automation.hello",
        }
    )

    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


async def test_automation_turns_off_other_automation(hass: HomeAssistant) -> None:
    """Test an automation that turns off another automation."""
    hass.set_state(CoreState.not_running)
    calls = async_mock_service(hass, "persistent_notification", "create")
    hass.states.async_set("binary_sensor.presence", "on")
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "trigger": "state",
                        "entity_id": "binary_sensor.presence",
                        "from": "on",
                    },
                    "action": {
                        "action": "automation.turn_off",
                        "target": {
                            "entity_id": "automation.automation_1",
                        },
                        "data": {
                            "stop_actions": True,
                        },
                    },
                    "id": "automation_0",
                    "mode": "single",
                },
                {
                    "trigger": {
                        "trigger": "state",
                        "entity_id": "binary_sensor.presence",
                        "from": "on",
                        "for": {
                            "hours": 0,
                            "minutes": 0,
                            "seconds": 5,
                        },
                    },
                    "action": {
                        "action": "persistent_notification.create",
                        "metadata": {},
                        "data": {
                            "message": "Test race",
                        },
                    },
                    "id": "automation_1",
                    "mode": "single",
                },
            ]
        },
    )
    await hass.async_start()
    await hass.async_block_till_done()

    hass.states.async_set("binary_sensor.presence", "off")
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert len(calls) == 0

    await hass.services.async_call(
        DOMAIN,
        AutomationService.TURN_ON,
        {"entity_id": "automation.automation_1"},
        blocking=True,
    )
    hass.states.async_set("binary_sensor.presence", "off")
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_two_automations_call_restart_script_same_time(
    hass: HomeAssistant,
) -> None:
    """Test two automations that call a restart mode script at the same."""
    hass.states.async_set("binary_sensor.presence", "off")
    await hass.async_block_till_done()
    events = []

    @callback
    def _save_event(event):
        events.append(event)

    assert await async_setup_component(
        hass,
        input_boolean.DOMAIN,
        {
            input_boolean.DOMAIN: {
                "test_1": None,
            }
        },
    )
    cancel = async_track_state_change_event(hass, "input_boolean.test_1", _save_event)

    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {
            script.DOMAIN: {
                "fire_toggle": {
                    "sequence": [
                        {
                            "action": "input_boolean.toggle",
                            "target": {"entity_id": "input_boolean.test_1"},
                        }
                    ]
                },
            }
        },
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "trigger": "state",
                        "entity_id": "binary_sensor.presence",
                        "to": "on",
                    },
                    "action": {
                        "action": "script.fire_toggle",
                    },
                    "id": "automation_0",
                    "mode": "single",
                },
                {
                    "trigger": {
                        "trigger": "state",
                        "entity_id": "binary_sensor.presence",
                        "to": "on",
                    },
                    "action": {
                        "action": "script.fire_toggle",
                    },
                    "id": "automation_1",
                    "mode": "single",
                },
            ]
        },
    )

    hass.states.async_set("binary_sensor.presence", "on")
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    assert len(events) == 2
    cancel()


async def test_two_automation_call_restart_script_right_after_each_other(
    hass: HomeAssistant,
) -> None:
    """Test two automations call a restart script right after each other."""

    events = async_capture_events(hass, "repeat_test_script_finished")

    assert await async_setup_component(
        hass,
        input_boolean.DOMAIN,
        {
            input_boolean.DOMAIN: {
                "test_1": None,
                "test_2": None,
            }
        },
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "trigger": "state",
                        "entity_id": ["input_boolean.test_1", "input_boolean.test_1"],
                        "from": "off",
                        "to": "on",
                    },
                    "action": [
                        {
                            "repeat": {
                                "count": 2,
                                "sequence": [
                                    {
                                        "delay": {
                                            "hours": 0,
                                            "minutes": 0,
                                            "seconds": 0,
                                            "milliseconds": 100,
                                        }
                                    }
                                ],
                            }
                        },
                        {"event": "repeat_test_script_finished", "event_data": {}},
                    ],
                    "id": "automation_0",
                    "mode": "restart",
                },
            ]
        },
    )
    hass.states.async_set("input_boolean.test_1", "off")
    hass.states.async_set("input_boolean.test_2", "off")
    await hass.async_block_till_done()
    hass.states.async_set("input_boolean.test_1", "on")
    hass.states.async_set("input_boolean.test_2", "on")
    await asyncio.sleep(0)
    hass.states.async_set("input_boolean.test_1", "off")
    hass.states.async_set("input_boolean.test_2", "off")
    await asyncio.sleep(0)
    hass.states.async_set("input_boolean.test_1", "on")
    hass.states.async_set("input_boolean.test_2", "on")
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_action_backward_compatibility(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test we can still use old-style automations.

    - Services action using the `service` key instead of `action`
    - Singular `trigger` instead of `triggers`
    - Singular `condition` instead of `conditions`
    - Singular `action` instead of `actions`
    """
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"trigger": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "template",
                    "value_template": "{{ True }}",
                },
                "action": {
                    "service": "test.automation",
                    "entity_id": "hello.world",
                    "data": {"event": "{{ trigger.event.event_type }}"},
                },
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].data.get(ATTR_ENTITY_ID) == ["hello.world"]
    assert calls[0].data.get("event") == "test_event"


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (
            {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "triggers": {"platform": "event", "event_type": "test_event2"},
                "actions": [],
            },
            "Cannot specify both 'trigger' and 'triggers'. Please use 'triggers' only.",
        ),
        (
            {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {"condition": "template", "value_template": "{{ True }}"},
                "conditions": {"condition": "template", "value_template": "{{ True }}"},
            },
            (
                "Cannot specify both 'condition' and 'conditions'."
                " Please use 'conditions' only."
            ),
        ),
        (
            {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {"service": "test.automation", "entity_id": "hello.world"},
                "actions": {"service": "test.automation", "entity_id": "hello.world"},
            },
            "Cannot specify both 'action' and 'actions'. Please use 'actions' only.",
        ),
        (
            {
                "trigger": {
                    "platform": "event",
                    "trigger": "event",
                    "event_type": "test_event2",
                },
                "action": [],
            },
            "Cannot specify both 'platform' and 'trigger'. Please use 'trigger' only.",
        ),
    ],
)
async def test_invalid_configuration(
    hass: HomeAssistant,
    config: dict[str, Any],
    message: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for invalid automation configurations."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {automation.DOMAIN: config},
    )
    await hass.async_block_till_done()
    assert message in caplog.text


@pytest.mark.parametrize(
    ("trigger_key"),
    ["trigger", "platform"],
)
async def test_valid_configuration(
    hass: HomeAssistant,
    trigger_key: str,
) -> None:
    """Test for valid automation configurations."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "triggers": {
                    trigger_key: "event",
                    "event_type": "test_event2",
                },
                "action": [],
            }
        },
    )
    await hass.async_block_till_done()


async def test_remove_automation_unloads_condition_and_script(
    hass: HomeAssistant,
    calls: list[ServiceCall],
) -> None:
    """Test that removing an automation unloads its condition and action script."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "alias": "test_unload",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "state",
                    "entity_id": "binary_sensor.test",
                    "state": "on",
                },
                "action": {"action": "test.automation"},
            }
        },
    )

    entity = hass.data[automation.DATA_COMPONENT].get_entity("automation.test_unload")
    assert entity is not None
    assert isinstance(entity, AutomationEntity)

    # Reload with empty config to remove the automation
    with (
        patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value={automation.DOMAIN: []},
        ),
        patch.object(
            entity._condition, "async_unload", wraps=entity._condition.async_unload
        ) as condition_unload,
        patch.object(
            entity.action_script,
            "async_unload",
            wraps=entity.action_script.async_unload,
        ) as script_unload,
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )
        await hass.async_block_till_done()

    condition_unload.assert_called_once()
    script_unload.assert_called_once()


async def test_automation_changed_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    calls: list[ServiceCall],
) -> None:
    """Test that an automation still works after its entity_id is changed."""
    entry = entity_registry.async_get_or_create(
        "automation", "automation", "test_automation"
    )
    entry = entity_registry.async_update_entity(
        entry.entity_id, new_entity_id="automation.custom_id"
    )
    assert entry.entity_id == "automation.custom_id"

    hass.states.async_set("binary_sensor.test", "on")
    running = asyncio.Event()

    @callback
    def running_cb(event: Event) -> None:
        running.set()

    hass.bus.async_listen("running", running_cb)

    # Triggers are attached after the state is written during startup, so this
    # is available when rendering the trigger
    hass.set_state(CoreState.not_running)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "trigger_variables": {"this_id": "{{ this.entity_id }}"},
                "trigger": {"platform": "event", "event_type": "{{ this_id }}_event"},
                "condition": {
                    "condition": "state",
                    "entity_id": "binary_sensor.test",
                    "state": "on",
                },
                "action": [
                    {"action": "test.automation"},
                    {"event": "running"},
                    {"wait_for_trigger": {"trigger": "event", "event_type": "go"}},
                    {"action": "test.automation"},
                ],
            }
        },
    )
    await hass.async_start()
    await hass.async_block_till_done()

    # Automation should work with the custom entity_id
    hass.bus.async_fire("automation.custom_id_event")
    # Can't block till done while the action is waiting
    await asyncio.wait_for(running.wait(), 1)
    assert len(calls) == 1
    assert hass.states.get("automation.custom_id").attributes["current"] == 1

    # Change entity_id while the action is running
    entry = entity_registry.async_update_entity(
        entry.entity_id, new_entity_id="automation.custom_id_2"
    )
    assert entry.entity_id == "automation.custom_id_2"

    # The running action is not stopped by the entity_id change
    assert hass.states.get("automation.custom_id") is None
    assert hass.states.get("automation.custom_id_2").attributes["current"] == 1
    hass.bus.async_fire("go")
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert hass.states.get("automation.custom_id_2").attributes["current"] == 0

    # Automation should still work after entity_id change, and the triggers
    # are attached with this referring to the new entity_id
    hass.bus.async_fire("automation.custom_id_event")
    await hass.async_block_till_done()
    assert len(calls) == 2

    running.clear()
    hass.bus.async_fire("automation.custom_id_2_event")
    await asyncio.wait_for(running.wait(), 1)
    assert len(calls) == 3
    hass.bus.async_fire("go")
    await hass.async_block_till_done()
    assert len(calls) == 4


async def test_automation_changed_entity_id_enables_trigger(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    calls: list[ServiceCall],
) -> None:
    """Test a trigger disabled by `this` is attached after an entity_id change."""
    entry = entity_registry.async_get_or_create(
        "automation", "automation", "test_automation"
    )
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "trigger": {
                    "platform": "event",
                    "event_type": "test_event",
                    "enabled": "{{ this.entity_id == 'automation.enabled' }}",
                },
                "action": {"action": "test.automation"},
            }
        },
    )
    await hass.async_block_till_done()

    # No trigger is attached
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0

    entity_registry.async_update_entity(
        entry.entity_id, new_entity_id="automation.enabled"
    )
    await hass.async_block_till_done()

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def _turn_off_automation(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Turn off the renamed automation."""
    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: "automation.second"},
        blocking=True,
    )


async def _remove_automation(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Remove the renamed automation from the entity registry."""
    entity_registry.async_remove("automation.second")
    await asyncio.sleep(0)


async def _rename_automation_again(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Change the entity_id of the renamed automation again."""
    entity_registry.async_update_entity(
        "automation.second", new_entity_id="automation.third"
    )
    await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("change", "expected_listeners"),
    [
        pytest.param(_turn_off_automation, {}, id="turn_off"),
        pytest.param(_remove_automation, {}, id="remove"),
        pytest.param(
            _rename_automation_again,
            {"automation.third_event": 1},
            id="rename_again",
        ),
    ],
)
async def test_automation_changed_entity_id_while_attaching(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    change: Callable[[HomeAssistant, er.EntityRegistry], Coroutine[Any, Any, None]],
    expected_listeners: dict[str, int],
) -> None:
    """Test no trigger listeners leak when the automation changes while attaching."""
    entity_registry.async_get_or_create(
        "automation", "automation", "test_automation", suggested_object_id="first"
    )
    # Triggers are attached after the state is written during startup
    hass.set_state(CoreState.not_running)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "trigger_variables": {"this_id": "{{ this.entity_id }}"},
                "trigger": {"platform": "event", "event_type": "{{ this_id }}_event"},
                "action": {"action": "test.automation"},
            }
        },
    )
    await hass.async_start()
    await hass.async_block_till_done()

    def trigger_listeners() -> dict[str, int]:
        return {
            event_type: count
            for event_type, count in hass.bus.async_listeners().items()
            if event_type.endswith("_event")
        }

    assert trigger_listeners() == {"automation.first_event": 1}

    release = asyncio.Event()
    initialize_triggers = trigger_helper.async_initialize_triggers

    async def blocked_initialize_triggers(
        *args: Any, **kwargs: Any
    ) -> Callable[[], None] | None:
        await release.wait()
        return await initialize_triggers(*args, **kwargs)

    with patch.object(
        trigger_helper, "async_initialize_triggers", blocked_initialize_triggers
    ):
        entity_registry.async_update_entity(
            "automation.first", new_entity_id="automation.second"
        )
        await asyncio.sleep(0)
        # The triggers are detached while the new ones are being attached
        assert trigger_listeners() == {}
        await change(hass, entity_registry)
        release.set()
        await hass.async_block_till_done()

    assert trigger_listeners() == expected_listeners


async def _start_hass(hass: HomeAssistant) -> None:
    """Start Home Assistant, which enables the automation."""
    await hass.async_start()


async def _turn_on_automation(hass: HomeAssistant) -> None:
    """Turn on the automation."""
    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_ON,
        {TargetKey.ENTITY_ID: "automation.first"},
        blocking=True,
    )


@pytest.mark.parametrize(
    ("core_state", "initial_state", "enable"),
    [
        pytest.param(CoreState.not_running, True, _start_hass, id="startup"),
        pytest.param(CoreState.running, False, _turn_on_automation, id="turn_on"),
    ],
)
async def test_automation_changed_entity_id_while_enabling(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    core_state: CoreState,
    initial_state: bool,
    enable: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
) -> None:
    """Test triggers attached while enabling follow an entity_id change."""
    entity_registry.async_get_or_create(
        "automation", "automation", "test_automation", suggested_object_id="first"
    )
    hass.set_state(core_state)
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "initial_state": initial_state,
                "trigger_variables": {"this_id": "{{ this.entity_id }}"},
                "trigger": {"platform": "event", "event_type": "{{ this_id }}_event"},
                "action": {"action": "test.automation"},
            }
        },
    )
    await hass.async_block_till_done()

    def trigger_listeners() -> dict[str, int]:
        return {
            event_type: count
            for event_type, count in hass.bus.async_listeners().items()
            if event_type.endswith("_event")
        }

    attaching = asyncio.Event()
    release = asyncio.Event()
    initialize_triggers = trigger_helper.async_initialize_triggers

    async def blocked_initialize_triggers(
        *args: Any, **kwargs: Any
    ) -> Callable[[], None] | None:
        attaching.set()
        await release.wait()
        return await initialize_triggers(*args, **kwargs)

    with patch.object(
        trigger_helper, "async_initialize_triggers", blocked_initialize_triggers
    ):
        # Starting or turning on waits until the triggers are attached
        enable_task = hass.async_create_task(enable(hass))
        await asyncio.wait_for(attaching.wait(), 1)
        entity_registry.async_update_entity(
            "automation.first", new_entity_id="automation.second"
        )
        await asyncio.sleep(0)
        release.set()
        await enable_task
        await hass.async_block_till_done()

    assert trigger_listeners() == {"automation.second_event": 1}


async def test_unavailable_automation_changed_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair issue of a broken automation follows its entity_id."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {automation.DOMAIN: {"id": "bad", "alias": "bad_automation"}},
    )
    assert issue_registry.async_get_issue(
        automation.DOMAIN, "automation.bad_automation_validation_failed_schema"
    )

    entity_registry.async_update_entity(
        "automation.bad_automation", new_entity_id="automation.renamed"
    )
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        automation.DOMAIN, "automation.bad_automation_validation_failed_schema"
    )
    issue = issue_registry.async_get_issue(
        automation.DOMAIN, "automation.renamed_validation_failed_schema"
    )
    assert issue
    assert issue.translation_placeholders["entity_id"] == "automation.renamed"

    # The moved issue is deleted when the automation is removed
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={automation.DOMAIN: []},
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )

    assert not issue_registry.async_get_issue(
        automation.DOMAIN, "automation.renamed_validation_failed_schema"
    )


BROKEN_AUTOMATION_ISSUE_ID = "automation.bad_automation_validation_failed_schema"


@pytest.mark.parametrize(
    "reload_data",
    [pytest.param({}, id="all"), pytest.param({CONF_ID: "bad"}, id="single")],
)
async def test_reload_keeps_ignored_validation_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    reload_data: dict[str, Any],
) -> None:
    """Test an ignored issue survives a reload replacing a still broken automation."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {automation.DOMAIN: {"id": "bad", "alias": "bad_automation"}},
    )
    ir.async_ignore_issue(hass, automation.DOMAIN, BROKEN_AUTOMATION_ISSUE_ID, True)
    issue = issue_registry.async_get_issue(
        automation.DOMAIN, BROKEN_AUTOMATION_ISSUE_ID
    )
    assert issue.dismissed_version is not None
    old_state = hass.states.get("automation.bad_automation")
    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)

    # The changed config makes the reload replace the still broken automation
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            automation.DOMAIN: {
                "id": "bad",
                "alias": "bad_automation",
                "description": "Still broken",
            }
        },
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, reload_data, blocking=True
        )
    await hass.async_block_till_done()

    assert hass.states.get("automation.bad_automation") is not old_state
    assert events == []
    assert (
        issue_registry.async_get_issue(automation.DOMAIN, BROKEN_AUTOMATION_ISSUE_ID)
        == issue
    )


@pytest.mark.parametrize(
    "reload_data",
    [pytest.param({}, id="all"), pytest.param({CONF_ID: "bad"}, id="single")],
)
@pytest.mark.parametrize(
    "new_config",
    [
        pytest.param(
            {
                "id": "bad",
                "alias": "bad_automation",
                "triggers": {"platform": "event", "event_type": "test_event"},
                "actions": [],
            },
            id="fixed",
        ),
        pytest.param([], id="removed"),
    ],
)
async def test_reload_deletes_resolved_validation_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    reload_data: dict[str, Any],
    new_config: dict[str, Any] | list[Any],
) -> None:
    """Test the issue is deleted when a broken automation is fixed or removed."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {automation.DOMAIN: {"id": "bad", "alias": "bad_automation"}},
    )
    ir.async_ignore_issue(hass, automation.DOMAIN, BROKEN_AUTOMATION_ISSUE_ID, True)

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={automation.DOMAIN: new_config},
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, reload_data, blocking=True
        )
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        automation.DOMAIN, BROKEN_AUTOMATION_ISSUE_ID
    )


@pytest.mark.parametrize(
    "reload_data",
    [pytest.param({}, id="all"), pytest.param({CONF_ID: "bad"}, id="single")],
)
async def test_failed_reload_deletes_issue_of_removed_automation(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    reload_data: dict[str, Any],
) -> None:
    """Test the issue of a removed automation is deleted if adding new ones fails."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {automation.DOMAIN: {"id": "bad", "alias": "bad_automation"}},
    )
    ir.async_ignore_issue(hass, automation.DOMAIN, BROKEN_AUTOMATION_ISSUE_ID, True)

    with (
        patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value={
                automation.DOMAIN: {
                    "id": "bad",
                    "alias": "bad_automation",
                    "description": "Still broken",
                }
            },
        ),
        patch(
            "homeassistant.components.automation.util._create_automation_entities",
            side_effect=HomeAssistantError("Boom"),
        ),
        pytest.raises(HomeAssistantError, match="Boom"),
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, reload_data, blocking=True
        )
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        automation.DOMAIN, BROKEN_AUTOMATION_ISSUE_ID
    )


class _MockDiagnosticTrigger(Trigger):
    """A new-style trigger that fires on demand and otherwise reports why not."""

    @classmethod
    async def async_validate_config(
        cls, hass: HomeAssistant, config: ConfigType
    ) -> ConfigType:
        """Validate config."""
        return config

    async def async_attach_runner(
        self,
        run_action: TriggerActionRunner,
        did_not_trigger: TriggerNotTriggeredReporter | None = None,
    ) -> CALLBACK_TYPE:
        """Fire on `mock_diag_event` with `fire`, else report not-triggered."""

        @callback
        def handle_event(event: Event) -> None:
            if event.data.get("fire"):
                run_action({"extra": "fired"}, "mock fired", event.context)
            elif did_not_trigger is not None:
                did_not_trigger(
                    NotTriggeredInfo(reason="mock_reason", data={"x": 1}),
                    event.context,
                )

        return self._hass.bus.async_listen("mock_diag_event", handle_event)


async def _setup_diagnostic_automation(
    hass: HomeAssistant, stored_traces: int | None = None
) -> list[Any]:
    """Set up an automation driven by the mock diagnostic trigger."""

    async def async_get_triggers(
        hass: HomeAssistant,
    ) -> dict[str, type[Trigger]]:
        return {"diag": _MockDiagnosticTrigger}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))
    calls = async_mock_service(hass, "test", "automation")

    config: dict[str, Any] = {
        "id": "diag_auto",
        "trigger": {"platform": "test.diag"},
        "action": {"service": "test.automation"},
    }
    if stored_traces is not None:
        config["trace"] = {"stored_traces": stored_traces}

    assert await async_setup_component(
        hass, automation.DOMAIN, {automation.DOMAIN: config}
    )
    await hass.async_block_till_done()
    return calls


async def test_automation_records_not_triggered_trace(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """A non-firing evaluation records a not-triggered trace with diagnostics."""
    calls = await _setup_diagnostic_automation(hass)
    client = await hass_ws_client()
    msg_id = 0

    def next_id() -> int:
        nonlocal msg_id
        msg_id += 1
        return msg_id

    hass.bus.async_fire("mock_diag_event", {"fire": False})
    await hass.async_block_till_done()

    # The action did not run, but a not-triggered trace was recorded.
    assert len(calls) == 0
    await client.send_json(
        {
            "id": next_id(),
            "type": "trace/list",
            "domain": "automation",
            "item_id": "diag_auto",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    traces = response["result"]
    assert len(traces) == 1
    assert traces[0]["not_triggered"] is True
    assert traces[0]["script_execution"] == "not_triggered"

    await client.send_json(
        {
            "id": next_id(),
            "type": "trace/get",
            "domain": "automation",
            "item_id": "diag_auto",
            "run_id": traces[0]["run_id"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    trace = response["result"]
    assert trace["trace"]["trigger/0"][0]["result"] == {
        "reason": "mock_reason",
        "data": {"x": 1},
    }


async def test_not_triggered_traces_counted_separately(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Not-triggered traces are capped independently from run traces."""
    calls = await _setup_diagnostic_automation(hass, stored_traces=2)
    client = await hass_ws_client()
    msg_id = 0

    def next_id() -> int:
        nonlocal msg_id
        msg_id += 1
        return msg_id

    # Fire more non-firing and firing evaluations than the stored-traces limit.
    for _ in range(3):
        hass.bus.async_fire("mock_diag_event", {"fire": False})
        await hass.async_block_till_done()
    for _ in range(3):
        hass.bus.async_fire("mock_diag_event", {"fire": True})
        await hass.async_block_till_done()

    assert len(calls) == 3
    await client.send_json(
        {
            "id": next_id(),
            "type": "trace/list",
            "domain": "automation",
            "item_id": "diag_auto",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    traces = response["result"]
    not_triggered = [trace for trace in traces if trace.get("not_triggered")]
    runs = [trace for trace in traces if not trace.get("not_triggered")]
    # Each bucket is capped at 2 independently; neither evicts the other.
    assert len(not_triggered) == 2
    assert len(runs) == 2


async def test_not_triggered_trace_isolated_from_chained_run(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """A not-triggered trace must not corrupt the trace of the run that caused it.

    Automation "parent" fires the event that automation "child"'s trigger
    evaluates and declines. The child's not-triggered handler runs inline in the
    parent's context; without a copied context its ``trace_clear()`` would
    redirect the parent's remaining action steps into the child's trace.
    """

    async def async_get_triggers(
        hass: HomeAssistant,
    ) -> dict[str, type[Trigger]]:
        return {"diag": _MockDiagnosticTrigger}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "id": "parent",
                    "trigger": {"platform": "event", "event_type": "chain_start"},
                    "action": [
                        # The child trigger evaluates this and declines to fire.
                        {"event": "mock_diag_event"},
                        # The parent's own step after the chained evaluation.
                        {"event": "chain_marker"},
                    ],
                },
                {
                    "id": "child",
                    "trigger": {"platform": "test.diag"},
                    "action": {"event": "child_ran"},
                },
            ]
        },
    )
    await hass.async_block_till_done()

    child_ran = async_capture_events(hass, "child_ran")
    hass.bus.async_fire("chain_start")
    await hass.async_block_till_done()

    # The child trigger evaluated the event but did not fire.
    assert len(child_ran) == 0

    client = await hass_ws_client()
    msg_id = 0

    def next_id() -> int:
        nonlocal msg_id
        msg_id += 1
        return msg_id

    async def _get_only_trace(item_id: str) -> dict[str, Any]:
        await client.send_json(
            {
                "id": next_id(),
                "type": "trace/list",
                "domain": "automation",
                "item_id": item_id,
            }
        )
        response = await client.receive_json()
        assert response["success"]
        assert len(response["result"]) == 1
        run_id = response["result"][0]["run_id"]
        await client.send_json(
            {
                "id": next_id(),
                "type": "trace/get",
                "domain": "automation",
                "item_id": item_id,
                "run_id": run_id,
            }
        )
        response = await client.receive_json()
        assert response["success"]
        return response["result"]

    # The parent keeps all of its own steps; action/1 must not leak away into
    # the child's trace. This fails if the context is not copied.
    parent_trace = await _get_only_trace("parent")
    assert set(parent_trace["trace"]) == {"trigger/0", "action/0", "action/1"}

    # The child's not-triggered trace holds only its own trigger step.
    child_trace = await _get_only_trace("child")
    assert child_trace["not_triggered"] is True
    assert set(child_trace["trace"]) == {"trigger/0"}


@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(
            AutomationEntityStateAttribute.LAST_TRIGGERED,
            "ATTR_",
            id="ATTR_LAST_TRIGGERED",
        ),
        pytest.param(AutomationService.RELOAD, "SERVICE_", id="SERVICE_RELOAD"),
        pytest.param(AutomationService.TOGGLE, "SERVICE_", id="SERVICE_TOGGLE"),
        pytest.param(AutomationService.TURN_OFF, "SERVICE_", id="SERVICE_TURN_OFF"),
        pytest.param(AutomationService.TURN_ON, "SERVICE_", id="SERVICE_TURN_ON"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    replacement: StrEnum,
    constant_prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, automation, replacement, constant_prefix, "2028.2.0"
    )


_TIMED_OFF_CONFIG = {
    automation.DOMAIN: {
        "id": "hello_id",
        "alias": "hello",
        "trigger": {"platform": "event", "event_type": "test_event"},
        "action": {"action": "test.automation"},
    }
}


async def test_turn_off_with_duration(
    hass: HomeAssistant, calls: list[ServiceCall], freezer: FrozenDateTimeFactory
) -> None:
    """Test turning an automation off for a limited time."""
    entity_id = "automation.hello"
    assert await async_setup_component(hass, automation.DOMAIN, _TIMED_OFF_CONFIG)

    now = dt_util.utcnow()
    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id, "duration": {"hours": 2}},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF
    assert state.attributes["disabled_until"] == (now + timedelta(hours=2)).isoformat()

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 0

    freezer.tick(timedelta(hours=1, minutes=59))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert "disabled_until" not in state.attributes

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("service", "service_data", "expected_state"),
    [
        (AutomationService.TURN_OFF, {}, STATE_OFF),
        (AutomationService.TURN_ON, {}, STATE_ON),
        (AutomationService.TOGGLE, {}, STATE_ON),
    ],
)
async def test_turn_off_with_duration_cancelled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    service: str,
    service_data: dict[str, Any],
    expected_state: str,
) -> None:
    """Test turning on or off again cancels turning the automation back on."""
    entity_id = "automation.hello"
    assert await async_setup_component(hass, automation.DOMAIN, _TIMED_OFF_CONFIG)

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id, "duration": {"minutes": 10}},
        blocking=True,
    )
    await hass.services.async_call(
        automation.DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id, **service_data},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state == expected_state
    assert "disabled_until" not in state.attributes

    if expected_state == STATE_ON:
        # Turned off again without a duration, the old timer must not turn it on
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    freezer.tick(timedelta(minutes=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_turn_off_with_zero_duration(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a duration of zero keeps the automation off."""
    entity_id = "automation.hello"
    assert await async_setup_component(hass, automation.DOMAIN, _TIMED_OFF_CONFIG)

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id, "duration": {"minutes": 0}},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF
    assert "disabled_until" not in state.attributes

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_turn_off_with_new_duration(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test turning off again with a duration replaces the previous one."""
    entity_id = "automation.hello"
    assert await async_setup_component(hass, automation.DOMAIN, _TIMED_OFF_CONFIG)

    for minutes in (10, 30):
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id, "duration": {"minutes": minutes}},
            blocking=True,
        )

    freezer.tick(timedelta(minutes=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF

    freezer.tick(timedelta(minutes=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_ON


@pytest.mark.parametrize("duration", [{"minutes": -5}, "abc"])
async def test_turn_off_with_invalid_duration(
    hass: HomeAssistant, duration: Any
) -> None:
    """Test an invalid duration is rejected."""
    assert await async_setup_component(hass, automation.DOMAIN, _TIMED_OFF_CONFIG)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            automation.DOMAIN,
            AutomationService.TURN_OFF,
            {TargetKey.ENTITY_ID: "automation.hello", "duration": duration},
            blocking=True,
        )
    assert hass.states.get("automation.hello").state == STATE_ON


async def test_turn_off_with_duration_restored(
    hass: HomeAssistant, calls: list[ServiceCall], freezer: FrozenDateTimeFactory
) -> None:
    """Test the off duration is restored after a restart."""
    until = dt_util.utcnow() + timedelta(minutes=30)
    mock_restore_cache(
        hass,
        (State("automation.hello", STATE_OFF, {"disabled_until": until.isoformat()}),),
    )
    assert await async_setup_component(hass, automation.DOMAIN, _TIMED_OFF_CONFIG)

    state = hass.states.get("automation.hello")
    assert state.state == STATE_OFF
    assert state.attributes["disabled_until"] == until.isoformat()

    freezer.tick(timedelta(minutes=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("automation.hello").state == STATE_ON

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_turn_off_with_duration_expired_during_restart(
    hass: HomeAssistant,
) -> None:
    """Test an automation is on when its off duration passed while stopped."""
    until = dt_util.utcnow() - timedelta(minutes=1)
    mock_restore_cache(
        hass,
        (State("automation.hello", STATE_OFF, {"disabled_until": until.isoformat()}),),
    )
    assert await async_setup_component(hass, automation.DOMAIN, _TIMED_OFF_CONFIG)

    state = hass.states.get("automation.hello")
    assert state.state == STATE_ON
    assert "disabled_until" not in state.attributes


async def test_turn_off_with_duration_initial_state_wins(
    hass: HomeAssistant,
) -> None:
    """Test initial_state overrides a restored off duration."""
    until = dt_util.utcnow() + timedelta(minutes=30)
    mock_restore_cache(
        hass,
        (State("automation.hello", STATE_OFF, {"disabled_until": until.isoformat()}),),
    )
    config = copy.deepcopy(_TIMED_OFF_CONFIG)
    config[automation.DOMAIN]["initial_state"] = "off"
    assert await async_setup_component(hass, automation.DOMAIN, config)

    state = hass.states.get("automation.hello")
    assert state.state == STATE_OFF
    assert "disabled_until" not in state.attributes


async def test_turn_off_with_duration_survives_reload(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the off duration is kept when automations are reloaded."""
    entity_id = "automation.hello"
    assert await async_setup_component(hass, automation.DOMAIN, _TIMED_OFF_CONFIG)

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id, "duration": {"minutes": 10}},
        blocking=True,
    )
    # Change the trigger so the reload replaces the entity
    config = copy.deepcopy(_TIMED_OFF_CONFIG)
    config[automation.DOMAIN]["trigger"] = {
        "platform": "event",
        "event_type": "reloaded_test_event",
    }
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=config,
    ):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )
    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF
    assert "disabled_until" in state.attributes

    freezer.tick(timedelta(minutes=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_ON


@pytest.mark.parametrize("stop_actions", [True, False])
async def test_turn_off_itself_with_duration(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, stop_actions: bool
) -> None:
    """Test an automation that turns itself off for a limited time."""
    entity_id = "automation.hello"
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "hello_id",
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "action": {
                    "action": "automation.turn_off",
                    "target": {"entity_id": entity_id},
                    "data": {
                        "duration": {"minutes": 10},
                        "stop_actions": stop_actions,
                    },
                },
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF
    assert "disabled_until" in state.attributes

    freezer.tick(timedelta(minutes=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_ON
