"""Test the condition helper."""

import asyncio
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext as does_not_raise
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
import io
import logging
import threading
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.components.recorder.common import (
    async_wait_recorder,
    async_wait_recording_done,
)
from pytest_homeassistant.typing import RecorderInstanceGenerator
from pytest_unordered import unordered
from sqlalchemy.exc import SQLAlchemyError

from homeassistant.components.device_automation import (
    DOMAIN as DEVICE_AUTOMATION_DOMAIN,
    InvalidDeviceAutomationConfig,
)
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.recorder import Recorder, get_instance, history
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.sun import DOMAIN as SUN_DOMAIN
from homeassistant.components.system_health import DOMAIN as SYSTEM_HEALTH_DOMAIN
from homeassistant.const import (
    CONF_CONDITION,
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_EXCLUDE,
    CONF_FOR,
    CONF_OPTIONS,
    CONF_TARGET,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.exceptions import ConditionError, HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    condition,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
    recorder as recorder_helper,
    trace,
)
from homeassistant.helpers.automation import (
    DomainSpec,
    move_top_level_schema_fields_to_options,
    validate_top_level_schema_fields_in_options,
)
from homeassistant.helpers.condition import (
    ATTR_BEHAVIOR,
    BEHAVIOR_ALL,
    BEHAVIOR_ANY,
    CONDITIONS,
    DATA_HISTORY_PRIMING_MANAGER,
    MAX_HISTORY_PRIMING_LOOKBACK,
    Condition,
    ConditionChecker,
    ConditionConfig,
    EntityConditionBase,
    EntityNumericalConditionWithUnitBase,
    HistoryPrimingManager,
    _async_get_condition_platform,
    async_validate_condition_config,
    make_entity_numerical_condition,
    make_entity_numerical_condition_with_unit,
    make_entity_state_condition,
)
from homeassistant.helpers.template import Template
from homeassistant.helpers.typing import ConfigType, Undefined
from homeassistant.loader import Integration, async_get_integration
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter
from homeassistant.util.yaml.loader import parse_yaml


async def _create_primary_and_diagnostic_entities_in_area(
    hass: HomeAssistant, domain: str
) -> tuple[str, str, str]:
    """Create a primary and a diagnostic entity in the same area.

    Returns a tuple of (area_id, primary_entity_id, diagnostic_entity_id).
    """
    area_reg = ar.async_get(hass)
    area = area_reg.async_create("Test Area")

    entity_reg = er.async_get(hass)
    primary = entity_reg.async_get_or_create(
        domain=domain,
        platform="test",
        unique_id=f"{domain}_primary",
        suggested_object_id=f"primary_{domain}",
    )
    entity_reg.async_update_entity(primary.entity_id, area_id=area.id)
    diagnostic = entity_reg.async_get_or_create(
        domain=domain,
        platform="test",
        unique_id=f"{domain}_diagnostic",
        suggested_object_id=f"diagnostic_{domain}",
        entity_category=EntityCategory.DIAGNOSTIC,
    )
    entity_reg.async_update_entity(diagnostic.entity_id, area_id=area.id)
    return area.id, primary.entity_id, diagnostic.entity_id


def assert_element(trace_element, expected_element, path):
    """Assert a trace element is as expected.

    Note: Unused variable 'path' is passed to get helpful errors from pytest.
    """
    expected_result = expected_element.get("result", {})
    # Check that every item in expected_element is present and equal in trace_element
    # The redundant set operation gives helpful errors from pytest
    assert not set(expected_result) - set(trace_element._result or {})
    for result_key, result in expected_result.items():
        assert trace_element._result[result_key] == result

    # Check for unexpected items in trace_element
    assert not set(trace_element._result or {}) - set(expected_result)

    if "error_type" in expected_element:
        assert isinstance(trace_element._error, expected_element["error_type"])
    else:
        assert trace_element._error is None


@pytest.fixture(autouse=True)
def prepare_condition_trace() -> None:
    """Clear previous trace."""
    trace.trace_clear()


def assert_condition_trace(expected):
    """Assert a trace condition sequence is as expected."""
    condition_trace = trace.trace_get(clear=False)
    trace.trace_clear()
    expected_trace_keys = list(expected.keys())
    assert list(condition_trace.keys()) == expected_trace_keys
    for trace_key_index, key in enumerate(expected_trace_keys):
        assert len(condition_trace[key]) == len(expected[key])
        for index, element in enumerate(expected[key]):
            path = f"[{trace_key_index}][{index}]"
            assert_element(condition_trace[key][index], element, path)


@pytest.mark.parametrize(
    ("config", "error"),
    [
        (
            {"blabla": "not_a_condition"},
            "Unexpected value for condition: 'None'. Expected a condition, "
            "a list of conditions or a valid template",
        ),
        (
            {"condition": 123},
            "Unexpected value for condition: '123'. Expected a condition, "
            "a list of conditions or a valid template",
        ),
    ],
)
async def test_invalid_condition(hass: HomeAssistant, config: dict, error: str) -> None:
    """Test if validating an invalid condition raises."""
    with pytest.raises(probatio.Invalid, match=error):
        cv.CONDITION_SCHEMA(config)


@pytest.mark.parametrize(
    ("config", "error"),
    [
        (
            {
                "condition": "invalid",
                "conditions": [
                    {
                        "condition": "state",
                        "entity_id": "sensor.temperature",
                        "state": "100",
                    },
                ],
            },
            'Invalid condition "invalid" specified',
        )
    ],
)
async def test_unknown_condition(hass: HomeAssistant, config: dict, error: str) -> None:
    """Test if creating an unknown condition raises."""
    config = cv.CONDITION_SCHEMA(config)
    with pytest.raises(HomeAssistantError, match=error):
        await condition.async_from_config(hass, config)


_VALID_CONDITION = {"condition": "state", "entity_id": "light.kitchen", "state": "on"}
_INVALID_CONDITION = {
    "condition": "state",
    "entity_id": "0123456789abcdef0123456789abcdef",
    "state": "on",
}
_INVALID_CONDITION_ERROR = (
    "Unknown entity registry entry 0123456789abcdef0123456789abcdef"
)


@pytest.mark.parametrize(
    ("conditions", "expected_exception", "expected_error", "expected_path"),
    [
        pytest.param(
            [_VALID_CONDITION, _INVALID_CONDITION],
            probatio.Invalid,
            _INVALID_CONDITION_ERROR,
            [1],
            id="condition_list",
        ),
        pytest.param(
            [
                {
                    "condition": "and",
                    "conditions": [_VALID_CONDITION, _INVALID_CONDITION],
                }
            ],
            probatio.Invalid,
            _INVALID_CONDITION_ERROR,
            [0, "conditions", 1],
            id="and",
        ),
        pytest.param(
            [{"condition": "or", "conditions": [_VALID_CONDITION, _INVALID_CONDITION]}],
            probatio.Invalid,
            _INVALID_CONDITION_ERROR,
            [0, "conditions", 1],
            id="or",
        ),
        pytest.param(
            [
                {
                    "condition": "not",
                    "conditions": [_VALID_CONDITION, _INVALID_CONDITION],
                }
            ],
            probatio.Invalid,
            _INVALID_CONDITION_ERROR,
            [0, "conditions", 1],
            id="not",
        ),
        pytest.param(
            [_VALID_CONDITION, {"and": [_VALID_CONDITION, _INVALID_CONDITION]}],
            probatio.Invalid,
            _INVALID_CONDITION_ERROR,
            [1, "conditions", 1],
            id="and_shorthand",
        ),
        pytest.param(
            [{"condition": [_VALID_CONDITION, _INVALID_CONDITION]}],
            probatio.Invalid,
            _INVALID_CONDITION_ERROR,
            [0, "conditions", 1],
            id="list_shorthand",
        ),
        pytest.param(
            [
                {
                    "condition": "or",
                    "conditions": [
                        {
                            "condition": "and",
                            "conditions": [
                                _VALID_CONDITION,
                                {
                                    "condition": "not",
                                    "conditions": [_INVALID_CONDITION],
                                },
                            ],
                        }
                    ],
                }
            ],
            probatio.Invalid,
            _INVALID_CONDITION_ERROR,
            [0, "conditions", 0, "conditions", 1, "conditions", 0],
            id="nested",
        ),
        pytest.param(
            [_VALID_CONDITION, {"condition": "sun"}],
            probatio.MultipleInvalid,
            "at least one of ['before', 'after'] is required",
            [1],
            id="platform_path",
        ),
        pytest.param(
            [
                {
                    "condition": "and",
                    "conditions": [
                        {"condition": "device", "domain": "light", "device_id": "abc"}
                    ],
                }
            ],
            InvalidDeviceAutomationConfig,
            "Unknown device 'abc'",
            [0, "conditions", 0],
            id="device_automation",
        ),
    ],
)
async def test_validate_conditions_config_error_path(
    hass: HomeAssistant,
    conditions: list[ConfigType],
    expected_exception: type[probatio.Invalid],
    expected_error: str,
    expected_path: list[str | int],
) -> None:
    """Test a probatio.Invalid error is located in the validated conditions."""
    config = cv.CONDITIONS_SCHEMA(conditions)

    with pytest.raises(probatio.Invalid) as exc_info:
        await condition.async_validate_conditions_config(hass, config)

    assert type(exc_info.value) is expected_exception
    assert exc_info.value.error_message == expected_error
    assert exc_info.value.path == expected_path


async def test_validate_condition_config_error_path(hass: HomeAssistant) -> None:
    """Test a probatio.Invalid error is located in a validated condition."""
    config = cv.CONDITION_SCHEMA(
        {"condition": "or", "conditions": [_VALID_CONDITION, _INVALID_CONDITION]}
    )

    with pytest.raises(probatio.Invalid) as exc_info:
        await condition.async_validate_condition_config(hass, config)

    assert type(exc_info.value) is probatio.Invalid
    assert exc_info.value.error_message == _INVALID_CONDITION_ERROR
    assert exc_info.value.path == ["conditions", 1]


@pytest.mark.parametrize(
    ("conditions", "expected_exception", "expected_error"),
    [
        pytest.param(
            [_VALID_CONDITION, {"condition": "non_existing"}],
            HomeAssistantError,
            'Invalid condition "non_existing" specified',
            id="condition_list",
        ),
    ],
)
async def test_validate_conditions_config_homeassistant_error(
    hass: HomeAssistant,
    conditions: list[ConfigType],
    expected_exception: type[HomeAssistantError],
    expected_error: str,
) -> None:
    """Test a HomeAssistantError keeps its type and message."""
    config = cv.CONDITIONS_SCHEMA(conditions)

    with pytest.raises(HomeAssistantError) as exc_info:
        await condition.async_validate_conditions_config(hass, config)

    assert type(exc_info.value) is expected_exception
    assert str(exc_info.value) == expected_error


async def test_and_condition(hass: HomeAssistant) -> None:
    """Test the 'and' condition."""
    config = {
        "alias": "And Condition",
        "condition": "and",
        "conditions": [
            {
                "condition": "state",
                "entity_id": "sensor.temperature",
                "state": "100",
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    with pytest.raises(ConditionError):
        test.async_check()
    assert_condition_trace(
        {
            "": [{"error_type": ConditionError}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"error_type": ConditionError}],
            "conditions/1/entity_id/0": [{"error_type": ConditionError}],
        }
    )

    hass.states.async_set("sensor.temperature", 120)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [{"result": {"result": False}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": False, "state": "120", "wanted_state": "100"}}
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 105)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [{"result": {"result": False}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": False, "state": "105", "wanted_state": "100"}}
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"result": {"result": True}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": True, "state": "100", "wanted_state": "100"}}
            ],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 100.0}}],
        }
    )


async def test_and_condition_raises(hass: HomeAssistant) -> None:
    """Test the 'and' condition."""
    config = {
        "alias": "And Condition",
        "condition": "and",
        "conditions": [
            {
                "condition": "state",
                "entity_id": "sensor.temperature",
                "state": "100",
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature2",
                "above": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    # All subconditions raise, the AND-condition should raise
    with pytest.raises(ConditionError):
        test.async_check()
    assert_condition_trace(
        {
            "": [{"error_type": ConditionError}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"error_type": ConditionError}],
            "conditions/1/entity_id/0": [{"error_type": ConditionError}],
        }
    )

    # The first subconditions raises, the second returns True, the AND-condition
    # should raise
    hass.states.async_set("sensor.temperature2", 120)
    with pytest.raises(ConditionError):
        test.async_check()
    assert_condition_trace(
        {
            "": [{"error_type": ConditionError}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 120.0}}],
        }
    )

    # The first subconditions raises, the second returns False, the AND-condition
    # should return False
    hass.states.async_set("sensor.temperature2", 90)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"result": {"result": False}}],
            "conditions/1/entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "state": 90.0,
                        "wanted_state_above": 110.0,
                    }
                }
            ],
        }
    )


async def test_and_condition_with_template(hass: HomeAssistant) -> None:
    """Test the 'and' condition."""
    config = {
        "condition": "and",
        "conditions": [
            {
                "alias": "Template Condition",
                "condition": "template",
                "value_template": '{{ states.sensor.temperature.state == "100" }}',
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 120)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [
                {"result": {"entities": ["sensor.temperature"], "result": False}}
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 105)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()


async def test_and_condition_shorthand(hass: HomeAssistant) -> None:
    """Test the 'and' condition shorthand."""
    config = {
        "alias": "And Condition Shorthand",
        "and": [
            {
                "alias": "Template Condition",
                "condition": "template",
                "value_template": '{{ states.sensor.temperature.state == "100" }}',
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    assert config["alias"] == "And Condition Shorthand"
    assert "and" not in config

    hass.states.async_set("sensor.temperature", 120)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [
                {"result": {"entities": ["sensor.temperature"], "result": False}}
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 105)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()


async def test_and_condition_list_shorthand(hass: HomeAssistant) -> None:
    """Test the 'and' condition list shorthand."""
    config = {
        "alias": "And Condition List Shorthand",
        "condition": [
            {
                "alias": "Template Condition",
                "condition": "template",
                "value_template": '{{ states.sensor.temperature.state == "100" }}',
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    assert config["alias"] == "And Condition List Shorthand"
    assert "and" not in config

    hass.states.async_set("sensor.temperature", 120)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [
                {"result": {"entities": ["sensor.temperature"], "result": False}}
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 105)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()


async def test_conditions_from_config_has_and_semantics(
    hass: HomeAssistant,
) -> None:
    """Test that async_conditions_from_config returns a callable with AND semantics."""
    hass.states.async_set("binary_sensor.test_one", STATE_ON)
    hass.states.async_set("binary_sensor.test_two", STATE_ON)
    configs = await condition.async_validate_conditions_config(
        hass,
        [
            {
                "condition": "state",
                "entity_id": "binary_sensor.test_one",
                "state": STATE_ON,
            },
            {
                "condition": "state",
                "entity_id": "binary_sensor.test_two",
                "state": STATE_ON,
            },
        ],
    )
    test = await condition.async_conditions_from_config(
        hass, configs, logging.getLogger(__name__), "test"
    )
    assert test.async_check() is True
    hass.states.async_set("binary_sensor.test_two", STATE_OFF)
    assert test.async_check() is False


async def test_conditions_from_config_forwards_call(
    hass: HomeAssistant,
) -> None:
    """Test that async_conditions_from_config forwards call."""
    hass.states.async_set("binary_sensor.test_one", STATE_ON)
    hass.states.async_set("binary_sensor.test_two", STATE_ON)
    configs = await condition.async_validate_conditions_config(
        hass,
        [
            {
                "condition": "state",
                "entity_id": "binary_sensor.test_one",
                "state": STATE_ON,
            },
            {
                "condition": "state",
                "entity_id": "binary_sensor.test_two",
                "state": STATE_ON,
            },
        ],
    )
    test = await condition.async_conditions_from_config(
        hass, configs, logging.getLogger(__name__), "test"
    )
    assert test() is True
    hass.states.async_set("binary_sensor.test_two", STATE_OFF)
    assert test() is False


async def test_malformed_and_condition_list_shorthand(hass: HomeAssistant) -> None:
    """Test the 'and' condition list shorthand syntax check."""
    config = {
        "alias": "Bad shorthand syntax",
        "condition": ["bad", "syntax"],
    }

    with pytest.raises(probatio.MultipleInvalid):
        cv.CONDITION_SCHEMA(config)


async def test_or_condition(hass: HomeAssistant) -> None:
    """Test the 'or' condition."""
    config = {
        "alias": "Or Condition",
        "condition": "or",
        "conditions": [
            {
                "condition": "state",
                "entity_id": "sensor.temperature",
                "state": "100",
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    with pytest.raises(ConditionError):
        test.async_check()
    assert_condition_trace(
        {
            "": [{"error_type": ConditionError}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"error_type": ConditionError}],
            "conditions/1/entity_id/0": [{"error_type": ConditionError}],
        }
    )

    hass.states.async_set("sensor.temperature", 120)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [{"result": {"result": False}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": False, "state": "120", "wanted_state": "100"}}
            ],
            "conditions/1": [{"result": {"result": False}}],
            "conditions/1/entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "state": 120.0,
                        "wanted_state_below": 110.0,
                    }
                }
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 105)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"result": {"result": False}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": False, "state": "105", "wanted_state": "100"}}
            ],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 105.0}}],
        }
    )

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"result": {"result": True}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": True, "state": "100", "wanted_state": "100"}}
            ],
        }
    )


async def test_or_condition_raises(hass: HomeAssistant) -> None:
    """Test the 'or' condition."""
    config = {
        "alias": "Or Condition",
        "condition": "or",
        "conditions": [
            {
                "condition": "state",
                "entity_id": "sensor.temperature",
                "state": "100",
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature2",
                "above": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    # All subconditions raise, the OR-condition should raise
    with pytest.raises(ConditionError):
        test.async_check()
    assert_condition_trace(
        {
            "": [{"error_type": ConditionError}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"error_type": ConditionError}],
            "conditions/1/entity_id/0": [{"error_type": ConditionError}],
        }
    )

    # The first subconditions raises, the second returns False, the OR-condition
    # should raise
    hass.states.async_set("sensor.temperature2", 100)
    with pytest.raises(ConditionError):
        test.async_check()
    assert_condition_trace(
        {
            "": [{"error_type": ConditionError}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"result": {"result": False}}],
            "conditions/1/entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "state": 100.0,
                        "wanted_state_above": 110.0,
                    }
                }
            ],
        }
    )

    # The first subconditions raises, the second returns True, the OR-condition
    # should return True
    hass.states.async_set("sensor.temperature2", 120)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 120.0}}],
        }
    )


async def test_or_condition_with_template(hass: HomeAssistant) -> None:
    """Test the 'or' condition."""
    config = {
        "condition": "or",
        "conditions": [
            {'{{ states.sensor.temperature.state == "100" }}'},
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 120)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 105)
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()


async def test_or_condition_shorthand(hass: HomeAssistant) -> None:
    """Test the 'or' condition shorthand."""
    config = {
        "alias": "Or Condition Shorthand",
        "or": [
            {'{{ states.sensor.temperature.state == "100" }}'},
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    assert config["alias"] == "Or Condition Shorthand"
    assert "or" not in config

    hass.states.async_set("sensor.temperature", 120)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 105)
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()


async def test_shorthand_template_condition_in_or(hass: HomeAssistant) -> None:
    """Test shorthand template condition inside or block doesn't crash."""
    config = {
        "condition": "or",
        "conditions": [
            '{{ states("sensor.test") == "on" }}',
            {"condition": "state", "entity_id": "sensor.other", "state": "on"},
        ],
    }
    config = await condition.async_validate_condition_config(hass, config)
    assert config["conditions"][0]["condition"] == "template"

    # Verify the condition can actually be evaluated at runtime
    test = await condition.async_from_config(hass, config)
    hass.states.async_set("sensor.test", "on")
    hass.states.async_set("sensor.other", "off")
    assert test.async_check()


async def test_not_condition(hass: HomeAssistant) -> None:
    """Test the 'not' condition."""
    config = {
        "alias": "Not Condition",
        "condition": "not",
        "conditions": [
            {
                "condition": "state",
                "entity_id": "sensor.temperature",
                "state": "100",
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 50,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    with pytest.raises(ConditionError):
        test.async_check()
    assert_condition_trace(
        {
            "": [{"error_type": ConditionError}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"error_type": ConditionError}],
            "conditions/1/entity_id/0": [{"error_type": ConditionError}],
        }
    )

    hass.states.async_set("sensor.temperature", 101)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"result": {"result": False}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": False, "state": "101", "wanted_state": "100"}}
            ],
            "conditions/1": [{"result": {"result": False}}],
            "conditions/1/entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "state": 101.0,
                        "wanted_state_below": 50.0,
                    }
                }
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 50)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"result": {"result": False}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": False, "state": "50", "wanted_state": "100"}}
            ],
            "conditions/1": [{"result": {"result": False}}],
            "conditions/1/entity_id/0": [
                {"result": {"result": False, "state": 50.0, "wanted_state_below": 50.0}}
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 49)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [{"result": {"result": False}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": False, "state": "49", "wanted_state": "100"}}
            ],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 49.0}}],
        }
    )

    hass.states.async_set("sensor.temperature", 100)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [{"result": {"result": True}}],
            "conditions/0/entity_id/0": [
                {"result": {"result": True, "state": "100", "wanted_state": "100"}}
            ],
        }
    )


async def test_not_condition_raises(hass: HomeAssistant) -> None:
    """Test the 'and' condition."""
    config = {
        "alias": "Not Condition",
        "condition": "not",
        "conditions": [
            {
                "condition": "state",
                "entity_id": "sensor.temperature",
                "state": "100",
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature2",
                "below": 50,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    # All subconditions raise, the NOT-condition should raise
    with pytest.raises(ConditionError):
        test.async_check()
    assert_condition_trace(
        {
            "": [{"error_type": ConditionError}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"error_type": ConditionError}],
            "conditions/1/entity_id/0": [{"error_type": ConditionError}],
        }
    )

    # The first subconditions raises, the second returns False, the NOT-condition
    # should raise
    hass.states.async_set("sensor.temperature2", 90)
    with pytest.raises(ConditionError):
        test.async_check()
    assert_condition_trace(
        {
            "": [{"error_type": ConditionError}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"result": {"result": False}}],
            "conditions/1/entity_id/0": [
                {"result": {"result": False, "state": 90.0, "wanted_state_below": 50.0}}
            ],
        }
    )

    # The first subconditions raises, the second returns True, the NOT-condition
    # should return False
    hass.states.async_set("sensor.temperature2", 40)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [{"error_type": ConditionError}],
            "conditions/0/entity_id/0": [{"error_type": ConditionError}],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 40.0}}],
        }
    )


async def test_not_condition_with_template(hass: HomeAssistant) -> None:
    """Test the 'or' condition."""
    config = {
        "condition": "not",
        "conditions": [
            {
                "condition": "template",
                "value_template": '{{ states.sensor.temperature.state == "100" }}',
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 50,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 101)
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 50)
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 49)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100)
    assert not test.async_check()


async def test_not_condition_shorthand(hass: HomeAssistant) -> None:
    """Test the 'or' condition shorthand."""
    config = {
        "alias": "Not Condition Shorthand",
        "not": [
            {
                "condition": "template",
                "value_template": '{{ states.sensor.temperature.state == "100" }}',
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 50,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    assert config["alias"] == "Not Condition Shorthand"
    assert "not" not in config

    hass.states.async_set("sensor.temperature", 101)
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 50)
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 49)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100)
    assert not test.async_check()


async def test_time_window(hass: HomeAssistant) -> None:
    """Test time condition windows."""
    sixam = "06:00:00"
    sixpm = "18:00:00"

    config1 = {
        "alias": "Time Cond",
        "condition": "time",
        "after": sixam,
        "before": sixpm,
    }
    config1 = cv.CONDITION_SCHEMA(config1)
    config1 = await condition.async_validate_condition_config(hass, config1)
    config2 = {
        "alias": "Time Cond",
        "condition": "time",
        "after": sixpm,
        "before": sixam,
    }
    config2 = cv.CONDITION_SCHEMA(config2)
    config2 = await condition.async_validate_condition_config(hass, config2)
    test1 = await condition.async_from_config(hass, config1)
    test2 = await condition.async_from_config(hass, config2)

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=3),
    ):
        assert not test1.async_check()
        assert test2.async_check()

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=9),
    ):
        assert test1.async_check()
        assert not test2.async_check()

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=15),
    ):
        assert test1.async_check()
        assert not test2.async_check()

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=21),
    ):
        assert not test1.async_check()
        assert test2.async_check()


async def test_time_using_input_datetime(hass: HomeAssistant) -> None:
    """Test time conditions using input_datetime entities."""
    await async_setup_component(
        hass,
        "input_datetime",
        {
            "input_datetime": {
                "am": {"has_date": True, "has_time": True},
                "pm": {"has_date": True, "has_time": True},
            }
        },
    )

    await hass.services.async_call(
        "input_datetime",
        "set_datetime",
        {
            "entity_id": "input_datetime.am",
            "datetime": str(
                dt_util.now()
                .replace(hour=6, minute=0, second=0, microsecond=0)
                .replace(tzinfo=None)
            ),
        },
        blocking=True,
    )

    await hass.services.async_call(
        "input_datetime",
        "set_datetime",
        {
            "entity_id": "input_datetime.pm",
            "datetime": str(
                dt_util.now()
                .replace(hour=18, minute=0, second=0, microsecond=0)
                .replace(tzinfo=None)
            ),
        },
        blocking=True,
    )

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=3),
    ):
        assert not condition.time(
            hass, after="input_datetime.am", before="input_datetime.pm"
        )
        assert condition.time(
            hass, after="input_datetime.pm", before="input_datetime.am"
        )

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=9),
    ):
        assert condition.time(
            hass, after="input_datetime.am", before="input_datetime.pm"
        )
        assert not condition.time(
            hass, after="input_datetime.pm", before="input_datetime.am"
        )

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=15),
    ):
        assert condition.time(
            hass, after="input_datetime.am", before="input_datetime.pm"
        )
        assert not condition.time(
            hass, after="input_datetime.pm", before="input_datetime.am"
        )

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=21),
    ):
        assert not condition.time(
            hass, after="input_datetime.am", before="input_datetime.pm"
        )
        assert condition.time(
            hass, after="input_datetime.pm", before="input_datetime.am"
        )

    # Trigger on PM time
    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=18, minute=0, second=0),
    ):
        assert condition.time(
            hass, after="input_datetime.pm", before="input_datetime.am"
        )
        assert not condition.time(
            hass, after="input_datetime.am", before="input_datetime.pm"
        )
        assert condition.time(hass, after="input_datetime.pm")
        assert not condition.time(hass, before="input_datetime.pm")

    # Trigger on AM time
    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=6, minute=0, second=0),
    ):
        assert not condition.time(
            hass, after="input_datetime.pm", before="input_datetime.am"
        )
        assert condition.time(
            hass, after="input_datetime.am", before="input_datetime.pm"
        )
        assert condition.time(hass, after="input_datetime.am")
        assert not condition.time(hass, before="input_datetime.am")

    with pytest.raises(ConditionError):
        condition.time(hass, after="input_datetime.not_existing")

    with pytest.raises(ConditionError):
        condition.time(hass, before="input_datetime.not_existing")


async def test_time_using_time(hass: HomeAssistant) -> None:
    """Test time conditions using time entities."""
    hass.states.async_set(
        "time.am",
        "06:00:00",  # 6 am local time
    )
    hass.states.async_set(
        "time.pm",
        "18:00:00",  # 6 pm local time
    )
    hass.states.async_set(
        "time.unknown_state",
        STATE_UNKNOWN,
    )
    hass.states.async_set(
        "time.unavailable_state",
        STATE_UNAVAILABLE,
    )

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=3),
    ):
        assert not condition.time(hass, after="time.am", before="time.pm")
        assert condition.time(hass, after="time.pm", before="time.am")

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=9),
    ):
        assert condition.time(hass, after="time.am", before="time.pm")
        assert not condition.time(hass, after="time.pm", before="time.am")

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=15),
    ):
        assert condition.time(hass, after="time.am", before="time.pm")
        assert not condition.time(hass, after="time.pm", before="time.am")

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=21),
    ):
        assert not condition.time(hass, after="time.am", before="time.pm")
        assert condition.time(hass, after="time.pm", before="time.am")

    # Trigger on PM time
    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=18, minute=0, second=0),
    ):
        assert condition.time(hass, after="time.pm", before="time.am")
        assert not condition.time(hass, after="time.am", before="time.pm")
        assert condition.time(hass, after="time.pm")
        assert not condition.time(hass, before="time.pm")

    # Trigger on AM time
    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=6, minute=0, second=0),
    ):
        assert not condition.time(hass, after="time.pm", before="time.am")
        assert condition.time(hass, after="time.am", before="time.pm")
        assert condition.time(hass, after="time.am")
        assert not condition.time(hass, before="time.am")

    assert not condition.time(hass, after="time.unknown_state")
    assert not condition.time(hass, before="time.unavailable_state")

    with pytest.raises(ConditionError):
        condition.time(hass, after="time.not_existing")

    with pytest.raises(ConditionError):
        condition.time(hass, before="time.not_existing")


async def test_time_using_sensor(hass: HomeAssistant) -> None:
    """Test time conditions using sensor entities."""
    hass.states.async_set(
        "sensor.am",
        "2021-06-03 13:00:00.000000+00:00",  # 6 am local time
        {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TIMESTAMP},
    )
    hass.states.async_set(
        "sensor.pm",
        "2020-06-01 01:00:00.000000+00:00",  # 6 pm local time
        {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TIMESTAMP},
    )
    hass.states.async_set(
        "sensor.uptime_am",
        "2021-06-03 13:00:00.000000+00:00",  # 6 am local time
        {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.UPTIME},
    )
    hass.states.async_set(
        "sensor.no_device_class",
        "2020-06-01 01:00:00.000000+00:00",
    )
    hass.states.async_set(
        "sensor.invalid_timestamp",
        "This is not a timestamp",
        {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TIMESTAMP},
    )

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=3),
    ):
        assert not condition.time(hass, after="sensor.am", before="sensor.pm")
        assert condition.time(hass, after="sensor.pm", before="sensor.am")

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=9),
    ):
        assert condition.time(hass, after="sensor.am", before="sensor.pm")
        assert condition.time(hass, after="sensor.uptime_am", before="sensor.pm")
        assert not condition.time(hass, after="sensor.pm", before="sensor.am")

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=15),
    ):
        assert condition.time(hass, after="sensor.am", before="sensor.pm")
        assert not condition.time(hass, after="sensor.pm", before="sensor.am")

    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=21),
    ):
        assert not condition.time(hass, after="sensor.am", before="sensor.pm")
        assert condition.time(hass, after="sensor.pm", before="sensor.am")

    # Trigger on PM time
    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=18, minute=0, second=0),
    ):
        assert condition.time(hass, after="sensor.pm", before="sensor.am")
        assert not condition.time(hass, after="sensor.am", before="sensor.pm")
        assert condition.time(hass, after="sensor.pm")
        assert not condition.time(hass, before="sensor.pm")

        # Even though valid, the device class is missing
        assert not condition.time(hass, after="sensor.no_device_class")
        assert not condition.time(hass, before="sensor.no_device_class")

    # Trigger on AM time
    with patch(
        "homeassistant.helpers.condition.conditions.dt_util.now",
        return_value=dt_util.now().replace(hour=6, minute=0, second=0),
    ):
        assert not condition.time(hass, after="sensor.pm", before="sensor.am")
        assert condition.time(hass, after="sensor.am", before="sensor.pm")
        assert condition.time(hass, after="sensor.am")
        assert not condition.time(hass, before="sensor.am")

    assert not condition.time(hass, after="sensor.invalid_timestamp")
    assert not condition.time(hass, before="sensor.invalid_timestamp")

    with pytest.raises(ConditionError):
        condition.time(hass, after="sensor.not_existing")

    with pytest.raises(ConditionError):
        condition.time(hass, before="sensor.not_existing")


async def test_state_raises(hass: HomeAssistant) -> None:
    """Test that state raises ConditionError on errors."""
    # No entity
    with pytest.raises(ConditionError, match="no entity"):
        condition.state(hass, entity=None, req_state="missing")

    # Unknown entities
    config = {
        "condition": "state",
        "entity_id": ["sensor.door_unknown", "sensor.window_unknown"],
        "state": "open",
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    with pytest.raises(ConditionError, match="unknown entity.*door"):
        test.async_check()
    with pytest.raises(ConditionError, match="unknown entity.*window"):
        test.async_check()

    # Unknown state entity

    config = {
        "condition": "state",
        "entity_id": "sensor.door",
        "state": "input_text.missing",
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.door", "open")
    with pytest.raises(ConditionError, match="input_text.missing"):
        test.async_check()


@pytest.mark.parametrize(
    "req_state",
    [
        pytest.param("100", id="scalar"),
        pytest.param(["100"], id="single_item_list"),
    ],
)
async def test_state_for(hass: HomeAssistant, req_state: str | list[str]) -> None:
    """Test state with duration.

    A single-element list `state` is equivalent to the scalar form.
    """
    config = {
        "condition": "and",
        "conditions": [
            {
                "condition": "state",
                "entity_id": ["sensor.temperature"],
                "state": req_state,
                "for": {"seconds": 5},
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 100)
    assert not test.async_check()

    now = dt_util.utcnow() + timedelta(seconds=5)
    with freeze_time(now):
        assert test.async_check()


async def test_state_for_list_of_states(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test state with duration and a list of states.

    The entity must stay in one of the listed states for the whole duration;
    changing between listed states restarts the duration. This matches the
    state trigger with a duration and a list of states.
    """
    config = {
        "condition": "state",
        "entity_id": "light.kitchen",
        "state": ["off", "unavailable"],
        "for": {"minutes": 5},
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("light.kitchen", "on")
    freezer.tick(timedelta(minutes=10))
    assert not test.async_check()

    hass.states.async_set("light.kitchen", "off")
    freezer.tick(timedelta(minutes=4))
    assert not test.async_check()
    freezer.tick(timedelta(minutes=1, seconds=1))
    assert test.async_check()

    # Changing to another listed state restarts the duration
    hass.states.async_set("light.kitchen", "unavailable")
    freezer.tick(timedelta(minutes=4))
    assert not test.async_check()
    freezer.tick(timedelta(minutes=1, seconds=1))
    assert test.async_check()


async def test_state_for_template(hass: HomeAssistant) -> None:
    """Test state with templated duration."""
    config = {
        "condition": "and",
        "conditions": [
            {
                "condition": "state",
                "entity_id": ["sensor.temperature"],
                "state": "100",
                "for": {"seconds": "{{ states('input_number.test')|int }}"},
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 100)
    hass.states.async_set("input_number.test", 5)
    assert not test.async_check()

    now = dt_util.utcnow() + timedelta(seconds=5)
    with freeze_time(now):
        assert test.async_check()


@pytest.mark.parametrize("for_template", [{"{{invalid}}": 5}, {"hours": "{{ 1/0 }}"}])
async def test_state_for_invalid_template(
    hass: HomeAssistant, for_template: dict[str, Any]
) -> None:
    """Test state with invalid templated duration."""
    config = {
        "condition": "and",
        "conditions": [
            {
                "condition": "state",
                "entity_id": ["sensor.temperature"],
                "state": "100",
                "for": for_template,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 100)
    hass.states.async_set("input_number.test", 5)
    with pytest.raises(ConditionError):
        assert not test.async_check()


@pytest.mark.parametrize(
    ("extra_config", "error"),
    [
        pytest.param(
            {"attribute": "battery_level"},
            r"Cannot use 'for' with an attribute",
            id="attribute",
        ),
        pytest.param(
            {"state": "input_number.threshold"},
            r"Cannot use 'for' with a state referencing an entity",
            id="state_from_entity",
        ),
        pytest.param(
            {"state": ["input_number.threshold"]},
            r"Cannot use 'for' with a state referencing an entity",
            id="single_item_list_from_entity",
        ),
        pytest.param(
            {"state": ["100", "input_number.threshold"]},
            r"Cannot use 'for' with a state referencing an entity",
            id="list_with_state_from_entity",
        ),
    ],
)
def test_state_for_not_allowed(extra_config: dict[str, Any], error: str) -> None:
    """Test state condition rejects `for` with unsupported `state`/`attribute`.

    `for` is anchored to the entity's last_changed. It therefore cannot be
    combined with an attribute or a state resolved from another entity, also
    when that entity is one item of a list.
    """
    config = {
        "condition": "state",
        "entity_id": "sensor.temperature",
        "state": "100",
        "for": {"seconds": 5},
        **extra_config,
    }
    with pytest.raises(probatio.Invalid, match=error):
        cv.CONDITION_SCHEMA(config)


async def test_state_unknown_attribute(hass: HomeAssistant) -> None:
    """Test that state returns False on unknown attribute."""
    # Unknown attribute
    config = {
        "condition": "state",
        "entity_id": "sensor.door",
        "attribute": "model",
        "state": "acme",
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.door", "open")
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "message": (
                            "attribute 'model' of entity sensor.door does not exist"
                        ),
                    }
                }
            ],
        }
    )


@pytest.mark.parametrize(
    ("req_state", "attribute_value", "expected"),
    [
        # A list `state` is matched as alternatives, so the attribute value must
        # equal one of the items; the list itself is never compared as a whole.
        pytest.param(["a", "b"], "a", True, id="item_in_list"),
        pytest.param(["a", "b"], ["a", "b"], False, id="list_is_not_an_item"),
        # Nesting the list makes the list value itself one of the items to match.
        pytest.param([["a", "b"]], ["a", "b"], True, id="list_in_list_of_lists"),
        pytest.param([["a", "b"]], "a", False, id="scalar_not_in_list_of_lists"),
    ],
)
async def test_state_attribute_list_matching(
    hass: HomeAssistant,
    req_state: list[Any],
    attribute_value: str | list[str],
    expected: bool,
) -> None:
    """Test how a state-attribute condition matches against a list `state`.

    A list `state` is treated as alternatives (match any item), so a list-valued
    attribute only matches when the list is nested as an item of `state`. This
    documents the current behavior; the implementation is unchanged.
    """
    config = {
        "condition": "state",
        "entity_id": "sensor.test",
        "attribute": "options",
        "state": req_state,
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.test", "on", {"options": attribute_value})
    assert test.async_check() is expected


async def test_state_multiple_entities(hass: HomeAssistant) -> None:
    """Test with multiple entities in condition."""
    config = {
        "condition": "and",
        "conditions": [
            {
                "condition": "state",
                "entity_id": ["sensor.temperature_1", "sensor.temperature_2"],
                "state": "100",
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature_1", 100)
    hass.states.async_set("sensor.temperature_2", 100)
    assert test.async_check()

    hass.states.async_set("sensor.temperature_1", 101)
    hass.states.async_set("sensor.temperature_2", 100)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature_1", 100)
    hass.states.async_set("sensor.temperature_2", 101)
    assert not test.async_check()


async def test_state_multiple_entities_match_any(hass: HomeAssistant) -> None:
    """Test with multiple entities in condition with match any."""
    config = {
        "condition": "and",
        "conditions": [
            {
                "condition": "state",
                "entity_id": ["sensor.temperature_1", "sensor.temperature_2"],
                "match": "any",
                "state": "100",
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature_1", 100)
    hass.states.async_set("sensor.temperature_2", 100)
    assert test.async_check()

    hass.states.async_set("sensor.temperature_1", 101)
    hass.states.async_set("sensor.temperature_2", 100)
    assert test.async_check()

    hass.states.async_set("sensor.temperature_1", 100)
    hass.states.async_set("sensor.temperature_2", 101)
    assert test.async_check()

    hass.states.async_set("sensor.temperature_1", 101)
    hass.states.async_set("sensor.temperature_2", 101)
    assert not test.async_check()


async def test_multiple_states(hass: HomeAssistant) -> None:
    """Test with multiple states in condition."""
    config = {
        "condition": "and",
        "conditions": [
            {
                "alias": "State Condition",
                "condition": "state",
                "entity_id": "sensor.temperature",
                "state": ["100", "200"],
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 200)
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 42)
    assert not test.async_check()


async def test_state_attribute(hass: HomeAssistant) -> None:
    """Test with state attribute in condition."""
    config = {
        "condition": "and",
        "conditions": [
            {
                "condition": "state",
                "entity_id": "sensor.temperature",
                "attribute": "attribute1",
                "state": 200,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 100, {"unknown_attr": 200})
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"attribute1": 200})
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"attribute1": "200"})
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"attribute1": 201})
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"attribute1": None})
    assert not test.async_check()


async def test_state_attribute_boolean(hass: HomeAssistant) -> None:
    """Test with boolean state attribute in condition."""
    config = {
        "condition": "state",
        "entity_id": "sensor.temperature",
        "attribute": "happening",
        "state": False,
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 100, {"happening": 200})
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"happening": True})
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"no_happening": 201})
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"happening": False})
    assert test.async_check()


async def test_state_entity_registry_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test with entity specified by entity registry id."""
    entry = entity_registry.async_get_or_create(
        "switch", "hue", "1234", suggested_object_id="test"
    )
    assert entry.entity_id == "switch.test"
    config = {
        "condition": "state",
        "entity_id": entry.id,
        "state": "on",
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("switch.test", "on")
    assert test.async_check()

    hass.states.async_set("switch.test", "off")
    assert not test.async_check()


async def test_state_using_input_entities(hass: HomeAssistant) -> None:
    """Test state conditions using input_* entities."""
    await async_setup_component(
        hass,
        "input_text",
        {
            "input_text": {
                "hello": {"initial": "goodbye"},
            }
        },
    )

    await async_setup_component(
        hass,
        "input_select",
        {
            "input_select": {
                "hello": {"options": ["cya", "goodbye", "welcome"], "initial": "cya"},
            }
        },
    )

    config = {
        "condition": "and",
        "conditions": [
            {
                "condition": "state",
                "entity_id": "sensor.salut",
                "state": [
                    "input_text.hello",
                    "input_select.hello",
                    "salut",
                ],
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.salut", "goodbye")
    assert test.async_check()

    hass.states.async_set("sensor.salut", "salut")
    assert test.async_check()

    hass.states.async_set("sensor.salut", "hello")
    assert not test.async_check()

    await hass.services.async_call(
        "input_text",
        "set_value",
        {
            "entity_id": "input_text.hello",
            "value": "hi",
        },
        blocking=True,
    )
    assert not test.async_check()

    hass.states.async_set("sensor.salut", "hi")
    assert test.async_check()

    hass.states.async_set("sensor.salut", "cya")
    assert test.async_check()

    await hass.services.async_call(
        "input_select",
        "select_option",
        {
            "entity_id": "input_select.hello",
            "option": "welcome",
        },
        blocking=True,
    )
    assert not test.async_check()

    hass.states.async_set("sensor.salut", "welcome")
    assert test.async_check()


async def test_numeric_state_known_non_matching(hass: HomeAssistant) -> None:
    """Test that numeric_state doesn't match on known non-matching states."""
    hass.states.async_set("sensor.temperature", "unavailable")
    config = {
        "condition": "numeric_state",
        "entity_id": "sensor.temperature",
        "above": 0,
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    # Unavailable state
    assert not test.async_check()

    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "message": (
                            "value 'unavailable' is non-numeric and treated as False"
                        ),
                    }
                }
            ],
        }
    )

    # Unknown state
    hass.states.async_set("sensor.temperature", "unknown")
    assert not test.async_check()

    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "message": (
                            "value 'unknown' is non-numeric and treated as False"
                        ),
                    }
                }
            ],
        }
    )


async def test_numeric_state_raises(hass: HomeAssistant) -> None:
    """Test that numeric_state raises ConditionError on errors."""
    # Unknown entities
    config = {
        "condition": "numeric_state",
        "entity_id": ["sensor.temperature_unknown", "sensor.humidity_unknown"],
        "above": 0,
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    with pytest.raises(ConditionError, match="unknown entity.*temperature"):
        test.async_check()
    with pytest.raises(ConditionError, match="unknown entity.*humidity"):
        test.async_check()

    # Template error
    config = {
        "condition": "numeric_state",
        "entity_id": "sensor.temperature",
        "value_template": "{{ 1 / 0 }}",
        "above": 0,
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 50)
    with pytest.raises(ConditionError, match="ZeroDivisionError"):
        test.async_check()

    # Bad number
    config = {
        "condition": "numeric_state",
        "entity_id": "sensor.temperature",
        "above": 0,
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", "fifty")
    with pytest.raises(ConditionError, match="cannot be processed as a number"):
        test.async_check()

    # Below entity missing
    config = {
        "condition": "numeric_state",
        "entity_id": "sensor.temperature",
        "below": "input_number.missing",
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 50)
    with pytest.raises(ConditionError, match="'below' entity"):
        test.async_check()

    # Below entity not a number
    hass.states.async_set("input_number.missing", "number")
    with pytest.raises(
        ConditionError,
        match="'below'.*input_number.missing.*cannot be processed as a number",
    ):
        test.async_check()

    # Above entity missing
    config = {
        "condition": "numeric_state",
        "entity_id": "sensor.temperature",
        "above": "input_number.missing",
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 50)
    with pytest.raises(ConditionError, match="'above' entity"):
        test.async_check()

    # Above entity not a number
    hass.states.async_set("input_number.missing", "number")
    with pytest.raises(
        ConditionError,
        match="'above'.*input_number.missing.*cannot be processed as a number",
    ):
        test.async_check()


async def test_numeric_state_unknown_attribute(hass: HomeAssistant) -> None:
    """Test that numeric_state returns False on unknown attribute."""
    # Unknown attribute
    config = {
        "condition": "numeric_state",
        "entity_id": "sensor.temperature",
        "attribute": "temperature",
        "above": 0,
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 50)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "message": (
                            "attribute 'temperature' of entity sensor.temperature does"
                            " not exist"
                        ),
                    }
                }
            ],
        }
    )


async def test_numeric_state_multiple_entities(hass: HomeAssistant) -> None:
    """Test with multiple entities in condition."""
    config = {
        "condition": "and",
        "conditions": [
            {
                "alias": "Numeric State Condition",
                "condition": "numeric_state",
                "entity_id": ["sensor.temperature_1", "sensor.temperature_2"],
                "below": 50,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature_1", 49)
    hass.states.async_set("sensor.temperature_2", 49)
    assert test.async_check()

    hass.states.async_set("sensor.temperature_1", 50)
    hass.states.async_set("sensor.temperature_2", 49)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature_1", 49)
    hass.states.async_set("sensor.temperature_2", 50)
    assert not test.async_check()


async def test_numeric_state_attribute(hass: HomeAssistant) -> None:
    """Test with numeric state attribute in condition."""
    config = {
        "condition": "and",
        "conditions": [
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "attribute": "attribute1",
                "below": 50,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 100, {"unknown_attr": 10})
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"attribute1": 49})
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"attribute1": "49"})
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"attribute1": 51})
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100, {"attribute1": None})
    assert not test.async_check()


async def test_numeric_state_entity_registry_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test with entity specified by entity registry id."""
    entry = entity_registry.async_get_or_create(
        "sensor", "hue", "1234", suggested_object_id="test"
    )
    assert entry.entity_id == "sensor.test"
    config = {
        "condition": "numeric_state",
        "entity_id": entry.id,
        "above": 100,
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.test", "110")
    assert test.async_check()

    hass.states.async_set("sensor.test", "90")
    assert not test.async_check()


async def test_numeric_state_using_input_number(hass: HomeAssistant) -> None:
    """Test numeric_state conditions using input_number entities."""
    hass.states.async_set("number.low", 10)
    await async_setup_component(
        hass,
        "input_number",
        {
            "input_number": {
                "high": {"min": 0, "max": 255, "initial": 100},
            }
        },
    )

    config = {
        "condition": "and",
        "conditions": [
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": "input_number.high",
                "above": "number.low",
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 42)
    assert test.async_check()

    hass.states.async_set("sensor.temperature", 10)
    assert not test.async_check()

    hass.states.async_set("sensor.temperature", 100)
    assert not test.async_check()

    hass.states.async_set("input_number.high", "unknown")
    assert not test.async_check()

    hass.states.async_set("input_number.high", "unavailable")
    assert not test.async_check()

    await hass.services.async_call(
        "input_number",
        "set_value",
        {
            "entity_id": "input_number.high",
            "value": 101,
        },
        blocking=True,
    )
    assert test.async_check()

    hass.states.async_set("number.low", "unknown")
    assert not test.async_check()

    hass.states.async_set("number.low", "unavailable")
    assert not test.async_check()

    with pytest.raises(ConditionError):
        condition.async_numeric_state(
            hass, entity="sensor.temperature", below="input_number.not_exist"
        )
    with pytest.raises(ConditionError):
        condition.async_numeric_state(
            hass, entity="sensor.temperature", above="input_number.not_exist"
        )


async def test_extract_entities(hass: HomeAssistant) -> None:
    """Test extracting entities."""
    assert condition.async_extract_entities(
        {
            "condition": "and",
            "conditions": [
                {
                    "condition": "state",
                    "entity_id": "sensor.temperature",
                    "state": "100",
                },
                {
                    "condition": "numeric_state",
                    "entity_id": "sensor.temperature_2",
                    "below": 110,
                },
                {
                    "condition": "not",
                    "conditions": [
                        {
                            "condition": "state",
                            "entity_id": "sensor.temperature_3",
                            "state": "100",
                        },
                        {
                            "condition": "numeric_state",
                            "entity_id": "sensor.temperature_4",
                            "below": 110,
                        },
                        {
                            "condition": "test.modern",
                            "options": {"entity_id": "sensor.options_not"},
                        },
                    ],
                },
                {
                    "condition": "or",
                    "conditions": [
                        {
                            "condition": "state",
                            "entity_id": "sensor.temperature_5",
                            "state": "100",
                        },
                        {
                            "condition": "numeric_state",
                            "entity_id": "sensor.temperature_6",
                            "below": 110,
                        },
                    ],
                },
                {
                    "condition": "state",
                    "entity_id": ["sensor.temperature_7", "sensor.temperature_8"],
                    "state": "100",
                },
                {
                    "condition": "numeric_state",
                    "entity_id": ["sensor.temperature_9", "sensor.temperature_10"],
                    "below": 110,
                },
                {
                    "condition": "zone",
                    "options": {
                        "entity_id": [
                            "device_tracker.paulus",
                            "device_tracker.anne_therese",
                        ],
                        "zone": ["zone.home"],
                    },
                },
                {
                    "condition": "zone.in_zone",
                    "target": {"entity_id": "person.paulus"},
                    "options": {"zone": "zone.work", "behavior": "any"},
                },
                {
                    "condition": "zone.occupancy_is_detected",
                    "options": {"zone": "zone.school"},
                },
                {
                    "condition": "time",
                    "after": "input_datetime.start",
                    "before": "sensor.end",
                },
                {
                    "condition": "time",
                    "after": "08:00:00",
                },
                {
                    "condition": "test.modern",
                    "options": {"entity_id": ["sensor.options_1", "sensor.options_2"]},
                },
                {
                    "condition": "test.modern",
                    "options": {"entity_id": "sensor.options_single"},
                },
                {
                    "condition": "test.modern",
                    "options": {},
                },
                Template("{{ is_state('light.example', 'on') }}", hass),
            ],
        }
    ) == {
        "device_tracker.anne_therese",
        "device_tracker.paulus",
        "input_datetime.start",
        "person.paulus",
        "sensor.end",
        "sensor.options_1",
        "sensor.options_2",
        "sensor.options_not",
        "sensor.options_single",
        "sensor.temperature",
        "sensor.temperature_2",
        "sensor.temperature_3",
        "sensor.temperature_4",
        "sensor.temperature_5",
        "sensor.temperature_6",
        "sensor.temperature_7",
        "sensor.temperature_8",
        "sensor.temperature_9",
        "sensor.temperature_10",
        "zone.home",
        "zone.school",
        "zone.work",
    }


async def test_extract_entities_zone_condition_validated(hass: HomeAssistant) -> None:
    """Test extracting entities from a validated legacy zone condition.

    Validation moves the top level entity_id and zone fields into options.
    """
    assert await async_setup_component(hass, "zone", {})
    config = await condition.async_validate_condition_config(
        hass,
        {
            "condition": "zone",
            "entity_id": "device_tracker.paulus",
            "zone": "zone.home",
        },
    )
    assert condition.async_extract_entities(config) == {
        "device_tracker.paulus",
        "zone.home",
    }


async def test_extract_devices(hass: HomeAssistant) -> None:
    """Test extracting devices."""
    assert condition.async_extract_devices(
        {
            "condition": "and",
            "conditions": [
                {"condition": "device", "device_id": "abcd", "domain": "light"},
                {"condition": "device", "device_id": "qwer", "domain": "switch"},
                {
                    "condition": "state",
                    "entity_id": "sensor.not_a_device",
                    "state": "100",
                },
                {
                    "condition": "test.modern",
                    "options": {"device_id": ["abcd_options", "qwer_options"]},
                },
                {
                    "condition": "not",
                    "conditions": [
                        {
                            "condition": "device",
                            "device_id": "abcd_not",
                            "domain": "light",
                        },
                        {
                            "condition": "device",
                            "device_id": "qwer_not",
                            "domain": "switch",
                        },
                        {
                            "condition": "test.modern",
                            "options": {"device_id": "abcd_not_options"},
                        },
                    ],
                },
                {
                    "condition": "or",
                    "conditions": [
                        {
                            "condition": "device",
                            "device_id": "abcd_or",
                            "domain": "light",
                        },
                        {
                            "condition": "device",
                            "device_id": "qwer_or",
                            "domain": "switch",
                        },
                    ],
                },
                Template("{{ is_state('light.example', 'on') }}", hass),
            ],
        }
    ) == {
        "abcd",
        "qwer",
        "abcd_not",
        "qwer_not",
        "abcd_or",
        "qwer_or",
        "abcd_options",
        "qwer_options",
        "abcd_not_options",
    }


async def test_condition_template_error(hass: HomeAssistant) -> None:
    """Test invalid template."""
    config = {"condition": "template", "value_template": "{{ undefined.state }}"}
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    with pytest.raises(ConditionError, match="template"):
        test.async_check()


@pytest.mark.parametrize(
    ("value_template", "expectation", "expected_template_errors", "expected_result"),
    [
        # Undefined variable used in a way that raises (e.g. attribute access)
        (
            "{{ trigger.to_state.attributes.event_type == 'double_press' }}",
            pytest.raises(ConditionError),
            ["'trigger' is undefined"],
            {},
        ),
        # Undefined variable used in a way that only warns
        (
            "{{ no_such_variable }}",
            does_not_raise(),
            ["'no_such_variable' is undefined"],
            {"result": False, "entities": []},
        ),
        # A single render can emit more than one message
        (
            "{{ foo }}{{ bar }}",
            does_not_raise(),
            ["'foo' is undefined", "'bar' is undefined"],
            {"result": False, "entities": []},
        ),
    ],
)
async def test_condition_template_error_traced_not_logged(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    value_template: str,
    expectation: AbstractContextManager,
    expected_template_errors: list[str],
    expected_result: dict[str, Any],
) -> None:
    """Test template errors are added to the trace and not logged when opted in.

    The subscribe_condition websocket command re-evaluates a condition every
    second and opts in via trace.suppress_template_error_logging(). Template
    variable errors are then recorded in the trace without being logged.
    """
    caplog.set_level(logging.WARNING)
    config = {"condition": "template", "value_template": value_template}
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    with expectation, trace.suppress_template_error_logging():
        test.async_check()

    # The template errors are recorded in the trace...
    condition_trace = trace.trace_get(clear=False)
    trace.trace_clear()
    trace_element = condition_trace[""][0]
    assert trace_element.template_errors == expected_template_errors
    assert (trace_element._result or {}) == expected_result

    # ...and not logged
    assert "Template variable" not in caplog.text


async def test_condition_template_error_logged_without_opt_in(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test template errors are logged when suppression is not opted in.

    The error is always recorded in the trace, but unless the consumer opts in
    via trace.suppress_template_error_logging() it is also logged as usual.
    """
    caplog.set_level(logging.WARNING)
    config = {"condition": "template", "value_template": "{{ no_such_variable }}"}
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    assert test.async_check() is False

    # Recorded in the trace...
    condition_trace = trace.trace_get(clear=False)
    trace.trace_clear()
    assert condition_trace[""][0].template_errors == ["'no_such_variable' is undefined"]

    # ...and also logged
    assert "Template variable warning: 'no_such_variable' is undefined" in caplog.text


async def test_condition_template_invalid_results(hass: HomeAssistant) -> None:
    """Test template condition render false with invalid results."""
    config = {"condition": "template", "value_template": "{{ 'string' }}"}
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert not test.async_check()

    config = {"condition": "template", "value_template": "{{ 10.1 }}"}
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert not test.async_check()

    config = {"condition": "template", "value_template": "{{ 42 }}"}
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert not test.async_check()

    config = {"condition": "template", "value_template": "{{ [1, 2, 3] }}"}
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert not test.async_check()


async def test_trigger(hass: HomeAssistant) -> None:
    """Test trigger condition."""
    config = {"alias": "Trigger Cond", "condition": "trigger", "id": "123456"}
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    assert not test.async_check()
    assert not test.async_check(variables={})
    assert not test.async_check(variables={"other_var": "123456"})
    assert not test.async_check(variables={"trigger": {"trigger_id": "123456"}})
    assert test.async_check(variables={"trigger": {"id": "123456"}})


async def test_platform_async_get_conditions(hass: HomeAssistant) -> None:
    """Test platform.async_get_conditions will be called if it exists."""
    config = {CONF_DEVICE_ID: "test", CONF_DOMAIN: "test", CONF_CONDITION: "device"}
    with patch(
        "homeassistant.components.device_automation.condition.async_get_conditions",
        AsyncMock(return_value={"_device": AsyncMock()}),
    ) as device_automation_async_get_conditions_mock:
        await condition.async_validate_condition_config(hass, config)
        device_automation_async_get_conditions_mock.assert_awaited()


async def test_platform_multiple_conditions(hass: HomeAssistant) -> None:
    """Test a condition platform with multiple conditions."""

    class MockCondition(Condition):
        """Mock condition."""

        @classmethod
        async def async_validate_config(
            cls, hass: HomeAssistant, config: ConfigType
        ) -> ConfigType:
            """Validate config."""
            return config

    class MockCondition1(MockCondition):
        """Mock condition 1."""

        def _async_check(self, **kwargs) -> bool:
            """Check the condition."""
            return True

    class MockCondition2(MockCondition):
        """Mock condition 2."""

        def _async_check(self, **kwargs) -> bool:
            """Check the condition."""
            return False

    async def async_get_conditions(hass: HomeAssistant) -> dict[str, type[Condition]]:
        return {
            "_": MockCondition1,
            "cond_2": MockCondition2,
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    config_1 = {CONF_CONDITION: "test"}
    config_2 = {CONF_CONDITION: "test.cond_2"}
    config_3 = {CONF_CONDITION: "test.unknown_cond"}
    assert await async_validate_condition_config(hass, config_1) == config_1
    assert await async_validate_condition_config(hass, config_2) == config_2
    with pytest.raises(
        probatio.Invalid, match="Invalid condition 'test.unknown_cond' specified"
    ):
        await async_validate_condition_config(hass, config_3)

    cond = await condition.async_from_config(hass, config_1)
    assert cond.async_check(variables={}) is True

    cond = await condition.async_from_config(hass, config_2)
    assert cond.async_check(variables={}) is False

    with pytest.raises(KeyError):
        await condition.async_from_config(hass, config_3)


async def test_platform_migrate_condition(hass: HomeAssistant) -> None:
    """Test a condition platform with a migration."""

    OPTIONS_SCHEMA_DICT = {
        probatio.Required("option_1"): str,
        probatio.Optional("option_2"): int,
    }

    class MockCondition(Condition):
        """Mock condition."""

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

    async def async_get_conditions(hass: HomeAssistant) -> dict[str, type[Condition]]:
        return {
            "_": MockCondition,
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    config_1 = {
        "condition": "test",
        "option_1": "value_1",
        "option_2": 2,
    }
    config_2 = {
        "condition": "test",
        "option_1": "value_1",
    }
    config_1_migrated = {
        "condition": "test",
        "options": {"option_1": "value_1", "option_2": 2},
    }
    config_2_migrated = {
        "condition": "test",
        "options": {"option_1": "value_1"},
    }

    assert await async_validate_condition_config(hass, config_1) == config_1_migrated
    assert await async_validate_condition_config(hass, config_2) == config_2_migrated
    assert (
        await async_validate_condition_config(hass, config_1_migrated)
        == config_1_migrated
    )
    assert (
        await async_validate_condition_config(hass, config_2_migrated)
        == config_2_migrated
    )


@pytest.mark.parametrize(
    ("config", "expected_errors"),
    [
        pytest.param(
            {"condition": "test", "option_1": "value_1", "option_2": "x"},
            [(["option_2"], "expected int at 'option_2'")],
            id="field_at_top_level",
        ),
        pytest.param(
            {"condition": "test", "option_1": 1, "option_2": "x"},
            [
                (["option_1"], "expected str at 'option_1'"),
                (["option_2"], "expected int at 'option_2'"),
            ],
            id="multiple_fields_at_top_level",
        ),
        pytest.param(
            {"condition": "test", "option_2": 2},
            [(["option_1"], "required key not provided at 'option_1'")],
            id="missing_field",
        ),
        pytest.param(
            {"condition": "test", "options": {"option_2": 2}},
            [
                (
                    ["options", "option_1"],
                    "required key not provided at 'options.option_1'",
                )
            ],
            id="missing_field_in_options",
        ),
        pytest.param(
            {"condition": "test", "options": {"option_1": "value_1", "option_2": "x"}},
            [(["options", "option_2"], "expected int at 'options.option_2'")],
            id="field_in_options",
        ),
    ],
)
async def test_platform_migrate_condition_error_paths(
    hass: HomeAssistant,
    config: ConfigType,
    expected_errors: list[tuple[list[Any], str]],
) -> None:
    """Test errors of migrated conditions are reported where the fields were set."""

    OPTIONS_SCHEMA_DICT = {
        probatio.Required("option_1"): str,
        probatio.Optional("option_2"): int,
    }

    class MockCondition(Condition):
        """Mock condition."""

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

    async def async_get_conditions(hass: HomeAssistant) -> dict[str, type[Condition]]:
        return {
            "_": MockCondition,
        }

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    with pytest.raises(probatio.MultipleInvalid) as exc_info:
        await async_validate_condition_config(hass, config)

    assert [(err.path, str(err)) for err in exc_info.value.errors] == expected_errors


async def _async_validate_schema_and_condition(
    hass: HomeAssistant, config: ConfigType
) -> ConfigType:
    """Validate a condition with its schema and then with the condition helper."""
    return await async_validate_condition_config(hass, cv.CONDITION_SCHEMA(config))


async def test_platform_backwards_compatibility_for_new_style_configs(
    hass: HomeAssistant,
) -> None:
    """Test backwards compatibility for old-style conditions with new-style configs."""
    config_old_style = {
        "condition": "numeric_state",
        "entity_id": ["sensor.test"],
        "above": 50,
    }
    result = await _async_validate_schema_and_condition(hass, config_old_style)
    assert result == config_old_style

    config_new_style = {
        "condition": "numeric_state",
        "options": {
            "entity_id": ["sensor.test"],
            "above": 50,
        },
    }
    result = await _async_validate_schema_and_condition(hass, config_new_style)
    assert result == config_old_style


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        pytest.param(
            {
                "condition": "state",
                "options": {"entity_id": "light.test", "state": "on"},
            },
            {
                "condition": "state",
                "entity_id": ["light.test"],
                "state": "on",
                "match": "all",
            },
            id="state",
        ),
        pytest.param(
            {
                "condition": "numeric_state",
                "alias": "Test",
                "enabled": False,
                "options": {"entity_id": "sensor.test", "above": "5"},
            },
            {
                "condition": "numeric_state",
                "alias": "Test",
                "enabled": False,
                "entity_id": ["sensor.test"],
                "above": 5.0,
            },
            id="numeric_state",
        ),
        pytest.param(
            {"condition": "time", "options": {"after": "10:00"}},
            {"condition": "time", "after": time(10, 0)},
            id="time",
        ),
        pytest.param(
            {"condition": "trigger", "options": {"id": "test"}},
            {"condition": "trigger", "id": ["test"]},
            id="trigger",
        ),
    ],
)
async def test_new_style_config_validation(
    hass: HomeAssistant, config: ConfigType, expected: ConfigType
) -> None:
    """Test old-style conditions with new-style configs are validated."""
    assert await _async_validate_schema_and_condition(hass, config) == expected


async def test_new_style_config_validation_templates(hass: HomeAssistant) -> None:
    """Test templates of old-style conditions with new-style configs."""
    config = {
        "condition": "template",
        "enabled": "{{ true }}",
        "options": {"value_template": "{{ false }}"},
    }
    assert await _async_validate_schema_and_condition(hass, config) == {
        "condition": "template",
        "enabled": Template("{{ true }}", hass),
        "value_template": Template("{{ false }}", hass),
    }


@pytest.mark.parametrize(
    ("config", "expected_errors"),
    [
        pytest.param(
            {"condition": "state", "options": {"state": "on"}},
            [
                (
                    probatio.RequiredFieldInvalid,
                    ["options", "entity_id"],
                    "required key not provided",
                )
            ],
            id="state_missing_entity_id",
        ),
        pytest.param(
            {"condition": "state", "options": {"entity_id": "light.test"}},
            [
                (
                    probatio.RequiredFieldInvalid,
                    ["options", "state"],
                    "required key not provided",
                )
            ],
            id="state_missing_state",
        ),
        pytest.param(
            {
                "condition": "state",
                "options": {"entity_id": "light.test", "state": 5},
            },
            [(probatio.TypeInvalid, ["options", "state"], "expected str")],
            id="state_invalid_state",
        ),
        pytest.param(
            {
                "condition": "state",
                "options": {"entity_id": "light.test", "state": "on", "extra": 1},
            },
            [(probatio.ExtraKeysInvalid, ["options", "extra"], "not a valid option")],
            id="state_extra_key",
        ),
        pytest.param(
            {"condition": "state", "options": "invalid"},
            [
                (probatio.ExtraKeysInvalid, ["options"], "not a valid option"),
                (
                    probatio.RequiredFieldInvalid,
                    ["entity_id"],
                    "required key not provided",
                ),
                (probatio.RequiredFieldInvalid, ["state"], "required key not provided"),
            ],
            id="state_options_not_a_dict",
        ),
        pytest.param(
            {
                "condition": "state",
                "entity_id": "light.test",
                "options": {"state": "on"},
            },
            [
                (probatio.ExtraKeysInvalid, ["options"], "not a valid option"),
                (probatio.RequiredFieldInvalid, ["state"], "required key not provided"),
            ],
            id="state_field_at_top_level",
        ),
        pytest.param(
            {"condition": "numeric_state", "options": {"above": 5}},
            [
                (
                    probatio.RequiredFieldInvalid,
                    ["options", "entity_id"],
                    "required key not provided",
                )
            ],
            id="numeric_state_missing_entity_id",
        ),
        pytest.param(
            {"condition": "numeric_state", "options": {"entity_id": "sensor.test"}},
            [
                (
                    probatio.RequiredFieldInvalid,
                    [],
                    "at least one of ['below', 'above'] is required",
                )
            ],
            id="numeric_state_missing_threshold",
        ),
        pytest.param(
            {
                "condition": "numeric_state",
                "options": {"entity_id": "sensor.test", "above": "invalid"},
            },
            [(probatio.CoerceInvalid, ["options", "above"], "expected float")],
            id="numeric_state_invalid_threshold",
        ),
        pytest.param(
            {
                "condition": "numeric_state",
                "options": {"entity_id": "sensor.test", "above": 5, "extra": 1},
            },
            [(probatio.ExtraKeysInvalid, ["options", "extra"], "not a valid option")],
            id="numeric_state_extra_key",
        ),
        pytest.param(
            {"condition": "template", "options": {}},
            [
                (
                    probatio.RequiredFieldInvalid,
                    ["options", "value_template"],
                    "required key not provided",
                )
            ],
            id="template_missing_value_template",
        ),
        pytest.param(
            {"condition": "time", "options": {"after": "invalid"}},
            [
                (
                    probatio.Invalid,
                    ["options", "after"],
                    "Invalid time specified: invalid",
                )
            ],
            id="time_invalid_after",
        ),
        pytest.param(
            {"condition": "time", "options": {}},
            [
                (
                    probatio.RequiredFieldInvalid,
                    [],
                    "at least one of ['before', 'after', 'weekday'] is required",
                )
            ],
            id="time_missing_fields",
        ),
        pytest.param(
            {"condition": "trigger", "options": {}},
            [
                (
                    probatio.RequiredFieldInvalid,
                    ["options", "id"],
                    "required key not provided",
                )
            ],
            id="trigger_missing_id",
        ),
        pytest.param(
            {
                "condition": "and",
                "conditions": [
                    {
                        "condition": "state",
                        "entity_id": "light.test",
                        "state": "on",
                    },
                    {"condition": "state", "options": {"state": "on"}},
                ],
            },
            [
                (
                    probatio.RequiredFieldInvalid,
                    ["conditions", 1, "options", "entity_id"],
                    "required key not provided",
                )
            ],
            id="nested_state_missing_entity_id",
        ),
        pytest.param(
            {"or": [{"not": [{"condition": "time", "options": {"after": "invalid"}}]}]},
            [
                (
                    probatio.Invalid,
                    ["or", 0, "not", 0, "options", "after"],
                    "Invalid time specified: invalid",
                )
            ],
            id="nested_shorthand_time_invalid_after",
        ),
    ],
)
async def test_new_style_config_validation_errors(
    hass: HomeAssistant,
    config: ConfigType,
    expected_errors: list[tuple[type[probatio.Invalid], list[str | int], str]],
) -> None:
    """Test validation errors of old-style conditions with new-style configs."""
    with pytest.raises(probatio.MultipleInvalid) as exc_info:
        await _async_validate_schema_and_condition(hass, config)

    assert [
        (type(err), err.path, err.error_message) for err in exc_info.value.errors
    ] == expected_errors


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        pytest.param(
            {"condition": "sun", "options": {"after": "sunset"}},
            {"condition": "sun", "options": {"after": "sunset"}},
            id="options",
        ),
        pytest.param(
            {"condition": "sun", "after": "sunset"},
            {"condition": "sun", "options": {"after": "sunset"}},
            id="fields_at_top_level",
        ),
    ],
)
async def test_new_style_config_validation_platform_condition(
    hass: HomeAssistant, config: ConfigType, expected: ConfigType
) -> None:
    """Test the options of a condition of a platform are kept in options."""
    assert await _async_validate_schema_and_condition(hass, config) == expected


async def test_new_style_config_validation_platform_condition_error(
    hass: HomeAssistant,
) -> None:
    """Test an error of a condition of a platform is reported in options."""
    with pytest.raises(probatio.MultipleInvalid) as exc_info:
        await _async_validate_schema_and_condition(
            hass, {"condition": "sun", "options": {"after": "invalid"}}
        )

    assert [err.path for err in exc_info.value.errors] == [["options", "after"]]


async def test_get_condition_platform_registers_conditions(
    hass: HomeAssistant,
) -> None:
    """Test _async_get_condition_platform registers and notifies."""

    class MockCondition(Condition):
        """Mock condition."""

        @classmethod
        async def async_validate_config(
            cls, hass: HomeAssistant, config: ConfigType
        ) -> ConfigType:
            return config

        def _async_check(self, **kwargs) -> bool:
            """Check the condition."""
            return True

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"cond_a": MockCondition, "cond_b": MockCondition}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    subscriber_events: list[set[str]] = []

    async def subscriber(new_conditions: set[str]) -> None:
        subscriber_events.append(new_conditions)

    condition.async_subscribe_platform_events(hass, subscriber)

    assert "test.cond_a" not in hass.data[CONDITIONS]
    assert "test.cond_b" not in hass.data[CONDITIONS]

    # First call registers all conditions from the platform and notifies subscribers
    await _async_get_condition_platform(hass, "test.cond_a")

    assert hass.data[CONDITIONS]["test.cond_a"] == "test"
    assert hass.data[CONDITIONS]["test.cond_b"] == "test"
    assert len(subscriber_events) == 1
    assert subscriber_events[0] == {"test.cond_a", "test.cond_b"}

    # Subsequent calls are idempotent — no re-registration or re-notification
    await _async_get_condition_platform(hass, "test.cond_a")
    await _async_get_condition_platform(hass, "test.cond_b")
    assert len(subscriber_events) == 1


@pytest.mark.parametrize("enabled_value", [True, "{{ 1 == 1 }}"])
async def test_enabled_condition(
    hass: HomeAssistant, enabled_value: bool | str
) -> None:
    """Test an explicitly enabled condition."""
    config = {
        "enabled": enabled_value,
        "condition": "state",
        "entity_id": "binary_sensor.test",
        "state": "on",
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("binary_sensor.test", "on")
    assert test.async_check() is True

    # Still passes, condition is not enabled
    hass.states.async_set("binary_sensor.test", "off")
    assert test.async_check() is False


@pytest.mark.parametrize("enabled_value", [False, "{{ 1 == 9 }}"])
async def test_disabled_condition(
    hass: HomeAssistant, enabled_value: bool | str
) -> None:
    """Test a disabled condition returns none."""
    config = {
        "enabled": enabled_value,
        "condition": "state",
        "entity_id": "binary_sensor.test",
        "state": "on",
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("binary_sensor.test", "on")
    assert test.async_check() is None

    # Still passes, condition is not enabled
    hass.states.async_set("binary_sensor.test", "off")
    assert test.async_check() is None


@pytest.mark.parametrize(
    "condition_config",
    [
        pytest.param(
            {"condition": "state", "entity_id": "light.test", "state": "on"},
            id="legacy",
        ),
        pytest.param(
            {"condition": "light.is_on", "target": {"entity_id": "light.test"}},
            id="platform",
        ),
    ],
)
async def test_condition_enabled_template_run_variables(
    hass: HomeAssistant, condition_config: ConfigType
) -> None:
    """Enabled is rendered for each check, without duplicating the trace."""
    config = cv.CONDITION_SCHEMA(
        {**condition_config, "enabled": "{{ enable_condition }}"}
    )
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    hass.states.async_set("light.test", "off")

    assert test.async_check(variables={"enable_condition": False}) is None
    trace.trace_get(clear=True)
    assert test.async_check(variables={"enable_condition": True}) is False
    assert len(trace.trace_get(clear=False)[""]) == 1
    assert test.async_check(variables={"enable_condition": False}) is None

    hass.states.async_set("light.test", "on")
    assert test.async_check(variables={"enable_condition": True}) is True


async def test_condition_enabled_template_tracks_changes(hass: HomeAssistant) -> None:
    """An enabled wrapper forwards subscriptions and child cleanup."""
    config = cv.CONDITION_SCHEMA(
        {
            "condition": "state",
            "entity_id": "light.test",
            "state": "on",
            "enabled": "{{ enable_condition }}",
        }
    )
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    changed = Mock()
    unsubscribe = await test.async_track_changes(changed)

    hass.states.async_set("light.test", "on")
    await hass.async_block_till_done()
    changed.assert_called_once_with()

    unsubscribe()
    test.async_unload()
    hass.states.async_set("light.test", "off")
    await hass.async_block_till_done()
    changed.assert_called_once_with()


async def test_condition_enabled_template_child_lifecycle(hass: HomeAssistant) -> None:
    """Template enabled conditions set up and unload their child once."""
    await _setup_mock_integration(hass)
    config = cv.CONDITION_SCHEMA(
        {"condition": "test", "enabled": "{{ enable_condition }}"}
    )
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    test._checker.async_setup.assert_awaited_once()
    test.async_unload()
    test._checker.async_unload.assert_called_once()


async def test_condition_enabled_template_error(hass: HomeAssistant) -> None:
    """A failed enabled template raises instead of disabling the condition."""
    config = cv.CONDITION_SCHEMA(
        {
            "condition": "state",
            "entity_id": "light.test",
            "state": "on",
            "enabled": "{{ 1 / divisor }}",
        }
    )
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    with pytest.raises(ConditionError, match="Error rendering condition enabled"):
        test.async_check(variables={"divisor": 0})


async def test_condition_enabled_template_limited(hass: HomeAssistant) -> None:
    """Test conditions enabled template raises for non-limited template uses."""
    config = {
        "enabled": "{{ states('sensor.limited') }}",
        "condition": "state",
        "entity_id": "binary_sensor.test",
        "state": "on",
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)

    test = await condition.async_from_config(hass, config)
    with pytest.raises(ConditionError, match="not supported in limited templates"):
        test.async_check()


async def test_and_condition_with_disabled_condition(hass: HomeAssistant) -> None:
    """Test the 'and' condition with one of the conditions disabled."""
    config = {
        "alias": "And Condition",
        "condition": "and",
        "conditions": [
            {
                "enabled": False,
                "condition": "state",
                "entity_id": "sensor.temperature",
                "state": "100",
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 120)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [{"result": {"result": None}}],
            "conditions/1": [{"result": {"result": False}}],
            "conditions/1/entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "wanted_state_below": 110.0,
                        "state": 120.0,
                    }
                }
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 105)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"result": {"result": None}}],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 105.0}}],
        }
    )

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"result": {"result": None}}],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 100.0}}],
        }
    )


async def test_or_condition_with_disabled_condition(hass: HomeAssistant) -> None:
    """Test the 'or' condition with one of the conditions disabled."""
    config = {
        "alias": "Or Condition",
        "condition": "or",
        "conditions": [
            {
                "enabled": False,
                "condition": "state",
                "entity_id": "sensor.temperature",
                "state": "100",
            },
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "below": 110,
            },
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    hass.states.async_set("sensor.temperature", 120)
    assert not test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": False}}],
            "conditions/0": [{"result": {"result": None}}],
            "conditions/1": [{"result": {"result": False}}],
            "conditions/1/entity_id/0": [
                {
                    "result": {
                        "result": False,
                        "state": 120.0,
                        "wanted_state_below": 110.0,
                    }
                }
            ],
        }
    )

    hass.states.async_set("sensor.temperature", 105)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"result": {"result": None}}],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 105.0}}],
        }
    )

    hass.states.async_set("sensor.temperature", 100)
    assert test.async_check()
    assert_condition_trace(
        {
            "": [{"result": {"result": True}}],
            "conditions/0": [{"result": {"result": None}}],
            "conditions/1": [{"result": {"result": True}}],
            "conditions/1/entity_id/0": [{"result": {"result": True, "state": 100.0}}],
        }
    )


_MODERN_SUN_CONDITIONS = (
    "sun.elevation",
    "sun.is_ascending",
    "sun.is_blue_hour",
    "sun.is_descending",
    "sun.is_evening_twilight",
    "sun.is_golden_hour",
    "sun.is_midnight_sun",
    "sun.is_morning_twilight",
    "sun.is_night",
    "sun.is_polar_night",
    "sun.is_set",
    "sun.is_up",
)


@pytest.mark.parametrize(
    "sun_condition_descriptions",
    [
        """
        _:
          fields:
            after:
              example: sunrise
              selector:
                select:
                  options:
                    - sunrise
                    - sunset
            after_offset:
              selector:
                time: null
            before:
              example: sunrise
              selector:
                select:
                  options:
                    - sunrise
                    - sunset
            before_offset:
              visible:
                field: before
                operator: exists
              selector:
                time: null
        """,
        """
        .sunrise_sunset_selector: &sunrise_sunset_selector
          example: sunrise
          selector:
            select:
              options:
                - sunrise
                - sunset
        .offset_selector: &offset_selector
          selector:
            time: null
        _:
          fields:
            after: *sunrise_sunset_selector
            after_offset: *offset_selector
            before: *sunrise_sunset_selector
            before_offset:
              <<: *offset_selector
              visible:
                field: before
                operator: exists
        """,
    ],
)
async def test_async_get_all_descriptions(
    hass: HomeAssistant,
    sun_condition_descriptions: str,
) -> None:
    """Test async_get_all_descriptions."""
    device_automation_condition_descriptions = """
        _device:
          fields:
            entity:
              selector:
                entity:
                  filter:
                    domain: alarm_control_panel
                    supported_features:
                      - alarm_control_panel.AlarmControlPanelEntityFeature.ARM_HOME
        """
    light_condition_descriptions = """
        is_off:
          target:
            entity:
              domain: light
        is_on:
          target:
            entity:
              domain: light
        is_brightness:
          target:
            entity:
              domain: light
        """

    assert await async_setup_component(hass, SUN_DOMAIN, {})
    assert await async_setup_component(hass, SYSTEM_HEALTH_DOMAIN, {})
    await hass.async_block_till_done()

    def _load_yaml(fname, secrets=None):
        if fname.endswith("device_automation/conditions.yaml"):
            condition_descriptions = device_automation_condition_descriptions
        elif fname.endswith("light/conditions.yaml"):
            condition_descriptions = light_condition_descriptions
        elif fname.endswith("sun/conditions.yaml"):
            condition_descriptions = sun_condition_descriptions
        with io.StringIO(condition_descriptions) as file:
            return parse_yaml(file)

    with (
        patch(
            "homeassistant.helpers.condition.descriptions._load_conditions_files",
            side_effect=condition.descriptions._load_conditions_files,
        ) as proxy_load_conditions_files,
        patch(
            "annotatedyaml.loader.load_yaml",
            side_effect=_load_yaml,
        ),
        patch.object(Integration, "has_conditions", return_value=True),
    ):
        descriptions = await condition.async_get_all_descriptions(hass)

    # Test we only load conditions.yaml for integrations with conditions,
    # system_health has no conditions
    assert proxy_load_conditions_files.mock_calls[0][1][0] == unordered(
        [
            await async_get_integration(hass, SUN_DOMAIN),
        ]
    )

    # system_health does not have conditions and should not be in descriptions
    expected_descriptions = {
        "sun": {
            "fields": {
                "after": {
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
                "after_offset": {"selector": {"time": {}}},
                "before": {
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
                "before_offset": {
                    "selector": {"time": {}},
                    "visible": {"field": "before", "operator": "exists"},
                },
            }
        },
        # The modern sun conditions have no entry in the mocked conditions.yaml.
        **dict.fromkeys(_MODERN_SUN_CONDITIONS),
    }
    assert descriptions == expected_descriptions

    # Verify the cache returns the same object
    assert await condition.async_get_all_descriptions(hass) is descriptions

    # Load the device_automation integration and check a new cache object is created
    assert await async_setup_component(hass, DEVICE_AUTOMATION_DOMAIN, {})
    await hass.async_block_till_done()

    with (
        patch(
            "annotatedyaml.loader.load_yaml",
            side_effect=_load_yaml,
        ),
        patch.object(Integration, "has_conditions", return_value=True),
    ):
        new_descriptions = await condition.async_get_all_descriptions(hass)
    assert new_descriptions is not descriptions
    # The device automation conditions should now be present
    expected_descriptions |= {
        "device": {
            "fields": {
                "entity": {
                    "selector": {
                        "entity": {
                            "filter": [
                                {
                                    "domain": ["alarm_control_panel"],
                                    "supported_features": [1],
                                }
                            ],
                            "multiple": False,
                            "reorder": False,
                        },
                    },
                },
            }
        },
    }
    assert new_descriptions == expected_descriptions

    # Verify the cache returns the same object
    assert await condition.async_get_all_descriptions(hass) is new_descriptions

    # Load the light integration and check a new cache object is created
    assert await async_setup_component(hass, LIGHT_DOMAIN, {})
    await hass.async_block_till_done()

    with (
        patch(
            "annotatedyaml.loader.load_yaml",
            side_effect=_load_yaml,
        ),
        patch.object(Integration, "has_conditions", return_value=True),
    ):
        new_descriptions = await condition.async_get_all_descriptions(hass)
    assert new_descriptions is not descriptions
    # The light conditions should now be present
    assert new_descriptions == expected_descriptions | {
        "light.is_off": {
            "fields": {},
            "target": {
                "entity": [
                    {
                        "domain": [
                            "light",
                        ],
                    },
                ],
            },
        },
        "light.is_on": {
            "fields": {},
            "target": {
                "entity": [
                    {
                        "domain": [
                            "light",
                        ],
                    },
                ],
            },
        },
        "light.is_brightness": {
            "fields": {},
            "target": {
                "entity": [
                    {
                        "domain": [
                            "light",
                        ],
                    },
                ],
            },
        },
    }

    # Verify the cache returns the same object
    assert await condition.async_get_all_descriptions(hass) is new_descriptions

    await hass.data["entity_components"][SUN_DOMAIN]._async_reset()


@pytest.mark.parametrize(
    ("yaml_error", "expected_message"),
    [
        (
            FileNotFoundError("Blah"),
            "Unable to find conditions.yaml for the sun integration",
        ),
        (
            HomeAssistantError("Test error"),
            "Unable to parse conditions.yaml for the sun integration: Test error",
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
            "homeassistant.helpers.condition.descriptions.load_yaml_dict",
            side_effect=_load_yaml_dict,
        ),
        patch.object(Integration, "has_conditions", return_value=True),
    ):
        descriptions = await condition.async_get_all_descriptions(hass)

    assert descriptions == {SUN_DOMAIN: None, **dict.fromkeys(_MODERN_SUN_CONDITIONS)}

    assert expected_message in caplog.text

    await hass.data["entity_components"][SUN_DOMAIN]._async_reset()


@pytest.mark.parametrize(
    ("sun_condition_descriptions", "expected_error"),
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
    sun_condition_descriptions: str,
    expected_error: str,
) -> None:
    """Test async_get_all_descriptions."""
    assert await async_setup_component(hass, SUN_DOMAIN, {})
    await hass.async_block_till_done()

    def _load_yaml(fname, secrets=None):
        with io.StringIO(sun_condition_descriptions) as file:
            return parse_yaml(file)

    with (
        patch(
            "annotatedyaml.loader.load_yaml",
            side_effect=_load_yaml,
        ),
        patch.object(Integration, "has_conditions", return_value=True),
    ):
        descriptions = await condition.async_get_all_descriptions(hass)

    assert descriptions == {"sun": None, **dict.fromkeys(_MODERN_SUN_CONDITIONS)}

    assert (
        f"Unable to parse conditions.yaml for the sun integration: {expected_error}"
    ) in caplog.text

    await hass.data["entity_components"][SUN_DOMAIN]._async_reset()


async def test_invalid_condition_platform(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test invalid condition platform."""
    mock_integration(hass, MockModule("test", async_setup=AsyncMock(return_value=True)))
    mock_platform(hass, "test.condition", MockPlatform())

    await async_setup_component(hass, "test", {})

    assert (
        "Integration test does not provide condition support, skipping" in caplog.text
    )


@patch("annotatedyaml.loader.load_yaml")
@patch.object(Integration, "has_conditions", return_value=True)
async def test_subscribe_conditions(
    mock_has_conditions: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test condition.async_subscribe_platform_events."""
    sun_condition_descriptions = """
        sun: {}
        """

    def _load_yaml(fname, secrets=None):
        if fname.endswith("sun/conditions.yaml"):
            condition_descriptions = sun_condition_descriptions
        else:
            raise FileNotFoundError
        with io.StringIO(condition_descriptions) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml

    async def broken_subscriber(_):
        """Simulate a broken subscriber."""
        raise Exception("Boom!")  # noqa: TRY002

    condition_events = []

    async def good_subscriber(new_conditions: set[str]):
        """Simulate a working subscriber."""
        condition_events.append(new_conditions)

    condition.async_subscribe_platform_events(hass, broken_subscriber)
    condition.async_subscribe_platform_events(hass, good_subscriber)

    assert await async_setup_component(hass, "sun", {})

    assert condition_events == [{"sun", *_MODERN_SUN_CONDITIONS}]
    assert "Error while notifying condition platform listener" in caplog.text

    await hass.data["entity_components"][SUN_DOMAIN]._async_reset()


@patch("annotatedyaml.loader.load_yaml")
@patch.object(Integration, "has_conditions", return_value=True)
@patch(
    "homeassistant.components.light.condition.async_get_conditions",
    new=AsyncMock(return_value={}),
)
async def test_subscribe_conditions_no_conditions(
    mock_has_conditions: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test async_subscribe_platform_events skips platforms without conditions."""
    # Return empty conditions.yaml for light integration, the actual condition
    # descriptions are irrelevant for this test
    light_condition_descriptions = ""

    def _load_yaml(fname, secrets=None):
        if fname.endswith("light/conditions.yaml"):
            condition_descriptions = light_condition_descriptions
        else:
            raise FileNotFoundError
        with io.StringIO(condition_descriptions) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml

    condition_events = []

    async def good_subscriber(new_conditions: set[str]):
        """Simulate a working subscriber."""
        condition_events.append(new_conditions)

    condition.async_subscribe_platform_events(hass, good_subscriber)

    assert await async_setup_component(hass, "light", {})
    await hass.async_block_till_done()
    assert condition_events == []


_DEFAULT_DOMAIN_SPECS = {"test": DomainSpec()}


async def _setup_numerical_condition(
    hass: HomeAssistant,
    condition_options: dict[str, Any],
    target_config: dict[str, Any],
    domain_specs: Mapping[str, DomainSpec] | None = None,
    valid_unit: str | Undefined | None = Undefined,
    primary_entities_only: bool = True,
) -> condition.ConditionChecker:
    """Set up a numerical condition via a mock platform and return the test."""
    condition_cls = make_entity_numerical_condition(
        domain_specs or _DEFAULT_DOMAIN_SPECS,
        valid_unit,
        primary_entities_only=primary_entities_only,
    )

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: target_config,
        CONF_OPTIONS: condition_options,
    }

    config = await async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert test is not None
    return test


@pytest.mark.parametrize(
    ("condition_options", "state_value", "expected"),
    [
        # above only
        ({"threshold": {"type": "above", "value": {"number": 50}}}, "75", True),
        ({"threshold": {"type": "above", "value": {"number": 50}}}, "50", False),
        ({"threshold": {"type": "above", "value": {"number": 50}}}, "25", False),
        # below only
        ({"threshold": {"type": "below", "value": {"number": 50}}}, "25", True),
        ({"threshold": {"type": "below", "value": {"number": 50}}}, "50", False),
        ({"threshold": {"type": "below", "value": {"number": 50}}}, "75", False),
        # between (range) — limits are inclusive, so a value exactly equal
        # to either bound is treated as "inside" and matches
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            "50",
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
            "20",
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
            "80",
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
            "10",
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
            "90",
            False,
        ),
        # outside (inverse of between) — limits are inclusive on the between
        # side, so a value exactly equal to either bound is "inside" and
        # does NOT match outside
        (
            {
                "threshold": {
                    "type": "outside",
                    "value_min": {"number": 20},
                    "value_max": {"number": 80},
                }
            },
            "50",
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
            "20",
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
            "80",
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
            "10",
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
            "90",
            True,
        ),
    ],
)
async def test_numerical_condition_thresholds(
    hass: HomeAssistant,
    condition_options: dict[str, Any],
    state_value: str,
    expected: bool,
) -> None:
    """Test numerical condition above/below thresholds."""
    test = await _setup_numerical_condition(
        hass,
        condition_options=condition_options,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
    )

    hass.states.async_set("test.entity_1", state_value)
    assert test.async_check() is expected


@pytest.mark.parametrize(
    "state_value",
    ["cat", STATE_UNAVAILABLE, STATE_UNKNOWN],
)
async def test_numerical_condition_invalid_state(
    hass: HomeAssistant, state_value: str
) -> None:
    """Test numerical condition with non-numeric or unavailable state values."""
    test = await _setup_numerical_condition(
        hass,
        condition_options={"threshold": {"type": "above", "value": {"number": 50}}},
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
    )

    hass.states.async_set("test.entity_1", state_value)
    assert test.async_check() is False


async def test_numerical_condition_attribute_value_source(
    hass: HomeAssistant,
) -> None:
    """Test numerical condition reads from attribute when value_source is set."""
    test = await _setup_numerical_condition(
        hass,
        domain_specs={"test": DomainSpec(value_source="brightness")},
        condition_options={"threshold": {"type": "above", "value": {"number": 100}}},
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
    )

    # Attribute above threshold -> True
    hass.states.async_set("test.entity_1", "on", {"brightness": 200})
    assert test.async_check() is True

    # Attribute below threshold -> False
    hass.states.async_set("test.entity_1", "on", {"brightness": 50})
    assert test.async_check() is False

    # Missing attribute -> False
    hass.states.async_set("test.entity_1", "on", {})
    assert test.async_check() is False


async def test_numerical_condition_attribute_value_source_skips_unit_check(
    hass: HomeAssistant,
) -> None:
    """Test numerical condition with attribute value_source skips entity unit check.

    When value_source is set, the entity itself may not have ATTR_UNIT_OF_MEASUREMENT
    (e.g., climate target humidity). The valid_unit check should only apply to
    state-based entities, not attribute-based ones.
    """
    test = await _setup_numerical_condition(
        hass,
        domain_specs={"test": DomainSpec(value_source="humidity")},
        condition_options={"threshold": {"type": "above", "value": {"number": 50}}},
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
        valid_unit="%",
    )

    # Entity has no ATTR_UNIT_OF_MEASUREMENT but has the attribute value
    # The unit check should be skipped for attribute-based value sources
    hass.states.async_set("test.entity_1", "auto", {"humidity": 75})
    assert test.async_check() is True

    hass.states.async_set("test.entity_1", "auto", {"humidity": 25})
    assert test.async_check() is False


@pytest.mark.parametrize(
    ("valid_unit", "entity_unit", "expected"),
    [
        # valid_unit="%" — only matching unit passes
        ("%", "%", True),
        ("%", "°C", False),
        ("%", None, False),
        # valid_unit=None — only entities without unit pass
        (None, None, True),
        (None, "%", False),
        # valid_unit=Undefined (default) — any unit passes
        (Undefined, None, True),
        (Undefined, "%", True),
        (Undefined, "°C", True),
    ],
)
async def test_numerical_condition_valid_unit(
    hass: HomeAssistant,
    valid_unit: str | Undefined | None,
    entity_unit: str | None,
    expected: bool,
) -> None:
    """Test numerical condition valid_unit filtering."""
    test = await _setup_numerical_condition(
        hass,
        condition_options={"threshold": {"type": "above", "value": {"number": 50}}},
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
        valid_unit=valid_unit,
    )

    attrs = (
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: entity_unit} if entity_unit else {}
    )
    hass.states.async_set("test.entity_1", "75", attrs)
    assert test.async_check() is expected


@pytest.mark.parametrize(
    ("behavior", "one_match_expected"),
    [
        (BEHAVIOR_ANY, True),
        (BEHAVIOR_ALL, False),
    ],
)
async def test_numerical_condition_behavior(
    hass: HomeAssistant,
    behavior: str,
    one_match_expected: bool,
) -> None:
    """Test numerical condition with behavior any/all."""
    test = await _setup_numerical_condition(
        hass,
        condition_options={
            "threshold": {"type": "above", "value": {"number": 50}},
            ATTR_BEHAVIOR: behavior,
        },
        target_config={TargetKey.ENTITY_ID: ["test.entity_1", "test.entity_2"]},
    )

    # Both above -> True for any and all
    hass.states.async_set("test.entity_1", "75")
    hass.states.async_set("test.entity_2", "80")
    assert test.async_check() is True

    # Only one above -> depends on behavior
    hass.states.async_set("test.entity_2", "25")
    assert test.async_check() is one_match_expected

    # Neither above -> False for any and all
    hass.states.async_set("test.entity_1", "25")
    assert test.async_check() is False


async def test_numerical_condition_schema_requires_above_or_below(
    hass: HomeAssistant,
) -> None:
    """Test numerical condition schema requires at least above or below."""
    condition_cls = make_entity_numerical_condition({"test": DomainSpec()})

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: {TargetKey.ENTITY_ID: "test.entity_1"},
        CONF_OPTIONS: {},
    }
    with pytest.raises(probatio.Invalid):
        await async_validate_condition_config(hass, config)


@pytest.mark.parametrize(
    ("above", "below", "expected_result"),
    [
        (10.0, 10.0, does_not_raise()),
        (20.0, 10.0, pytest.raises(probatio.Invalid, match="must not be greater")),
    ],
)
async def test_numerical_condition_schema_above_must_be_less_than_below(
    hass: HomeAssistant,
    above: float,
    below: float,
    expected_result: AbstractContextManager,
) -> None:
    """Test numerical condition schema rejects above >= below."""
    condition_cls = make_entity_numerical_condition({"test": DomainSpec()})

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: {TargetKey.ENTITY_ID: "test.entity_1"},
        CONF_OPTIONS: {
            "threshold": {
                "type": "between",
                "value_min": {"number": above},
                "value_max": {"number": below},
            }
        },
    }
    with expected_result:
        await async_validate_condition_config(hass, config)


async def _setup_numerical_condition_with_unit(
    hass: HomeAssistant,
    condition_options: dict[str, Any],
    entity_ids: str | list[str],
    domain_specs: Mapping[str, DomainSpec] | None = None,
    base_unit: str = UnitOfTemperature.CELSIUS,
    unit_converter: type = TemperatureConverter,
) -> condition.ConditionChecker:
    """Set up a numerical condition with unit conversion via a mock platform."""
    condition_cls = make_entity_numerical_condition_with_unit(
        domain_specs or _DEFAULT_DOMAIN_SPECS, base_unit, unit_converter
    )

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]

    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: {TargetKey.ENTITY_ID: entity_ids},
        CONF_OPTIONS: condition_options,
    }

    config = await async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert test is not None
    return test


@pytest.mark.parametrize(
    ("condition_options", "state_value", "expected"),
    [
        # above in °F, state in °C (base unit)
        # 75°F ≈ 23.89°C, so 25°C > 23.89°C → True
        (
            {
                "threshold": {
                    "type": "above",
                    "value": {"number": 75, "unit_of_measurement": "°F"},
                }
            },
            "25",
            True,
        ),
        # 75°F ≈ 23.89°C, so 20°C < 23.89°C → False
        (
            {
                "threshold": {
                    "type": "above",
                    "value": {"number": 75, "unit_of_measurement": "°F"},
                }
            },
            "20",
            False,
        ),
        # below in °F, state in °C
        # 70°F ≈ 21.11°C, so 20°C < 21.11°C → True
        (
            {
                "threshold": {
                    "type": "below",
                    "value": {"number": 70, "unit_of_measurement": "°F"},
                }
            },
            "20",
            True,
        ),
        # 70°F ≈ 21.11°C, so 25°C > 21.11°C → False
        (
            {
                "threshold": {
                    "type": "below",
                    "value": {"number": 70, "unit_of_measurement": "°F"},
                }
            },
            "25",
            False,
        ),
        # above in °C (same as base), state in °C
        (
            {
                "threshold": {
                    "type": "above",
                    "value": {"number": 20, "unit_of_measurement": "°C"},
                }
            },
            "25",
            True,
        ),
        (
            {
                "threshold": {
                    "type": "above",
                    "value": {"number": 20, "unit_of_measurement": "°C"},
                }
            },
            "15",
            False,
        ),
        # range with unit conversion
        # 60°F ≈ 15.56°C, 80°F ≈ 26.67°C
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 60, "unit_of_measurement": "°F"},
                    "value_max": {"number": 80, "unit_of_measurement": "°F"},
                }
            },
            "20",
            True,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 60, "unit_of_measurement": "°F"},
                    "value_max": {"number": 80, "unit_of_measurement": "°F"},
                }
            },
            "10",
            False,
        ),
        (
            {
                "threshold": {
                    "type": "between",
                    "value_min": {"number": 60, "unit_of_measurement": "°F"},
                    "value_max": {"number": 80, "unit_of_measurement": "°F"},
                }
            },
            "30",
            False,
        ),
    ],
)
async def test_numerical_condition_with_unit_thresholds(
    hass: HomeAssistant,
    condition_options: dict[str, Any],
    state_value: str,
    expected: bool,
) -> None:
    """Test numerical condition with unit conversion for numeric thresholds."""
    test = await _setup_numerical_condition_with_unit(
        hass,
        condition_options=condition_options,
        entity_ids="test.entity_1",
    )

    hass.states.async_set(
        "test.entity_1",
        state_value,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    assert test.async_check() is expected


async def test_numerical_condition_with_unit_entity_reference(
    hass: HomeAssistant,
) -> None:
    """Test numerical condition with unit conversion for entity reference limits."""
    test = await _setup_numerical_condition_with_unit(
        hass,
        condition_options={
            "threshold": {"type": "above", "value": {"entity": "sensor.temp_limit"}},
        },
        entity_ids="test.entity_1",
    )

    # Entity reference in °F → converted to °C for comparison
    # 75°F ≈ 23.89°C, 25°C > 23.89°C → True
    hass.states.async_set(
        "test.entity_1",
        "25",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "sensor.temp_limit",
        "75",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT},
    )
    assert test.async_check() is True

    # 75°F ≈ 23.89°C, 20°C < 23.89°C → False
    hass.states.async_set(
        "test.entity_1",
        "20",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    assert test.async_check() is False


async def test_numerical_condition_with_unit_entity_reference_incompatible_unit(
    hass: HomeAssistant,
) -> None:
    """Test numerical condition returns false with incompatible unit."""
    test = await _setup_numerical_condition_with_unit(
        hass,
        condition_options={
            "threshold": {"type": "above", "value": {"entity": "sensor.bad_limit"}},
        },
        entity_ids="test.entity_1",
    )

    hass.states.async_set(
        "test.entity_1",
        "25",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    # "%" is not a temperature unit → conversion fails → condition false
    hass.states.async_set(
        "sensor.bad_limit",
        "75",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: "%"},
    )
    assert test.async_check() is False


async def test_numerical_condition_with_unit_tracked_value_conversion(
    hass: HomeAssistant,
) -> None:
    """Test that tracked entity values are converted from entity unit to base unit."""
    test = await _setup_numerical_condition_with_unit(
        hass,
        condition_options={
            "threshold": {
                "type": "above",
                "value": {"number": 20, "unit_of_measurement": "°C"},
            }
        },
        entity_ids="test.entity_1",
    )

    # Entity reports in °F: 80°F ≈ 26.67°C > 20°C → True
    hass.states.async_set(
        "test.entity_1",
        "80",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT},
    )
    assert test.async_check() is True

    # Entity reports in °F: 50°F ≈ 10°C < 20°C → False
    hass.states.async_set(
        "test.entity_1",
        "50",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT},
    )
    assert test.async_check() is False


async def test_numerical_condition_with_unit_attribute_value_source(
    hass: HomeAssistant,
) -> None:
    """Test numerical condition with unit conversion reads from attribute."""
    test = await _setup_numerical_condition_with_unit(
        hass,
        domain_specs={
            "test": DomainSpec(value_source="temperature"),
        },
        condition_options={
            "threshold": {
                "type": "above",
                "value": {"number": 75, "unit_of_measurement": "°F"},
            },
        },
        entity_ids="test.entity_1",
    )

    # 75°F ≈ 23.89°C, attribute=25°C > 23.89°C → True
    hass.states.async_set(
        "test.entity_1",
        "on",
        {
            "temperature": 25,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    assert test.async_check() is True

    # 75°F ≈ 23.89°C, attribute=20°C < 23.89°C → False
    hass.states.async_set(
        "test.entity_1",
        "on",
        {
            "temperature": 20,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    assert test.async_check() is False

    # Missing attribute → False
    hass.states.async_set("test.entity_1", "on", {})
    assert test.async_check() is False


async def test_numerical_condition_with_unit_get_entity_unit_override(
    hass: HomeAssistant,
) -> None:
    """Test that _get_entity_unit can be overridden for custom unit resolution."""

    class CustomCondition(EntityNumericalConditionWithUnitBase):
        """Condition that always reports entities as °F regardless of attributes."""

        _domain_specs = {"test": DomainSpec(value_source="temperature")}
        _base_unit = UnitOfTemperature.CELSIUS
        _unit_converter = TemperatureConverter

        def _get_entity_unit(self, entity_state: State) -> str | None:
            return UnitOfTemperature.FAHRENHEIT

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": CustomCondition}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: {TargetKey.ENTITY_ID: ["test.entity_1"]},
        CONF_OPTIONS: {
            "threshold": {
                "type": "above",
                "value": {"number": 20, "unit_of_measurement": "°C"},
            }
        },
    }
    config = await async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert test is not None

    # Entity attribute is 80 — _get_entity_unit returns °F,
    # so 80°F ≈ 26.67°C > 20°C → True
    hass.states.async_set("test.entity_1", "on", {"temperature": 80})
    assert test.async_check() is True

    # Entity attribute is 50 — 50°F ≈ 10°C < 20°C → False
    hass.states.async_set("test.entity_1", "on", {"temperature": 50})
    assert test.async_check() is False


async def test_numerical_condition_with_unit_schema_accepts_valid_units(
    hass: HomeAssistant,
) -> None:
    """Test that the schema accepts valid temperature units."""
    condition_cls = make_entity_numerical_condition_with_unit(
        {"test": DomainSpec()}, UnitOfTemperature.CELSIUS, TemperatureConverter
    )

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    # Valid unit
    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: {TargetKey.ENTITY_ID: "test.entity_1"},
        CONF_OPTIONS: {
            "threshold": {
                "type": "above",
                "value": {"number": 20, "unit_of_measurement": "°F"},
            }
        },
    }
    result = await async_validate_condition_config(hass, config)
    assert result is not None


async def test_numerical_condition_with_unit_schema_rejects_invalid_units(
    hass: HomeAssistant,
) -> None:
    """Test that the schema rejects invalid temperature units."""
    condition_cls = make_entity_numerical_condition_with_unit(
        {"test": DomainSpec()}, UnitOfTemperature.CELSIUS, TemperatureConverter
    )

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    # Invalid unit
    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: {TargetKey.ENTITY_ID: "test.entity_1"},
        CONF_OPTIONS: {
            "threshold": {
                "type": "above",
                "value": {"number": 20, "unit_of_measurement": "%"},
            }
        },
    }
    with pytest.raises(probatio.Invalid):
        await async_validate_condition_config(hass, config)


@pytest.mark.parametrize(
    "state_value",
    ["cat", STATE_UNAVAILABLE, STATE_UNKNOWN],
)
async def test_numerical_condition_with_unit_invalid_state(
    hass: HomeAssistant, state_value: str
) -> None:
    """Test numerical condition with unit returns false for non-numeric state values."""
    test = await _setup_numerical_condition_with_unit(
        hass,
        condition_options={
            "threshold": {
                "type": "above",
                "value": {"number": 50, "unit_of_measurement": "°C"},
            },
        },
        entity_ids="test.entity_1",
    )

    hass.states.async_set(
        "test.entity_1",
        state_value,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    assert test.async_check() is False


async def test_numerical_condition_with_unit_missing_entity_reference(
    hass: HomeAssistant,
) -> None:
    """Test numerical condition returns false when entity reference does not exist."""
    test = await _setup_numerical_condition_with_unit(
        hass,
        condition_options={
            "threshold": {"type": "above", "value": {"entity": "sensor.nonexistent"}}
        },
        entity_ids="test.entity_1",
    )

    hass.states.async_set(
        "test.entity_1",
        "25",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    assert test.async_check() is False


@pytest.mark.parametrize(
    ("behavior", "one_match_expected"),
    [
        (BEHAVIOR_ANY, True),
        (BEHAVIOR_ALL, False),
    ],
)
async def test_numerical_condition_with_unit_behavior(
    hass: HomeAssistant,
    behavior: str,
    one_match_expected: bool,
) -> None:
    """Test numerical condition with unit conversion respects any/all behavior."""
    test = await _setup_numerical_condition_with_unit(
        hass,
        condition_options={
            ATTR_BEHAVIOR: behavior,
            "threshold": {
                "type": "above",
                "value": {"number": 50, "unit_of_measurement": "°C"},
            },
        },
        entity_ids=["test.entity_1", "test.entity_2"],
    )

    # Both above → True for any and all
    hass.states.async_set(
        "test.entity_1",
        "75",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.entity_2",
        "80",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    assert test.async_check() is True

    # Only one above → depends on behavior
    hass.states.async_set(
        "test.entity_2",
        "25",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    assert test.async_check() is one_match_expected

    # Neither above → False for any and all
    hass.states.async_set(
        "test.entity_1",
        "25",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    assert test.async_check() is False


async def _setup_state_condition(
    hass: HomeAssistant,
    states: str | bool | set[str | bool],
    target_config: dict[str, Any],
    condition_options: dict[str, Any] | None = None,
    domain_specs: Mapping[str, DomainSpec] | None = None,
    primary_entities_only: bool = True,
) -> condition.ConditionChecker:
    """Set up a state condition via a mock platform and return the checker."""
    condition_cls = make_entity_state_condition(
        domain_specs or _DEFAULT_DOMAIN_SPECS,
        states,
        primary_entities_only=primary_entities_only,
    )

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: target_config,
        CONF_OPTIONS: condition_options or {},
    }

    config = await async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert test is not None
    return test


async def test_state_condition_single_entity(hass: HomeAssistant) -> None:
    """Test state condition with a single entity."""
    test = await _setup_state_condition(
        hass, target_config={TargetKey.ENTITY_ID: ["test.entity_1"]}, states=STATE_ON
    )

    hass.states.async_set("test.entity_1", STATE_ON)
    assert test.async_check() is True

    hass.states.async_set("test.entity_1", STATE_OFF)
    assert test.async_check() is False


async def test_state_condition_multiple_target_states(hass: HomeAssistant) -> None:
    """Test state condition matching any of multiple target states."""
    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
        states={"on", "heat"},
    )

    hass.states.async_set("test.entity_1", "on")
    assert test.async_check() is True

    hass.states.async_set("test.entity_1", "heat")
    assert test.async_check() is True

    hass.states.async_set("test.entity_1", "off")
    assert test.async_check() is False


@pytest.mark.parametrize(
    "state_value",
    [STATE_UNAVAILABLE, STATE_UNKNOWN],
)
async def test_state_condition_unavailable_unknown(
    hass: HomeAssistant, state_value: str
) -> None:
    """Test state condition with unavailable/unknown entities.

    Uses three entities: entity_1 is on, entity_2 is unavailable/unknown,
    entity_3 varies. Unavailable/unknown entities are excluded from
    evaluation, so:
    - behavior any: passes if at least one *available* entity matches
    - behavior all: passes if all *available* entities match
    """
    # Single entity: unavailable/unknown → False
    test_single = await _setup_state_condition(
        hass, target_config={TargetKey.ENTITY_ID: ["test.entity_1"]}, states=STATE_ON
    )
    hass.states.async_set("test.entity_1", state_value)
    assert test_single.async_check() is False

    # behavior any: entity_1=on, entity_2=unavailable, entity_3=off
    # → True (entity_1 matches, entity_2 is skipped)
    test_any = await _setup_state_condition(
        hass,
        target_config={
            TargetKey.ENTITY_ID: ["test.entity_1", "test.entity_2", "test.entity_3"]
        },
        states=STATE_ON,
        condition_options={ATTR_BEHAVIOR: BEHAVIOR_ANY},
    )
    hass.states.async_set("test.entity_1", STATE_ON)
    hass.states.async_set("test.entity_2", state_value)
    hass.states.async_set("test.entity_3", STATE_OFF)
    assert test_any.async_check() is True

    # behavior any: entity_1=off, entity_2=unavailable, entity_3=off
    # → False (no available entity matches)
    hass.states.async_set("test.entity_1", STATE_OFF)
    assert test_any.async_check() is False

    # behavior all: entity_1=on, entity_2=unavailable, entity_3=on
    # → True (all *available* entities match, entity_2 is skipped)
    test_all = await _setup_state_condition(
        hass,
        target_config={
            TargetKey.ENTITY_ID: ["test.entity_1", "test.entity_2", "test.entity_3"]
        },
        states=STATE_ON,
        condition_options={ATTR_BEHAVIOR: BEHAVIOR_ALL},
    )
    hass.states.async_set("test.entity_1", STATE_ON)
    hass.states.async_set("test.entity_2", state_value)
    hass.states.async_set("test.entity_3", STATE_ON)
    assert test_all.async_check() is True

    # behavior all: entity_1=on, entity_2=unavailable, entity_3=off
    # → False (entity_3 is available and doesn't match)
    hass.states.async_set("test.entity_3", STATE_OFF)
    assert test_all.async_check() is False


async def test_state_condition_entity_not_found(hass: HomeAssistant) -> None:
    """Test state condition when entity does not exist."""
    test = await _setup_state_condition(
        hass, target_config={TargetKey.ENTITY_ID: ["test.nonexistent"]}, states=STATE_ON
    )

    # Entity doesn't exist — condition should be false
    assert test.async_check() is False


async def test_state_condition_attribute_value_source(hass: HomeAssistant) -> None:
    """Test state condition reads from attribute when value_source is set."""
    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
        states="heat",
        domain_specs={"test": DomainSpec(value_source="hvac_action")},
    )

    hass.states.async_set("test.entity_1", "on", {"hvac_action": "heat"})
    assert test.async_check() is True

    hass.states.async_set("test.entity_1", "on", {"hvac_action": "idle"})
    assert test.async_check() is False

    # Missing attribute
    hass.states.async_set("test.entity_1", "on", {})
    assert test.async_check() is False


@pytest.mark.parametrize(
    ("behavior", "one_match_expected"),
    [(BEHAVIOR_ANY, True), (BEHAVIOR_ALL, False)],
)
async def test_state_condition_behavior(
    hass: HomeAssistant, behavior: str, one_match_expected: bool
) -> None:
    """Test state condition with behavior any/all."""
    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1", "test.entity_2"]},
        states=STATE_ON,
        condition_options={ATTR_BEHAVIOR: behavior},
    )

    # Both on → True for any and all
    hass.states.async_set("test.entity_1", STATE_ON)
    hass.states.async_set("test.entity_2", STATE_ON)
    assert test.async_check() is True

    # Only one on → depends on behavior
    hass.states.async_set("test.entity_2", STATE_OFF)
    assert test.async_check() is one_match_expected

    # Neither on → False for any and all
    hass.states.async_set("test.entity_1", STATE_OFF)
    assert test.async_check() is False


async def test_state_condition_duration_not_met(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test state condition with duration: entity hasn't been in state long enough."""
    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
        states=STATE_ON,
        condition_options={CONF_FOR: {"seconds": 10}},
    )

    hass.states.async_set("test.entity_1", STATE_ON)
    await hass.async_block_till_done()

    # Just turned on — duration not met
    assert test.async_check() is False

    # Advance 5 seconds — still not enough
    freezer.tick(timedelta(seconds=5))
    assert test.async_check() is False


async def test_state_condition_duration_met(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test state condition with duration: entity has been in state long enough."""
    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
        states=STATE_ON,
        condition_options={CONF_FOR: {"seconds": 10}},
    )

    hass.states.async_set("test.entity_1", STATE_ON)
    await hass.async_block_till_done()

    # Advance past duration
    freezer.tick(timedelta(seconds=11))
    assert test.async_check() is True


async def test_state_condition_duration_zero_behaves_like_no_duration(
    hass: HomeAssistant,
) -> None:
    """Test that for: 0 behaves the same as omitting for.

    The UI defaults to 00:00:00, so a zero duration must not require the
    entity to have been in the state for any time — it should pass
    immediately, just like when for is not specified.
    """
    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
        states=STATE_ON,
        condition_options={CONF_FOR: {"seconds": 0}},
    )

    hass.states.async_set("test.entity_1", STATE_ON)
    await hass.async_block_till_done()

    # Should pass immediately — zero duration is the same as no duration
    assert test.async_check() is True


async def test_state_condition_duration_wrong_state(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test state condition with duration: entity in wrong state even after duration."""
    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
        states=STATE_ON,
        condition_options={CONF_FOR: {"seconds": 10}},
    )

    hass.states.async_set("test.entity_1", STATE_OFF)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=11))
    assert test.async_check() is False


async def test_state_condition_duration_reset_on_state_change(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test state condition with duration: timer resets when state changes."""
    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
        states=STATE_ON,
        condition_options={CONF_FOR: {"seconds": 10}},
    )

    hass.states.async_set("test.entity_1", STATE_ON)
    await hass.async_block_till_done()

    # Advance 8 seconds, then toggle off and back on — resets last_changed
    freezer.tick(timedelta(seconds=8))
    hass.states.async_set("test.entity_1", STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set("test.entity_1", STATE_ON)
    await hass.async_block_till_done()

    # 5 seconds after retrigger — not enough
    freezer.tick(timedelta(seconds=5))
    assert test.async_check() is False

    # 6 more seconds (11 from retrigger) — now met
    freezer.tick(timedelta(seconds=6))
    assert test.async_check() is True


@pytest.mark.parametrize(
    ("behavior", "one_match_expected"),
    [(BEHAVIOR_ANY, True), (BEHAVIOR_ALL, False)],
)
async def test_state_condition_duration_behavior(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    behavior: str,
    one_match_expected: bool,
) -> None:
    """Test state condition with duration and behavior any/all."""
    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.ENTITY_ID: ["test.entity_1", "test.entity_2"]},
        states=STATE_ON,
        condition_options={ATTR_BEHAVIOR: behavior, CONF_FOR: {"seconds": 10}},
    )

    hass.states.async_set("test.entity_1", STATE_ON)
    hass.states.async_set("test.entity_2", STATE_ON)
    await hass.async_block_till_done()

    # Both on but duration not met
    assert test.async_check() is False

    # Advance past duration — both on for long enough
    freezer.tick(timedelta(seconds=11))
    assert test.async_check() is True

    # Turn entity_2 off — only one on for duration → depends on behavior
    hass.states.async_set("test.entity_2", STATE_OFF)
    await hass.async_block_till_done()
    assert test.async_check() is one_match_expected

    # Neither on → False for any and all
    hass.states.async_set("test.entity_1", STATE_OFF)
    await hass.async_block_till_done()
    assert test.async_check() is False


@pytest.mark.parametrize(
    "state_value",
    [STATE_UNAVAILABLE, STATE_UNKNOWN],
)
async def test_state_condition_duration_unavailable_unknown(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, state_value: str
) -> None:
    """Test state condition with duration: unavailable/unknown entities are skipped.

    Uses three entities: entity_1=on, entity_2=unavailable, entity_3 varies.
    """
    # behavior any: entity_1=on (long enough), entity_2=unavailable, entity_3=off
    # → True (entity_1 matches and meets duration, entity_2 skipped)
    test_any = await _setup_state_condition(
        hass,
        target_config={
            TargetKey.ENTITY_ID: ["test.entity_1", "test.entity_2", "test.entity_3"]
        },
        states=STATE_ON,
        condition_options={ATTR_BEHAVIOR: BEHAVIOR_ANY, CONF_FOR: {"seconds": 10}},
    )
    hass.states.async_set("test.entity_1", STATE_ON)
    hass.states.async_set("test.entity_2", state_value)
    hass.states.async_set("test.entity_3", STATE_OFF)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=11))
    assert test_any.async_check() is True

    # behavior all: entity_1=on, entity_2=unavailable, entity_3=on (all long enough)
    # → True (all available entities match and meet duration)
    test_all = await _setup_state_condition(
        hass,
        target_config={
            TargetKey.ENTITY_ID: ["test.entity_1", "test.entity_2", "test.entity_3"]
        },
        states=STATE_ON,
        condition_options={ATTR_BEHAVIOR: BEHAVIOR_ALL, CONF_FOR: {"seconds": 10}},
    )
    hass.states.async_set("test.entity_1", STATE_ON)
    hass.states.async_set("test.entity_2", state_value)
    hass.states.async_set("test.entity_3", STATE_ON)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=11))
    assert test_all.async_check() is True

    # entity_3 off → not all available match
    hass.states.async_set("test.entity_3", STATE_OFF)
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=11))
    assert test_all.async_check() is False


async def test_condition_checker_call_calls_async_check(
    hass: HomeAssistant,
) -> None:
    """Test that __call__ calls async_check."""

    class MockChecker(ConditionChecker):
        def _async_check(self, **kwargs: Any) -> bool:
            return True

    checker = MockChecker(hass)
    await checker.async_setup()
    check_mock = Mock(wraps=checker.async_check)
    checker.async_check = check_mock

    assert checker(hass) is True
    check_mock.assert_called_once()


async def test_condition_checker_del_calls_async_unload(
    hass: HomeAssistant,
) -> None:
    """Test that __del__ calls async_unload if not already called."""

    class MockChecker(ConditionChecker):
        def _async_check(self, **kwargs: Any) -> bool:
            return True

    checker = MockChecker(hass)
    unload_mock = Mock(wraps=checker.async_unload)
    checker.async_unload = unload_mock

    # Pylint says we should `del checker`. However, that's not guaranteed
    # to immediately call __del__.
    checker.__del__()  # pylint: disable=unnecessary-dunder-call
    unload_mock.assert_called_once()


async def test_condition_checker_del_skips_if_already_unloaded(
    hass: HomeAssistant,
) -> None:
    """Test that __del__ does not call async_unload if already called."""

    class MockChecker(ConditionChecker):
        def _async_check(self, **kwargs: Any) -> bool:
            return True

    checker = MockChecker(hass)
    unload_mock = Mock(wraps=checker.async_unload)
    checker.async_unload = unload_mock

    # First call sets the flag
    checker.async_unload()
    unload_mock.assert_called_once()
    unload_mock.reset_mock()

    # __del__ should skip since _unloaded is True
    # Pylint says we should `del checker`. However, that's not guaranteed
    # to immediately call __del__.
    checker.__del__()  # pylint: disable=unnecessary-dunder-call
    unload_mock.assert_not_called()


async def _setup_mock_integration(hass: HomeAssistant) -> None:
    """Set up a mock integration with conditions."""

    class MockCondition(Condition):
        def __new__(cls, *args: Any, **kwargs: Any) -> Condition:
            """Return a mock instance that tracks async_setup and async_unload calls."""
            mocked = Mock(spec=Condition)
            mocked.async_setup = AsyncMock()
            mocked.async_unload = Mock()
            return mocked

        @classmethod
        async def async_validate_config(
            cls, hass: HomeAssistant, config: ConfigType
        ) -> ConfigType:
            """Validate config."""
            return config  # Return the config unchanged for testing

        def _async_check(self, **kwargs: Any) -> bool | None:
            """Check the condition."""
            raise NotImplementedError

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": MockCondition}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )


@pytest.mark.parametrize(
    "compound_type",
    ["and", "or", "not"],
)
async def test_compound_condition_forwards_async_unload(
    hass: HomeAssistant, compound_type: str
) -> None:
    """Test that and/or/not compound conditions forward async_unload to children."""
    await _setup_mock_integration(hass)
    config = {
        "condition": compound_type,
        "conditions": [
            {"condition": "test"},
            {"condition": "test"},
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    # The compound checker should hold child checkers
    assert hasattr(test, "_conditions")
    assert len(test._conditions) == 2

    test.async_unload()

    for child in test._conditions:
        child.async_unload.assert_called_once()


@pytest.mark.parametrize(
    ("outer_type", "inner_type"),
    [
        (outer, inner)
        for outer in ("and", "or", "not")
        for inner in ("and", "or", "not")
    ],
)
async def test_nested_compound_condition_forwards_async_unload(
    hass: HomeAssistant, outer_type: str, inner_type: str
) -> None:
    """Test that nested compound conditions forward async_unload recursively."""
    await _setup_mock_integration(hass)
    config = {
        "condition": outer_type,
        "conditions": [
            {
                "condition": inner_type,
                "conditions": [{"condition": "test"}],
            },
            {"condition": "test"},
        ],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)

    # Outer compound with 2 children: an inner compound and a leaf
    assert len(test._conditions) == 2
    inner_checker = test._conditions[0]
    assert hasattr(inner_checker, "_conditions")
    assert len(inner_checker._conditions) == 1

    test.async_unload()

    test._conditions[0]._conditions[0].async_unload.assert_called_once()
    test._conditions[1].async_unload.assert_called_once()


async def test_conditions_from_config_forwards_async_unload(
    hass: HomeAssistant,
) -> None:
    """Test that async_conditions_from_config forwards async_unload to children."""
    await _setup_mock_integration(hass)
    configs = [
        await condition.async_validate_condition_config(hass, {"condition": "test"}),
        await condition.async_validate_condition_config(hass, {"condition": "test"}),
    ]
    test = await condition.async_conditions_from_config(
        hass, configs, logging.getLogger(__name__), "test"
    )

    assert hasattr(test, "_conditions")
    assert len(test._conditions) == 2

    test.async_unload()

    for child in test._conditions:
        child.async_unload.assert_called_once()


@pytest.mark.parametrize(
    "inner_type",
    ["and", "or", "not"],
)
async def test_conditions_from_config_nested_forwards_async_unload(
    hass: HomeAssistant, inner_type: str
) -> None:
    """Test that async_conditions_from_config forwards async_unload recursively."""
    await _setup_mock_integration(hass)
    configs = [
        await condition.async_validate_condition_config(
            hass,
            {
                "condition": inner_type,
                "conditions": [{"condition": "test"}],
            },
        ),
        await condition.async_validate_condition_config(hass, {"condition": "test"}),
    ]
    test = await condition.async_conditions_from_config(
        hass, configs, logging.getLogger(__name__), "test"
    )

    assert len(test._conditions) == 2
    inner_checker = test._conditions[0]
    assert hasattr(inner_checker, "_conditions")
    assert len(inner_checker._conditions) == 1

    test.async_unload()

    test._conditions[0]._conditions[0].async_unload.assert_called_once()
    test._conditions[1].async_unload.assert_called_once()


_ATTR_DOMAIN_SPECS: Mapping[str, DomainSpec] = {
    "test": DomainSpec(value_source="test_attr")
}


async def _setup_attr_state_condition(
    hass: HomeAssistant,
    entity_ids: str | list[str],
    states: str | bool | set[str | bool],
    condition_options: dict[str, Any] | None = None,
) -> condition.ConditionChecker:
    """Set up an attribute-based state condition and return the checker."""
    condition_cls = make_entity_state_condition(
        _ATTR_DOMAIN_SPECS,
        states,
    )

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]

    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: {TargetKey.ENTITY_ID: entity_ids},
        CONF_OPTIONS: condition_options or {},
    }

    config = await async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert test is not None
    return test


async def test_state_condition_attr_duration_not_met(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test attribute-based condition with duration: not met yet."""
    test = await _setup_attr_state_condition(
        hass,
        entity_ids="test.entity_1",
        states={True},
        condition_options={CONF_FOR: {"seconds": 10}},
    )

    hass.states.async_set("test.entity_1", STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    # Just set — duration not met
    assert test.async_check() is False

    freezer.tick(timedelta(seconds=5))
    assert test.async_check() is False


async def test_state_condition_attr_duration_met(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test attribute-based condition with duration: met after waiting."""
    test = await _setup_attr_state_condition(
        hass,
        entity_ids="test.entity_1",
        states={True},
        condition_options={CONF_FOR: {"seconds": 10}},
    )

    hass.states.async_set("test.entity_1", STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=11))
    assert test.async_check() is True


async def test_state_condition_attr_duration_reset_on_attr_change(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test attribute-based condition: timer resets when attribute changes.

    This is the key difference from state-based duration: the tracked value
    is in an attribute, so state.last_changed does not capture it. The
    _valid_since tracking in async_setup handles this correctly.
    """
    test = await _setup_attr_state_condition(
        hass,
        entity_ids="test.entity_1",
        states={True},
        condition_options={CONF_FOR: {"seconds": 10}},
    )

    # Set attribute to True
    hass.states.async_set("test.entity_1", STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    # After 8s, change attribute to False (state stays the same)
    freezer.tick(timedelta(seconds=8))
    hass.states.async_set("test.entity_1", STATE_ON, {"test_attr": False})
    await hass.async_block_till_done()

    # Set attribute back to True
    hass.states.async_set("test.entity_1", STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    # 5s after re-set — not enough (timer was reset)
    freezer.tick(timedelta(seconds=5))
    assert test.async_check() is False

    # 6 more seconds (11 from re-set) — now met
    freezer.tick(timedelta(seconds=6))
    assert test.async_check() is True


@pytest.mark.parametrize(
    ("behavior", "one_match_expected"),
    [(BEHAVIOR_ANY, True), (BEHAVIOR_ALL, False)],
)
async def test_state_condition_attr_duration_behavior(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    behavior: str,
    one_match_expected: bool,
) -> None:
    """Test attribute-based condition with duration and behavior any/all."""
    test = await _setup_attr_state_condition(
        hass,
        entity_ids=["test.entity_1", "test.entity_2"],
        states={True},
        condition_options={ATTR_BEHAVIOR: behavior, CONF_FOR: {"seconds": 10}},
    )

    hass.states.async_set("test.entity_1", STATE_ON, {"test_attr": True})
    hass.states.async_set("test.entity_2", STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    # Both matching but duration not met
    assert test.async_check() is False

    # Advance past duration — both matching long enough
    freezer.tick(timedelta(seconds=11))
    assert test.async_check() is True

    # Change entity_2 attribute — only one matching for duration
    hass.states.async_set("test.entity_2", STATE_ON, {"test_attr": False})
    await hass.async_block_till_done()
    assert test.async_check() is one_match_expected


@dataclass
class _AttrInitStep:
    """A state update step before the condition is created."""

    state: str
    attrs: dict[str, Any] = field(default_factory=dict)
    delay_before: int = 0


@pytest.mark.parametrize(
    ("steps", "duration", "initially_met"),
    [
        # Attribute set to valid 10s ago, no further changes → met (10 >= 5)
        (
            [_AttrInitStep(STATE_ON, {"test_attr": True})],
            10,
            True,
        ),
        # Attribute set to valid 3s ago → not met (3 < 5)
        (
            [_AttrInitStep(STATE_ON, {"test_attr": True})],
            3,
            False,
        ),
        # Attribute set to valid, then main state changes 2s later
        # (attribute stays valid). last_updated is bumped by the state change,
        # so the effective duration is only 2s from the second update → not met
        (
            [
                _AttrInitStep(STATE_ON, {"test_attr": True}),
                _AttrInitStep(STATE_OFF, {"test_attr": True}, delay_before=8),
            ],
            2,
            False,
        ),
        # Same as above but enough time after the state change → met
        (
            [
                _AttrInitStep(STATE_ON, {"test_attr": True}),
                _AttrInitStep(STATE_OFF, {"test_attr": True}, delay_before=2),
            ],
            8,
            True,
        ),
        # Attribute was invalid, then set to valid 4s ago → not met (4 < 5)
        (
            [
                _AttrInitStep(STATE_ON, {"test_attr": False}),
                _AttrInitStep(STATE_ON, {"test_attr": True}, delay_before=6),
            ],
            4,
            False,
        ),
        # Attribute was invalid, then set to valid 6s ago → met (6 >= 5)
        (
            [
                _AttrInitStep(STATE_ON, {"test_attr": False}),
                _AttrInitStep(STATE_ON, {"test_attr": True}, delay_before=4),
            ],
            6,
            True,
        ),
        # Attribute valid → invalid → valid 3s ago → not met (3 < 5)
        (
            [
                _AttrInitStep(STATE_ON, {"test_attr": True}),
                _AttrInitStep(STATE_ON, {"test_attr": False}, delay_before=5),
                _AttrInitStep(STATE_ON, {"test_attr": True}, delay_before=2),
            ],
            3,
            False,
        ),
    ],
    ids=[
        "valid_long_enough",
        "valid_too_short",
        "state_change_bumps_last_updated_not_met",
        "state_change_bumps_last_updated_met",
        "invalid_then_valid_not_met",
        "invalid_then_valid_met",
        "valid_invalid_valid_not_met",
    ],
)
async def test_state_condition_attr_duration_initial_state(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    steps: list[_AttrInitStep],
    duration: int,
    initially_met: bool,
) -> None:
    """Test attribute-based condition initialization without a recorder.

    With no recorder available the condition falls back to anchoring `for:`
    durations to the current state's last_updated. This is conservative: when
    the main state changes but the tracked attribute stays the same,
    last_updated is bumped and the effective duration resets (see the
    `state_change_bumps_last_updated_not_met` case). The recorder-backed
    variant in test_state_condition_attr_duration_initial_state_from_history
    refines this from real history.
    """
    for step in steps:
        freezer.tick(timedelta(seconds=step.delay_before))
        hass.states.async_set("test.entity_1", step.state, step.attrs)
        await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=duration))
    test = await _setup_attr_state_condition(
        hass,
        entity_ids="test.entity_1",
        states={True},
        condition_options={CONF_FOR: {"seconds": 5}},
    )

    assert test.async_check() is initially_met


async def _setup_attr_state_condition_with_target(
    hass: HomeAssistant,
    target: dict[str, Any],
    states: str | bool | set[str | bool],
    condition_options: dict[str, Any] | None = None,
) -> condition.ConditionChecker:
    """Set up an attribute-based state condition with a custom target."""
    condition_cls = make_entity_state_condition(
        _ATTR_DOMAIN_SPECS,
        states,
    )

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: target,
        CONF_OPTIONS: condition_options or {},
    }

    config = await async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert test is not None
    return test


async def test_state_condition_attr_duration_entity_added_to_target(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that _valid_since is primed when an entity is added to the tracked set.

    When targeting by label, adding a label to an entity should make it
    tracked, and if it's already in a valid state, its duration should be
    primed from the state timestamps.
    """
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Test Duration")

    entity_reg = er.async_get(hass)
    entry = entity_reg.async_get_or_create(
        domain="test", platform="test", unique_id="duration_add"
    )

    # Entity starts valid but without the label
    hass.states.async_set(entry.entity_id, STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    # Create condition targeting the label
    test = await _setup_attr_state_condition_with_target(
        hass,
        target={TargetKey.LABEL_ID: label.label_id},
        states={True},
        condition_options={CONF_FOR: {"seconds": 5}},
    )

    # No entities have the label yet — condition has no entities to check,
    # behavior "any" with no matching entities returns False
    assert test.async_check() is False

    # Add the label to the entity — entity is already in valid state
    freezer.tick(timedelta(seconds=1))
    entity_reg.async_update_entity(entry.entity_id, labels={label.label_id})
    await hass.async_block_till_done()

    # Just added — duration not met yet
    assert test.async_check() is False

    # Wait past the duration from when entity was last_updated
    freezer.tick(timedelta(seconds=5))
    assert test.async_check() is True


async def test_state_condition_attr_duration_entity_removed_from_target(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test _valid_since is evicted when entity is removed from tracked set."""
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Test Duration Remove")

    entity_reg = er.async_get(hass)
    entry1 = entity_reg.async_get_or_create(
        domain="test", platform="test", unique_id="duration_remove_1"
    )
    entry2 = entity_reg.async_get_or_create(
        domain="test", platform="test", unique_id="duration_remove_2"
    )
    # Both entities start with the label
    entity_reg.async_update_entity(entry1.entity_id, labels={label.label_id})
    entity_reg.async_update_entity(entry2.entity_id, labels={label.label_id})

    # Both entities in valid state
    hass.states.async_set(entry1.entity_id, STATE_ON, {"test_attr": True})
    hass.states.async_set(entry2.entity_id, STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    test = await _setup_attr_state_condition_with_target(
        hass,
        target={TargetKey.LABEL_ID: label.label_id},
        states={True},
        condition_options={
            ATTR_BEHAVIOR: BEHAVIOR_ALL,
            CONF_FOR: {"seconds": 5},
        },
    )

    # Wait past duration — both valid
    freezer.tick(timedelta(seconds=6))
    assert test.async_check() is True

    # Remove label from entry2
    entity_reg.async_update_entity(entry2.entity_id, labels=set())
    await hass.async_block_till_done()

    # Condition should still be True — only entry1 is tracked now, and it's valid
    assert test.async_check() is True

    # Now remove label from entry1 too
    entity_reg.async_update_entity(entry1.entity_id, labels=set())
    await hass.async_block_till_done()

    # No entities tracked — "all" with empty set is vacuously True
    assert test.async_check() is True

    # Change entry1 to invalid state and re-add its label
    hass.states.async_set(entry1.entity_id, STATE_ON, {"test_attr": False})
    await hass.async_block_till_done()
    entity_reg.async_update_entity(entry1.entity_id, labels={label.label_id})
    await hass.async_block_till_done()

    # entry1 is now tracked again but invalid — "all" fails
    freezer.tick(timedelta(seconds=10))
    assert test.async_check() is False


async def test_state_condition_attr_duration_entity_added_then_state_changes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that a newly added entity's state changes are properly tracked."""
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Test Duration Track")

    entity_reg = er.async_get(hass)
    entry = entity_reg.async_get_or_create(
        domain="test", platform="test", unique_id="duration_track"
    )

    # Entity starts in invalid state
    hass.states.async_set(entry.entity_id, STATE_ON, {"test_attr": False})
    await hass.async_block_till_done()

    # Create condition targeting the label
    test = await _setup_attr_state_condition_with_target(
        hass,
        target={TargetKey.LABEL_ID: label.label_id},
        states={True},
        condition_options={CONF_FOR: {"seconds": 5}},
    )

    # Add the label — entity is invalid, so no priming
    entity_reg.async_update_entity(entry.entity_id, labels={label.label_id})
    await hass.async_block_till_done()
    assert test.async_check() is False

    # Now change to valid state
    freezer.tick(timedelta(seconds=1))
    hass.states.async_set(entry.entity_id, STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    # Just became valid — not long enough
    freezer.tick(timedelta(seconds=3))
    assert test.async_check() is False

    # Now past the duration
    freezer.tick(timedelta(seconds=3))
    assert test.async_check() is True


async def test_state_condition_attr_duration_unrelated_attr_update(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that unrelated attribute updates don't reset the duration timer.

    When the tracked attribute stays valid but another attribute changes,
    _update_valid_since must not overwrite the existing timestamp.
    """
    test = await _setup_attr_state_condition(
        hass,
        entity_ids="test.entity_1",
        states={True},
        condition_options={CONF_FOR: {"seconds": 10}},
    )

    # Set tracked attribute to True
    hass.states.async_set("test.entity_1", STATE_ON, {"test_attr": True, "other": "a"})
    await hass.async_block_till_done()

    # After 6s, change an unrelated attribute (tracked attr stays True)
    freezer.tick(timedelta(seconds=6))
    hass.states.async_set("test.entity_1", STATE_ON, {"test_attr": True, "other": "b"})
    await hass.async_block_till_done()

    # After 5 more seconds (11 total from initial set), the duration
    # should be met — the unrelated attribute change must NOT have
    # reset the timer.
    freezer.tick(timedelta(seconds=5))
    assert test.async_check() is True


async def _record_attr_steps(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    start: datetime,
    entity_id: str,
    steps: list[_AttrInitStep],
) -> int:
    """Record a series of state writes into the recorder at controlled times.

    Returns the number of seconds elapsed from `start` to the final write.
    """
    elapsed = 0
    for step in steps:
        elapsed += step.delay_before
        freezer.move_to(start + timedelta(seconds=elapsed))
        hass.states.async_set(entity_id, step.state, step.attrs)
        await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    return elapsed


@pytest.mark.parametrize(
    ("steps", "wait_before_setup", "initially_met"),
    [
        # Valid the entire time → met (10s >= 5s).
        ([_AttrInitStep(STATE_ON, {"test_attr": True})], 10, True),
        # Valid for less than the `for:` window → not met (3s < 5s).
        ([_AttrInitStep(STATE_ON, {"test_attr": True})], 3, False),
        # The tracked attribute stayed valid across an unrelated main-state
        # change. The OFF write bumps last_updated, but history shows the
        # attribute never left the valid range → met. This is exactly the case
        # the conservative last_updated anchor reports wrong (it returns False;
        # see test_state_condition_attr_duration_initial_state).
        (
            [
                _AttrInitStep(STATE_ON, {"test_attr": True}),
                _AttrInitStep(STATE_OFF, {"test_attr": True}, delay_before=8),
            ],
            2,
            True,
        ),
        # Invalid, then valid 6s before setup → met (6s >= 5s).
        (
            [
                _AttrInitStep(STATE_ON, {"test_attr": False}),
                _AttrInitStep(STATE_ON, {"test_attr": True}, delay_before=4),
            ],
            6,
            True,
        ),
        # Invalid, then valid only 4s before setup → not met (4s < 5s).
        (
            [
                _AttrInitStep(STATE_ON, {"test_attr": False}),
                _AttrInitStep(STATE_ON, {"test_attr": True}, delay_before=6),
            ],
            4,
            False,
        ),
    ],
    ids=[
        "valid_long_enough",
        "valid_too_short",
        "valid_across_state_change",
        "invalid_then_valid_met",
        "invalid_then_valid_not_met",
    ],
)
async def test_state_condition_attr_duration_initial_state_from_history(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    steps: list[_AttrInitStep],
    wait_before_setup: int,
    initially_met: bool,
) -> None:
    """Test attribute-based `for:` priming from recorder history.

    With the recorder available, the condition walks recent history to find
    when the tracked value actually entered its current continuous valid run,
    rather than conservatively anchoring to the current state's last_updated.
    The `valid_across_state_change` case is the key improvement: an unrelated
    main-state change no longer resets the duration.
    """
    entity_id = "test.entity_1"
    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        elapsed = await _record_attr_steps(hass, freezer, start, entity_id, steps)

        freezer.move_to(start + timedelta(seconds=elapsed + wait_before_setup))
        test = await _setup_attr_state_condition(
            hass,
            entity_ids=entity_id,
            states={True},
            condition_options={CONF_FOR: {"seconds": 5}},
        )
        assert test.async_check() is initially_met


async def test_state_condition_attr_duration_history_includes_attr_only_changes(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Attribute-only invalidations inside the window must reset the timer.

    The tracked value dips invalid and recovers through attribute-only changes
    (the main state stays ON throughout). Those rows are only returned when the
    history query passes significant_changes_only=False; were they dropped, the
    window would look continuously valid and the condition would wrongly report
    the `for:` duration as met.
    """
    entity_id = "test.entity_1"
    start = dt_util.utcnow()
    steps = [
        _AttrInitStep(STATE_ON, {"test_attr": True}),
        _AttrInitStep(STATE_ON, {"test_attr": False}, delay_before=6),
        _AttrInitStep(STATE_ON, {"test_attr": True}, delay_before=2),
    ]
    with freeze_time(start) as freezer:
        elapsed = await _record_attr_steps(hass, freezer, start, entity_id, steps)

        freezer.move_to(start + timedelta(seconds=elapsed + 2))
        test = await _setup_attr_state_condition(
            hass,
            entity_ids=entity_id,
            states={True},
            condition_options={CONF_FOR: {"seconds": 5}},
        )
        # Valid only for the last 2s (since the recovery at t=8); the dip to
        # invalid at t=6 falls inside the 5s window → not met.
        assert test.async_check() is False


@pytest.mark.parametrize(
    ("behavior", "expected"),
    [(BEHAVIOR_ANY, True), (BEHAVIOR_ALL, False)],
)
async def test_state_condition_attr_duration_from_history_multiple_entities(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    behavior: str,
    expected: bool,
) -> None:
    """History priming covers every targeted entity in a single query.

    entity_1 has been valid long enough; entity_2 only recently became valid,
    so `any` passes while `all` does not.
    """
    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        hass.states.async_set("test.entity_1", STATE_ON, {"test_attr": True})
        hass.states.async_set("test.entity_2", STATE_ON, {"test_attr": False})
        await hass.async_block_till_done()

        freezer.move_to(start + timedelta(seconds=7))
        hass.states.async_set("test.entity_2", STATE_ON, {"test_attr": True})
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

        freezer.move_to(start + timedelta(seconds=10))
        test = await _setup_attr_state_condition(
            hass,
            entity_ids=["test.entity_1", "test.entity_2"],
            states={True},
            condition_options={ATTR_BEHAVIOR: behavior, CONF_FOR: {"seconds": 5}},
        )
        # entity_1 valid for 10s (met); entity_2 valid for only 3s (not met).
        assert test.async_check() is expected


@pytest.mark.parametrize(
    "history_error",
    [SQLAlchemyError("boom"), TimeoutError()],
    ids=["db_error", "timeout"],
)
async def test_state_condition_attr_duration_history_error_falls_back(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    history_error: Exception,
) -> None:
    """A failing/slow history query must not break setup; it falls back.

    The tracked attribute stayed valid across an unrelated main-state change,
    so a successful history read would report the duration as met. When the
    query errors or times out, the condition keeps the conservative
    last_updated anchor (set when the tracker was wired up) instead, which here
    reports not met — and crucially, setup does not raise.
    """
    entity_id = "test.entity_1"
    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
        await hass.async_block_till_done()
        freezer.move_to(start + timedelta(seconds=8))
        hass.states.async_set(entity_id, STATE_OFF, {"test_attr": True})
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

        freezer.move_to(start + timedelta(seconds=10))
        with patch(
            "homeassistant.components.recorder.history.get_significant_states",
            side_effect=history_error,
        ):
            test = await _setup_attr_state_condition(
                hass,
                entity_ids=entity_id,
                states={True},
                condition_options={CONF_FOR: {"seconds": 5}},
            )

        # Fell back to the conservative anchor (last_updated bumped at t=8),
        # so the 5s `for:` is not satisfied 2s later.
        assert test.async_check() is False


async def test_state_condition_attr_duration_history_lookback_capped(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """The history lookback is capped, regardless of a longer `for:` duration."""
    entity_id = "test.entity_1"
    start = dt_util.utcnow()
    with freeze_time(start):
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

        captured: dict[str, datetime] = {}

        def _capture(hass_: HomeAssistant, start_time: datetime, **kwargs: Any) -> dict:
            captured["start_time"] = start_time
            return {}

        with patch(
            "homeassistant.components.recorder.history.get_significant_states",
            side_effect=_capture,
        ):
            await _setup_attr_state_condition(
                hass,
                entity_ids=entity_id,
                states={True},
                condition_options={CONF_FOR: {"hours": 8}},
            )

        # The 8h `for:` is clamped to the 6h cap.
        assert dt_util.utcnow() - captured["start_time"] == MAX_HISTORY_PRIMING_LOOKBACK


async def test_state_condition_attr_duration_history_long_for_uses_live_anchor(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """A `for:` longer than the lookback cap still uses the live anchor.

    The entity has been valid for 10h (longer than the 6h history cap). History
    alone can only prove the last 6h, but the live state's last_updated (10h
    ago, never changed) proves the full run, so the 8h `for:` is met. This
    requires combining history with the live anchor rather than overriding it.
    """
    entity_id = "test.entity_1"
    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

        freezer.move_to(start + timedelta(hours=10))
        test = await _setup_attr_state_condition(
            hass,
            entity_ids=entity_id,
            states={True},
            condition_options={CONF_FOR: {"hours": 8}},
        )
        assert test.async_check() is True


async def test_state_condition_attr_duration_history_loaded_for_added_entity(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """History is loaded for an entity added to the target after setup.

    The entity is only tracked once it gains the targeted label. Resolving its
    anchor runs in a background task, and the entity is not counted until that
    completes (no interim conservative anchor). Once loaded, its anchor comes
    from history just like the initial set: the attribute stayed valid across an
    unrelated main-state change, so the duration is met even though the live
    last_updated anchor alone (bumped by the OFF write) would report not met.
    """
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Test Late History")
    entity_reg = er.async_get(hass)
    entry = entity_reg.async_get_or_create(
        domain="test", platform="test", unique_id="late_history"
    )
    entity_id = entry.entity_id

    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        # Valid since t=0; unrelated main-state change at t=8 keeps the attr valid.
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
        await hass.async_block_till_done()
        freezer.move_to(start + timedelta(seconds=8))
        hass.states.async_set(entity_id, STATE_OFF, {"test_attr": True})
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

        # The entity has no label yet, so it is not tracked at setup.
        freezer.move_to(start + timedelta(seconds=10))
        test = await _setup_attr_state_condition_with_target(
            hass,
            target={TargetKey.LABEL_ID: label.label_id},
            states={True},
            condition_options={CONF_FOR: {"seconds": 5}},
        )
        assert test.async_check() is False

        # Adding the label tracks the entity, but its anchor is resolved in a
        # background task. Until that completes the entity has no _valid_since
        # entry and is not counted yet — even though it will be met once loaded.
        # Hold the recorder flush open so the load deterministically cannot
        # finish before the intermediate check.
        instance = get_instance(hass)
        gate: asyncio.Future[None] = hass.loop.create_future()
        with patch.object(instance, "async_get_commit_future", return_value=gate):
            entity_reg.async_update_entity(entity_id, labels={label.label_id})
            assert test.async_check() is False

            # Release the flush; the query runs and the anchor is stored.
            gate.set_result(None)
            await hass.async_block_till_done(wait_background_tasks=True)

        # History loaded: continuously valid for 10s → 5s `for:` is met.
        assert test.async_check() is True


async def test_state_condition_attr_duration_not_counted_while_history_loads(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """The known gap: a new entity is not counted while its history loads.

    Resolving a newly tracked entity's `for:` anchor is asynchronous. Until the
    recorder read completes the entity has no `_valid_since` entry, so the
    condition does not count it — even though it will be met once loaded. This
    holds the recorder read open to observe that window deterministically.
    """
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Loading Gap")
    entity_reg = er.async_get(hass)
    entry = entity_reg.async_get_or_create(
        domain="test", platform="test", unique_id="loading_gap"
    )
    entity_id = entry.entity_id

    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

        # Valid for 10s by the time it is added, so once loaded the 5s `for:`
        # is met.
        freezer.move_to(start + timedelta(seconds=10))
        test = await _setup_attr_state_condition_with_target(
            hass,
            target={TargetKey.LABEL_ID: label.label_id},
            states={True},
            condition_options={CONF_FOR: {"seconds": 5}},
        )
        assert test.async_check() is False

        # Hold the recorder flush open so the background history load can't
        # finish, then add the entity to the target.
        instance = get_instance(hass)
        gate: asyncio.Future[None] = hass.loop.create_future()
        with patch.object(instance, "async_get_commit_future", return_value=gate):
            entity_reg.async_update_entity(entity_id, labels={label.label_id})
            # Let the prime task start and block on the held flush.
            await asyncio.sleep(0)
            # Load in flight → no anchor yet → entity not counted.
            assert test.async_check() is False

            # Release the flush; the query runs and the anchor is stored.
            gate.set_result(None)
            await hass.async_block_till_done(wait_background_tasks=True)

        # Loaded now → met.
        assert test.async_check() is True


async def test_state_condition_attr_duration_benign_change_during_load_keeps_history(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """A valid live change during the load does not discard history.

    If the entity stays valid while its history loads, the run is unbroken and
    history's earlier run-start is still accurate, so it is applied. An unrelated
    attribute write must not reset the anchor to "now".
    """
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Benign During Load")
    entity_reg = er.async_get(hass)
    entry = entity_reg.async_get_or_create(
        domain="test", platform="test", unique_id="benign_during_load"
    )
    entity_id = entry.entity_id

    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        # Valid since t=0; history anchors here, well past the 5s `for:`.
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

        freezer.move_to(start + timedelta(seconds=10))
        test = await _setup_attr_state_condition_with_target(
            hass,
            target={TargetKey.LABEL_ID: label.label_id},
            states={True},
            condition_options={CONF_FOR: {"seconds": 5}},
        )

        instance = get_instance(hass)
        gate: asyncio.Future[None] = hass.loop.create_future()
        with patch.object(instance, "async_get_commit_future", return_value=gate):
            entity_reg.async_update_entity(entity_id, labels={label.label_id})
            await asyncio.sleep(0)  # prime task blocks on the held flush

            # Unrelated attribute write while loading: still valid (run unbroken).
            hass.states.async_set(
                entity_id, STATE_ON, {"test_attr": True, "other": "x"}
            )
            await asyncio.sleep(0)

            # Advance so the change-time anchor alone would satisfy the 5s `for:`.
            # The entity must still not be counted while its history is loading —
            # the live listener leaves primed entities alone, so there is no
            # interim anchor for the change to set.
            freezer.move_to(start + timedelta(seconds=18))
            assert test.async_check() is False

            gate.set_result(None)
            await hass.async_block_till_done(wait_background_tasks=True)

        # History was applied despite the benign change → valid since t=0 → met.
        assert test.async_check() is True


async def test_state_condition_attr_duration_invalidation_during_load_discards_history(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """An invalidation during the load discards the (now stale) history.

    The commit flush only guarantees history up to the flush point; a dip that
    commits after it is invisible to the query, so history would still show the
    old continuous run. The live listener saw the break, so on revalidation the
    anchor comes from live tracking (the post-dip time), not history.
    """
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Dip During Load")
    entity_reg = er.async_get(hass)
    entry = entity_reg.async_get_or_create(
        domain="test", platform="test", unique_id="dip_during_load"
    )
    entity_id = entry.entity_id

    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        # Valid since t=0; history alone would (stalely) anchor here and report
        # the 5s `for:` as met.
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

        freezer.move_to(start + timedelta(seconds=10))
        test = await _setup_attr_state_condition_with_target(
            hass,
            target={TargetKey.LABEL_ID: label.label_id},
            states={True},
            condition_options={CONF_FOR: {"seconds": 5}},
        )

        instance = get_instance(hass)
        gate: asyncio.Future[None] = hass.loop.create_future()
        with patch.object(instance, "async_get_commit_future", return_value=gate):
            entity_reg.async_update_entity(entity_id, labels={label.label_id})
            await asyncio.sleep(0)  # prime task blocks on the held flush

            # Dip invalid then valid again while loading: the run broke.
            hass.states.async_set(entity_id, STATE_ON, {"test_attr": False})
            await asyncio.sleep(0)
            hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
            await asyncio.sleep(0)

            gate.set_result(None)
            await hass.async_block_till_done(wait_background_tasks=True)

        # Stale history was discarded; the anchor is the post-dip time (now), so
        # the 5s `for:` is not yet met.
        assert test.async_check() is False


def _read_attr_history(
    hass: HomeAssistant, start_time: datetime, entity_id: str
) -> dict[str, list[State | dict[str, Any]]]:
    """Read history the way condition priming does."""
    return history.get_significant_states(
        hass,
        start_time,
        entity_ids=[entity_id],
        include_start_time_state=True,
        significant_changes_only=False,
        minimal_response=False,
    )


async def test_state_condition_attr_duration_overlapping_loads_latest_wins(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """When loads for an entity overlap, only the most recent one applies.

    The entity leaves the target and comes back while its history loads. Its run
    breaks while it is not tracked, which the first load's history predates, so
    only the second load's result is accurate.
    """
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Overlapping Loads")
    entity_reg = er.async_get(hass)
    entry = entity_reg.async_get_or_create(
        domain="test", platform="test", unique_id="overlapping_loads"
    )
    entity_id = entry.entity_id
    instance = get_instance(hass)

    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        # Valid since t=0.
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)
        stale_history = await instance.async_add_executor_job(
            _read_attr_history, hass, start - timedelta(minutes=1), entity_id
        )

        freezer.move_to(start + timedelta(seconds=10))
        test = await _setup_attr_state_condition_with_target(
            hass,
            target={TargetKey.LABEL_ID: label.label_id},
            states={True},
            condition_options={CONF_FOR: {"seconds": 5}},
        )

        real_query = history.get_significant_states
        stale_reads = 1

        def _read(*args: Any, **kwargs: Any) -> Any:
            # The first load's read predates the dip.
            nonlocal stale_reads
            if not stale_reads:
                return real_query(*args, **kwargs)
            stale_reads -= 1
            return stale_history

        gate: asyncio.Future[None] = hass.loop.create_future()
        with (
            patch.object(instance, "async_get_commit_future", return_value=gate),
            patch(
                "homeassistant.components.recorder.history.get_significant_states",
                side_effect=_read,
            ),
        ):
            # The first load blocks on the held flush.
            entity_reg.async_update_entity(entity_id, labels={label.label_id})
            await hass.async_block_till_done()

            # Untracked, the entity is invalid at t=11 and valid again at t=12.
            entity_reg.async_update_entity(entity_id, labels=set())
            await hass.async_block_till_done()
            freezer.move_to(start + timedelta(seconds=11))
            hass.states.async_set(entity_id, STATE_ON, {"test_attr": False})
            freezer.move_to(start + timedelta(seconds=12))
            hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
            await hass.async_block_till_done()
            await async_wait_recording_done(hass)

            # Tracked again: a second load starts while the first is in flight.
            entity_reg.async_update_entity(entity_id, labels={label.label_id})
            await hass.async_block_till_done()

            gate.set_result(None)
            await hass.async_block_till_done(wait_background_tasks=True)

        # Valid only since t=12, not since t=0 as the first load's history says.
        freezer.move_to(start + timedelta(seconds=15))
        assert test.async_check() is False


async def test_state_condition_attr_duration_history_flushes_before_query(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Pending recorder writes are flushed before the history query.

    `get_significant_states` only sees committed rows. A state change that
    already happened but is still queued in the recorder would be missed by
    both the query and the live listener (which only sees changes after it
    subscribes), so the queue must be flushed before querying.
    """
    entity_id = "test.entity_1"
    hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    call_order: list[str] = []
    instance = get_instance(hass)
    real_commit_future = instance.async_get_commit_future
    real_query = history.get_significant_states

    def _spy_commit_future() -> Any:
        call_order.append("flush")
        return real_commit_future()

    def _spy_query(*args: Any, **kwargs: Any) -> Any:
        call_order.append("query")
        return real_query(*args, **kwargs)

    with (
        patch.object(instance, "async_get_commit_future", _spy_commit_future),
        patch(
            "homeassistant.components.recorder.history.get_significant_states",
            _spy_query,
        ),
    ):
        await _setup_attr_state_condition(
            hass,
            entity_ids=entity_id,
            states={True},
            condition_options={CONF_FOR: {"seconds": 5}},
        )

    assert call_order == ["flush", "query"]


@pytest.mark.parametrize(
    ("previous_history", "queued_steps", "expected"),
    [
        # Valid since t=0; the main-state change at t=8 keeps the attribute valid.
        pytest.param(
            False,
            [(0, STATE_ON, True), (8, STATE_OFF, True)],
            True,
            id="no_previous_history",
        ),
        # Valid in the previous run; the live anchor alone (t=8) would not be met.
        pytest.param(True, [(8, STATE_ON, True)], True, id="previous_history"),
        # The run broke at t=6; only the queued changes show that.
        pytest.param(
            True,
            [(4, STATE_ON, True), (6, STATE_ON, False), (7, STATE_ON, True)],
            False,
            id="queued_dip",
        ),
        # A removal also breaks the run.
        pytest.param(
            True,
            [(4, STATE_ON, True), (6, None, None), (7, STATE_ON, True)],
            False,
            id="queued_removal",
        ),
    ],
)
async def test_state_condition_attr_duration_primes_before_recorder_started(
    async_setup_recorder_instance: RecorderInstanceGenerator,
    hass: HomeAssistant,
    previous_history: bool,
    queued_steps: list[tuple[int, str | None, bool | None]],
    expected: bool,
) -> None:
    """Priming at startup does not wait for the recorder to process its queue.

    The recorder only processes its queue once Home Assistant has started, so
    waiting for a flush during setup would block condition setup — and with it
    startup — until the priming timeout. Instead the committed history is read
    without a flush, and the state changes still queued in the recorder are taken
    from its index of them, so the history is complete without waiting.
    """
    instance = await _async_setup_recorder_not_started(
        hass, async_setup_recorder_instance
    )

    entity_id = "test.entity_1"
    start = dt_util.utcnow()
    committed = (
        _previous_run_history(entity_id, start - timedelta(seconds=100))
        if previous_history
        else {}
    )
    with freeze_time(start) as freezer:
        for seconds, state, attr in queued_steps:
            freezer.move_to(start + timedelta(seconds=seconds))
            if state is None:
                hass.states.async_remove(entity_id)
            else:
                hass.states.async_set(entity_id, state, {"test_attr": attr})
        await hass.async_block_till_done()

        freezer.move_to(start + timedelta(seconds=10))
        with (
            patch.object(
                instance,
                "async_get_commit_future",
                side_effect=AssertionError("flushed before the recorder was ready"),
            ),
            patch(
                "homeassistant.components.recorder.history.get_significant_states",
                return_value=committed,
            ),
        ):
            test = await _setup_attr_state_condition(
                hass,
                entity_ids=entity_id,
                states={True},
                condition_options={CONF_FOR: {"seconds": 5}},
            )

        assert test.async_check() is expected

        with patch(
            "homeassistant.components.recorder.history.get_significant_states",
            return_value={},
        ) as get_significant_states:
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
            await async_wait_recording_done(hass)
            await hass.async_block_till_done(wait_background_tasks=True)
        assert instance.async_recorder_ready.is_set()
        # The history was complete, so it is not primed again.
        get_significant_states.assert_not_called()
        assert test.async_check() is expected


async def _async_setup_recorder_not_started(
    hass: HomeAssistant, async_setup_recorder_instance: RecorderInstanceGenerator
) -> Recorder:
    """Set up the recorder as during startup: it does not process its queue."""
    hass.set_state(CoreState.not_running)
    recorder_helper.async_initialize_recorder(hass)
    hass.async_create_task(async_setup_recorder_instance(hass))
    await async_wait_recorder(hass)
    instance = get_instance(hass)
    await instance.async_db_ready
    assert not instance.async_recorder_ready.is_set()
    return instance


def _previous_run_history(entity_id: str, when: datetime) -> dict[str, list[State]]:
    """Return history committed in a previous run: in the database, not queued."""
    return {
        entity_id: [
            State(
                entity_id,
                STATE_ON,
                {"test_attr": True},
                last_changed=when,
                last_reported=when,
                last_updated=when,
            )
        ]
    }


async def test_state_condition_attr_duration_recorder_ready_during_read(
    async_setup_recorder_instance: RecorderInstanceGenerator,
    hass: HomeAssistant,
) -> None:
    """The queued changes are taken from the index even if it is dropped mid-read.

    The recorder drops its index of queued changes once it is ready. Priming
    snapshots the index before reading, so a read the recorder becomes ready
    during still sees the changes that were queued, here a dip.
    """
    instance = await _async_setup_recorder_not_started(
        hass, async_setup_recorder_instance
    )
    entity_id = "test.entity_1"
    start = dt_util.utcnow()
    committed = _previous_run_history(entity_id, start - timedelta(seconds=100))
    read_started = threading.Event()
    release_read = threading.Event()

    def _read(*args: Any, **kwargs: Any) -> dict[str, list[State]]:
        read_started.set()
        release_read.wait(10)
        return committed

    with freeze_time(start) as freezer:
        # The run broke at t=6.
        for seconds, attr in ((4, True), (6, False), (7, True)):
            freezer.move_to(start + timedelta(seconds=seconds))
            hass.states.async_set(entity_id, STATE_ON, {"test_attr": attr})
        await hass.async_block_till_done()

        freezer.move_to(start + timedelta(seconds=10))
        with patch(
            "homeassistant.components.recorder.history.get_significant_states",
            side_effect=_read,
        ):
            setup = hass.async_create_task(
                _setup_attr_state_condition(
                    hass,
                    entity_ids=entity_id,
                    states={True},
                    condition_options={CONF_FOR: {"seconds": 5}},
                )
            )
            assert await hass.async_add_executor_job(read_started.wait, 10)
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
            await instance.async_recorder_ready.wait()
            assert instance.async_get_queued_states([entity_id]) is None
            release_read.set()
            test = await setup

        # Valid only since t=7, so the 5s `for:` is not met.
        assert test.async_check() is False


async def test_state_condition_attr_duration_read_overlaps_queued_states(
    async_setup_recorder_instance: RecorderInstanceGenerator,
    hass: HomeAssistant,
) -> None:
    """Rows the read returns that overlap the queued states are left out.

    If the recorder commits queued changes before the read, the read returns
    them too, after the state at the start of the window, which is stamped at
    the window start. The queued states hold the run since before then, so the
    read's rows must not cut it short.
    """
    instance = await _async_setup_recorder_not_started(
        hass, async_setup_recorder_instance
    )
    entity_id = "test.entity_1"
    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        # Valid since t=0h; an unrelated attribute change at t=8h keeps it valid.
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True})
        freezer.move_to(start + timedelta(hours=8))
        hass.states.async_set(entity_id, STATE_ON, {"test_attr": True, "other": 1})
        await hass.async_block_till_done()

        # The lookback is capped at 6h, so the window starts at t=3h.
        window_start = start + timedelta(hours=3)
        changed = start + timedelta(hours=8)
        committed = {
            entity_id: [
                State(
                    entity_id,
                    STATE_ON,
                    {"test_attr": True},
                    last_changed=window_start,
                    last_reported=window_start,
                    last_updated=window_start,
                ),
                State(
                    entity_id,
                    STATE_ON,
                    {"test_attr": True, "other": 1},
                    last_changed=changed,
                    last_reported=changed,
                    last_updated=changed,
                ),
            ]
        }

        freezer.move_to(start + timedelta(hours=9))
        assert instance.async_get_queued_states([entity_id]) is not None
        with patch(
            "homeassistant.components.recorder.history.get_significant_states",
            return_value=committed,
        ):
            test = await _setup_attr_state_condition(
                hass,
                entity_ids=entity_id,
                states={True},
                condition_options={CONF_FOR: {"hours": 8}},
            )

        # Valid since t=0h, so the 8h `for:` is met.
        assert test.async_check() is True


async def test_async_setup_creates_history_priming_manager(
    hass: HomeAssistant,
) -> None:
    """The priming manager is created during condition setup, not on demand."""
    # condition.async_setup runs as part of the test hass fixture.
    assert isinstance(hass.data[DATA_HISTORY_PRIMING_MANAGER], HistoryPrimingManager)


async def test_history_priming_manager_serializes_queries(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Queries run one at a time even when many conditions prime together."""
    manager = HistoryPrimingManager(hass)
    instance = get_instance(hass)

    running = 0
    max_running = 0
    release = asyncio.Event()
    started = asyncio.Event()

    async def _job(_recorder: Recorder) -> str:
        nonlocal running, max_running
        running += 1
        max_running = max(max_running, running)
        started.set()
        await release.wait()
        running -= 1
        return "ok"

    # No pending commit, so flushing is instant and only query serialization
    # is exercised.
    with patch.object(instance, "async_get_commit_future", return_value=None):
        tasks = [
            asyncio.create_task(manager.async_prime(_job, flush=True)) for _ in range(5)
        ]
        # The first job holds the query lock; the rest must queue behind it.
        await started.wait()
        await asyncio.sleep(0)
        assert running == 1
        release.set()
        results = await asyncio.gather(*tasks)

    assert results == ["ok"] * 5
    assert max_running == 1


async def _advance_until(predicate: Callable[[], bool]) -> None:
    """Pump the event loop until predicate holds, failing if it never does.

    Avoids coupling tests to an exact number of internal await hops while still
    failing cleanly rather than hanging on a regression.
    """
    for _ in range(1000):
        if predicate():
            return
        await asyncio.sleep(0)
    pytest.fail("condition was not reached")


async def test_history_priming_manager_does_not_ride_in_flight_flush(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """A priming never rides a flush that began before it arrived (the lobby).

    The flush commits changes still queued in the recorder so the history read
    sees them. A condition that started tracking after an in-flight flush began
    could miss its own just-queued change if it rode that flush, so it waits the
    flush out and a fresh one is performed for it. Without the lobby step this
    test fails: the late arrivals would ride the first flush (it would stay at
    one flush total) instead of sharing a second, fresh one.
    """
    manager = HistoryPrimingManager(hass)
    instance = get_instance(hass)

    flush_futures: list[asyncio.Future[None]] = []

    def _spy_commit_future() -> asyncio.Future[None]:
        fut = hass.loop.create_future()
        flush_futures.append(fut)
        return fut

    async def _job(_recorder: Recorder) -> str:
        return "done"

    with patch.object(instance, "async_get_commit_future", _spy_commit_future):
        # C0 claims the flush and is mid-flush (its commit future is pending).
        c0 = asyncio.create_task(manager.async_prime(_job, flush=True))
        await _advance_until(lambda: len(flush_futures) == 1)

        # Two conditions arrive while C0's flush runs; they must not ride it.
        c1 = asyncio.create_task(manager.async_prime(_job, flush=True))
        c2 = asyncio.create_task(manager.async_prime(_job, flush=True))

        # C0's flush completes; C1 then performs a fresh flush and C2 rides it.
        flush_futures[0].set_result(None)
        assert await c0 == "done"
        await _advance_until(lambda: len(flush_futures) == 2)

        flush_futures[1].set_result(None)
        assert await asyncio.gather(c1, c2) == ["done", "done"]
        # One fresh flush shared by C1 and C2, not one each (and not C0's stale
        # one): C1 flushed, C2 rode it.
        assert len(flush_futures) == 2


async def test_history_priming_manager_retries_after_cancelled_flush(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """A rider re-flushes when the flush it rode was cancelled before completing.

    If the condition performing a generation's shared flush is cancelled by its
    timeout while awaiting the commit, the riders must not read against the
    unflushed queue — they perform a fresh flush instead. Without that retry this
    test fails: the rider would proceed on the cancelled flush and never make a
    second one.
    """
    manager = HistoryPrimingManager(hass)
    instance = get_instance(hass)

    flush_futures: list[asyncio.Future[None]] = []

    def _spy_commit_future() -> asyncio.Future[None]:
        fut = hass.loop.create_future()
        flush_futures.append(fut)
        return fut

    async def _job(_recorder: Recorder) -> str:
        return "done"

    with patch.object(instance, "async_get_commit_future", _spy_commit_future):
        # C0 takes the lobby so c1 and c2 form one generation behind it.
        c0 = asyncio.create_task(manager.async_prime(_job, flush=True))
        await _advance_until(lambda: len(flush_futures) == 1)
        c1 = asyncio.create_task(manager.async_prime(_job, flush=True))
        c2 = asyncio.create_task(manager.async_prime(_job, flush=True))
        flush_futures[0].set_result(None)
        assert await c0 == "done"

        # c1 performs the generation's flush (the second one) and c2 rides it.
        await _advance_until(lambda: len(flush_futures) == 2)

        # c1 is cancelled mid-flush, as its timeout would do. c2 must then run
        # its own fresh flush rather than ride c1's cancelled one.
        c1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await c1
        await _advance_until(lambda: len(flush_futures) == 3)

        flush_futures[2].set_result(None)
        assert await c2 == "done"


async def test_history_priming_manager_cancelled_lobby_waiter(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """A priming cancelled while waiting in the lobby doesn't wedge later ones.

    A condition whose timeout fires while it waits for an in-flight flush is
    cancelled. That must leave the manager able to flush for the next priming.
    """
    manager = HistoryPrimingManager(hass)
    instance = get_instance(hass)

    flush_futures: list[asyncio.Future[None]] = []

    def _spy_commit_future() -> asyncio.Future[None]:
        fut = hass.loop.create_future()
        flush_futures.append(fut)
        return fut

    async def _job(_recorder: Recorder) -> str:
        return "done"

    with patch.object(instance, "async_get_commit_future", _spy_commit_future):
        c0 = asyncio.create_task(manager.async_prime(_job, flush=True))
        await _advance_until(lambda: len(flush_futures) == 1)
        # A second priming parks in the lobby (reached in one step, as its lock
        # acquire is uncontended), then its timeout cancels it.
        waiter = asyncio.create_task(manager.async_prime(_job, flush=True))
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

        # C0 finishes; a later priming still flushes and completes normally.
        flush_futures[0].set_result(None)
        assert await c0 == "done"
        later = asyncio.create_task(manager.async_prime(_job, flush=True))
        await _advance_until(lambda: len(flush_futures) == 2)
        flush_futures[1].set_result(None)
        assert await later == "done"


async def test_state_condition_multi_state_duration_uses_history(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """A multi-state condition reads history to anchor across in-set toggles.

    A transition within the valid set (here ON->OFF) bumps `last_changed` even
    though the condition stays valid, so `last_changed` alone is too
    conservative; history finds the true start of the run.
    """
    entity_id = "test.entity_1"
    start = dt_util.utcnow()
    with freeze_time(start) as freezer:
        hass.states.async_set(entity_id, STATE_ON)
        await hass.async_block_till_done()
        # Toggle within the valid set: still valid, but last_changed jumps to t=8.
        freezer.move_to(start + timedelta(seconds=8))
        hass.states.async_set(entity_id, STATE_OFF)
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

        freezer.move_to(start + timedelta(seconds=10))
        test = await _setup_state_condition(
            hass,
            states={STATE_ON, STATE_OFF},
            target_config={TargetKey.ENTITY_ID: [entity_id]},
            condition_options={CONF_FOR: {"seconds": 5}},
        )

        # Valid (ON or OFF) for 10s. last_changed alone (t=8) would report not
        # met; history anchors to the start of the run, so the 5s `for:` is met.
        assert test.async_check() is True


async def test_state_condition_single_state_duration_skips_history(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A single-state condition uses last_changed directly and reads no history.

    `_needs_duration_tracking` is False for single-state, no-value_source
    conditions, so setup never sets up tracking or queries the recorder.
    """
    hass.states.async_set("test.entity_1", STATE_ON)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.recorder.history.get_significant_states",
        return_value={},
    ) as mock_history:
        test = await _setup_state_condition(
            hass,
            states=STATE_ON,
            target_config={TargetKey.ENTITY_ID: ["test.entity_1"]},
            condition_options={CONF_FOR: {"seconds": 5}},
        )

    mock_history.assert_not_called()

    # The anchor comes straight from state.last_changed, so the duration is met.
    freezer.tick(timedelta(seconds=6))
    assert test.async_check() is True


class _AttributeBackedStateCondition(EntityConditionBase):
    """Test condition that reads an attribute directly in `is_valid_state`.

    Used by `test_state_condition_state_valid_since_anchors_duration` to
    drive the default `_state_valid_since` path (`last_changed`-anchored)
    for an attribute-source condition.
    """

    _domain_specs = {"test": DomainSpec()}

    def is_valid_state(self, entity_state: State) -> bool:
        return entity_state.attributes.get("flag") is True


class _AttributeBackedStateConditionLastUpdated(_AttributeBackedStateCondition):
    """Test condition that overrides `_state_valid_since` to use `last_updated`."""

    def _state_valid_since(self, state: State) -> datetime:
        return state.last_updated


@pytest.mark.parametrize(
    ("condition_cls", "duration_met_after_attr_flip"),
    [
        # Default `_state_valid_since` returns `last_changed` for the
        # state-source domain. With `state.state` unchanged for 60s, the
        # duration is satisfied as soon as the attribute flips —
        # demonstrates the false-positive bug for attribute-reading
        # conditions.
        (_AttributeBackedStateCondition, True),
        # Override returning `last_updated` resets the anchor on every
        # state update (including attribute-only updates), so the `for:`
        # window correctly starts at the moment of the flip.
        (_AttributeBackedStateConditionLastUpdated, False),
    ],
)
async def test_state_condition_state_valid_since_anchors_duration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    condition_cls: type[EntityConditionBase],
    duration_met_after_attr_flip: bool,
) -> None:
    """Verify `_state_valid_since` is consulted to anchor the `for:` duration.

    Drives a condition that becomes valid via an attribute flip while
    `state.state` is unchanged, then checks whether the duration is
    satisfied immediately after the flip. The result depends entirely on
    which timestamp `_state_valid_since` returns: the default
    (`last_changed`, far in the past) satisfies the duration immediately,
    while an override returning `last_updated` anchors to the flip and
    requires the full window to elapse.
    """

    async def async_get_conditions(
        hass: HomeAssistant,
    ) -> dict[str, type[Condition]]:
        return {"_": condition_cls}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    # state.state is set well before the attribute flip — its
    # last_changed will be far in the past by the time the attribute
    # flips the condition true.
    hass.states.async_set("test.entity_1", STATE_ON, {"flag": False})
    await hass.async_block_till_done()

    config: dict[str, Any] = {
        CONF_CONDITION: "test",
        CONF_TARGET: {TargetKey.ENTITY_ID: "test.entity_1"},
        CONF_OPTIONS: {CONF_FOR: {"seconds": 5}},
    }
    config = await async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert test is not None

    freezer.tick(timedelta(seconds=60))

    hass.states.async_set("test.entity_1", STATE_ON, {"flag": True})
    await hass.async_block_till_done()

    # Just after the flip, well within the 5-second `for:` window.
    freezer.tick(timedelta(seconds=1))
    assert test.async_check() is duration_met_after_attr_flip


@pytest.mark.parametrize(("primary_entities_only"), [True, False])
async def test_state_condition_primary_entities_only(
    hass: HomeAssistant, primary_entities_only: bool
) -> None:
    """Test make_entity_state_condition primary_entities_only flag."""
    (
        area_id,
        primary_id,
        diagnostic_id,
    ) = await _create_primary_and_diagnostic_entities_in_area(hass, "test")

    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.AREA_ID: area_id},
        states=STATE_ON,
        condition_options={ATTR_BEHAVIOR: BEHAVIOR_ALL},
        primary_entities_only=primary_entities_only,
    )

    # Primary on, diagnostic off
    hass.states.async_set(primary_id, STATE_ON)
    hass.states.async_set(diagnostic_id, STATE_OFF)
    await hass.async_block_till_done()
    # If diagnostic is included (primary_entities_only=False),
    # behavior=all fails because the diagnostic entity is off.
    # If excluded, only the primary is checked and it's on.
    assert test.async_check() is primary_entities_only

    # Both on - true regardless of flag
    hass.states.async_set(diagnostic_id, STATE_ON)
    await hass.async_block_till_done()
    assert test.async_check() is True


@pytest.mark.parametrize(("primary_entities_only"), [True, False])
async def test_numerical_condition_primary_entities_only(
    hass: HomeAssistant,
    primary_entities_only: bool,
) -> None:
    """Test make_entity_numerical_condition primary_entities_only flag."""
    (
        area_id,
        primary_id,
        diagnostic_id,
    ) = await _create_primary_and_diagnostic_entities_in_area(hass, "test")

    test = await _setup_numerical_condition(
        hass,
        target_config={TargetKey.AREA_ID: area_id},
        condition_options={
            "threshold": {"type": "above", "value": {"number": 50}},
            ATTR_BEHAVIOR: BEHAVIOR_ALL,
        },
        primary_entities_only=primary_entities_only,
    )

    # Primary above threshold, diagnostic below
    hass.states.async_set(primary_id, "75")
    hass.states.async_set(diagnostic_id, "25")
    await hass.async_block_till_done()
    # If diagnostic is included (primary_entities_only=False),
    # behavior=all fails because the diagnostic value is below
    # the threshold. If excluded, only the primary is
    # checked and it's above.
    assert test.async_check() is primary_entities_only

    # Both above threshold — true regardless of flag
    hass.states.async_set(diagnostic_id, "75")
    await hass.async_block_till_done()
    assert test.async_check() is True


@pytest.mark.parametrize(("primary_entities_only"), [True, False])
async def test_state_condition_primary_entities_only_with_duration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    primary_entities_only: bool,
) -> None:
    """Test make_entity_state_condition primary_entities_only flag with duration."""
    (
        area_id,
        primary_id,
        diagnostic_id,
    ) = await _create_primary_and_diagnostic_entities_in_area(hass, "test")

    # Primary starts with matching attribute, diagnostic with non-matching attribute
    hass.states.async_set(primary_id, STATE_ON, {"test_attr": True})
    hass.states.async_set(diagnostic_id, STATE_ON, {"test_attr": False})
    await hass.async_block_till_done()

    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.AREA_ID: area_id},
        states={True},
        domain_specs={"test": DomainSpec(value_source="test_attr")},
        condition_options={
            ATTR_BEHAVIOR: BEHAVIOR_ALL,
            CONF_FOR: {"seconds": 5},
        },
        primary_entities_only=primary_entities_only,
    )

    # 3s later, diagnostic transitions to matching. The state-change listener
    freezer.tick(timedelta(seconds=3))
    hass.states.async_set(diagnostic_id, STATE_ON, {"test_attr": True})
    await hass.async_block_till_done()

    # 3s after diagnostic became matching (6s total since primary became matching):
    # - primary_entities_only=True: diagnostic is excluded from evaluation,
    #   only primary is checked. Primary has been matching for 6s >= 5s → True.
    # - primary_entities_only=False: diagnostic is included. Diagnostic has
    #   only been matching for 3s < 5s → behavior=all is False.
    freezer.tick(timedelta(seconds=3))
    assert test.async_check() is primary_entities_only

    # 3 more seconds later (6s after diagnostic became matching). Now diagnostic
    # has also been matching for >= 5s → True regardless of flag.
    freezer.tick(timedelta(seconds=3))
    assert test.async_check() is True


async def test_condition_target_exclude_only_invalid(hass: HomeAssistant) -> None:
    """Test a condition target consisting of only an exclude block is rejected."""

    class MockCondition(Condition):
        """Mock condition."""

        @classmethod
        async def async_validate_config(
            cls, hass: HomeAssistant, config: ConfigType
        ) -> ConfigType:
            """Validate config."""
            return config

        def _async_check(self, **kwargs) -> bool:
            """Check the condition."""
            return True

    async def async_get_conditions(hass: HomeAssistant) -> dict[str, type[Condition]]:
        return {"_": MockCondition}

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.condition", Mock(async_get_conditions=async_get_conditions)
    )

    with pytest.raises(
        probatio.Invalid, match="an exclude block requires a target to exclude from"
    ):
        await async_validate_condition_config(
            hass,
            {
                CONF_CONDITION: "test",
                CONF_TARGET: {CONF_EXCLUDE: {TargetKey.ENTITY_ID: "test.excluded"}},
            },
        )


_INCLUDED_ENTITY_ID = "test.included"
_EXCLUDED_ENTITY_ID = "test.excluded"


@pytest.mark.parametrize(
    "exclude",
    [
        pytest.param({TargetKey.ENTITY_ID: _EXCLUDED_ENTITY_ID}, id="exclude_entity"),
        pytest.param({TargetKey.LABEL_ID: "excluded"}, id="exclude_label"),
    ],
)
@pytest.mark.parametrize(
    ("behavior", "included_state", "excluded_state", "expected"),
    [
        pytest.param(BEHAVIOR_ALL, STATE_ON, STATE_OFF, True, id="all"),
        pytest.param(BEHAVIOR_ANY, STATE_OFF, STATE_ON, False, id="any"),
    ],
)
async def test_state_condition_target_exclude(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
    exclude: dict[str, str],
    behavior: str,
    included_state: str,
    excluded_state: str,
    expected: bool,
) -> None:
    """Test entities matched by the exclude block are ignored by the condition."""
    label = label_registry.async_create("Targeted")
    excluded_label = label_registry.async_create("Excluded")
    for object_id, labels in (
        ("included", {label.label_id}),
        ("excluded", {label.label_id, excluded_label.label_id}),
    ):
        entry = entity_registry.async_get_or_create(
            "test", "test", object_id, suggested_object_id=object_id
        )
        entity_registry.async_update_entity(entry.entity_id, labels=labels)

    test = await _setup_state_condition(
        hass,
        target_config={TargetKey.LABEL_ID: label.label_id, CONF_EXCLUDE: exclude},
        states=STATE_ON,
        condition_options={ATTR_BEHAVIOR: behavior},
    )

    hass.states.async_set(_INCLUDED_ENTITY_ID, included_state)
    hass.states.async_set(_EXCLUDED_ENTITY_ID, excluded_state)
    await hass.async_block_till_done()
    assert test.async_check() is expected


async def test_state_condition_target_exclude_registry_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test a registry change of the excluded entities is taken into account."""
    excluded_label = label_registry.async_create("Excluded")
    for object_id in ("included", "excluded"):
        entity_registry.async_get_or_create(
            "test", "test", object_id, suggested_object_id=object_id
        )

    test = await _setup_state_condition(
        hass,
        target_config={
            TargetKey.ENTITY_ID: [_INCLUDED_ENTITY_ID, _EXCLUDED_ENTITY_ID],
            CONF_EXCLUDE: {TargetKey.LABEL_ID: excluded_label.label_id},
        },
        states=STATE_ON,
        condition_options={ATTR_BEHAVIOR: BEHAVIOR_ALL},
    )

    hass.states.async_set(_INCLUDED_ENTITY_ID, STATE_ON)
    hass.states.async_set(_EXCLUDED_ENTITY_ID, STATE_OFF)
    await hass.async_block_till_done()
    assert test.async_check() is False

    entity_registry.async_update_entity(
        _EXCLUDED_ENTITY_ID, labels={excluded_label.label_id}
    )
    await hass.async_block_till_done()
    assert test.async_check() is True

    entity_registry.async_update_entity(_EXCLUDED_ENTITY_ID, labels=set())
    await hass.async_block_till_done()
    assert test.async_check() is False


async def test_async_from_config_calls_async_setup_on_checker(
    hass: HomeAssistant,
) -> None:
    """Test async_from_config calls async_setup on ConditionChecker."""

    class StubChecker(condition.ConditionChecker):
        """Stub checker to track async_setup calls."""

        def _async_check(self, **kwargs: Any) -> bool:
            return True

    stub = StubChecker(hass)

    async def fake_factory(
        hass: HomeAssistant, config: ConfigType
    ) -> condition.ConditionChecker:
        return stub

    with (
        patch.object(
            condition, "async_stub_checker_from_config", fake_factory, create=True
        ),
        patch.dict(condition._PLATFORM_ALIASES, {"stub_checker": None}),
    ):
        config = {"condition": "stub_checker"}
        config = cv.CONDITION_SCHEMA(config)
        result = await condition.async_from_config(hass, config)

    assert result is stub
    assert stub._set_up is True


async def test_async_setup_invokes_async_setup_hook(
    hass: HomeAssistant,
) -> None:
    """Test that async_setup awaits _async_setup and sets _set_up."""

    setup_hook = AsyncMock()

    class MockChecker(ConditionChecker):
        async def _async_setup(self) -> None:
            await setup_hook()

        def _async_check(self, **kwargs: Any) -> bool:
            return True

    checker = MockChecker(hass)

    assert checker._set_up is False
    setup_hook.assert_not_called()

    await checker.async_setup()

    setup_hook.assert_awaited_once()
    assert checker._set_up is True


async def test_async_check_raises_before_setup(
    hass: HomeAssistant,
) -> None:
    """Test that async_check raises HomeAssistantError before async_setup is called."""

    class MockChecker(ConditionChecker):
        def _async_check(self, **kwargs: Any) -> bool:
            return True

    checker = MockChecker(hass)

    with pytest.raises(HomeAssistantError, match="not set up"):
        checker.async_check()

    with pytest.raises(HomeAssistantError, match="not set up"):
        checker(hass)

    await checker.async_setup()

    assert checker.async_check() is True
    assert checker(hass) is True


async def test_async_unload_invokes_async_unload_hook(
    hass: HomeAssistant,
) -> None:
    """Test that async_unload calls _async_unload and sets _unloaded."""

    unload_hook = Mock()

    class MockChecker(ConditionChecker):
        def _async_unload(self) -> None:
            unload_hook()

        def _async_check(self, **kwargs: Any) -> bool:
            return True

    checker = MockChecker(hass)

    assert checker._unloaded is False
    unload_hook.assert_not_called()

    checker.async_unload()

    unload_hook.assert_called_once()
    assert checker._unloaded is True


async def test_state_condition_empty_state_value(hass: HomeAssistant) -> None:
    """Test that async_from_config does not raise an error for an empty state value."""
    hass.states.async_set("sensor.temperature", "100")

    config = {
        "condition": "state",
        "entity_id": "sensor.temperature",
        "state": [],
    }
    config = cv.CONDITION_SCHEMA(config)
    config = await condition.async_validate_condition_config(hass, config)
    test = await condition.async_from_config(hass, config)
    assert not test.async_check()


def _make_condition(
    hass: HomeAssistant, domain_specs: Mapping[str, DomainSpec]
) -> EntityConditionBase:
    """Create a minimal EntityConditionBase subclass with the given domain specs."""

    class _SimpleCondition(EntityConditionBase):
        """Minimal concrete condition for testing entity_filter."""

        _domain_specs = domain_specs

        def is_valid_state(self, entity_state: State) -> bool:
            """Accept any state."""
            return True

    config = ConditionConfig(
        target={TargetKey.ENTITY_ID: []}, options={ATTR_BEHAVIOR: BEHAVIOR_ANY}
    )
    return _SimpleCondition(hass, config)


async def test_condition_entity_filter_by_domain_only(hass: HomeAssistant) -> None:
    """Test entity_filter includes entities matching domain, excludes others."""
    cond = _make_condition(hass, {"sensor": DomainSpec(), "switch": DomainSpec()})

    entities = {
        "sensor.temp",
        "sensor.humidity",
        "switch.light",
        "light.bedroom",
        "cover.garage",
    }
    result = cond.entity_filter(entities)
    assert result == {"sensor.temp", "sensor.humidity", "switch.light"}


async def test_condition_entity_filter_by_device_class(hass: HomeAssistant) -> None:
    """Test entity_filter filters by device_class when specified."""
    cond = _make_condition(hass, {"sensor": DomainSpec(device_class="humidity")})

    hass.states.async_set(
        "sensor.humidity_1", "50", {EntityStateAttribute.DEVICE_CLASS: "humidity"}
    )
    hass.states.async_set(
        "sensor.temperature_1", "22", {EntityStateAttribute.DEVICE_CLASS: "temperature"}
    )
    hass.states.async_set("sensor.no_class", "10", {})

    entities = {"sensor.humidity_1", "sensor.temperature_1", "sensor.no_class"}
    result = cond.entity_filter(entities)
    assert result == {"sensor.humidity_1"}


async def test_condition_entity_filter_device_class_unknown_entity(
    hass: HomeAssistant,
) -> None:
    """Test entity_filter excludes entities not in state machine or registry."""
    cond = _make_condition(hass, {"sensor": DomainSpec(device_class="humidity")})

    entities = {"sensor.nonexistent"}
    result = cond.entity_filter(entities)
    assert result == set()


async def test_condition_entity_filter_multiple_domains_with_device_class(
    hass: HomeAssistant,
) -> None:
    """Test entity_filter with multiple domains, some with device_class filtering."""
    cond = _make_condition(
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
    result = cond.entity_filter(entities)
    # sensor.temperature excluded (wrong device_class), light.bedroom excluded
    # (no matching domain).
    assert result == {"sensor.humidity", "climate.hvac", "weather.home"}


async def test_condition_entity_filter_no_device_class_means_match_all_in_domain(
    hass: HomeAssistant,
) -> None:
    """Test that DomainSpec without device_class matches all entities in the domain."""
    cond = _make_condition(hass, {"cover": DomainSpec()})

    hass.states.async_set(
        "cover.door", "open", {EntityStateAttribute.DEVICE_CLASS: "door"}
    )
    hass.states.async_set(
        "cover.garage", "closed", {EntityStateAttribute.DEVICE_CLASS: "garage"}
    )
    hass.states.async_set("cover.plain", "open", {})

    entities = {"cover.door", "cover.garage", "cover.plain"}
    result = cond.entity_filter(entities)
    assert result == entities


_STATE_CONDITION = {"condition": "state", "entity_id": "light.kitchen", "state": "on"}
_TEMPLATE_CONDITION = {"condition": "template", "value_template": "{{ true }}"}


@pytest.mark.parametrize(
    ("config", "needs_polling"),
    [
        pytest.param(_STATE_CONDITION, False, id="state"),
        pytest.param({**_STATE_CONDITION, "for": {"seconds": 5}}, True, id="state_for"),
        pytest.param(
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "above": 20,
            },
            False,
            id="numeric_state",
        ),
        pytest.param(
            {
                "condition": "numeric_state",
                "entity_id": "sensor.temperature",
                "above": 20,
                "value_template": "{{ state.attributes.value }}",
            },
            True,
            id="numeric_state_template",
        ),
        pytest.param(_TEMPLATE_CONDITION, True, id="template"),
        pytest.param(
            {**_TEMPLATE_CONDITION, "enabled": False}, False, id="disabled_template"
        ),
        pytest.param(
            {**_STATE_CONDITION, "enabled": "{{ enable_condition }}"},
            True,
            id="enabled_template",
        ),
        pytest.param(
            {"condition": "and", "conditions": [_STATE_CONDITION, _STATE_CONDITION]},
            False,
            id="and",
        ),
        pytest.param(
            {"condition": "or", "conditions": [_STATE_CONDITION, _TEMPLATE_CONDITION]},
            True,
            id="or_with_template",
        ),
        pytest.param(
            {"condition": "light.is_on", "target": {"entity_id": "light.kitchen"}},
            False,
            id="entity_condition",
        ),
        pytest.param(
            {
                "condition": "light.is_on",
                "target": {"entity_id": "light.kitchen"},
                "options": {"for": {"seconds": 5}},
            },
            True,
            id="entity_condition_for",
        ),
    ],
)
async def test_needs_polling(
    hass: HomeAssistant, config: dict[str, Any], needs_polling: bool
) -> None:
    """Test which conditions can change without a reported state change."""
    config = await async_validate_condition_config(hass, cv.CONDITION_SCHEMA(config))
    test = await condition.async_from_config(hass, config)

    assert test.needs_polling is needs_polling


@pytest.mark.parametrize(
    ("config", "entity_id"),
    [
        pytest.param(
            {"condition": "state", "entity_id": "counter.value", "state": "10"},
            "counter.value",
            id="state",
        ),
        pytest.param(
            {
                "condition": "state",
                "entity_id": "counter.value",
                "state": "input_number.threshold",
            },
            "input_number.threshold",
            id="state_entity",
        ),
        pytest.param(
            {
                "condition": "numeric_state",
                "entity_id": "counter.value",
                "above": "input_number.threshold",
            },
            "input_number.threshold",
            id="numeric_state_above",
        ),
        pytest.param(
            {
                "condition": "numeric_state",
                "entity_id": "counter.value",
                "below": "input_number.threshold",
            },
            "input_number.threshold",
            id="numeric_state_below",
        ),
        pytest.param(
            {
                "condition": "not",
                "conditions": [
                    {"condition": "state", "entity_id": "counter.value", "state": "10"}
                ],
            },
            "counter.value",
            id="not",
        ),
        pytest.param(
            {
                "condition": "counter.is_value",
                "target": {"entity_id": "counter.value"},
                "options": {"threshold": {"type": "above", "value": {"number": 5}}},
            },
            "counter.value",
            id="entity_condition",
        ),
        pytest.param(
            {
                "condition": "counter.is_value",
                "target": {"entity_id": "counter.value"},
                "options": {
                    "threshold": {
                        "type": "above",
                        "value": {"entity": "input_number.threshold"},
                    }
                },
            },
            "input_number.threshold",
            id="threshold_entity",
        ),
        pytest.param(
            {
                "condition": "counter.is_value",
                "target": {"entity_id": "counter.value"},
                "options": {
                    "threshold": {
                        "type": "between",
                        "value_min": {"entity": "input_number.threshold"},
                        "value_max": {"number": 50},
                    }
                },
            },
            "input_number.threshold",
            id="threshold_entity_min",
        ),
        pytest.param(
            {
                "condition": "counter.is_value",
                "target": {"entity_id": "counter.value"},
                "options": {
                    "threshold": {
                        "type": "between",
                        "value_min": {"number": 0},
                        "value_max": {"entity": "input_number.threshold"},
                    }
                },
            },
            "input_number.threshold",
            id="threshold_entity_max",
        ),
    ],
)
async def test_track_changes(
    hass: HomeAssistant, config: dict[str, Any], entity_id: str
) -> None:
    """Test a state change of an entity the condition depends on is reported."""
    config = await async_validate_condition_config(hass, cv.CONDITION_SCHEMA(config))
    test = await condition.async_from_config(hass, config)
    action = Mock()
    unsub = await test.async_track_changes(action)

    hass.states.async_set("sensor.unrelated", "on")
    action.assert_not_called()

    hass.states.async_set(entity_id, "15")
    action.assert_called_once()

    unsub()
    hass.states.async_set(entity_id, "20")
    action.assert_called_once()


@pytest.mark.parametrize(
    ("target", "registry_listeners"),
    [
        pytest.param(
            {"entity_id": ["light.kitchen", "sensor.kitchen"]}, 0, id="entity"
        ),
        pytest.param({"area_id": "kitchen"}, 1, id="area"),
    ],
)
async def test_track_changes_target(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    target: dict[str, Any],
    registry_listeners: int,
) -> None:
    """Test only targeted entities the condition can evaluate are tracked."""
    area = area_registry.async_create("Kitchen")
    light = entity_registry.async_get_or_create(
        "light", "test", "kitchen", suggested_object_id="kitchen"
    )
    sensor = entity_registry.async_get_or_create(
        "sensor", "test", "kitchen", suggested_object_id="kitchen"
    )
    entity_registry.async_update_entity(light.entity_id, area_id=area.id)
    entity_registry.async_update_entity(sensor.entity_id, area_id=area.id)
    init_count = hass.bus.async_listeners()[er.EVENT_ENTITY_REGISTRY_UPDATED]
    config = await async_validate_condition_config(
        hass, cv.CONDITION_SCHEMA({"condition": "light.is_on", "target": target})
    )
    test = await condition.async_from_config(hass, config)
    action = Mock()
    unsub = await test.async_track_changes(action)

    assert (
        hass.bus.async_listeners()[er.EVENT_ENTITY_REGISTRY_UPDATED]
        == init_count + registry_listeners
    )

    hass.states.async_set(sensor.entity_id, "20")
    action.assert_not_called()

    hass.states.async_set(light.entity_id, "on")
    action.assert_called_once()

    unsub()
    assert hass.bus.async_listeners()[er.EVENT_ENTITY_REGISTRY_UPDATED] == init_count


async def test_track_changes_target_registry_update(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a change of the entities in the target is reported."""
    area = area_registry.async_create("Kitchen")
    kitchen = entity_registry.async_get_or_create(
        "light", "test", "kitchen", suggested_object_id="kitchen"
    )
    hallway = entity_registry.async_get_or_create(
        "light", "test", "hallway", suggested_object_id="hallway"
    )
    entity_registry.async_update_entity(kitchen.entity_id, area_id=area.id)
    config = await async_validate_condition_config(
        hass,
        cv.CONDITION_SCHEMA(
            {"condition": "light.is_on", "target": {"area_id": area.id}}
        ),
    )
    test = await condition.async_from_config(hass, config)
    action = Mock()
    unsub = await test.async_track_changes(action)
    action.assert_not_called()

    entity_registry.async_update_entity(hallway.entity_id, area_id=area.id)
    await hass.async_block_till_done()
    action.assert_called_once()

    unsub()


def _add_night_label(hass: HomeAssistant, entity_id: str) -> None:
    er.async_get(hass).async_update_entity(entity_id, labels={"night"})


def _remove_night_label(hass: HomeAssistant, entity_id: str) -> None:
    er.async_get(hass).async_update_entity(entity_id, labels=set())


def _move_entity_to_bedroom(hass: HomeAssistant, entity_id: str) -> None:
    # An entity of a device needs a name of its own to have an area of its own
    er.async_get(hass).async_update_entity(
        entity_id, area_id="bedroom", name="Bedroom light"
    )


def _move_device_to_bedroom(hass: HomeAssistant, entity_id: str) -> None:
    device_id = er.async_get(hass).entities[entity_id].device_id
    assert device_id is not None
    dr.async_get(hass).async_update_device(device_id, area_id="bedroom")


def _unlink_device(hass: HomeAssistant, entity_id: str) -> None:
    er.async_get(hass).async_update_entity(entity_id, device_id=None)


def _move_kitchen_upstairs(hass: HomeAssistant, entity_id: str) -> None:
    ar.async_get(hass).async_update("kitchen", floor_id="upstairs")


@pytest.mark.parametrize(
    ("exclude", "initial_labels", "registry_update"),
    [
        pytest.param(
            lambda device_id: {"label_id": "night"},
            set(),
            _add_night_label,
            id="label_added",
        ),
        pytest.param(
            lambda device_id: {"label_id": "night"},
            {"night"},
            _remove_night_label,
            id="label_removed",
        ),
        pytest.param(
            lambda device_id: {"area_id": "bedroom"},
            set(),
            _move_entity_to_bedroom,
            id="area_entity",
        ),
        pytest.param(
            lambda device_id: {"area_id": "bedroom"},
            set(),
            _move_device_to_bedroom,
            id="area_device",
        ),
        pytest.param(
            lambda device_id: {"device_id": device_id},
            set(),
            _unlink_device,
            id="device",
        ),
        pytest.param(
            lambda device_id: {"floor_id": "upstairs"},
            set(),
            _move_kitchen_upstairs,
            id="floor",
        ),
    ],
)
async def test_track_changes_target_exclude_registry_update(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    floor_registry: fr.FloorRegistry,
    label_registry: lr.LabelRegistry,
    exclude: Callable[[str], dict[str, Any]],
    initial_labels: set[str],
    registry_update: Callable[[HomeAssistant, str], None],
) -> None:
    """Test a registry change of an excluded entity id target is reported."""
    floor_registry.async_create("Upstairs")
    area_registry.async_create("Kitchen")
    area_registry.async_create("Bedroom")
    label_registry.async_create("Night")
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "kitchen")},
    )
    device_registry.async_update_device(device.id, area_id="kitchen")
    light = entity_registry.async_get_or_create(
        "light",
        "test",
        "kitchen",
        device_id=device.id,
        suggested_object_id="kitchen",
    )
    entity_registry.async_update_entity(light.entity_id, labels=initial_labels)
    hass.states.async_set(light.entity_id, "on")
    config = await async_validate_condition_config(
        hass,
        cv.CONDITION_SCHEMA(
            {
                "condition": "light.is_on",
                "target": {
                    "entity_id": light.entity_id,
                    "exclude": exclude(device.id),
                },
                "options": {"behavior": "all"},
            }
        ),
    )
    test = await condition.async_from_config(hass, config)
    action = Mock()
    unsub = await test.async_track_changes(action)
    action.assert_not_called()

    registry_update(hass, light.entity_id)
    await hass.async_block_till_done()
    action.assert_called_once()

    unsub()


async def test_track_changes_target_exclude_entity_id(
    hass: HomeAssistant,
) -> None:
    """Test excluded entity ids are not tracked and need no registry tracking."""
    init_count = hass.bus.async_listeners().get(er.EVENT_ENTITY_REGISTRY_UPDATED, 0)
    config = await async_validate_condition_config(
        hass,
        cv.CONDITION_SCHEMA(
            {
                "condition": "light.is_on",
                "target": {
                    "entity_id": ["light.kitchen", "light.hallway"],
                    "exclude": {"entity_id": "light.hallway"},
                },
            }
        ),
    )
    test = await condition.async_from_config(hass, config)
    action = Mock()
    unsub = await test.async_track_changes(action)

    assert (
        hass.bus.async_listeners().get(er.EVENT_ENTITY_REGISTRY_UPDATED, 0)
        == init_count
    )

    hass.states.async_set("light.hallway", "on")
    action.assert_not_called()

    hass.states.async_set("light.kitchen", "on")
    action.assert_called_once()

    unsub()


async def test_track_changes_isolates_context(hass: HomeAssistant) -> None:
    """Test the action does not run in the context of the state change caller."""
    config = await async_validate_condition_config(
        hass, cv.CONDITION_SCHEMA(_STATE_CONDITION)
    )
    test = await condition.async_from_config(hass, config)
    unsub = await test.async_track_changes(trace.trace_clear)

    caller_trace = trace.trace_get()
    hass.states.async_set("light.kitchen", "on")
    assert trace.trace_get(clear=False) is caller_trace

    unsub()


async def test_validate_condition_config_returns_validated_copy(
    hass: HomeAssistant,
) -> None:
    """Test the validated conditions are in the result, not in the condition given."""
    config = {
        "alias": "test",
        "condition": "or",
        "conditions": [{"condition": "not", "conditions": [_STATE_CONDITION]}],
    }

    validated = await async_validate_condition_config(hass, config)

    assert validated == {
        "alias": "test",
        "condition": "or",
        "conditions": [
            {
                "condition": "not",
                "conditions": [{**_STATE_CONDITION, "entity_id": ["light.kitchen"]}],
            }
        ],
    }
    assert list(validated) == ["alias", "condition", "conditions"]
    assert config["conditions"] == [
        {"condition": "not", "conditions": [_STATE_CONDITION]}
    ]
