"""The tests for the Template Binary sensor platform."""

import asyncio
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
import logging
from typing import Any
from unittest.mock import Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant import config_entries, setup
from homeassistant.components import binary_sensor, template
from homeassistant.components.config import entity_registry as entity_registry_config
from homeassistant.components.template.const import (
    BINARY_SENSOR_DEPRECATED_ATTRIBUTES,
    DATA_LINKED_ENTITIES,
)
from homeassistant.components.template.entity import AbstractTemplateEntity
from homeassistant.const import (
    EVENT_HOMEASSISTANT_START,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import Context, CoreState, HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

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

_BEER_TRIGGER_VALUE_TEMPLATE = (
    "{% if trigger.event.data.beer < 0 %}"
    "{{ 1 / 0 == 10 }}"
    "{% elif trigger.event.data.beer == 0 %}"
    "{{ None }}"
    "{% else %}"
    "{{ trigger.event.data.beer == 2 }}"
    "{% endif %}"
)


TEST_STATE_ENTITY_ID = "sensor.test_state"
TEST_ATTRIBUTE_ENTITY_ID = "sensor.test_attribute"
TEST_AVAILABILITY_ENTITY_ID = "binary_sensor.test_availability"

TEST_BINARY_SENSOR = TemplatePlatformSetup(
    binary_sensor.DOMAIN,
    "test_binary_sensor",
    make_test_trigger(
        TEST_STATE_ENTITY_ID,
        TEST_ATTRIBUTE_ENTITY_ID,
        TEST_AVAILABILITY_ENTITY_ID,
    ),
)


@pytest.fixture
async def setup_binary_sensor(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    state_template: str,
    extra_config: dict[str, Any],
) -> None:
    """Do setup of binary sensor integration."""
    await setup_entity(
        hass, TEST_BINARY_SENSOR, style, count, extra_config, state_template
    )


@pytest.fixture
async def setup_single_attribute_binary_sensor(
    hass: HomeAssistant,
    count: int,
    style: ConfigurationStyle,
    attribute: str,
    attribute_value: str | dict,
    state_template: str,
    extra_config: dict,
) -> None:
    """Do setup of binary sensor integration testing a single attribute."""
    await setup_entity(
        hass,
        TEST_BINARY_SENSOR,
        style,
        count,
        {attribute: attribute_value} if attribute and attribute_value else {},
        state_template,
        extra_config,
    )


@pytest.mark.parametrize(
    ("count", "state_template", "extra_config"), [(1, "{{ True }}", {})]
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_setup_minimal(hass: HomeAssistant) -> None:
    """Test the setup."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state is not None
    assert state.name == TEST_BINARY_SENSOR.object_id
    assert state.state == STATE_ON
    assert state.attributes == {"friendly_name": TEST_BINARY_SENSOR.object_id}


@pytest.mark.parametrize(
    ("count", "state_template", "extra_config"),
    [
        (
            1,
            "{{ True }}",
            {
                "device_class": "motion",
            },
        )
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_setup(hass: HomeAssistant) -> None:
    """Test the setup."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state is not None
    assert state.name == TEST_BINARY_SENSOR.object_id
    assert state.state == STATE_ON
    assert state.attributes["device_class"] == "motion"


@pytest.mark.parametrize(
    "config_entry_extra_options",
    [
        {},
        {"device_class": "battery"},
    ],
)
async def test_setup_config_entry(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry_extra_options: dict[str, str],
) -> None:
    """Test the config flow."""
    state_template = (
        "{{ states('binary_sensor.one') == 'on' or "
        "   states('binary_sensor.two') == 'on' }}"
    )
    input_entities = ["one", "two"]
    input_states = {"one": "on", "two": "off"}
    template_type = binary_sensor.DOMAIN

    for input_entity in input_entities:
        await async_trigger(
            hass,
            f"{template_type}.{input_entity}",
            input_states[input_entity],
        )

    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": "My template",
            "state": state_template,
            "template_type": template_type,
        }
        | config_entry_extra_options,
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(f"{template_type}.my_template")
    assert state is not None
    assert state == snapshot


@pytest.mark.parametrize("count", [0])
@pytest.mark.parametrize(
    ("config", "domain"),
    [
        # Binary sensor missing mandatory config
        (
            {"template": {"binary_sensor": {}}},
            template.DOMAIN,
        ),
        # Binary sensor with invalid device class
        (
            {
                "template": {
                    "binary_sensor": {
                        "state": "{{ foo }}",
                        "device_class": "foobarnotreal",
                    }
                }
            },
            template.DOMAIN,
        ),
    ],
)
@pytest.mark.usefixtures("start_ha")
async def test_setup_invalid_sensors(hass: HomeAssistant, count: int) -> None:
    """Test setup with no sensors."""
    assert len(hass.states.async_entity_ids("binary_sensor")) == count


@pytest.mark.parametrize(
    ("state_template", "expected_result"),
    [
        ("{{ None }}", STATE_UNKNOWN),
        ("{{ True }}", STATE_ON),
        ("{{ False }}", STATE_OFF),
        ("{{ 1 }}", STATE_ON),
        (
            "{% if states('binary_sensor.three') in ('unknown','unavailable') %}"
            "{{ None }}"
            "{% else %}"
            "{{ states('binary_sensor.three') == 'off' }}"
            "{% endif %}",
            STATE_UNKNOWN,
        ),
        ("{{ 1 / 0 == 10 }}", STATE_UNAVAILABLE),
    ],
)
async def test_state(
    hass: HomeAssistant,
    state_template: str,
    expected_result: str,
) -> None:
    """Test the config flow."""
    await async_trigger(hass, "binary_sensor.one", "on")
    await async_trigger(hass, "binary_sensor.two", "off")
    await async_trigger(hass, "binary_sensor.three", "unknown")

    template_config_entry = MockConfigEntry(
        data={},
        domain=template.DOMAIN,
        options={
            "name": "My template",
            "state": state_template,
            "template_type": binary_sensor.DOMAIN,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.my_template")
    assert state is not None
    assert state.state == expected_result


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_value", "extra_config"),
    [
        (
            1,
            "{{ 1 == 1 }}",
            "{% if is_state('sensor.test_state', 'on') %}mdi:check{% endif %}",
            {},
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute", "initial_state"),
    [
        (ConfigurationStyle.MODERN, "icon", ""),
        (ConfigurationStyle.TRIGGER, "icon", None),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_icon_template(hass: HomeAssistant, initial_state: str | None) -> None:
    """Test icon template."""
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.attributes.get("icon") == initial_state

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.attributes["icon"] == "mdi:check"


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_value", "extra_config"),
    [
        (
            1,
            "{{ 1 == 1 }}",
            "{% if is_state('sensor.test_state', 'on') %}/local/sensor.png{% endif %}",
            {},
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute", "initial_state"),
    [
        (ConfigurationStyle.MODERN, "picture", ""),
        (ConfigurationStyle.TRIGGER, "picture", None),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_entity_picture_template(
    hass: HomeAssistant, initial_state: str | None
) -> None:
    """Test entity_picture template."""
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.attributes.get("entity_picture") == initial_state

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.attributes["entity_picture"] == "/local/sensor.png"


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_value", "extra_config"),
    [
        (
            1,
            "{{ True }}",
            {"test_attribute": "It {{ states.sensor.test_attribute.state }}."},
            {},
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute", "initial_value"),
    [
        (ConfigurationStyle.MODERN, "attributes", "It ."),
        (ConfigurationStyle.TRIGGER, "attributes", None),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_attribute_templates(
    hass: HomeAssistant, initial_value: str | None
) -> None:
    """Test attribute_templates template."""
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.attributes.get("test_attribute") == initial_value

    await async_trigger(hass, TEST_ATTRIBUTE_ENTITY_ID, "Works2")
    await async_trigger(hass, TEST_ATTRIBUTE_ENTITY_ID, "Works")

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.attributes["test_attribute"] == "It Works."


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_value", "extra_config"),
    [
        (
            1,
            "{{ states.sensor.test_state.state }}",
            {"test_attribute": "{{ states.binary_sensor.unknown.attributes.picture }}"},
            {},
        )
    ],
)
@pytest.mark.parametrize(
    ("style", "attribute"),
    [
        (ConfigurationStyle.MODERN, "attributes"),
        (ConfigurationStyle.TRIGGER, "attributes"),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_invalid_attribute_template(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    caplog_setup_text: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that errors are logged if rendering template fails."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)
    assert len(hass.states.async_all()) == 2
    text = (
        "Template variable error: 'None' has no attribute 'attributes' when rendering"
    )
    assert text in caplog_setup_text or text in caplog.text


@pytest.fixture
def setup_mock() -> Generator[Mock]:
    """Do setup of sensor mock."""
    with patch(
        "homeassistant.components.template.binary_sensor."
        "StateBinarySensorEntity._update_state"
    ) as _update_state:
        yield _update_state


@pytest.mark.parametrize(
    ("count", "state_template", "extra_config"),
    [
        (
            1,
            (
                "{% for state in states %}"
                "{% if state.entity_id == 'sensor.humidity' %}"
                "{{ state.entity_id }}={{ state.state }}"
                "{% endif %}"
                "{% endfor %}"
            ),
            {},
        )
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_match_all(hass: HomeAssistant, setup_mock: Mock) -> None:
    """Test template that is rerendered on any state lifecycle."""
    init_calls = len(setup_mock.mock_calls)

    await async_trigger(hass, TEST_STATE_ENTITY_ID, "update")
    assert len(setup_mock.mock_calls) == init_calls


@pytest.mark.parametrize(
    ("count", "state_template", "extra_config"),
    [
        (
            1,
            "{{ is_state('sensor.test_state', 'on') }}",
            {"device_class": "motion"},
        )
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_binary_sensor_state(hass: HomeAssistant) -> None:
    """Test the event."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_OFF)
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_OFF

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("count", "state_template", "extra_config", "attribute"),
    [
        (
            1,
            "{{ is_state('sensor.test_state', 'on') }}",
            {"device_class": "motion"},
            "delay_on",
        )
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.parametrize(
    "attribute_value",
    [
        5,
        "{{ dict(seconds=10 / 2) }}",
        '{{ dict(seconds=states("sensor.test_attribute") | int(0)) }}',
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_delay_on(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Test binary sensor template delay on."""
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_OFF)
    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_OFF

    await async_trigger(hass, TEST_ATTRIBUTE_ENTITY_ID, 5)
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_OFF

    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_ON

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_OFF)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_OFF

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_OFF

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_OFF)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_OFF

    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_OFF


@pytest.mark.parametrize(
    ("count", "state_template", "extra_config", "attribute"),
    [
        (
            1,
            "{{ is_state('sensor.test_state', 'on') }}",
            {"device_class": "motion"},
            "delay_off",
        )
    ],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    "attribute_value",
    [
        5,
        "{{ dict(seconds=10 / 2) }}",
        '{{ dict(seconds=states("sensor.test_attribute") | int(0)) }}',
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_delay_off(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Test binary sensor template delay off."""
    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state != STATE_ON

    await async_trigger(hass, TEST_ATTRIBUTE_ENTITY_ID, 5)
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_ON

    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_ON

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_OFF)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_ON

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_ON

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_OFF)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_ON

    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_OFF


async def test_self_referencing_delay_loop(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a self referencing loop through delayed writes is detected."""
    assert await setup.async_setup_component(
        hass,
        template.DOMAIN,
        {
            "template": {
                "binary_sensor": {
                    "name": "test",
                    "state": "{{ not is_state('binary_sensor.test', 'on') }}",
                    "delay_on": 1,
                    "delay_off": 1,
                },
            }
        },
    )
    await hass.async_block_till_done()

    for _ in range(10):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert "Template loop detected" in caplog.text
    last_changed = hass.states.get("binary_sensor.test").last_changed

    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.test").last_changed == last_changed


@pytest.mark.parametrize(
    ("delay_input", "expected_delay_options", "expected_state"),
    [
        (
            {"delay_on": {"seconds": 5}},
            {"delay_on": {"seconds": 5.0}},
            STATE_UNKNOWN,
        ),
        (
            {"delay_off": {"minutes": 1}},
            {"delay_off": {"minutes": 1.0}},
            STATE_ON,
        ),
        (
            {"delay_on": {"seconds": 5}, "delay_off": {"minutes": 1}},
            {"delay_on": {"seconds": 5.0}, "delay_off": {"minutes": 1.0}},
            STATE_UNKNOWN,
        ),
    ],
)
async def test_config_flow_binary_sensor_delay_options(
    hass: HomeAssistant,
    delay_input: dict[str, Any],
    expected_delay_options: dict[str, Any],
    expected_state: str,
) -> None:
    """Test delay options in the binary sensor config flow."""
    result = await hass.config_entries.flow.async_init(
        template.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "binary_sensor"},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "binary_sensor"

    with patch(
        "homeassistant.components.template.async_setup_entry",
        wraps=template.async_setup_entry,
    ) as mock_setup_entry:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "My template",
                "state": "{{ true }}",
                "delay_options": delay_input,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "My template"
    assert result["data"] == {}
    assert result["options"] == {
        "name": "My template",
        "template_type": "binary_sensor",
        "state": "{{ true }}",
        **expected_delay_options,
    }
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(template.DOMAIN)[0]
    assert config_entry.data == {}
    assert config_entry.options == {
        "name": "My template",
        "template_type": "binary_sensor",
        "state": "{{ true }}",
        **expected_delay_options,
    }
    state = hass.states.get("binary_sensor.my_template")
    assert state.state == expected_state


async def test_config_flow_preview_binary_sensor_delay(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the config flow preview with a delayed binary sensor."""
    client = await hass_ws_client(hass)

    hass.states.async_set("binary_sensor.available", "on")
    hass.states.async_set("binary_sensor.one", "off")
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        template.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "binary_sensor"},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "binary_sensor"
    assert result["preview"] == "template"

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "config_flow",
            "user_input": {
                "name": "My template",
                "state": "{{ is_state('binary_sensor.one', 'on') }}",
                "additional_options": {"availability": "{{ True }}"},
                "delay_options": {"delay_on": {"seconds": 1}},
            },
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    msg = await client.receive_json()
    assert msg["event"]["state"] == "off"

    hass.states.async_set("binary_sensor.one", "on")
    await hass.async_block_till_done()

    msg = await client.receive_json()
    assert msg["event"]["state"] == "off"

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()

    msg = await client.receive_json()
    assert msg["event"]["state"] == "on"


@pytest.mark.parametrize(
    ("count", "state_template", "extra_config"),
    [
        (
            1,
            "{{ True }}",
            {
                "device_class": "motion",
                "delay_off": 5,
            },
        )
    ],
)
@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_available_without_availability_template(hass: HomeAssistant) -> None:
    """Ensure availability is true without an availability_template."""
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)

    assert state.state != STATE_UNAVAILABLE
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == "motion"


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_value", "extra_config"),
    [
        (
            1,
            "{{ True }}",
            "{{ is_state('binary_sensor.test_availability','on') }}",
            {
                "device_class": "motion",
                "delay_off": 5,
            },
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
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_availability_template(hass: HomeAssistant) -> None:
    """Test availability template."""
    await async_trigger(hass, TEST_AVAILABILITY_ENTITY_ID, STATE_OFF)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state == STATE_UNAVAILABLE

    await async_trigger(hass, TEST_AVAILABILITY_ENTITY_ID, STATE_ON)

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)

    assert state.state != STATE_UNAVAILABLE
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == "motion"


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_value", "extra_config"),
    [(1, "{{ True }}", "{{ x - 12 }}", {})],
)
@pytest.mark.parametrize(
    ("style", "attribute"),
    [
        (ConfigurationStyle.MODERN, "availability"),
        (ConfigurationStyle.TRIGGER, "availability"),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_invalid_availability_template_keeps_component_available(
    hass: HomeAssistant, caplog_setup_text: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that an invalid availability keeps the device available."""

    await async_trigger(hass, TEST_AVAILABILITY_ENTITY_ID, STATE_OFF)

    assert hass.states.get(TEST_BINARY_SENSOR.entity_id).state != STATE_UNAVAILABLE
    text = "UndefinedError: 'x' is undefined"
    assert text in caplog_setup_text or text in caplog.text


async def test_no_update_template_match_all(hass: HomeAssistant) -> None:
    """Test that we do not update sensors that match on all."""

    hass.set_state(CoreState.not_running)

    await setup.async_setup_component(
        hass,
        template.DOMAIN,
        {
            "template": [
                {
                    "binary_sensor": [
                        {"name": "all_state", "state": "{{ True }}"},
                        {
                            "name": "all_icon",
                            "state": "{{ states('sensor.test_state') }}",
                            "icon": "{{ 1 + 1 }}",
                        },
                        {
                            "name": "all_entity_picture",
                            "state": "{{ states('sensor.test_state') }}",
                            "picture": "{{ 1 + 1 }}",
                        },
                        {
                            "name": "all_attribute",
                            "state": "{{ states('sensor.test_state') }}",
                            "attributes": {"test_attribute": "{{ 1 + 1 }}"},
                        },
                    ]
                }
            ]
        },
    )
    await hass.async_block_till_done()
    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)
    assert len(hass.states.async_all()) == 5

    assert hass.states.get("binary_sensor.all_state").state == STATE_UNKNOWN
    assert hass.states.get("binary_sensor.all_icon").state == STATE_UNKNOWN
    assert hass.states.get("binary_sensor.all_entity_picture").state == STATE_UNKNOWN
    assert hass.states.get("binary_sensor.all_attribute").state == STATE_UNKNOWN

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.all_state").state == STATE_ON
    assert hass.states.get("binary_sensor.all_icon").state == STATE_ON
    assert hass.states.get("binary_sensor.all_entity_picture").state == STATE_ON
    assert hass.states.get("binary_sensor.all_attribute").state == STATE_ON

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_OFF)

    assert hass.states.get("binary_sensor.all_state").state == STATE_ON
    # Will now process because we have one valid template
    assert hass.states.get("binary_sensor.all_icon").state == STATE_OFF
    assert hass.states.get("binary_sensor.all_entity_picture").state == STATE_OFF
    assert hass.states.get("binary_sensor.all_attribute").state == STATE_OFF

    await async_update_entity(hass, "binary_sensor.all_state")
    await async_update_entity(hass, "binary_sensor.all_icon")
    await async_update_entity(hass, "binary_sensor.all_entity_picture")
    await async_update_entity(hass, "binary_sensor.all_attribute")

    assert hass.states.get("binary_sensor.all_state").state == STATE_ON
    assert hass.states.get("binary_sensor.all_icon").state == STATE_OFF
    assert hass.states.get("binary_sensor.all_entity_picture").state == STATE_OFF
    assert hass.states.get("binary_sensor.all_attribute").state == STATE_OFF


@pytest.mark.parametrize(
    "style",
    [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER],
)
async def test_unique_id(hass: HomeAssistant, style: ConfigurationStyle) -> None:
    """Test unique_id option only creates one light per id."""
    await setup_and_test_unique_id(hass, TEST_BINARY_SENSOR, style, {}, "{{ 1 == 1}}")


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_nested_unique_id(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a template unique_id propagates to binary_sensor unique_ids."""
    await setup_and_test_nested_unique_id(
        hass, TEST_BINARY_SENSOR, style, entity_registry, {"state": "{{ 1 == 1 }}"}
    )


@pytest.mark.parametrize(
    ("count", "state_template", "attribute_value", "extra_config"),
    [(1, "{{ 1 == 1 }}", "{{ states.sensor.test_attribute.state }}", {})],
)
@pytest.mark.parametrize(
    ("style", "attribute", "initial_state"),
    [
        (ConfigurationStyle.MODERN, "icon", ""),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_template_icon_validation_error(
    hass: HomeAssistant, initial_state: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Test binary sensor template delay on."""
    caplog.set_level(logging.ERROR)
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.attributes.get("icon") == initial_state

    await async_trigger(hass, TEST_ATTRIBUTE_ENTITY_ID, "mdi:check")

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.attributes["icon"] == "mdi:check"

    await async_trigger(hass, TEST_ATTRIBUTE_ENTITY_ID, "invalid_icon")

    assert len(caplog.records) == 1
    assert caplog.records[0].message.startswith(
        "Received invalid binary_sensor _attr_icon: invalid_icon for entity "
        f"{TEST_BINARY_SENSOR.entity_id} from template"
    )

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.attributes.get("icon") is None


@pytest.mark.parametrize(
    ("restored_state", "expected_state"),
    [
        (STATE_ON, STATE_ON),
        (STATE_OFF, STATE_OFF),
    ],
)
async def test_modern_restore_state_attributes(
    hass: HomeAssistant,
    restored_state: str,
    expected_state: str,
) -> None:
    """Test restoring template binary sensor attributes."""
    # Ensure the initial state is None so that restore data is honored
    await async_trigger(hass, TEST_STATE_ENTITY_ID, None)

    restored_attributes = {
        "plus_one": 55,
    }
    setup_mock_template_entity_restore_state(
        hass, TEST_BINARY_SENSOR, restored_state, saved_attributes=restored_attributes
    )
    await setup_restore_template_entity(
        hass,
        TEST_BINARY_SENSOR,
        ConfigurationStyle.MODERN,
        {
            "state": "{{ states('sensor.test_state') }}",
            "attributes": {
                "plus_one": "{{ states('sensor.test_attribute') | int(0) + 1 }}",
                "plus_two": "{{ states('sensor.test_attribute') | int(0) + 2 }}",
            },
        },
        "is_state('sensor.test_attribute', '2')",
    )

    state = assert_state_and_attributes(
        hass,
        TEST_BINARY_SENSOR,
        restored_state,
        {**restored_attributes, **RESTORE_STATE_SAVED_ATTRIBUTES},
    )
    assert "plus_two" not in state.attributes

    await hass.async_start()
    await hass.async_block_till_done()

    next_state = STATE_ON if expected_state == STATE_OFF else STATE_OFF
    await async_trigger(hass, TEST_STATE_ENTITY_ID, next_state)
    await async_trigger(hass, TEST_ATTRIBUTE_ENTITY_ID, 2)

    state = assert_state_and_attributes(
        hass,
        TEST_BINARY_SENSOR,
        next_state,
        expected_attributes={
            "plus_one": 3,
            "plus_two": 4,
            **RESTORE_STATE_UPDATED_ATTRIBUTES,
        },
    )


@pytest.mark.parametrize("extra_config", [{}, {"delay_on": 5}, {"delay_off": 5}])
@pytest.mark.parametrize(
    ("restored_state", "expected_state"),
    [
        (STATE_ON, STATE_ON),
        (STATE_OFF, STATE_OFF),
        (STATE_UNAVAILABLE, STATE_UNKNOWN),
        (STATE_UNKNOWN, STATE_UNKNOWN),
    ],
)
async def test_modern_restore_state(
    hass: HomeAssistant,
    restored_state: str,
    expected_state: str,
    extra_config: ConfigType,
) -> None:
    """Test restoring template binary sensor."""

    fake_state = State(TEST_BINARY_SENSOR.entity_id, restored_state, {})
    mock_restore_cache(hass, (fake_state,))

    hass.set_state(CoreState.not_running)
    await setup_entity(
        hass,
        TEST_BINARY_SENSOR,
        ConfigurationStyle.MODERN,
        1,
        extra_config,
        "{{ None }}",
        start_hass=False,
    )

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == expected_state

    await hass.async_start()
    await hass.async_block_till_done()

    # The rendered template replaces the restored state
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("restored_state", [STATE_ON, STATE_OFF])
@pytest.mark.parametrize(
    ("source_state", "expected_state"),
    [
        (STATE_ON, STATE_ON),
        (STATE_OFF, STATE_OFF),
        (STATE_UNAVAILABLE, STATE_OFF),
        (STATE_UNKNOWN, STATE_OFF),
    ],
)
async def test_modern_does_not_restore_state(
    hass: HomeAssistant,
    source_state: str,
    restored_state: str,
    expected_state: str,
) -> None:
    """Test template binary sensor does not restore state."""

    await async_trigger(hass, TEST_STATE_ENTITY_ID, source_state)

    fake_state = State(TEST_BINARY_SENSOR.entity_id, restored_state, {})
    mock_restore_cache(hass, (fake_state,))

    await setup_entity(
        hass,
        TEST_BINARY_SENSOR,
        ConfigurationStyle.MODERN,
        1,
        {},
        "{{ states('sensor.test_state') }}",
    )

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("count", "style", "state_template", "extra_config"),
    [
        (
            1,
            ConfigurationStyle.TRIGGER,
            _BEER_TRIGGER_VALUE_TEMPLATE,
            {
                "device_class": "motion",
                "delay_on": '{{ ({ "seconds": 6 / 2 }) }}',
                "auto_off": '{{ ({ "seconds": 1 + 1 }) }}',
            },
        )
    ],
)
@pytest.mark.parametrize(
    ("beer_count", "first_state", "second_state", "final_state"),
    [
        (2, STATE_UNKNOWN, STATE_ON, STATE_OFF),
        (1, STATE_OFF, STATE_OFF, STATE_OFF),
        (0, STATE_UNKNOWN, STATE_UNKNOWN, STATE_UNKNOWN),
        (-1, STATE_UNAVAILABLE, STATE_UNAVAILABLE, STATE_UNAVAILABLE),
    ],
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_template_with_trigger_templated_auto_off(
    hass: HomeAssistant,
    beer_count: int,
    first_state: str,
    second_state: str,
    final_state: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test binary sensor template with template auto off."""
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_UNKNOWN

    context = Context()
    hass.bus.async_fire("test_event", {"beer": beer_count}, context=context)
    await hass.async_block_till_done()

    # State should still be unknown
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == first_state

    # Now wait for the on delay
    freezer.tick(timedelta(seconds=3))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == second_state

    # Now wait for the auto-off
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == final_state


@pytest.mark.parametrize(
    ("count", "style", "state_template", "extra_config"),
    [
        (
            1,
            ConfigurationStyle.TRIGGER,
            _BEER_TRIGGER_VALUE_TEMPLATE,
            {
                "device_class": "motion",
                "delay_on": "00:00:02",
                "auto_off": "00:00:01",
            },
        )
    ],
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_template_trigger_delay_on_and_auto_off(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test binary sensor template with delay_on, auto_off, and multiple triggers."""
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_UNKNOWN

    context = Context()
    hass.bus.async_fire("test_event", {"beer": 2}, context=context)
    await hass.async_block_till_done()

    # State should still be unknown
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_UNKNOWN
    last_state = STATE_UNKNOWN

    for _ in range(5):
        # Now wait and trigger again to test that the 2 second on_delay is not recreated
        freezer.tick(timedelta(seconds=1))
        hass.bus.async_fire("test_event", {"beer": 2}, context=context)
        await hass.async_block_till_done()

        state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
        assert state.state == last_state

        # Now wait for the on delay
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
        assert state.state == STATE_ON

        # Now wait for the auto-off
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
        assert state.state == STATE_OFF

        # Now wait to trigger again
        freezer.tick(timedelta(seconds=1))
        hass.bus.async_fire("test_event", {"beer": 2}, context=context)
        await hass.async_block_till_done()

        # State should still be off
        state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
        assert state.state == STATE_OFF

        last_state = STATE_OFF


@pytest.mark.parametrize(
    ("count", "style", "state_template", "extra_config"),
    [
        (
            1,
            ConfigurationStyle.MODERN,
            "{{ states('sensor.test_state') }}",
            {
                "device_class": "motion",
                "delay_on": "00:00:02",
            },
        )
    ],
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_template_multiple_states_delay_on(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test binary sensor template with delay_on and multiple state changes."""
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_OFF

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    # State should be off
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_OFF

    for _ in range(5):
        # Now wait for the on delay
        freezer.tick(timedelta(seconds=2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
        assert state.state == STATE_ON

        freezer.tick(timedelta(seconds=1))
        await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_OFF)

        freezer.tick(timedelta(seconds=1))
        await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

        # State should still be off
        state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
        assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("count", "style", "state_template", "extra_config"),
    [
        (
            1,
            ConfigurationStyle.TRIGGER,
            "{{ True }}",
            {
                "device_class": "motion",
                "auto_off": '{{ ({ "seconds": 5 }) }}',
            },
        )
    ],
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_template_with_trigger_auto_off_cancel(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test binary sensor template with template auto off."""
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_UNKNOWN

    context = Context()
    hass.bus.async_fire("test_event", {}, context=context)
    await hass.async_block_till_done()

    # State should still be unknown
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_ON

    # Now wait for the on delay
    freezer.tick(timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_ON

    hass.bus.async_fire("test_event", {}, context=context)
    await hass.async_block_till_done()

    # Now wait for the on delay
    freezer.tick(timedelta(seconds=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_ON

    # Now wait for the auto-off
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("count", "style", "extra_config", "attribute_value"),
    [
        (
            1,
            ConfigurationStyle.TRIGGER,
            {"device_class": "motion"},
            "{{ states('sensor.test_attribute') }}",
        )
    ],
)
@pytest.mark.parametrize(
    ("state_template", "attribute"),
    [
        ("{{ True }}", "delay_on"),
        ("{{ False }}", "delay_off"),
        ("{{ True }}", "auto_off"),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_trigger_with_negative_time_periods(
    hass: HomeAssistant, attribute: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Test binary sensor template with template negative time periods."""
    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_UNKNOWN

    await async_trigger(hass, TEST_ATTRIBUTE_ENTITY_ID, "-5")

    assert f"Error rendering {attribute} template: " in caplog.text


@pytest.mark.parametrize(
    ("count", "style", "extra_config", "attribute_value"),
    [
        (
            1,
            ConfigurationStyle.TRIGGER,
            {"device_class": "motion"},
            "{{ ({ 'seconds': 10 }) }}",
        )
    ],
)
@pytest.mark.parametrize(
    ("state_template", "attribute", "delay_state"),
    [
        ("{{ trigger.event.data.beer == 2 }}", "delay_on", STATE_ON),
        ("{{ trigger.event.data.beer != 2 }}", "delay_off", STATE_OFF),
    ],
)
@pytest.mark.usefixtures("setup_single_attribute_binary_sensor")
async def test_trigger_template_delay_with_multiple_triggers(
    hass: HomeAssistant, delay_state: str, freezer: FrozenDateTimeFactory
) -> None:
    """Test trigger based binary sensor with multiple triggers during delay."""
    for _ in range(10):
        # State should still be unknown
        state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
        assert state.state == STATE_UNKNOWN

        hass.bus.async_fire("test_event", {"beer": 2}, context=Context())
        await hass.async_block_till_done()

        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == delay_state


@pytest.mark.parametrize(
    ("restored_state", "initial_state", "initial_attributes"),
    [
        (STATE_ON, STATE_ON, ["entity_picture", "icon", "plus_one"]),
        (STATE_OFF, STATE_OFF, ["entity_picture", "icon", "plus_one"]),
        (STATE_UNAVAILABLE, STATE_UNKNOWN, []),
        (STATE_UNKNOWN, STATE_UNKNOWN, []),
    ],
)
async def test_trigger_entity_restore_state(
    hass: HomeAssistant,
    restored_state: str,
    initial_state: str,
    initial_attributes: list[str],
) -> None:
    """Test restoring trigger template binary sensor."""

    restored_attributes = {
        "entity_picture": "/local/cats.png",
        "icon": "mdi:ship",
        "plus_one": 55,
    }

    fake_state = State(
        TEST_BINARY_SENSOR.entity_id,
        restored_state,
        restored_attributes,
    )
    fake_extra_data = {
        "auto_off_time": None,
    }
    mock_restore_cache_with_extra_data(hass, ((fake_state, fake_extra_data),))
    await setup_entity(
        hass,
        TEST_BINARY_SENSOR,
        ConfigurationStyle.TRIGGER,
        1,
        {
            "device_class": "motion",
            "picture": "{{ '/local/dogs.png' }}",
            "icon": "{{ 'mdi:pirate' }}",
            "attributes": {
                "plus_one": "{{ trigger.event.data.beer + 1 }}",
                "another": "{{ trigger.event.data.uno_mas or 1 }}",
            },
        },
        _BEER_TRIGGER_VALUE_TEMPLATE,
    )

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == initial_state
    for attr, value in restored_attributes.items():
        if attr in initial_attributes:
            assert state.attributes[attr] == value
        else:
            assert attr not in state.attributes
    assert "another" not in state.attributes

    hass.bus.async_fire("test_event", {"beer": 2})
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_ON
    assert state.attributes["icon"] == "mdi:pirate"
    assert state.attributes["entity_picture"] == "/local/dogs.png"
    assert state.attributes["plus_one"] == 3
    assert state.attributes["another"] == 1


@pytest.mark.parametrize("restored_state", [STATE_ON, STATE_OFF])
async def test_trigger_entity_restore_state_auto_off(
    hass: HomeAssistant,
    restored_state: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test restoring trigger template binary sensor."""

    freezer.move_to("2022-02-02 12:02:00+00:00")
    fake_state = State(TEST_BINARY_SENSOR.entity_id, restored_state, {})
    fake_extra_data = {
        "auto_off_time": {
            "__type": "<class 'datetime.datetime'>",
            "isoformat": datetime(2022, 2, 2, 12, 2, 2, tzinfo=UTC).isoformat(),
        },
    }
    mock_restore_cache_with_extra_data(hass, ((fake_state, fake_extra_data),))
    await setup_entity(
        hass,
        TEST_BINARY_SENSOR,
        ConfigurationStyle.TRIGGER,
        1,
        {"device_class": "motion", "auto_off": '{{ ({ "seconds": 1 + 1 }) }}'},
        _BEER_TRIGGER_VALUE_TEMPLATE,
    )

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == restored_state

    # Now wait for the auto-off
    freezer.move_to("2022-02-02 12:02:03+00:00")
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_OFF


async def test_trigger_entity_restore_state_auto_off_expired(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test restoring trigger template binary sensor."""

    freezer.move_to("2022-02-02 12:02:00+00:00")
    fake_state = State(TEST_BINARY_SENSOR.entity_id, STATE_ON, {})
    fake_extra_data = {
        "auto_off_time": {
            "__type": "<class 'datetime.datetime'>",
            "isoformat": datetime(2022, 2, 2, 12, 2, 0, tzinfo=UTC).isoformat(),
        },
    }
    mock_restore_cache_with_extra_data(hass, ((fake_state, fake_extra_data),))
    await setup_entity(
        hass,
        TEST_BINARY_SENSOR,
        ConfigurationStyle.TRIGGER,
        1,
        {"device_class": "motion", "auto_off": '{{ ({ "seconds": 1 + 1 }) }}'},
        _BEER_TRIGGER_VALUE_TEMPLATE,
    )

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_OFF


async def test_saving_auto_off(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test we restore state integration."""
    restored_attributes = {
        "entity_picture": "/local/cats.png",
        "icon": "mdi:ship",
        "plus_one": 55,
    }

    freezer.move_to("2022-02-02 02:02:00+00:00")
    fake_extra_data = {
        "auto_off_time": {
            "__type": "<class 'datetime.datetime'>",
            "isoformat": "2022-02-02T02:02:02+00:00",
        },
    }
    await setup_entity(
        hass,
        TEST_BINARY_SENSOR,
        ConfigurationStyle.TRIGGER,
        1,
        {
            "device_class": "motion",
            "auto_off": '{{ ({ "seconds": 1 + 1 }) }}',
            "attributes": restored_attributes,
        },
        "{{ True }}",
    )

    await async_trigger(hass, TEST_STATE_ENTITY_ID, STATE_ON)

    await async_mock_restore_state_shutdown_restart(hass)

    assert len(hass_storage[RESTORE_STATE_KEY]["data"]) == 1
    state = hass_storage[RESTORE_STATE_KEY]["data"][0]["state"]
    assert state["entity_id"] == TEST_BINARY_SENSOR.entity_id

    for attr, value in restored_attributes.items():
        assert state["attributes"][attr] == value

    extra_data = hass_storage[RESTORE_STATE_KEY]["data"][0]["extra_data"]
    assert extra_data == fake_extra_data


async def test_trigger_entity_restore_invalid_auto_off_time_data(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test restoring trigger template binary sensor."""

    freezer.move_to("2022-02-02 12:02:00+00:00")
    fake_state = State(TEST_BINARY_SENSOR.entity_id, STATE_ON, {})
    fake_extra_data = {
        "auto_off_time": {
            "_type": "<class 'datetime.datetime'>",
            "isoformat": datetime(2022, 2, 2, 12, 2, 0, tzinfo=UTC).isoformat(),
        },
    }
    mock_restore_cache_with_extra_data(hass, ((fake_state, fake_extra_data),))
    await async_mock_restore_state_shutdown_restart(hass)

    extra_data = hass_storage[RESTORE_STATE_KEY]["data"][0]["extra_data"]
    assert extra_data == fake_extra_data

    await setup_entity(
        hass,
        TEST_BINARY_SENSOR,
        ConfigurationStyle.TRIGGER,
        1,
        {"device_class": "motion", "auto_off": '{{ ({ "seconds": 1 + 1 }) }}'},
        _BEER_TRIGGER_VALUE_TEMPLATE,
    )

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_UNKNOWN


async def test_trigger_entity_restore_invalid_auto_off_time_key(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test restoring trigger template binary sensor."""

    freezer.move_to("2022-02-02 12:02:00+00:00")
    fake_state = State(TEST_BINARY_SENSOR.entity_id, STATE_ON, {})
    fake_extra_data = {
        "auto_off_timex": {
            "__type": "<class 'datetime.datetime'>",
            "isoformat": datetime(2022, 2, 2, 12, 2, 0, tzinfo=UTC).isoformat(),
        },
    }
    mock_restore_cache_with_extra_data(hass, ((fake_state, fake_extra_data),))
    await async_mock_restore_state_shutdown_restart(hass)

    extra_data = hass_storage[RESTORE_STATE_KEY]["data"][0]["extra_data"]
    assert "auto_off_timex" in extra_data
    assert extra_data == fake_extra_data

    await setup_entity(
        hass,
        TEST_BINARY_SENSOR,
        ConfigurationStyle.TRIGGER,
        1,
        {"device_class": "motion", "auto_off": '{{ ({ "seconds": 1 + 1 }) }}'},
        _BEER_TRIGGER_VALUE_TEMPLATE,
    )

    state = hass.states.get(TEST_BINARY_SENSOR.entity_id)
    assert state.state == STATE_UNKNOWN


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
        identifiers={("sensor", "identifier_test")},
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
            "state": "{{10 > 8}}",
            "template_type": "binary_sensor",
            "device_id": device_entry.id,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    template_entity = entity_registry.async_get("binary_sensor.mock_title_my_template")
    assert template_entity is not None
    assert template_entity.device_id == device_entry.id


@pytest.mark.parametrize(
    ("operation", "expected_devices"),
    [
        pytest.param(
            lambda registry, device_id: registry.async_update_device(
                device_id, disabled_by=None
            ),
            1,
            id="enable",
        ),
        pytest.param(
            lambda registry, device_id: registry.async_remove_device(device_id),
            0,
            id="remove",
        ),
    ],
)
async def test_yaml_device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    operation: Callable[[dr.DeviceRegistry, str], object],
    expected_devices: int,
) -> None:
    """Restore a YAML binary sensor after enabling or removing its device."""
    hass.states.async_set("sensor.printer", "idle")
    owner = MockConfigEntry()
    owner.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("test", "printer")}
    )
    assert await setup.async_setup_component(
        hass,
        template.DOMAIN,
        {
            "template": {
                "binary_sensor": {
                    "name": "Ready",
                    "unique_id": "printer_ready",
                    "device_id": device.id,
                    "state": "{{ is_state('sensor.printer', 'idle') }}",
                    "attributes": {"reason": "{{ states('sensor.printer') }}"},
                }
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        binary_sensor.DOMAIN, template.DOMAIN, "printer_ready"
    )
    assert entity_id is not None
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.device_id == device.id
    assert entry.config_entry_id is None
    assert device_registry.async_get(device.id) == device
    assert len(device_registry.devices) == 1
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["reason"] == "idle"

    # YAML entities have no config entry to reload when the entity is enabled.
    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None

    hass.states.async_set("sensor.printer", "printing")
    operation(device_registry, device.id)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes["reason"] == "printing"
    restored = entity_registry.async_get(entity_id)
    assert restored is not None
    assert restored.id == entry.id
    assert not restored.disabled
    assert len(device_registry.devices) == expected_devices
    assert restored.device_id == next(
        (device.id for device in device_registry.devices), None
    )


async def test_yaml_device_id_enable_during_teardown(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Enabling waits for asynchronous cleanup and does not require a restart."""
    owner = MockConfigEntry()
    owner.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("test", "printer")}
    )
    assert await setup.async_setup_component(
        hass,
        "template",
        {
            "template": {
                "binary_sensor": {
                    "name": "Ready",
                    "unique_id": "printer_ready",
                    "device_id": device.id,
                    "state": "{{ true }}",
                }
            }
        },
    )
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    entity_registry_config.async_setup(hass)
    entity_id = entity_registry.async_get_entity_id(
        binary_sensor.DOMAIN, template.DOMAIN, "printer_ready"
    )
    assert entity_id is not None
    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow_remove(self: AbstractTemplateEntity) -> None:
        started.set()
        await finish.wait()

    with patch.object(
        AbstractTemplateEntity, "async_will_remove_from_hass", slow_remove
    ):
        entity_registry.async_update_entity(
            entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
        await started.wait()
        await client.send_json(
            {
                "id": 1,
                "type": "config/entity_registry/update",
                "entity_id": entity_id,
                "disabled_by": None,
            }
        )
        response = await client.receive_json()
        assert response["success"]
        assert "require_restart" not in response["result"]
        assert "reload_delay" not in response["result"]
        finish.set()
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert "already exists" not in caplog.text


async def test_yaml_device_id_reload_enabled_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Changing from a disabled device during reload adds the entity once."""
    owner = MockConfigEntry()
    owner.add_to_hass(hass)
    disabled = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id,
        identifiers={("test", "disabled")},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    enabled = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("test", "enabled")}
    )
    definition = {
        "name": "Ready",
        "unique_id": "printer_ready",
        "device_id": disabled.id,
        "state": "{{ true }}",
    }
    config = {"template": {"binary_sensor": definition}}
    assert await setup.async_setup_component(hass, "template", config)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        binary_sensor.DOMAIN, template.DOMAIN, "printer_ready"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id) is None
    definition["device_id"] = enabled.id
    with patch("homeassistant.config.async_hass_config_yaml", return_value=config):
        await hass.services.async_call("template", "reload", blocking=True)
    await hass.async_block_till_done()
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.device_id == enabled.id
    assert not entry.disabled
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert "Entity id already exists" not in caplog.text


async def test_yaml_trigger_device_link(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A prefixed linked trigger entity follows the current coordinator."""
    owner = MockConfigEntry()
    owner.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("test", "printer")}
    )
    section = {
        "unique_id": "printer",
        "triggers": [{"trigger": "event", "event_type": "printer_status"}],
        "binary_sensor": {
            "name": "Ready",
            "unique_id": "ready",
            "device_id": device.id,
            "state": "{{ trigger.event.data.ready }}",
        },
    }
    assert await setup.async_setup_component(
        hass, template.DOMAIN, {"template": section}
    )
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        binary_sensor.DOMAIN, template.DOMAIN, "printer-ready"
    )
    assert entity_id is not None
    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None
    device_registry.async_update_device(device.id, disabled_by=None)
    await hass.async_block_till_done()
    hass.bus.async_fire("printer_status", {"ready": True})
    await hass.async_block_till_done()
    assert hass.states.is_state(entity_id, STATE_ON)

    section["triggers"] = [{"trigger": "event", "event_type": "new_status"}]
    with patch(
        "homeassistant.config.async_hass_config_yaml",
        return_value={"template": section},
    ):
        await hass.services.async_call(template.DOMAIN, "reload", blocking=True)
    await hass.async_block_till_done()
    hass.bus.async_fire("new_status", {"ready": False})
    await hass.async_block_till_done()
    assert hass.states.is_state(entity_id, STATE_OFF)
    hass.bus.async_fire("printer_status", {"ready": True})
    await hass.async_block_till_done()
    assert hass.states.is_state(entity_id, STATE_OFF)


async def test_yaml_reload_after_cleanup_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed removal must not prevent the next linked entity from reloading."""
    config = {
        "template": {
            "binary_sensor": [
                {
                    "name": name,
                    "unique_id": name,
                    "device_id": "missing",
                    "state": "{{ true }}",
                }
                for name in ("first", "second")
            ]
        }
    }
    assert await setup.async_setup_component(hass, template.DOMAIN, config)
    await hass.async_block_till_done()
    first = hass.data[DATA_LINKED_ENTITIES][binary_sensor.DOMAIN, "first"].entity()
    assert first is not None
    assert hass.states.is_state("binary_sensor.second", STATE_ON)
    config["template"]["binary_sensor"][1]["state"] = "{{ false }}"
    with (
        patch.object(
            first,
            "async_will_remove_from_hass",
            side_effect=RuntimeError("cleanup failed"),
        ),
        patch("homeassistant.config.async_hass_config_yaml", return_value=config),
    ):
        await hass.services.async_call(template.DOMAIN, "reload", blocking=True)
    with pytest.raises(RuntimeError, match="cleanup failed"):
        await first.async_remove()
    await hass.async_block_till_done()
    assert "Error removing linked binary_sensor template first" in caplog.text
    assert hass.states.is_state("binary_sensor.second", STATE_OFF)


async def test_reload_during_second_validation(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An obsolete platform batch cannot add entities after reload."""
    first = {
        "name": "Ready",
        "unique_id": "ready",
        "device_id": "missing",
        "state": "{{ false }}",
    }
    second = {"name": "Old", "unique_id": "old", "state": "{{ true }}"}
    started = asyncio.Event()
    finish = asyncio.Event()

    async def validate(_: HomeAssistant, definition: dict, options: Any) -> bool:
        if definition["unique_id"] == "old":
            started.set()
            await finish.wait()
        return True

    with (
        patch(
            "homeassistant.config.async_hass_config_yaml",
            return_value={
                "template": {"binary_sensor": {**first, "state": "{{ true }}"}}
            },
        ),
        patch(
            "homeassistant.components.template.helpers.validate_actions_and_conditions_config",
            side_effect=validate,
        ),
    ):
        assert await setup.async_setup_component(
            hass, template.DOMAIN, {"template": {"binary_sensor": [first, second]}}
        )
        async with asyncio.timeout(5):
            await started.wait()
        try:
            await hass.services.async_call(template.DOMAIN, "reload", blocking=True)
        finally:
            finish.set()
        await hass.async_block_till_done()
    assert hass.states.is_state("binary_sensor.ready", STATE_ON)
    assert hass.states.get("binary_sensor.old") is None
    assert "Entity id already exists" not in caplog.text


@pytest.mark.parametrize("timeout_first", [False, True])
async def test_yaml_unlink_during_validation(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    timeout_first: bool,
) -> None:
    """Keep restart guidance accurate until an unlinked replacement is ready."""
    definition = {
        "name": "Ready",
        "unique_id": "ready",
        "device_id": "missing",
        "state": "{{ true }}",
    }
    config = {"template": {"binary_sensor": definition}}
    assert await setup.async_setup_component(hass, template.DOMAIN, config)
    await hass.async_block_till_done()
    entity_id = "binary_sensor.ready"
    entity_registry.async_update_entity(
        entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    del definition["device_id"]
    started = asyncio.Event()
    finish = asyncio.Event()

    async def validate(*args: Any) -> bool:
        started.set()
        await finish.wait()
        return True

    with (
        patch("homeassistant.config.async_hass_config_yaml", return_value=config),
        patch(
            "homeassistant.components.template.helpers.validate_actions_and_conditions_config",
            side_effect=validate,
        ),
    ):
        if timeout_first:
            with patch(
                "homeassistant.helpers.entity_platform.SLOW_SETUP_MAX_WAIT", 0.01
            ):
                await hass.services.async_call(template.DOMAIN, "reload", blocking=True)
            assert started.is_set()
            started.clear()
        reload_task = hass.async_create_task(
            hass.services.async_call(template.DOMAIN, "reload", blocking=True)
        )
        async with asyncio.timeout(5):
            await started.wait()
        entry = entity_registry.async_update_entity(entity_id, disabled_by=None)
        finish.set()
        assert er.async_can_restore_entity(hass, entry)
        await reload_task
    await hass.async_block_till_done()
    assert hass.states.is_state(entity_id, STATE_ON)
    assert not er.async_can_restore_entity(hass, entry)


async def test_yaml_device_id_missing(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing device logs a warning without preventing the entity loading."""
    assert await setup.async_setup_component(
        hass,
        "template",
        {
            "template": {
                "binary_sensor": {
                    "name": "Ready",
                    "unique_id": "printer_ready",
                    "device_id": "missing",
                    "state": "{{ true }}",
                }
            }
        },
    )
    await hass.async_block_till_done()
    entry = entity_registry.async_get("binary_sensor.ready")
    assert entry is not None
    assert entry.device_id is None
    state = hass.states.get("binary_sensor.ready")
    assert state is not None
    assert state.state == STATE_ON
    assert "cannot link to device missing" in caplog.text


async def test_yaml_device_id_requires_unique_id(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Reject a device link that cannot be stored in the entity registry."""
    await setup.async_setup_component(
        hass,
        template.DOMAIN,
        {
            "template": {
                "binary_sensor": {
                    "name": "Ready",
                    "device_id": "0123456789abcdef0123456789abcdef",
                    "state": "{{ true }}",
                }
            }
        },
    )
    await hass.async_block_till_done()

    assert "device_id requires a unique_id" in caplog.text
    assert hass.states.get("binary_sensor.ready") is None


async def test_flow_preview(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the config flow preview."""
    state = await async_get_flow_preview_state(
        hass,
        hass_ws_client,
        binary_sensor.DOMAIN,
        {"name": "My template", "state": "{{ 'on' }}"},
    )
    assert state["state"] == "on"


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
        hass, TEST_BINARY_SENSOR, style, {"state": "{{ True }}"}, caplog
    )


@pytest.mark.parametrize("attribute", ["device_class"])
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
        TEST_BINARY_SENSOR,
        style,
        1,
        {
            "state": "{{ 'disarmed' }}",
            "attributes": f"{{{{ dict({attribute}='does not matter') }}}}",
        },
    )

    await async_trigger(hass, "sensor.test_extra_attributes", "anything")

    error = f"Unsupported attribute(s) found for {TEST_BINARY_SENSOR.entity_id}: {attribute}"
    assert error in caplog.text


def get_deprecated_attributes_issues(
    issue_registry: ir.IssueRegistry,
) -> list[ir.IssueEntry]:
    """Return the deprecated attributes issues."""
    return get_issues_with_prefix(
        issue_registry, BINARY_SENSOR_DEPRECATED_ATTRIBUTES.translation_key
    )


@pytest.mark.parametrize(
    ("count", "state_template", "extra_config", "options"),
    [
        pytest.param(
            1,
            "{{ True }}",
            {"attributes": {"device_class": "door"}},
            "- `attributes: device_class` → `device_class`",
            id="device_class",
        ),
    ],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.usefixtures("setup_binary_sensor")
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
        "https://www.home-assistant.io/integrations/template/#binary-sensor"
    )
    assert (
        issues[0].translation_key == BINARY_SENSOR_DEPRECATED_ATTRIBUTES.translation_key
    )
    assert issues[0].translation_placeholders == {
        "identifier": f"name: {TEST_BINARY_SENSOR.object_id}",
        "options": options,
    }


@pytest.mark.parametrize(
    ("count", "state_template", "extra_config"),
    [
        pytest.param(
            1,
            "{{ True }}",
            {"device_class": "door", "attributes": {"other": "{{ 1 }}"}},
            id="dedicated_option",
        ),
        pytest.param(
            1,
            "{{ True }}",
            {"attributes": "{{ {'device_class': 'door'} }}"},
            id="attributes_template",
        ),
    ],
)
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.usefixtures("setup_binary_sensor")
async def test_no_deprecated_attributes_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test no repair issue is created for dedicated options or allowed attributes."""
    assert get_deprecated_attributes_issues(issue_registry) == []
