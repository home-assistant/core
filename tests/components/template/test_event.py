"""The tests for the Template event platform."""

from enum import StrEnum
from itertools import chain
from typing import Any

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntityPlatform,
    mock_restore_cache,
)
from pytest_homeassistant.plugins import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import event, template
from homeassistant.components.template.const import (
    CONF_ATTRIBUTES,
    CONF_PICTURE,
    EVENT_DEPRECATED_ATTRIBUTES,
)
from homeassistant.components.template.coordinator import TriggerUpdateCoordinator
from homeassistant.components.template.event import (
    CONF_EVENT_TYPE,
    CONF_EVENT_TYPES,
    EventEntityCapabilityAttribute,
    EventEntityStateAttribute,
    TriggerEventEntity,
)
from homeassistant.const import (
    CONF_ICON,
    CONF_NAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.template import Template

from .conftest import (
    RESTORE_STATE_SAVED_ATTRIBUTES,
    RESTORE_STATE_UPDATED_ATTRIBUTES,
    ConfigurationStyle,
    TemplatePlatformSetup,
    assert_attributes_template,
    assert_state_and_attributes,
    async_get_flow_preview_state,
    async_trigger,
    get_issues_with_prefix,
    make_test_trigger,
    setup_and_test_nested_unique_id,
    setup_and_test_unique_id,
    setup_entity,
    setup_mock_template_entity_restore_state,
    setup_restore_template_entity,
)

TEST_STATE_ENTITY_ID = "sensor.test_state"
TEST_ATTRIBUTE_ENTITY_ID = "sensor.test_attribute"
TEST_EVENT = TemplatePlatformSetup(
    event.DOMAIN,
    "template_event",
    make_test_trigger(TEST_STATE_ENTITY_ID, TEST_ATTRIBUTE_ENTITY_ID),
)

TEST_EVENT_TYPES_TEMPLATE = "{{ ['single', 'double', 'hold'] }}"
TEST_EVENT_TYPE_TEMPLATE = "{{ 'single' }}"

TEST_EVENT_CONFIG = {
    "event_types": TEST_EVENT_TYPES_TEMPLATE,
    "event_type": TEST_EVENT_TYPE_TEMPLATE,
}
TEST_FROZEN_INPUT = "2024-07-09 00:00:00+00:00"
TEST_FROZEN_STATE = "2024-07-09T00:00:00.000+00:00"


@pytest.fixture
async def setup_base_event(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    config: dict[str, Any],
) -> None:
    """Do setup of event integration."""
    await setup_entity(hass, TEST_EVENT, style, count, config)


@pytest.fixture
async def setup_event(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    event_type_template: str,
    event_types_template: str,
    extra_config: dict[str, Any] | None,
) -> None:
    """Do setup of event integration."""
    await setup_entity(
        hass,
        TEST_EVENT,
        style,
        count,
        {
            "event_type": event_type_template,
            "event_types": event_types_template,
        },
        extra_config=extra_config,
    )


@pytest.fixture
async def setup_single_attribute_state_event(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    event_type_template: str,
    event_types_template: str,
    attribute: str,
    attribute_template: str,
) -> None:
    """Do setup of event integration testing a single attribute."""
    await setup_entity(
        hass,
        TEST_EVENT,
        style,
        count,
        {
            "event_type": event_type_template,
            "event_types": event_types_template,
        },
        extra_config={attribute: attribute_template}
        if attribute and attribute_template
        else {},
    )


@pytest.mark.freeze_time(TEST_FROZEN_INPUT)
async def test_setup_config_entry(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the config flow."""

    await async_trigger(
        hass,
        TEST_STATE_ENTITY_ID,
        "single",
        {},
    )

    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": TEST_EVENT.object_id,
            **TEST_EVENT_CONFIG,
            "template_type": event.DOMAIN,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_EVENT.entity_id)
    assert state is not None
    assert state == snapshot


@pytest.mark.freeze_time(TEST_FROZEN_INPUT)
async def test_doorbell_with_ring_event_type_in_template(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a templated doorbell entity with 'ring' does not log a warning.

    event_types is resolved asynchronously by the template after the entity
    is added to hass, so the warning must not be based on its not-yet-rendered
    initial value.
    """

    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": TEST_EVENT.object_id,
            "device_class": "doorbell",
            "event_type": "{{ 'ring' }}",
            "event_types": "{{ ['ring', 'rung'] }}",
            "template_type": event.DOMAIN,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    assert "does not support the 'ring' event type" not in caplog.text


@pytest.mark.freeze_time(TEST_FROZEN_INPUT)
async def test_doorbell_with_resolved_empty_event_types_in_template(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a templated doorbell entity whose event_types resolves to [] warns.

    An empty list is a legitimate, fully-rendered result (see
    test_event_types_template), not a sign that the template hasn't rendered
    yet, so it must still be checked for the 'ring' event type.
    """

    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": TEST_EVENT.object_id,
            "device_class": "doorbell",
            "event_type": "{{ 'ring' }}",
            "event_types": "{{ [] }}",
            "template_type": event.DOMAIN,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    assert "does not support the 'ring' event type" in caplog.text


@pytest.mark.freeze_time(TEST_FROZEN_INPUT)
@pytest.mark.parametrize(
    ("event_types_template", "expect_warning"),
    [
        ("{{ ['ring', 'rung'] }}", False),
        ("{{ [] }}", True),
    ],
)
async def test_doorbell_event_types_cold_start(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    event_types_template: str,
    expect_warning: bool,
) -> None:
    """Test the doorbell check across a real cold start.

    On a real Home Assistant startup, entities are added (and their initial
    state is written) before EVENT_HOMEASSISTANT_START fires, so templates
    like event_types are not rendered yet at that first write. That must not
    be mistaken for event_types having resolved to [].
    """
    hass.set_state(CoreState.not_running)

    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": TEST_EVENT.object_id,
            "device_class": "doorbell",
            "event_type": "{{ 'ring' }}",
            "event_types": event_types_template,
            "template_type": event.DOMAIN,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    assert "does not support the 'ring' event type" not in caplog.text

    await hass.async_start()
    await hass.async_block_till_done()

    assert ("does not support the 'ring' event type" in caplog.text) == expect_warning


@pytest.mark.freeze_time(TEST_FROZEN_INPUT)
async def test_device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test for device for Template."""

    device_config_entry = MockConfigEntry()
    device_config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=device_config_entry.entry_id,
        identifiers={("test", "identifier_test")},
        connections={("mac", "30:31:32:33:34:35")},
    )
    await hass.async_block_till_done()
    assert device_entry is not None
    assert device_entry.id is not None

    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": "My template",
            "event_type": TEST_EVENT_TYPE_TEMPLATE,
            "event_types": TEST_EVENT_TYPES_TEMPLATE,
            "template_type": "event",
            "device_id": device_entry.id,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    template_entity = entity_registry.async_get("event.mock_title_my_template")
    assert template_entity is not None
    assert template_entity.device_id == device_entry.id


@pytest.mark.parametrize(
    ("count", "event_types_template", "extra_config"),
    [(1, TEST_EVENT_TYPES_TEMPLATE, None)],
)
@pytest.mark.parametrize(
    ("style", "expected_state"),
    [
        (ConfigurationStyle.MODERN, STATE_UNKNOWN),
        (ConfigurationStyle.TRIGGER, STATE_UNKNOWN),
    ],
)
@pytest.mark.parametrize("event_type_template", ["{{states.test['big.fat...']}}"])
@pytest.mark.usefixtures("setup_event")
async def test_event_type_syntax_error(
    hass: HomeAssistant,
    expected_state: str,
) -> None:
    """Test template event_type with render error."""
    state = hass.states.get(TEST_EVENT.entity_id)
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("count", "event_type_template", "event_types_template", "extra_config"),
    [(1, "{{ states('sensor.test_state') }}", TEST_EVENT_TYPES_TEMPLATE, None)],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ("single", "single"),
        ("double", "double"),
        ("hold", "hold"),
    ],
)
@pytest.mark.usefixtures("setup_event")
async def test_event_type_template(
    hass: HomeAssistant,
    event: str,
    expected: str,
) -> None:
    """Test template event_type."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, event)

    state = hass.states.get(TEST_EVENT.entity_id)
    assert state.attributes["event_type"] == expected


@pytest.mark.parametrize(
    ("count", "event_type_template", "event_types_template", "extra_config"),
    [(1, "{{ states('sensor.test_state') }}", TEST_EVENT_TYPES_TEMPLATE, None)],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_event")
@pytest.mark.freeze_time(TEST_FROZEN_INPUT)
async def test_event_type_template_updates(
    hass: HomeAssistant,
) -> None:
    """Test template event_type updates."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "single")

    state = hass.states.get(TEST_EVENT.entity_id)
    single_triggered = state.state
    assert state.attributes["event_type"] == "single"

    await async_trigger(hass, TEST_STATE_ENTITY_ID, "double")

    state = hass.states.get(TEST_EVENT.entity_id)
    # Each event advances the timestamp; events within the same millisecond are
    # bumped so every one stays a distinct state change.
    double_triggered = state.state
    assert double_triggered > single_triggered
    assert state.attributes["event_type"] == "double"

    await async_trigger(hass, TEST_STATE_ENTITY_ID, "hold")

    state = hass.states.get(TEST_EVENT.entity_id)
    assert state.state > double_triggered
    assert state.attributes["event_type"] == "hold"


@pytest.mark.parametrize(
    ("count", "event_types_template", "extra_config"),
    [(1, TEST_EVENT_TYPES_TEMPLATE, None)],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    "event_type_template",
    [
        "{{ None }}",
        "{{ 7 }}",
        "{{ 'unknown' }}",
        "{{ 'tripple_double' }}",
    ],
)
@pytest.mark.usefixtures("setup_event")
async def test_event_type_invalid(
    hass: HomeAssistant,
) -> None:
    """Test template event_type."""
    state = hass.states.get(TEST_EVENT.entity_id)
    assert state.state == STATE_UNKNOWN
    assert state.attributes["event_type"] is None


@pytest.mark.parametrize(
    ("count", "event_type_template", "event_types_template"),
    [(1, "{{ states('sensor.test_state') }}", TEST_EVENT_TYPES_TEMPLATE)],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("attribute", "attribute_template", "key", "expected"),
    [
        (
            "picture",
            "{% if is_state('sensor.test_state', 'double') %}something{% endif %}",
            EntityStateAttribute.ENTITY_PICTURE,
            "something",
        ),
        (
            "icon",
            "{% if is_state('sensor.test_state', 'double') %}mdi:something{% endif %}",
            EntityStateAttribute.ICON,
            "mdi:something",
        ),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_state_event")
async def test_entity_picture_and_icon_templates(
    hass: HomeAssistant, key: str, expected: str
) -> None:
    """Test picture and icon template."""
    state = await async_trigger(hass, TEST_STATE_ENTITY_ID, "single")

    state = hass.states.get(TEST_EVENT.entity_id)
    assert state.attributes.get(key) in ("", None)

    state = await async_trigger(hass, TEST_STATE_ENTITY_ID, "double")

    state = hass.states.get(TEST_EVENT.entity_id)

    assert state.attributes[key] == expected


@pytest.mark.parametrize(
    ("count", "event_type_template", "extra_config"),
    [(1, "{{ None }}", None)],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    ("event_types_template", "expected"),
    [
        (
            "{{ ['Strobe color', 'Police', 'Christmas', 'RGB', 'Random Loop'] }}",
            ["Strobe color", "Police", "Christmas", "RGB", "Random Loop"],
        ),
        (
            "{{ ['Police', 'RGB', 'Random Loop'] }}",
            ["Police", "RGB", "Random Loop"],
        ),
        ("{{ [] }}", []),
        ("{{ '[]' }}", []),
        ("{{ 124 }}", []),
        ("{{ '124' }}", []),
        ("{{ none }}", []),
        ("", []),
    ],
)
@pytest.mark.usefixtures("setup_event")
async def test_event_types_template(hass: HomeAssistant, expected: str) -> None:
    """Test template event_types."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "anything")

    state = hass.states.get(TEST_EVENT.entity_id)
    assert state.attributes["event_types"] == expected


@pytest.mark.parametrize(
    ("count", "event_type_template", "event_types_template", "extra_config"),
    [
        (
            1,
            "{{ states('sensor.test_state') }}",
            "{{ state_attr('sensor.test_state', 'options') or ['unknown'] }}",
            None,
        )
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_event")
@pytest.mark.freeze_time(TEST_FROZEN_INPUT)
async def test_event_types_template_updates(hass: HomeAssistant) -> None:
    """Test template event_type update with entity."""
    await async_trigger(
        hass, TEST_STATE_ENTITY_ID, "single", {"options": ["single", "double", "hold"]}
    )
    await hass.async_block_till_done()

    state = hass.states.get(TEST_EVENT.entity_id)
    first_triggered = state.state
    assert state.attributes["event_type"] == "single"
    assert state.attributes["event_types"] == ["single", "double", "hold"]

    await async_trigger(
        hass, TEST_STATE_ENTITY_ID, "double", {"options": ["double", "hold"]}
    )
    await hass.async_block_till_done()

    state = hass.states.get(TEST_EVENT.entity_id)
    # A second event fired, so its timestamp strictly increases (events within
    # the same millisecond are bumped so each stays a distinct state change).
    assert state.state > first_triggered
    assert state.attributes["event_type"] == "double"
    assert state.attributes["event_types"] == ["double", "hold"]


@pytest.mark.parametrize(
    (
        "count",
        "event_type_template",
        "event_types_template",
        "attribute",
        "attribute_template",
    ),
    [
        (
            1,
            "{{ states('sensor.test_state') }}",
            TEST_EVENT_TYPES_TEMPLATE,
            "availability",
            "{{ states('sensor.test_state') in ['single', 'double', 'hold'] }}",
        )
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_single_attribute_state_event")
async def test_available_template_with_entities(hass: HomeAssistant) -> None:
    """Test availability templates with values from other entities."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "single")

    state = hass.states.get(TEST_EVENT.entity_id)
    assert state.state != STATE_UNAVAILABLE
    assert state.attributes["event_type"] == "single"

    await async_trigger(hass, TEST_STATE_ENTITY_ID, "triple")

    state = hass.states.get(TEST_EVENT.entity_id)
    assert state.state == STATE_UNAVAILABLE
    assert "event_type" not in state.attributes


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    "config",
    [
        {
            "event_type": "{{ states('sensor.test_state') }}",
            "event_types": TEST_EVENT_TYPES_TEMPLATE,
            "attributes": {
                "plus_one": "{{ states('sensor.test_attribute') | int(0) + 1 }}",
                "plus_two": "{{ states('sensor.test_attribute') | int(0) + 2 }}",
            },
        },
    ],
)
async def test_restore_state(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    config: dict,
) -> None:
    """Test restoring template event entities."""

    # Ensure the initial state is None so that restore data is honored
    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    restored_attributes = {
        "plus_one": 55,
    }
    setup_mock_template_entity_restore_state(
        hass,
        TEST_EVENT,
        "2021-01-01T23:59:59.123+00:00",
        saved_extra_data={
            "last_event_type": "hold",
            "last_event_attributes": restored_attributes,
        },
        saved_attributes=restored_attributes,
    )
    await setup_restore_template_entity(
        hass, TEST_EVENT, style, config, "is_state('sensor.test_attribute', '2')"
    )

    test_state = "2021-01-01T23:59:59.123+00:00"
    state = assert_state_and_attributes(
        hass,
        TEST_EVENT,
        test_state,
        {**restored_attributes, **RESTORE_STATE_SAVED_ATTRIBUTES},
    )
    assert "plus_two" not in state.attributes

    await hass.async_start()
    await hass.async_block_till_done()

    await async_trigger(hass, TEST_STATE_ENTITY_ID, "double")
    await async_trigger(hass, TEST_ATTRIBUTE_ENTITY_ID, 2)

    state = assert_state_and_attributes(
        hass,
        TEST_EVENT,
        expected_attributes={
            "plus_one": 3,
            "plus_two": 4,
            "event_type": "double",
            "event_types": ["single", "double", "hold"],
            **RESTORE_STATE_UPDATED_ATTRIBUTES,
        },
    )
    assert state.state != test_state


def _make_trigger_event_entity(hass: HomeAssistant) -> TriggerEventEntity:
    """Create a trigger event entity that renders fresh attributes."""
    # Static name, icon and picture are never restored, so use real templates
    config = {
        CONF_NAME: Template("{{ 'fresh_name' }}", hass),
        CONF_ICON: Template("{{ 'mdi:fresh' }}", hass),
        CONF_PICTURE: Template("{{ '/local/fresh.png' }}", hass),
        CONF_EVENT_TYPE: Template("fresh", hass),
        CONF_EVENT_TYPES: Template("{{ ['fresh'] }}", hass),
        CONF_ATTRIBUTES: {"attr": Template("fresh_attr", hass)},
    }
    coordinator = TriggerUpdateCoordinator(hass, {})
    entity = TriggerEventEntity(hass, coordinator, config)
    entity.entity_id = "event.test"
    entity.platform = MockEntityPlatform(hass)
    return entity


def _mock_stale_restore_cache(hass: HomeAssistant) -> None:
    """Prime the restore cache with stale attributes for the test entity."""
    mock_restore_cache(
        hass,
        (
            State(
                "event.test",
                "2021-01-01T00:00:00+00:00",
                {
                    EntityStateAttribute.FRIENDLY_NAME: "stale_name",
                    EntityStateAttribute.ICON: "mdi:stale",
                    EntityStateAttribute.ENTITY_PICTURE: "/local/stale.png",
                    "attr": "stale_attr",
                },
            ),
        ),
    )


async def test_trigger_restore_does_not_clobber_rendered_attributes(
    hass: HomeAssistant,
) -> None:
    """A trigger that already fired must win over restored state.

    Regression test for the race where the trigger fires (populating the
    coordinator) before the entity is added to hass. ``_process_data`` renders
    fresh attributes which restore would otherwise overwrite with stale values.
    """
    entity = _make_trigger_event_entity(hass)
    # Simulate the trigger having already fired before the entity is added.
    entity.coordinator._execute_update({})
    assert entity.coordinator.data is not None

    _mock_stale_restore_cache(hass)

    await entity.async_added_to_hass()
    await hass.async_block_till_done()

    # The freshly rendered values must win over the stale restored ones.
    assert entity.name == "fresh_name"
    assert entity.icon == "mdi:fresh"
    assert entity.entity_picture == "/local/fresh.png"
    assert entity.extra_state_attributes == {"attr": "fresh_attr"}


async def test_trigger_restores_when_not_yet_triggered(
    hass: HomeAssistant,
) -> None:
    """When the trigger has not fired, restored attributes are applied."""
    entity = _make_trigger_event_entity(hass)
    assert entity.coordinator.data is None

    _mock_stale_restore_cache(hass)

    await entity.async_added_to_hass()
    await hass.async_block_till_done()

    # No fresh data yet, so the restored values are surfaced.
    assert entity.name == "stale_name"
    assert entity.icon == "mdi:stale"
    assert entity.entity_picture == "/local/stale.png"
    assert entity.extra_state_attributes == {"attr": "stale_attr"}


@pytest.mark.parametrize(
    (
        "count",
        "event_type_template",
        "event_types_template",
        "attribute",
        "attribute_template",
    ),
    [
        (
            1,
            TEST_EVENT_TYPE_TEMPLATE,
            TEST_EVENT_TYPES_TEMPLATE,
            "availability",
            "{{ x - 12 }}",
        )
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_single_attribute_state_event")
async def test_invalid_availability_template_keeps_component_available(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    caplog_setup_text,
) -> None:
    """Test that an invalid availability keeps the device available."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "anything")

    assert hass.states.get(TEST_EVENT.entity_id).state != STATE_UNAVAILABLE

    error = "UndefinedError: 'x' is undefined"
    assert error in caplog_setup_text or error in caplog.text


@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
async def test_unique_id(hass: HomeAssistant, style: ConfigurationStyle) -> None:
    """Test unique_id option only creates one event per id."""
    await setup_and_test_unique_id(hass, TEST_EVENT, style, TEST_EVENT_CONFIG)


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_nested_unique_id(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a template unique_id propagates to event unique_ids."""
    await setup_and_test_nested_unique_id(
        hass, TEST_EVENT, style, entity_registry, TEST_EVENT_CONFIG
    )


@pytest.mark.freeze_time(TEST_FROZEN_INPUT)
async def test_flow_preview(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the config flow preview."""

    state = await async_get_flow_preview_state(
        hass,
        hass_ws_client,
        event.DOMAIN,
        {"name": "My template", **TEST_EVENT_CONFIG},
    )

    assert state["state"] == TEST_FROZEN_STATE
    assert state["attributes"]["event_type"] == "single"
    assert state["attributes"]["event_types"] == ["single", "double", "hold"]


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
        TEST_EVENT,
        style,
        TEST_EVENT_CONFIG,
        caplog,
    )


@pytest.mark.parametrize(
    "attribute",
    [
        attribute
        for attribute in chain(
            EventEntityCapabilityAttribute, EventEntityStateAttribute
        )
        if attribute is not EventEntityStateAttribute.PRESS_COUNT
    ],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_attributes_template_with_blocked_attributes(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    attribute: StrEnum,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test blocked attributes for a single attributes template."""
    await setup_entity(
        hass,
        TEST_EVENT,
        style,
        1,
        {
            **TEST_EVENT_CONFIG,
            "attributes": f"{{{{ dict({attribute}='does not matter') }}}}",
        },
    )

    await async_trigger(hass, "sensor.test_extra_attributes", "anything")

    error = f"Unsupported attribute(s) found for {TEST_EVENT.entity_id}: {attribute}"
    assert error in caplog.text


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_attributes_template_with_press_count(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the press count is allowed in the attributes template."""
    await setup_entity(
        hass,
        TEST_EVENT,
        style,
        1,
        {
            **TEST_EVENT_CONFIG,
            "attributes": "{{ dict(press_count=2, source='remote') }}",
        },
    )

    await async_trigger(hass, "sensor.test_extra_attributes", "anything")

    assert "Unsupported attribute(s)" not in caplog.text
    state = hass.states.get(TEST_EVENT.entity_id)
    assert state.attributes[EventEntityStateAttribute.PRESS_COUNT] == 2
    assert state.attributes["source"] == "remote"


def get_deprecated_attributes_issues(
    issue_registry: ir.IssueRegistry,
) -> list[ir.IssueEntry]:
    """Return the deprecated attributes issues."""
    return get_issues_with_prefix(
        issue_registry, EVENT_DEPRECATED_ATTRIBUTES.translation_key
    )


@pytest.mark.parametrize(
    ("count", "config", "options"),
    [
        pytest.param(
            1,
            {**TEST_EVENT_CONFIG, "attributes": {"device_class": "button"}},
            "- `attributes: device_class` → `device_class`",
            id="device_class",
        ),
        pytest.param(
            1,
            {
                **TEST_EVENT_CONFIG,
                "attributes": {"event_type": TEST_EVENT_TYPE_TEMPLATE},
            },
            "- `attributes: event_type` → `event_type`",
            id="event_type",
        ),
        pytest.param(
            1,
            {
                **TEST_EVENT_CONFIG,
                "attributes": {"event_types": TEST_EVENT_TYPES_TEMPLATE},
            },
            "- `attributes: event_types` → `event_types`",
            id="event_types",
        ),
        pytest.param(
            1,
            {
                **TEST_EVENT_CONFIG,
                "attributes": {
                    "event_type": TEST_EVENT_TYPE_TEMPLATE,
                    "event_types": TEST_EVENT_TYPES_TEMPLATE,
                },
            },
            "- `attributes: event_type` → `event_type`\n- `attributes: event_types` → `event_types`",
            id="event_type_and_event_types",
        ),
    ],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.usefixtures("setup_base_event")
async def test_deprecated_attributes_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, options: str
) -> None:
    """Test a repair issue is created for attributes that have a dedicated option."""
    issues = get_deprecated_attributes_issues(issue_registry)
    assert len(issues) == 1
    assert issues[0].breaks_in_ha_version == "2027.6.0"
    assert issues[0].is_fixable is False
    assert issues[0].severity == ir.IssueSeverity.WARNING
    assert issues[0].learn_more_url == (
        "https://www.home-assistant.io/integrations/template/#event"
    )
    assert issues[0].translation_key == EVENT_DEPRECATED_ATTRIBUTES.translation_key
    assert issues[0].translation_placeholders == {
        "identifier": f"name: {TEST_EVENT.object_id}",
        "options": options,
    }


@pytest.mark.parametrize(
    ("count", "config"),
    [
        pytest.param(
            1,
            {**TEST_EVENT_CONFIG, "attributes": {"other": "{{ 1 }}"}},
            id="dedicated_option",
        ),
        pytest.param(
            1,
            {**TEST_EVENT_CONFIG, "attributes": "{{ {'event_type': 'single'} }}"},
            id="attributes_template",
        ),
    ],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.usefixtures("setup_base_event")
async def test_no_deprecated_attributes_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test no repair issue is created for dedicated options or allowed attributes."""
    assert get_deprecated_attributes_issues(issue_registry) == []
