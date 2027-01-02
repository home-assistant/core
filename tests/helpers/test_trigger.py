"""The tests for the trigger helper."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext as does_not_raise
from copy import deepcopy
import datetime as dt
import inspect
import io
import logging
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, Mock, call, patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    async_fire_time_changed,
    mock_integration,
    mock_platform,
)
from pytest_unordered import unordered

from homeassistant import data_entry_flow
from homeassistant.components import automation
from homeassistant.components.device_automation import (
    DEVICE_TRIGGER_BASE_SCHEMA,
    InvalidDeviceAutomationConfig,
)
from homeassistant.components.sun import DOMAIN as SUN_DOMAIN
from homeassistant.components.system_health import DOMAIN as SYSTEM_HEALTH_DOMAIN
from homeassistant.components.tag import DOMAIN as TAG_DOMAIN
from homeassistant.components.text import DOMAIN as TEXT_DOMAIN
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_EXCLUDE,
    CONF_FOR,
    CONF_OPTIONS,
    CONF_PLATFORM,
    CONF_TARGET,
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    ServiceCall,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
    selector,
    trigger,
)
from homeassistant.helpers.automation import (
    DomainSpec,
    move_top_level_schema_fields_to_options,
    validate_top_level_schema_fields_in_options,
)
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.template import Template
from homeassistant.helpers.trigger import (
    ATTR_BEHAVIOR,
    BEHAVIOR_ALL,
    BEHAVIOR_EACH,
    BEHAVIOR_FIRST,
    DATA_PLUGGABLE_ACTIONS,
    ENTITY_STATE_TRIGGER_SCHEMA_WITH_BEHAVIOR,
    TRIGGER_CLASSES,
    TRIGGERS,
    EntityNumericalStateChangedTriggerWithUnitBase,
    EntityNumericalStateCrossedThresholdTriggerWithUnitBase,
    EntityTriggerBase,
    NotTriggeredInfo,
    NotTriggeredReasonReporter,
    PluggableAction,
    StatelessEntityTriggerBase,
    Trigger,
    TriggerActionRunner,
    TriggerActionType,
    TriggerConfig,
    TriggerInfo,
    TriggerNotTriggeredReporter,
    _async_get_trigger_platform,
    async_get_description,
    async_initialize_triggers,
    async_validate_trigger_config,
    has_dynamic_fields_schema,
    make_entity_numerical_state_changed_trigger,
    make_entity_numerical_state_changed_with_unit_trigger,
    make_entity_numerical_state_crossed_threshold_trigger,
    make_entity_origin_state_trigger,
    make_entity_target_state_trigger,
    make_entity_transition_trigger,
)
from homeassistant.helpers.trigger.entity_trigger import _report_not_triggered_noop
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import Integration, async_get_integration
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_conversion import TemperatureConverter
from homeassistant.util.yaml.loader import parse_yaml


def _reported_reasons(
    did_not_trigger_reports: list[NotTriggeredInfo],
) -> list[tuple[str, Any]]:
    """Return the (reason, data) pair of each recorded did-not-trigger report."""
    return [(report.reason, report.data) for report in did_not_trigger_reports]


async def _arm_numerical_trigger(
    hass: HomeAssistant,
    trigger_cls: type[Trigger],
    options: dict[str, Any],
    calls: list[dict[str, Any]],
    did_not_trigger_reports: list[NotTriggeredInfo],
    entity_id: str = "test.test_entity",
) -> CALLBACK_TYPE:
    """Arm a numerical trigger directly, capturing fires and did-not-trigger reports.

    Bypasses the automation integration so a test can assert the trigger's
    did_not_trigger diagnostics in addition to whether it fired.
    """

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {"numerical": trigger_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    trigger_config = {
        CONF_PLATFORM: "test.numerical",
        CONF_TARGET: {TargetKey.ENTITY_ID: entity_id},
        CONF_OPTIONS: options,
    }
    log = logging.getLogger(__name__)

    @callback
    def action(run_variables: dict[str, Any], context: Context | None = None) -> None:
        calls.append(run_variables["trigger"])

    @callback
    def did_not_trigger(
        run_variables: dict[str, Any],
        info: NotTriggeredInfo,
        context: Context | None = None,
    ) -> None:
        did_not_trigger_reports.append(info)

    validated_config = await async_validate_trigger_config(hass, [trigger_config])
    unsub = await async_initialize_triggers(
        hass,
        validated_config,
        action,
        domain="test",
        name="test_numerical",
        log_cb=log.log,
        did_not_trigger=did_not_trigger,
    )
    assert unsub is not None
    return unsub


async def _call_in_order(funcs: list[Callable[[], Any]], *, reverse: bool) -> list[Any]:
    """Call each function in order (or reversed), awaiting awaitable results.

    Used to control the registration order of test listeners. Results are
    returned in the order of `funcs`, regardless of call order, so callers
    can unpack them consistently.
    """
    indexes = range(len(funcs))
    results: list[Any] = [None] * len(funcs)
    for index in reversed(indexes) if reverse else indexes:
        result = funcs[index]()
        if inspect.isawaitable(result):
            result = await result
        results[index] = result
    return results


async def test_bad_trigger_platform(hass: HomeAssistant) -> None:
    """Test bad trigger platform."""
    with pytest.raises(probatio.Invalid) as ex:
        await async_validate_trigger_config(hass, [{"platform": "not_a_platform"}])
    assert "Invalid trigger 'not_a_platform' specified" in str(ex)


@pytest.mark.parametrize(
    ("trigger_config", "expected_exception", "expected_error", "expected_path"),
    [
        pytest.param(
            [{"platform": "not_a_platform"}],
            probatio.Invalid,
            "Invalid trigger 'not_a_platform' specified",
            [0],
            id="unknown_platform",
        ),
        pytest.param(
            [
                {"platform": "event", "event_type": "test_event"},
                {"platform": "event", "event_type": "test_event"},
                {"platform": "automation"},
            ],
            probatio.Invalid,
            "Integration 'automation' does not provide trigger support",
            [2],
            id="no_trigger_support",
        ),
        pytest.param(
            [
                {"platform": "event", "event_type": "test_event"},
                {"platform": "state", "entity_id": "0123456789abcdef0123456789abcdef"},
            ],
            probatio.Invalid,
            "Unknown entity registry entry 0123456789abcdef0123456789abcdef",
            [1],
            id="platform_validator",
        ),
        pytest.param(
            [
                {"platform": "event", "event_type": "test_event"},
                {"platform": "numeric_state", "above": 1},
            ],
            probatio.MultipleInvalid,
            "required key not provided",
            [1, "entity_id"],
            id="platform_schema_path",
        ),
        pytest.param(
            [
                {"platform": "event", "event_type": "test_event"},
                {"platform": "device", "domain": "light", "device_id": "abc"},
            ],
            InvalidDeviceAutomationConfig,
            "Unknown device 'abc'",
            [1],
            id="device_automation",
        ),
    ],
)
async def test_validate_trigger_config_error_path(
    hass: HomeAssistant,
    trigger_config: list[ConfigType],
    expected_exception: type[probatio.Invalid],
    expected_error: str,
    expected_path: list[str | int],
) -> None:
    """Test a probatio.Invalid error is located in the validated triggers."""
    config = cv.TRIGGER_SCHEMA(trigger_config)

    with pytest.raises(probatio.Invalid) as exc_info:
        await async_validate_trigger_config(hass, config)

    assert type(exc_info.value) is expected_exception
    assert exc_info.value.error_message == expected_error
    assert exc_info.value.path == expected_path


async def test_trigger_subtype(hass: HomeAssistant) -> None:
    """Test trigger subtypes."""
    with patch(
        "homeassistant.helpers.trigger.async_get_integration",
        return_value=MagicMock(async_get_platform=AsyncMock()),
    ) as integration_mock:
        await _async_get_trigger_platform(hass, "test.subtype")
        assert integration_mock.call_args == call(hass, "test")


class _MockTrigger(Trigger):
    """Mock modern trigger demonstrating variable-handling.

    Fires when the bus event ``mock_trigger_fire`` is observed, emitting
    an ``extra_var`` in the extra_trigger_payload and a ``rendered_option``
    field containing the result of rendering a config-supplied template
    against the variables the Trigger class has access to at attach time
    — which is none.
    """

    @classmethod
    async def async_validate_config(
        cls, hass: HomeAssistant, config: ConfigType
    ) -> ConfigType:
        """Validate config."""
        return config

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        """Initialize the mock trigger."""
        super().__init__(hass, config)
        self._options = config.options or {}

    async def async_attach_runner(
        self,
        run_action: TriggerActionRunner,
        did_not_trigger: TriggerNotTriggeredReporter | None = None,
    ) -> CALLBACK_TYPE:
        """Attach the trigger to a bus event."""
        raw_template = self._options.get("option_template")
        if raw_template is not None:
            rendered_option = Template(raw_template, self._hass).async_render({})
        else:
            rendered_option = "<no_template>"

        @callback
        def _on_event(event: Any) -> None:
            run_action(
                {
                    "extra_var": "from_extra_payload",
                    "rendered_option": rendered_option,
                },
                "mock fired",
                event.context,
            )

        return self._hass.bus.async_listen("mock_trigger_fire", _on_event)


_BASE_DATA_TEMPLATE = {
    "name": "{{ name }}",
    "via_event": "{{ via_event }}",
    "trigger_id": "{{ trigger.id }}",
    "trigger_idx": "{{ trigger.idx }}",
    "trigger_platform": "{{ trigger.platform }}",
    "trigger_description": "{{ trigger.description }}",
    "this_entity_id": "{{ this.entity_id }}",
}
_LEGACY_TRIGGER = {"platform": "event", "event_type": "test_event"}
_LEGACY_PER_TRIGGER_VARS = {
    "name": "Paulus",
    "via_event": "{{ trigger.event.event_type }}",
}
_LEGACY_EXPECTED = {
    "name": "Paulus",
    "via_event": "test_event",
    "trigger_id": 0,
    "trigger_idx": 0,
    "trigger_platform": "event",
    "trigger_description": "event 'test_event'",
    "this_entity_id": "automation.automation_0",
}
_MODERN_TRIGGER = {
    "platform": "event.received",
    "target": {"entity_id": "event.foo"},
    "options": {"event_type": ["button_press"]},
}
_MODERN_PER_TRIGGER_VARS = {
    "name": "Paulus",
    "via_event": "{{ trigger.entity_id }}",
}
_MODERN_EXPECTED = {
    "name": "Paulus",
    "via_event": "event.foo",
    "trigger_id": 0,
    "trigger_idx": 0,
    "trigger_platform": "event.received",
    "trigger_description": "state of event.foo",
    "this_entity_id": "automation.automation_0",
}
_MOCK_DATA_TEMPLATE = {
    **_BASE_DATA_TEMPLATE,
    "top_level_extra": "{{ extra_var | default('NOT_AT_TOP_LEVEL') }}",
    "trigger_extra_var": "{{ trigger.extra_var }}",
    "trigger_rendered_option": "{{ trigger.rendered_option }}",
    "automation_in_action": "{{ automation_var }}",
    "per_trigger_in_action": "{{ per_trigger_var }}",
}
_MOCK_EXPECTED = {
    "name": "Paulus",
    "via_event": "from_extra_payload",
    "trigger_id": 0,
    "trigger_idx": 0,
    "trigger_platform": "mock_templated_trigger",
    "trigger_description": "mock fired",
    "this_entity_id": "automation.automation_0",
    # New variables emitted by the trigger are wrapped in the
    # trigger dict and not to top level
    "top_level_extra": "NOT_AT_TOP_LEVEL",
    "trigger_extra_var": "from_extra_payload",
    # Variables injected by the user (typically an automation) and per
    # trigger variables are not visible to the trigger
    # Note: It's a documented feature that per trigger variables are
    # not meant to be consumed by the trigger
    "trigger_rendered_option": ("automation=NOT_VISIBLE per_trigger=NOT_VISIBLE"),
    "automation_in_action": "automation_value",
    "per_trigger_in_action": "per_trigger_value",
}


@pytest.mark.parametrize(
    ("automation_extra", "data_template", "expected_data"),
    [
        pytest.param(
            {"trigger": {**_LEGACY_TRIGGER, "variables": _LEGACY_PER_TRIGGER_VARS}},
            _BASE_DATA_TEMPLATE,
            _LEGACY_EXPECTED,
            id="legacy_per_trigger_only",
        ),
        pytest.param(
            {
                "trigger_variables": {"name": "Global", "via_event": "ignored"},
                "trigger": {**_LEGACY_TRIGGER, "variables": _LEGACY_PER_TRIGGER_VARS},
            },
            _BASE_DATA_TEMPLATE,
            _LEGACY_EXPECTED,
            id="legacy_per_trigger_overrides_automation_trigger_variables",
        ),
        pytest.param(
            {
                "variables": {
                    "name": "Global",
                    "via_event": "{{ trigger.event.event_type }}",
                },
                "trigger": {**_LEGACY_TRIGGER, "variables": {"name": "Paulus"}},
            },
            _BASE_DATA_TEMPLATE,
            _LEGACY_EXPECTED,
            id="legacy_per_trigger_overrides_automation_variables",
        ),
        pytest.param(
            {
                "trigger": {
                    **_LEGACY_TRIGGER,
                    "variables": {**_LEGACY_PER_TRIGGER_VARS, "trigger": "ignored"},
                },
            },
            _BASE_DATA_TEMPLATE,
            _LEGACY_EXPECTED,
            id="legacy_per_trigger_cannot_shadow_trigger_payload",
        ),
        pytest.param(
            {"trigger": {**_MODERN_TRIGGER, "variables": _MODERN_PER_TRIGGER_VARS}},
            _BASE_DATA_TEMPLATE,
            _MODERN_EXPECTED,
            id="modern_per_trigger_only",
        ),
        pytest.param(
            {
                "trigger_variables": {"name": "Global", "via_event": "ignored"},
                "trigger": {**_MODERN_TRIGGER, "variables": _MODERN_PER_TRIGGER_VARS},
            },
            _BASE_DATA_TEMPLATE,
            _MODERN_EXPECTED,
            id="modern_per_trigger_overrides_automation_trigger_variables",
        ),
        pytest.param(
            {
                "variables": {
                    "name": "Global",
                    "via_event": "{{ trigger.entity_id }}",
                },
                "trigger": {**_MODERN_TRIGGER, "variables": {"name": "Paulus"}},
            },
            _BASE_DATA_TEMPLATE,
            _MODERN_EXPECTED,
            id="modern_per_trigger_overrides_automation_variables",
        ),
        pytest.param(
            {
                "trigger": {
                    **_MODERN_TRIGGER,
                    "variables": {**_MODERN_PER_TRIGGER_VARS, "trigger": "ignored"},
                },
            },
            _BASE_DATA_TEMPLATE,
            _MODERN_EXPECTED,
            id="modern_per_trigger_cannot_shadow_trigger_payload",
        ),
        pytest.param(
            {
                "trigger_variables": {"automation_var": "automation_value"},
                "trigger": {
                    "platform": "mock_templated_trigger",
                    "options": {
                        "option_template": (
                            "automation={{ automation_var | default('NOT_VISIBLE') }}"
                            " per_trigger="
                            "{{ per_trigger_var | default('NOT_VISIBLE') }}"
                        ),
                    },
                    "variables": {
                        "name": "Paulus",
                        "via_event": "{{ trigger.extra_var }}",
                        "per_trigger_var": "per_trigger_value",
                    },
                },
            },
            _MOCK_DATA_TEMPLATE,
            _MOCK_EXPECTED,
            id="mock_modern_payload_contract",
        ),
    ],
)
async def test_trigger_variables(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    automation_extra: dict[str, Any],
    data_template: dict[str, Any],
    expected_data: dict[str, Any],
) -> None:
    """Test trigger variables and their precedence over other variable sources."""
    hass.states.async_set("event.foo", STATE_UNKNOWN, {"event_type": "button_press"})

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {"_": _MockTrigger}

    mock_integration(hass, MockModule("mock_templated_trigger"))
    mock_platform(
        hass,
        "mock_templated_trigger.trigger",
        Mock(async_get_triggers=async_get_triggers),
    )

    with patch(
        "homeassistant.components.labs.async_is_preview_feature_enabled",
        return_value=True,
    ):
        assert await async_setup_component(
            hass,
            "automation",
            {
                "automation": {
                    **automation_extra,
                    "action": {
                        "service": "test.automation",
                        "data_template": data_template,
                    },
                }
            },
        )

    hass.bus.async_fire("test_event")
    hass.states.async_set(
        "event.foo",
        "2026-05-21T12:00:00+00:00",
        {"event_type": "button_press"},
    )
    hass.bus.async_fire("mock_trigger_fire")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data == expected_data


async def test_if_disabled_trigger_not_firing(
    hass: HomeAssistant, service_calls: list[ServiceCall]
) -> None:
    """Test disabled triggers don't fire."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": [
                    {
                        "platform": "event",
                        "event_type": "enabled_trigger_event",
                    },
                    {
                        "enabled": False,
                        "platform": "event",
                        "event_type": "disabled_trigger_event",
                    },
                ],
                "action": {
                    "service": "test.automation",
                },
            }
        },
    )

    hass.bus.async_fire("disabled_trigger_event")
    await hass.async_block_till_done()
    assert not service_calls

    hass.bus.async_fire("enabled_trigger_event")
    await hass.async_block_till_done()
    assert len(service_calls) == 1


async def test_trigger_enabled_templates(
    hass: HomeAssistant, service_calls: list[ServiceCall]
) -> None:
    """Test triggers enabled by template."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": [
                    {
                        "enabled": "{{ 'some text' }}",
                        "platform": "event",
                        "event_type": "truthy_template_trigger_event",
                    },
                    {
                        "enabled": "{{ 3 == 4 }}",
                        "platform": "event",
                        "event_type": "falsy_template_trigger_event",
                    },
                    {
                        # eg. from a blueprints input defaulting to `false`
                        "enabled": False,
                        "platform": "event",
                        "event_type": "falsy_trigger_event",
                    },
                    {
                        "enabled": "some text",  # eg. from a blueprints input value
                        "platform": "event",
                        "event_type": "truthy_trigger_event",
                    },
                ],
                "action": {
                    "service": "test.automation",
                },
            }
        },
    )

    hass.bus.async_fire("falsy_template_trigger_event")
    await hass.async_block_till_done()
    assert not service_calls

    hass.bus.async_fire("falsy_trigger_event")
    await hass.async_block_till_done()
    assert not service_calls

    hass.bus.async_fire("truthy_template_trigger_event")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    hass.bus.async_fire("truthy_trigger_event")
    await hass.async_block_till_done()
    assert len(service_calls) == 2


async def test_nested_trigger_list(
    hass: HomeAssistant, service_calls: list[ServiceCall]
) -> None:
    """Test triggers within nested list."""

    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": [
                    {
                        "triggers": {
                            "platform": "event",
                            "event_type": "trigger_1",
                        },
                    },
                    {
                        "platform": "event",
                        "event_type": "trigger_2",
                    },
                    {"triggers": []},
                    {"triggers": None},
                    {
                        "triggers": [
                            {
                                "platform": "event",
                                "event_type": "trigger_3",
                            },
                            {
                                "platform": "event",
                                "event_type": "trigger_4",
                            },
                        ],
                    },
                ],
                "action": {
                    "service": "test.automation",
                },
            }
        },
    )

    hass.bus.async_fire("trigger_1")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    hass.bus.async_fire("trigger_2")
    await hass.async_block_till_done()
    assert len(service_calls) == 2

    hass.bus.async_fire("trigger_none")
    await hass.async_block_till_done()
    assert len(service_calls) == 2

    hass.bus.async_fire("trigger_3")
    await hass.async_block_till_done()
    assert len(service_calls) == 3

    hass.bus.async_fire("trigger_4")
    await hass.async_block_till_done()
    assert len(service_calls) == 4


async def test_trigger_enabled_template_limited(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test triggers enabled invalid template."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": [
                    {
                        # only limited template supported
                        "enabled": "{{ states('sensor.limited') }}",
                        "platform": "event",
                        "event_type": "test_event",
                    },
                ],
                "action": {
                    "service": "test.automation",
                },
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert not service_calls
    assert "Error rendering enabled template" in caplog.text


async def test_trigger_alias(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test triggers support aliases."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": [
                    {
                        "alias": "My event",
                        "platform": "event",
                        "event_type": "trigger_event",
                    }
                ],
                "action": {
                    "service": "test.automation",
                    "data_template": {"alias": "{{ trigger.alias }}"},
                },
            }
        },
    )

    hass.bus.async_fire("trigger_event")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["alias"] == "My event"
    assert (
        "Automation trigger 'My event' triggered by event 'trigger_event'"
        in caplog.text
    )


async def test_async_initialize_triggers(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test async_initialize_triggers with different action types."""

    log_cb = MagicMock()

    action_calls = []

    trigger_config = await async_validate_trigger_config(
        hass,
        [
            {
                "platform": "event",
                "event_type": ["trigger_event"],
                "variables": {
                    "name": "Paulus",
                    "via_event": "{{ trigger.event.event_type }}",
                },
            }
        ],
    )

    async def async_action(*args):
        action_calls.append([*args])

    @callback
    def cb_action(*args):
        action_calls.append([*args])

    def non_cb_action(*args):
        action_calls.append([*args])

    for action in (async_action, cb_action, non_cb_action):
        action_calls = []

        unsub = await async_initialize_triggers(
            hass,
            trigger_config,
            action,
            "test",
            "",
            log_cb,
        )
        await hass.async_block_till_done()

        hass.bus.async_fire("trigger_event")
        await hass.async_block_till_done()
        await hass.async_block_till_done()

        assert len(action_calls) == 1
        assert action_calls[0][0]["name"] == "Paulus"
        assert action_calls[0][0]["via_event"] == "trigger_event"
        log_cb.assert_called_once_with(ANY, "Initialized trigger")

        log_cb.reset_mock()
        unsub()


async def test_pluggable_action(
    hass: HomeAssistant, service_calls: list[ServiceCall]
) -> None:
    """Test normal behavior of pluggable actions."""
    update_1 = MagicMock()
    update_2 = MagicMock()
    action_1 = AsyncMock()
    action_2 = AsyncMock()
    trigger_1 = {"domain": "test", "device": "1"}
    trigger_2 = {"domain": "test", "device": "2"}
    variables_1 = {"source": "test 1"}
    variables_2 = {"source": "test 2"}
    context_1 = Context()
    context_2 = Context()

    plug_1 = PluggableAction(update_1)
    plug_2 = PluggableAction(update_2)

    # Verify plug is inactive without triggers
    remove_plug_1 = plug_1.async_register(hass, trigger_1)
    assert not plug_1
    assert not plug_2

    # Verify plug remain inactive with non matching trigger
    remove_attach_2 = PluggableAction.async_attach_trigger(
        hass, trigger_2, action_2, variables_2
    )
    assert not plug_1
    assert not plug_2
    update_1.assert_not_called()
    update_2.assert_not_called()

    # Verify plug is active, and update when matching trigger attaches
    remove_attach_1 = PluggableAction.async_attach_trigger(
        hass, trigger_1, action_1, variables_1
    )
    assert plug_1
    assert not plug_2
    update_1.assert_called()
    update_1.reset_mock()
    update_2.assert_not_called()

    # Verify a non registered plug is inactive
    remove_plug_1()
    assert not plug_1
    assert not plug_2

    # Verify a plug registered to existing trigger is true
    remove_plug_1 = plug_1.async_register(hass, trigger_1)
    assert plug_1
    assert not plug_2

    remove_plug_2 = plug_2.async_register(hass, trigger_2)
    assert plug_1
    assert plug_2

    # Verify no actions should have been triggered so far
    action_1.assert_not_called()
    action_2.assert_not_called()

    # Verify action is triggered with correct data
    await plug_1.async_run(hass, context_1)
    await plug_2.async_run(hass, context_2)
    action_1.assert_called_with(variables_1, context_1)
    action_2.assert_called_with(variables_2, context_2)

    # Verify plug goes inactive if trigger is removed
    remove_attach_1()
    assert not plug_1

    # Verify registry is cleaned when no plugs nor triggers are attached
    assert hass.data[DATA_PLUGGABLE_ACTIONS]
    remove_plug_1()
    remove_plug_2()
    remove_attach_2()
    assert not hass.data[DATA_PLUGGABLE_ACTIONS]
    assert not plug_2


@pytest.mark.parametrize(
    ("remove_count", "expected_calls", "expected_attached"),
    [
        pytest.param(1, ["1", "2"], True, id="itself"),
        pytest.param(2, ["1"], False, id="all"),
    ],
)
async def test_pluggable_action_detach_while_running(
    hass: HomeAssistant,
    remove_count: int,
    expected_calls: list[str],
    expected_attached: bool,
) -> None:
    """Test an action can detach while the plug runs the actions.

    An automation on the trigger may turn itself or another automation off
    from its own actions, which detaches them while the plug runs them.
    """
    trigger = {"domain": "test", "device": "1"}
    plug = PluggableAction()
    plug.async_register(hass, trigger)
    calls: list[str] = []
    removes: list[CALLBACK_TYPE] = []

    async def action_1(variables: dict[str, Any], context: Context | None) -> None:
        calls.append("1")
        for remove in removes[:remove_count]:
            remove()

    async def action_2(variables: dict[str, Any], context: Context | None) -> None:
        calls.append("2")

    removes.append(PluggableAction.async_attach_trigger(hass, trigger, action_1, {}))
    removes.append(PluggableAction.async_attach_trigger(hass, trigger, action_2, {}))

    await plug.async_run(hass)

    assert calls == expected_calls
    assert bool(plug) is expected_attached


class TriggerActionFunctionTypeHelper:
    """Helper for testing different trigger action function types."""

    def __init__(self) -> None:
        """Init helper."""
        self.action_calls = []

    @callback
    def cb_action(self, *args):
        """Callback action."""
        self.action_calls.append([*args])

    def sync_action(self, *args):
        """Sync action."""
        self.action_calls.append([*args])

    async def async_action(self, *args):
        """Async action."""
        self.action_calls.append([*args])


@pytest.mark.parametrize("action_method", ["cb_action", "sync_action", "async_action"])
async def test_platform_multiple_triggers(
    hass: HomeAssistant, action_method: str
) -> None:
    """Test a trigger platform with multiple trigger."""

    class MockTrigger(Trigger):
        """Mock trigger."""

        @classmethod
        async def async_validate_config(
            cls, hass: HomeAssistant, config: ConfigType
        ) -> ConfigType:
            """Validate config."""
            return config

    class MockTrigger1(MockTrigger):
        """Mock trigger 1."""

        async def async_attach_runner(
            self,
            run_action: TriggerActionRunner,
            did_not_trigger: TriggerNotTriggeredReporter | None = None,
        ) -> CALLBACK_TYPE:
            """Attach a trigger."""
            run_action({"extra": "test_trigger_1"}, "trigger 1 desc")

    class MockTrigger2(MockTrigger):
        """Mock trigger 2."""

        async def async_attach_runner(
            self,
            run_action: TriggerActionRunner,
            did_not_trigger: TriggerNotTriggeredReporter | None = None,
        ) -> CALLBACK_TYPE:
            """Attach a trigger."""
            run_action({"extra": "test_trigger_2"}, "trigger 2 desc")

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "_": MockTrigger1,
            "trig_2": MockTrigger2,
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    config_1 = [{"platform": "test"}]
    config_2 = [{"platform": "test.trig_2", "options": {"x": 1}}]
    config_3 = [{"platform": "test.unknown_trig"}]
    assert await async_validate_trigger_config(hass, config_1) == config_1
    assert await async_validate_trigger_config(hass, config_2) == config_2
    with pytest.raises(
        probatio.Invalid, match="Invalid trigger 'test.unknown_trig' specified"
    ):
        await async_validate_trigger_config(hass, config_3)

    log_cb = MagicMock()

    action_helper = TriggerActionFunctionTypeHelper()
    action_method = getattr(action_helper, action_method)

    await async_initialize_triggers(hass, config_1, action_method, "test", "", log_cb)
    await hass.async_block_till_done()
    assert len(action_helper.action_calls) == 1
    assert action_helper.action_calls[0][0] == {
        "trigger": {
            "alias": None,
            "description": "trigger 1 desc",
            "extra": "test_trigger_1",
            "id": "0",
            "idx": "0",
            "platform": "test",
        }
    }
    action_helper.action_calls.clear()

    await async_initialize_triggers(hass, config_2, action_method, "test", "", log_cb)
    await hass.async_block_till_done()
    assert len(action_helper.action_calls) == 1
    assert action_helper.action_calls[0][0] == {
        "trigger": {
            "alias": None,
            "description": "trigger 2 desc",
            "extra": "test_trigger_2",
            "id": "0",
            "idx": "0",
            "platform": "test.trig_2",
        }
    }
    action_helper.action_calls.clear()

    with pytest.raises(KeyError):
        await async_initialize_triggers(
            hass, config_3, action_method, "test", "", log_cb
        )


async def test_platform_legacy_and_new_style_triggers(hass: HomeAssistant) -> None:
    """Test a platform providing a legacy trigger next to new-style triggers."""

    class MockTrigger(Trigger):
        """Mock new-style trigger."""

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
            """Attach a trigger."""
            run_action({"extra": "new_style"}, "new-style desc")
            return lambda: None

    class MockTriggerPlatform:
        """Mock platform with both kinds of triggers."""

        TRIGGER_SCHEMA = cv.TRIGGER_BASE_SCHEMA.extend({"option": str})

        @staticmethod
        async def async_attach_trigger(
            hass: HomeAssistant,
            config: ConfigType,
            action: TriggerActionType,
            trigger_info: TriggerInfo,
        ) -> CALLBACK_TYPE:
            """Attach the legacy trigger."""
            hass.async_run_job(action, {"trigger": {"extra": "legacy"}})
            return lambda: None

        @staticmethod
        async def async_get_triggers(
            hass: HomeAssistant,
        ) -> dict[str, type[Trigger]]:
            """Return the new-style triggers."""
            return {"new_style": MockTrigger}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", MockTriggerPlatform())

    legacy_config = [{"platform": "test", "option": "value"}]
    new_style_config = [{"platform": "test.new_style"}]
    assert await async_validate_trigger_config(hass, legacy_config) == legacy_config
    assert (
        await async_validate_trigger_config(hass, new_style_config) == new_style_config
    )
    assert hass.data[TRIGGERS] == {"test": "test", "test.new_style": "test"}

    action_calls: list[str] = []

    @callback
    def action(run_variables: dict[str, Any], context: Context | None = None) -> None:
        action_calls.append(run_variables["trigger"]["extra"])

    log_cb = MagicMock()
    await async_initialize_triggers(hass, legacy_config, action, "test", "", log_cb)
    await async_initialize_triggers(hass, new_style_config, action, "test", "", log_cb)
    await hass.async_block_till_done()

    assert action_calls == ["legacy", "new_style"]


async def test_platform_migrate_trigger(hass: HomeAssistant) -> None:
    """Test a trigger platform with a migration."""

    OPTIONS_SCHEMA_DICT = {
        probatio.Required("option_1"): str,
        probatio.Optional("option_2"): int,
    }

    class MockTrigger(Trigger):
        """Mock trigger."""

        @classmethod
        async def async_validate_complete_config(
            cls, hass: HomeAssistant, complete_config: ConfigType
        ) -> ConfigType:
            """Validate complete config."""
            complete_config = move_top_level_schema_fields_to_options(
                complete_config, OPTIONS_SCHEMA_DICT
            )
            return await super().async_validate_complete_config(hass, complete_config)

        @classmethod
        async def async_validate_config(
            cls, hass: HomeAssistant, config: ConfigType
        ) -> ConfigType:
            """Validate config."""
            return config

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "_": MockTrigger,
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    config_1 = [{"platform": "test", "option_1": "value_1", "option_2": 2}]
    config_2 = [{"platform": "test", "option_1": "value_1"}]
    config_3 = [{"platform": "test", "options": {"option_1": "value_1", "option_2": 2}}]
    config_4 = [{"platform": "test", "options": {"option_1": "value_1"}}]

    assert await async_validate_trigger_config(hass, config_1) == config_3
    assert await async_validate_trigger_config(hass, config_2) == config_4
    assert await async_validate_trigger_config(hass, config_3) == config_3
    assert await async_validate_trigger_config(hass, config_4) == config_4


async def test_platform_backwards_compatibility_for_new_style_configs(
    hass: HomeAssistant,
) -> None:
    """Test backwards compatibility for old-style triggers with new-style configs."""

    class MockTriggerPlatform:
        """Mock trigger platform."""

        TRIGGER_SCHEMA = cv.TRIGGER_BASE_SCHEMA.extend(
            {
                probatio.Required("option_1"): str,
                probatio.Optional("option_2"): int,
            }
        )

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", MockTriggerPlatform())

    config_old_style = [{"platform": "test", "option_1": "value_1", "option_2": 2}]
    result = await async_validate_trigger_config(hass, config_old_style)
    assert result == config_old_style

    config_new_style = [
        {"platform": "test", "options": {"option_1": "value_1", "option_2": 2}}
    ]
    result = await async_validate_trigger_config(hass, config_new_style)
    assert result == config_old_style


def _fire_state_trigger(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Fire a state trigger."""
    hass.states.async_set("light.test", "on")


def _fire_event_trigger(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Fire an event trigger."""
    hass.bus.async_fire("test_event")


def _fire_time_pattern_trigger(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Fire a time pattern trigger."""
    freezer.tick(60)
    async_fire_time_changed(hass)


@pytest.mark.parametrize(
    ("trigger", "fire_trigger"),
    [
        pytest.param(
            {"trigger": "state", "options": {"entity_id": "light.test"}},
            _fire_state_trigger,
            id="state",
        ),
        pytest.param(
            {"trigger": "event", "options": {"event_type": "test_event"}},
            _fire_event_trigger,
            id="event",
        ),
        pytest.param(
            {"trigger": "time_pattern", "options": {"minutes": "*"}},
            _fire_time_pattern_trigger,
            id="time_pattern",
        ),
    ],
)
@pytest.mark.parametrize(
    ("base_keys", "expected_data"),
    [
        pytest.param({}, [{"name": "not set"}], id="no_base_keys"),
        pytest.param(
            {"variables": {"name": "from_trigger"}},
            [{"name": "from_trigger"}],
            id="variables",
        ),
        pytest.param({"enabled": True}, [{"name": "not set"}], id="enabled"),
        pytest.param({"enabled": False}, [], id="disabled"),
        pytest.param(
            {"enabled": "{{ 3 == 3 }}"}, [{"name": "not set"}], id="enabled_template"
        ),
        pytest.param({"enabled": "{{ 3 == 4 }}"}, [], id="disabled_template"),
        pytest.param(
            {
                "alias": "Test trigger",
                "id": "test_id",
                "variables": {"name": "{{ trigger.id }}"},
                "enabled": "{{ 3 == 3 }}",
            },
            [{"name": "test_id"}],
            id="all_base_keys",
        ),
    ],
)
async def test_legacy_trigger_new_style_config_base_keys(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    service_calls: list[ServiceCall],
    trigger: ConfigType,
    fire_trigger: Callable[[HomeAssistant, FrozenDateTimeFactory], None],
    base_keys: ConfigType,
    expected_data: list[dict[str, Any]],
) -> None:
    """Test the base keys of old-style triggers with new-style configs."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "alias": "test",
                "triggers": {**trigger, **base_keys},
                "actions": {
                    "action": "test.automation",
                    "data": {"name": "{{ name | default('not set') }}"},
                },
            }
        },
    )
    assert hass.states.get("automation.test").state == STATE_ON

    fire_trigger(hass, freezer)
    await hass.async_block_till_done()

    assert [service_call.data for service_call in service_calls] == expected_data

    # Detach the trigger, the time pattern trigger would leave a timer behind
    await hass.services.async_call(
        "automation", "turn_off", {"entity_id": "automation.test"}, blocking=True
    )


@pytest.mark.parametrize(
    "trigger_config",
    [
        pytest.param(
            {"trigger": "state", "options": {"entity_id": "light.test"}}, id="state"
        ),
        pytest.param({"trigger": "time", "options": {"at": "10:00:00"}}, id="time"),
        pytest.param({"trigger": "sun", "options": {"event": "sunset"}}, id="sun"),
    ],
)
@pytest.mark.parametrize(
    ("top_level", "options", "expected_paths"),
    [
        pytest.param({}, {"alias": "inner"}, [[0, "options", "alias"]], id="alias"),
        pytest.param({}, {"enabled": False}, [[0, "options", "enabled"]], id="enabled"),
        pytest.param({}, {"id": "inner"}, [[0, "options", "id"]], id="id"),
        pytest.param(
            {},
            {"variables": {"name": "inner"}},
            [[0, "options", "variables"]],
            id="variables",
        ),
        pytest.param({}, {"note": "inner"}, [[0, "options", "note"]], id="note"),
        pytest.param({}, {"alias": 5}, [[0, "options", "alias"]], id="invalid_alias"),
        pytest.param(
            {"alias": "outer", "id": "outer", "enabled": True},
            {"alias": "inner", "id": "inner", "enabled": False},
            [[0, "options", "alias"], [0, "options", "id"], [0, "options", "enabled"]],
            id="also_at_top_level",
        ),
    ],
)
async def test_base_key_not_valid_in_options(
    hass: HomeAssistant,
    trigger_config: ConfigType,
    top_level: ConfigType,
    options: ConfigType,
    expected_paths: list[list[str | int]],
) -> None:
    """Test old-style and new-style triggers reject the base keys in options."""
    config = {
        **trigger_config,
        **top_level,
        "options": {**trigger_config["options"], **options},
    }

    with pytest.raises(probatio.MultipleInvalid) as exc_info:
        await async_validate_trigger_config(hass, cv.TRIGGER_SCHEMA([config]))

    assert [
        (type(err), err.path, err.error_message) for err in exc_info.value.errors
    ] == [
        (probatio.ExtraKeysInvalid, path, "not a valid option")
        for path in expected_paths
    ]


@pytest.mark.parametrize(
    ("config", "expected_errors"),
    [
        pytest.param(
            {"trigger": "state", "options": {"platform": "time", "at": "10:00:00"}},
            [
                (probatio.ExtraKeysInvalid, [0, "options", "at"], "not a valid option"),
                (
                    probatio.RequiredFieldInvalid,
                    [0, "options", "entity_id"],
                    "required key not provided",
                ),
                (
                    probatio.ExtraKeysInvalid,
                    [0, "options", "platform"],
                    "not a valid option",
                ),
            ],
            id="state_with_fields_of_time",
        ),
        pytest.param(
            {
                "trigger": "state",
                "options": {"platform": "time", "entity_id": "light.test"},
            },
            [
                (
                    probatio.ExtraKeysInvalid,
                    [0, "options", "platform"],
                    "not a valid option",
                )
            ],
            id="state",
        ),
        pytest.param(
            {"trigger": "sun", "options": {"platform": "time", "event": "sunset"}},
            [
                (
                    probatio.ExtraKeysInvalid,
                    [0, "options", "platform"],
                    "not a valid option",
                )
            ],
            id="sun",
        ),
    ],
)
async def test_platform_not_valid_in_options(
    hass: HomeAssistant,
    config: ConfigType,
    expected_errors: list[tuple[type[probatio.Invalid], list[str | int], str]],
) -> None:
    """Test platform in options does not change the trigger which is validated."""
    with pytest.raises(probatio.MultipleInvalid) as exc_info:
        await async_validate_trigger_config(hass, cv.TRIGGER_SCHEMA([config]))

    assert [
        (type(err), err.path, err.error_message) for err in exc_info.value.errors
    ] == expected_errors


class _MockLegacySchemaTriggerPlatform:
    """Mock legacy trigger platform with a schema."""

    TRIGGER_SCHEMA = cv.TRIGGER_BASE_SCHEMA.extend(
        {
            probatio.Required("option_1"): str,
            probatio.Optional("option_2"): int,
        }
    )


class _MockLegacyValidatorTriggerPlatform:
    """Mock legacy trigger platform with a validator."""

    @staticmethod
    async def async_validate_trigger_config(
        hass: HomeAssistant, config: ConfigType
    ) -> ConfigType:
        """Validate config."""
        return _MockLegacySchemaTriggerPlatform.TRIGGER_SCHEMA(config)


@pytest.mark.parametrize(
    "platform",
    [
        pytest.param(_MockLegacySchemaTriggerPlatform, id="schema"),
        pytest.param(_MockLegacyValidatorTriggerPlatform, id="validator"),
    ],
)
@pytest.mark.parametrize(
    ("config", "expected_errors"),
    [
        pytest.param(
            {"platform": "test", "options": {"option_1": "value_1", "option_2": "x"}},
            [([0, "options", "option_2"], "expected int at '[0].options.option_2'")],
            id="field_in_options",
        ),
        pytest.param(
            {"platform": "test", "options": {"option_1": 1, "option_2": "x"}},
            [
                ([0, "options", "option_1"], "expected str at '[0].options.option_1'"),
                ([0, "options", "option_2"], "expected int at '[0].options.option_2'"),
            ],
            id="multiple_fields_in_options",
        ),
        pytest.param(
            {"platform": "test", "options": {"option_1": "value_1", "unknown": 1}},
            [
                (
                    [0, "options", "unknown"],
                    "not a valid option at '[0].options.unknown'",
                )
            ],
            id="unknown_field_in_options",
        ),
        pytest.param(
            {"platform": "test", "options": {"option_2": 2}},
            [
                (
                    [0, "options", "option_1"],
                    "required key not provided at '[0].options.option_1'",
                )
            ],
            id="missing_field",
        ),
        pytest.param(
            {"platform": "test", "option_1": "value_1", "option_2": "x"},
            [([0, "option_2"], "expected int at '[0].option_2'")],
            id="field_at_top_level",
        ),
    ],
)
async def test_legacy_platform_new_style_config_error_paths(
    hass: HomeAssistant,
    platform: type,
    config: ConfigType,
    expected_errors: list[tuple[list[Any], str]],
) -> None:
    """Test errors of old-style triggers are reported where the fields were set."""
    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", platform())

    with pytest.raises(probatio.MultipleInvalid) as exc_info:
        await async_validate_trigger_config(hass, [config])

    assert [(err.path, str(err)) for err in exc_info.value.errors] == expected_errors


@pytest.mark.parametrize(
    ("config", "expected_errors"),
    [
        pytest.param(
            {"platform": "test", "option_1": "value_1", "option_2": "x"},
            [([0, "option_2"], "expected int at '[0].option_2'")],
            id="field_at_top_level",
        ),
        pytest.param(
            {"platform": "test", "option_1": 1, "option_2": "x"},
            [
                ([0, "option_1"], "expected str at '[0].option_1'"),
                ([0, "option_2"], "expected int at '[0].option_2'"),
            ],
            id="multiple_fields_at_top_level",
        ),
        pytest.param(
            {"platform": "test", "option_2": 2},
            [([0, "option_1"], "required key not provided at '[0].option_1'")],
            id="missing_field",
        ),
        pytest.param(
            {"platform": "test", "options": {"option_2": 2}},
            [
                (
                    [0, "options", "option_1"],
                    "required key not provided at '[0].options.option_1'",
                )
            ],
            id="missing_field_in_options",
        ),
        pytest.param(
            {"platform": "test", "options": {"option_1": "value_1", "option_2": "x"}},
            [([0, "options", "option_2"], "expected int at '[0].options.option_2'")],
            id="field_in_options",
        ),
    ],
)
async def test_platform_migrate_trigger_error_paths(
    hass: HomeAssistant,
    config: ConfigType,
    expected_errors: list[tuple[list[Any], str]],
) -> None:
    """Test errors of migrated triggers are reported where the fields were set."""

    OPTIONS_SCHEMA_DICT = {
        probatio.Required("option_1"): str,
        probatio.Optional("option_2"): int,
    }

    class MockTrigger(Trigger):
        """Mock trigger."""

        @classmethod
        async def async_validate_complete_config(
            cls, hass: HomeAssistant, complete_config: ConfigType
        ) -> ConfigType:
            """Validate complete config."""
            with validate_top_level_schema_fields_in_options(
                complete_config, OPTIONS_SCHEMA_DICT
            ) as moved_config:
                return await super().async_validate_complete_config(hass, moved_config)

        @classmethod
        async def async_validate_config(
            cls, hass: HomeAssistant, config: ConfigType
        ) -> ConfigType:
            """Validate config."""
            return probatio.Schema({"options": OPTIONS_SCHEMA_DICT})(config)

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "_": MockTrigger,
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    with pytest.raises(probatio.MultipleInvalid) as exc_info:
        await async_validate_trigger_config(hass, [config])

    assert [(err.path, str(err)) for err in exc_info.value.errors] == expected_errors


async def test_get_trigger_platform_registers_triggers(
    hass: HomeAssistant,
) -> None:
    """Test _async_get_trigger_platform registers triggers and notifies subscribers."""

    class MockTrigger(Trigger):
        """Mock trigger."""

        async def async_attach_runner(
            self,
            run_action: TriggerActionRunner,
            did_not_trigger: TriggerNotTriggeredReporter | None = None,
        ) -> CALLBACK_TYPE:
            return lambda: None

    async def async_get_triggers(
        hass: HomeAssistant,
    ) -> dict[str, type[Trigger]]:
        return {"trig_a": MockTrigger, "trig_b": MockTrigger}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    subscriber_events: list[set[str]] = []

    async def subscriber(new_triggers: set[str]) -> None:
        subscriber_events.append(new_triggers)

    trigger.async_subscribe_platform_events(hass, subscriber)

    assert "test.trig_a" not in hass.data[TRIGGERS]
    assert "test.trig_b" not in hass.data[TRIGGERS]

    # First call registers all triggers from the platform and notifies subscribers
    await _async_get_trigger_platform(hass, "test.trig_a")

    assert hass.data[TRIGGERS]["test.trig_a"] == "test"
    assert hass.data[TRIGGERS]["test.trig_b"] == "test"
    assert hass.data[TRIGGER_CLASSES] == {
        "test.trig_a": MockTrigger,
        "test.trig_b": MockTrigger,
    }
    assert len(subscriber_events) == 1
    assert subscriber_events[0] == {"test.trig_a", "test.trig_b"}

    # Subsequent calls are idempotent — no re-registration or re-notification
    await _async_get_trigger_platform(hass, "test.trig_a")
    await _async_get_trigger_platform(hass, "test.trig_b")
    assert len(subscriber_events) == 1


# Trigger keys the sun integration registers besides the legacy ``sun`` trigger.
# These tests mock sun/triggers.yaml, so the modern triggers have no description.
_MODERN_SUN_TRIGGERS = (
    "sun.blue_hour_ended",
    "sun.blue_hour_started",
    "sun.dawn",
    "sun.dusk",
    "sun.elevation_changed",
    "sun.elevation_crossed_threshold",
    "sun.golden_hour_ended",
    "sun.golden_hour_started",
    "sun.midnight_sun_ended",
    "sun.midnight_sun_started",
    "sun.polar_night_ended",
    "sun.polar_night_started",
    "sun.solar_midnight",
    "sun.solar_noon",
    "sun.sunrise",
    "sun.sunset",
)


@pytest.mark.parametrize(
    "sun_trigger_descriptions",
    [
        """
        _:
          fields:
            event:
              example: sunrise
              selector:
                select:
                  options:
                    - sunrise
                    - sunset
            offset:
              visible:
                field: event
                value: sunset
              selector:
                time: null
        """,
        """
        .anchor: &anchor
          - sunrise
          - sunset
        _:
          fields:
            event:
              example: sunrise
              selector:
                select:
                  options: *anchor
            offset:
              visible:
                field: event
                value: sunset
              selector:
                time: null
        """,
    ],
)
async def test_async_get_all_descriptions(
    hass: HomeAssistant,
    sun_trigger_descriptions: str,
) -> None:
    """Test async_get_all_descriptions."""
    tag_trigger_descriptions = """
        _:
          target:
            entity:
              domain: alarm_control_panel
        """
    text_trigger_descriptions = """
        changed:
          target:
            entity:
              domain: text
        """

    assert await async_setup_component(hass, SUN_DOMAIN, {})
    assert await async_setup_component(hass, SYSTEM_HEALTH_DOMAIN, {})
    await hass.async_block_till_done()

    def _load_yaml(fname, secrets=None):
        if fname.endswith("sun/triggers.yaml"):
            trigger_descriptions = sun_trigger_descriptions
        elif fname.endswith("tag/triggers.yaml"):
            trigger_descriptions = tag_trigger_descriptions
        elif fname.endswith("text/triggers.yaml"):
            trigger_descriptions = text_trigger_descriptions
        with io.StringIO(trigger_descriptions) as file:
            return parse_yaml(file)

    with (
        patch(
            "homeassistant.helpers.trigger.descriptions._load_triggers_files",
            side_effect=trigger.descriptions._load_triggers_files,
        ) as proxy_load_triggers_files,
        patch(
            "annotatedyaml.loader.load_yaml",
            side_effect=_load_yaml,
        ),
        patch.object(Integration, "has_triggers", return_value=True),
    ):
        descriptions = await trigger.async_get_all_descriptions(hass)

    # Test we only load triggers.yaml for integrations with triggers,
    # system_health has no triggers
    assert proxy_load_triggers_files.mock_calls[0][1][0] == unordered(
        [
            await async_get_integration(hass, SUN_DOMAIN),
        ]
    )

    # system_health does not have triggers and should not be in descriptions
    expected_descriptions = {
        "sun": {
            "fields": {
                "event": {
                    "example": "sunrise",
                    "selector": {
                        "select": {
                            "custom_value": False,
                            "multiple": False,
                            "options": ["sunrise", "sunset"],
                            "sort": False,
                        }
                    },
                },
                "offset": {
                    "selector": {"time": {}},
                    "visible": {"field": "event", "value": "sunset"},
                },
            }
        },
        # The modern sun triggers have no entry in the mocked triggers.yaml.
        **dict.fromkeys(_MODERN_SUN_TRIGGERS),
    }

    assert descriptions == expected_descriptions

    # Verify the cache returns the same object
    assert await trigger.async_get_all_descriptions(hass) is descriptions

    # Load the tag integration and check a new cache object is created
    assert await async_setup_component(hass, TAG_DOMAIN, {})
    await hass.async_block_till_done()

    with (
        patch(
            "annotatedyaml.loader.load_yaml",
            side_effect=_load_yaml,
        ),
        patch.object(Integration, "has_triggers", return_value=True),
    ):
        new_descriptions = await trigger.async_get_all_descriptions(hass)
    assert new_descriptions is not descriptions
    # The tag trigger should now be present
    expected_descriptions |= {
        "tag": {
            "target": {
                "entity": [
                    {
                        "domain": ["alarm_control_panel"],
                    }
                ],
            },
            "fields": {},
        },
    }
    assert new_descriptions == expected_descriptions

    # Verify the cache returns the same object
    assert await trigger.async_get_all_descriptions(hass) is new_descriptions

    # Load the text integration and check a new cache object is created
    assert await async_setup_component(hass, TEXT_DOMAIN, {})
    await hass.async_block_till_done()

    with (
        patch(
            "annotatedyaml.loader.load_yaml",
            side_effect=_load_yaml,
        ),
        patch.object(Integration, "has_triggers", return_value=True),
    ):
        new_descriptions = await trigger.async_get_all_descriptions(hass)
    assert new_descriptions is not descriptions
    # The text triggers should now be present
    assert new_descriptions == expected_descriptions | {
        "text.changed": {
            "fields": {},
            "target": {
                "entity": [
                    {
                        "domain": [
                            "text",
                        ],
                    },
                ],
            },
        },
    }

    # Verify the cache returns the same object
    assert await trigger.async_get_all_descriptions(hass) is new_descriptions

    await hass.data["entity_components"][SUN_DOMAIN]._async_reset()


@pytest.mark.parametrize(
    ("yaml_error", "expected_message"),
    [
        (
            FileNotFoundError("Blah"),
            "Unable to find triggers.yaml for the sun integration",
        ),
        (
            HomeAssistantError("Test error"),
            "Unable to parse triggers.yaml for the sun integration: Test error",
        ),
    ],
)
async def test_async_get_all_descriptions_with_yaml_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    yaml_error: Exception,
    expected_message: str,
) -> None:
    """Test async_get_all_descriptions."""
    assert await async_setup_component(hass, SUN_DOMAIN, {})
    await hass.async_block_till_done()

    def _load_yaml_dict(fname, secrets=None):
        raise yaml_error

    with (
        patch(
            "homeassistant.helpers.trigger.descriptions.load_yaml_dict",
            side_effect=_load_yaml_dict,
        ),
        patch.object(Integration, "has_triggers", return_value=True),
    ):
        descriptions = await trigger.async_get_all_descriptions(hass)

    assert descriptions == {SUN_DOMAIN: None, **dict.fromkeys(_MODERN_SUN_TRIGGERS)}

    assert expected_message in caplog.text

    await hass.data["entity_components"][SUN_DOMAIN]._async_reset()


@pytest.mark.parametrize(
    ("sun_trigger_descriptions", "expected_error"),
    [
        pytest.param(
            """
            _:
              fields: not_a_dict
            """,
            "expected a mapping at '_.fields'",
            id="fields_not_a_dict",
        ),
        pytest.param(
            """
            _:
              fields:
                mode:
                  selector:
                    text:
                duration:
                  visible:
                    field: mode
                    operator: greater_than
                    value: 1
                  selector:
                    duration:
            """,
            "value must be one of",
            id="invalid_visible",
        ),
    ],
)
async def test_async_get_all_descriptions_with_bad_description(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    sun_trigger_descriptions: str,
    expected_error: str,
) -> None:
    """Test async_get_all_descriptions."""
    assert await async_setup_component(hass, SUN_DOMAIN, {})
    await hass.async_block_till_done()

    def _load_yaml(fname, secrets=None):
        with io.StringIO(sun_trigger_descriptions) as file:
            return parse_yaml(file)

    with (
        patch(
            "annotatedyaml.loader.load_yaml",
            side_effect=_load_yaml,
        ),
        patch.object(Integration, "has_triggers", return_value=True),
    ):
        descriptions = await trigger.async_get_all_descriptions(hass)

    assert descriptions == {SUN_DOMAIN: None, **dict.fromkeys(_MODERN_SUN_TRIGGERS)}

    assert (
        f"Unable to parse triggers.yaml for the sun integration: {expected_error}"
    ) in caplog.text

    await hass.data["entity_components"][SUN_DOMAIN]._async_reset()


async def test_invalid_trigger_platform(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test invalid trigger platform."""
    mock_integration(hass, MockModule("test", async_setup=AsyncMock(return_value=True)))
    mock_platform(hass, "test.trigger", MockPlatform())

    await async_setup_component(hass, "test", {})

    assert "Integration test does not provide trigger support, skipping" in caplog.text


_TEST_TRIGGER_DESCRIPTIONS = """
static:
  fields:
    name:
      selector:
        text:
dynamic:
  fields:
    destination:
      required: true
      example: "1/2/3"
      selector:
        text:
          multiple: true
    type:
      selector:
        text:
"""

_TEXT_SELECTOR = {"text": {"multiline": False, "multiple": False}}
_STATIC_DESCRIPTION = {"fields": {"name": {"selector": _TEXT_SELECTOR}}}
_DYNAMIC_STATIC_DESCRIPTION = {
    "fields": {
        "destination": {
            "required": True,
            "example": "1/2/3",
            "selector": {"text": {"multiline": False, "multiple": True}},
        },
        "type": {"selector": _TEXT_SELECTOR},
    },
    "has_dynamic_fields": True,
}


class _MockStaticTrigger(Trigger):
    """Trigger without dynamic fields."""

    async def async_attach_runner(
        self,
        run_action: TriggerActionRunner,
        did_not_trigger: TriggerNotTriggeredReporter | None = None,
    ) -> CALLBACK_TYPE:
        """Attach the trigger."""
        return lambda: None


def _load_test_triggers_yaml(fname: str, secrets: Any = None) -> Any:
    """Load the mocked triggers.yaml of the test integration."""
    if not fname.endswith("test/triggers.yaml"):
        raise FileNotFoundError
    with io.StringIO(_TEST_TRIGGER_DESCRIPTIONS) as file:
        return parse_yaml(file)


async def _setup_dynamic_trigger_platform(
    hass: HomeAssistant, fields_schema_hook: AsyncMock
) -> None:
    """Register a test trigger platform with a dynamic trigger."""

    class MockDynamicTrigger(_MockStaticTrigger):
        """Trigger with dynamic fields."""

        @classmethod
        async def async_get_fields_schema(
            cls, hass: HomeAssistant
        ) -> probatio.Schema | None:
            """Return the dynamic fields schema."""
            return await fields_schema_hook(hass)

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "static": _MockStaticTrigger,
            "dynamic": MockDynamicTrigger,
            "nodesc": _MockStaticTrigger,
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))
    await _async_get_trigger_platform(hass, "test.static")


@pytest.mark.parametrize(
    ("trigger_cls", "expected"),
    [
        pytest.param(_MockStaticTrigger, False, id="no_override"),
        pytest.param(
            type(
                "Dynamic",
                (_MockStaticTrigger,),
                {"async_get_fields_schema": classmethod(AsyncMock(return_value=None))},
            ),
            True,
            id="override",
        ),
        pytest.param(
            type(
                "InheritsOverride",
                (
                    type(
                        "Dynamic",
                        (_MockStaticTrigger,),
                        {
                            "async_get_fields_schema": classmethod(
                                AsyncMock(return_value=None)
                            )
                        },
                    ),
                ),
                {},
            ),
            True,
            id="inherits_override",
        ),
        pytest.param(Mock, False, id="not_a_trigger"),
    ],
)
def test_has_dynamic_fields_schema(trigger_cls: type, expected: bool) -> None:
    """Test detection of triggers overriding async_get_fields_schema."""
    assert has_dynamic_fields_schema(trigger_cls) is expected


@patch("annotatedyaml.loader.load_yaml", side_effect=_load_test_triggers_yaml)
@patch.object(Integration, "has_triggers", return_value=True)
async def test_async_get_all_descriptions_has_dynamic_fields(
    mock_has_triggers: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
) -> None:
    """Test descriptions flag triggers with dynamic fields."""
    fields_schema_hook = AsyncMock(return_value=None)
    await _setup_dynamic_trigger_platform(hass, fields_schema_hook)

    descriptions = await trigger.async_get_all_descriptions(hass)

    assert descriptions == {
        "test.static": _STATIC_DESCRIPTION,
        "test.dynamic": _DYNAMIC_STATIC_DESCRIPTION,
        "test.nodesc": None,
    }
    # The flag is derived from the class, the schema hook is not called
    fields_schema_hook.assert_not_awaited()
    assert await trigger.async_get_all_descriptions(hass) is descriptions


@pytest.mark.parametrize(
    ("fields_schema", "expected_fields"),
    [
        pytest.param(
            probatio.Schema(
                {
                    probatio.Optional("destination"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=["1/2/3"], multiple=True, custom_value=True
                        )
                    ),
                    probatio.Optional("extra", default=5): selector.NumberSelector(
                        selector.NumberSelectorConfig(min=0, max=10)
                    ),
                }
            ),
            {
                "destination": {
                    "required": False,
                    "example": "1/2/3",
                    "selector": {
                        "select": {
                            "options": ["1/2/3"],
                            "multiple": True,
                            "custom_value": True,
                            "sort": False,
                        }
                    },
                },
                "type": {"selector": _TEXT_SELECTOR},
                "extra": {
                    "required": False,
                    "default": 5,
                    "selector": {
                        "number": {
                            "min": 0.0,
                            "max": 10.0,
                            "step": 1.0,
                            "mode": "slider",
                        }
                    },
                },
            },
            id="amend_and_append",
        ),
        pytest.param(None, _DYNAMIC_STATIC_DESCRIPTION["fields"], id="none"),
    ],
)
@patch("annotatedyaml.loader.load_yaml", side_effect=_load_test_triggers_yaml)
@patch.object(Integration, "has_triggers", return_value=True)
async def test_async_get_description(
    mock_has_triggers: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    fields_schema: probatio.Schema | None,
    expected_fields: dict[str, Any],
) -> None:
    """Test getting a description with dynamic fields merged in."""
    fields_schema_hook = AsyncMock(return_value=fields_schema)
    await _setup_dynamic_trigger_platform(hass, fields_schema_hook)
    descriptions = await trigger.async_get_all_descriptions(hass)
    cached_description = descriptions["test.dynamic"]
    cached_description_copy = deepcopy(cached_description)

    description = await async_get_description(hass, "test.dynamic")

    assert description == {"fields": expected_fields, "has_dynamic_fields": True}
    assert list(description["fields"]) == list(expected_fields)
    fields_schema_hook.assert_awaited_once_with(hass)
    # The description cache is not modified
    assert description is not cached_description
    assert cached_description == cached_description_copy
    assert await trigger.async_get_all_descriptions(hass) is descriptions


@pytest.mark.parametrize(
    ("fields_schema_hook", "expected_log"),
    [
        pytest.param(
            AsyncMock(side_effect=ValueError("Boom")),
            "Error getting dynamic fields for trigger test.dynamic",
            id="hook_raises",
        ),
        pytest.param(
            AsyncMock(
                return_value=probatio.Schema({probatio.Optional("bad"): cv.string})
            ),
            "Invalid dynamic fields for trigger test.dynamic: "
            "Field 'bad' must use a selector",
            id="no_selector",
        ),
        pytest.param(
            AsyncMock(
                return_value=probatio.Schema(
                    {
                        probatio.Optional("outer"): data_entry_flow.section(
                            probatio.Schema(
                                {
                                    probatio.Optional("inner"): data_entry_flow.section(
                                        probatio.Schema({})
                                    )
                                }
                            )
                        )
                    }
                )
            ),
            "Invalid dynamic fields for trigger test.dynamic: "
            "Nesting expandable sections is not supported",
            id="serializer_error",
        ),
    ],
)
@patch("annotatedyaml.loader.load_yaml", side_effect=_load_test_triggers_yaml)
@patch.object(Integration, "has_triggers", return_value=True)
async def test_async_get_description_fallback(
    mock_has_triggers: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    fields_schema_hook: AsyncMock,
    expected_log: str,
) -> None:
    """Test the static description is returned when dynamic fields fail."""
    await _setup_dynamic_trigger_platform(hass, fields_schema_hook)
    descriptions = await trigger.async_get_all_descriptions(hass)

    description = await async_get_description(hass, "test.dynamic")

    assert description == _DYNAMIC_STATIC_DESCRIPTION
    assert description is not descriptions["test.dynamic"]
    assert descriptions["test.dynamic"] == _DYNAMIC_STATIC_DESCRIPTION
    assert expected_log in caplog.text


@pytest.mark.parametrize(
    ("trigger_key", "expected"),
    [
        pytest.param("test.static", _STATIC_DESCRIPTION, id="static"),
        pytest.param("test.nodesc", None, id="no_description"),
        pytest.param("test.unknown", None, id="unknown"),
    ],
)
@patch("annotatedyaml.loader.load_yaml", side_effect=_load_test_triggers_yaml)
@patch.object(Integration, "has_triggers", return_value=True)
async def test_async_get_description_without_dynamic_fields(
    mock_has_triggers: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    trigger_key: str,
    expected: dict[str, Any] | None,
) -> None:
    """Test getting a description of a trigger without dynamic fields."""
    fields_schema_hook = AsyncMock(return_value=None)
    await _setup_dynamic_trigger_platform(hass, fields_schema_hook)
    descriptions = await trigger.async_get_all_descriptions(hass)

    description = await async_get_description(hass, trigger_key)

    assert description == expected
    assert description is not descriptions.get(trigger_key) or description is None
    fields_schema_hook.assert_not_awaited()


@patch("annotatedyaml.loader.load_yaml")
@patch.object(Integration, "has_triggers", return_value=True)
async def test_subscribe_triggers(
    mock_has_triggers: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test trigger.async_subscribe_platform_events."""
    sun_trigger_descriptions = """
        _: {}
        """

    def _load_yaml(fname, secrets=None):
        if fname.endswith("sun/triggers.yaml"):
            trigger_descriptions = sun_trigger_descriptions
        else:
            raise FileNotFoundError
        with io.StringIO(trigger_descriptions) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml

    async def broken_subscriber(_):
        """Simulate a broken subscriber."""
        raise Exception("Boom!")  # noqa: TRY002

    trigger_events = []

    async def good_subscriber(new_triggers: set[str]):
        """Simulate a working subscriber."""
        trigger_events.append(new_triggers)

    trigger.async_subscribe_platform_events(hass, broken_subscriber)
    trigger.async_subscribe_platform_events(hass, good_subscriber)

    assert await async_setup_component(hass, "sun", {})
    assert trigger_events == [{"sun", *_MODERN_SUN_TRIGGERS}]
    assert "Error while notifying trigger platform listener" in caplog.text

    await hass.data["entity_components"][SUN_DOMAIN]._async_reset()


@patch("annotatedyaml.loader.load_yaml")
@patch.object(Integration, "has_triggers", return_value=True)
@patch(
    "homeassistant.components.light.trigger.async_get_triggers",
    new=AsyncMock(return_value={}),
)
async def test_subscribe_triggers_no_triggers(
    mock_has_triggers: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test async_subscribe_platform_events skips platforms without triggers."""
    # Return empty triggers.yaml for light integration, the actual trigger descriptions
    # are irrelevant for this test
    light_trigger_descriptions = ""

    def _load_yaml(fname, secrets=None):
        if fname.endswith("light/triggers.yaml"):
            trigger_descriptions = light_trigger_descriptions
        else:
            raise FileNotFoundError
        with io.StringIO(trigger_descriptions) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml

    trigger_events = []

    async def good_subscriber(new_triggers: set[str]):
        """Simulate a working subscriber."""
        trigger_events.append(new_triggers)

    trigger.async_subscribe_platform_events(hass, good_subscriber)

    assert await async_setup_component(hass, "light", {})
    await hass.async_block_till_done()
    assert trigger_events == []


@pytest.mark.parametrize(
    ("trigger_options", "expected_result"),
    [
        # Test validating climate.target_temperature_changed
        # Valid: no limits at all
        (
            {"threshold": {"type": "any"}},
            does_not_raise(),
        ),
        # Valid: numerical limits
        (
            {"threshold": {"type": "above", "value": {"number": 10}}},
            does_not_raise(),
        ),
        (
            {"threshold": {"type": "below", "value": {"number": 90}}},
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 10},
                    "value_max": {"number": 90},
                }
            },
            does_not_raise(),
        ),
        # Valid: entity references
        (
            {"threshold": {"type": "above", "value": {"entity": "sensor.test"}}},
            does_not_raise(),
        ),
        (
            {"threshold": {"type": "below", "value": {"entity": "sensor.test"}}},
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        # Valid: Mix of numerical limits and entity references
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"number": 90},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 10},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        # Test invalid configurations
        (
            # Missing threshold type
            {},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Invalid threshold type
            {"threshold": {"type": "invalid_type"}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must be valid entity id
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "cat"},
                    "value_max": {"entity": "dog"},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        (
            # Above must be smaller than below
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 90},
                    "value_max": {"number": 10},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
    ],
)
async def test_numerical_state_attribute_changed_trigger_config_validation(
    hass: HomeAssistant,
    trigger_options: dict[str, Any],
    expected_result: AbstractContextManager,
) -> None:
    """Test numerical state attribute change trigger config validation."""

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "test_trigger": make_entity_numerical_state_changed_trigger(
                {"test": DomainSpec(value_source="test_attribute")}
            ),
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    with expected_result:
        await async_validate_trigger_config(
            hass,
            [
                {
                    "platform": "test.test_trigger",
                    CONF_TARGET: {TargetKey.ENTITY_ID: "test.test_entity"},
                    CONF_OPTIONS: trigger_options,
                }
            ],
        )


def _make_with_unit_changed_trigger_class() -> type[
    EntityNumericalStateChangedTriggerWithUnitBase
]:
    """Create a concrete WithUnit changed trigger class for testing."""

    class _TestChangedTrigger(
        EntityNumericalStateChangedTriggerWithUnitBase,
    ):
        _base_unit = UnitOfTemperature.CELSIUS
        _domain_specs = {"test": DomainSpec(value_source="test_attribute")}
        _unit_converter = TemperatureConverter

    return _TestChangedTrigger


@pytest.mark.parametrize(
    ("trigger_options", "expected_result"),
    [
        # Valid: no limits at all
        (
            {"threshold": {"type": "any"}},
            does_not_raise(),
        ),
        # Valid: unit provided with numerical limits
        (
            {
                "threshold": {
                    "type": "above",
                    "value": {"number": 10, "unit_of_measurement": "°C"},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "below",
                    "value": {"number": 90, "unit_of_measurement": "°F"},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 10, "unit_of_measurement": "°C"},
                    "value_max": {"number": 90, "unit_of_measurement": "°F"},
                }
            },
            does_not_raise(),
        ),
        # Valid: no unit needed when using entity references
        (
            {"threshold": {"type": "above", "value": {"entity": "sensor.test"}}},
            does_not_raise(),
        ),
        (
            {"threshold": {"type": "below", "value": {"entity": "sensor.test"}}},
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        # Valid: unit only needed for numerical limits, not entity references
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"number": 90, "unit_of_measurement": "°C"},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 10, "unit_of_measurement": "°C"},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        # Invalid: missing threshold type
        (
            {},
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: invalid threshold type
        (
            {"threshold": {"type": "invalid_type"}},
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: numerical limit without unit
        (
            {"threshold": {"type": "above", "value": {"number": 10}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            {"threshold": {"type": "below", "value": {"number": 90}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 90},
                    "value_max": {"number": 90},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: one numerical limit without unit (other is entity)
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 10},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"number": 90},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: invalid unit value
        (
            {
                "threshold": {
                    "type": "above",
                    "value": {"number": 10, "unit_of_measurement": "invalid_unit"},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: Must use valid entity id
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "cat"},
                    "value_max": {"entity": "dog"},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: above must be smaller than below
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 90, "unit_of_measurement": "°C"},
                    "value_max": {"number": 10, "unit_of_measurement": "°F"},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
    ],
)
async def test_numerical_state_attribute_changed_with_unit_trigger_config_validation(
    hass: HomeAssistant,
    trigger_options: dict[str, Any],
    expected_result: AbstractContextManager,
) -> None:
    """Test numerical state attribute change with unit trigger config validation."""
    trigger_cls = _make_with_unit_changed_trigger_class()

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {"test_trigger": trigger_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    with expected_result:
        await async_validate_trigger_config(
            hass,
            [
                {
                    "platform": "test.test_trigger",
                    CONF_TARGET: {TargetKey.ENTITY_ID: "test.test_entity"},
                    CONF_OPTIONS: trigger_options,
                }
            ],
        )


async def test_numerical_state_attribute_changed_error_handling(
    hass: HomeAssistant,
) -> None:
    """Test numerical state attribute change error handling."""
    trigger_cls = make_entity_numerical_state_changed_trigger(
        {"test": DomainSpec(value_source="test_attribute")}
    )

    hass.states.async_set("test.test_entity", "on", {"test_attribute": 20})
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    did_not_trigger_reports: list[NotTriggeredInfo] = []
    unsub = await _arm_numerical_trigger(
        hass,
        trigger_cls,
        {
            "threshold": {
                "type": "between",
                "value_min": {"entity": "sensor.above"},
                "value_max": {"entity": "sensor.below"},
            }
        },
        calls,
        did_not_trigger_reports,
    )

    # Test the trigger works
    hass.states.async_set("sensor.above", "10")
    hass.states.async_set("sensor.below", "90")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert did_not_trigger_reports == []
    calls.clear()

    # Test the trigger fires again when still within limits
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 51})
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert did_not_trigger_reports == []
    calls.clear()

    # Test the trigger does not fire when the from-state is unknown or unavailable
    for from_state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        hass.states.async_set("test.test_entity", from_state)
        hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
        await hass.async_block_till_done()
        assert calls == []
        assert did_not_trigger_reports == []

    # Test the trigger does not fire when the attribute value is outside the limits
    for value in (5, 95):
        hass.states.async_set("test.test_entity", "on", {"test_attribute": value})
        await hass.async_block_till_done()
        assert calls == []
        assert did_not_trigger_reports == []

    # Test the trigger does not fire when the attribute value is missing
    hass.states.async_set("test.test_entity", "on", {})
    await hass.async_block_till_done()
    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        ("entity_value_not_numeric", {"entity_id": "test.test_entity", "value": None})
    ]
    did_not_trigger_reports.clear()

    # Test the trigger does not fire when the attribute value is invalid
    for value in ("cat", None):
        hass.states.async_set("test.test_entity", "on", {"test_attribute": value})
        await hass.async_block_till_done()
        assert calls == []
        assert _reported_reasons(did_not_trigger_reports) == [
            (
                "entity_value_not_numeric",
                {"entity_id": "test.test_entity", "value": value},
            )
        ]
        did_not_trigger_reports.clear()

    # Test the trigger does not fire when the above sensor does not exist
    hass.states.async_remove("sensor.above")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        ("threshold_entity_not_found", {"entity_id": "sensor.above"})
    ]
    did_not_trigger_reports.clear()

    # Test the trigger does not fire when the above sensor state is not numeric
    for invalid_value in ("cat", None):
        hass.states.async_set("sensor.above", invalid_value)
        hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
        hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
        await hass.async_block_till_done()
        assert calls == []
        assert _reported_reasons(did_not_trigger_reports) == [
            (
                "entity_value_not_numeric",
                {"entity_id": "test.test_entity", "value": None},
            ),
            (
                "threshold_value_not_numeric",
                {"entity_id": "sensor.above", "value": str(invalid_value)},
            ),
        ]
        did_not_trigger_reports.clear()

    # Reset the above sensor state to a valid numeric value
    hass.states.async_set("sensor.above", "10")

    # Test the trigger does not fire when the below sensor does not exist
    hass.states.async_remove("sensor.below")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        ("entity_value_not_numeric", {"entity_id": "test.test_entity", "value": None}),
        ("threshold_entity_not_found", {"entity_id": "sensor.below"}),
    ]
    did_not_trigger_reports.clear()

    # Test the trigger does not fire when the below sensor state is not numeric
    for invalid_value in ("cat", None):
        hass.states.async_set("sensor.below", invalid_value)
        hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
        hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
        await hass.async_block_till_done()
        assert calls == []
        assert _reported_reasons(did_not_trigger_reports) == [
            (
                "entity_value_not_numeric",
                {"entity_id": "test.test_entity", "value": None},
            ),
            (
                "threshold_value_not_numeric",
                {"entity_id": "sensor.below", "value": str(invalid_value)},
            ),
        ]
        did_not_trigger_reports.clear()

    unsub()


@pytest.mark.parametrize(
    ("trigger_options", "new_value", "expected_fires"),
    [
        # above — limit is non-inclusive
        ({"threshold": {"type": "above", "value": {"number": 50}}}, 75, True),
        ({"threshold": {"type": "above", "value": {"number": 50}}}, 50, False),
        ({"threshold": {"type": "above", "value": {"number": 50}}}, 25, False),
        # below — limit is non-inclusive
        ({"threshold": {"type": "below", "value": {"number": 50}}}, 25, True),
        ({"threshold": {"type": "below", "value": {"number": 50}}}, 50, False),
        ({"threshold": {"type": "below", "value": {"number": 50}}}, 75, False),
        # between — both limits are inclusive
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            50,
            True,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            20,
            True,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            80,
            True,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            10,
            False,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            90,
            False,
        ),
        # outside — values equal to either bound are inside the between range
        # and therefore do NOT match outside
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            50,
            False,
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            20,
            False,
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            80,
            False,
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            10,
            True,
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            90,
            True,
        ),
        # any — fires on every numerical change regardless of value
        ({"threshold": {"type": "any"}}, 0, True),
        ({"threshold": {"type": "any"}}, 50, True),
        ({"threshold": {"type": "any"}}, 1000, True),
    ],
)
async def test_numerical_state_attribute_changed_trigger_thresholds(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    trigger_options: dict[str, Any],
    new_value: float,
    expected_fires: bool,
) -> None:
    """Test numerical changed trigger above/below/between/outside/any thresholds.

    Verifies that the threshold limits are non-inclusive: a tracked value
    exactly equal to a limit is treated as "not inside" the range.
    """

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "attribute_changed": make_entity_numerical_state_changed_trigger(
                {"test": DomainSpec(value_source="test_attribute")}
            ),
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    # Seed the entity with a starting value that differs from new_value so
    # the changed-transition is always satisfied; the test then exercises
    # the is_valid_state boundary semantics for the new value.
    initial_value = -1 if new_value != -1 else -2
    hass.states.async_set("test.test_entity", "on", {"test_attribute": initial_value})

    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {
                    CONF_PLATFORM: "test.attribute_changed",
                    CONF_TARGET: {TargetKey.ENTITY_ID: "test.test_entity"},
                    CONF_OPTIONS: trigger_options,
                },
                "action": {
                    "service": "test.automation",
                    "data_template": {CONF_ENTITY_ID: "{{ trigger.entity_id }}"},
                },
            }
        },
    )
    assert len(service_calls) == 0

    hass.states.async_set("test.test_entity", "on", {"test_attribute": new_value})
    await hass.async_block_till_done()
    assert len(service_calls) == (1 if expected_fires else 0)


@pytest.mark.parametrize(
    ("adversary_first", "expected_calls"),
    [
        pytest.param(True, 0, id="adversary_first"),
        pytest.param(False, 1, id="trigger_first"),
    ],
)
async def test_numerical_state_trigger_threshold_entity_same_loop_iteration(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    adversary_first: bool,
    expected_calls: int,
) -> None:
    """Test the threshold entity changed synchronously during the value dispatch.

    Threshold entities are read from the live state machine; unlike targeted
    entities, they are not snapshotted in a state view. So when an adversary
    listener changes the threshold synchronously while the tracked value's
    state change is dispatched, the outcome depends on listener order: the
    value rises to 150 while the threshold is 100, which should fire, but if
    the adversary runs first the trigger reads the bumped threshold (200) and
    misses the crossing.
    """

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "attribute_changed": make_entity_numerical_state_changed_trigger(
                {"test": DomainSpec(value_source="test_attribute")}
            ),
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    hass.states.async_set("sensor.threshold", "100")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})

    @callback
    def bump_threshold(event: Event[EventStateChangedData]) -> None:
        """Bump the threshold above the new value when the value changes."""
        if event.data["entity_id"] == "test.test_entity":
            hass.states.async_set("sensor.threshold", "200")

    automation_config = {
        automation.DOMAIN: {
            "trigger": {
                CONF_PLATFORM: "test.attribute_changed",
                CONF_TARGET: {TargetKey.ENTITY_ID: "test.test_entity"},
                CONF_OPTIONS: {
                    "threshold": {
                        "type": "above",
                        "value": {"entity": "sensor.threshold"},
                    }
                },
            },
            "action": {"service": "test.automation"},
        }
    }

    # The listener order in the dispatch follows registration order.
    await _call_in_order(
        [
            lambda: async_setup_component(hass, automation.DOMAIN, automation_config),
            lambda: async_track_state_change_event(
                hass, ["test.test_entity"], bump_threshold
            ),
        ],
        reverse=adversary_first,
    )
    assert len(service_calls) == 0

    # value -> 150. At that instant the threshold is 100, so 150 > 100 should
    # fire; whether it does depends on whether the adversary bumped the
    # threshold to 200 before the trigger evaluated the value change.
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 150})
    await hass.async_block_till_done()
    assert len(service_calls) == expected_calls


async def test_numerical_state_attribute_changed_entity_limit_unit_validation(
    hass: HomeAssistant, service_calls: list[ServiceCall]
) -> None:
    """Test that entity limits with wrong unit are rejected."""

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "attribute_changed": make_entity_numerical_state_changed_trigger(
                {"test": DomainSpec(value_source="test_attribute")},
                valid_unit="%",
            ),
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    hass.states.async_set("test.test_entity", "on", {"test_attribute": 20})

    options = {
        CONF_OPTIONS: {
            "threshold": {
                "type": "between",
                "value_min": {"entity": "sensor.above"},
                "value_max": {"entity": "sensor.below"},
            }
        }
    }

    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {
                    CONF_PLATFORM: "test.attribute_changed",
                    CONF_TARGET: {TargetKey.ENTITY_ID: "test.test_entity"},
                }
                | options,
                "action": {
                    "service": "test.automation",
                    "data_template": {CONF_ENTITY_ID: "{{ trigger.entity_id }}"},
                },
            }
        },
    )

    assert len(service_calls) == 0

    # Test the trigger works with correct unit on limit entities
    hass.states.async_set(
        "sensor.above", "10", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )
    hass.states.async_set(
        "sensor.below", "90", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    service_calls.clear()

    # Test the trigger does not fire when the above sensor has wrong unit
    hass.states.async_set(
        "sensor.above", "10", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "°C"}
    )
    hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    # Test the trigger does not fire when the above sensor has no unit
    hass.states.async_set("sensor.above", "10")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    # Reset the above sensor to correct unit
    hass.states.async_set(
        "sensor.above", "10", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )

    # Test the trigger does not fire when the below sensor has wrong unit
    hass.states.async_set(
        "sensor.below", "90", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "°C"}
    )
    hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    # Test the trigger does not fire when the below sensor has no unit
    hass.states.async_set("sensor.below", "90")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 0


async def test_numerical_state_attribute_changed_with_unit_error_handling(
    hass: HomeAssistant,
) -> None:
    """Test numerical state attribute change with unit conversion error handling."""
    trigger_cls = _make_with_unit_changed_trigger_class()

    # Entity reports in °F, trigger configured in °C with above 20°C, below 30°C
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 68,  # 68°F = 20°C
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()

    numeric_calls: list[dict[str, Any]] = []
    entity_calls: list[dict[str, Any]] = []
    numeric_did_not_trigger_reports: list[NotTriggeredInfo] = []
    entity_did_not_trigger_reports: list[NotTriggeredInfo] = []
    unsubs: list[CALLBACK_TYPE] = []
    unsubs.append(
        await _arm_numerical_trigger(
            hass,
            trigger_cls,
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20, "unit_of_measurement": "°C"},
                    "value_max": {"number": 30, "unit_of_measurement": "°C"},
                }
            },
            numeric_calls,
            numeric_did_not_trigger_reports,
        )
    )
    unsubs.append(
        await _arm_numerical_trigger(
            hass,
            trigger_cls,
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.above"},
                    "value_max": {"entity": "sensor.below"},
                }
            },
            entity_calls,
            entity_did_not_trigger_reports,
        )
    )
    # Both triggers report a non-numeric tracked value identically.
    entity_not_numeric = (
        "entity_value_not_numeric",
        {"entity_id": "test.test_entity", "value": None},
    )

    # 77°F = 25°C, within range (above 20, below 30) - should trigger numerical
    # Entity automation won't trigger because sensor.above/below don't exist yet
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 77,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(numeric_calls) == 1
    assert entity_calls == []
    # The entity-threshold trigger can't resolve its limits yet (sensors absent)
    assert numeric_did_not_trigger_reports == []
    assert _reported_reasons(entity_did_not_trigger_reports) == [
        ("threshold_entity_not_found", {"entity_id": "sensor.above"})
    ]
    numeric_calls.clear()
    entity_did_not_trigger_reports.clear()

    # 59°F = 15°C, below 20°C - should NOT trigger
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 59,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert numeric_calls == entity_calls == []
    assert numeric_did_not_trigger_reports == []
    assert _reported_reasons(entity_did_not_trigger_reports) == [
        ("threshold_entity_not_found", {"entity_id": "sensor.above"})
    ]
    entity_did_not_trigger_reports.clear()

    # 95°F = 35°C, above 30°C - should NOT trigger
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 95,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert numeric_calls == entity_calls == []
    assert numeric_did_not_trigger_reports == []
    assert _reported_reasons(entity_did_not_trigger_reports) == [
        ("threshold_entity_not_found", {"entity_id": "sensor.above"})
    ]
    entity_did_not_trigger_reports.clear()

    # Set up entity limits referencing sensors that report in °F
    hass.states.async_set(
        "sensor.above",
        "68",  # 68°F = 20°C
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT},
    )
    hass.states.async_set(
        "sensor.below",
        "86",  # 86°F = 30°C
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT},
    )

    # 77°F = 25°C, between 20°C and 30°C - should trigger both automations
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 77,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(numeric_calls) == 1
    assert len(entity_calls) == 1
    assert numeric_did_not_trigger_reports == entity_did_not_trigger_reports == []
    numeric_calls.clear()
    entity_calls.clear()

    # Test the trigger does not fire when the attribute value is missing
    hass.states.async_set("test.test_entity", "on", {})
    await hass.async_block_till_done()
    assert numeric_calls == entity_calls == []
    assert _reported_reasons(numeric_did_not_trigger_reports) == [entity_not_numeric]
    assert _reported_reasons(entity_did_not_trigger_reports) == [entity_not_numeric]
    numeric_did_not_trigger_reports.clear()
    entity_did_not_trigger_reports.clear()

    # Test the trigger does not fire when the attribute value is invalid
    for value in ("cat", None):
        hass.states.async_set(
            "test.test_entity",
            "on",
            {
                "test_attribute": value,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
            },
        )
        await hass.async_block_till_done()
        assert numeric_calls == entity_calls == []
        assert _reported_reasons(numeric_did_not_trigger_reports) == [
            (
                "entity_value_not_numeric",
                {"entity_id": "test.test_entity", "value": value},
            )
        ]
        assert _reported_reasons(entity_did_not_trigger_reports) == [
            (
                "entity_value_not_numeric",
                {"entity_id": "test.test_entity", "value": value},
            )
        ]
        numeric_did_not_trigger_reports.clear()
        entity_did_not_trigger_reports.clear()

    # Test the trigger does not fire when the unit is incompatible
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 50,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "invalid_unit",
        },
    )
    await hass.async_block_till_done()
    assert numeric_calls == entity_calls == []
    assert _reported_reasons(numeric_did_not_trigger_reports) == [
        (
            "entity_unit_not_supported",
            {"entity_id": "test.test_entity", "unit": "invalid_unit"},
        )
    ]
    assert _reported_reasons(entity_did_not_trigger_reports) == [
        (
            "entity_unit_not_supported",
            {"entity_id": "test.test_entity", "unit": "invalid_unit"},
        )
    ]
    numeric_did_not_trigger_reports.clear()
    entity_did_not_trigger_reports.clear()

    # Test the trigger does not fire when the above sensor does not exist
    hass.states.async_remove("sensor.above")
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": None,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 50,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert numeric_calls == entity_calls == []
    # The intermediate None reports a non-numeric value on both triggers; the
    # missing threshold entity is reported only by the entity-threshold trigger.
    assert _reported_reasons(numeric_did_not_trigger_reports) == [entity_not_numeric]
    assert _reported_reasons(entity_did_not_trigger_reports) == [
        entity_not_numeric,
        ("threshold_entity_not_found", {"entity_id": "sensor.above"}),
    ]
    numeric_did_not_trigger_reports.clear()
    entity_did_not_trigger_reports.clear()

    # Test the trigger does not fire when the above sensor state is not numeric
    for invalid_value in ("cat", None):
        hass.states.async_set(
            "sensor.above",
            invalid_value,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT},
        )
        hass.states.async_set(
            "test.test_entity",
            "on",
            {
                "test_attribute": None,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
            },
        )
        hass.states.async_set(
            "test.test_entity",
            "on",
            {
                "test_attribute": 50,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
            },
        )
        await hass.async_block_till_done()
        assert numeric_calls == entity_calls == []
        assert _reported_reasons(numeric_did_not_trigger_reports) == [
            entity_not_numeric
        ]
        assert _reported_reasons(entity_did_not_trigger_reports) == [
            entity_not_numeric,
            (
                "threshold_value_not_numeric",
                {"entity_id": "sensor.above", "value": str(invalid_value)},
            ),
        ]
        numeric_did_not_trigger_reports.clear()
        entity_did_not_trigger_reports.clear()

    # Test the trigger does not fire when the above sensor's unit is incompatible
    hass.states.async_set(
        "sensor.above",
        "68",  # 68°F = 20°C
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: "invalid_unit"},
    )
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": None,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 50,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert numeric_calls == entity_calls == []
    assert _reported_reasons(numeric_did_not_trigger_reports) == [entity_not_numeric]
    assert _reported_reasons(entity_did_not_trigger_reports) == [
        entity_not_numeric,
        (
            "threshold_unit_not_supported",
            {"entity_id": "sensor.above", "unit": "invalid_unit"},
        ),
    ]
    numeric_did_not_trigger_reports.clear()
    entity_did_not_trigger_reports.clear()

    # Reset the above sensor state to a valid numeric value
    hass.states.async_set(
        "sensor.above",
        "68",  # 68°F = 20°C
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT},
    )

    # Test the trigger does not fire when the below sensor does not exist
    hass.states.async_remove("sensor.below")
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": None,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 50,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert numeric_calls == entity_calls == []
    assert _reported_reasons(numeric_did_not_trigger_reports) == [entity_not_numeric]
    assert _reported_reasons(entity_did_not_trigger_reports) == [
        entity_not_numeric,
        ("threshold_entity_not_found", {"entity_id": "sensor.below"}),
    ]
    numeric_did_not_trigger_reports.clear()
    entity_did_not_trigger_reports.clear()

    # Test the trigger does not fire when the below sensor state is not numeric
    for invalid_value in ("cat", None):
        hass.states.async_set("sensor.below", invalid_value)
        hass.states.async_set(
            "test.test_entity",
            "on",
            {
                "test_attribute": None,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
            },
        )
        hass.states.async_set(
            "test.test_entity",
            "on",
            {
                "test_attribute": 50,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
            },
        )
        await hass.async_block_till_done()
        assert numeric_calls == entity_calls == []
        assert _reported_reasons(numeric_did_not_trigger_reports) == [
            entity_not_numeric
        ]
        assert _reported_reasons(entity_did_not_trigger_reports) == [
            entity_not_numeric,
            (
                "threshold_value_not_numeric",
                {"entity_id": "sensor.below", "value": str(invalid_value)},
            ),
        ]
        numeric_did_not_trigger_reports.clear()
        entity_did_not_trigger_reports.clear()

    # Test the trigger does not fire when the below sensor's unit is incompatible
    hass.states.async_set(
        "sensor.below",
        "68",  # 68°F = 20°C
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: "invalid_unit"},
    )
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": None,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 50,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert numeric_calls == entity_calls == []
    assert _reported_reasons(numeric_did_not_trigger_reports) == [entity_not_numeric]
    assert _reported_reasons(entity_did_not_trigger_reports) == [
        entity_not_numeric,
        (
            "threshold_unit_not_supported",
            {"entity_id": "sensor.below", "unit": "invalid_unit"},
        ),
    ]
    numeric_did_not_trigger_reports.clear()
    entity_did_not_trigger_reports.clear()

    for unsub in unsubs:
        unsub()


# State-sourced numerical triggers: brightness-style (percentage) and
# temperature-style (with unit conversion to a base unit).
_PERCENT_CHANGED_TRIGGER = make_entity_numerical_state_changed_trigger(
    {"test": DomainSpec()}, "%"
)
_TEMPERATURE_CHANGED_TRIGGER = make_entity_numerical_state_changed_with_unit_trigger(
    {"test": DomainSpec()}, UnitOfTemperature.CELSIUS, TemperatureConverter
)


@pytest.mark.parametrize(
    (
        "trigger_cls",
        "good_unit",
        "bad_state",
        "bad_unit",
        "expected_reason",
        "expected_data",
    ),
    [
        pytest.param(
            _PERCENT_CHANGED_TRIGGER,
            "%",
            "cat",
            "%",
            "entity_value_not_numeric",
            {"entity_id": "test.test_entity", "value": "cat"},
            id="non-numeric",
        ),
        pytest.param(
            _PERCENT_CHANGED_TRIGGER,
            "%",
            "50",
            "kg",
            "entity_unit_not_supported",
            {"entity_id": "test.test_entity", "unit": "kg"},
            id="unsupported-unit",
        ),
        pytest.param(
            _TEMPERATURE_CHANGED_TRIGGER,
            "°C",
            "cat",
            "°C",
            "entity_value_not_numeric",
            {"entity_id": "test.test_entity", "value": "cat"},
            id="with-unit-non-numeric",
        ),
        pytest.param(
            _TEMPERATURE_CHANGED_TRIGGER,
            "°C",
            "50",
            "kg",
            "entity_unit_not_supported",
            {"entity_id": "test.test_entity", "unit": "kg"},
            id="with-unit-incompatible-unit",
        ),
    ],
)
async def test_numerical_trigger_reports_invalid_tracked_value(
    hass: HomeAssistant,
    trigger_cls: type[Trigger],
    good_unit: str,
    bad_state: str,
    bad_unit: str,
    expected_reason: str,
    expected_data: dict[str, Any],
) -> None:
    """Report a non-numeric value or unsupported unit on the tracked entity."""
    calls: list[dict[str, Any]] = []
    did_not_trigger_reports: list[NotTriggeredInfo] = []
    hass.states.async_set(
        "test.test_entity", "10", {EntityStateAttribute.UNIT_OF_MEASUREMENT: good_unit}
    )
    await hass.async_block_till_done()

    unsub = await _arm_numerical_trigger(
        hass,
        trigger_cls,
        {"threshold": {"type": "any"}},
        calls,
        did_not_trigger_reports,
    )

    hass.states.async_set(
        "test.test_entity",
        bad_state,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: bad_unit},
    )
    await hass.async_block_till_done()

    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        (expected_reason, expected_data)
    ]

    unsub()


@pytest.mark.parametrize(
    (
        "trigger_cls",
        "good_unit",
        "threshold_state",
        "threshold_unit",
        "expected_reason",
        "expected_data",
    ),
    [
        pytest.param(
            _PERCENT_CHANGED_TRIGGER,
            "%",
            "cat",
            "%",
            "threshold_value_not_numeric",
            {"entity_id": "sensor.limit", "value": "cat"},
            id="non-numeric",
        ),
        pytest.param(
            _PERCENT_CHANGED_TRIGGER,
            "%",
            "30",
            "kg",
            "threshold_unit_not_supported",
            {"entity_id": "sensor.limit", "unit": "kg"},
            id="unsupported-unit",
        ),
        pytest.param(
            _TEMPERATURE_CHANGED_TRIGGER,
            "°C",
            "cat",
            "°C",
            "threshold_value_not_numeric",
            {"entity_id": "sensor.limit", "value": "cat"},
            id="with-unit-non-numeric",
        ),
        pytest.param(
            _TEMPERATURE_CHANGED_TRIGGER,
            "°C",
            "30",
            "kg",
            "threshold_unit_not_supported",
            {"entity_id": "sensor.limit", "unit": "kg"},
            id="with-unit-incompatible-unit",
        ),
    ],
)
async def test_numerical_trigger_reports_invalid_threshold_entity(
    hass: HomeAssistant,
    trigger_cls: type[Trigger],
    good_unit: str,
    threshold_state: str,
    threshold_unit: str,
    expected_reason: str,
    expected_data: dict[str, Any],
) -> None:
    """Report a non-numeric value or unsupported unit on a threshold entity."""
    calls: list[dict[str, Any]] = []
    did_not_trigger_reports: list[NotTriggeredInfo] = []
    hass.states.async_set(
        "sensor.limit",
        threshold_state,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: threshold_unit},
    )
    hass.states.async_set(
        "test.test_entity", "10", {EntityStateAttribute.UNIT_OF_MEASUREMENT: good_unit}
    )
    await hass.async_block_till_done()

    unsub = await _arm_numerical_trigger(
        hass,
        trigger_cls,
        {"threshold": {"type": "above", "value": {"entity": "sensor.limit"}}},
        calls,
        did_not_trigger_reports,
    )

    hass.states.async_set(
        "test.test_entity", "20", {EntityStateAttribute.UNIT_OF_MEASUREMENT: good_unit}
    )
    await hass.async_block_till_done()

    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        (expected_reason, expected_data)
    ]

    unsub()


async def test_numerical_trigger_reports_single_reason_for_between(
    hass: HomeAssistant,
) -> None:
    """Two invalid between-thresholds yield a single diagnostic for the lower one."""
    calls: list[dict[str, Any]] = []
    did_not_trigger_reports: list[NotTriggeredInfo] = []
    hass.states.async_set(
        "sensor.low", "cat", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )
    hass.states.async_set(
        "sensor.high", "dog", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )
    hass.states.async_set(
        "test.test_entity", "10", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )
    await hass.async_block_till_done()

    unsub = await _arm_numerical_trigger(
        hass,
        _PERCENT_CHANGED_TRIGGER,
        {
            "threshold": {
                "type": "between",
                "value_min": {"entity": "sensor.low"},
                "value_max": {"entity": "sensor.high"},
            }
        },
        calls,
        did_not_trigger_reports,
    )

    hass.states.async_set(
        "test.test_entity", "20", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )
    await hass.async_block_till_done()

    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        ("threshold_value_not_numeric", {"entity_id": "sensor.low", "value": "cat"})
    ]

    unsub()


@pytest.mark.parametrize(
    ("trigger_options", "expected_result"),
    [
        # Valid configurations
        # Don't use the enum in tests to allow testing validation
        # of strings when the source is JSON or YAML
        (
            {"threshold": {"type": "above", "value": {"number": 10}}},
            does_not_raise(),
        ),
        (
            {"threshold": {"type": "above", "value": {"entity": "sensor.test"}}},
            does_not_raise(),
        ),
        (
            {"threshold": {"type": "below", "value": {"number": 90}}},
            does_not_raise(),
        ),
        (
            {"threshold": {"type": "below", "value": {"entity": "sensor.test"}}},
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 10},
                    "value_max": {"number": 90},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 10},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"number": 90},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 10},
                    "value_max": {"number": 90},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 10},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"number": 90},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        # Test verbose choose selector options
        # Test invalid configurations
        (
            # Missing threshold type
            {},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Missing threshold type
            {"threshold": {}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Invalid threshold type
            {"threshold": {"type": "cat"}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide lower limit for ABOVE
            {"threshold": {"type": "above"}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide lower limit for ABOVE
            {"threshold": {"type": "above", "value_min": {"number": 10}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide lower limit for ABOVE
            {"threshold": {"type": "above", "value_max": {"number": 90}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide upper limit for BELOW
            {"threshold": {"type": "below"}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide upper limit for BELOW
            {"threshold": {"type": "below", "value_min": {"number": 10}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide upper limit for BELOW
            {"threshold": {"type": "below", "value_max": {"number": 10}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide upper and lower limits for BETWEEN
            {"threshold": {"type": "between"}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide upper and lower limits for BETWEEN
            {"threshold": {"type": "between", "value_min": {"number": 10}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide upper and lower limits for BETWEEN
            {"threshold": {"type": "between", "value_max": {"number": 90}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide upper and lower limits for OUTSIDE
            {"threshold": {"type": "outside"}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide upper and lower limits for OUTSIDE
            {"threshold": {"type": "outside", "value_min": {"number": 10}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must provide upper and lower limits for OUTSIDE
            {"threshold": {"type": "outside", "value_max": {"number": 90}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            # Must be valid entity id
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "cat"},
                    "value_max": {"entity": "dog"},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        (
            # Min must be smaller than max
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 90},
                    "value_max": {"number": 10},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
    ],
)
async def test_numerical_state_attribute_crossed_threshold_trigger_config_validation(
    hass: HomeAssistant,
    trigger_options: dict[str, Any],
    expected_result: AbstractContextManager,
) -> None:
    """Test numerical state attribute change trigger config validation."""

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "test_trigger": make_entity_numerical_state_crossed_threshold_trigger(
                {"test": DomainSpec(value_source="test_attribute")}
            ),
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    with expected_result:
        await async_validate_trigger_config(
            hass,
            [
                {
                    "platform": "test.test_trigger",
                    CONF_TARGET: {TargetKey.ENTITY_ID: "test.test_entity"},
                    CONF_OPTIONS: trigger_options,
                }
            ],
        )


def _make_with_unit_crossed_threshold_trigger_class() -> type[
    EntityNumericalStateCrossedThresholdTriggerWithUnitBase
]:
    """Create a concrete WithUnit crossed threshold trigger class for testing."""

    class _TestCrossedThresholdTrigger(
        EntityNumericalStateCrossedThresholdTriggerWithUnitBase,
    ):
        _base_unit = UnitOfTemperature.CELSIUS
        _domain_specs = {"test": DomainSpec(value_source="test_attribute")}
        _unit_converter = TemperatureConverter

    return _TestCrossedThresholdTrigger


@pytest.mark.parametrize(
    ("trigger_options", "expected_result"),
    [
        # Valid: unit provided with numerical limits
        (
            {
                "threshold": {
                    "type": "above",
                    "value": {
                        "number": 10,
                        "unit_of_measurement": UnitOfTemperature.CELSIUS,
                    },
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "below",
                    "value": {
                        "number": 90,
                        "unit_of_measurement": UnitOfTemperature.FAHRENHEIT,
                    },
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {
                        "number": 10,
                        "unit_of_measurement": UnitOfTemperature.CELSIUS,
                    },
                    "value_max": {
                        "number": 90,
                        "unit_of_measurement": UnitOfTemperature.FAHRENHEIT,
                    },
                }
            },
            does_not_raise(),
        ),
        # Valid: no unit needed when using entity references
        (
            {
                "threshold": {
                    "type": "above",
                    "value": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"entity": "sensor.test"},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            does_not_raise(),
        ),
        # Invalid: numerical limit without unit
        (
            {"threshold": {"type": "above", "value": {"number": 10}}},
            pytest.raises(probatio.Invalid),
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 10},
                    "value_max": {"number": 90},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: one numerical limit without unit (other is entity)
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 10},
                    "value_max": {"entity": "sensor.test"},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: invalid unit value
        (
            {
                "threshold": {
                    "type": "above",
                    "value": {"number": 10, "unit_of_measurement": "invalid_unit"},
                }
            },
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: missing threshold type
        (
            {},
            pytest.raises(probatio.Invalid),
        ),
        # Invalid: missing threshold type
        (
            {"threshold": {}},
            pytest.raises(probatio.Invalid),
        ),
    ],
)
async def test_numerical_state_attr_crossed_threshold_unit_trigger_config_validation(
    hass: HomeAssistant,
    trigger_options: dict[str, Any],
    expected_result: AbstractContextManager,
) -> None:
    """Test numerical state attribute crossed threshold with unit trigger validation."""
    trigger_cls = _make_with_unit_crossed_threshold_trigger_class()

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {"test_trigger": trigger_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    with expected_result:
        await async_validate_trigger_config(
            hass,
            [
                {
                    "platform": "test.test_trigger",
                    CONF_TARGET: {TargetKey.ENTITY_ID: "test.test_entity"},
                    CONF_OPTIONS: trigger_options,
                }
            ],
        )


async def test_numerical_state_attribute_crossed_threshold_error_handling(
    hass: HomeAssistant,
) -> None:
    """Test numerical state attribute crossed threshold error handling."""
    trigger_cls = make_entity_numerical_state_crossed_threshold_trigger(
        {"test": DomainSpec(value_source="test_attribute")}
    )

    hass.states.async_set("test.test_entity", "on", {"test_attribute": 0})
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    did_not_trigger_reports: list[NotTriggeredInfo] = []
    unsub = await _arm_numerical_trigger(
        hass,
        trigger_cls,
        {
            "threshold": {
                "type": "between",
                "value_min": {"entity": "sensor.lower"},
                "value_max": {"entity": "sensor.upper"},
            }
        },
        calls,
        did_not_trigger_reports,
    )

    # Test the trigger works
    hass.states.async_set("sensor.lower", "10")
    hass.states.async_set("sensor.upper", "90")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert did_not_trigger_reports == []
    calls.clear()

    # Test the trigger does not fire again when still within limits
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 51})
    await hass.async_block_till_done()
    assert calls == []
    assert did_not_trigger_reports == []

    # Test the trigger does not fire when the from-state is unknown or unavailable
    for from_state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        hass.states.async_set("test.test_entity", from_state)
        hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
        await hass.async_block_till_done()
        assert calls == []
        assert did_not_trigger_reports == []

    # Test the trigger does fire when the attribute value is changing from None
    hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert _reported_reasons(did_not_trigger_reports) == [
        ("entity_value_not_numeric", {"entity_id": "test.test_entity", "value": None})
    ]
    calls.clear()
    did_not_trigger_reports.clear()

    # Test the trigger does not fire when the attribute value is outside the limits
    for value in (5, 95):
        hass.states.async_set("test.test_entity", "on", {"test_attribute": value})
        await hass.async_block_till_done()
        assert calls == []
        assert did_not_trigger_reports == []

    # Test the trigger does not fire when the attribute value is missing
    hass.states.async_set("test.test_entity", "on", {})
    await hass.async_block_till_done()
    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        ("entity_value_not_numeric", {"entity_id": "test.test_entity", "value": None})
    ]
    did_not_trigger_reports.clear()

    # Test the trigger does not fire when the attribute value is invalid
    for value in ("cat", None):
        hass.states.async_set("test.test_entity", "on", {"test_attribute": value})
        await hass.async_block_till_done()
        assert calls == []
        assert _reported_reasons(did_not_trigger_reports) == [
            (
                "entity_value_not_numeric",
                {"entity_id": "test.test_entity", "value": value},
            )
        ]
        did_not_trigger_reports.clear()

    # Test the trigger does not fire when the lower sensor does not exist
    hass.states.async_remove("sensor.lower")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        ("threshold_entity_not_found", {"entity_id": "sensor.lower"})
    ]
    did_not_trigger_reports.clear()

    # Test the trigger does not fire when the lower sensor state is not numeric
    for invalid_value in ("cat", None):
        hass.states.async_set("sensor.lower", invalid_value)
        hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
        hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
        await hass.async_block_till_done()
        assert calls == []
        assert _reported_reasons(did_not_trigger_reports) == [
            (
                "entity_value_not_numeric",
                {"entity_id": "test.test_entity", "value": None},
            ),
            (
                "threshold_value_not_numeric",
                {"entity_id": "sensor.lower", "value": str(invalid_value)},
            ),
        ]
        did_not_trigger_reports.clear()

    # Reset the lower sensor state to a valid numeric value
    hass.states.async_set("sensor.lower", "10")

    # Test the trigger does not fire when the upper sensor does not exist
    hass.states.async_remove("sensor.upper")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        ("entity_value_not_numeric", {"entity_id": "test.test_entity", "value": None}),
        ("threshold_entity_not_found", {"entity_id": "sensor.upper"}),
    ]
    did_not_trigger_reports.clear()

    # Test the trigger does not fire when the upper sensor state is not numeric
    for invalid_value in ("cat", None):
        hass.states.async_set("sensor.upper", invalid_value)
        hass.states.async_set("test.test_entity", "on", {"test_attribute": None})
        hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
        await hass.async_block_till_done()
        assert calls == []
        assert _reported_reasons(did_not_trigger_reports) == [
            (
                "entity_value_not_numeric",
                {"entity_id": "test.test_entity", "value": None},
            ),
            (
                "threshold_value_not_numeric",
                {"entity_id": "sensor.upper", "value": str(invalid_value)},
            ),
        ]
        did_not_trigger_reports.clear()

    unsub()


@pytest.mark.parametrize(
    ("trigger_options", "new_value", "expected_fires"),
    [
        # above — limit is non-inclusive, crossing exactly onto the limit does
        # not enter the range
        ({"threshold": {"type": "above", "value": {"number": 50}}}, 75, True),
        ({"threshold": {"type": "above", "value": {"number": 50}}}, 50, False),
        ({"threshold": {"type": "above", "value": {"number": 50}}}, 25, False),
        # below — limit is non-inclusive
        ({"threshold": {"type": "below", "value": {"number": 50}}}, 25, True),
        ({"threshold": {"type": "below", "value": {"number": 50}}}, 50, False),
        ({"threshold": {"type": "below", "value": {"number": 50}}}, 75, False),
        # between — both limits are inclusive
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            50,
            True,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            20,
            True,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            80,
            True,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            10,
            False,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            90,
            False,
        ),
        # outside — values equal to either bound are inside the between range
        # and therefore do NOT match outside (no cross from the inside seed)
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            50,
            False,
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            20,
            False,
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            80,
            False,
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            10,
            True,
        ),
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            90,
            True,
        ),
    ],
)
async def test_numerical_state_attribute_crossed_threshold_trigger_thresholds(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    trigger_options: dict[str, Any],
    new_value: float,
    expected_fires: bool,
) -> None:
    """Test crossed-threshold trigger above/below/between/outside thresholds.

    Verifies the threshold limits are non-inclusive: transitioning to a value
    exactly equal to a limit does not enter the range, so the trigger does
    not fire. For "outside", values equal to either bound are considered
    outside and therefore do cause the trigger to fire.
    """

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "crossed_threshold": make_entity_numerical_state_crossed_threshold_trigger(
                {"test": DomainSpec(value_source="test_attribute")}
            ),
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    # Seed the entity with a value that is NOT in the target range so the
    # transition into the new value is a potential "cross". The seed is
    # chosen per threshold type to ensure is_valid_state(from_state) is
    # False and the seed value differs from any parametrized new_value.
    seed_values = {
        "above": 0,  # 0 is not above 50
        "below": 100,  # 100 is not below 50
        "between": 0,  # 0 is not inside (20, 80)
        "outside": 30,  # 30 is inside (20, 80), i.e. not "outside"
    }
    seed_value = seed_values[trigger_options["threshold"]["type"]]
    hass.states.async_set("test.test_entity", "on", {"test_attribute": seed_value})

    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {
                    CONF_PLATFORM: "test.crossed_threshold",
                    CONF_TARGET: {TargetKey.ENTITY_ID: "test.test_entity"},
                    CONF_OPTIONS: trigger_options,
                },
                "action": {
                    "service": "test.automation",
                    "data_template": {CONF_ENTITY_ID: "{{ trigger.entity_id }}"},
                },
            }
        },
    )
    assert len(service_calls) == 0

    hass.states.async_set("test.test_entity", "on", {"test_attribute": new_value})
    await hass.async_block_till_done()
    assert len(service_calls) == (1 if expected_fires else 0)


async def test_numerical_state_attribute_crossed_threshold_entity_limit_unit_validation(
    hass: HomeAssistant, service_calls: list[ServiceCall]
) -> None:
    """Test that entity limits with wrong unit are rejected for crossed threshold."""

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {
            "crossed_threshold": make_entity_numerical_state_crossed_threshold_trigger(
                {"test": DomainSpec(value_source="test_attribute")},
                valid_unit="%",
            ),
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    hass.states.async_set("test.test_entity", "on", {"test_attribute": 0})

    options = {
        CONF_OPTIONS: {
            "threshold": {
                "type": "between",
                "value_min": {"entity": "sensor.lower"},
                "value_max": {"entity": "sensor.upper"},
            }
        },
    }

    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {
                    CONF_PLATFORM: "test.crossed_threshold",
                    CONF_TARGET: {TargetKey.ENTITY_ID: "test.test_entity"},
                }
                | options,
                "action": {
                    "service": "test.automation",
                    "data_template": {CONF_ENTITY_ID: "{{ trigger.entity_id }}"},
                },
            }
        },
    )

    assert len(service_calls) == 0

    # Test the trigger works with correct unit on limit entities
    hass.states.async_set(
        "sensor.lower", "10", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )
    hass.states.async_set(
        "sensor.upper", "90", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    service_calls.clear()

    # Test the trigger does not fire when the lower sensor has wrong unit
    hass.states.async_set(
        "sensor.lower", "10", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "°C"}
    )
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 0})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    # Test the trigger does not fire when the lower sensor has no unit
    hass.states.async_set("sensor.lower", "10")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 0})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    # Reset the lower sensor to correct unit
    hass.states.async_set(
        "sensor.lower", "10", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"}
    )

    # Test the trigger does not fire when the upper sensor has wrong unit
    hass.states.async_set(
        "sensor.upper", "90", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "°C"}
    )
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 0})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    # Test the trigger does not fire when the upper sensor has no unit
    hass.states.async_set("sensor.upper", "90")
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 0})
    hass.states.async_set("test.test_entity", "on", {"test_attribute": 50})
    await hass.async_block_till_done()
    assert len(service_calls) == 0


async def test_numerical_state_attribute_crossed_threshold_with_unit_error_handling(
    hass: HomeAssistant,
) -> None:
    """Test numerical state attribute crossed threshold with unit conversion."""
    trigger_cls = _make_with_unit_crossed_threshold_trigger_class()

    # Entity reports in °F, trigger configured in °C: above 25°C
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 68,  # 68°F = 20°C, below threshold
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    did_not_trigger_reports: list[NotTriggeredInfo] = []
    unsub = await _arm_numerical_trigger(
        hass,
        trigger_cls,
        {
            "threshold": {
                "type": "above",
                "value": {
                    "number": 25,
                    "unit_of_measurement": UnitOfTemperature.CELSIUS,
                },
            }
        },
        calls,
        did_not_trigger_reports,
    )

    # 80.6°F = 27°C, above 25°C threshold - should trigger
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 80.6,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert did_not_trigger_reports == []
    calls.clear()

    # Still above threshold - should NOT trigger (already crossed)
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 82,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert calls == []
    assert did_not_trigger_reports == []

    # Drop below threshold and cross again
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 68,  # 20°C, below 25°C
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert calls == []
    assert did_not_trigger_reports == []

    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 80.6,  # 27°C, above 25°C again
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert did_not_trigger_reports == []
    calls.clear()

    # Test with incompatible unit - should NOT trigger
    hass.states.async_set(
        "test.test_entity",
        "on",
        {
            "test_attribute": 50,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "invalid_unit",
        },
    )
    await hass.async_block_till_done()
    assert calls == []
    assert _reported_reasons(did_not_trigger_reports) == [
        (
            "entity_unit_not_supported",
            {"entity_id": "test.test_entity", "unit": "invalid_unit"},
        )
    ]
    did_not_trigger_reports.clear()

    unsub()


def _make_trigger(
    hass: HomeAssistant, domain_specs: Mapping[str, DomainSpec]
) -> EntityTriggerBase:
    """Create a minimal EntityTriggerBase subclass with the given domain specs."""

    class _SimpleTrigger(EntityTriggerBase):
        """Minimal concrete trigger for testing entity_filter."""

        _domain_specs = domain_specs

        def is_valid_transition(self, from_state: State, to_state: State) -> bool:
            """Accept any transition."""
            return True

        def is_valid_state(
            self,
            state: State,
            report_not_triggered: NotTriggeredReasonReporter,
        ) -> bool:
            """Accept any state."""
            return True

    config = TriggerConfig(key="test.test_trigger", target={TargetKey.ENTITY_ID: []})
    return _SimpleTrigger(hass, config)


async def test_entity_filter_by_domain_only(hass: HomeAssistant) -> None:
    """Test entity_filter includes entities matching domain, excludes others."""
    trig = _make_trigger(hass, {"sensor": DomainSpec(), "switch": DomainSpec()})

    entities = {
        "sensor.temp",
        "sensor.humidity",
        "switch.light",
        "light.bedroom",
        "cover.garage",
    }
    result = trig.entity_filter(entities)
    assert result == {"sensor.temp", "sensor.humidity", "switch.light"}


async def test_entity_filter_by_device_class(hass: HomeAssistant) -> None:
    """Test entity_filter filters by device_class when specified."""
    trig = _make_trigger(hass, {"sensor": DomainSpec(device_class="humidity")})

    # Set states with device_class attributes
    hass.states.async_set(
        "sensor.humidity_1", "50", {EntityStateAttribute.DEVICE_CLASS: "humidity"}
    )
    hass.states.async_set(
        "sensor.temperature_1", "22", {EntityStateAttribute.DEVICE_CLASS: "temperature"}
    )
    hass.states.async_set("sensor.no_class", "10", {})

    entities = {"sensor.humidity_1", "sensor.temperature_1", "sensor.no_class"}
    result = trig.entity_filter(entities)
    assert result == {"sensor.humidity_1"}


async def test_entity_filter_device_class_unknown_entity(
    hass: HomeAssistant,
) -> None:
    """Test entity_filter excludes entities not in state machine or registry."""
    trig = _make_trigger(hass, {"sensor": DomainSpec(device_class="humidity")})

    # Entity not in state machine and not in entity registry -> Undefined
    entities = {"sensor.nonexistent"}
    result = trig.entity_filter(entities)
    assert result == set()


async def test_entity_filter_multiple_domains_with_device_class(
    hass: HomeAssistant,
) -> None:
    """Test entity_filter with multiple domains, some with device_class filtering."""
    trig = _make_trigger(
        hass,
        {
            "climate": DomainSpec(value_source="current_humidity"),
            "sensor": DomainSpec(device_class="humidity"),
            "weather": DomainSpec(value_source="humidity"),
        },
    )

    hass.states.async_set(
        "sensor.humidity", "60", {EntityStateAttribute.DEVICE_CLASS: "humidity"}
    )
    hass.states.async_set(
        "sensor.temperature", "20", {EntityStateAttribute.DEVICE_CLASS: "temperature"}
    )
    hass.states.async_set("climate.hvac", "heat", {})
    hass.states.async_set("weather.home", "sunny", {})
    hass.states.async_set("light.bedroom", "on", {})

    entities = {
        "sensor.humidity",
        "sensor.temperature",
        "climate.hvac",
        "weather.home",
        "light.bedroom",
    }
    result = trig.entity_filter(entities)
    # sensor.temperature excluded (wrong device_class)
    # light.bedroom excluded (no matching domain)
    assert result == {"sensor.humidity", "climate.hvac", "weather.home"}


async def test_entity_filter_no_device_class_means_match_all_in_domain(
    hass: HomeAssistant,
) -> None:
    """Test that DomainSpec without device_class matches all entities in the domain."""
    trig = _make_trigger(hass, {"cover": DomainSpec()})

    hass.states.async_set(
        "cover.door", "open", {EntityStateAttribute.DEVICE_CLASS: "door"}
    )
    hass.states.async_set(
        "cover.garage", "closed", {EntityStateAttribute.DEVICE_CLASS: "garage"}
    )
    hass.states.async_set("cover.plain", "open", {})

    entities = {"cover.door", "cover.garage", "cover.plain"}
    result = trig.entity_filter(entities)
    assert result == entities


@pytest.mark.parametrize(
    ("domain_specs", "to_states", "from_state", "to_state", "wrong_value_state"),
    [
        pytest.param(
            {"light": DomainSpec()},
            {"on"},
            State("light.bed", "off"),
            State("light.bed", "on"),
            State("light.bed", "off"),
            id="state_based",
        ),
        pytest.param(
            {"light": DomainSpec(value_source="color_mode")},
            {"hs"},
            State("light.bed", "on", {"color_mode": "color_temp"}),
            State("light.bed", "on", {"color_mode": "hs"}),
            State("light.bed", "on", {"color_mode": "rgb"}),
            id="attribute_based",
        ),
        pytest.param(
            "light",
            {"on"},
            State("light.bed", "off"),
            State("light.bed", "on"),
            State("light.bed", "off"),
            id="state_based_domain_string",
        ),
    ],
)
async def test_make_entity_target_state_trigger(
    hass: HomeAssistant,
    domain_specs: Mapping[str, DomainSpec] | str,
    to_states: set[str],
    from_state: State,
    to_state: State,
    wrong_value_state: State,
) -> None:
    """Test make_entity_target_state_trigger with state and attribute."""
    trigger_cls = make_entity_target_state_trigger(domain_specs, to_states=to_states)

    config = TriggerConfig(key="light.turned_on", target={"entity_id": "light.bed"})
    trig = trigger_cls(hass, config)

    # Value changed to target — valid
    assert trig.is_valid_transition(from_state, to_state)
    assert trig.is_valid_state(to_state, _report_not_triggered_noop)

    # Value did not change — not a valid transition
    assert not trig.is_valid_transition(from_state, from_state)

    # Value not in to_states — not valid
    assert not trig.is_valid_state(wrong_value_state, _report_not_triggered_noop)


@pytest.mark.parametrize(
    (
        "domain_specs",
        "from_states",
        "to_states",
        "from_state",
        "to_state",
        "wrong_from",
        "wrong_to",
    ),
    [
        pytest.param(
            {"climate": DomainSpec()},
            {"off"},
            {"heat"},
            State("climate.living", "off"),
            State("climate.living", "heat"),
            State("climate.living", "cool"),
            State("climate.living", "cool"),
            id="state_based",
        ),
        pytest.param(
            {"climate": DomainSpec(value_source="hvac_action")},
            {"idle"},
            {"heating"},
            State("climate.living", "heat", {"hvac_action": "idle"}),
            State("climate.living", "heat", {"hvac_action": "heating"}),
            State("climate.living", "heat", {"hvac_action": "heating"}),
            State("climate.living", "heat", {"hvac_action": "idle"}),
            id="attribute_based",
        ),
    ],
)
async def test_make_entity_transition_trigger(
    hass: HomeAssistant,
    domain_specs: Mapping[str, DomainSpec],
    from_states: set[str],
    to_states: set[str],
    from_state: State,
    to_state: State,
    wrong_from: State,
    wrong_to: State,
) -> None:
    """Test make_entity_transition_trigger with state and attribute-based DomainSpec."""
    trigger_cls = make_entity_transition_trigger(
        domain_specs, from_states=from_states, to_states=to_states
    )

    config = TriggerConfig(
        key="climate.hvac_action", target={"entity_id": "climate.living"}
    )
    trig = trigger_cls(hass, config)

    # Valid transition
    assert trig.is_valid_transition(from_state, to_state)
    assert trig.is_valid_state(to_state, _report_not_triggered_noop)

    # Wrong origin (not in from_states)
    assert not trig.is_valid_transition(wrong_from, to_state)

    # Wrong target (not in to_states)
    assert not trig.is_valid_state(wrong_to, _report_not_triggered_noop)

    # No change in tracked value — not a valid transition
    assert not trig.is_valid_transition(from_state, from_state)


@pytest.mark.parametrize(
    ("domain_specs", "origin", "from_state", "to_state", "wrong_from"),
    [
        pytest.param(
            {"climate": DomainSpec()},
            "off",
            State("climate.living", "off"),
            State("climate.living", "heat"),
            State("climate.living", "cool"),
            id="state_based",
        ),
        pytest.param(
            {"climate": DomainSpec(value_source="hvac_action")},
            "idle",
            State("climate.living", "heat", {"hvac_action": "idle"}),
            State("climate.living", "heat", {"hvac_action": "heating"}),
            State("climate.living", "heat", {"hvac_action": "heating"}),
            id="attribute_based",
        ),
    ],
)
async def test_make_entity_origin_state_trigger(
    hass: HomeAssistant,
    domain_specs: Mapping[str, DomainSpec],
    origin: str,
    from_state: State,
    to_state: State,
    wrong_from: State,
) -> None:
    """Test make_entity_origin_state_trigger with state and attribute."""
    trigger_cls = make_entity_origin_state_trigger(domain_specs, from_state=origin)

    config = TriggerConfig(
        key="climate.started_heating", target={"entity_id": "climate.living"}
    )
    trig = trigger_cls(hass, config)

    # Valid: changed from expected origin to something else
    assert trig.is_valid_transition(from_state, to_state)
    assert trig.is_valid_state(to_state, _report_not_triggered_noop)

    # Wrong origin (not the expected from_state)
    assert not trig.is_valid_transition(wrong_from, to_state)

    # No change in tracked value — not a valid transition
    assert not trig.is_valid_transition(from_state, from_state)

    # To-state still matches from_state — not valid
    assert not trig.is_valid_state(from_state, _report_not_triggered_noop)


class _ActivatedTrigger(StatelessEntityTriggerBase):
    """Test trigger leaf for StatelessEntityTriggerBase."""

    _domain_specs = {"test": DomainSpec()}


async def _arm_activated_trigger(
    hass: HomeAssistant,
    entity_ids: list[str],
    calls: list[dict[str, Any]],
) -> CALLBACK_TYPE:
    """Set up _ActivatedTrigger via async_initialize_triggers."""

    async def async_get_triggers(
        hass: HomeAssistant,
    ) -> dict[str, type[Trigger]]:
        return {"activated": _ActivatedTrigger}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    trigger_config = {
        CONF_PLATFORM: "test.activated",
        CONF_TARGET: {TargetKey.ENTITY_ID: entity_ids},
    }

    log = logging.getLogger(__name__)

    @callback
    def action(run_variables: dict[str, Any], context: Context | None = None) -> None:
        calls.append(run_variables["trigger"])

    validated_config = await async_validate_trigger_config(hass, [trigger_config])
    return await async_initialize_triggers(
        hass,
        validated_config,
        action,
        domain="test",
        name="test_activated",
        log_cb=log.log,
    )


@pytest.mark.parametrize(
    ("initial_state", "sequence", "expected_calls"),
    [
        (STATE_UNKNOWN, ["2026-05-06T12:00:00+00:00", "2026-05-06T12:00:01+00:00"], 2),
        (STATE_UNAVAILABLE, ["2026-05-06T12:00:00+00:00"], 0),
        ("2026-05-06T12:00:00+00:00", [STATE_UNAVAILABLE], 0),
        ("2026-05-06T12:00:00+00:00", [STATE_UNKNOWN], 0),
        ("2026-05-06T12:00:00+00:00", ["2026-05-06T12:00:00+00:00"], 0),
    ],
)
async def test_stateless_entity_trigger(
    hass: HomeAssistant,
    initial_state: str,
    sequence: list[str],
    expected_calls: int,
) -> None:
    """Test StatelessEntityTriggerBase end-to-end via a mocked platform.

    StatelessEntityTriggerBase covers entities (buttons, scenes,
    doorbells, events) that have no meaningful prior state — STATE_UNKNOWN
    must be a valid origin so the first activation after startup fires,
    but UNAVAILABLE/UNKNOWN are never valid target states.
    """
    entity_id = "test.bell"
    hass.states.async_set(entity_id, initial_state)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_activated_trigger(hass, [entity_id], calls)

    for state in sequence:
        hass.states.async_set(entity_id, state)
        await hass.async_block_till_done()

    assert len(calls) == expected_calls

    unsub()


class _OffToOnTrigger(EntityTriggerBase):
    """Test trigger that fires when state becomes 'on'."""

    _domain_specs = {"test": DomainSpec()}

    def is_valid_transition(self, from_state: State, to_state: State) -> bool:
        """Valid if transitioning from a non-'on' state."""
        if from_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return False
        return from_state.state != STATE_ON

    def is_valid_state(
        self,
        state: State,
        report_not_triggered: NotTriggeredReasonReporter,
    ) -> bool:
        """Valid if the state is 'on'."""
        return state.state == STATE_ON


async def _arm_off_to_on_trigger(
    hass: HomeAssistant,
    entity_ids: list[str],
    behavior: str,
    calls: list[dict[str, Any]],
    duration: dict[str, int] | None,
    target: dict[str, Any] | None = None,
) -> CALLBACK_TYPE:
    """Set up _OffToOnTrigger via async_initialize_triggers.

    The trigger targets `entity_ids` directly, unless an explicit `target`
    configuration is given.
    """

    async def async_get_triggers(
        hass: HomeAssistant,
    ) -> dict[str, type[Trigger]]:
        return {"off_to_on": _OffToOnTrigger}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    options: dict[str, Any] = {ATTR_BEHAVIOR: behavior}
    if duration is not None:
        options[CONF_FOR] = duration

    trigger_config = {
        CONF_PLATFORM: "test.off_to_on",
        CONF_TARGET: target
        if target is not None
        else {TargetKey.ENTITY_ID: entity_ids},
        CONF_OPTIONS: options,
    }

    log = logging.getLogger(__name__)

    @callback
    def action(run_variables: dict[str, Any], context: Context | None = None) -> None:
        calls.append(run_variables["trigger"])

    validated_config = await async_validate_trigger_config(hass, [trigger_config])
    return await async_initialize_triggers(
        hass,
        validated_config,
        action,
        domain="test",
        name="test_off_to_on",
        log_cb=log.log,
    )


@pytest.mark.usefixtures("mock_integration_frame")
async def test_async_initialize_triggers_home_assistant_start_deprecated(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test passing the deprecated home_assistant_start parameter is reported."""
    log = logging.getLogger(__name__)

    @callback
    def action(run_variables: dict[str, Any], context: Context | None = None) -> None:
        pass

    # The parameter no longer has any effect; passing it is logged, not raised.
    assert (
        await async_initialize_triggers(
            hass,
            [],
            action,
            "test",
            "test",
            log.log,
            home_assistant_start=True,
        )
        is None
    )
    assert (
        "passes `home_assistant_start` to `async_initialize_triggers`, which is "
        "deprecated and will be removed in Home Assistant 2027.8" in caplog.text
    )


def _set_or_remove_state(
    hass: HomeAssistant, entity_id: str, state: str | None
) -> None:
    """Set or remove state based on whether state is None."""
    if state is None:
        hass.states.async_remove(entity_id)
    else:
        hass.states.async_set(entity_id, state)


@pytest.mark.parametrize("behavior", [BEHAVIOR_EACH, BEHAVIOR_FIRST, BEHAVIOR_ALL])
async def test_entity_trigger_fires_on_valid_transition(
    hass: HomeAssistant, behavior: str
) -> None:
    """Test EntityTriggerBase fires on a valid transition without duration."""
    entity_id = "test.entity_1"
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_id], behavior, calls, duration=None
    )

    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_id
    assert calls[0]["from_state"].state == STATE_OFF
    assert calls[0]["to_state"].state == STATE_ON
    assert calls[0]["for"] is None

    # Transition back and trigger again
    calls.clear()
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


@pytest.mark.parametrize("behavior", [BEHAVIOR_EACH, BEHAVIOR_FIRST, BEHAVIOR_ALL])
@pytest.mark.parametrize(
    "initial_state",
    [STATE_UNAVAILABLE, STATE_UNKNOWN, None],
    ids=["unavailable", "unknown", "no_state"],
)
async def test_entity_trigger_from_invalid_initial_state(
    hass: HomeAssistant, behavior: str, initial_state: str | None
) -> None:
    """Test trigger does not fire from unavailable, unknown, or no state."""
    entity_id = "test.entity_1"
    _set_or_remove_state(hass, entity_id, initial_state)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_id], behavior, calls, duration=None
    )

    # Transition to "on" from the invalid initial state
    _set_or_remove_state(hass, entity_id, STATE_ON)
    await hass.async_block_till_done()

    # Should NOT fire — transition from invalid state is rejected
    assert len(calls) == 0

    # Now transition back to off and then to on — should fire
    _set_or_remove_state(hass, entity_id, STATE_OFF)
    await hass.async_block_till_done()
    _set_or_remove_state(hass, entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


async def test_entity_trigger_all_requires_all(
    hass: HomeAssistant,
) -> None:
    """Test behavior all: trigger fires only when ALL entities are on."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_ALL, calls, duration=None
    )

    # Turn only A on — not all match, should not fire
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Turn B on — now all match, should fire
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


async def test_entity_trigger_first_same_loop_iteration(
    hass: HomeAssistant,
) -> None:
    """Test behavior first when two entities change in the same loop iteration.

    State change listeners are called synchronously, so when two tracked
    entities turn on as separate updates in the same iteration, entity_a's
    event is evaluated before entity_b's update is applied. entity_a turns on
    first, so the trigger fires exactly once, for entity_a.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration=None
    )

    # entity_a then entity_b turn on as separate updates in the same iteration.
    hass.states.async_set(entity_a, STATE_ON)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    # entity_a was the first to turn on, so the trigger fires once for it.
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_a

    unsub()


async def test_entity_trigger_first_no_fire_on_swap_same_loop_iteration(
    hass: HomeAssistant,
) -> None:
    """Test behavior first when entities swap states in the same loop iteration.

    When one entity is already on and, within a single event loop iteration,
    a second entity turns on and the first turns off, the number of matching
    entities goes 1 -> 2 -> 1 and never reaches zero, so the trigger does not
    fire for the second entity: it was not the first to turn on. State change
    listeners are called synchronously, so entity_b's event is evaluated while
    entity_a is still on (two matches).
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration=None
    )

    # A turns on first — the trigger fires for it.
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1
    calls.clear()

    # B turns on and A turns off in the same event loop iteration.
    hass.states.async_set(entity_b, STATE_ON)
    hass.states.async_set(entity_a, STATE_OFF)
    await hass.async_block_till_done()

    # B was never the first matching entity, so the trigger does not fire.
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_all_same_loop_iteration(
    hass: HomeAssistant,
) -> None:
    """Test behavior all when two entities change in the same loop iteration.

    Both entities turn on in a single event loop iteration. State change
    listeners are called synchronously, so entity_a's event is evaluated
    before entity_b's update is applied: only entity_b's event completes the
    all-match, so the trigger fires exactly once, for entity_b.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_ALL, calls, duration=None
    )

    # entity_a then entity_b turn on as separate updates in the same iteration.
    hass.states.async_set(entity_a, STATE_ON)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    # entity_b completed the all-match, so the trigger fires once, for it.
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_b

    unsub()


async def test_entity_trigger_first_resubscribe_same_loop_iteration(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test behavior first when a registry update causes resubscription.

    A registry update in the same iteration as a first-match makes the target
    tracker resubscribe its state change listener. State change listeners are
    called synchronously, so entity_a's event is dispatched (and the trigger
    fires for it) before the registry-driven resubscription.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration=None
    )

    # entity_a turns on and an unrelated registry entry is created in the
    # same event loop iteration; the registry update makes the target tracker
    # resubscribe its state change listener.
    hass.states.async_set(entity_a, STATE_ON)
    entity_registry.async_get_or_create("test", "test", "unrelated")
    await hass.async_block_till_done()

    # entity_a was the first to turn on, so the trigger fires for it.
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_a

    # entity_b turning on must not fire the trigger: it is not the first.
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


async def test_entity_trigger_first_requires_exactly_one(
    hass: HomeAssistant,
) -> None:
    """Test behavior first: trigger fires only when exactly one entity matches."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration=None
    )

    # Turn A on — exactly one matches, should fire
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1

    # Turn B on — now two match, B's transition should NOT fire
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


@pytest.mark.parametrize(
    "invalid_state",
    [STATE_UNAVAILABLE, STATE_UNKNOWN],
    ids=["unavailable", "unknown"],
)
async def test_entity_trigger_all_ignores_unavailable_and_unknown_entity(
    hass: HomeAssistant, invalid_state: str
) -> None:
    """Test behavior all: unavailable/unknown excluded from all-match.

    With three entities (A=off, B=unavailable, C=off), turning A on should
    not fire because C is still off, so the available entities do not all
    match. Turning C on then fires because all *available* entities (A and C)
    match. Without the exclusion, B would fail the "all match" check.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    entity_c = "test.entity_c"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, invalid_state)
    hass.states.async_set(entity_c, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b, entity_c], BEHAVIOR_ALL, calls, duration=None
    )

    # Turn A on — B is unavailable and skipped, only A is on → all doesn't match
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Turn C on — B is unavailable and skipped, A and C are both on → all match
    hass.states.async_set(entity_c, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_c

    # B recovers to off — now not all available entities match, so
    # turning A off→on should NOT fire
    calls.clear()
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set(entity_a, STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


@pytest.mark.parametrize(
    "invalid_state",
    [STATE_UNAVAILABLE, STATE_UNKNOWN],
    ids=["unavailable", "unknown"],
)
async def test_entity_trigger_first_ignores_unavailable_and_unknown_entity(
    hass: HomeAssistant, invalid_state: str
) -> None:
    """Test behavior first: unavailable/unknown excluded from check_one_match.

    With three entities (A=off, B=unavailable, C=off), turning A on should
    fire because exactly one *available* entity matches. B is skipped.
    Then turning C on should NOT fire because now two available entities match.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    entity_c = "test.entity_c"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, invalid_state)
    hass.states.async_set(entity_c, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b, entity_c], BEHAVIOR_FIRST, calls, duration=None
    )

    # Turn A on — B is unavailable and skipped, only A matches → exactly one
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_a

    # Turn C on — now two available entities match (A and C), should NOT fire
    hass.states.async_set(entity_c, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


@pytest.mark.parametrize("behavior", [BEHAVIOR_EACH, BEHAVIOR_FIRST, BEHAVIOR_ALL])
async def test_entity_trigger_with_duration(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, behavior: str
) -> None:
    """Test EntityTriggerBase waits for duration before firing."""
    entity_id = "test.entity_1"
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_id], behavior, calls, duration={"seconds": 5}
    )

    # Turn on — should NOT fire immediately
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Advance time past duration — should fire
    freezer.tick(dt.timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_id
    assert calls[0]["from_state"].state == STATE_OFF
    assert calls[0]["to_state"].state == STATE_ON
    assert calls[0]["for"] == dt.timedelta(seconds=5)

    unsub()


@pytest.mark.parametrize("behavior", [BEHAVIOR_EACH, BEHAVIOR_FIRST, BEHAVIOR_ALL])
async def test_entity_trigger_duration_cancelled_on_state_change(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, behavior: str
) -> None:
    """Test that the duration timer is cancelled if state changes back."""
    entity_id = "test.entity_1"
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_id], behavior, calls, duration={"seconds": 5}
    )

    # Turn on, then back off before duration expires
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    # Advance past the original duration — should NOT fire
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_duration_each_independent(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior each tracks per-entity durations independently."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_EACH, calls, duration={"seconds": 5}
    )

    # Turn A on
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Turn B on 2 seconds later
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # After 5s from A's turn-on, A should fire
    freezer.tick(dt.timedelta(seconds=3))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_a

    # After 5s from B's turn-on (2 more seconds), B should fire
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert calls[1]["entity_id"] == entity_b

    unsub()


async def test_entity_trigger_duration_each_entity_off_cancels_only_that_entity(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior each: turning off one entity doesn't cancel the other's timer."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_EACH, calls, duration={"seconds": 5}
    )

    # Turn both on
    hass.states.async_set(entity_a, STATE_ON)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    # Turn A off after 2 seconds — cancels A's timer but not B's
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_a, STATE_OFF)
    await hass.async_block_till_done()

    # After 5s total, B should fire but A should not
    freezer.tick(dt.timedelta(seconds=3))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_b

    unsub()


@pytest.mark.parametrize("behavior", [BEHAVIOR_FIRST, BEHAVIOR_ALL])
async def test_entity_trigger_blip_same_loop_iteration(
    hass: HomeAssistant, behavior: str
) -> None:
    """Test a same-iteration blip (off→on→off) without a duration.

    State change listeners are called synchronously, so the on-event is
    evaluated (and fires) before the off-event is applied — consistent with
    behavior each and with the same blip spread over multiple iterations.
    The off-event is then an invalid transition and does not fire.
    """
    entity_id = "test.entity_1"
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_id], behavior, calls, duration=None
    )

    hass.states.async_set(entity_id, STATE_ON)
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    # The on-event fires before the off-event is applied.
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_id

    unsub()


@pytest.mark.parametrize("behavior", [BEHAVIOR_FIRST, BEHAVIOR_ALL])
async def test_entity_trigger_blip_same_loop_iteration_with_duration(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, behavior: str
) -> None:
    """Test a same-iteration blip (off→on→off) with a duration.

    State change listeners are called synchronously, so the on-event arms the
    duration timer and the off-event from the same iteration then cancels it.
    The state did not hold for the duration, so the trigger does not fire.
    """
    entity_id = "test.entity_1"
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_id], behavior, calls, duration={"seconds": 5}
    )

    hass.states.async_set(entity_id, STATE_ON)
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    # Advance past the duration — should NOT fire
    freezer.tick(dt.timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


@pytest.mark.parametrize("behavior", [BEHAVIOR_EACH, BEHAVIOR_FIRST, BEHAVIOR_ALL])
async def test_entity_trigger_duration_cancelled_by_dip_same_loop_iteration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    behavior: str,
) -> None:
    """Test a same-iteration dip through unavailable cancels the timer.

    The dip breaks the continuity of the matching state, and the recovery
    event cannot restart the timer because the transition out of unavailable
    is excluded, so the trigger does not fire. State change listeners are
    called synchronously, so the unavailable event cancels the timer before
    the recovery event is applied.
    """
    entity_id = "test.entity_1"
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_id], behavior, calls, duration={"seconds": 5}
    )

    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Dip through unavailable and recover in the same event loop iteration
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_id, STATE_UNAVAILABLE)
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()

    # Advance past the original duration — the trigger does not fire
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_duration_cancelled_after_resubscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the duration cancel check after the target tracker resubscribed.

    After a registry-driven resubscription the tracker's state change
    listener runs after the duration cancel listener, so the cancel check
    cannot rely on the tracked states view alone already including the
    event being checked.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration={"seconds": 5}
    )

    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # An unrelated registry entry makes the target tracker resubscribe
    entity_registry.async_get_or_create("test", "test", "unrelated")
    await hass.async_block_till_done()

    # Turning A off must cancel the timer
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_a, STATE_OFF)
    await hass.async_block_till_done()

    # Advance past the original duration — should NOT fire
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_duration_first_match_handover_after_resubscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the duration check sees states changed after a resubscription.

    While the timer is waiting, the target tracker resubscribes due to a
    registry update, then a second entity turns on and the first turns off.
    At least one entity matches throughout, so the timer must survive and
    the trigger fire. The cancel check evaluates the second entity through
    the targeted states mapping captured when the timer was armed, so the
    mapping must keep receiving updates across the resubscription.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration={"seconds": 5}
    )

    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # An unrelated registry entry makes the target tracker resubscribe
    entity_registry.async_get_or_create("test", "test", "unrelated")
    await hass.async_block_till_done()

    # The match hands over from A to B: at least one entity matches at all
    # times, so the timer keeps running.
    freezer.tick(dt.timedelta(seconds=1))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(seconds=1))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_a, STATE_OFF)
    await hass.async_block_till_done()

    # Advance past the duration — the trigger fires for the arming event
    freezer.tick(dt.timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_a

    unsub()


@pytest.mark.parametrize("behavior", [BEHAVIOR_EACH, BEHAVIOR_FIRST, BEHAVIOR_ALL])
async def test_entity_trigger_duration_not_cancelled_by_attribute_change(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, behavior: str
) -> None:
    """Test an attribute-only change mid-wait does not cancel the timer.

    The entity's state stays valid across the state change event, so the
    pending duration timer must keep running and fire at its original
    deadline; only a change away from a matching state cancels.
    """
    entity_id = "test.entity_1"
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_id], behavior, calls, duration={"seconds": 5}
    )

    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # An attribute-only change keeps the state valid
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_id, STATE_ON, {"brightness": 10})
    await hass.async_block_till_done()
    assert len(calls) == 0

    # The timer fires at the original deadline
    freezer.tick(dt.timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_id

    unsub()


async def test_entity_trigger_duration_each_cancelled_when_entity_leaves_target(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an each duration timer is cancelled when its entity is untargeted.

    A pending `for:` wait does not outlive the entity's membership of the
    target: when a registry change removes the entity from the target, the
    timer is cancelled and the trigger does not fire.
    """
    label_registry = lr.async_get(hass)
    label = label_registry.async_create("Test Each Removal")
    entry = entity_registry.async_get_or_create("test", "test", "labeled")
    entity_registry.async_update_entity(entry.entity_id, labels={label.label_id})
    hass.states.async_set(entry.entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass,
        [],
        BEHAVIOR_EACH,
        calls,
        duration={"seconds": 5},
        target={TargetKey.LABEL_ID: label.label_id},
    )

    hass.states.async_set(entry.entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Removing the label removes the entity from the target mid-wait
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    entity_registry.async_update_entity(entry.entity_id, labels=set())
    await hass.async_block_till_done()

    # Advance past the original duration — should NOT fire
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_trigger_target_exclude_only_invalid(hass: HomeAssistant) -> None:
    """Test a trigger target consisting of only an exclude block is rejected."""

    class MockTrigger(Trigger):
        """Mock trigger."""

        @classmethod
        async def async_validate_config(
            cls, hass: HomeAssistant, config: ConfigType
        ) -> ConfigType:
            """Validate config."""
            return config

    async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
        return {"_": MockTrigger}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))

    with pytest.raises(
        probatio.Invalid, match="an exclude block requires a target to exclude from"
    ):
        await async_validate_trigger_config(
            hass,
            [
                {
                    CONF_PLATFORM: "test",
                    CONF_TARGET: {CONF_EXCLUDE: {TargetKey.ENTITY_ID: "test.excluded"}},
                }
            ],
        )


_INCLUDED_ENTITY_ID = "test.included"
_EXCLUDED_ENTITY_ID = "test.excluded"


@pytest.mark.parametrize("behavior", [BEHAVIOR_EACH, BEHAVIOR_FIRST, BEHAVIOR_ALL])
async def test_entity_trigger_target_exclude(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
    behavior: str,
) -> None:
    """Test entities matched by the exclude block are ignored by the trigger."""
    label = label_registry.async_create("Targeted")
    for object_id in ("included", "excluded"):
        entry = entity_registry.async_get_or_create(
            "test", "test", object_id, suggested_object_id=object_id
        )
        entity_registry.async_update_entity(entry.entity_id, labels={label.label_id})
        hass.states.async_set(entry.entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass,
        [],
        behavior,
        calls,
        duration=None,
        target={
            TargetKey.LABEL_ID: label.label_id,
            CONF_EXCLUDE: {TargetKey.ENTITY_ID: _EXCLUDED_ENTITY_ID},
        },
    )

    hass.states.async_set(_EXCLUDED_ENTITY_ID, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # The excluded entity being off doesn't prevent behavior all from firing
    hass.states.async_set(_EXCLUDED_ENTITY_ID, STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == _INCLUDED_ENTITY_ID

    unsub()


async def test_entity_trigger_target_exclude_registry_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test a registry change of the excluded entities is taken into account."""
    excluded_label = label_registry.async_create("Excluded")
    entity_registry.async_get_or_create(
        "test", "test", "included", suggested_object_id="included"
    )
    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass,
        [],
        BEHAVIOR_EACH,
        calls,
        duration=None,
        target={
            TargetKey.ENTITY_ID: _INCLUDED_ENTITY_ID,
            CONF_EXCLUDE: {TargetKey.LABEL_ID: excluded_label.label_id},
        },
    )

    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1

    # Adding the excluded label removes the entity from the target
    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_OFF)
    entity_registry.async_update_entity(
        _INCLUDED_ENTITY_ID, labels={excluded_label.label_id}
    )
    await hass.async_block_till_done()
    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1

    # Removing the excluded label adds it back
    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_OFF)
    entity_registry.async_update_entity(_INCLUDED_ENTITY_ID, labels=set())
    await hass.async_block_till_done()
    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 2

    unsub()


async def test_entity_trigger_duration_each_cancelled_when_entity_excluded(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test an each duration timer is cancelled when its entity gets excluded."""
    excluded_label = label_registry.async_create("Excluded")
    entity_registry.async_get_or_create(
        "test", "test", "included", suggested_object_id="included"
    )
    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass,
        [],
        BEHAVIOR_EACH,
        calls,
        duration={"seconds": 5},
        target={
            TargetKey.ENTITY_ID: _INCLUDED_ENTITY_ID,
            CONF_EXCLUDE: {TargetKey.LABEL_ID: excluded_label.label_id},
        },
    )

    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    entity_registry.async_update_entity(
        _INCLUDED_ENTITY_ID, labels={excluded_label.label_id}
    )
    await hass.async_block_till_done()

    # Advance past the original duration, the timer was cancelled
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_duration_each_cancelled_on_entity_rename(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an each duration timer is cancelled when its entity is renamed.

    A rename is delivered as the old entity id leaving the target and the
    new entity id joining it, so the pending per-entity timer is cancelled
    rather than transferred to the new id. The entity stays on and targeted
    under the new id, but never had an off→on transition as the new id, so
    no timer is armed for it and the trigger does not fire.
    """
    label_registry = lr.async_get(hass)
    label = label_registry.async_create("Test Each Rename")
    entry = entity_registry.async_get_or_create("test", "test", "labeled")
    entity_registry.async_update_entity(entry.entity_id, labels={label.label_id})
    hass.states.async_set(entry.entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass,
        [],
        BEHAVIOR_EACH,
        calls,
        duration={"seconds": 5},
        target={TargetKey.LABEL_ID: label.label_id},
    )

    hass.states.async_set(entry.entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Rename the entity mid-wait. It keeps its label, so it stays targeted
    # under the new id; the state follows the rename like the entity
    # component does.
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    new_entity_id = "test.renamed"
    entity_registry.async_update_entity(entry.entity_id, new_entity_id=new_entity_id)
    hass.states.async_remove(entry.entity_id)
    hass.states.async_set(new_entity_id, STATE_ON)
    await hass.async_block_till_done()

    # Advance past the original duration — should NOT fire: the timer for
    # the old id was cancelled, and the new id never transitioned off→on.
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_duration_all_survives_entity_leaving_target(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a pending all timer ignores an entity removed from the target.

    Once an entity is removed from the target, it no longer gates the
    all-match: the timer keeps running and fires if the remaining targeted
    entities stay matching, even if the removed entity changes to a
    non-matching state.
    """
    label_registry = lr.async_get(hass)
    label = label_registry.async_create("Test All Removal")
    entry_a = entity_registry.async_get_or_create("test", "test", "labeled_a")
    entry_b = entity_registry.async_get_or_create("test", "test", "labeled_b")
    entity_registry.async_update_entity(entry_a.entity_id, labels={label.label_id})
    entity_registry.async_update_entity(entry_b.entity_id, labels={label.label_id})
    hass.states.async_set(entry_a.entity_id, STATE_OFF)
    hass.states.async_set(entry_b.entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass,
        [],
        BEHAVIOR_ALL,
        calls,
        duration={"seconds": 5},
        target={TargetKey.LABEL_ID: label.label_id},
    )

    hass.states.async_set(entry_a.entity_id, STATE_ON)
    await hass.async_block_till_done()
    hass.states.async_set(entry_b.entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # B leaves the target mid-wait and turns off: it no longer gates the
    # all-match, so the timer keeps running.
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    entity_registry.async_update_entity(entry_b.entity_id, labels=set())
    await hass.async_block_till_done()
    hass.states.async_set(entry_b.entity_id, STATE_OFF)
    await hass.async_block_till_done()

    # The remaining targeted entity stayed on for the duration — fires
    freezer.tick(dt.timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entry_b.entity_id

    unsub()


@pytest.mark.parametrize(
    ("added_entity_state", "expected_calls"),
    [
        pytest.param(STATE_OFF, 0, id="added_entity_breaks_all_match"),
        pytest.param(STATE_ON, 1, id="added_entity_keeps_all_match"),
    ],
)
async def test_entity_trigger_duration_all_revalidated_when_entity_joins_target(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    added_entity_state: str,
    expected_calls: int,
) -> None:
    """Test a pending all timer is re-validated when an entity is added.

    An entity added to the target mid-wait participates in the all-match:
    a non-matching entity cancels the pending timer, while a matching one
    leaves it running and the trigger fires after the duration.
    """
    label_registry = lr.async_get(hass)
    label = label_registry.async_create("Test All Addition")
    entry_a = entity_registry.async_get_or_create("test", "test", "labeled_a")
    entry_b = entity_registry.async_get_or_create("test", "test", "labeled_b")
    entity_registry.async_update_entity(entry_a.entity_id, labels={label.label_id})
    entity_registry.async_update_entity(entry_b.entity_id, labels={label.label_id})
    hass.states.async_set(entry_a.entity_id, STATE_OFF)
    hass.states.async_set(entry_b.entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass,
        [],
        BEHAVIOR_ALL,
        calls,
        duration={"seconds": 5},
        target={TargetKey.LABEL_ID: label.label_id},
    )

    hass.states.async_set(entry_a.entity_id, STATE_ON)
    await hass.async_block_till_done()
    hass.states.async_set(entry_b.entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # A third entity joins the target mid-wait
    entry_c = entity_registry.async_get_or_create("test", "test", "labeled_c")
    hass.states.async_set(entry_c.entity_id, added_entity_state)
    await hass.async_block_till_done()
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    entity_registry.async_update_entity(entry_c.entity_id, labels={label.label_id})
    await hass.async_block_till_done()

    # Advance past the duration
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == expected_calls

    unsub()


async def test_entity_trigger_duration_first_cancelled_when_match_leaves_target(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a pending first timer when the matching entity is untargeted.

    Removing the only matching entity from the target mid-wait leaves the
    target without a matching entity, so the pending timer is cancelled and
    the trigger does not fire.
    """
    label_registry = lr.async_get(hass)
    label = label_registry.async_create("Test First Removal")
    entry_a = entity_registry.async_get_or_create("test", "test", "labeled_a")
    entry_b = entity_registry.async_get_or_create("test", "test", "labeled_b")
    entity_registry.async_update_entity(entry_a.entity_id, labels={label.label_id})
    entity_registry.async_update_entity(entry_b.entity_id, labels={label.label_id})
    hass.states.async_set(entry_a.entity_id, STATE_OFF)
    hass.states.async_set(entry_b.entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass,
        [],
        BEHAVIOR_FIRST,
        calls,
        duration={"seconds": 5},
        target={TargetKey.LABEL_ID: label.label_id},
    )

    hass.states.async_set(entry_a.entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # The only matching entity leaves the target mid-wait
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    entity_registry.async_update_entity(entry_a.entity_id, labels=set())
    await hass.async_block_till_done()

    # Advance past the original duration — should NOT fire
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_duration_first_survives_entity_joining_target(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a pending first timer when an entity is added to the target.

    The added entity does not match, but at least one targeted entity
    still does, so the timer keeps running and the trigger fires.
    """
    label_registry = lr.async_get(hass)
    label = label_registry.async_create("Test First Addition")
    entry_a = entity_registry.async_get_or_create("test", "test", "labeled_a")
    entity_registry.async_update_entity(entry_a.entity_id, labels={label.label_id})
    hass.states.async_set(entry_a.entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass,
        [],
        BEHAVIOR_FIRST,
        calls,
        duration={"seconds": 5},
        target={TargetKey.LABEL_ID: label.label_id},
    )

    hass.states.async_set(entry_a.entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # A non-matching entity joins the target mid-wait
    entry_b = entity_registry.async_get_or_create("test", "test", "labeled_b")
    hass.states.async_set(entry_b.entity_id, STATE_OFF)
    await hass.async_block_till_done()
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    entity_registry.async_update_entity(entry_b.entity_id, labels={label.label_id})
    await hass.async_block_till_done()

    # The matching entity stayed on for the duration — fires
    freezer.tick(dt.timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entry_a.entity_id

    unsub()


async def test_entity_trigger_first_nested_state_revert(
    hass: HomeAssistant,
) -> None:
    """Test a synchronous bus listener reverting a state change.

    A synchronous bus listener turns entity_a off again from within the
    dispatch of its turn-on event. The event bus queues the nested off-event
    and dispatches it after the on-event, so the target tracker observes the
    two events in fire order and its tracked states view stays consistent.

    The trigger fires for entity_a — it was the first entity to match, even
    though it was immediately reverted — consistent with behavior each and
    with a same-iteration blip. Because the view is not left stale, entity_b
    turning on later is correctly recognized as a first match and fires too.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    @callback
    def revert_entity_a(event: Event[EventStateChangedData]) -> None:
        """Synchronously turn entity_a off again when it turns on."""
        if (
            event.data["entity_id"] == entity_a
            and (new_state := event.data["new_state"]) is not None
            and new_state.state == STATE_ON
        ):
            hass.states.async_set(entity_a, STATE_OFF)

    unsub_revert = hass.bus.async_listen(EVENT_STATE_CHANGED, revert_entity_a)

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration=None
    )

    # entity_a turns on and is synchronously reverted to off. The trigger
    # receives (off→on) then (on→off) in fire order and fires for the
    # on-event: entity_a was the first matching entity.
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["entity_id"] == entity_a

    # entity_a is off again, so entity_b is now the first matching entity
    # and the trigger fires for it.
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert calls[1]["entity_id"] == entity_b

    unsub()
    unsub_revert()


async def test_entity_trigger_duration_all_requires_all(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior all: trigger fires only when ALL entities are on for duration."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_ALL, calls, duration={"seconds": 5}
    )

    # Turn only A on — should not start timer (not all match)
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Turn B on — now all match, timer starts
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


async def test_entity_trigger_duration_all_cancelled_when_all_entities_filtered(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior all with for: timer cancelled when all entities filtered.

    With behavior=all + `for:`, an "all match" check that becomes vacuously
    True (every targeted entity filtered by `_should_include` — here all
    entities go unavailable) must not keep the timer alive; otherwise the
    action would fire after the duration even though no entity still
    matches.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_ALL, calls, duration={"seconds": 5}
    )

    # Turn both on — combined state "all on", timer starts
    hass.states.async_set(entity_a, STATE_ON)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    # After 2 seconds, every targeted entity goes unavailable. Both are
    # filtered out of the all-check by `_should_include`, leaving the
    # check vacuously True. The timer must still be cancelled.
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_a, STATE_UNAVAILABLE)
    hass.states.async_set(entity_b, STATE_UNAVAILABLE)
    await hass.async_block_till_done()

    # Advance past the original duration — should NOT fire
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_duration_all_cancelled_when_one_turns_off(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior all: timer is cancelled when one entity turns off."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_ALL, calls, duration={"seconds": 5}
    )

    # Turn both on
    hass.states.async_set(entity_a, STATE_ON)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    # Turn A off after 2 seconds
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_a, STATE_OFF)
    await hass.async_block_till_done()

    # Advance past original duration — should NOT fire
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_duration_all_timer_reset(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior all: timer resets when combined state goes off and back on."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_ALL, calls, duration={"seconds": 5}
    )

    # Turn both on — combined state "all on", timer starts
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    # After 2 seconds, B turns off — combined state breaks, timer cancelled
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    # B turns back on — combined state restored, timer restarts
    freezer.tick(dt.timedelta(seconds=1))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    # 4 seconds after restart (not enough) — should NOT fire
    freezer.tick(dt.timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 1 more second (5 total from restart) — should fire
    freezer.tick(dt.timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


async def test_entity_trigger_duration_first_fires_when_any_on(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior first: trigger fires when first entity turns on for duration."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration={"seconds": 5}
    )

    # Turn A on — combined state goes to "at least one on", timer starts
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Advance past duration — should fire
    freezer.tick(dt.timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


async def test_entity_trigger_duration_first_not_cancelled_by_second(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior first: second entity turning on doesn't restart timer."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration={"seconds": 5}
    )

    # Turn A on
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()

    # Turn B on 3 seconds later — combined state was already "any on",
    # so this should NOT restart the timer
    freezer.tick(dt.timedelta(seconds=3))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 2 more seconds (5 total from A) — should fire
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


async def test_entity_trigger_duration_first_not_cancelled_by_partial_off(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior first: one entity off doesn't cancel if another is still on."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration={"seconds": 5}
    )

    # Turn both on
    hass.states.async_set(entity_a, STATE_ON)
    await hass.async_block_till_done()
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    # Turn A off after 2 seconds — combined state still "any on" (B is on)
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_a, STATE_OFF)
    await hass.async_block_till_done()

    # Advance past duration — should still fire (combined state never went to "none on")
    freezer.tick(dt.timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


async def test_entity_trigger_duration_first_cancelled_when_all_off(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior first: timer cancelled when ALL entities turn off."""
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], BEHAVIOR_FIRST, calls, duration={"seconds": 5}
    )

    # Turn both on
    hass.states.async_set(entity_a, STATE_ON)
    hass.states.async_set(entity_b, STATE_ON)
    await hass.async_block_till_done()

    # Turn both off after 2 seconds — combined state goes to "none on"
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_a, STATE_OFF)
    hass.states.async_set(entity_b, STATE_OFF)
    await hass.async_block_till_done()

    # Advance past original duration — should NOT fire
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    unsub()


async def test_entity_trigger_duration_each_retrigger_resets_timer(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test behavior each: turning an entity off and on resets its timer."""
    entity_id = "test.entity_1"
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_id], BEHAVIOR_EACH, calls, duration={"seconds": 5}
    )

    # Turn on
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()

    # After 3 seconds, turn off and on again — resets the timer
    freezer.tick(dt.timedelta(seconds=3))
    async_fire_time_changed(hass)
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()

    # 3 more seconds (6 from start, but only 3 from retrigger) — should NOT fire
    freezer.tick(dt.timedelta(seconds=3))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 2 more seconds (5 from retrigger) — should fire
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1

    unsub()


@pytest.mark.parametrize(
    ("behavior", "expected_calls"),
    [(BEHAVIOR_EACH, 0), (BEHAVIOR_FIRST, 0), (BEHAVIOR_ALL, 1)],
)
@pytest.mark.parametrize(
    "invalid_state",
    [STATE_UNAVAILABLE, STATE_UNKNOWN, None],
    ids=["unavailable", "unknown", "removed"],
)
async def test_entity_trigger_duration_cancelled_on_invalid_state(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    behavior: str,
    expected_calls: int,
    invalid_state: str | None,
) -> None:
    """Test duration timer cancelled if entity becomes unavailable/unknown/removed.

    This is expected to happen in first and any modes, but not in last mode.
    """
    entity_a = "test.entity_a"
    entity_b = "test.entity_b"
    _set_or_remove_state(hass, entity_a, STATE_OFF)
    _set_or_remove_state(hass, entity_b, STATE_OFF)
    await hass.async_block_till_done()

    calls: list[dict[str, Any]] = []
    unsub = await _arm_off_to_on_trigger(
        hass, [entity_a, entity_b], behavior, calls, duration={"seconds": 5}
    )

    # Turn on the entities needed to start the timer
    _set_or_remove_state(hass, entity_a, STATE_ON)
    await hass.async_block_till_done()
    if behavior == BEHAVIOR_ALL:
        _set_or_remove_state(hass, entity_b, STATE_ON)
        await hass.async_block_till_done()

    # Entity A becomes invalid during the wait
    freezer.tick(dt.timedelta(seconds=2))
    async_fire_time_changed(hass)
    _set_or_remove_state(hass, entity_a, invalid_state)
    await hass.async_block_till_done()

    # Advance past the original duration — should NOT fire
    freezer.tick(dt.timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == expected_calls

    unsub()


@pytest.fixture
def mock_test_modern_trigger(hass: HomeAssistant) -> None:
    """Register a mock 'test' integration and trigger platform exposing 'test.modern'."""

    class MockModernTrigger(Trigger):
        """Mock modern trigger that accepts any options/target."""

        @classmethod
        async def async_validate_config(
            cls, hass: HomeAssistant, config: ConfigType
        ) -> ConfigType:
            return config

        async def async_attach_runner(
            self, run_action: TriggerActionRunner
        ) -> CALLBACK_TYPE:
            return lambda: None

    async def async_get_triggers(
        hass: HomeAssistant,
    ) -> dict[str, type[Trigger]]:
        return {"modern": MockModernTrigger}

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.trigger", Mock(async_get_triggers=async_get_triggers))


@pytest.mark.usefixtures("mock_test_modern_trigger")
@pytest.mark.parametrize(
    ("trigger_conf", "expected"),
    [
        pytest.param(
            {"platform": "state", "entity_id": ["sensor.a", "sensor.b"]},
            ["sensor.a", "sensor.b"],
            id="state",
        ),
        pytest.param(
            {"platform": "numeric_state", "entity_id": ["sensor.a"], "above": 5},
            ["sensor.a"],
            id="numeric_state",
        ),
        pytest.param(
            {"platform": "calendar", "options": {"entity_id": "calendar.x"}},
            ["calendar.x"],
            id="calendar",
        ),
        pytest.param(
            {"platform": "time", "at": "05:00:00"},
            [],
            id="time-plain",
        ),
        pytest.param(
            {
                "platform": "time",
                "at": [
                    "05:00:00",
                    "input_datetime.alarm",
                    {"entity_id": "sensor.next_alarm", "offset": "-00:05:00"},
                ],
            },
            ["input_datetime.alarm", "sensor.next_alarm"],
            id="time-entities",
        ),
        pytest.param(
            {
                "platform": "zone",
                "options": {
                    "entity_id": ["person.a"],
                    "zone": "zone.home",
                    "event": "enter",
                },
            },
            ["person.a", "zone.home"],
            id="zone-legacy",
        ),
        pytest.param(
            {
                "platform": "zone.entered",
                "target": {"entity_id": ["person.a", "device_tracker.b"]},
                "options": {"zone": "zone.home"},
            },
            ["person.a", "device_tracker.b", "zone.home"],
            id="zone-entered-modern",
        ),
        pytest.param(
            {
                "platform": "zone.left",
                "target": {"entity_id": "person.a"},
                "options": {"zone": "zone.home"},
            },
            ["person.a", "zone.home"],
            id="zone-left-modern",
        ),
        pytest.param(
            {"platform": "geo_location", "zone": "zone.home", "source": "test"},
            ["zone.home"],
            id="geo_location",
        ),
        pytest.param(
            {"platform": "sun", "event": "sunrise"},
            ["sun.sun"],
            id="sun",
        ),
        pytest.param(
            {
                "platform": "event",
                "event_type": "test_event",
                "event_data": {"entity_id": "sensor.x"},
            },
            ["sensor.x"],
            id="event-with-entity-id",
        ),
        pytest.param(
            {"platform": "event", "event_type": "test_event"},
            [],
            id="event-without-entity-id",
        ),
        pytest.param(
            {
                "platform": "event",
                "event_type": "test_event",
                "event_data": {"entity_id": "not-a-valid-entity-id"},
            },
            [],
            id="event-invalid-entity-id",
        ),
        pytest.param(
            {
                "platform": "event",
                "event_type": "test_event",
                "event_data": {"entity_id": ["sensor.x", "sensor.y"]},
            },
            [],
            id="event-entity-id-list-not-extracted",
        ),
        pytest.param(
            {"platform": "test.modern", "target": {"entity_id": "sensor.x"}},
            ["sensor.x"],
            id="modern-target-single",
        ),
        pytest.param(
            {
                "platform": "test.modern",
                "target": {"entity_id": ["sensor.x", "sensor.y"]},
            },
            ["sensor.x", "sensor.y"],
            id="modern-target-list",
        ),
        pytest.param(
            {"platform": "test.modern", "target": {}},
            [],
            id="modern-target-empty",
        ),
        pytest.param(
            {
                "platform": "test.modern",
                "options": {"entity_id": ["sensor.x", "sensor.y"]},
            },
            ["sensor.x", "sensor.y"],
            id="modern-options-list",
        ),
        pytest.param(
            {"platform": "test.modern", "options": {"entity_id": "sensor.x"}},
            ["sensor.x"],
            id="modern-options-single",
        ),
        pytest.param(
            {"platform": "test.modern", "options": {}},
            [],
            id="modern-options-empty",
        ),
        pytest.param(
            {
                "platform": "test.modern",
                "options": {"entity_id": ["sensor.x", "sensor.y"]},
                "target": {"entity_id": "sensor.z"},
            },
            ["sensor.x", "sensor.y", "sensor.z"],
            id="modern-options-and-target",
        ),
        pytest.param(
            {"platform": "test.modern"},
            [],
            id="no-match",
        ),
    ],
)
async def test_async_extract_entities(
    hass: HomeAssistant,
    trigger_conf: dict[str, Any],
    expected: list[str],
) -> None:
    """Test extracting entities from various trigger config shapes."""
    [trigger_conf] = await trigger.async_validate_trigger_config(hass, [trigger_conf])
    assert trigger.async_extract_entities(trigger_conf) == expected


@pytest.mark.parametrize(
    ("trigger_conf", "expected"),
    [
        pytest.param(
            {
                "platform": "device",
                "device_id": "abcdefgh",
                "domain": "light",
                "entity_id": "light.kitchen",
                "type": "turned_on",
            },
            ["light.kitchen"],
            id="resolved-entity-id",
        ),
        pytest.param(
            {
                "platform": "device",
                "device_id": "abcdefgh",
                "domain": "light",
                "entity_id": "1234567890abcdef1234567890abcdef",
                "type": "turned_on",
            },
            [],
            id="unresolved-registry-id",
        ),
        pytest.param(
            {
                "platform": "device",
                "device_id": "abcdefgh",
                "domain": "sensor",
                "type": "battery_level",
            },
            [],
            id="no-entity-id",
        ),
    ],
)
def test_async_extract_entities_device_trigger(
    trigger_conf: dict[str, Any], expected: list[str]
) -> None:
    """Test extracting entities from device trigger configs.

    Validation resolves the entity registry id to an entity id; extraction
    ignores unresolved registry ids.
    """
    assert trigger.async_extract_entities(trigger_conf) == expected


_MOCK_DEVICE_ID = "_mock_device_id_"


@pytest.fixture
async def mock_device_automation(hass: HomeAssistant) -> str:
    """Register a mock 'test' integration, device_trigger platform, and device.

    Returns the device id, which tests substitute for _MOCK_DEVICE_ID in their
    parametrized configs so the device platform branch can validate properly.
    """
    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass,
        "test.device_trigger",
        Mock(
            TRIGGER_SCHEMA=DEVICE_TRIGGER_BASE_SCHEMA.extend(
                {}, extra=probatio.ALLOW_EXTRA
            )
        ),
    )
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "test")},
    )
    return device.id


def _substitute(obj: Any, placeholder: str, value: str) -> Any:
    """Recursively replace `placeholder` with `value` inside lists/dicts."""
    if isinstance(obj, dict):
        return {k: _substitute(v, placeholder, value) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute(v, placeholder, value) for v in obj]
    return value if obj == placeholder else obj


@pytest.mark.parametrize(
    ("trigger_conf", "expected"),
    [
        pytest.param(
            {
                "platform": "device",
                "device_id": _MOCK_DEVICE_ID,
                "domain": "test",
            },
            [_MOCK_DEVICE_ID],
            id="device",
        ),
        pytest.param(
            {
                "platform": "event",
                "event_type": "test_event",
                "event_data": {"device_id": "abc123"},
            },
            ["abc123"],
            id="event-with-device-id",
        ),
        pytest.param(
            {"platform": "event", "event_type": "test_event"},
            [],
            id="event-without-device-id",
        ),
        pytest.param(
            {
                "platform": "tag",
                "tag_id": "mytag",
                "device_id": ["abc123", "def456"],
            },
            ["abc123", "def456"],
            id="tag-with-device-id",
        ),
        pytest.param(
            {"platform": "tag", "tag_id": "mytag"},
            [],
            id="tag-without-device-id",
        ),
        pytest.param(
            {"platform": "test.modern", "target": {"device_id": "abc123"}},
            ["abc123"],
            id="modern-target-single",
        ),
        pytest.param(
            {
                "platform": "test.modern",
                "target": {"device_id": ["abc123", "def456"]},
            },
            ["abc123", "def456"],
            id="modern-target-list",
        ),
        pytest.param(
            {
                "platform": "test.modern",
                "options": {"device_id": ["abc123", "def456"]},
            },
            ["abc123", "def456"],
            id="modern-options-list",
        ),
        pytest.param(
            {"platform": "test.modern", "options": {"device_id": "abc123"}},
            ["abc123"],
            id="modern-options-single",
        ),
        pytest.param(
            {"platform": "test.modern", "options": {}},
            [],
            id="modern-options-empty",
        ),
        pytest.param(
            {
                "platform": "test.modern",
                "options": {"device_id": ["abc123", "def456"]},
                "target": {"device_id": "ghi789"},
            },
            ["abc123", "def456", "ghi789"],
            id="modern-options-and-target",
        ),
        pytest.param(
            {"platform": "test.modern"},
            [],
            id="no-match",
        ),
    ],
)
async def test_async_extract_devices(
    hass: HomeAssistant,
    mock_test_modern_trigger: None,
    mock_device_automation: str,
    trigger_conf: dict[str, Any],
    expected: list[str],
) -> None:
    """Test extracting devices from various trigger config shapes."""
    trigger_conf = _substitute(trigger_conf, _MOCK_DEVICE_ID, mock_device_automation)
    expected = _substitute(expected, _MOCK_DEVICE_ID, mock_device_automation)
    [trigger_conf] = await trigger.async_validate_trigger_config(hass, [trigger_conf])
    assert trigger.async_extract_devices(trigger_conf) == expected


@pytest.mark.parametrize("behavior", [BEHAVIOR_FIRST, BEHAVIOR_ALL, BEHAVIOR_EACH])
def test_entity_state_trigger_schema_behavior(behavior: str) -> None:
    """Test valid behavior values pass through unchanged."""
    config = {
        CONF_TARGET: {TargetKey.ENTITY_ID: "test.entity"},
        CONF_OPTIONS: {ATTR_BEHAVIOR: behavior},
    }
    validated = ENTITY_STATE_TRIGGER_SCHEMA_WITH_BEHAVIOR(config)
    assert validated[CONF_OPTIONS][ATTR_BEHAVIOR] == behavior


def test_entity_state_trigger_schema_behavior_default() -> None:
    """Test the behavior defaults to 'each' when omitted."""
    config = {
        CONF_TARGET: {TargetKey.ENTITY_ID: "test.entity"},
        CONF_OPTIONS: {},
    }
    validated = ENTITY_STATE_TRIGGER_SCHEMA_WITH_BEHAVIOR(config)
    assert validated[CONF_OPTIONS][ATTR_BEHAVIOR] == BEHAVIOR_EACH


@pytest.mark.parametrize("behavior", ["invalid", "anything", "", "any", "last"])
def test_entity_state_trigger_schema_behavior_invalid(behavior: str) -> None:
    """Test invalid behavior values are rejected."""
    config = {
        CONF_TARGET: {TargetKey.ENTITY_ID: "test.entity"},
        CONF_OPTIONS: {ATTR_BEHAVIOR: behavior},
    }
    with pytest.raises(probatio.Invalid):
        ENTITY_STATE_TRIGGER_SCHEMA_WITH_BEHAVIOR(config)
