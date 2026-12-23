"""The tests for the Template cover platform."""

from itertools import chain
from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import cover, template
from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityCapabilityAttribute,
    CoverEntityFeature,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.components.template.const import COVER_REQUIRED_ACTIONS_OPTIONS
from homeassistant.components.template.cover import DEFAULT_NAME
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .conftest import (
    ConfigurationStyle,
    TemplatePlatformSetup,
    assert_action,
    assert_attributes_template,
    assert_deprecated_missing_actions_issue,
    assert_extra_template_attributes,
    assert_invalid_config_entry_actions_do_not_create_entities,
    assert_invalid_yaml_actions_do_not_create_entities,
    assert_state_and_attributes,
    async_get_flow_preview_state,
    async_trigger,
    get_issues_with_prefix,
    make_test_action,
    make_test_trigger,
    setup_and_test_nested_unique_id,
    setup_and_test_unique_id,
    setup_entity,
    setup_mock_template_entity_restore_state,
    setup_restore_template_entity,
)

TEST_STATE_ENTITY_ID = "sensor.test_state"
TEST_POSITION_ENTITY_ID = "sensor.test_position"
TEST_TILT_POSITION_ENTITY_ID = "sensor.test_tilt_position"
TEST_AVAILABILITY_ENTITY = "binary_sensor.availability"

TEST_COVER = TemplatePlatformSetup(
    cover.DOMAIN,
    "test_template_cover",
    make_test_trigger(
        TEST_STATE_ENTITY_ID,
        TEST_POSITION_ENTITY_ID,
        TEST_TILT_POSITION_ENTITY_ID,
        TEST_AVAILABILITY_ENTITY,
    ),
)

OPEN_COVER = make_test_action("open_cover")
CLOSE_COVER = make_test_action("close_cover")
STOP_COVER = make_test_action("stop_cover")
SET_COVER_POSITION = make_test_action(
    "set_cover_position", {"position": "{{ position }}"}
)
SET_COVER_TILT_POSITION = make_test_action(
    "set_cover_tilt_position", {"tilt_position": "{{ tilt }}"}
)

COVER_ACTIONS = {
    **OPEN_COVER,
    **CLOSE_COVER,
}

TEST_SPEEDS = ["slow", "fast"]
OPEN_COVER_WITH_SPEED = make_test_action("open_cover", {"speed": "{{ speed }}"})
CLOSE_COVER_WITH_SPEED = make_test_action("close_cover", {"speed": "{{ speed }}"})
SET_COVER_POSITION_WITH_SPEED = make_test_action(
    "set_cover_position", {"position": "{{ position }}", "speed": "{{ speed }}"}
)
COVER_ACTIONS_WITH_SPEED = {
    **OPEN_COVER_WITH_SPEED,
    **CLOSE_COVER_WITH_SPEED,
    **SET_COVER_POSITION_WITH_SPEED,
}


@pytest.fixture
async def setup_cover(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    config: ConfigType,
) -> None:
    """Do setup of cover integration."""
    await setup_entity(hass, TEST_COVER, style, count, config)


@pytest.fixture
async def setup_state_cover(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    state_template: str,
    config: ConfigType,
):
    """Do setup of cover integration using a state template."""
    await setup_entity(hass, TEST_COVER, style, count, config, state_template)


@pytest.fixture
async def setup_position_cover(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    position_template: str,
    config: ConfigType,
):
    """Do setup of cover integration using a state template."""
    await setup_entity(
        hass,
        TEST_COVER,
        style,
        count,
        config,
        extra_config={
            "position": position_template,
            **SET_COVER_POSITION,
        },
    )


@pytest.fixture
async def setup_single_attribute_state_cover(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    state_template: str,
    attribute: str,
    attribute_template: str,
) -> None:
    """Do setup of cover integration testing a single attribute."""
    await setup_entity(
        hass,
        TEST_COVER,
        style,
        count,
        {attribute: attribute_template} if attribute and attribute_template else {},
        state_template,
        COVER_ACTIONS,
    )


@pytest.fixture
async def setup_empty_action(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    script: str,
):
    """Do setup of cover integration using a empty actions template."""
    await setup_entity(
        hass,
        TEST_COVER,
        style,
        count,
        {"open_cover": [], "close_cover": [], script: []},
    )


@pytest.mark.parametrize(
    ("count", "state_template", "config"),
    [(1, "{{ states.sensor.test_state.state }}", COVER_ACTIONS)],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("set_state", "test_state", "text"),
    [
        (CoverState.OPEN, CoverState.OPEN, ""),
        (CoverState.CLOSED, CoverState.CLOSED, ""),
        (CoverState.OPENING, CoverState.OPENING, ""),
        (CoverState.CLOSING, CoverState.CLOSING, ""),
        ("dog", STATE_UNKNOWN, "Received invalid cover state: dog"),
        ("cat", STATE_UNKNOWN, "Received invalid cover state: cat"),
        ("bear", STATE_UNKNOWN, "Received invalid cover state: bear"),
    ],
)
@pytest.mark.usefixtures("setup_state_cover")
async def test_template_state_text(
    hass: HomeAssistant,
    set_state: str,
    test_state: str,
    text: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the state text of a template."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN

    await async_trigger(hass, TEST_STATE_ENTITY_ID, set_state)

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == test_state
    assert text in caplog.text


@pytest.mark.parametrize(("count", "config"), [(1, COVER_ACTIONS)])
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("state_template", "expected"),
    [
        ("{{ 'open' }}", CoverState.OPEN),
        ("{{ 'on' }}", CoverState.OPEN),
        ("{{ 1 }}", CoverState.OPEN),
        ("{{ True }}", CoverState.OPEN),
        ("{{ 'closed' }}", CoverState.CLOSED),
        ("{{ 'off' }}", CoverState.CLOSED),
        ("{{ 0 }}", CoverState.CLOSED),
        ("{{ False }}", CoverState.CLOSED),
        ("{{ 'opening' }}", CoverState.OPENING),
        ("{{ 'closing' }}", CoverState.CLOSING),
        ("{{ 'dog' }}", STATE_UNKNOWN),
        ("{{ x - 1 }}", STATE_UNAVAILABLE),
    ],
)
@pytest.mark.usefixtures("setup_state_cover")
async def test_template_state_states(
    hass: HomeAssistant,
    expected: str,
) -> None:
    """Test state template states."""

    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == expected


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_template"),
    [
        (
            1,
            "{{ states('sensor.test_state') }}",
            "{{ states('sensor.test_position') }}",
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute"),
    [
        (ConfigurationStyle.MODERN, "position"),
        (ConfigurationStyle.TRIGGER, "position"),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_template_state_text_with_position(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the state of a position template in order."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN

    # Test the open/closed states are ignored when state template updates.
    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.OPEN)
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN

    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.CLOSED)
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN

    # Test the opening/closing state are honored when state template updates.
    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.OPENING)
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.OPENING

    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.CLOSING)
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.CLOSING

    # Test the open/closed states are honored when position template updates.
    await async_trigger(hass, TEST_POSITION_ENTITY_ID, 0)
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.CLOSING
    assert state.attributes.get("current_position") == 0

    # Test the closed state is ignored when position is already set.
    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.OPEN)
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.CLOSED
    assert state.attributes.get("current_position") == 0

    # Test the open/closed states are honored when position template updates.
    await async_trigger(hass, TEST_POSITION_ENTITY_ID, 10)
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.OPEN
    assert state.attributes.get("current_position") == 10

    assert "Received invalid cover state" not in caplog.text

    await async_trigger(hass, TEST_STATE_ENTITY_ID, "dog")
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.OPEN
    assert state.attributes.get("current_position") == 10
    assert "Received invalid cover state: dog" in caplog.text


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_template"),
    [
        (
            1,
            "{{ states.sensor.test_state.state }}",
            "{{ state_attr('sensor.test_state', 'position') }}",
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute"),
    [
        (ConfigurationStyle.MODERN, "position"),
        (ConfigurationStyle.TRIGGER, "position"),
    ],
)
@pytest.mark.parametrize(
    "set_state",
    [
        "",
        None,
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_template_state_text_ignored_if_none_or_empty(
    hass: HomeAssistant,
    set_state: str,
) -> None:
    """Test ignoring an empty state text of a template."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN

    await async_trigger(hass, TEST_STATE_ENTITY_ID, set_state)

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("count", "position_template", "config"),
    [(1, "{{ states('sensor.test_state') }}", COVER_ACTIONS)],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("position", "expected"),
    [(42, CoverState.OPEN), (0.0, CoverState.CLOSED), (None, STATE_UNKNOWN)],
)
@pytest.mark.usefixtures("setup_position_cover")
async def test_template_position(
    hass: HomeAssistant,
    position: int | None,
    expected: str,
    caplog: pytest.LogCaptureFixture,
    calls: list[ServiceCall],
) -> None:
    """Test the position_template attribute."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, position)

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_position") == position
    assert state.state == expected
    assert "ValueError" not in caplog.text

    # Test to make sure optimistic is not set with only a position template.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id, "position": 10},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_position") == position
    assert state.state == expected


@pytest.mark.parametrize(
    ("count", "config"), [(1, {**COVER_ACTIONS, "optimistic": False})]
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_cover")
async def test_template_not_optimistic(
    hass: HomeAssistant,
    calls: list[ServiceCall],
) -> None:
    """Test the is_closed attribute."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN

    # Test to make sure optimistic is not set with only a position template.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN

    # Test to make sure optimistic is not set with only a position template.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(("count", "state_template"), [(1, "{{ 1 == 1 }}")])
@pytest.mark.parametrize(
    ("style", "attribute"),
    [
        (
            ConfigurationStyle.MODERN,
            "tilt",
        ),
        (
            ConfigurationStyle.TRIGGER,
            "tilt",
        ),
    ],
)
@pytest.mark.parametrize(
    ("attribute_template", "tilt_position"),
    [
        ("{{ 1 }}", 1.0),
        ("{{ 42 }}", 42.0),
        ("{{ 100 }}", 100.0),
        ("{{ None }}", None),
        ("{{ 110 }}", None),
        ("{{ -1 }}", None),
        ("{{ 'on' }}", None),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_template_tilt(hass: HomeAssistant, tilt_position: float | None) -> None:
    """Test tilt in and out-of-bound conditions."""
    # This forces a trigger for trigger based entities
    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_tilt_position") == tilt_position


@pytest.mark.parametrize(("count", "state_template"), [(1, "{{ 1 == 1 }}")])
@pytest.mark.parametrize(
    ("style", "attribute"),
    [
        (
            ConfigurationStyle.MODERN,
            "position",
        ),
        (
            ConfigurationStyle.TRIGGER,
            "position",
        ),
    ],
)
@pytest.mark.parametrize(
    "attribute_template",
    [
        "{{ -1 }}",
        "{{ 110 }}",
        "{{ 'on' }}",
        "{{ 'off' }}",
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_position_out_of_bounds(hass: HomeAssistant) -> None:
    """Test position out-of-bounds condition."""
    # This forces a trigger for trigger based entities
    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_position") is None


@pytest.mark.parametrize(("count", "state_template"), [(0, "{{ 1 == 1 }}")])
@pytest.mark.parametrize(
    ("style", "config", "error"),
    [
        (
            ConfigurationStyle.MODERN,
            {},
            "Invalid config for 'template': at least one of"
            " ['open_cover', 'set_cover_position'] is required",
        ),
        (
            ConfigurationStyle.MODERN,
            OPEN_COVER,
            "Invalid config for 'template': some but not all values"
            " in the same group of inclusion 'open_or_close'",
        ),
        (
            ConfigurationStyle.TRIGGER,
            {},
            "Invalid config for 'template': at least one of"
            " ['open_cover', 'set_cover_position'] is required",
        ),
        (
            ConfigurationStyle.TRIGGER,
            OPEN_COVER,
            "Invalid config for 'template': some but not all values"
            " in the same group of inclusion 'open_or_close'",
        ),
    ],
)
@pytest.mark.usefixtures("setup_state_cover")
async def test_template_open_or_position(
    hass: HomeAssistant,
    error: str,
    caplog_setup_text: str,
) -> None:
    """Test that at least one of open_cover or set_position is used."""
    assert hass.states.async_all("cover") == []
    assert error in caplog_setup_text


@pytest.mark.parametrize(
    ("count", "position_template", "config"),
    [(1, "{{ 0 }}", COVER_ACTIONS)],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_position_cover")
async def test_open_action(hass: HomeAssistant, calls: list[ServiceCall]) -> None:
    """Test the open_cover command."""

    # This forces a trigger for trigger based entities
    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.CLOSED

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert_action(TEST_COVER, calls, 1, "open_cover")


@pytest.mark.parametrize(
    ("count", "state_template", "config"),
    [(1, "{{ 1==1 }}", {**COVER_ACTIONS, **STOP_COVER})],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_state_cover")
async def test_close_stop_action(hass: HomeAssistant, calls: list[ServiceCall]) -> None:
    """Test the close-cover and stop_cover commands."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.OPEN

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert_action(TEST_COVER, calls, 2, "close_cover", index=0)
    assert_action(TEST_COVER, calls, 2, "stop_cover")


@pytest.mark.parametrize(("count", "config"), [(1, SET_COVER_POSITION)])
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_cover")
async def test_set_position(hass: HomeAssistant, calls: list[ServiceCall]) -> None:
    """Test the set_position command."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == STATE_UNKNOWN

    expected_calls = 1
    for service, position, options in (
        (CoverService.OPEN, 100, {}),
        (CoverService.CLOSE, 0, {}),
        (CoverService.TOGGLE, 100, {}),
        (CoverService.TOGGLE, 0, {}),
        (CoverService.SET_POSITION, 25, {CoverServiceArgument.POSITION: 25}),
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: TEST_COVER.entity_id, **options},
            blocking=True,
        )
        await hass.async_block_till_done()

        state = hass.states.get(TEST_COVER.entity_id)
        assert state.attributes.get("current_position") == position
        assert_action(
            TEST_COVER, calls, expected_calls, "set_cover_position", position=position
        )
        expected_calls += 1


@pytest.mark.parametrize("count", [1])
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("config", "expected_speeds", "expected_speed_feature"),
    [
        pytest.param(
            {**COVER_ACTIONS, "supported_speeds": TEST_SPEEDS},
            TEST_SPEEDS,
            CoverEntityFeature.SPEED,
            id="list",
        ),
        pytest.param(
            {**COVER_ACTIONS, "supported_speeds": "fast"},
            ["fast"],
            CoverEntityFeature.SPEED,
            id="single_string",
        ),
        pytest.param(
            {**COVER_ACTIONS, "supported_speeds": []}, None, 0, id="empty_list"
        ),
        pytest.param(COVER_ACTIONS, None, 0, id="not_configured"),
    ],
)
@pytest.mark.usefixtures("setup_cover")
async def test_supported_speeds(
    hass: HomeAssistant,
    expected_speeds: list[str] | None,
    expected_speed_feature: CoverEntityFeature,
) -> None:
    """Test the supported_speeds option sets the speeds and feature."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("supported_speeds") == expected_speeds
    assert (
        state.attributes["supported_features"] & CoverEntityFeature.SPEED
        == expected_speed_feature
    )


@pytest.mark.parametrize("count", [1])
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("config", "service", "options", "expected_action", "expected_data"),
    [
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.OPEN,
            {CoverServiceArgument.SPEED: "fast"},
            "open_cover",
            {"speed": "fast"},
            id="open_with_speed",
        ),
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.OPEN,
            {},
            "open_cover",
            {"speed": None},
            id="open_without_speed",
        ),
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.CLOSE,
            {CoverServiceArgument.SPEED: "slow"},
            "close_cover",
            {"speed": "slow"},
            id="close_with_speed",
        ),
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.CLOSE,
            {},
            "close_cover",
            {"speed": None},
            id="close_without_speed",
        ),
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 30, CoverServiceArgument.SPEED: "fast"},
            "set_cover_position",
            {"position": 30, "speed": "fast"},
            id="set_position_with_speed",
        ),
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 30},
            "set_cover_position",
            {"position": 30, "speed": None},
            id="set_position_without_speed",
        ),
        pytest.param(
            {**SET_COVER_POSITION_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.OPEN,
            {CoverServiceArgument.SPEED: "slow"},
            "set_cover_position",
            {"position": 100, "speed": "slow"},
            id="open_with_set_position_only",
        ),
        pytest.param(
            {**SET_COVER_POSITION_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.CLOSE,
            {CoverServiceArgument.SPEED: "slow"},
            "set_cover_position",
            {"position": 0, "speed": "slow"},
            id="close_with_set_position_only",
        ),
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.OPEN,
            {CoverServiceArgument.SPEED: "turbo"},
            "open_cover",
            {"speed": None},
            id="open_with_unsupported_speed",
        ),
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.CLOSE,
            {CoverServiceArgument.SPEED: "turbo"},
            "close_cover",
            {"speed": None},
            id="close_with_unsupported_speed",
        ),
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "supported_speeds": TEST_SPEEDS},
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 30, CoverServiceArgument.SPEED: "turbo"},
            "set_cover_position",
            {"position": 30, "speed": None},
            id="set_position_with_unsupported_speed",
        ),
        pytest.param(
            {**COVER_ACTIONS_WITH_SPEED, "variables": {"speed": "configured"}},
            CoverService.OPEN,
            {CoverServiceArgument.SPEED: "fast"},
            "open_cover",
            {"speed": "configured"},
            id="no_speeds_keeps_configured_variable",
        ),
    ],
)
@pytest.mark.usefixtures("setup_cover")
async def test_speed_action(
    hass: HomeAssistant,
    calls: list[ServiceCall],
    service: str,
    options: dict[str, Any],
    expected_action: str,
    expected_data: dict[str, Any],
) -> None:
    """Test the requested speed is passed to the actions."""
    # This forces a trigger for trigger based entities
    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id, **options},
        blocking=True,
    )

    assert_action(TEST_COVER, calls, 1, expected_action, **expected_data)


@pytest.mark.parametrize(
    ("count", "config"), [(1, {**COVER_ACTIONS, **SET_COVER_TILT_POSITION})]
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("service", "options", "tilt_position"),
    [
        (
            CoverService.SET_TILT_POSITION,
            {CoverServiceArgument.TILT_POSITION: 42},
            42,
        ),
        (CoverService.OPEN_TILT, {}, 100),
        (CoverService.CLOSE_TILT, {}, 0),
    ],
)
@pytest.mark.usefixtures("setup_cover")
async def test_set_tilt_position(
    hass: HomeAssistant,
    service,
    options,
    tilt_position,
    calls: list[ServiceCall],
) -> None:
    """Test the set_tilt_position command."""
    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id, **options},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert_action(
        TEST_COVER, calls, 1, "set_cover_tilt_position", tilt_position=tilt_position
    )


TILT_COVER_ACTIONS = {**COVER_ACTIONS, **SET_COVER_TILT_POSITION}
TILT_POSITION_TEMPLATE = {
    "tilt": "{{ states('sensor.test_tilt_position') | float(None) }}"
}
OPEN_AT_HALF = {
    "open_tilt_position": "{{ 50 }}",
    "closed_tilt_positions": "{{ [0, 100] }}",
}
TILT_CAPABILITIES_FROM_SOURCE = {
    option: f"{{{{ state_attr('{TEST_STATE_ENTITY_ID}', '{option}') }}}}"
    for option in (
        "open_tilt_position",
        "closed_tilt_positions",
        "tilt_start_angle",
        "tilt_end_angle",
    )
}
DEFAULT_TILT_CAPABILITIES = {
    CoverEntityCapabilityAttribute.OPEN_TILT_POSITION: 100,
    CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS: [0],
}


def assert_tilt_capabilities(
    hass: HomeAssistant, expected: dict[CoverEntityCapabilityAttribute, Any]
) -> None:
    """Assert the tilt capability attributes of the test cover."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert {
        attribute: state.attributes[attribute]
        for attribute in (
            CoverEntityCapabilityAttribute.OPEN_TILT_POSITION,
            CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS,
            CoverEntityCapabilityAttribute.TILT_START_ANGLE,
            CoverEntityCapabilityAttribute.TILT_END_ANGLE,
        )
        if attribute in state.attributes
    } == expected


@pytest.mark.parametrize("count", [1])
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    ("config", "expected"),
    [
        pytest.param(TILT_COVER_ACTIONS, DEFAULT_TILT_CAPABILITIES, id="defaults"),
        pytest.param(
            {**TILT_COVER_ACTIONS, **OPEN_AT_HALF},
            {
                CoverEntityCapabilityAttribute.OPEN_TILT_POSITION: 50,
                CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS: [0, 100],
            },
            id="positions",
        ),
        pytest.param(
            {
                **TILT_COVER_ACTIONS,
                "closed_tilt_positions": "{{ [100, 0] }}",
                "open_tilt_position": "{{ '50' }}",
            },
            {
                CoverEntityCapabilityAttribute.OPEN_TILT_POSITION: 50,
                CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS: [0, 100],
            },
            id="unsorted_positions_and_string_number",
        ),
        pytest.param(
            {
                **TILT_COVER_ACTIONS,
                "tilt_start_angle": "{{ -90 }}",
                "tilt_end_angle": "{{ 90 }}",
            },
            {
                CoverEntityCapabilityAttribute.OPEN_TILT_POSITION: 50,
                CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS: [0, 100],
                CoverEntityCapabilityAttribute.TILT_START_ANGLE: -90,
                CoverEntityCapabilityAttribute.TILT_END_ANGLE: 90,
            },
            id="angles",
        ),
    ],
)
@pytest.mark.usefixtures("setup_cover")
async def test_tilt_capabilities(
    hass: HomeAssistant, expected: dict[CoverEntityCapabilityAttribute, Any]
) -> None:
    """Test the tilt capability attributes are rendered."""
    # This forces a trigger for trigger based entities
    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    assert_tilt_capabilities(hass, expected)


@pytest.mark.parametrize(
    ("count", "config"),
    [(1, {**TILT_COVER_ACTIONS, **TILT_CAPABILITIES_FROM_SOURCE})],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.usefixtures("setup_cover")
async def test_tilt_capabilities_from_another_cover(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the tilt capabilities follow the attributes of another cover."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_UNAVAILABLE)
    assert_tilt_capabilities(hass, DEFAULT_TILT_CAPABILITIES)

    source_attributes = {
        "open_tilt_position": 50,
        "closed_tilt_positions": [0, 100],
        "tilt_start_angle": -90,
        "tilt_end_angle": 90,
    }
    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.OPEN, source_attributes)
    assert_tilt_capabilities(hass, source_attributes)
    # The angles render one at a time, which is not logged as a conflict
    assert "conflicting tilt options" not in caplog.text

    # Only one angle renders
    await async_trigger(
        hass,
        TEST_STATE_ENTITY_ID,
        CoverState.OPEN,
        {**source_attributes, "tilt_start_angle": None},
    )
    assert_tilt_capabilities(hass, DEFAULT_TILT_CAPABILITIES)
    assert (
        "Received conflicting tilt options for cover.test_template_cover:"
        " open_tilt_position=50, closed_tilt_positions=[0, 100],"
        " tilt_start_angle=None, tilt_end_angle=90" in caplog.text
    )

    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.OPEN, source_attributes)
    assert_tilt_capabilities(hass, source_attributes)


@pytest.mark.parametrize(
    ("count", "config"),
    [
        (
            1,
            {
                **TILT_COVER_ACTIONS,
                "tilt_start_angle": "{{ states('sensor.test_state') | int }}",
                "tilt_end_angle": "{{ 90 }}",
            },
        )
    ],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.usefixtures("setup_cover")
async def test_tilt_capability_template_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a tilt capability template error falls back to the defaults."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "-90")
    assert_tilt_capabilities(
        hass,
        {
            CoverEntityCapabilityAttribute.OPEN_TILT_POSITION: 50,
            CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS: [0, 100],
            CoverEntityCapabilityAttribute.TILT_START_ANGLE: -90,
            CoverEntityCapabilityAttribute.TILT_END_ANGLE: 90,
        },
    )

    await async_trigger(hass, TEST_STATE_ENTITY_ID, "not a number")
    assert_tilt_capabilities(hass, DEFAULT_TILT_CAPABILITIES)
    assert "tilt_start_angle=None, tilt_end_angle=90" in caplog.text


@pytest.mark.parametrize("count", [1])
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    ("config", "error"),
    [
        pytest.param(
            {**TILT_COVER_ACTIONS, "open_tilt_position": "{{ 150 }}"},
            "Received invalid cover open_tilt_position: 150",
            id="open_out_of_range",
        ),
        pytest.param(
            {**TILT_COVER_ACTIONS, "closed_tilt_positions": "{{ [50] }}"},
            "Received invalid cover closed_tilt_positions: [50]",
            id="closed_not_an_end",
        ),
        pytest.param(
            {**TILT_COVER_ACTIONS, "closed_tilt_positions": "{{ 0 }}"},
            "Received invalid cover closed_tilt_positions: 0",
            id="closed_not_a_list",
        ),
        pytest.param(
            {**TILT_COVER_ACTIONS, "closed_tilt_positions": "{{ [] }}"},
            "Received invalid cover closed_tilt_positions: []",
            id="closed_empty",
        ),
        pytest.param(
            {
                **TILT_COVER_ACTIONS,
                "tilt_start_angle": "{{ -91 }}",
                "tilt_end_angle": "{{ 90 }}",
            },
            "Received invalid cover tilt_start_angle: -91",
            id="angle_out_of_range",
        ),
        pytest.param(
            {
                **TILT_COVER_ACTIONS,
                "open_tilt_position": "{{ 0 }}",
                "closed_tilt_positions": "{{ [0] }}",
            },
            "Received conflicting tilt options for cover.test_template_cover:"
            " open_tilt_position=0, closed_tilt_positions=[0],"
            " tilt_start_angle=None, tilt_end_angle=None",
            id="open_is_closed",
        ),
        pytest.param(
            {
                **TILT_COVER_ACTIONS,
                "tilt_start_angle": "{{ 10 }}",
                "tilt_end_angle": "{{ 10 }}",
            },
            "Received conflicting tilt options for cover.test_template_cover:"
            " open_tilt_position=None, closed_tilt_positions=None,"
            " tilt_start_angle=10, tilt_end_angle=10",
            id="equal_angles",
        ),
    ],
)
async def test_invalid_tilt_capabilities(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    style: ConfigurationStyle,
    count: int,
    config: ConfigType,
    error: str,
) -> None:
    """Test invalid tilt capabilities fall back to the defaults."""
    await setup_entity(hass, TEST_COVER, style, count, config)
    # This forces a trigger for trigger based entities
    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    assert error in caplog.text
    assert_tilt_capabilities(hass, DEFAULT_TILT_CAPABILITIES)


@pytest.mark.parametrize("count", [1])
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    ("config", "tilt", "service", "expected"),
    [
        pytest.param(
            OPEN_AT_HALF, "0", CoverService.OPEN_TILT, 50, id="open_to_open_position"
        ),
        pytest.param(
            OPEN_AT_HALF, "30", CoverService.CLOSE_TILT, 0, id="close_below_open"
        ),
        pytest.param(
            OPEN_AT_HALF, "70", CoverService.CLOSE_TILT, 100, id="close_above_open"
        ),
        pytest.param(
            OPEN_AT_HALF, "100", CoverService.CLOSE_TILT, 100, id="close_when_closed"
        ),
        pytest.param(
            OPEN_AT_HALF,
            STATE_UNKNOWN,
            CoverService.CLOSE_TILT,
            0,
            id="close_from_unknown",
        ),
        pytest.param(
            {**OPEN_AT_HALF, "open_tilt_position": "{{ 60 }}"},
            "55",
            CoverService.CLOSE_TILT,
            0,
            id="close_without_turning_through_open",
        ),
        pytest.param(
            OPEN_AT_HALF, "100", CoverService.TOGGLE_TILT, 50, id="toggle_from_closed"
        ),
        pytest.param(
            OPEN_AT_HALF, "70", CoverService.TOGGLE_TILT, 100, id="toggle_from_open"
        ),
        pytest.param(
            {
                "open_tilt_position": "{{ 0 }}",
                "closed_tilt_positions": "{{ [100] }}",
            },
            "20",
            CoverService.CLOSE_TILT,
            100,
            id="close_inverted",
        ),
        pytest.param(
            {"tilt_start_angle": "{{ -90 }}", "tilt_end_angle": "{{ 90 }}"},
            "0",
            CoverService.OPEN_TILT,
            50,
            id="open_from_angles",
        ),
    ],
)
async def test_tilt_actions_with_tilt_capabilities(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    count: int,
    config: ConfigType,
    tilt: str,
    service: str,
    expected: int,
    calls: list[ServiceCall],
) -> None:
    """Test the tilt actions move to the configured tilt positions."""
    await setup_entity(
        hass,
        TEST_COVER,
        style,
        count,
        {**TILT_COVER_ACTIONS, **TILT_POSITION_TEMPLATE, **config},
    )
    await async_trigger(hass, TEST_TILT_POSITION_ENTITY_ID, tilt)

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
        blocking=True,
    )

    assert_action(
        TEST_COVER, calls, 1, "set_cover_tilt_position", tilt_position=expected
    )


@pytest.mark.parametrize("count", [0])
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    ("config", "error"),
    [
        pytest.param(
            {**COVER_ACTIONS, "open_tilt_position": "{{ 50 }}"},
            "Required option: 'set_cover_tilt_position' is missing for option"
            " 'open_tilt_position'",
            id="without_tilt_action",
        ),
        pytest.param(
            {**TILT_COVER_ACTIONS, "tilt_start_angle": "{{ -90 }}"},
            "Required option: 'tilt_end_angle' is missing for option"
            " 'tilt_start_angle'",
            id="one_angle",
        ),
    ],
)
@pytest.mark.usefixtures("setup_cover")
async def test_invalid_tilt_capability_config(
    hass: HomeAssistant, caplog_setup_text: str, error: str
) -> None:
    """Test invalid tilt capability configuration is rejected."""
    assert hass.states.async_all("cover") == []
    assert error in caplog_setup_text


@pytest.mark.parametrize(("count", "config"), [(1, SET_COVER_POSITION)])
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_cover")
async def test_set_position_optimistic(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test optimistic position mode."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_position") is None

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id, CoverServiceArgument.POSITION: 42},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_position") == 42.0

    for service, test_state in (
        (CoverService.CLOSE, CoverState.CLOSED),
        (CoverService.OPEN, CoverState.OPEN),
        (CoverService.TOGGLE, CoverState.CLOSED),
        (CoverService.TOGGLE, CoverState.OPEN),
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
        state = hass.states.get(TEST_COVER.entity_id)
        assert state.state == test_state


@pytest.mark.parametrize("count", [1])
@pytest.mark.parametrize(
    ("style", "config"),
    [
        (
            ConfigurationStyle.TRIGGER,
            {
                **SET_COVER_POSITION,
                "picture": (
                    "{{ 'foo.png' if is_state('sensor.test_state',"
                    " 'open') else 'bar.png' }}"
                ),
            },
        ),
    ],
)
@pytest.mark.usefixtures("setup_cover")
async def test_non_optimistic_template_with_optimistic_state(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test optimistic state with non-optimistic template."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert "entity_picture" not in state.attributes

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: TEST_COVER.entity_id, CoverServiceArgument.POSITION: 42},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.OPEN
    assert state.attributes["current_position"] == 42.0
    assert "entity_picture" not in state.attributes

    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.OPEN)

    state = hass.states.get(TEST_COVER.entity_id)
    assert state.state == CoverState.OPEN
    assert state.attributes["current_position"] == 42.0
    assert state.attributes["entity_picture"] == "foo.png"


@pytest.mark.parametrize(
    ("count", "position_template", "config"),
    [
        (1, "{{ 100 }}", SET_COVER_TILT_POSITION),
        (1, "{{ 100 }}", {"tilt_optimistic": False, **SET_COVER_TILT_POSITION}),
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_position_cover")
async def test_set_tilt_position_optimistic(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test the optimistic tilt_position mode."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_tilt_position") is None

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {
            TargetKey.ENTITY_ID: TEST_COVER.entity_id,
            CoverServiceArgument.TILT_POSITION: 42,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_tilt_position") == 42.0

    for service, pos in (
        (CoverService.CLOSE_TILT, 0.0),
        (CoverService.OPEN_TILT, 100.0),
        (CoverService.TOGGLE_TILT, 0.0),
        (CoverService.TOGGLE_TILT, 100.0),
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
        state = hass.states.get(TEST_COVER.entity_id)
        assert state.attributes.get("current_tilt_position") == pos


@pytest.mark.parametrize(
    ("count", "position_template", "config"),
    [
        (
            1,
            "{{ 100 }}",
            {
                "tilt": "{{ states('sensor.test_state') | float }}",
                "tilt_optimistic": True,
                **SET_COVER_TILT_POSITION,
            },
        ),
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_position_cover")
async def test_set_tilt_position_optimistic_with_tilt_optimistic_true(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test the optimistic tilt_position mode with tilt_optimistic true."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_tilt_position") is None

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {
            TargetKey.ENTITY_ID: TEST_COVER.entity_id,
            CoverServiceArgument.TILT_POSITION: 42,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_tilt_position") == 42.0

    for service, pos in (
        (CoverService.CLOSE_TILT, 0.0),
        (CoverService.OPEN_TILT, 100.0),
        (CoverService.TOGGLE_TILT, 0.0),
        (CoverService.TOGGLE_TILT, 100.0),
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
        state = hass.states.get(TEST_COVER.entity_id)
        assert state.attributes.get("current_tilt_position") == pos

    await async_trigger(hass, TEST_STATE_ENTITY_ID, 45)
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_tilt_position") == 45.0


@pytest.mark.parametrize(
    ("count", "position_template", "config"),
    [
        (
            1,
            "{{ 100 }}",
            {
                "tilt": "{{ states('sensor.test_state') | float }}",
                "tilt_optimistic": False,
                **SET_COVER_TILT_POSITION,
            },
        )
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_position_cover")
async def test_set_tilt_position_optimistic_with_tilt_optimistic_false(
    hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test the optimistic tilt_position mode with tilt_optimistic false."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_tilt_position") is None

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {
            TargetKey.ENTITY_ID: TEST_COVER.entity_id,
            CoverServiceArgument.TILT_POSITION: 42,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_tilt_position") is None

    for service in (
        CoverService.CLOSE_TILT,
        CoverService.OPEN_TILT,
        CoverService.TOGGLE_TILT,
        CoverService.TOGGLE_TILT,
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: TEST_COVER.entity_id},
            blocking=True,
        )
        await hass.async_block_till_done()
        state = hass.states.get(TEST_COVER.entity_id)
        assert state.attributes.get("current_tilt_position") is None

    await async_trigger(hass, TEST_STATE_ENTITY_ID, 45)
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("current_tilt_position") == 45.0


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_template"),
    [
        (
            1,
            "{{ states.sensor.test_state.state }}",
            "{% if states.sensor.test_state.state %}mdi:check{% endif %}",
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute", "initial_expected_state"),
    [
        (ConfigurationStyle.MODERN, "icon", ""),
        (ConfigurationStyle.TRIGGER, "icon", None),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_icon_template(
    hass: HomeAssistant, initial_expected_state: str | None
) -> None:
    """Test icon template."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("icon") == initial_expected_state

    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.OPEN)

    state = hass.states.get(TEST_COVER.entity_id)

    assert state.attributes["icon"] == "mdi:check"


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_template"),
    [
        (
            1,
            "{{ states.sensor.test_state.state }}",
            "{% if states.sensor.test_state.state %}/local/cover.png{% endif %}",
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute", "initial_expected_state"),
    [
        (ConfigurationStyle.MODERN, "picture", ""),
        (ConfigurationStyle.TRIGGER, "picture", None),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_entity_picture_template(
    hass: HomeAssistant, initial_expected_state: str | None
) -> None:
    """Test icon template."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("entity_picture") == initial_expected_state

    await async_trigger(hass, TEST_STATE_ENTITY_ID, CoverState.OPEN)

    state = hass.states.get(TEST_COVER.entity_id)

    assert state.attributes["entity_picture"] == "/local/cover.png"


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_template"),
    [
        (
            1,
            "{{ 1 == 1 }}",
            "{{ is_state('binary_sensor.availability','on') }}",
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute"),
    [
        (ConfigurationStyle.MODERN, "availability"),
        (ConfigurationStyle.TRIGGER, "availability"),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_availability_template(hass: HomeAssistant) -> None:
    """Test availability template."""
    await async_trigger(hass, TEST_AVAILABILITY_ENTITY, STATE_OFF)
    assert hass.states.get(TEST_COVER.entity_id).state == STATE_UNAVAILABLE

    await async_trigger(hass, TEST_AVAILABILITY_ENTITY, STATE_ON)
    assert hass.states.get(TEST_COVER.entity_id).state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_template"),
    [(1, "{{ true }}", "{{ x - 12 }}")],
)
@pytest.mark.parametrize(
    ("style", "attribute"),
    [
        (ConfigurationStyle.MODERN, "availability"),
        (ConfigurationStyle.TRIGGER, "availability"),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_invalid_availability_template_keeps_component_available(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, caplog_setup_text
) -> None:
    """Test that an invalid availability keeps the device available."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)
    assert hass.states.get(TEST_COVER.entity_id) != STATE_UNAVAILABLE
    err = "UndefinedError: 'x' is undefined"
    assert err in caplog_setup_text or err in caplog.text


@pytest.mark.parametrize(
    ("count", "state_template", "attribute", "attribute_template"),
    [(1, "{{ 1 == 1 }}", "device_class", "door")],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_device_class(hass: HomeAssistant) -> None:
    """Test device class."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert state.attributes.get("device_class") == "door"


@pytest.mark.parametrize(
    ("count", "state_template", "attribute", "attribute_template"),
    [(0, "{{ 1 == 1 }}", "device_class", "barnacle_bill")],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_invalid_device_class(hass: HomeAssistant) -> None:
    """Test device class."""
    state = hass.states.get(TEST_COVER.entity_id)
    assert not state


@pytest.mark.parametrize("config", [COVER_ACTIONS])
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
async def test_unique_id(
    hass: HomeAssistant, style: ConfigurationStyle, config: ConfigType
) -> None:
    """Test unique_id option only creates one cover per id."""
    await setup_and_test_unique_id(hass, TEST_COVER, style, config)


@pytest.mark.parametrize("config", [COVER_ACTIONS])
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_nested_unique_id(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    config: ConfigType,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a template unique_id propagates to cover unique_ids."""
    await setup_and_test_nested_unique_id(
        hass, TEST_COVER, style, entity_registry, config
    )


@pytest.mark.parametrize(
    ("count", "state_template", "config"),
    [(1, "{{ is_state('sensor.test_state', 'off') }}", COVER_ACTIONS)],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_state_cover")
async def test_state_gets_lowercased(hass: HomeAssistant) -> None:
    """Test True/False is lowercased."""

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_OFF)

    assert len(hass.states.async_all()) == 2

    assert hass.states.get(TEST_COVER.entity_id).state == CoverState.OPEN

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)
    assert hass.states.get(TEST_COVER.entity_id).state == CoverState.CLOSED


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_template"),
    [
        (
            1,
            "{{ states.sensor.test_state.state }}",
            (
                "mdi:window-shutter{{ '-open'"
                " if is_state('cover.test_template_cover', 'open')"
                " else '' }}"
            ),
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute"),
    [
        (ConfigurationStyle.MODERN, "icon"),
        (ConfigurationStyle.TRIGGER, "icon"),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_cover")
async def test_self_referencing_icon_with_no_template_is_not_a_loop(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a self referencing icon with no value template is not a loop."""
    assert len(hass.states.async_all()) == 1

    assert "Template loop detected" not in caplog.text


@pytest.mark.parametrize("count", [1])
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("script", "supported_feature"),
    [
        ("stop_cover", CoverEntityFeature.STOP),
        ("set_cover_position", CoverEntityFeature.SET_POSITION),
        (
            "set_cover_tilt_position",
            CoverEntityFeature.OPEN_TILT
            | CoverEntityFeature.CLOSE_TILT
            | CoverEntityFeature.STOP_TILT
            | CoverEntityFeature.SET_TILT_POSITION,
        ),
    ],
)
@pytest.mark.usefixtures("setup_empty_action")
async def test_empty_action_config(
    hass: HomeAssistant, supported_feature: CoverEntityFeature
) -> None:
    """Test configuration with empty script."""
    state = hass.states.get("cover.test_template_cover")
    assert (
        state.attributes["supported_features"]
        == CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | supported_feature
    )


async def test_setup_config_entry(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
) -> None:
    """Tests creating a cover from a config entry."""

    hass.states.async_set(
        TEST_STATE_ENTITY_ID,
        "open",
        {},
    )

    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": "My template",
            "state": "{{ states('sensor.test_state') }}",
            "set_cover_position": [],
            "template_type": COVER_DOMAIN,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert state is not None
    assert state == snapshot


async def test_setup_config_entry_supported_speeds(hass: HomeAssistant) -> None:
    """Test a cover from a config entry with supported speeds."""
    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": "My template",
            "state": "{{ 'open' }}",
            "set_cover_position": [],
            "supported_speeds": TEST_SPEEDS,
            "template_type": COVER_DOMAIN,
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert state.attributes["supported_speeds"] == TEST_SPEEDS
    assert (
        state.attributes["supported_features"] & CoverEntityFeature.SPEED
        == CoverEntityFeature.SPEED
    )


async def test_setup_config_entry_with_yaml_options(hass: HomeAssistant) -> None:
    """Test a config entry accepts all cover options."""
    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": "My template",
            "open_cover": [],
            "close_cover": [],
            "set_cover_tilt_position": [],
            "optimistic": True,
            "tilt": "{{ 30 }}",
            "tilt_optimistic": False,
            "open_tilt_position": "{{ 80 }}",
            "tilt_start_angle": "{{ -45 }}",
            "tilt_end_angle": "{{ 45 }}",
            "supported_speeds": TEST_SPEEDS,
            "template_type": COVER_DOMAIN,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert state is not None
    assert state.attributes["assumed_state"] is True
    assert state.attributes["current_tilt_position"] == 30
    assert state.attributes["open_tilt_position"] == 80
    assert state.attributes["tilt_start_angle"] == -45
    assert state.attributes["tilt_end_angle"] == 45
    assert state.attributes["supported_speeds"] == TEST_SPEEDS


async def test_setup_config_entry_tilt_without_tilt_action(
    hass: HomeAssistant,
) -> None:
    """Test a config entry with tilt and no tilt action still has an entity."""
    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": "My template",
            "open_cover": [],
            "close_cover": [],
            "tilt": "{{ 30 }}",
            "template_type": COVER_DOMAIN,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert state is not None
    assert state.attributes["current_tilt_position"] == 30


@pytest.mark.parametrize(
    "tilt_options",
    [
        pytest.param({"open_tilt_position": "{{ 80 }}"}, id="open_tilt_position"),
        pytest.param(
            {"closed_tilt_positions": "{{ [0] }}"}, id="closed_tilt_positions"
        ),
        pytest.param(
            {"tilt_start_angle": "{{ -45 }}", "tilt_end_angle": "{{ 45 }}"},
            id="tilt_angles",
        ),
    ],
)
async def test_config_entry_tilt_option_requires_tilt_action(
    hass: HomeAssistant,
    tilt_options: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a config entry with a tilt option and no tilt action has no entity."""
    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": "My template",
            "open_cover": [],
            "close_cover": [],
            **tilt_options,
            "template_type": COVER_DOMAIN,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("cover.my_template") is None
    assert "Required option: 'set_cover_tilt_position' is missing" in caplog.text


async def test_flow_preview(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the config flow preview."""

    state = await async_get_flow_preview_state(
        hass,
        hass_ws_client,
        cover.DOMAIN,
        {
            "name": "My template",
            "state": "{{ 'open' }}",
            "position_options": {
                "set_cover_position": [],
                "supported_speeds": TEST_SPEEDS,
            },
        },
    )

    assert state["state"] == CoverState.OPEN
    assert state["attributes"]["supported_speeds"] == TEST_SPEEDS
    assert (
        state["attributes"]["supported_features"] & CoverEntityFeature.SPEED
        == CoverEntityFeature.SPEED
    )


TILT_CAPABILITIES_FROM_POSITION = {
    option: f"{{{{ state_attr('sensor.test_position', '{option}') }}}}"
    for option in (
        "open_tilt_position",
        "closed_tilt_positions",
        "tilt_start_angle",
        "tilt_end_angle",
    )
}


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    "config",
    [
        {
            "position": "{{ states('sensor.test_position') | float(None) }}",
            "set_cover_position": [],
            "tilt": "{{ states('sensor.test_tilt_position') | float(None) }}",
            "set_cover_tilt_position": [],
        },
    ],
)
@pytest.mark.parametrize(
    (
        "tilt_config",
        "saved_state",
        "saved_extra_data",
        "initial_state",
        "initial_attributes",
        "final_state",
        "final_attributes",
    ),
    [
        (
            {},
            CoverState.OPEN,
            {
                "current_cover_position": 10,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": False,
                "open_tilt_position": None,
                "closed_tilt_positions": None,
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            CoverState.OPEN,
            {
                "current_position": 10,
                "current_tilt_position": 10,
            },
            CoverState.OPEN,
            {},
        ),
        (
            {},
            CoverState.OPEN,
            {
                "current_cover_position": 10,
                "current_cover_tilt_position": 10,
                "is_opening": True,
                "is_closing": False,
                "open_tilt_position": None,
                "closed_tilt_positions": None,
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            # Without a state template the motion is not restored
            CoverState.OPEN,
            {
                "current_position": 10,
                "current_tilt_position": 10,
            },
            CoverState.OPEN,
            {},
        ),
        (
            {},
            CoverState.OPEN,
            {
                "current_cover_position": 10,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": True,
                "open_tilt_position": None,
                "closed_tilt_positions": None,
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            # Without a state template the motion is not restored
            CoverState.OPEN,
            {
                "current_position": 10,
                "current_tilt_position": 10,
            },
            CoverState.OPEN,
            {},
        ),
        (
            {},
            CoverState.OPEN,
            {
                "current_cover_position": 0,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": False,
                "open_tilt_position": None,
                "closed_tilt_positions": None,
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            CoverState.CLOSED,
            {
                "current_position": 0,
                "current_tilt_position": 10,
            },
            CoverState.OPEN,
            {},
        ),
        (
            # Missing Key
            {},
            CoverState.OPEN,
            {
                "current_cover_position": 0,
                "current_cover_tilt_position": 10,
                "is_closing": False,
                "open_tilt_position": None,
                "closed_tilt_positions": None,
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            STATE_UNKNOWN,
            {
                "current_position": None,
                "current_tilt_position": None,
            },
            CoverState.OPEN,
            {},
        ),
        (
            # Missing tilt capability keys
            {},
            CoverState.OPEN,
            {
                "current_cover_position": 0,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": False,
            },
            CoverState.CLOSED,
            {
                "current_position": 0,
                "current_tilt_position": 10,
            },
            CoverState.OPEN,
            {},
        ),
        (
            {},
            STATE_UNAVAILABLE,
            {
                "current_cover_position": 0,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": False,
                "open_tilt_position": None,
                "closed_tilt_positions": None,
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            STATE_UNKNOWN,
            {
                "current_position": None,
                "current_tilt_position": None,
            },
            CoverState.OPEN,
            {},
        ),
        (
            {},
            STATE_UNKNOWN,
            {
                "current_cover_position": 0,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": False,
                "open_tilt_position": None,
                "closed_tilt_positions": None,
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            STATE_UNKNOWN,
            {
                "current_position": None,
                "current_tilt_position": None,
            },
            CoverState.OPEN,
            {},
        ),
        pytest.param(
            TILT_CAPABILITIES_FROM_POSITION,
            CoverState.OPEN,
            {
                "current_cover_position": 10,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": False,
                "open_tilt_position": 50,
                "closed_tilt_positions": [0, 100],
                "tilt_start_angle": -90,
                "tilt_end_angle": 90,
            },
            CoverState.OPEN,
            {
                "current_position": 10,
                "current_tilt_position": 10,
                "open_tilt_position": 50,
                "closed_tilt_positions": [0, 100],
                "tilt_start_angle": -90,
                "tilt_end_angle": 90,
            },
            CoverState.OPEN,
            {
                "open_tilt_position": 40,
                "closed_tilt_positions": [0, 100],
                "tilt_start_angle": -60,
                "tilt_end_angle": 90,
            },
            id="tilt_capability_templates",
        ),
        pytest.param(
            {
                "open_tilt_position": "50",
                "closed_tilt_positions": "{{ [0, 100] }}",
            },
            CoverState.OPEN,
            {
                "current_cover_position": 10,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": False,
                "open_tilt_position": 50,
                "closed_tilt_positions": [0, 100],
                "tilt_start_angle": -90,
                "tilt_end_angle": 90,
            },
            CoverState.OPEN,
            {
                "current_position": 10,
                "current_tilt_position": 10,
                "open_tilt_position": 50,
                "closed_tilt_positions": [0, 100],
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            CoverState.OPEN,
            {
                "open_tilt_position": 50,
                "closed_tilt_positions": [0, 100],
            },
            id="tilt_capability_static_value",
        ),
        pytest.param(
            {},
            CoverState.OPEN,
            {
                "current_cover_position": 10,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": False,
                "open_tilt_position": 50,
                "closed_tilt_positions": [0, 100],
                "tilt_start_angle": -90,
                "tilt_end_angle": 90,
            },
            CoverState.OPEN,
            {
                "current_position": 10,
                "current_tilt_position": 10,
                "open_tilt_position": 100,
                "closed_tilt_positions": [0],
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            CoverState.OPEN,
            DEFAULT_TILT_CAPABILITIES,
            id="tilt_capability_options_removed",
        ),
        pytest.param(
            {
                "closed_tilt_positions": TILT_CAPABILITIES_FROM_POSITION[
                    "closed_tilt_positions"
                ]
            },
            CoverState.OPEN,
            {
                "current_cover_position": 10,
                "current_cover_tilt_position": 10,
                "is_opening": False,
                "is_closing": False,
                "open_tilt_position": 50,
                "closed_tilt_positions": [0, 100],
                "tilt_start_angle": None,
                "tilt_end_angle": None,
            },
            CoverState.OPEN,
            {
                "current_position": 10,
                "current_tilt_position": 10,
                "open_tilt_position": 100,
                "closed_tilt_positions": [0],
            },
            CoverState.OPEN,
            DEFAULT_TILT_CAPABILITIES,
            id="tilt_capability_conflict",
        ),
    ],
)
async def test_restore_state(
    hass: HomeAssistant,
    config: ConfigType,
    style: ConfigurationStyle,
    tilt_config: ConfigType,
    saved_state: CoverState | str,
    saved_extra_data: dict | None,
    initial_state: CoverState | str,
    initial_attributes: ConfigType,
    final_state: CoverState | str,
    final_attributes: ConfigType,
) -> None:
    """Test restoring trigger template weather."""

    restored_attributes = {  # These should be ignored
        "current_position": 5,
        "current_tilt_position": 5,
    }

    setup_mock_template_entity_restore_state(
        hass,
        TEST_COVER,
        saved_state,
        saved_extra_data=saved_extra_data,
        saved_attributes=restored_attributes,
    )

    await setup_restore_template_entity(
        hass,
        TEST_COVER,
        style,
        {**config, **tilt_config},
        "states('sensor.test_position') | float(0) > 50",
    )

    assert_state_and_attributes(
        hass,
        TEST_COVER,
        initial_state,
        initial_attributes,
    )

    await hass.async_start()
    await hass.async_block_till_done()

    await async_trigger(
        hass,
        "sensor.test_position",
        "75",
        {
            "open_tilt_position": 40,
            "closed_tilt_positions": [0, 100],
            "tilt_start_angle": -60,
            "tilt_end_angle": 90,
        },
    )
    await async_trigger(hass, "sensor.test_tilt_position", "75")

    assert_state_and_attributes(
        hass,
        TEST_COVER,
        final_state,
        {"current_position": 75, "current_tilt_position": 75, **final_attributes},
    )


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    ("action", "config"),
    [
        ("open_cover", {"close_cover": []}),
        ("close_cover", {"open_cover": []}),
        ("set_cover_position", COVER_ACTIONS),
        ("stop_cover", COVER_ACTIONS),
        ("set_cover_tilt_position", COVER_ACTIONS),
    ],
)
async def test_invalid_yaml_actions_do_not_create_entities(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    action: str,
    config: ConfigType,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test invalid yaml actions do not create entities."""
    await assert_invalid_yaml_actions_do_not_create_entities(
        hass, TEST_COVER, style, config, action, caplog
    )


@pytest.mark.parametrize(
    ("action", "config"),
    [
        ("open_cover", {"close_cover": []}),
        ("close_cover", {"open_cover": []}),
        ("set_cover_position", COVER_ACTIONS),
        ("stop_cover", COVER_ACTIONS),
        ("set_cover_tilt_position", COVER_ACTIONS),
    ],
)
async def test_invalid_config_entry_actions_do_not_create_entities(
    hass: HomeAssistant,
    action: str,
    config: ConfigType,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test invalid config entry actions do not create entities."""
    await assert_invalid_config_entry_actions_do_not_create_entities(
        hass, TEST_COVER, config, action, caplog
    )


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_extra_template_attributes(
    hass: HomeAssistant, style: ConfigurationStyle
) -> None:
    """Test extra attributes."""
    await assert_extra_template_attributes(
        hass, TEST_COVER, style, {"state": "{{ 'open' }}", **COVER_ACTIONS}
    )


@pytest.mark.parametrize(
    "attribute",
    [
        *chain(CoverEntityCapabilityAttribute, CoverEntityStateAttribute),
        "device_class",
    ],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_blocked_template_attributes(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    attribute: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test blocked extra attributes."""
    await setup_entity(
        hass,
        TEST_COVER,
        style,
        0,
        {
            "state": "{{ 'open' }}",
            **COVER_ACTIONS,
            "attributes": {str(attribute): "{{ 'does not matter' }}"},
        },
    )
    assert (
        f"Unsupported attribute(s) found for {DEFAULT_NAME}: {attribute}" in caplog.text
    )


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_attributes_template(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test attributes as a single template."""
    await assert_attributes_template(
        hass,
        TEST_COVER,
        style,
        {
            "state": "{{ 'open' }}",
            **COVER_ACTIONS,
        },
        caplog,
    )


@pytest.mark.parametrize(
    "attribute",
    [
        *chain(CoverEntityCapabilityAttribute, CoverEntityStateAttribute),
        "device_class",
    ],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_attributes_template_with_blocked_attributes(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    attribute: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test blocked attributes for a single attributes template."""
    await setup_entity(
        hass,
        TEST_COVER,
        style,
        1,
        {
            "state": "{{ 'open' }}",
            **COVER_ACTIONS,
            "attributes": f"{{{{ dict({attribute}='does not matter') }}}}",
        },
    )

    await async_trigger(hass, "sensor.test_extra_attributes", "anything")

    error = f"Unsupported attribute(s) found for {TEST_COVER.entity_id}: {attribute}"
    assert error in caplog.text


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_deprecated_missing_actions_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    style: ConfigurationStyle,
) -> None:
    """Test a repair is created for tilt without its action."""
    await setup_entity(
        hass, TEST_COVER, style, 1, COVER_ACTIONS, extra_config={"tilt": "{{ 50 }}"}
    )
    assert_deprecated_missing_actions_issue(
        issue_registry,
        COVER_REQUIRED_ACTIONS_OPTIONS,
        TEST_COVER,
        "- `tilt` requires `set_cover_tilt_position`",
    )


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_no_deprecated_missing_actions_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    style: ConfigurationStyle,
) -> None:
    """Test no repair is created when tilt has its action."""
    await setup_entity(
        hass,
        TEST_COVER,
        style,
        1,
        {**COVER_ACTIONS, **SET_COVER_TILT_POSITION},
        extra_config={"tilt": "{{ 50 }}"},
    )
    assert (
        get_issues_with_prefix(
            issue_registry, COVER_REQUIRED_ACTIONS_OPTIONS.translation_key
        )
        == []
    )
