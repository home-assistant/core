"""The tests for the MQTT discovery."""

import asyncio
from collections.abc import Awaitable, Callable
import copy
from datetime import timedelta
import json
from pathlib import Path
import re
from typing import Any
from unittest.mock import ANY, AsyncMock, call, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    async_capture_events,
    async_fire_mqtt_message,
    async_fire_time_changed,
    async_get_device_automations,
    mock_config_flow,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.components.mqtt.common import (
    MOCK_NOTIFY_SUBENTRY_DATA_MULTI,
    help_all_subscribe_calls,
    help_test_unload_config_entry,
)
from pytest_homeassistant.typing import (
    MqttMockHAClientGenerator,
    MqttMockPahoClient,
    WebSocketGenerator,
)

from homeassistant import config_entries
from homeassistant.components import mqtt
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.mqtt.abbreviations import (
    ABBREVIATIONS,
    DEVICE_ABBREVIATIONS,
)
from homeassistant.components.mqtt.const import DOMAIN, SUPPORTED_COMPONENTS
from homeassistant.components.mqtt.discovery import (
    MQTT_DISCOVERY_DONE,
    MQTT_DISCOVERY_NEW,
    MQTT_DISCOVERY_UPDATED,
    MQTTDiscoveryPayload,
    async_start,
)
from homeassistant.components.mqtt.entity import MqttEntity, async_removed_from_device
from homeassistant.components.mqtt.models import DATA_MQTT, ReceiveMessage
from homeassistant.components.mqtt.schemas import (
    DEVICE_DISCOVERY_SCHEMA,
    SHARED_OPTIONS,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_STATE_CHANGED,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow, FlowResult
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.service_info.mqtt import MqttServiceInfo
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.signal_type import SignalTypeFormat

from .conftest import ENTRY_DEFAULT_BIRTH_MESSAGE
from .test_tag import DEFAULT_TAG_ID, DEFAULT_TAG_SCAN


def _get_device_for_config_entry(
    device_registry: dr.DeviceRegistry,
    config_entry_id: str,
    *,
    identifiers: set[tuple[str, str]] | None = None,
    connections: set[tuple[str, str]] | None = None,
) -> dr.DeviceEntry | None:
    """Return the device for a config entry matching identifiers or connections."""
    for device in device_registry.async_get_devices(
        identifiers=identifiers, connections=connections
    ):
        if device.config_entry_id == config_entry_id:
            return device
    return None


TEST_SINGLE_CONFIGS = [
    (
        "homeassistant/device_automation/0AFFD2/bla1/config",
        {
            "device": {"identifiers": ["0AFFD2"], "name": "test_device"},
            "o": {"name": "Foo2Mqtt", "sw": "1.40.2", "url": "https://www.foo2mqtt.io"},
            "automation_type": "trigger",
            "payload": "short_press",
            "topic": "foobar/triggers/button1",
            "type": "button_short_press",
            "subtype": "button_1",
        },
    ),
    (
        "homeassistant/sensor/0AFFD2/bla2/config",
        {
            "device": {"identifiers": ["0AFFD2"], "name": "test_device"},
            "o": {"name": "Foo2Mqtt", "sw": "1.40.2", "url": "https://www.foo2mqtt.io"},
            "state_topic": "foobar/sensors/bla2/state",
            "unique_id": "bla002",
        },
    ),
    (
        "homeassistant/tag/0AFFD2/bla3/config",
        {
            "device": {"identifiers": ["0AFFD2"], "name": "test_device"},
            "o": {"name": "Foo2Mqtt", "sw": "1.40.2", "url": "https://www.foo2mqtt.io"},
            "topic": "foobar/tags/bla3/see",
        },
    ),
]
TEST_DEVICE_CONFIG = {
    "device": {"identifiers": ["0AFFD2"], "name": "test_device"},
    "o": {"name": "Foo2Mqtt", "sw": "1.50.0", "url": "https://www.foo2mqtt.io"},
    "cmps": {
        "bla1": {
            "platform": "device_automation",
            "automation_type": "trigger",
            "payload": "short_press",
            "topic": "foobar/triggers/button1",
            "type": "button_short_press",
            "subtype": "button_1",
        },
        "bla2": {
            "platform": "sensor",
            "state_topic": "foobar/sensors/bla2/state",
            "unique_id": "bla002",
            "name": "mqtt_sensor",
        },
        "bla3": {
            "platform": "tag",
            "topic": "foobar/tags/bla3/see",
        },
    },
}
TEST_DEVICE_DISCOVERY_TOPIC = "homeassistant/device/0AFFD2/config"


async def help_check_discovered_items(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, tag_mock: AsyncMock
) -> None:
    """Help checking discovered test items are still available."""

    # Check the device_trigger was discovered
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert len(triggers) == 1
    # Check the sensor was discovered
    state = hass.states.get("sensor.test_device_mqtt_sensor")
    assert state is not None

    # Check the tag works
    async_fire_mqtt_message(hass, "foobar/tags/bla3/see", DEFAULT_TAG_SCAN)
    await hass.async_block_till_done()
    tag_mock.assert_called_once_with(ANY, DEFAULT_TAG_ID, device_entry.id)
    tag_mock.reset_mock()


@pytest.fixture
def mqtt_data_flow_calls() -> list[MqttServiceInfo]:
    """Return list to capture MQTT data data flow calls."""
    return []


@pytest.fixture
async def mock_mqtt_flow(
    hass: HomeAssistant, mqtt_data_flow_calls: list[MqttServiceInfo]
) -> config_entries.ConfigFlow:
    """Test fixure for mqtt integration flow.

    The topic is used as a unique ID.
    The component test domain used is: `comp`.

    Creates an entry if does not exist.
    Updates an entry if it exists, and there is an updated payload.
    """

    class TestFlow(config_entries.ConfigFlow):
        """Test flow."""

        async def async_step_mqtt(self, discovery_info: MqttServiceInfo) -> FlowResult:
            """Test mqtt step."""
            await asyncio.sleep(0)
            mqtt_data_flow_calls.append(discovery_info)
            # Abort a flow if there is an update for the existing entry
            if entry := self.hass.config_entries.async_entry_for_domain_unique_id(
                "comp", discovery_info.topic
            ):
                hass.config_entries.async_update_entry(
                    entry,
                    data={
                        "name": discovery_info.topic,
                        "payload": discovery_info.payload,
                    },
                )
                raise AbortFlow("already_configured")
            await self.async_set_unique_id(discovery_info.topic)
            return self.async_create_entry(
                title="Test",
                data={"name": discovery_info.topic, "payload": discovery_info.payload},
            )

    return TestFlow


@pytest.mark.parametrize(
    ("mqtt_config_entry_data", "mqtt_config_entry_options"),
    [({mqtt.CONF_BROKER: "mock-broker"}, {mqtt.CONF_DISCOVERY: False})],
)
async def test_subscribing_config_topic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting up discovery."""
    mqtt_mock = await mqtt_mock_entry()
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    discovery_topic = "homeassistant"
    await async_start(hass, discovery_topic, entry)

    topics = [call[1][0] for call in mqtt_mock.async_subscribe.mock_calls]
    for component in SUPPORTED_COMPONENTS:
        assert f"{discovery_topic}/{component}/+/config" in topics
        assert f"{discovery_topic}/{component}/+/+/config" in topics


@pytest.mark.parametrize(
    ("topic", "log"),
    [
        ("homeassistant/binary_sensor/bla/not_config", False),
        ("homeassistant/binary_sensor/rörkrökare/config", True),
        ("homeassistant/device/bla/not_config", False),
        ("homeassistant/device/rörkrökare/config", True),
    ],
)
async def test_invalid_topic(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    topic: str,
    log: bool,
) -> None:
    """Test sending to invalid topic."""
    await mqtt_mock_entry()
    with patch(
        "homeassistant.components.mqtt.discovery.async_dispatcher_send"
    ) as mock_dispatcher_send:
        mock_dispatcher_send = AsyncMock(return_value=None)

        async_fire_mqtt_message(hass, topic, "{}")
        await hass.async_block_till_done()
        assert not mock_dispatcher_send.called
        if log:
            assert (
                f"Received message on illegal discovery topic '{topic}'" in caplog.text
            )
        else:
            assert "Received message on illegal discovery topic'" not in caplog.text
        caplog.clear()


@pytest.mark.parametrize(
    "discovery_topic",
    ["homeassistant/binary_sensor/bla/config", "homeassistant/device/bla/config"],
)
async def test_invalid_json(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    discovery_topic: str,
) -> None:
    """Test sending in invalid JSON."""
    await mqtt_mock_entry()
    with patch(
        "homeassistant.components.mqtt.discovery.async_dispatcher_send"
    ) as mock_dispatcher_send:
        mock_dispatcher_send = AsyncMock(return_value=None)

        async_fire_mqtt_message(hass, discovery_topic, "not json")
        await hass.async_block_till_done()
        assert (
            f"Unable to parse JSON discovery payload on topic '{discovery_topic}': "
            "'not json'" in caplog.text
        )
        assert not mock_dispatcher_send.called


@pytest.mark.parametrize(
    "domain", ["tag", "device_automation", Platform.SENSOR, Platform.LIGHT]
)
@pytest.mark.no_fail_on_log_exception
async def test_discovery_schema_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    domain: Platform | str,
) -> None:
    """Test unexpected error JSON config."""
    with patch(
        f"homeassistant.components.mqtt.{domain}.DISCOVERY_SCHEMA",
        side_effect=AttributeError("Attribute abc not found"),
    ):
        await mqtt_mock_entry()
        async_fire_mqtt_message(
            hass,
            f"homeassistant/{domain}/bla/config",
            '{"name": "Beer", "some_topic": "bla"}',
        )
        await hass.async_block_till_done()
        assert "AttributeError: Attribute abc not found" in caplog.text


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        pytest.param(
            '{"name": "abc", "state_topic": "home/alarm", '
            '"command_topic": "home/alarm/set", '
            '"qos": "some_invalid_value"}',
            "Error 'expected int at 'qos''",
            id="qos",
        ),
        pytest.param(
            '{"name": "abc", "state_topic": "home/alarm", '
            '"command_topic": "home/alarm/set", '
            '"encoding": "unknown-encoding"}',
            "Error 'Unknown payload encoding 'unknown-encoding' at 'encoding''",
            id="encoding",
        ),
    ],
)
async def test_invalid_config(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    payload: str,
    error: str,
) -> None:
    """Test sending in JSON that violates the platform schema."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass, "homeassistant/alarm_control_panel/bla/config", payload
    )
    await hass.async_block_till_done()
    assert error in caplog.text
    assert hass.states.get("alarm_control_panel.abc") is None


async def test_rejected_discovery_update_is_validated_again(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a rejected discovery update is validated again when received again."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/bla/config",
        '{"name": "Beer", "state_topic": "test-topic"}',
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.beer") is not None

    invalid_payload = '{"name": "Milk", "state_topic": "test-topic", "qos": "x"}'
    for _ in range(2):
        async_fire_mqtt_message(
            hass, "homeassistant/sensor/bla/config", invalid_payload
        )
        await hass.async_block_till_done()
    assert caplog.text.count("Error 'expected int at 'qos''") == 2
    state = hass.states.get("sensor.beer")
    assert state is not None
    assert state.name == "Beer"


async def test_invalid_device_discovery_config(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test JSON violating schema when device or platform key missing."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device/bla/config",
        '{ "o": {"name": "foobar"}, "cmps": '
        '{ "acp1": {"name": "abc", "state_topic": "home/alarm", '
        '"unique_id": "very_unique",'
        '"command_topic": "home/alarm/set", '
        '"platform":"alarm_control_panel"}}}',
    )
    await hass.async_block_till_done()
    assert (
        "Invalid MQTT device discovery payload for bla, "
        "required key not provided at 'device'" in caplog.text
    )

    caplog.clear()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device/bla/config",
        '{ "o": {"name": "foobar"}, "dev": {"identifiers": ["ABDE03"]}, '
        '"cmps": { "acp1": {"name": "abc", "state_topic": "home/alarm", '
        '"command_topic": "home/alarm/set" }}}',
    )
    await hass.async_block_till_done()
    assert (
        "Invalid MQTT device discovery payload for bla, "
        "required key not provided at 'components.acp1.platform'" in caplog.text
    )

    caplog.clear()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device/bla/config",
        '{ "o": {"name": "foobar"}, "dev": {"identifiers": ["ABDE03"]}, "cmps": ""}',
    )
    await hass.async_block_till_done()
    assert (
        "Invalid MQTT device discovery payload for bla, "
        "expected a mapping at 'components'" in caplog.text
    )


async def test_only_valid_components(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for a valid component."""
    await mqtt_mock_entry()
    with patch(
        "homeassistant.components.mqtt.discovery.async_dispatcher_send"
    ) as mock_dispatcher_send:
        invalid_component = "timer"

        mock_dispatcher_send = AsyncMock(return_value=None)

        async_fire_mqtt_message(
            hass, f"homeassistant/{invalid_component}/bla/config", "{}"
        )

    await hass.async_block_till_done()

    assert not mock_dispatcher_send.called


@pytest.mark.parametrize(
    ("discovery_topic", "discovery_hash"),
    [
        ("homeassistant/binary_sensor/bla/config", ("binary_sensor", "bla")),
        ("homeassistant/binary_sensor/node/bla/config", ("binary_sensor", "node bla")),
    ],
    ids=["without_node", "with_node"],
)
async def test_correct_config_discovery_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    discovery_topic: str,
    discovery_hash: tuple[str, str],
) -> None:
    """Test sending in correct JSON."""
    await mqtt_mock_entry()
    config_init = {
        "name": "Beer",
        "state_topic": "test-topic",
        "unique_id": "bla001",
        "device": {"identifiers": "0AFFD2", "name": "test_device1"},
        "o": {"name": "foobar"},
    }
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        json.dumps(config_init),
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_device1_beer")

    assert state is not None
    assert state.name == "test_device1 Beer"
    assert discovery_hash in hass.data["mqtt"].discovery_already_discovered

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    assert device_entry.name == "test_device1"

    # Update the device and component
    config_update = {
        "name": "Milk",
        "state_topic": "test-topic",
        "unique_id": "bla001",
        "device": {"identifiers": "0AFFD2", "name": "test_device2"},
        "o": {"name": "foobar"},
    }
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        json.dumps(config_update),
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_device1_beer")

    assert state is not None
    assert state.name == "test_device2 Milk"
    assert discovery_hash in hass.data["mqtt"].discovery_already_discovered

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    assert device_entry.name == "test_device2"

    # Remove the device and component
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        "",
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_device1_beer")

    assert state is None

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is None


@pytest.mark.parametrize(
    ("discovery_topic", "discovery_hash"),
    [
        ("homeassistant/device/some_id/config", ("binary_sensor", "some_id bla")),
        (
            "homeassistant/device/node_id/some_id/config",
            ("binary_sensor", "some_id node_id bla"),
        ),
    ],
    ids=["without_node", "with_node"],
)
async def test_correct_config_discovery_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    discovery_topic: str,
    discovery_hash: tuple[str, str],
) -> None:
    """Test sending in correct JSON."""
    await mqtt_mock_entry()
    config_init = {
        "cmps": {
            "bla": {
                "platform": "binary_sensor",
                "name": "Beer",
                "state_topic": "test-topic",
                "unique_id": "bla001",
            },
        },
        "device": {"identifiers": "0AFFD2", "name": "test_device1"},
        "o": {"name": "foobar"},
    }
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        json.dumps(config_init),
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_device1_beer")

    assert state is not None
    assert state.name == "test_device1 Beer"
    assert discovery_hash in hass.data["mqtt"].discovery_already_discovered

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    assert device_entry.name == "test_device1"

    # Update the device and component
    config_update = {
        "cmps": {
            "bla": {
                "platform": "binary_sensor",
                "name": "Milk",
                "state_topic": "test-topic",
                "unique_id": "bla001",
            },
        },
        "device": {"identifiers": "0AFFD2", "name": "test_device2"},
        "o": {"name": "foobar"},
    }
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        json.dumps(config_update),
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_device1_beer")

    assert state is not None
    assert state.name == "test_device2 Milk"
    assert discovery_hash in hass.data["mqtt"].discovery_already_discovered

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    assert device_entry.name == "test_device2"

    # Remove the device and component
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        "",
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_device1_beer")

    assert state is None

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is None


@pytest.mark.parametrize(
    ("discovery_topic", "payloads", "discovery_id"),
    [
        (
            "homeassistant/binary_sensor/bla/config",
            (
                '{"name":"Beer","state_topic": "test-topic",'
                '"unique_id": "very_unique1",'
                '"o":{"name":"bla2mqtt","sw":"1.0"},'
                '"dev":{"identifiers":["bla"],"name": "bla"}}',
                '{"name":"Milk","state_topic": "test-topic",'
                '"unique_id": "very_unique1",'
                '"o":{"name":"bla2mqtt","sw":"1.1",'
                '"url":"https://bla2mqtt.example.com/support"},'
                '"dev":{"identifiers":["bla"],"name": "bla"}}',
            ),
            "bla",
        ),
        (
            "homeassistant/device/bla/config",
            (
                '{"cmps":{"bin_sens1":{"platform":"binary_sensor",'
                '"unique_id": "very_unique1",'
                '"name":"Beer","state_topic": "test-topic"}},'
                '"o":{"name":"bla2mqtt","sw":"1.0"},'
                '"dev":{"identifiers":["bla"],"name": "bla"}}',
                '{"cmps":{"bin_sens1":{"platform":"binary_sensor",'
                '"unique_id": "very_unique1",'
                '"name":"Milk","state_topic": "test-topic"}},'
                '"o":{"name":"bla2mqtt","sw":"1.1",'
                '"url":"https://bla2mqtt.example.com/support"},'
                '"dev":{"identifiers":["bla"],"name": "bla"}}',
            ),
            "bla bin_sens1",
        ),
    ],
)
async def test_discovery_integration_info(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    discovery_topic: str,
    payloads: tuple[str, str],
    discovery_id: str,
) -> None:
    """Test discovery of integration info."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        payloads[0],
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.bla_beer")

    assert state is not None
    assert state.name == "bla Beer"

    assert (
        "Processing device discovery for 'bla' from external "
        "application bla2mqtt, version: 1.0"
        in caplog.text
        or f"Found new component: binary_sensor {discovery_id}"
        " from external application bla2mqtt, version: 1.0"
        in caplog.text
    )
    caplog.clear()

    # Send an update and add support url
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        payloads[1],
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.bla_beer")

    assert state is not None
    assert state.name == "bla Milk"

    assert (
        f"Component has already been discovered: binary_sensor {discovery_id}"
        in caplog.text
    )


@pytest.mark.parametrize(
    ("single_configs", "device_discovery_topic", "device_config"),
    [(TEST_SINGLE_CONFIGS, TEST_DEVICE_DISCOVERY_TOPIC, TEST_DEVICE_CONFIG)],
)
async def test_discovery_migration_to_device_base(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    tag_mock: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    single_configs: list[tuple[str, dict[str, Any]]],
    device_discovery_topic: str,
    device_config: dict[str, Any],
) -> None:
    """Test the migration of single discovery to device discovery."""
    await mqtt_mock_entry()

    # Discovery single config schema
    for discovery_topic, config in single_configs:
        payload = json.dumps(config)
        async_fire_mqtt_message(
            hass,
            discovery_topic,
            payload,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    await help_check_discovered_items(hass, device_registry, tag_mock)

    # Try to migrate to device based discovery without migrate_discovery flag
    payload = json.dumps(device_config)
    async_fire_mqtt_message(
        hass,
        device_discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    assert (
        "Received a conflicting MQTT discovery message for device_automation "
        "'0AFFD2 bla1' which was previously discovered on topic homeassistant/"
        "device_automation/0AFFD2/bla1/config from external application Foo2Mqtt, "
        "version: 1.40.2; the conflicting discovery message was received on topic "
        "homeassistant/device/0AFFD2/config from external application Foo2Mqtt, "
        "version: 1.50.0; for support visit https://www.foo2mqtt.io" in caplog.text
    )
    assert (
        "Received a conflicting MQTT discovery message for entity sensor."
        "test_device_mqtt_sensor; the entity was previously discovered on topic "
        "homeassistant/sensor/0AFFD2/bla2/config from external application Foo2Mqtt, "
        "version: 1.40.2; the conflicting discovery message was received on topic "
        "homeassistant/device/0AFFD2/config from external application Foo2Mqtt, "
        "version: 1.50.0; for support visit https://www.foo2mqtt.io" in caplog.text
    )
    assert (
        "Received a conflicting MQTT discovery message for tag '0AFFD2 bla3' which "
        "was previously discovered on topic homeassistant/tag/0AFFD2/bla3/config "
        "from external application Foo2Mqtt, version: 1.40.2; the conflicting "
        "discovery message was received on topic homeassistant/device/0AFFD2/config "
        "from external application Foo2Mqtt, version: 1.50.0; for support visit "
        "https://www.foo2mqtt.io" in caplog.text
    )

    # Check we still have our mqtt items
    await help_check_discovered_items(hass, device_registry, tag_mock)

    # Test Enable discovery migration
    # Discovery single config schema
    caplog.clear()
    for discovery_topic, _ in single_configs:
        # migr_discvry is abbreviation for migrate_discovery
        payload = json.dumps({"migr_discvry": True})
        async_fire_mqtt_message(
            hass,
            discovery_topic,
            payload,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Assert we still have our device entry
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    # Check our trigger was unloaden
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert len(triggers) == 0
    # Check the sensor was unloaded
    state = hass.states.get("sensor.test_device_mqtt_sensor")
    assert state is None
    # Check the entity registry entry is retained
    assert entity_registry.async_is_registered("sensor.test_device_mqtt_sensor")

    assert (
        "Migration to MQTT device discovery schema started for device_automation "
        "'0AFFD2 bla1' from external application Foo2Mqtt, version: 1.40.2 on topic "
        "homeassistant/device_automation/0AFFD2/bla1/config. To complete migration, "
        "publish a device discovery message with device_automation '0AFFD2 bla1'. "
        "After completed migration, publish an empty (retained) payload to "
        "homeassistant/device_automation/0AFFD2/bla1/config" in caplog.text
    )
    assert (
        "Migration to MQTT device discovery schema started for entity sensor."
        "test_device_mqtt_sensor from external application Foo2Mqtt, version: 1.40.2 "
        "on topic homeassistant/sensor/0AFFD2/bla2/config. To complete migration, "
        "publish a device discovery message with sensor entity '0AFFD2 bla2'. After "
        "completed migration, publish an empty (retained) payload to "
        "homeassistant/sensor/0AFFD2/bla2/config" in caplog.text
    )

    # Migrate to device based discovery
    caplog.clear()
    payload = json.dumps(device_config)
    async_fire_mqtt_message(
        hass,
        device_discovery_topic,
        payload,
    )
    await hass.async_block_till_done()

    caplog.clear()
    for _ in range(2):
        # Test publishing an empty payload twice to the migrated discovery topics
        # does not remove the migrated items
        for discovery_topic, _ in single_configs:
            async_fire_mqtt_message(
                hass,
                discovery_topic,
                "",
            )
        await hass.async_block_till_done()
        await hass.async_block_till_done()

        # Check we still have our mqtt items after publishing an
        # empty payload to the old discovery topics
        await help_check_discovered_items(hass, device_registry, tag_mock)

    # Check we cannot accidentally migrate back and remove the items
    caplog.clear()
    for discovery_topic, config in single_configs:
        payload = json.dumps(config)
        async_fire_mqtt_message(
            hass,
            discovery_topic,
            payload,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert (
        "Received a conflicting MQTT discovery message for device_automation "
        "'0AFFD2 bla1' which was previously discovered on topic homeassistant/device"
        "/0AFFD2/config from external application Foo2Mqtt, version: 1.50.0; the "
        "conflicting discovery message was received on topic homeassistant/"
        "device_automation/0AFFD2/bla1/config from external application Foo2Mqtt, "
        "version: 1.40.2; for support visit https://www.foo2mqtt.io" in caplog.text
    )
    assert (
        "Received a conflicting MQTT discovery message for entity sensor."
        "test_device_mqtt_sensor; the entity was previously discovered on topic "
        "homeassistant/device/0AFFD2/config from external application Foo2Mqtt, "
        "version: 1.50.0; the conflicting discovery message was received on topic "
        "homeassistant/sensor/0AFFD2/bla2/config from external application Foo2Mqtt, "
        "version: 1.40.2; for support visit https://www.foo2mqtt.io" in caplog.text
    )
    assert (
        "Received a conflicting MQTT discovery message for tag '0AFFD2 bla3' which was "
        "previously discovered on topic homeassistant/device/0AFFD2/config from "
        "external application Foo2Mqtt, version: 1.50.0; the conflicting discovery "
        "message was received on topic homeassistant/tag/0AFFD2/bla3/config from "
        "external application Foo2Mqtt, version: 1.40.2; for support visit "
        "https://www.foo2mqtt.io" in caplog.text
    )

    caplog.clear()
    for discovery_topic, config in single_configs:
        payload = json.dumps(config)
        async_fire_mqtt_message(
            hass,
            discovery_topic,
            "",
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Check we still have our mqtt items after publishing an
    # empty payload to the old discovery topics
    await help_check_discovered_items(hass, device_registry, tag_mock)

    # Check we can remove the config using the new discovery topic
    async_fire_mqtt_message(
        hass,
        device_discovery_topic,
        "",
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    # Check the device was removed as all device components were removed
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is None
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    "config",
    [
        {"state_topic": "foobar/sensors/bla2/state", "name": "none_test"},
        {
            "state_topic": "foobar/sensors/bla2/state",
            "name": "none_test",
            "unique_id": "very_unique",
        },
        {
            "state_topic": "foobar/sensors/bla2/state",
            "device": {"identifiers": ["0AFFD2"], "name": "none_test"},
        },
    ],
)
async def test_discovery_migration_unique_id(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    config: dict[str, Any],
) -> None:
    """Test entity has a unique_id and device context when migrating."""
    await mqtt_mock_entry()

    discovery_topic = "homeassistant/sensor/0AFFD2/bla2/config"

    # Discovery with single config schema
    payload = json.dumps(config)
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Try discovery migration
    payload = json.dumps({"migr_discvry": True})
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Assert the migration attempt fails
    assert "Discovery migration is not possible" in caplog.text


@pytest.mark.parametrize(
    ("single_configs", "device_discovery_topic", "device_config"),
    [(TEST_SINGLE_CONFIGS, TEST_DEVICE_DISCOVERY_TOPIC, TEST_DEVICE_CONFIG)],
)
async def test_discovery_rollback_to_single_base(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    tag_mock: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    single_configs: list[tuple[str, dict[str, Any]]],
    device_discovery_topic: str,
    device_config: dict[str, Any],
) -> None:
    """Test the rollback of device discovery to a single component discovery."""
    await mqtt_mock_entry()

    # Start device based discovery
    # any single component discovery will be migrated
    payload = json.dumps(device_config)
    async_fire_mqtt_message(
        hass,
        device_discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    await help_check_discovered_items(hass, device_registry, tag_mock)

    # Migrate to single component discovery
    # Test the schema
    caplog.clear()
    payload = json.dumps({"migrate_discovery": "invalid"})
    async_fire_mqtt_message(
        hass,
        device_discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    assert "Invalid MQTT device discovery payload for 0AFFD2" in caplog.text

    # Set the correct migrate_discovery flag in the device payload
    # to allow rollback
    payload = json.dumps({"migrate_discovery": True})
    async_fire_mqtt_message(
        hass,
        device_discovery_topic,
        payload,
    )
    await hass.async_block_till_done()

    # Check the log messages
    assert (
        "Rollback to MQTT platform discovery schema started for entity sensor."
        "test_device_mqtt_sensor from external application Foo2Mqtt, version: 1.50.0 "
        "on topic homeassistant/device/0AFFD2/config. To complete rollback, publish a "
        "platform discovery message with sensor entity '0AFFD2 bla2'. After completed "
        "rollback, publish an empty (retained) payload to "
        "homeassistant/device/0AFFD2/config" in caplog.text
    )
    assert (
        "Rollback to MQTT platform discovery schema started for device_automation "
        "'0AFFD2 bla1' from external application Foo2Mqtt, version: 1.50.0 on topic "
        "homeassistant/device/0AFFD2/config. To complete rollback, publish a platform "
        "discovery message with device_automation '0AFFD2 bla1'. After completed "
        "rollback, publish an empty (retained) payload to "
        "homeassistant/device/0AFFD2/config" in caplog.text
    )

    # Assert we still have our device entry
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    # Check our trigger was unloaded
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert len(triggers) == 0
    # Check the sensor was unloaded
    state = hass.states.get("sensor.test_device_mqtt_sensor")
    assert state is None
    # Check the entity registry entry is retained
    assert entity_registry.async_is_registered("sensor.test_device_mqtt_sensor")

    # Publish the new component based payloads
    # to switch back to component based discovery
    for discovery_topic, config in single_configs:
        payload = json.dumps(config)
        async_fire_mqtt_message(
            hass,
            discovery_topic,
            payload,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Check we still have our mqtt items
    # await help_check_discovered_items(hass, device_registry, tag_mock)

    for _ in range(2):
        # Test publishing an empty payload twice to the migrated discovery topic
        # does not remove the migrated items
        async_fire_mqtt_message(
            hass,
            device_discovery_topic,
            "",
        )
        await hass.async_block_till_done()
        await hass.async_block_till_done()

        # Check we still have our mqtt items after publishing an
        # empty payload to the old discovery topics
        await help_check_discovered_items(hass, device_registry, tag_mock)

    # Check we cannot accidentally migrate back and remove the items
    payload = json.dumps(device_config)
    async_fire_mqtt_message(
        hass,
        device_discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Check we still have our mqtt items after publishing an
    # empty payload to the old discovery topics
    await help_check_discovered_items(hass, device_registry, tag_mock)

    # Check we can remove the the config using the new discovery topics
    for discovery_topic, config in single_configs:
        payload = json.dumps(config)
        async_fire_mqtt_message(
            hass,
            discovery_topic,
            "",
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    # Check the device was removed as all device components were removed
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is None


@pytest.mark.parametrize(
    ("discovery_topic", "payload"),
    [
        (
            "homeassistant/binary_sensor/bla/config",
            '{"state_topic": "test-topic",'
            '"name":"bla","unique_id":"very_unique1",'
            '"avty": {"topic": "avty-topic"},'
            '"o":{"name":"bla2mqtt","sw":"1.0"},'
            '"dev":{"identifiers":["bla"],"name":"Beer"}}',
        ),
        (
            "homeassistant/device/bla/config",
            '{"cmps":{"bin_sens1":{"platform":"binary_sensor",'
            '"name":"bla","unique_id":"very_unique1",'
            '"state_topic": "test-topic"}},'
            '"avty": {"topic": "avty-topic"},'
            '"o":{"name":"bla2mqtt","sw":"1.0"},'
            '"dev":{"identifiers":["bla"],"name":"Beer"}}',
        ),
    ],
    ids=["component", "device"],
)
async def test_discovery_availability(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    discovery_topic: str,
    payload: str,
) -> None:
    """Test device discovery with shared availability mapping."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.beer_bla")
    assert state is not None
    assert state.name == "Beer bla"
    assert state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(
        hass,
        "avty-topic",
        "online",
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.beer_bla")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(
        hass,
        "test-topic",
        "ON",
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.beer_bla")
    assert state is not None
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("discovery_topic", "payload"),
    [
        (
            "homeassistant/device/bla/config",
            '{"cmps":{"bin_sens1":{"platform":"binary_sensor",'
            '"unique_id":"very_unique",'
            '"avty": {"topic": "avty-topic-component"},'
            '"name":"Beer","state_topic": "test-topic"}},'
            '"avty": {"topic": "avty-topic-device"},'
            '"o":{"name":"bla2mqtt","sw":"1.0"},"dev":{"identifiers":["bla"]}}',
        ),
        (
            "homeassistant/device/bla/config",
            '{"cmps":{"bin_sens1":{"platform":"binary_sensor",'
            '"unique_id":"very_unique",'
            '"availability_topic": "avty-topic-component",'
            '"name":"Beer","state_topic": "test-topic"}},'
            '"availability_topic": "avty-topic-device",'
            '"o":{"name":"bla2mqtt","sw":"1.0"},"dev":{"identifiers":["bla"]}}',
        ),
    ],
    ids=["test1", "test2"],
)
async def test_discovery_component_availability_overridden(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    discovery_topic: str,
    payload: str,
) -> None:
    """Test device discovery with overridden shared availability mapping."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.mqtt_beer")
    assert state is not None
    assert state.name == "MQTT Beer"
    assert state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(
        hass,
        "avty-topic-device",
        "online",
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.mqtt_beer")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(
        hass,
        "avty-topic-component",
        "online",
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.mqtt_beer")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(
        hass,
        "test-topic",
        "ON",
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.mqtt_beer")
    assert state is not None
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("discovery_topic", "config_message", "error_message"),
    [
        (
            "homeassistant/binary_sensor/bla/config",
            '{ "name": "Beer", "unique_id": "very_unique", '
            '"state_topic": "test-topic", "o": "bla2mqtt" }',
            "Unable to parse origin information from discovery message",
        ),
        (
            "homeassistant/binary_sensor/bla/config",
            '{ "name": "Beer", "unique_id": "very_unique", '
            '"state_topic": "test-topic", "o": 2.0 }',
            "Unable to parse origin information from discovery message",
        ),
        (
            "homeassistant/binary_sensor/bla/config",
            '{ "name": "Beer", "unique_id": "very_unique", '
            '"state_topic": "test-topic", "o": null }',
            "Unable to parse origin information from discovery message",
        ),
        (
            "homeassistant/binary_sensor/bla/config",
            '{ "name": "Beer", "unique_id": "very_unique", '
            '"state_topic": "test-topic", "o": {"sw": "bla2mqtt"} }',
            "Unable to parse origin information from discovery message",
        ),
        (
            "homeassistant/device/bla/config",
            '{"dev":{"identifiers":["bs1"]},"cmps":{"bs1":'
            '{"platform":"binary_sensor","name":"Beer","unique_id": "very_unique",'
            '"state_topic":"test-topic"}},"o": "bla2mqtt"}',
            "Invalid MQTT device discovery payload for bla, "
            "expected a mapping at 'origin'",
        ),
        (
            "homeassistant/device/bla/config",
            '{"dev":{"identifiers":["bs1"]},"cmps":{"bs1":'
            '{"platform":"binary_sensor","name":"Beer","unique_id": "very_unique",'
            '"state_topic":"test-topic"}},"o": 2.0}',
            "Invalid MQTT device discovery payload for bla, "
            "expected a mapping at 'origin'",
        ),
        (
            "homeassistant/device/bla/config",
            '{"dev":{"identifiers":["bs1"]},"cmps":{"bs1":'
            '{"platform":"binary_sensor","name":"Beer","unique_id": "very_unique",'
            '"state_topic":"test-topic"}},"o": null}',
            "Invalid MQTT device discovery payload for bla, "
            "expected a mapping at 'origin'",
        ),
        (
            "homeassistant/device/bla/config",
            '{"dev":{"identifiers":["bs1"]},"cmps":{"bs1":'
            '{"platform":"binary_sensor","name":"Beer","unique_id": "very_unique",'
            '"state_topic":"test-topic"}},"o": {"sw": "bla2mqtt"}}',
            "Invalid MQTT device discovery payload for bla, "
            "required key not provided at 'origin.name'",
        ),
    ],
)
async def test_discovery_with_invalid_integration_info(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    discovery_topic: str,
    config_message: str,
    error_message: str,
) -> None:
    """Test sending in correct JSON."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, discovery_topic, config_message)
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.beer")

    assert state is None
    assert error_message in caplog.text


async def test_discover_fan(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test discovering an MQTT fan."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/fan/bla/config",
        '{ "name": "Beer", "command_topic": "test_topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("fan.beer")

    assert state is not None
    assert state.name == "Beer"
    assert ("fan", "bla") in hass.data["mqtt"].discovery_already_discovered


async def test_discover_climate(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test discovering an MQTT climate component."""
    await mqtt_mock_entry()
    data = (
        '{ "name": "ClimateTest",'
        '  "current_temperature_topic": "climate/bla/current_temp",'
        '  "temperature_command_topic": "climate/bla/target_temp" }'
    )

    async_fire_mqtt_message(hass, "homeassistant/climate/bla/config", data)
    await hass.async_block_till_done()

    state = hass.states.get("climate.ClimateTest")

    assert state is not None
    assert state.name == "ClimateTest"
    assert ("climate", "bla") in hass.data["mqtt"].discovery_already_discovered


async def test_discover_alarm_control_panel(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test discovering an MQTT alarm control panel component."""
    await mqtt_mock_entry()
    data = (
        '{ "name": "AlarmControlPanelTest",'
        '  "state_topic": "test_topic",'
        '  "command_topic": "test_topic" }'
    )

    async_fire_mqtt_message(hass, "homeassistant/alarm_control_panel/bla/config", data)
    await hass.async_block_till_done()

    state = hass.states.get("alarm_control_panel.AlarmControlPanelTest")

    assert state is not None
    assert state.name == "AlarmControlPanelTest"
    assert ("alarm_control_panel", "bla") in hass.data[
        "mqtt"
    ].discovery_already_discovered


async def test_discovery_with_default_entity_id_for_previous_deleted_entity(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test discovering an MQTT entity with default_entity_id and unique_id."""

    topic = "homeassistant/sensor/object/bla/config"
    config = (
        '{ "name": "Hello World 11", "unique_id": "very_unique", '
        '"def_ent_id": "sensor.hello_id", "state_topic": "test-topic" }'
    )
    new_config = (
        '{ "name": "Hello World 11", "unique_id": "very_unique", '
        '"def_ent_id": "sensor.updated_hello_id", "state_topic": "test-topic" }'
    )
    initial_entity_id = "sensor.hello_id"
    new_entity_id = "sensor.updated_hello_id"
    later_entity_id = "sensor.later_hello_id"
    name = "Hello World 11"
    domain = "sensor"

    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, topic, config)
    await hass.async_block_till_done()

    state = hass.states.get(initial_entity_id)

    assert state is not None
    assert state.name == name
    assert (domain, "object bla") in hass.data["mqtt"].discovery_already_discovered

    # Delete the entity
    async_fire_mqtt_message(hass, topic, "")
    await hass.async_block_till_done()
    assert (domain, "object bla") not in hass.data["mqtt"].discovery_already_discovered

    # Rediscover with new default_entity_id
    async_fire_mqtt_message(hass, topic, new_config)
    await hass.async_block_till_done()

    state = hass.states.get(new_entity_id)

    assert state is not None
    assert state.name == name
    assert (domain, "object bla") in hass.data["mqtt"].discovery_already_discovered

    # Assert the entity ID can be changed later
    entity_registry.async_update_entity(new_entity_id, new_entity_id=later_entity_id)
    await hass.async_block_till_done()
    state = hass.states.get(later_entity_id)

    assert state is not None
    assert state.name == name


async def test_discovery_incl_nodeid(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test sending in correct JSON with optional node_id included."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/my_node_id/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.beer")

    assert state is not None
    assert state.name == "Beer"
    assert ("binary_sensor", "my_node_id bla") in hass.data[
        "mqtt"
    ].discovery_already_discovered


async def test_non_duplicate_discovery(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for a non duplicate component."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.beer")
    state_duplicate = hass.states.get("binary_sensor.beer1")

    assert state is not None
    assert state.name == "Beer"
    assert state_duplicate is None
    assert "Component has already been discovered: binary_sensor bla" in caplog.text


async def test_removal(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test removal of component through empty discovery message."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.beer")
    assert state is not None

    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla/config", "")
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.beer")
    assert state is None


async def test_rediscover(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test rediscover of removed component."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.beer")
    assert state is not None

    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla/config", "")
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.beer")
    assert state is None

    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.beer")
    assert state is not None


async def test_rapid_rediscover(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test immediate rediscover of removed component."""
    await mqtt_mock_entry()
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.beer")
    assert state is not None
    assert len(events) == 1

    # Removal immediately followed by rediscover
    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla/config", "")
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla/config", "")
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Milk", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids("binary_sensor")) == 1
    state = hass.states.get("binary_sensor.milk")
    assert state is not None

    assert len(events) == 5
    # Remove the entity
    assert events[1].data["entity_id"] == "binary_sensor.beer"
    assert events[1].data["new_state"] is None
    # Add the entity
    assert events[2].data["entity_id"] == "binary_sensor.beer"
    assert events[2].data["old_state"] is None
    # Remove the entity
    assert events[3].data["entity_id"] == "binary_sensor.beer"
    assert events[3].data["new_state"] is None
    # Add the entity
    assert events[4].data["entity_id"] == "binary_sensor.milk"
    assert events[4].data["old_state"] is None


async def test_rapid_rediscover_unique(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test immediate rediscover of removed component."""
    await mqtt_mock_entry()
    events = []

    @callback
    def test_callback(event: Event) -> None:
        """Verify event got called."""
        events.append(event)

    hass.bus.async_listen(EVENT_STATE_CHANGED, test_callback)

    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla2/config",
        '{ "name": "Ale", "state_topic": "test-topic", "unique_id": "very_unique" }',
    )
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.ale")
    assert state is not None
    assert len(events) == 1

    # Duplicate unique_id, immediately followed by correct unique_id
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic", "unique_id": "very_unique" }',
    )
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic", "unique_id": "even_uniquer" }',
    )
    # Removal, immediately followed by rediscover
    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla/config", "")
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Milk", "state_topic": "test-topic", "unique_id": "even_uniquer" }',
    )
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids("binary_sensor")) == 2
    state = hass.states.get("binary_sensor.ale")
    assert state is not None
    state = hass.states.get("binary_sensor.beer")
    assert state is not None
    state = hass.states.get("binary_sensor.milk")
    assert state is None

    assert len(events) == 4
    # Add the entity
    assert events[1].data["entity_id"] == "binary_sensor.beer"
    assert events[1].data["old_state"] is None
    # Remove the entity
    assert events[2].data["entity_id"] == "binary_sensor.beer"
    assert events[2].data["new_state"] is None
    # Add the entity
    assert events[3].data["entity_id"] == "binary_sensor.beer"
    assert events[3].data["old_state"] is None


async def test_rapid_reconfigure(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test immediate reconfigure of added component."""
    await mqtt_mock_entry()
    events = []

    @callback
    def test_callback(event: Event) -> None:
        """Verify event got called."""
        events.append(event)

    hass.bus.async_listen(EVENT_STATE_CHANGED, test_callback)

    # Discovery immediately followed by reconfig
    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla/config", "")
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic1" }',
    )
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Milk", "state_topic": "test-topic2" }',
    )
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Wine", "state_topic": "test-topic3" }',
    )
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids("binary_sensor")) == 1
    state = hass.states.get("binary_sensor.beer")
    assert state is not None

    assert len(events) == 3
    # Add the entity
    assert events[0].data["entity_id"] == "binary_sensor.beer"
    assert events[0].data["old_state"] is None
    assert events[0].data["new_state"].attributes["friendly_name"] == "Beer"
    # Update the entity
    assert events[1].data["entity_id"] == "binary_sensor.beer"
    assert events[1].data["new_state"] is not None
    assert events[1].data["old_state"] is not None
    assert events[1].data["new_state"].attributes["friendly_name"] == "Milk"
    # Update the entity
    assert events[2].data["entity_id"] == "binary_sensor.beer"
    assert events[2].data["new_state"] is not None
    assert events[2].data["old_state"] is not None
    assert events[2].data["new_state"].attributes["friendly_name"] == "Wine"


async def test_discovery_update_unsubscribes_removed_topics(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test topics removed by a discovery update are unsubscribed."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/cover/bla/config",
        '{ "name": "test", "command_topic": "command-topic",'
        ' "state_topic": "state-topic", "json_attributes_topic": "attr-topic" }',
    )
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "state-topic", "open")
    state = hass.states.get("cover.test")
    assert state is not None
    assert state.state == "open"

    # Only the attributes subscription remains after the update
    async_fire_mqtt_message(
        hass,
        "homeassistant/cover/bla/config",
        '{ "name": "test", "command_topic": "command-topic",'
        ' "json_attributes_topic": "attr-topic" }',
    )
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "state-topic", "closed")
    async_fire_mqtt_message(hass, "attr-topic", '{ "val": "100" }')
    state = hass.states.get("cover.test")
    assert state is not None
    assert state.state == "open"
    assert state.attributes["val"] == "100"


async def test_discovery_update_queued_until_initial_state(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test a queued discovery update is applied only after the initial state exists.

    The discovery is acknowledged caller-side, after async_add_entities returns,
    so an update queued for the same discovery hash while the entity add is still
    in progress must not drain into an entity that has no state yet.
    """
    await mqtt_mock_entry()
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    add_started = asyncio.Event()
    allow_add = asyncio.Event()
    original_async_added_to_hass = MqttEntity.async_added_to_hass

    async def _blocked_async_added_to_hass(self: MqttEntity) -> None:
        add_started.set()
        await allow_add.wait()
        await original_async_added_to_hass(self)

    with patch.object(MqttEntity, "async_added_to_hass", _blocked_async_added_to_hass):
        async_fire_mqtt_message(
            hass,
            "homeassistant/binary_sensor/bla/config",
            '{ "name": "Beer", "state_topic": "test-topic" }',
        )
        # Wait until the first entity add is blocked before its state is written
        await add_started.wait()

        # A second payload for the same discovery hash is queued while the add
        # is still in progress
        async_fire_mqtt_message(
            hass,
            "homeassistant/binary_sensor/bla/config",
            '{ "name": "Milk", "state_topic": "test-topic" }',
        )

        # The initial state does not exist yet and the queued update is not applied
        assert hass.states.get("binary_sensor.beer") is None
        assert not events

        allow_add.set()
        await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids("binary_sensor")) == 1
    state = hass.states.get("binary_sensor.beer")
    assert state is not None
    assert state.attributes["friendly_name"] == "Milk"

    # The initial state was written first, then the queued update was applied
    assert len(events) == 2
    assert events[0].data["entity_id"] == "binary_sensor.beer"
    assert events[0].data["old_state"] is None
    assert events[0].data["new_state"].attributes["friendly_name"] == "Beer"
    assert events[1].data["entity_id"] == "binary_sensor.beer"
    assert events[1].data["old_state"].attributes["friendly_name"] == "Beer"
    assert events[1].data["new_state"].attributes["friendly_name"] == "Milk"


async def test_device_discovery_queued_update_keeps_other_components(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test a queued update of a component does not skip the other components."""
    await mqtt_mock_entry()
    add_started = asyncio.Event()
    allow_add = asyncio.Event()
    original_async_added_to_hass = MqttEntity.async_added_to_hass

    async def _blocked_async_added_to_hass(self: MqttEntity) -> None:
        add_started.set()
        await allow_add.wait()
        await original_async_added_to_hass(self)

    device_config = {
        "dev": {"ids": ["0AFFD2"], "name": "Test device"},
        "o": {"name": "Foo2Mqtt"},
        "cmps": {
            "beer": {
                "p": "binary_sensor",
                "name": "Beer",
                "stat_t": "test-topic",
                "uniq_id": "beer",
            }
        },
    }
    with patch.object(MqttEntity, "async_added_to_hass", _blocked_async_added_to_hass):
        async_fire_mqtt_message(
            hass, TEST_DEVICE_DISCOVERY_TOPIC, json.dumps(device_config)
        )
        await add_started.wait()

        # The update of the beer sensor is queued while it is added
        device_config["cmps"]["milk"] = {
            "p": "binary_sensor",
            "name": "Milk",
            "stat_t": "test-topic",
            "uniq_id": "milk",
        }
        async_fire_mqtt_message(
            hass, TEST_DEVICE_DISCOVERY_TOPIC, json.dumps(device_config)
        )
        allow_add.set()
        await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.test_device_beer") is not None
    assert hass.states.get("binary_sensor.test_device_milk") is not None


async def test_duplicate_removal(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for a non duplicate component."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/binary_sensor/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla/config", "")
    await hass.async_block_till_done()
    assert "Component has already been discovered: binary_sensor bla" in caplog.text
    caplog.clear()
    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla/config", "")
    await hass.async_block_till_done()

    assert "Component has already been discovered: binary_sensor bla" not in caplog.text


@pytest.mark.parametrize(
    ("discovery_payloads", "entity_ids"),
    [
        (
            {
                "homeassistant/sensor/sens1/config": "{"
                '"device":{"identifiers":["0AFFD2"]},'
                '"state_topic": "foobar/sensor1",'
                '"unique_id": "unique1",'
                '"name": "sensor1"'
                "}",
                "homeassistant/sensor/sens2/config": "{"
                '"device":{"identifiers":["0AFFD2"]},'
                '"state_topic": "foobar/sensor2",'
                '"unique_id": "unique2",'
                '"name": "sensor2"'
                "}",
            },
            ["sensor.mqtt_sensor1", "sensor.mqtt_sensor2"],
        ),
        (
            {
                "homeassistant/device/bla/config": "{"
                '"device":{"identifiers":["0AFFD2"]},'
                '"o": {"name": "foobar"},'
                '"cmps": {"sens1": {'
                '"platform": "sensor",'
                '"name": "sensor1",'
                '"state_topic": "foobar/sensor1",'
                '"unique_id": "unique1"'
                '},"sens2": {'
                '"platform": "sensor",'
                '"name": "sensor2",'
                '"state_topic": "foobar/sensor2",'
                '"unique_id": "unique2"'
                "}}}"
            },
            ["sensor.mqtt_sensor1", "sensor.mqtt_sensor2"],
        ),
    ],
)
async def test_cleanup_device_manual(
    hass: HomeAssistant,
    mock_debouncer: asyncio.Event,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    discovery_payloads: dict[str, str],
    entity_ids: list[str],
) -> None:
    """Test discovered device is cleaned up when entry removed from device."""
    mqtt_mock = await mqtt_mock_entry()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)

    mock_debouncer.clear()
    for discovery_topic, discovery_payload in discovery_payloads.items():
        async_fire_mqtt_message(hass, discovery_topic, discovery_payload)
    await mock_debouncer.wait()

    # Verify device and registry entries are created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    for entity_id in entity_ids:
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None

        state = hass.states.get(entity_id)
        assert state is not None

    # Remove MQTT from the device
    mock_debouncer.clear()
    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    await mock_debouncer.wait()
    await hass.async_block_till_done()

    # Verify device and registry entries are cleared
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is None
    entity_entry = entity_registry.async_get("sensor.mqtt_sensor")
    assert entity_entry is None

    # Verify state is removed
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state is None

    # Verify retained discovery topics have been cleared
    mqtt_mock.async_publish.assert_has_calls(
        [
            call(discovery_topic, None, 0, True, message_expiry_interval=None)
            for discovery_topic in discovery_payloads
        ]
    )

    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("discovery_topic", "discovery_payload", "entity_ids"),
    [
        (
            "homeassistant/sensor/bla/config",
            '{ "device":{"identifiers":["0AFFD2"]},'
            '  "state_topic": "foobar/sensor",'
            '  "unique_id": "unique" }',
            ["sensor.mqtt_mqtt_sensor"],
        ),
        (
            "homeassistant/device/bla/config",
            '{ "device":{"identifiers":["0AFFD2"]},'
            '  "o": {"name": "foobar"},'
            '  "cmps": {"sens1": {'
            '  "platform": "sensor",'
            '  "name": "sensor1",'
            '  "state_topic": "foobar/sensor1",'
            '  "unique_id": "unique1"'
            ' },"sens2": {'
            '  "platform": "sensor",'
            '  "name": "sensor2",'
            '  "state_topic": "foobar/sensor2",'
            '  "unique_id": "unique2"'
            "}}}",
            ["sensor.mqtt_sensor1", "sensor.mqtt_sensor2"],
        ),
    ],
)
async def test_cleanup_device_mqtt(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    discovery_topic: str,
    discovery_payload: str,
    entity_ids: list[str],
) -> None:
    """Test discovered device is cleaned up when removed through MQTT."""
    mqtt_mock = await mqtt_mock_entry()

    # set up an existing sensor first
    data = (
        '{ "device":{"identifiers":["0AFFD3"]},'
        '  "name": "sensor_base",'
        '  "state_topic": "foobar/sensor",'
        '  "unique_id": "unique_base" }'
    )
    base_discovery_topic = "homeassistant/sensor/bla_base/config"
    base_entity_id = "sensor.mqtt_sensor_base"
    async_fire_mqtt_message(hass, base_discovery_topic, data)
    await hass.async_block_till_done()

    # Verify the base entity has been created and it has a state
    base_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD3"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert base_device_entry is not None
    entity_entry = entity_registry.async_get(base_entity_id)
    assert entity_entry is not None
    state = hass.states.get(base_entity_id)
    assert state is not None

    async_fire_mqtt_message(hass, discovery_topic, discovery_payload)
    await hass.async_block_till_done()

    # Verify device and registry entries are created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    for entity_id in entity_ids:
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None

        state = hass.states.get(entity_id)
        assert state is not None

    async_fire_mqtt_message(hass, discovery_topic, "")
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Verify device and registry entries are cleared
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is None

    for entity_id in entity_ids:
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is None

        # Verify state is removed
        state = hass.states.get(entity_id)
        assert state is None
        await hass.async_block_till_done()

    # Verify retained discovery topics have not been cleared again
    mqtt_mock.async_publish.assert_not_called()

    # Verify the base entity still exists and it has a state
    base_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD3"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert base_device_entry is not None
    entity_entry = entity_registry.async_get(base_entity_id)
    assert entity_entry is not None
    state = hass.states.get(base_entity_id)
    assert state is not None


async def test_cleanup_device_mqtt_device_discovery(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test discovered device is cleaned up partly when removed through MQTT."""
    await mqtt_mock_entry()

    discovery_topic = "homeassistant/device/bla/config"
    discovery_payload = (
        '{ "device":{"identifiers":["0AFFD2"]},'
        '  "o": {"name": "foobar"},'
        '  "cmps": {"sens1": {'
        '  "p": "sensor",'
        '  "name": "sensor1",'
        '  "state_topic": "foobar/sensor1",'
        '  "unique_id": "unique1"'
        ' },"sens2": {'
        '  "p": "sensor",'
        '  "name": "sensor2",'
        '  "state_topic": "foobar/sensor2",'
        '  "unique_id": "unique2"'
        "}}}"
    )
    entity_ids = ["sensor.mqtt_sensor1", "sensor.mqtt_sensor2"]
    async_fire_mqtt_message(hass, discovery_topic, discovery_payload)
    await hass.async_block_till_done()

    # Verify device and registry entries are created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    for entity_id in entity_ids:
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None

        state = hass.states.get(entity_id)
        assert state is not None

    # Do update and remove sensor 2 from device
    discovery_payload_update1 = (
        '{ "device":{"identifiers":["0AFFD2"]},'
        '  "o": {"name": "foobar"},'
        '  "cmps": {"sens1": {'
        '  "p": "sensor",'
        '  "name": "sensor1",'
        '  "state_topic": "foobar/sensor1",'
        '  "unique_id": "unique1"'
        "}}}"
    )
    async_fire_mqtt_message(hass, discovery_topic, discovery_payload_update1)
    await hass.async_block_till_done()
    state = hass.states.get(entity_ids[0])
    assert state is not None
    state = hass.states.get(entity_ids[1])
    assert state is None

    # Repeating the update
    async_fire_mqtt_message(hass, discovery_topic, discovery_payload_update1)
    await hass.async_block_till_done()
    state = hass.states.get(entity_ids[0])
    assert state is not None
    state = hass.states.get(entity_ids[1])
    assert state is None

    # Removing last sensor
    discovery_payload_update2 = (
        '{ "device":{"identifiers":["0AFFD2"]},  "o": {"name": "foobar"},  "cmps": {}}'
    )
    async_fire_mqtt_message(hass, discovery_topic, discovery_payload_update2)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    # Verify the device entry was removed with the last sensor
    assert device_entry is None
    for entity_id in entity_ids:
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is None

        state = hass.states.get(entity_id)
        assert state is None

    # Repeating the update
    async_fire_mqtt_message(hass, discovery_topic, discovery_payload_update2)
    await hass.async_block_till_done()

    # Clear the empty discovery payload and verify there was nothing to cleanup
    async_fire_mqtt_message(hass, discovery_topic, "")
    await hass.async_block_till_done()
    assert "No device components to cleanup" in caplog.text


DESIRED_STATE_DEVICE_TOPIC = "homeassistant/device/parent/config"
DESIRED_STATE_SWITCH_1 = {
    "p": "switch",
    "name": "Switch 1",
    "cmd_t": "sw1/set",
    "uniq_id": "sw1",
}
DESIRED_STATE_SWITCH_2 = {
    "p": "switch",
    "name": "Switch 2",
    "cmd_t": "sw2/set",
    "uniq_id": "sw2",
}
DESIRED_STATE_TRIGGER = {
    "p": "device_automation",
    "automation_type": "trigger",
    "topic": "button1",
    "type": "button_short_press",
    "subtype": "button_1",
}


def _desired_state_payload(
    components: dict[str, Any], device: dict[str, Any] | None = None
) -> str:
    """Return a device discovery payload with the components."""
    return json.dumps(
        {
            "dev": device or {"ids": ["parent"], "name": "Parent"},
            "o": {"name": "Foo2Mqtt"},
            "cmps": components,
        }
    )


def _desired_state_device_id(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> str | None:
    """Return the ID of the device of the device discovery payload."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "parent"), hass.config_entries.async_entries(DOMAIN)[0].entry_id
    )
    return None if device is None else device.id


@pytest.mark.parametrize(
    "switch_1",
    [
        pytest.param(DESIRED_STATE_SWITCH_1, id="enabled"),
        pytest.param({**DESIRED_STATE_SWITCH_1, "en": False}, id="disabled"),
    ],
)
async def test_device_discovery_replace_all_components(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    switch_1: dict[str, Any],
) -> None:
    """Test replacing all components, including a device trigger, keeps the device.

    The device is kept while the platform of the new component is set up. It is
    identified by its MAC address, which is sent in another notation.
    """
    mqtt_mock = await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        DESIRED_STATE_DEVICE_TOPIC,
        _desired_state_payload(
            {"trigger": DESIRED_STATE_TRIGGER, "sw1": switch_1},
            {"cns": [["mac", "AA:BB:CC:DD:EE:FF"]], "name": "Parent"},
        ),
    )
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert device is not None
    device_id = device.id
    assert await mqtt.device_trigger.async_get_triggers(hass, device_id)
    assert entity_registry.async_is_registered("switch.parent_switch_1")
    mqtt_mock.async_publish.reset_mock()

    setup_started = asyncio.Event()
    switch_removed = asyncio.Event()
    platform_setup = asyncio.Event()
    forward_entry_setup = mqtt.discovery.async_forward_entry_setup_and_setup_discovery

    async def _wait_for_platform_setup(*args: Any) -> None:
        setup_started.set()
        await platform_setup.wait()
        await forward_entry_setup(*args)

    @callback
    def _entity_registry_updated(
        event: Event[er.EventEntityRegistryUpdatedData],
    ) -> None:
        if event.data["action"] == "remove":
            switch_removed.set()

    hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _entity_registry_updated)

    with patch(
        "homeassistant.components.mqtt.discovery.async_forward_entry_setup_and_setup_discovery",
        side_effect=_wait_for_platform_setup,
    ):
        async_fire_mqtt_message(
            hass,
            DESIRED_STATE_DEVICE_TOPIC,
            _desired_state_payload(
                {
                    "sensor": {
                        "p": "sensor",
                        "name": "Sensor",
                        "stat_t": "sensor/state",
                        "uniq_id": "sensor",
                    }
                },
                {"cns": [["mac", "aabbccddeeff"]], "name": "Parent"},
            ),
        )
        # The omitted components are removed before the sensor platform is set up
        await setup_started.wait()
        await switch_removed.wait()
        assert not entity_registry.async_is_registered("switch.parent_switch_1")
        assert not await mqtt.device_trigger.async_get_triggers(hass, device_id)
        assert device_registry.async_get(device_id) is not None
        platform_setup.set()
        await hass.async_block_till_done()
    entity_entry = entity_registry.async_get("sensor.parent_sensor")
    assert entity_entry is not None
    assert entity_entry.device_id == device_id
    assert (
        "Removing switch 'parent sw1', omitted from the MQTT device discovery "
        f"payload on topic {DESIRED_STATE_DEVICE_TOPIC} from external application "
        "Foo2Mqtt" in caplog.text
    )
    # Clearing the device discovery topic would remove all device components
    mqtt_mock.async_publish.assert_not_called()


async def test_device_discovery_omitted_tag(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    tag_mock: AsyncMock,
) -> None:
    """Test omitting a tag stops its scanner and keeps the device."""
    await mqtt_mock_entry()
    tag = {"p": "tag", "topic": "foobar/tag_scanned"}
    async_fire_mqtt_message(
        hass,
        DESIRED_STATE_DEVICE_TOPIC,
        _desired_state_payload({"tag": tag, "sw1": DESIRED_STATE_SWITCH_1}),
    )
    await hass.async_block_till_done()
    device_id = _desired_state_device_id(hass, device_registry)
    assert device_id is not None
    async_fire_mqtt_message(hass, "foobar/tag_scanned", DEFAULT_TAG_SCAN)
    await hass.async_block_till_done()
    tag_mock.assert_called_once_with(ANY, DEFAULT_TAG_ID, device_id)
    tag_mock.reset_mock()

    async_fire_mqtt_message(
        hass,
        DESIRED_STATE_DEVICE_TOPIC,
        _desired_state_payload({"sw1": DESIRED_STATE_SWITCH_1}),
    )
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "foobar/tag_scanned", DEFAULT_TAG_SCAN)
    await hass.async_block_till_done()
    tag_mock.assert_not_called()
    assert _desired_state_device_id(hass, device_registry) == device_id
    assert entity_registry.async_is_registered("switch.parent_switch_1")
    assert (
        "Removing tag 'parent tag', omitted from the MQTT device discovery payload "
        f"on topic {DESIRED_STATE_DEVICE_TOPIC}" in caplog.text
    )


async def test_device_discovery_omitted_pending_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a component omitted while its platform is set up is removed."""
    await mqtt_mock_entry()
    setup_started = asyncio.Event()
    platform_setup = asyncio.Event()
    forward_entry_setup = mqtt.discovery.async_forward_entry_setup_and_setup_discovery

    async def _wait_for_platform_setup(*args: Any) -> None:
        setup_started.set()
        await platform_setup.wait()
        await forward_entry_setup(*args)

    with patch(
        "homeassistant.components.mqtt.discovery.async_forward_entry_setup_and_setup_discovery",
        side_effect=_wait_for_platform_setup,
    ):
        async_fire_mqtt_message(
            hass,
            DESIRED_STATE_DEVICE_TOPIC,
            _desired_state_payload(
                {"sw1": DESIRED_STATE_SWITCH_1, "sw2": DESIRED_STATE_SWITCH_2}
            ),
        )
        await setup_started.wait()
        mqtt_data = hass.data[DATA_MQTT]
        assert ("switch", "parent sw2") in mqtt_data.discovery_pending_discovered
        assert ("switch", "parent sw2") not in mqtt_data.discovery_already_discovered
        async_fire_mqtt_message(
            hass,
            DESIRED_STATE_DEVICE_TOPIC,
            _desired_state_payload({"sw1": DESIRED_STATE_SWITCH_1}),
        )
        platform_setup.set()
        await hass.async_block_till_done()
    assert entity_registry.async_is_registered("switch.parent_switch_1")
    assert not entity_registry.async_is_registered("switch.parent_switch_2")
    assert _desired_state_device_id(hass, device_registry) is not None
    assert not hass.data[DATA_MQTT].discovery_pending_discovered


@pytest.mark.parametrize(
    ("components", "removed_entity_ids", "entity_id"),
    [
        pytest.param(
            {"sw1": DESIRED_STATE_SWITCH_1, "sw_renamed": DESIRED_STATE_SWITCH_2},
            [],
            "switch.parent_switch_2",
            id="rename",
        ),
        pytest.param(
            {
                "sw1": DESIRED_STATE_SWITCH_1,
                "sw2": {
                    "p": "binary_sensor",
                    "name": "Switch 2",
                    "stat_t": "sw2/state",
                    "uniq_id": "sw2",
                },
            },
            ["switch.parent_switch_2"],
            "binary_sensor.parent_switch_2",
            id="platform_change",
        ),
    ],
)
async def test_device_discovery_replace_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    components: dict[str, Any],
    removed_entity_ids: list[str],
    entity_id: str,
) -> None:
    """Test replacing a component with another component ID or platform."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        DESIRED_STATE_DEVICE_TOPIC,
        _desired_state_payload(
            {"sw1": DESIRED_STATE_SWITCH_1, "sw2": DESIRED_STATE_SWITCH_2}
        ),
    )
    await hass.async_block_till_done()
    device_id = _desired_state_device_id(hass, device_registry)
    assert device_id is not None

    async_fire_mqtt_message(
        hass, DESIRED_STATE_DEVICE_TOPIC, _desired_state_payload(components)
    )
    await hass.async_block_till_done()
    for removed_entity_id in removed_entity_ids:
        assert not entity_registry.async_is_registered(removed_entity_id)
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == device_id
    assert hass.states.get(entity_id) is not None
    assert _desired_state_device_id(hass, device_registry) == device_id


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("{", id="invalid_json"),
        pytest.param(
            json.dumps(
                {
                    "dev": {"ids": ["parent"], "name": "Parent"},
                    "cmps": {"sw1": DESIRED_STATE_SWITCH_1},
                }
            ),
            id="invalid_schema",
        ),
        pytest.param('{"migrate_discovery": true}', id="migrate_discovery"),
    ],
)
async def test_device_discovery_payload_without_desired_state(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    payload: str,
) -> None:
    """Test an invalid payload or a migration request does not remove anything."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        DESIRED_STATE_DEVICE_TOPIC,
        _desired_state_payload(
            {"sw1": DESIRED_STATE_SWITCH_1, "sw2": DESIRED_STATE_SWITCH_2}
        ),
    )
    await hass.async_block_till_done()
    device_id = _desired_state_device_id(hass, device_registry)
    assert device_id is not None

    async_fire_mqtt_message(hass, DESIRED_STATE_DEVICE_TOPIC, payload)
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("switch.parent_switch_1")
    assert entity_registry.async_is_registered("switch.parent_switch_2")
    assert _desired_state_device_id(hass, device_registry) == device_id
    assert "omitted from the MQTT device discovery payload" not in caplog.text


async def test_cleanup_device_multiple_config_entries(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test discovered device is cleaned up when entry removed from device."""
    assert await async_setup_component(hass, "config", {})
    await hass.async_block_till_done()
    mqtt_mock = await mqtt_mock_entry()
    ws_client = await hass_ws_client(hass)

    config_entry = MockConfigEntry(
        domain="test",
        data={},
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={("mac", "12:34:56:AB:CD:EF")},
    )
    assert device_entry is not None

    mqtt_config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    sensor_config = {
        "device": {"connections": [["mac", "12:34:56:AB:CD:EF"]]},
        "state_topic": "foobar/sensor",
        "unique_id": "unique",
    }
    tag_config = {
        "device": {"connections": [["mac", "12:34:56:AB:CD:EF"]]},
        "topic": "test-topic",
    }
    trigger_config = {
        "automation_type": "trigger",
        "topic": "test-topic",
        "type": "foo",
        "subtype": "bar",
        "device": {"connections": [["mac", "12:34:56:AB:CD:EF"]]},
    }

    sensor_data = json.dumps(sensor_config)
    tag_data = json.dumps(tag_config)
    trigger_data = json.dumps(trigger_config)
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/config", sensor_data)
    async_fire_mqtt_message(hass, "homeassistant/tag/bla/config", tag_data)
    async_fire_mqtt_message(
        hass, "homeassistant/device_automation/bla/config", trigger_data
    )
    await hass.async_block_till_done()

    # Verify device and registry entries are created. Identifiers and connections are
    # unique per config entry, so MQTT discovery creates a separate device owned by the
    # MQTT config entry, sharing the connection with the pre-existing device
    mqtt_device_entry = _get_device_for_config_entry(
        device_registry,
        mqtt_config_entry.entry_id,
        connections={("mac", "12:34:56:AB:CD:EF")},
    )
    assert mqtt_device_entry is not None
    assert mqtt_device_entry.config_entry_id == mqtt_config_entry.entry_id
    assert (
        _get_device_for_config_entry(
            device_registry,
            config_entry.entry_id,
            connections={("mac", "12:34:56:AB:CD:EF")},
        )
        is not None
    )
    entity_entry = entity_registry.async_get("sensor.mqtt_mqtt_sensor")
    assert entity_entry is not None

    state = hass.states.get("sensor.mqtt_mqtt_sensor")
    assert state is not None

    # Remove MQTT from the device
    mqtt_config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    response = await ws_client.remove_device(mqtt_device_entry.id)
    assert response["success"]

    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Verify device is still there but entity is cleared
    device_entry = device_registry.async_get_device_by_connection(
        ("mac", "12:34:56:AB:CD:EF"), config_entry.entry_id
    )
    assert device_entry is not None
    entity_entry = entity_registry.async_get("sensor.mqtt_mqtt_sensor")
    assert device_entry.config_entry_id == config_entry.entry_id
    assert entity_entry is None

    # Verify state is removed
    state = hass.states.get("sensor.mqtt_mqtt_sensor")
    assert state is None
    await hass.async_block_till_done()

    # Verify retained discovery topic has been cleared
    mqtt_mock.async_publish.assert_has_calls(
        [
            call(
                "homeassistant/sensor/bla/config",
                None,
                0,
                True,
                message_expiry_interval=None,
            ),
            call(
                "homeassistant/tag/bla/config",
                None,
                0,
                True,
                message_expiry_interval=None,
            ),
            call(
                "homeassistant/device_automation/bla/config",
                None,
                0,
                True,
                message_expiry_interval=None,
            ),
        ],
        any_order=True,
    )


async def test_cleanup_device_multiple_config_entries_mqtt(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test discovered device is cleaned up when removed through MQTT."""
    mqtt_mock = await mqtt_mock_entry()
    config_entry = MockConfigEntry(
        domain="test",
        data={},
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={("mac", "12:34:56:AB:CD:EF")},
    )

    mqtt_config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    sensor_config = {
        "device": {"connections": [["mac", "12:34:56:AB:CD:EF"]]},
        "state_topic": "foobar/sensor",
        "unique_id": "unique",
    }
    tag_config = {
        "device": {"connections": [["mac", "12:34:56:AB:CD:EF"]]},
        "topic": "test-topic",
    }
    trigger_config = {
        "automation_type": "trigger",
        "topic": "test-topic",
        "type": "foo",
        "subtype": "bar",
        "device": {"connections": [["mac", "12:34:56:AB:CD:EF"]]},
    }

    sensor_data = json.dumps(sensor_config)
    tag_data = json.dumps(tag_config)
    trigger_data = json.dumps(trigger_config)
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/config", sensor_data)
    async_fire_mqtt_message(hass, "homeassistant/tag/bla/config", tag_data)
    async_fire_mqtt_message(
        hass, "homeassistant/device_automation/bla/config", trigger_data
    )
    await hass.async_block_till_done()

    # Verify device and registry entries are created. Identifiers and connections are
    # unique per config entry, so MQTT discovery creates a separate device owned by the
    # MQTT config entry, sharing the connection with the pre-existing device
    mqtt_device_entry = _get_device_for_config_entry(
        device_registry,
        mqtt_config_entry.entry_id,
        connections={("mac", "12:34:56:AB:CD:EF")},
    )
    assert mqtt_device_entry is not None
    assert mqtt_device_entry.config_entry_id == mqtt_config_entry.entry_id
    assert (
        _get_device_for_config_entry(
            device_registry,
            config_entry.entry_id,
            connections={("mac", "12:34:56:AB:CD:EF")},
        )
        is not None
    )
    entity_entry = entity_registry.async_get("sensor.mqtt_mqtt_sensor")
    assert entity_entry is not None

    state = hass.states.get("sensor.mqtt_mqtt_sensor")
    assert state is not None

    # Send MQTT messages to remove
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/config", "")
    async_fire_mqtt_message(hass, "homeassistant/tag/bla/config", "")
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", "")

    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Verify device is still there but entity is cleared
    device_entry = device_registry.async_get_device_by_connection(
        ("mac", "12:34:56:AB:CD:EF"), config_entry.entry_id
    )
    assert device_entry is not None
    entity_entry = entity_registry.async_get("sensor.mqtt_mqtt_sensor")
    assert device_entry.config_entry_id == config_entry.entry_id
    assert entity_entry is None

    # Verify state is removed
    state = hass.states.get("sensor.mqtt_mqtt_sensor")
    assert state is None
    await hass.async_block_till_done()

    # Verify retained discovery topics have not been cleared again
    mqtt_mock.async_publish.assert_not_called()
    assert "KeyError:" not in caplog.text


async def test_discovery_expansion(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test expansion of abbreviated discovery payload."""
    await mqtt_mock_entry()
    data = (
        '{ "~": "some/base/topic",'
        '  "name": "DiscoveryExpansionTest1",'
        '  "stat_t": "test_topic/~",'
        '  "cmd_t": "~/test_topic",'
        '  "availability": ['
        "    {"
        '      "topic":"~/avail_item1",'
        '      "payload_available": "available",'
        '      "payload_not_available": "not_available"'
        "    },"
        "    {"
        '      "t":"avail_item2/~",'
        '      "pl_avail": "available",'
        '      "pl_not_avail": "not_available"'
        "    }"
        "  ],"
        '  "dev":{'
        '    "ids":["5706DF"],'
        '    "name":"DiscoveryExpansionTest1 Device",'
        '    "mdl":"Generic",'
        '    "hw":"rev1",'
        '    "sw":"1.2.3.4",'
        '    "mf":"None",'
        '    "sa":"default_area"'
        "  }"
        "}"
    )

    async_fire_mqtt_message(hass, "homeassistant/switch/bla/config", data)
    await hass.async_block_till_done()

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "avail_item2/some/base/topic", "available")
    await hass.async_block_till_done()

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state is not None
    assert state.name == "DiscoveryExpansionTest1"
    assert ("switch", "bla") in hass.data["mqtt"].discovery_already_discovered
    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "test_topic/some/base/topic", "ON")

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state and state.state == STATE_ON

    async_fire_mqtt_message(hass, "some/base/topic/avail_item1", "not_available")
    await hass.async_block_till_done()

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state and state.state == STATE_UNAVAILABLE


async def test_discovery_expansion_2(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test expansion of abbreviated discovery payload."""
    await mqtt_mock_entry()
    data = (
        '{ "~": "some/base/topic",'
        '  "name": "DiscoveryExpansionTest1",'
        '  "stat_t": "test_topic/~",'
        '  "cmd_t": "~/test_topic",'
        '  "availability": {'
        '    "t":"~/avail_item1",'
        '    "pl_avail": "available",'
        '    "pl_not_avail": "not_available"'
        "  },"
        '  "dev":{'
        '    "ids":["5706DF"],'
        '    "name":"DiscoveryExpansionTest1 Device",'
        '    "mdl":"Generic",'
        '    "hw":"rev1",'
        '    "sw":"1.2.3.4",'
        '    "mf":"None",'
        '    "sa":"default_area"'
        "  }"
        "}"
    )

    async_fire_mqtt_message(hass, "homeassistant/switch/bla/config", data)
    await hass.async_block_till_done()

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "some/base/topic/avail_item1", "available")
    await hass.async_block_till_done()

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state is not None
    assert state.name == "DiscoveryExpansionTest1"
    assert ("switch", "bla") in hass.data["mqtt"].discovery_already_discovered
    assert state.state == STATE_UNKNOWN


async def test_discovery_expansion_3(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test expansion of broken discovery payload."""
    await mqtt_mock_entry()
    data = (
        '{ "~": "some/base/topic",'
        '  "name": "DiscoveryExpansionTest1",'
        '  "stat_t": "test_topic/~",'
        '  "cmd_t": "~/test_topic",'
        '  "availability": "incorrect",'
        '  "dev":{'
        '    "ids":["5706DF"],'
        '    "name":"DiscoveryExpansionTest1 Device",'
        '    "mdl":"Generic",'
        '    "hw":"rev1",'
        '    "sw":"1.2.3.4",'
        '    "mf":"None",'
        '    "sa":"default_area"'
        "  }"
        "}"
    )

    async_fire_mqtt_message(hass, "homeassistant/switch/bla/config", data)
    await hass.async_block_till_done()
    assert hass.states.get("switch.DiscoveryExpansionTest1") is None
    # Make sure the malformed availability data does not trip up discovery by asserting
    # there are schema valdiation errors in the log
    assert "expected a mapping at 'availability[0]'" in caplog.text


async def test_discovery_expansion_without_encoding_and_value_template_1(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test expansion of raw availability payload with a template as list."""
    await mqtt_mock_entry()
    data = (
        '{ "~": "some/base/topic",'
        '  "name": "DiscoveryExpansionTest1",'
        '  "stat_t": "test_topic/~",'
        '  "cmd_t": "~/test_topic",'
        '  "encoding":"",'
        '  "availability": [{'
        '    "topic":"~/avail_item1",'
        '    "payload_available": "1",'
        '    "payload_not_available": "0",'
        '    "value_template":"{{value|unpack(\'b\')}}"'
        "  }],"
        '  "dev":{'
        '    "ids":["5706DF"],'
        '    "name":"DiscoveryExpansionTest1 Device",'
        '    "mdl":"Generic",'
        '    "hw":"rev1",'
        '    "sw":"1.2.3.4",'
        '    "mf":"None",'
        '    "sa":"default_area"'
        "  }"
        "}"
    )

    async_fire_mqtt_message(hass, "homeassistant/switch/bla/config", data)
    await hass.async_block_till_done()

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "some/base/topic/avail_item1", b"\x01")
    await hass.async_block_till_done()

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state is not None
    assert state.name == "DiscoveryExpansionTest1"
    assert ("switch", "bla") in hass.data["mqtt"].discovery_already_discovered
    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "some/base/topic/avail_item1", b"\x00")

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state and state.state == STATE_UNAVAILABLE


async def test_discovery_expansion_without_encoding_and_value_template_2(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test expansion of raw availability payload with a template directly."""
    await mqtt_mock_entry()
    data = (
        '{ "~": "some/base/topic",'
        '  "name": "DiscoveryExpansionTest1",'
        '  "stat_t": "test_topic/~",'
        '  "cmd_t": "~/test_topic",'
        '  "availability_topic":"~/avail_item1",'
        '  "payload_available": "1",'
        '  "payload_not_available": "0",'
        '  "encoding":"",'
        '  "availability_template":"{{ value | unpack(\'b\') }}",'
        '  "dev":{'
        '    "ids":["5706DF"],'
        '    "name":"DiscoveryExpansionTest1 Device",'
        '    "mdl":"Generic",'
        '    "hw":"rev1",'
        '    "sw":"1.2.3.4",'
        '    "mf":"None",'
        '    "sa":"default_area"'
        "  }"
        "}"
    )

    async_fire_mqtt_message(hass, "homeassistant/switch/bla/config", data)
    await hass.async_block_till_done()

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "some/base/topic/avail_item1", b"\x01")
    await hass.async_block_till_done()

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state is not None
    assert state.name == "DiscoveryExpansionTest1"
    assert ("switch", "bla") in hass.data["mqtt"].discovery_already_discovered
    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "some/base/topic/avail_item1", b"\x00")

    state = hass.states.get("switch.DiscoveryExpansionTest1")
    assert state and state.state == STATE_UNAVAILABLE


ABBREVIATIONS_WHITE_LIST = [
    # MQTT client/server/trigger settings
    # Integration info
    "CONF_SUPPORT_URL",
    "CONF_VIA_DEVICE",
    # Already short
    "CONF_FAN_MODE_LIST",
    "CONF_HOLD_LIST",
    "CONF_HS",
    "CONF_MODE_LIST",
    "CONF_PRECISION",
    "CONF_QOS",
    "CONF_SCHEMA",
    "CONF_TEMP_STEP",
    # Removed
    "CONF_DEPRECATED_VIA_HUB",
    "CONF_WHITE_VALUE",
    # Config entry only settings
    "CONF_BROKER",
    "CONF_BIRTH_MESSAGE",
    "CONF_DISCOVERY_PREFIX",
    "CONF_DISCOVERY_QOS",
    "CONF_KEEPALIVE",
    "CONF_TRANSPORT",
    "CONF_WS_PATH",
    "CONF_WS_HEADERS",
    "CONF_WILL_MESSAGE",
    "CONF_CERTIFICATE",
    "CONF_CERTIFICATE_FILE",
    "CONF_CLIENT_KEY",
    "CONF_CLIENT_KEY_FILE",
    "CONF_CLIENT_CERT",
    "CONF_CLIENT_CERT_FILE",
    "CONF_TLS_INSECURE",
    "CONF_SOCKET",
    "CONF_USE_UNIX_SOCKET",
]

EXCLUDED_MODULES = {
    "config.py",
    "config_flow.py",
    "device_trigger.py",
    "trigger.py",
}


async def test_missing_discover_abbreviations(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Check MQTT platforms for missing abbreviations."""
    await mqtt_mock_entry()
    missing: list[str] = []
    regex = re.compile(r"(CONF_[a-zA-Z\d_]*) *= *[\'\"]([a-zA-Z\d_]*)[\'\"]")

    def _add_missing():
        for fil in Path(mqtt.__file__).parent.rglob("*.py"):
            if fil.name in EXCLUDED_MODULES:
                continue
            with open(fil, encoding="utf-8") as file:
                matches = re.findall(regex, file.read())
                missing.extend(
                    f"{fil}: no abbreviation for {match[1]} ({match[0]})"
                    for match in matches
                    if match[1] not in ABBREVIATIONS.values()
                    and match[1] not in DEVICE_ABBREVIATIONS.values()
                    and match[0] not in ABBREVIATIONS_WHITE_LIST
                )

    await hass.async_add_executor_job(_add_missing)

    assert not missing


async def test_no_implicit_state_topic_switch(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test no implicit state topic for switch."""
    await mqtt_mock_entry()
    data = '{ "name": "Test1", "command_topic": "cmnd" }'

    async_fire_mqtt_message(hass, "homeassistant/switch/bla/config", data)
    await hass.async_block_till_done()

    state = hass.states.get("switch.Test1")
    assert state is not None
    assert state.name == "Test1"
    assert ("switch", "bla") in hass.data["mqtt"].discovery_already_discovered
    assert state.state == STATE_UNKNOWN
    assert state.attributes["assumed_state"] is True

    async_fire_mqtt_message(hass, "homeassistant/switch/bla/state", "ON")

    state = hass.states.get("switch.Test1")
    assert state and state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("mqtt_config_entry_data", "mqtt_config_entry_options"),
    [
        (
            {mqtt.CONF_BROKER: "mock-broker"},
            {
                mqtt.CONF_DISCOVERY_PREFIX: "my_home/homeassistant/register",
            },
        )
    ],
)
async def test_complex_discovery_topic_prefix(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Tests handling of discovery topic prefix with multiple slashes."""
    await mqtt_mock_entry()

    async_fire_mqtt_message(
        hass,
        ("my_home/homeassistant/register/binary_sensor/node1/object1/config"),
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.beer")

    assert state is not None
    assert state.name == "Beer"
    assert ("binary_sensor", "node1 object1") in hass.data[
        "mqtt"
    ].discovery_already_discovered


@patch("homeassistant.components.mqtt.client.DISCOVERY_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.INITIAL_SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.UNSUBSCRIBE_COOLDOWN", 0.0)
@pytest.mark.parametrize(
    "reason", ["single_instance_allowed", "already_configured", "some_abort_error"]
)
async def test_mqtt_integration_discovery_flow_fitering_on_redundant_payload(
    hass: HomeAssistant, mqtt_client_mock: MqttMockPahoClient, reason: str
) -> None:
    """Check MQTT integration discovery starts a flow once."""
    flow_calls: list[MqttServiceInfo] = []

    class TestFlow(config_entries.ConfigFlow):
        """Test flow."""

        async def async_step_mqtt(self, discovery_info: MqttServiceInfo) -> FlowResult:
            """Test mqtt step."""
            flow_calls.append(discovery_info)
            return self.async_abort(reason=reason)

    mock_platform(hass, "comp.config_flow", None)

    birth = asyncio.Event()

    @callback
    def wait_birth(msg: ReceiveMessage) -> None:
        """Handle birth message."""
        birth.set()

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={mqtt.CONF_BROKER: "mock-broker"},
        options=ENTRY_DEFAULT_BIRTH_MESSAGE,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.mqtt.discovery.async_get_mqtt",
            return_value={"comp": ["comp/discovery/#"]},
        ),
        mock_config_flow("comp", TestFlow),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await mqtt.async_subscribe(hass, "homeassistant/status", wait_birth)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await birth.wait()

        assert ("comp/discovery/#", 0) in help_all_subscribe_calls(mqtt_client_mock)
        assert not mqtt_client_mock.unsubscribe.called
        mqtt_client_mock.reset_mock()
        assert len(flow_calls) == 0

        await hass.async_block_till_done(wait_background_tasks=True)
        async_fire_mqtt_message(hass, "comp/discovery/bla/config", "initial message")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(flow_calls) == 1

        # A redundant message gets does not start a new flow
        await hass.async_block_till_done(wait_background_tasks=True)
        async_fire_mqtt_message(hass, "comp/discovery/bla/config", "initial message")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(flow_calls) == 1

        # An updated message gets starts a new flow
        await hass.async_block_till_done(wait_background_tasks=True)
        async_fire_mqtt_message(hass, "comp/discovery/bla/config", "update message")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(flow_calls) == 2


@patch("homeassistant.components.mqtt.client.DISCOVERY_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.INITIAL_SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.UNSUBSCRIBE_COOLDOWN", 0.0)
async def test_mqtt_discovery_flow_starts_once(
    hass: HomeAssistant,
    mqtt_client_mock: MqttMockPahoClient,
    caplog: pytest.LogCaptureFixture,
    mock_mqtt_flow: config_entries.ConfigFlow,
    mqtt_data_flow_calls: list[MqttServiceInfo],
) -> None:
    """Check MQTT integration discovery starts a flow once.

    A flow should be started once after discovery,
    and after an entry was removed, to trigger re-discovery.
    """
    mock_integration(
        hass, MockModule(domain="comp", async_setup_entry=AsyncMock(return_value=None))
    )
    mock_platform(hass, "comp.config_flow", None)

    birth = asyncio.Event()

    @callback
    def wait_birth(msg: ReceiveMessage) -> None:
        """Handle birth message."""
        birth.set()

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={mqtt.CONF_BROKER: "mock-broker"},
        options=ENTRY_DEFAULT_BIRTH_MESSAGE,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.mqtt.discovery.async_get_mqtt",
            return_value={"comp": ["comp/discovery/#"]},
        ),
        mock_config_flow("comp", mock_mqtt_flow),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await mqtt.async_subscribe(hass, "homeassistant/status", wait_birth)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await birth.wait()

        assert ("comp/discovery/#", 0) in help_all_subscribe_calls(mqtt_client_mock)

        # Test the initial flow
        async_fire_mqtt_message(hass, "comp/discovery/bla/config1", "initial message")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(mqtt_data_flow_calls) == 1
        assert mqtt_data_flow_calls[0].topic == "comp/discovery/bla/config1"
        assert mqtt_data_flow_calls[0].payload == "initial message"

        # Test we can ignore updates if they are the same
        async_fire_mqtt_message(hass, "comp/discovery/bla/config1", "initial message")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert "Ignoring already processed discovery message" in caplog.text
        assert len(mqtt_data_flow_calls) == 1

        # Test we can apply updates
        async_fire_mqtt_message(hass, "comp/discovery/bla/config1", "update message")
        await hass.async_block_till_done(wait_background_tasks=True)

        assert len(mqtt_data_flow_calls) == 2
        assert mqtt_data_flow_calls[1].topic == "comp/discovery/bla/config1"
        assert mqtt_data_flow_calls[1].payload == "update message"

        # Test we set up multiple entries
        async_fire_mqtt_message(hass, "comp/discovery/bla/config2", "initial message")
        await hass.async_block_till_done(wait_background_tasks=True)

        assert len(mqtt_data_flow_calls) == 3
        assert mqtt_data_flow_calls[2].topic == "comp/discovery/bla/config2"
        assert mqtt_data_flow_calls[2].payload == "initial message"

        # Test we update multiple entries
        async_fire_mqtt_message(hass, "comp/discovery/bla/config2", "update message")
        await hass.async_block_till_done(wait_background_tasks=True)

        assert len(mqtt_data_flow_calls) == 4
        assert mqtt_data_flow_calls[3].topic == "comp/discovery/bla/config2"
        assert mqtt_data_flow_calls[3].payload == "update message"

        # Test an empty message triggers a flow to allow cleanup (if needed)
        async_fire_mqtt_message(hass, "comp/discovery/bla/config2", "")
        await hass.async_block_till_done(wait_background_tasks=True)

        assert len(mqtt_data_flow_calls) == 5
        assert mqtt_data_flow_calls[4].topic == "comp/discovery/bla/config2"
        assert mqtt_data_flow_calls[4].payload == ""

        # Cleanup the the second entry
        assert (
            entry := hass.config_entries.async_entry_for_domain_unique_id(
                "comp", "comp/discovery/bla/config2"
            )
        ) is not None
        await hass.config_entries.async_remove(entry.entry_id)
        assert len(hass.config_entries.async_entries(domain="comp")) == 1

        # Remove remaining entry1 and assert this triggers an
        # automatic re-discovery flow with latest config
        assert (
            entry := hass.config_entries.async_entry_for_domain_unique_id(
                "comp", "comp/discovery/bla/config1"
            )
        ) is not None
        assert entry.unique_id == "comp/discovery/bla/config1"
        await hass.config_entries.async_remove(entry.entry_id)
        assert len(hass.config_entries.async_entries(domain="comp")) == 0

        # Wait for re-discovery flow to complete
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(mqtt_data_flow_calls) == 6
        assert mqtt_data_flow_calls[5].topic == "comp/discovery/bla/config1"
        assert mqtt_data_flow_calls[5].payload == "update message"

        # Re-discovery triggered the config flow
        assert len(hass.config_entries.async_entries(domain="comp")) == 1

        assert not mqtt_client_mock.unsubscribe.called


@patch("homeassistant.components.mqtt.client.DISCOVERY_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.INITIAL_SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.UNSUBSCRIBE_COOLDOWN", 0.0)
@pytest.mark.parametrize(
    ("mqtt_config_entry_options", "discovery_qos"),
    [
        (ENTRY_DEFAULT_BIRTH_MESSAGE, 0),
        (ENTRY_DEFAULT_BIRTH_MESSAGE | {"discovery_qos": 0}, 0),
        (ENTRY_DEFAULT_BIRTH_MESSAGE | {"discovery_qos": 1}, 1),
        (ENTRY_DEFAULT_BIRTH_MESSAGE | {"discovery_qos": 2}, 2),
    ],
)
async def test_mqtt_discovery_flow_subscribes_atr_configured_qos(
    hass: HomeAssistant,
    mqtt_client_mock: MqttMockPahoClient,
    caplog: pytest.LogCaptureFixture,
    mock_mqtt_flow: config_entries.ConfigFlow,
    mqtt_data_flow_calls: list[MqttServiceInfo],
    mqtt_config_entry_options: dict[str, Any],
    discovery_qos: int,
) -> None:
    """Check MQTT integration discovery subscribes at the configured QoS."""
    mock_integration(
        hass, MockModule(domain="comp", async_setup_entry=AsyncMock(return_value=None))
    )
    mock_platform(hass, "comp.config_flow", None)

    birth = asyncio.Event()

    @callback
    def wait_birth(msg: ReceiveMessage) -> None:
        """Handle birth message."""
        birth.set()

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={mqtt.CONF_BROKER: "mock-broker"},
        options=mqtt_config_entry_options,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.mqtt.discovery.async_get_mqtt",
            return_value={"comp": ["comp/discovery/#"]},
        ),
        mock_config_flow("comp", mock_mqtt_flow),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await mqtt.async_subscribe(hass, "homeassistant/status", wait_birth)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await birth.wait()

        assert ("comp/discovery/#", discovery_qos) in help_all_subscribe_calls(
            mqtt_client_mock
        )


async def test_clear_config_topic_disabled_entity(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the discovery topic is removed when a disabled entity is removed."""
    mqtt_mock = await mqtt_mock_entry()
    # discover an entity that is not enabled by default
    config = {
        "state_topic": "homeassistant_test/sensor/sbfspot_0/sbfspot_12345/",
        "unique_id": "sbfspot_12345",
        "enabled_by_default": False,
        "device": {
            "identifiers": ["sbfspot_12345"],
            "name": "abc123",
            "sw_version": "1.0",
            "connections": [["mac", "12:34:56:AB:CD:EF"]],
        },
    }
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/sbfspot_12345/config",
        json.dumps(config),
    )
    await hass.async_block_till_done()
    # discover an entity that is not unique (part 1), will be added
    config_not_unique1 = copy.deepcopy(config)
    config_not_unique1["name"] = "sbfspot_12345_1"
    config_not_unique1["unique_id"] = "not_unique"
    config_not_unique1.pop("enabled_by_default")
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/sbfspot_12345_1/config",
        json.dumps(config_not_unique1),
    )
    # discover an entity that is not unique (part 2), will not be added
    config_not_unique2 = copy.deepcopy(config_not_unique1)
    config_not_unique2["name"] = "sbfspot_12345_2"
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/sbfspot_12345_2/config",
        json.dumps(config_not_unique2),
    )
    await hass.async_block_till_done()
    assert "Platform mqtt does not generate unique IDs" in caplog.text

    assert hass.states.get("sensor.abc123_sbfspot_12345") is None  # disabled
    assert hass.states.get("sensor.abc123_sbfspot_12345_1") is not None  # enabled
    assert hass.states.get("sensor.abc123_sbfspot_12345_2") is None  # not unique

    # Verify device is created
    device_entry = device_registry.async_get_device_by_connection(
        ("mac", "12:34:56:AB:CD:EF"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )
    assert device_entry is not None

    # Remove the device from the registry
    device_registry.async_remove_device(device_entry.id)
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Assert all valid discovery topics are cleared
    assert mqtt_mock.async_publish.call_count == 2
    assert (
        call(
            "homeassistant/sensor/sbfspot_0/sbfspot_12345/config",
            None,
            0,
            True,
            message_expiry_interval=None,
        )
        in mqtt_mock.async_publish.mock_calls
    )
    assert (
        call(
            "homeassistant/sensor/sbfspot_0/sbfspot_12345_1/config",
            None,
            0,
            True,
            message_expiry_interval=None,
        )
        in mqtt_mock.async_publish.mock_calls
    )


DISABLED_COMPONENT_DEVICE_CONFIG = {
    "dev": {"identifiers": ["bla"], "name": "bla"},
    "o": {"name": "bla2mqtt", "sw": "1.0"},
    "cmps": {
        "sens1": {
            "platform": "sensor",
            "name": "Enabled",
            "state_topic": "test-topic",
            "unique_id": "very_unique1",
        },
        "sens2": {
            "platform": "sensor",
            "name": "Disabled",
            "state_topic": "test-topic",
            "unique_id": "very_unique2",
            "enabled_by_default": False,
        },
    },
}
IGNORED_DISABLED_COMPONENT_REMOVAL_WARNING = (
    "Ignoring empty MQTT discovery payload for disabled sensor 'bla sens2' "
    "received on topic homeassistant/sensor/bla/sens2/config, the component "
    "was discovered on topic homeassistant/device/bla/config from external "
    "application bla2mqtt, version: 1.0; after migration to device discovery, "
    "a component cannot be removed by publishing an empty payload to its "
    "old single component discovery topic; to remove the component, omit it "
    "from the device discovery payload published to homeassistant/device/bla/config"
)


async def test_disabled_device_component_removal(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test removal of a disabled component discovered via device discovery."""
    mqtt_mock = await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bla_enabled") is not None
    assert entity_registry.async_is_registered("sensor.bla_disabled")
    mqtt_mock.async_publish.reset_mock()

    # An empty payload on the single component discovery topic, sharing the same
    # discovery hash, must not remove the disabled component
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/sens2/config", "")
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("sensor.bla_disabled")
    assert hass.states.get("sensor.bla_enabled") is not None
    assert IGNORED_DISABLED_COMPONENT_REMOVAL_WARNING in caplog.text
    # Clearing the device discovery topic would remove all device components
    mqtt_mock.async_publish.assert_not_called()

    # Remove the disabled component through the device discovery payload
    del device_config["cmps"]["sens2"]
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_disabled")
    assert hass.states.get("sensor.bla_enabled") is not None
    mqtt_mock.async_publish.assert_not_called()

    # Remove the enabled component through the device discovery payload
    del device_config["cmps"]["sens1"]
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_enabled")
    mqtt_mock.async_publish.assert_not_called()
    # Only removing an entity from the entity registry warns it will be added again
    assert "will be added again" not in caplog.text


async def test_omitting_deleted_disabled_component_keeps_replacement(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a deleted disabled component is no longer known to its device topic."""
    await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    entity_registry.async_remove("sensor.bla_disabled")
    await hass.async_block_till_done()

    # A new entity takes over the unique ID of the deleted entity
    config = {
        "name": "Replacement",
        "state_topic": "test-topic",
        "unique_id": "very_unique2",
    }
    async_fire_mqtt_message(
        hass, "homeassistant/sensor/other/config", json.dumps(config)
    )
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "very_unique2")
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Replacement"

    del device_config["cmps"]["sens2"]
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered(entity_id)
    assert hass.states.get("sensor.bla_enabled") is not None


@patch("homeassistant.components.mqtt.client.DISCOVERY_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.INITIAL_SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.UNSUBSCRIBE_COOLDOWN", 0.0)
async def test_disabled_device_component_removal_after_entry_reload(
    hass: HomeAssistant,
    mqtt_client_mock: MqttMockPahoClient,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test removal of a disabled device component after the MQTT entry reloads."""
    # Uses a real MQTT client, so the registry hooks are set up again on reload
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={mqtt.CONF_BROKER: "mock-broker"},
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    payload = json.dumps(device_config)
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", payload, retain=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bla_enabled") is not None
    assert entity_registry.async_is_registered("sensor.bla_disabled")

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    # The broker replays the retained discovery payload after the reload
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", payload, retain=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bla_enabled") is not None
    assert entity_registry.async_is_registered("sensor.bla_disabled")
    mqtt_client_mock.publish.reset_mock()

    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/sens2/config", "")
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("sensor.bla_disabled")
    assert hass.states.get("sensor.bla_enabled") is not None
    assert IGNORED_DISABLED_COMPONENT_REMOVAL_WARNING in caplog.text

    # Remove the disabled component through the device discovery payload
    del device_config["cmps"]["sens2"]
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_disabled")
    assert hass.states.get("sensor.bla_enabled") is not None
    # Clearing the device discovery topic would remove all device components
    mqtt_client_mock.publish.assert_not_called()


async def test_disabled_single_component_not_removed_via_device_topic(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a disabled single component is not removed via the device topic."""
    mqtt_mock = await mqtt_mock_entry()
    config = {
        "name": "Disabled",
        "state_topic": "test-topic",
        "unique_id": "very_unique2",
        "enabled_by_default": False,
        "dev": {"identifiers": ["bla"], "name": "bla"},
    }
    async_fire_mqtt_message(
        hass, "homeassistant/sensor/bla/sens2/config", json.dumps(config)
    )
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("sensor.bla_disabled")
    mqtt_mock.async_publish.reset_mock()

    # A device discovery payload only removes the components of its own topic,
    # a component with the same discovery hash and only a platform is omitted
    device_config = {
        "dev": {"identifiers": ["bla"], "name": "bla"},
        "o": {"name": "bla2mqtt"},
        "cmps": {"sens2": {"platform": "sensor"}},
    }
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("sensor.bla_disabled")
    assert "Removing sensor 'bla sens2'" not in caplog.text
    mqtt_mock.async_publish.assert_not_called()


@pytest.mark.parametrize(
    ("entity_id", "other_entity_id"),
    [
        pytest.param("sensor.bla_disabled", "sensor.bla_enabled", id="disabled"),
        pytest.param("sensor.bla_enabled", "sensor.bla_other", id="enabled"),
    ],
)
async def test_remove_device_component_from_registry(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    entity_id: str,
    other_entity_id: str,
) -> None:
    """Test removing a device discovered component from the entity registry."""
    mqtt_mock = await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    device_config["cmps"]["sens3"] = {
        "platform": "sensor",
        "name": "Other",
        "state_topic": "test-topic",
        "unique_id": "very_unique3",
    }
    payload = json.dumps(device_config)
    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", payload)
    await hass.async_block_till_done()
    mqtt_mock.async_publish.reset_mock()

    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered(entity_id)
    assert hass.states.get(other_entity_id) is not None
    assert (
        f"Although entity {entity_id} was removed from Home Assistant, it will be "
        "added again when a new MQTT discovery config is received from bla2mqtt on "
        "topic homeassistant/device/bla/config. To prevent this, disable the entity "
        "instead, or configure bla2mqtt to no longer send this entity" in caplog.text
    )
    # Clearing the device discovery topic would remove all device components
    mqtt_mock.async_publish.assert_not_called()

    # The component is discovered again with the next device discovery payload
    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", payload)
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered(entity_id)


async def test_remove_device_discovered_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing a device discovered device clears the discovery topic."""
    mqtt_mock = await mqtt_mock_entry()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    async_fire_mqtt_message(
        hass,
        "homeassistant/device/bla/config",
        json.dumps(DISABLED_COMPONENT_DEVICE_CONFIG),
    )
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "bla"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    mqtt_mock.async_publish.reset_mock()

    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_enabled")
    assert not entity_registry.async_is_registered("sensor.bla_disabled")
    mqtt_mock.async_publish.assert_called_once_with(
        "homeassistant/device/bla/config",
        None,
        0,
        True,
        message_expiry_interval=None,
    )


async def test_remove_device_receiving_cleared_topic_while_publishing(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing a device when the broker returns the cleared topic early.

    The empty payload removes the components and the device through discovery,
    before the device triggers and the device are removed after the publish.
    """
    mqtt_mock = await mqtt_mock_entry()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    async_fire_mqtt_message(
        hass,
        DESIRED_STATE_DEVICE_TOPIC,
        _desired_state_payload(
            {"trigger": DESIRED_STATE_TRIGGER, "sw1": DESIRED_STATE_SWITCH_1}
        ),
    )
    await hass.async_block_till_done()
    device_id = _desired_state_device_id(hass, device_registry)
    assert device_id is not None
    assert await mqtt.device_trigger.async_get_triggers(hass, device_id)
    assert entity_registry.async_is_registered("switch.parent_switch_1")
    mqtt_mock.async_publish.reset_mock()

    async def _receive_cleared_topic(topic: str, *args: Any, **kwargs: Any) -> None:
        async_fire_mqtt_message(hass, topic, "")

    mqtt_mock.async_publish.side_effect = _receive_cleared_topic

    response = await ws_client.remove_device(device_id)
    assert response["success"]
    await hass.async_block_till_done()
    assert _desired_state_device_id(hass, device_registry) is None
    assert not entity_registry.async_is_registered("switch.parent_switch_1")
    assert not await mqtt.device_trigger.async_get_triggers(hass, device_id)
    mqtt_mock.async_publish.assert_called_once_with(
        DESIRED_STATE_DEVICE_TOPIC, None, 0, True, message_expiry_interval=None
    )


@pytest.mark.parametrize(
    "component",
    [
        pytest.param(DESIRED_STATE_TRIGGER, id="device_trigger"),
        pytest.param({"p": "tag", "topic": "tag/scanned"}, id="tag"),
    ],
)
async def test_remove_device_clears_device_discovery_topic_once(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    component: dict[str, Any],
) -> None:
    """Test a device trigger or tag leaves the device discovery topic to the hook."""
    mqtt_mock = await mqtt_mock_entry()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    async_fire_mqtt_message(
        hass,
        DESIRED_STATE_DEVICE_TOPIC,
        _desired_state_payload({"item": component, "sw1": DESIRED_STATE_SWITCH_1}),
    )
    await hass.async_block_till_done()
    device_id = _desired_state_device_id(hass, device_registry)
    assert device_id is not None
    mqtt_mock.async_publish.reset_mock()

    # The broker does not return the cleared topic before the device is removed
    with patch("homeassistant.components.mqtt.discovery.async_publish") as hook_publish:
        response = await ws_client.remove_device(device_id)
        assert response["success"]
        await hass.async_block_till_done()
    assert _desired_state_device_id(hass, device_registry) is None
    hook_publish.assert_called_once_with(
        hass, DESIRED_STATE_DEVICE_TOPIC, None, retain=True
    )
    mqtt_mock.async_publish.assert_not_called()


@pytest.mark.parametrize(
    "other_component",
    [
        pytest.param(DESIRED_STATE_SWITCH_2, id="switch"),
        pytest.param(DESIRED_STATE_TRIGGER, id="device_trigger"),
        pytest.param({"p": "tag", "topic": "tag/scanned"}, id="tag"),
    ],
)
async def test_remove_device_clears_all_device_discovery_topics(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    other_component: dict[str, Any],
) -> None:
    """Test removing a device clears every device discovery topic of the device."""
    mqtt_mock = await mqtt_mock_entry()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    other_topic = "homeassistant/device/other/config"
    async_fire_mqtt_message(
        hass,
        DESIRED_STATE_DEVICE_TOPIC,
        _desired_state_payload({"sw1": DESIRED_STATE_SWITCH_1}),
    )
    async_fire_mqtt_message(
        hass, other_topic, _desired_state_payload({"item": other_component})
    )
    # A device discovery topic of another device is kept
    async_fire_mqtt_message(
        hass,
        "homeassistant/device/unrelated/config",
        _desired_state_payload(
            {"sw3": DESIRED_STATE_SWITCH_2 | {"uniq_id": "sw3"}},
            {"ids": ["unrelated"], "name": "Other"},
        ),
    )
    await hass.async_block_till_done()
    device_id = _desired_state_device_id(hass, device_registry)
    assert device_id is not None
    mqtt_mock.async_publish.reset_mock()

    # The broker does not return the cleared topics before the device is removed
    with patch("homeassistant.components.mqtt.discovery.async_publish") as hook_publish:
        response = await ws_client.remove_device(device_id)
        assert response["success"]
        await hass.async_block_till_done()
    assert _desired_state_device_id(hass, device_registry) is None
    assert hook_publish.mock_calls == [
        call(hass, other_topic, None, retain=True),
        call(hass, DESIRED_STATE_DEVICE_TOPIC, None, retain=True),
    ]
    mqtt_mock.async_publish.assert_not_called()


async def test_remove_device_clears_topic_of_pending_component(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing a device with a component waiting for its platform."""
    await mqtt_mock_entry()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    other_topic = "homeassistant/device/other/config"
    async_fire_mqtt_message(
        hass,
        DESIRED_STATE_DEVICE_TOPIC,
        _desired_state_payload({"sw1": DESIRED_STATE_SWITCH_1}),
    )
    await hass.async_block_till_done()
    device_id = _desired_state_device_id(hass, device_registry)
    assert device_id is not None
    # The entity of the pending sensor is registered before a restart
    entity_registry.async_get_or_create(
        "sensor",
        mqtt.DOMAIN,
        "sens1",
        config_entry=hass.config_entries.async_entries(mqtt.DOMAIN)[0],
        device_id=device_id,
    )
    setup_started = asyncio.Event()
    platform_setup = asyncio.Event()
    forward_entry_setup = mqtt.discovery.async_forward_entry_setup_and_setup_discovery

    async def _wait_for_platform_setup(*args: Any) -> None:
        setup_started.set()
        await platform_setup.wait()
        await forward_entry_setup(*args)

    with patch(
        "homeassistant.components.mqtt.discovery.async_forward_entry_setup_and_setup_discovery",
        side_effect=_wait_for_platform_setup,
    ):
        async_fire_mqtt_message(
            hass,
            other_topic,
            _desired_state_payload(
                {"sens1": {"p": "sensor", "stat_t": "sens1/state", "uniq_id": "sens1"}}
            ),
        )
        await setup_started.wait()
        assert ("sensor", "other sens1") in hass.data[
            DATA_MQTT
        ].discovery_pending_discovered

        # The broker does not return the cleared topics before the device is removed
        with patch(
            "homeassistant.components.mqtt.discovery.async_publish"
        ) as hook_publish:
            response = await ws_client.remove_device(device_id)
            assert response["success"]
        assert hook_publish.mock_calls == [
            call(hass, other_topic, None, retain=True),
            call(hass, DESIRED_STATE_DEVICE_TOPIC, None, retain=True),
        ]
        async_fire_mqtt_message(hass, other_topic, "")
        platform_setup.set()
        await hass.async_block_till_done()
    assert _desired_state_device_id(hass, device_registry) is None
    assert not entity_registry.async_get_entity_id("sensor", mqtt.DOMAIN, "sens1")


@pytest.mark.parametrize(
    "removed_enabled_by_default",
    [pytest.param(True, id="enabled"), pytest.param(False, id="disabled")],
)
async def test_remove_device_component_keeps_disabled_components(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    removed_enabled_by_default: bool,
) -> None:
    """Test removing a device component keeps the remaining disabled components."""
    mqtt_mock = await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    device_config["cmps"]["sens1"]["enabled_by_default"] = removed_enabled_by_default
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "bla"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    disabled_entry = entity_registry.async_get("sensor.bla_disabled")
    assert disabled_entry is not None
    mqtt_mock.async_publish.reset_mock()

    # Only disabled components remain after removing sens1
    del device_config["cmps"]["sens1"]
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_enabled")
    # The device and the remaining disabled component are kept, not recreated
    assert device_registry.async_get(device_entry.id) is not None
    assert entity_registry.async_get("sensor.bla_disabled") == disabled_entry
    mqtt_mock.async_publish.assert_not_called()


@pytest.mark.parametrize(
    "enabled_by_default",
    [pytest.param(True, id="enabled"), pytest.param(False, id="disabled")],
)
async def test_remove_device_with_disabled_components(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    enabled_by_default: bool,
) -> None:
    """Test an empty device discovery payload removes disabled components too."""
    await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    device_config["cmps"]["sens1"]["enabled_by_default"] = enabled_by_default
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("sensor.bla_enabled")
    assert entity_registry.async_is_registered("sensor.bla_disabled")

    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", "")
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_enabled")
    assert not entity_registry.async_is_registered("sensor.bla_disabled")
    assert (
        device_registry.async_get_device_by_identifier(
            ("mqtt", "bla"), hass.config_entries.async_entries("mqtt")[0].entry_id
        )
        is None
    )


@pytest.mark.parametrize(
    ("discovery_topic", "config"),
    [
        pytest.param(
            "homeassistant/sensor/bla/sens2/config",
            {
                "name": "Disabled",
                "state_topic": "test-topic",
                "unique_id": "very_unique2",
                "enabled_by_default": False,
                "dev": {"identifiers": ["bla"], "name": "bla"},
            },
            id="single_component",
        ),
        pytest.param(
            "homeassistant/device/bla/config",
            DISABLED_COMPONENT_DEVICE_CONFIG,
            id="device",
        ),
    ],
)
async def test_discovery_migration_keeps_disabled_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    discovery_topic: str,
    config: dict[str, Any],
) -> None:
    """Test a discovery migration request does not remove a disabled component."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, discovery_topic, json.dumps(config))
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("sensor.bla_disabled")

    async_fire_mqtt_message(
        hass, discovery_topic, json.dumps({"migrate_discovery": True})
    )
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("sensor.bla_disabled")


async def test_remove_single_component_keeps_disabled_device_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing a single component keeps a shared device discovered device."""
    mqtt_mock = await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    del device_config["cmps"]["sens1"]
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    # A single component sharing the device with the disabled device component
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/single/config",
        json.dumps(
            {
                "name": "Single",
                "state_topic": "test-topic",
                "unique_id": "very_unique_single",
                "dev": {"identifiers": ["bla"]},
            }
        ),
    )
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "bla"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    disabled_entry = entity_registry.async_get("sensor.bla_disabled")
    assert disabled_entry is not None
    assert hass.states.get("sensor.bla_single") is not None
    mqtt_mock.async_publish.reset_mock()

    async_fire_mqtt_message(hass, "homeassistant/sensor/single/config", "")
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_single")
    assert device_registry.async_get(device_entry.id) is not None
    assert entity_registry.async_get("sensor.bla_disabled") == disabled_entry
    mqtt_mock.async_publish.assert_not_called()


async def _async_keep_disabled(hass: HomeAssistant, payload: str) -> None:
    """Keep the disabled entity as it was removed after disabling."""


async def _async_rediscover(hass: HomeAssistant, payload: str) -> None:
    """Receive the device discovery payload again, e.g. after a restart."""
    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", payload)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "after_disabling",
    [
        pytest.param(_async_keep_disabled, id="disabled"),
        pytest.param(_async_rediscover, id="rediscovered"),
    ],
)
async def test_user_disabled_device_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    after_disabling: Callable[[HomeAssistant, str], Awaitable[None]],
) -> None:
    """Test a device component disabled by the user is cleaned up."""
    mqtt_mock = await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    device_config["cmps"]["sens2"]["enabled_by_default"] = True
    payload = json.dumps(device_config)
    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", payload)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "bla"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    entity_registry.async_update_entity(
        "sensor.bla_disabled", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    await after_disabling(hass, payload)
    disabled_entry = entity_registry.async_get("sensor.bla_disabled")
    assert disabled_entry is not None
    assert hass.states.get("sensor.bla_disabled") is None
    mqtt_mock.async_publish.reset_mock()

    # Only the component disabled by the user remains after removing sens1
    del device_config["cmps"]["sens1"]
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_enabled")
    assert device_registry.async_get(device_entry.id) is not None
    assert entity_registry.async_get("sensor.bla_disabled") == disabled_entry
    mqtt_mock.async_publish.assert_not_called()

    # An empty device discovery payload removes the disabled component and device
    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", "")
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_disabled")
    assert device_registry.async_get(device_entry.id) is None


async def test_remove_last_device_component_from_registry(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing the last device component from the registry removes the device.

    The topic is cleared, as the device has no components left.
    """
    mqtt_mock = await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    del device_config["cmps"]["sens2"]
    payload = json.dumps(device_config)
    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", payload)
    await hass.async_block_till_done()
    config_entry_id = hass.config_entries.async_entries("mqtt")[0].entry_id
    assert device_registry.async_get_device_by_identifier(
        ("mqtt", "bla"), config_entry_id
    )
    mqtt_mock.async_publish.reset_mock()

    entity_registry.async_remove("sensor.bla_enabled")
    await hass.async_block_till_done()
    assert not device_registry.async_get_device_by_identifier(
        ("mqtt", "bla"), config_entry_id
    )
    mqtt_mock.async_publish.assert_called_once_with(
        "homeassistant/device/bla/config", None, 0, True, message_expiry_interval=None
    )

    # The component and device are added again with the next discovery payload
    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", payload)
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("sensor.bla_enabled")
    assert device_registry.async_get_device_by_identifier(
        ("mqtt", "bla"), config_entry_id
    )


SINGLE_DISABLED_COMPONENT_CONFIG = {
    "name": "Disabled",
    "state_topic": "test-topic",
    "unique_id": "very_unique2",
    "enabled_by_default": False,
    "dev": {"identifiers": ["bla"], "name": "bla"},
    "o": {"name": "bla2mqtt", "sw": "0.9"},
}


async def test_conflicting_config_for_disabled_device_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a config on another topic does not replace a disabled component."""
    mqtt_mock = await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device/bla/config",
        json.dumps(DISABLED_COMPONENT_DEVICE_CONFIG),
    )
    await hass.async_block_till_done()
    disabled_entry = entity_registry.async_get("sensor.bla_disabled")
    assert disabled_entry is not None
    mqtt_mock.async_publish.reset_mock()

    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/bla/sens2/config",
        json.dumps(SINGLE_DISABLED_COMPONENT_CONFIG),
    )
    await hass.async_block_till_done()
    assert (
        "Received a conflicting MQTT discovery message for disabled sensor "
        "'bla sens2' which was previously discovered on topic "
        "homeassistant/device/bla/config from external application bla2mqtt, "
        "version: 1.0; the conflicting discovery message was received on topic "
        "homeassistant/sensor/bla/sens2/config from external application "
        "bla2mqtt, version: 0.9; to move the component to another discovery "
        'topic, publish {"migrate_discovery": true} to '
        "homeassistant/device/bla/config first" in caplog.text
    )

    # The disabled component is still bound to the device discovery topic
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/sens2/config", "")
    await hass.async_block_till_done()
    assert entity_registry.async_get("sensor.bla_disabled") == disabled_entry
    assert IGNORED_DISABLED_COMPONENT_REMOVAL_WARNING in caplog.text
    mqtt_mock.async_publish.assert_not_called()


async def test_rollback_disabled_device_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a disabled device component can be rolled back to single discovery."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device/bla/config",
        json.dumps(DISABLED_COMPONENT_DEVICE_CONFIG),
    )
    await hass.async_block_till_done()
    disabled_entry = entity_registry.async_get("sensor.bla_disabled")
    assert disabled_entry is not None

    # Start the migration, so the components can be discovered on another topic
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps({"migrate_discovery": True})
    )
    await hass.async_block_till_done()
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/bla/sens2/config",
        json.dumps(SINGLE_DISABLED_COMPONENT_CONFIG),
    )
    await hass.async_block_till_done()
    assert entity_registry.async_get("sensor.bla_disabled") == disabled_entry

    # The disabled component is now bound to the single component discovery topic
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/sens2/config", "")
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_disabled")


async def test_config_for_removed_disabled_device_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a removed disabled component can be discovered on another topic."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device/bla/config",
        json.dumps(DISABLED_COMPONENT_DEVICE_CONFIG),
    )
    await hass.async_block_till_done()
    entity_registry.async_remove("sensor.bla_disabled")
    await hass.async_block_till_done()

    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/bla/sens2/config",
        json.dumps(SINGLE_DISABLED_COMPONENT_CONFIG),
    )
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("sensor.bla_disabled")

    # The disabled component is now bound to the single component discovery topic
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/sens2/config", "")
    await hass.async_block_till_done()
    assert not entity_registry.async_is_registered("sensor.bla_disabled")


async def test_removing_deleted_disabled_component_keeps_replacement(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a deleted disabled component is no longer tracked."""
    await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    entity_registry.async_remove("sensor.bla_disabled")
    await hass.async_block_till_done()

    # A new entity takes over the unique ID of the deleted entity
    config = {
        "name": "Replacement",
        "state_topic": "test-topic",
        "unique_id": "very_unique2",
    }
    async_fire_mqtt_message(
        hass, "homeassistant/sensor/other/config", json.dumps(config)
    )
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "very_unique2")
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Replacement"

    # Removing the deleted component from the device keeps the replacement
    device_config["cmps"]["sens2"] = {"platform": "sensor"}
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps(device_config)
    )
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered(entity_id)
    assert hass.states.get("sensor.bla_enabled") is not None


async def test_removed_disabled_entity_stops_tracking_its_entity_id(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing another entity with the entity ID of a removed entity."""
    mqtt_mock = await mqtt_mock_entry()
    config = {
        "name": "Disabled",
        "state_topic": "test-topic",
        "unique_id": "very_unique",
        "enabled_by_default": False,
    }
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/config", json.dumps(config))
    await hass.async_block_till_done()
    entity_registry.async_remove("sensor.disabled")
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_called_once_with(
        "homeassistant/sensor/bla/config", None, 0, True, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    replacement = entity_registry.async_get_or_create(
        "sensor", "test", "other", suggested_object_id="disabled"
    )
    assert replacement.entity_id == "sensor.disabled"
    entity_registry.async_remove(replacement.entity_id)
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_not_called()


async def test_rollback_re_enabled_device_component(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a device component can be rolled back after it was re-enabled."""
    await mqtt_mock_entry()
    device_config = copy.deepcopy(DISABLED_COMPONENT_DEVICE_CONFIG)
    device_config["cmps"]["sens2"]["enabled_by_default"] = True
    payload = json.dumps(device_config)
    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", payload)
    await hass.async_block_till_done()

    entity_registry.async_update_entity(
        "sensor.bla_disabled", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    entity_registry.async_update_entity("sensor.bla_disabled", disabled_by=None)
    # The re-enabled component is loaded again with the next discovery payload
    async_fire_mqtt_message(hass, "homeassistant/device/bla/config", payload)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bla_disabled") is not None

    # Roll back the component to single component discovery
    async_fire_mqtt_message(
        hass, "homeassistant/device/bla/config", json.dumps({"migrate_discovery": True})
    )
    await hass.async_block_till_done()
    single_config = copy.deepcopy(SINGLE_DISABLED_COMPONENT_CONFIG)
    single_config["enabled_by_default"] = True
    async_fire_mqtt_message(
        hass, "homeassistant/sensor/bla/sens2/config", json.dumps(single_config)
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bla_disabled") is not None
    assert "conflicting MQTT discovery message for disabled" not in caplog.text


async def test_clean_up_registry_monitoring(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test registry monitoring hook is removed after a reload."""
    await mqtt_mock_entry()
    hooks: dict = hass.data["mqtt"].discovery_registry_hooks
    # discover an entity that is not enabled by default
    config1 = {
        "name": "sbfspot_12345",
        "state_topic": "homeassistant_test/sensor/sbfspot_0/sbfspot_12345/",
        "unique_id": "sbfspot_12345",
        "enabled_by_default": False,
        "device": {
            "identifiers": ["sbfspot_12345"],
            "name": "sbfspot_12345",
            "sw_version": "1.0",
            "connections": [["mac", "12:34:56:AB:CD:EF"]],
        },
    }
    # Publish it config
    # Since it is not enabled_by_default the sensor will not be loaded
    # it should register a hook for monitoring the entity registry
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/sbfspot_12345/config",
        json.dumps(config1),
    )
    await hass.async_block_till_done()
    assert len(hooks) == 1

    # Publish it again no new monitor should be started
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/sbfspot_12345/config",
        json.dumps(config1),
    )
    await hass.async_block_till_done()
    assert len(hooks) == 1

    # Verify device is created
    device_entry = device_registry.async_get_device_by_connection(
        ("mac", "12:34:56:AB:CD:EF"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )
    assert device_entry is not None

    # Enload the entry
    # The monitoring should be cleared
    await help_test_unload_config_entry(hass)
    assert len(hooks) == 0


async def test_registry_hook_installed_when_readd_after_rename_aborts(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the registry cleanup hook is installed when an aborted re-add follows a rename.

    Renaming the entity_id of an entity which has not opted in to an in-place
    change makes core remove and re-add the same entity object. _added_to_hass is
    set on a successful add and must be reset on every add attempt, otherwise an
    aborted re-add would see the stale value and skip installing the registry hook
    while the registry entry still exists, leaking the retained discovery topic
    when the entity is later removed.
    """
    await mqtt_mock_entry()
    hooks: dict = hass.data["mqtt"].discovery_registry_hooks
    config = {
        "name": "milk",
        "state_topic": "test-topic",
        "unique_id": "very_unique",
    }
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/config", json.dumps(config))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.milk") is not None
    assert len(hooks) == 0

    async def _raise_on_readd(self: MqttEntity) -> None:
        raise ValueError("Simulated re-add failure")

    # MQTT entities are renamed in place, force the remove and re-add of the same
    # object; the patched hook aborts the re-add.
    with (
        patch(
            "homeassistant.helpers.entity._entity_class_requires_readd",
            return_value=True,
        ),
        patch.object(MqttEntity, "async_added_to_hass", _raise_on_readd),
    ):
        entity_registry.async_update_entity(
            "sensor.milk", new_entity_id="sensor.renamed_milk"
        )
        await hass.async_block_till_done()

    # The registry entry survives the aborted re-add, so its retained discovery
    # topic must be monitored for cleanup.
    assert entity_registry.async_get("sensor.renamed_milk") is not None
    assert len(hooks) == 1
    assert ("sensor", "bla") in hooks


async def test_unique_id_collission_has_priority(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test unique_id collision has priority over disabled items."""
    await mqtt_mock_entry()
    config = {
        "state_topic": "homeassistant_test/sensor/sbfspot_0/sbfspot_12345/",
        "unique_id": "sbfspot_12345",
        "enabled_by_default": False,
        "device": {
            "identifiers": ["sbfspot_12345"],
            "name": "abc123",
            "sw_version": "1.0",
            "connections": [["mac", "12:34:56:AB:CD:EF"]],
        },
    }
    # discover an entity that is not unique and disabled by default
    # (part 1), will be added
    config_not_unique1 = copy.deepcopy(config)
    config_not_unique1["name"] = "sbfspot_12345_1"
    config_not_unique1["unique_id"] = "not_unique"
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/sbfspot_12345_1/config",
        json.dumps(config_not_unique1),
    )
    # discover an entity that is not unique (part 2), will not be
    # added, and the registry entry is cleared
    config_not_unique2 = copy.deepcopy(config_not_unique1)
    config_not_unique2["name"] = "sbfspot_12345_2"
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/sbfspot_12345_2/config",
        json.dumps(config_not_unique2),
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.abc123_sbfspot_12345_1") is None  # not enabled
    assert hass.states.get("sensor.abc123_sbfspot_12345_2") is None  # not unique

    # Verify the first entity is created
    assert entity_registry.async_get("sensor.abc123_sbfspot_12345_1") is not None
    # Verify the second entity is not created because it is not unique
    assert entity_registry.async_get("sensor.abc123_sbfspot_12345_2") is None


DUPLICATE_UNIQUE_ID_DISABLED_DEVICE = "0AFFD2"
DUPLICATE_UNIQUE_ID_ENABLED_DEVICE = "0AFFD3"
DUPLICATE_UNIQUE_ID_ENTITY_ID = "sensor.wall_clock"


def _single_component_duplicate_unique_id(device_identifier: str) -> tuple[str, str]:
    """Return a single component discovery topic and payload."""
    return f"homeassistant/sensor/{device_identifier}/clock/config", json.dumps(
        {
            "device": {"identifiers": [device_identifier], "name": "Wall"},
            "o": {"name": "bla2mqtt"},
            "name": "Clock",
            "state_topic": "test-topic",
            "unique_id": "clock",
        }
    )


def _device_duplicate_unique_id(device_identifier: str) -> tuple[str, str]:
    """Return a device discovery topic and payload."""
    return f"homeassistant/device/{device_identifier}/config", json.dumps(
        {
            "device": {"identifiers": [device_identifier], "name": "Wall"},
            "o": {"name": "bla2mqtt"},
            "cmps": {
                "clock": {
                    "platform": "sensor",
                    "name": "Clock",
                    "state_topic": "test-topic",
                    "unique_id": "clock",
                }
            },
        }
    )


async def _async_reload_and_replay(
    hass: HomeAssistant, retained_discovery: list[tuple[str, str]]
) -> int:
    """Reload the MQTT entry, replay retained discovery and return requested reloads."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    with patch("homeassistant.components.mqtt.client.AsyncMQTTClient"):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    for topic, payload in retained_discovery:
        async_fire_mqtt_message(hass, topic, payload, retain=True)
    await hass.async_block_till_done()
    # An entity that was enabled in the registry requests a delayed reload
    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        async_fire_time_changed(
            hass,
            dt_util.utcnow()
            + timedelta(seconds=config_entries.RELOAD_AFTER_UPDATE_DELAY + 1),
        )
        await hass.async_block_till_done()
    return mock_schedule_reload.call_count


@pytest.mark.parametrize(
    "discovery",
    [
        pytest.param(_single_component_duplicate_unique_id, id="single_component"),
        pytest.param(_device_duplicate_unique_id, id="device_discovery"),
    ],
)
@pytest.mark.parametrize(
    ("replay_order", "owner", "disabled_by", "error"),
    [
        pytest.param(
            (DUPLICATE_UNIQUE_ID_DISABLED_DEVICE, DUPLICATE_UNIQUE_ID_ENABLED_DEVICE),
            DUPLICATE_UNIQUE_ID_DISABLED_DEVICE,
            er.RegistryEntryDisabler.DEVICE,
            "unique ID 'clock' is already used by disabled entity sensor.wall_clock",
            id="disabled_device_first",
        ),
        pytest.param(
            (DUPLICATE_UNIQUE_ID_ENABLED_DEVICE, DUPLICATE_UNIQUE_ID_DISABLED_DEVICE),
            DUPLICATE_UNIQUE_ID_ENABLED_DEVICE,
            None,
            "Platform mqtt does not generate unique IDs",
            id="enabled_device_first",
        ),
    ],
)
async def test_duplicate_unique_id_on_disabled_device_does_not_reload(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    discovery: Callable[[str], tuple[str, str]],
    replay_order: tuple[str, str],
    owner: str,
    disabled_by: er.RegistryEntryDisabler | None,
    error: str,
) -> None:
    """Test a unique ID shared with a disabled device does not cause a reload loop."""
    await mqtt_mock_entry()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, DUPLICATE_UNIQUE_ID_DISABLED_DEVICE)},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    async_fire_mqtt_message(
        hass, *discovery(DUPLICATE_UNIQUE_ID_ENABLED_DEVICE), retain=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(DUPLICATE_UNIQUE_ID_ENTITY_ID) is not None
    retained_discovery = [discovery(identifier) for identifier in replay_order]

    assert await _async_reload_and_replay(hass, retained_discovery) == 0
    assert error in caplog.text
    caplog.clear()

    # The first discovered entity still wins after the next reload
    assert await _async_reload_and_replay(hass, retained_discovery) == 0
    assert error in caplog.text
    owner_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, owner), entry.entry_id
    )
    assert owner_device is not None
    registry_entry = entity_registry.async_get(DUPLICATE_UNIQUE_ID_ENTITY_ID)
    assert registry_entry is not None
    assert registry_entry.device_id == owner_device.id
    assert registry_entry.disabled_by is disabled_by


async def test_duplicate_unique_id_of_disabled_entity_logs_discovery_topics(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the error for a duplicate unique ID refers to both discovery topics."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/bla/sens2/config",
        json.dumps(SINGLE_DISABLED_COMPONENT_CONFIG),
    )
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/other/sens2/config",
        json.dumps(
            SINGLE_DISABLED_COMPONENT_CONFIG
            | {"dev": {"identifiers": ["other"], "name": "other"}}
        ),
    )
    await hass.async_block_till_done()
    assert (
        "Ignoring discovered sensor on topic homeassistant/sensor/other/sens2/config "
        "from external application bla2mqtt, version: 0.9, unique ID 'very_unique2' "
        "is already used by disabled entity sensor.bla_disabled which was discovered "
        "on topic homeassistant/sensor/bla/sens2/config from external application "
        "bla2mqtt, version: 0.9; to resolve the duplicate unique ID, publish an "
        "empty retained payload to at least one of these discovery topics"
        in caplog.text
    )
    assert not entity_registry.async_is_registered("sensor.other_disabled")


async def test_duplicate_unique_id_of_re_enabled_entity_is_discovered(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a duplicate unique ID is not ignored when the entity was enabled."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/bla/sens2/config",
        json.dumps(SINGLE_DISABLED_COMPONENT_CONFIG),
    )
    await hass.async_block_till_done()
    # The entity is not loaded until the config entry is reloaded
    entity_registry.async_update_entity("sensor.bla_disabled", disabled_by=None)

    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/other/sens2/config",
        json.dumps(
            SINGLE_DISABLED_COMPONENT_CONFIG
            | {"dev": {"identifiers": ["other"], "name": "other"}}
        ),
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bla_disabled") is not None
    assert "is already used by disabled entity" not in caplog.text


async def test_update_with_bad_config_not_breaks_discovery(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test a bad update does not break discovery."""
    await mqtt_mock_entry()
    # discover a sensor
    config1 = {
        "name": "sbfspot_12345",
        "state_topic": "homeassistant_test/sensor/sbfspot_0/state",
    }
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/config",
        json.dumps(config1),
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.sbfspot_12345") is not None
    # update with a breaking config
    config2 = {
        "name": "sbfspot_12345",
        "availability": 1,
        "state_topic": "homeassistant_test/sensor/sbfspot_0/state",
    }
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/config",
        json.dumps(config2),
    )
    await hass.async_block_till_done()
    # update the state topic
    config3 = {
        "name": "sbfspot_12345",
        "state_topic": "homeassistant_test/sensor/sbfspot_0/new_state_topic",
    }
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/sbfspot_0/config",
        json.dumps(config3),
    )
    await hass.async_block_till_done()

    # Send an update for the state
    async_fire_mqtt_message(
        hass,
        "homeassistant_test/sensor/sbfspot_0/new_state_topic",
        "new_value",
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.sbfspot_12345")
    assert state and state.state == "new_value"


@pytest.mark.parametrize(
    "signal_message",
    [
        MQTT_DISCOVERY_NEW,
        MQTT_DISCOVERY_UPDATED,
        MQTT_DISCOVERY_DONE,
    ],
)
async def test_discovery_dispatcher_signal_type_messages(
    hass: HomeAssistant, signal_message: SignalTypeFormat[MQTTDiscoveryPayload]
) -> None:
    """Test discovery dispatcher messages."""

    domain_id_tuple = ("sensor", "very_unique")
    test_data = {"name": "test", "state_topic": "test-topic"}
    calls = []

    def _callback(*args) -> None:
        calls.append(*args)

    unsub = async_dispatcher_connect(
        hass, signal_message.format(*domain_id_tuple), _callback
    )
    async_dispatcher_send(hass, signal_message.format(*domain_id_tuple), test_data)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0] == test_data
    unsub()


@pytest.mark.parametrize(
    ("discovery_topic", "discovery_payload", "entity_ids"),
    [
        (
            "homeassistant/device/bla/config",
            '{ "device":{"identifiers":["0AFFD2"]},'
            '  "o": {"name": "foobar"},'
            '  "state_topic": "foobar/sensor-shared",'
            '  "cmps": {"sens1": {'
            '  "platform": "sensor",'
            '  "name": "sensor1",'
            '  "unique_id": "unique1"'
            ' },"sens2": {'
            '  "platform": "sensor",'
            '  "name": "sensor2",'
            '  "unique_id": "unique2"'
            ' },"sens3": {'
            '  "platform": "sensor",'
            '  "name": "sensor3",'
            '  "state_topic": "foobar/sensor3",'
            '  "unique_id": "unique3"'
            "}}}",
            ["sensor.mqtt_sensor1", "sensor.mqtt_sensor2", "sensor.mqtt_sensor3"],
        ),
    ],
)
async def test_shared_state_topic(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    discovery_topic: str,
    discovery_payload: str,
    entity_ids: list[str],
) -> None:
    """Test a shared state_topic can be used."""
    await mqtt_mock_entry()

    async_fire_mqtt_message(hass, discovery_topic, discovery_payload)
    await hass.async_block_till_done()

    # Verify device and registry entries are created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    for entity_id in entity_ids:
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None

        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "foobar/sensor-shared", "New state")

    entity_id = entity_ids[0]
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "New state"
    entity_id = entity_ids[1]
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "New state"
    entity_id = entity_ids[2]
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "foobar/sensor3", "New state3")
    entity_id = entity_ids[2]
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "New state3"


@pytest.mark.parametrize("single_configs", [copy.deepcopy(TEST_SINGLE_CONFIGS)])
async def test_discovery_with_late_via_device_discovery(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    tag_mock: AsyncMock,
    single_configs: list[tuple[str, dict[str, Any]]],
) -> None:
    """Test a via device is available and the discovery of the via device is late."""
    await mqtt_mock_entry()

    await hass.async_block_till_done()
    await hass.async_block_till_done()

    via_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "id_via_very_unique"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )
    assert via_device_entry is None
    # Discovery single config schema
    for discovery_topic, config in single_configs:
        config["device"]["via_device"] = "id_via_very_unique"
        payload = json.dumps(config)
        async_fire_mqtt_message(
            hass,
            discovery_topic,
            payload,
        )
        via_device_entry = device_registry.async_get_device_by_identifier(
            ("mqtt", "id_via_very_unique"),
            hass.config_entries.async_entries("mqtt")[0].entry_id,
        )
        assert via_device_entry is not None
        assert via_device_entry.name == "MQTT"

    await hass.async_block_till_done()

    # The child device links to the stub via device by via_device_id
    stub_id = via_device_entry.id
    child_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert child_device_entry is not None
    assert child_device_entry.via_device_id == stub_id

    # Now discover the via device (a switch)
    via_device_config = {
        "name": None,
        "command_topic": "test-switch-topic",
        "unique_id": "very_unique_switch",
        "device": {"identifiers": ["id_via_very_unique"], "name": "My Switch"},
    }
    payload = json.dumps(via_device_config)
    via_device_discovery_topic = "homeassistant/switch/very_unique/config"
    async_fire_mqtt_message(
        hass,
        via_device_discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    via_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "id_via_very_unique"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )
    assert via_device_entry is not None
    assert via_device_entry.name == "My Switch"
    # The stub merges into the announced device, keeping its id, so the link
    # from the child device survives
    assert via_device_entry.id == stub_id
    child_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert child_device_entry is not None
    assert child_device_entry.via_device_id == stub_id

    await help_check_discovered_items(hass, device_registry, tag_mock)


@pytest.mark.parametrize("single_configs", [copy.deepcopy(TEST_SINGLE_CONFIGS)])
async def test_discovery_with_late_via_device_update(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    tag_mock: AsyncMock,
    single_configs: list[tuple[str, dict[str, Any]]],
) -> None:
    """Test via device discovery is set via an update."""
    await mqtt_mock_entry()

    await hass.async_block_till_done()
    await hass.async_block_till_done()

    via_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "id_via_very_unique"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )
    assert via_device_entry is None
    # Discovery single config schema without via device
    for discovery_topic, config in single_configs:
        payload = json.dumps(config)
        async_fire_mqtt_message(
            hass,
            discovery_topic,
            payload,
        )
        via_device_entry = device_registry.async_get_device_by_identifier(
            ("mqtt", "id_via_very_unique"),
            hass.config_entries.async_entries("mqtt")[0].entry_id,
        )
        await hass.async_block_till_done()
        await hass.async_block_till_done()
        assert via_device_entry is None

    # Resend the discovery update to set the via device
    for discovery_topic, config in single_configs:
        config["device"]["via_device"] = "id_via_very_unique"
        payload = json.dumps(config)
        async_fire_mqtt_message(
            hass,
            discovery_topic,
            payload,
        )
        via_device_entry = device_registry.async_get_device_by_identifier(
            ("mqtt", "id_via_very_unique"),
            hass.config_entries.async_entries("mqtt")[0].entry_id,
        )
        assert via_device_entry is not None
        assert via_device_entry.name == "MQTT"

    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # The discovery update established the via_device_id link on the child device
    stub_id = via_device_entry.id
    child_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert child_device_entry is not None
    assert child_device_entry.via_device_id == stub_id

    # Now discover the via device (a switch)
    via_device_config = {
        "name": None,
        "command_topic": "test-switch-topic",
        "unique_id": "very_unique_switch",
        "device": {"identifiers": ["id_via_very_unique"], "name": "My Switch"},
    }
    payload = json.dumps(via_device_config)
    via_device_discovery_topic = "homeassistant/switch/very_unique/config"
    async_fire_mqtt_message(
        hass,
        via_device_discovery_topic,
        payload,
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    via_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "id_via_very_unique"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )
    assert via_device_entry is not None
    assert via_device_entry.name == "My Switch"
    assert via_device_entry.id == stub_id
    child_device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert child_device_entry is not None
    assert child_device_entry.via_device_id == stub_id

    await help_check_discovered_items(hass, device_registry, tag_mock)


async def test_via_device_relinks_after_parent_removed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test a child re-links to its via device after the parent is removed."""
    await mqtt_mock_entry()

    parent_config = {
        "name": "Parent",
        "command_topic": "test-parent-topic",
        "unique_id": "parent_unique",
        "device": {"identifiers": ["parent-id"], "name": "Parent"},
    }
    async_fire_mqtt_message(
        hass, "homeassistant/switch/parent/config", json.dumps(parent_config)
    )
    child_config = {
        "name": "Child",
        "state_topic": "test-child-topic",
        "event_types": ["press"],
        "unique_id": "child_unique",
        "device": {"identifiers": ["child-id"], "via_device": "parent-id"},
    }
    async_fire_mqtt_message(
        hass, "homeassistant/event/child/config", json.dumps(child_config)
    )
    await hass.async_block_till_done()

    parent = device_registry.async_get_device_by_identifier(
        ("mqtt", "parent-id"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    child = device_registry.async_get_device_by_identifier(
        ("mqtt", "child-id"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert parent is not None
    assert child is not None
    assert child.via_device_id == parent.id

    # Removing the parent clears the child's via_device_id
    device_registry.async_remove_device(parent.id)
    await hass.async_block_till_done()
    child = device_registry.async_get_device_by_identifier(
        ("mqtt", "child-id"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert child is not None
    assert child.via_device_id is None

    # A child discovery update re-creates the via device stub and re-links
    child_config["name"] = "Child updated"
    async_fire_mqtt_message(
        hass, "homeassistant/event/child/config", json.dumps(child_config)
    )
    await hass.async_block_till_done()

    parent_stub = device_registry.async_get_device_by_identifier(
        ("mqtt", "parent-id"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    child = device_registry.async_get_device_by_identifier(
        ("mqtt", "child-id"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert parent_stub is not None
    assert child is not None
    assert child.via_device_id == parent_stub.id


@pytest.mark.parametrize(
    "identifiers", [["sensor-id"], ["other-id", "sensor-id"]], ids=["single", "multi"]
)
async def test_self_referencing_via_device_is_ignored(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    identifiers: list[str],
) -> None:
    """Test a via_device that references the device itself is ignored.

    The device registry rejects a device being its own via device, which used to
    abort adding the entity.
    """
    await mqtt_mock_entry()

    config = {
        "name": "Temperature",
        "state_topic": "test-sensor-topic",
        "unique_id": "sensor_unique",
        "device": {"identifiers": identifiers, "via_device": "sensor-id"},
    }
    async_fire_mqtt_message(
        hass, "homeassistant/sensor/sensor_unique/config", json.dumps(config)
    )
    await hass.async_block_till_done()

    assert "Error adding entity" not in caplog.text
    entity_id = entity_registry.async_get_entity_id("sensor", "mqtt", "sensor_unique")
    assert entity_id is not None
    assert hass.states.get(entity_id) is not None
    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "sensor-id"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None
    assert device.via_device_id is None
    assert "has via_device 'sensor-id' that references the device itself" in (
        caplog.text
    )


@pytest.mark.parametrize(
    ("first_device", "second_device"),
    [
        (
            {"identifiers": ["old-id", "new-id"]},
            {"identifiers": ["new-id"], "via_device": "old-id"},
        ),
        (
            {"identifiers": ["old-id"], "connections": [["mac", "02:5b:26:a8:dc:12"]]},
            {
                "identifiers": ["new-id"],
                "connections": [["mac", "02:5b:26:a8:dc:12"]],
                "via_device": "old-id",
            },
        ),
    ],
    ids=["retained_identifier", "connection"],
)
async def test_via_device_resolving_to_device_itself_is_ignored(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    first_device: dict[str, Any],
    second_device: dict[str, Any],
) -> None:
    """Test a via_device that resolves to the device itself is ignored.

    The via_device is not one of the announced identifiers, but resolves to the
    registered device through an identifier retained from an earlier registration
    or through a matching connection.
    """
    await mqtt_mock_entry()

    for unique_id, device in (("first", first_device), ("second", second_device)):
        config = {
            "name": unique_id,
            "state_topic": f"test-{unique_id}-topic",
            "unique_id": unique_id,
            "device": device,
        }
        async_fire_mqtt_message(
            hass, f"homeassistant/sensor/{unique_id}/config", json.dumps(config)
        )
        await hass.async_block_till_done()

    assert "Error adding entity" not in caplog.text
    for unique_id in ("first", "second"):
        entity_id = entity_registry.async_get_entity_id("sensor", "mqtt", unique_id)
        assert entity_id is not None
        assert hass.states.get(entity_id) is not None
    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "old-id"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None
    assert device.via_device_id is None
    assert "has via_device 'old-id' that references the device itself" in caplog.text


@pytest.mark.parametrize(
    "mqtt_config_subentries_data",
    [
        (
            config_entries.ConfigSubentryData(
                data=MOCK_NOTIFY_SUBENTRY_DATA_MULTI,
                subentry_type="device",
                title="Parent subentry device",
            ),
        )
    ],
)
async def test_via_device_across_subentries(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test via_device resolves across subentries within one config entry."""
    await mqtt_mock_entry()

    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    subentry_id = next(iter(config_entry.subentries))
    parent = device_registry.async_get_device_by_identifier(
        (DOMAIN, subentry_id), config_entry.entry_id
    )
    assert parent is not None
    assert parent.config_subentry_id == subentry_id

    child_config = {
        "name": "Child",
        "state_topic": "test-child-topic",
        "event_types": ["press"],
        "unique_id": "child_unique",
        "device": {"identifiers": ["child-id"], "via_device": subentry_id},
    }
    async_fire_mqtt_message(
        hass, "homeassistant/event/child/config", json.dumps(child_config)
    )
    await hass.async_block_till_done()

    child = device_registry.async_get_device_by_identifier(
        (DOMAIN, "child-id"), config_entry.entry_id
    )
    assert child is not None
    # The parent lives in a subentry and the discovered child does not, yet the
    # link resolves because lookups are scoped to the config entry.
    assert child.config_subentry_id is None
    assert child.config_entry_id == parent.config_entry_id
    assert child.via_device_id == parent.id


async def test_shared_options_in_sync_with_device_schema() -> None:
    """Test shared options in device discovery schema are in sync.

    The SHARED_OPTIONS should be in sync with the device discovery schema.
    """
    # Check if shared options are present in the device discovery schema and vice versa.
    for option in SHARED_OPTIONS:
        assert option in DEVICE_DISCOVERY_SCHEMA.schema

    for option in set(DEVICE_DISCOVERY_SCHEMA.schema) - {
        "device",
        "origin",
        "components",
        "child_devices",
    }:
        assert option in SHARED_OPTIONS


@pytest.mark.parametrize(
    ("device_config", "shared_option", "platform_values"),
    [
        (
            TEST_DEVICE_CONFIG | {"encoding": "utf-16"},
            "encoding",
            {
                "device_automation": "utf-16",
                "sensor": "utf-16",
                "tag": "utf-16",
            },
        ),
        (
            TEST_DEVICE_CONFIG | {"state_topic": "blabla"},
            "state_topic",
            {
                "device_automation": "blabla",
                "sensor": "foobar/sensors/bla2/state",
                "tag": "blabla",
            },
        ),
        (
            TEST_DEVICE_CONFIG | {"qos": 1},
            "qos",
            {"device_automation": 1, "sensor": 1, "tag": 1},
        ),
    ],
    ids=["encoding", "state_topic", "qos"],
)
async def test_shared_options_with_device_discovery(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    tag_mock: AsyncMock,
    device_config: dict[str, Any],
    shared_option: str,
    platform_values: dict[str, str | int],
) -> None:
    """Test shared options are passed forward to component configs.

    Shared options should not be overridden. They can exist as extra options,
    and these extra options are ignored if they are not part of the component
    discovery schema.
    Possible shared options are:
        CONF_AVAILABILITY,
        CONF_AVAILABILITY_MODE,
        CONF_AVAILABILITY_TEMPLATE,
        CONF_AVAILABILITY_TOPIC,
        CONF_COMMAND_TOPIC,
        CONF_ENCODING,
        CONF_PAYLOAD_AVAILABLE,
        CONF_PAYLOAD_NOT_AVAILABLE,
        CONF_STATE_TOPIC,
        CONF_QOS.

    Note that not all options are tested.
    """
    mqtt_mock = await mqtt_mock_entry()
    mqtt_mock.reset_mock()

    # Listen to discovery handler to catch the component discovery payloads
    # that are being processed.
    discovery_payloads: dict[str, MQTTDiscoveryPayload] = {}

    async def async_discovery_handler(discovery_payload: MQTTDiscoveryPayload) -> None:
        component = discovery_payload.discovery_data["discovery_hash"][0]
        discovery_payloads[component] = discovery_payload

    handler_handles = [
        async_dispatcher_connect(
            hass, MQTT_DISCOVERY_NEW.format(component, "mqtt"), async_discovery_handler
        )
        for component in platform_values
    ]

    async_fire_mqtt_message(
        hass, TEST_DEVICE_DISCOVERY_TOPIC, json.dumps(device_config)
    )
    await hass.async_block_till_done()

    assert len(handler_handles) == 3

    # Check if shared options are being passed to the component configs
    assert discovery_payloads.keys() == platform_values.keys()
    for component, discovery_payload in discovery_payloads.items():
        assert (
            discovery_payload.discovery_data["discovery_payload"][shared_option]
            == platform_values[component]
        )

    # Cleanup dispatcher handlers
    for handle in handler_handles:
        handle()

    # Verify device and registry entries are created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    # Check if the MQTT items are all available
    await help_check_discovered_items(hass, device_registry, tag_mock)


@pytest.mark.usefixtures("tag_mock")
@pytest.mark.parametrize(
    ("device_config", "qos"),
    [(TEST_DEVICE_CONFIG | {"qos": 1}, 1), (TEST_DEVICE_CONFIG | {"qos": 2}, 2)],
)
async def test_shared_qos_with_device_discovery(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_config: dict[str, Any],
    qos: int,
) -> None:
    """Test shared qos options are passed forward to component configs."""
    mqtt_mock = await mqtt_mock_entry()
    mqtt_mock.reset_mock()
    async_fire_mqtt_message(
        hass, TEST_DEVICE_DISCOVERY_TOPIC, json.dumps(device_config)
    )
    await hass.async_block_till_done()
    # Verify device and registry entries are created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    # Check the subscriptions for tag and sensor were done with shared QoS
    mqtt_mock.async_subscribe.assert_has_calls(
        [call("foobar/tags/bla3/see", ANY, qos, "utf-8", ANY)]
    )
    mqtt_mock.async_subscribe.assert_has_calls(
        [call("foobar/sensors/bla2/state", ANY, qos, "utf-8", ANY)]
    )


@pytest.mark.parametrize(
    ("event_data", "expected"),
    [
        pytest.param(
            {"action": "remove", "device_id": "abc", "device": {}},
            True,
            id="remove",
        ),
        pytest.param(
            {
                "action": "update",
                "device_id": "abc",
                "changes": {"config_entry_id": "mqtt_entry_id"},
            },
            False,
            id="update-config-entry",
        ),
        pytest.param(
            {"action": "update", "device_id": "abc", "changes": {"name": "New name"}},
            False,
            id="update-other",
        ),
    ],
)
async def test_async_removed_from_device(
    event_data: dr.EventDeviceRegistryUpdatedData,
    expected: bool,
) -> None:
    """MQTT leaves a device only when the device is removed.

    A device belongs to a single config entry, so a config-entry change on an update
    event is not a removal; only a 'remove' action is.
    """
    event = Event(dr.EVENT_DEVICE_REGISTRY_UPDATED, event_data)
    assert async_removed_from_device(event) is expected


# The identifiers and the connections belong to two devices registered this session
CONFLICTING_DEVICE = {
    "identifiers": ["device_a"],
    "connections": [["mac", "02:5b:26:a8:dc:12"]],
}
DEVICE_INFO_ERROR = "Unable to register MQTT device"


async def _discover_conflicting_devices(hass: HomeAssistant) -> None:
    """Discover the two devices the conflicting device config refers to."""
    for object_id, device in (
        ("a", {"identifiers": ["device_a"]}),
        ("b", {"connections": [["mac", "02:5b:26:a8:dc:12"]]}),
    ):
        async_fire_mqtt_message(
            hass,
            f"homeassistant/tag/{object_id}/config",
            json.dumps({"topic": f"{object_id}/tag", "device": device}),
        )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("discovery_topic", "config"),
    [
        pytest.param(
            "homeassistant/device_automation/c/config",
            {
                "automation_type": "trigger",
                "topic": "c/trigger",
                "type": "button_short_press",
                "subtype": "button_1",
            },
            id="device_trigger",
        ),
        pytest.param("homeassistant/tag/c/config", {"topic": "c/tag"}, id="tag"),
    ],
)
async def test_discovery_device_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    discovery_topic: str,
    config: dict[str, Any],
) -> None:
    """Test a device trigger or tag of a device that can not be registered."""
    await mqtt_mock_entry()
    await _discover_conflicting_devices(hass)

    async_fire_mqtt_message(
        hass, discovery_topic, json.dumps({**config, "device": CONFLICTING_DEVICE})
    )
    await hass.async_block_till_done()
    assert DEVICE_INFO_ERROR in caplog.text
    assert not [record for record in caplog.records if record.exc_info]

    # The discovery is cancelled, so a valid config is discovered
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        json.dumps({**config, "device": {"identifiers": ["device_c"]}}),
    )
    await hass.async_block_till_done()
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, "device_c"), hass.config_entries.async_entries(DOMAIN)[0].entry_id
    )


@pytest.mark.parametrize(
    ("discovery_topic", "config"),
    [
        pytest.param(
            "homeassistant/device_automation/c/config",
            {
                "automation_type": "trigger",
                "topic": "c/trigger",
                "type": "button_short_press",
                "subtype": "button_1",
            },
            id="device_trigger",
        ),
        pytest.param("homeassistant/tag/c/config", {"topic": "c/tag"}, id="tag"),
    ],
)
async def test_discovery_update_device_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    discovery_topic: str,
    config: dict[str, Any],
) -> None:
    """Test a device trigger or tag update with a device that can not be registered.

    The update is cancelled, and is processed again when it is received again.
    """
    await mqtt_mock_entry()
    await _discover_conflicting_devices(hass)
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        json.dumps({**config, "device": {"identifiers": ["device_c"]}}),
    )
    await hass.async_block_till_done()
    update = json.dumps({**config, "device": CONFLICTING_DEVICE})

    async_fire_mqtt_message(hass, discovery_topic, update)
    await hass.async_block_till_done()
    assert DEVICE_INFO_ERROR in caplog.text
    assert not [record for record in caplog.records if record.exc_info]

    caplog.clear()
    async_fire_mqtt_message(hass, discovery_topic, update)
    await hass.async_block_till_done()
    assert DEVICE_INFO_ERROR in caplog.text


DEVICE_WITH_VIA_DEVICE = {"identifiers": ["no_unique_id"], "via_device": "hub"}
ATTACH_DEVICE_WARNING = "attempts to attach a device to an entity without a unique ID"


async def test_discovery_without_unique_id_ignores_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the device config of a discovered entity without unique ID is ignored."""
    await mqtt_mock_entry()
    config = {
        "name": "Test",
        "command_topic": "test/set",
        "device": DEVICE_WITH_VIA_DEVICE,
    }
    async_fire_mqtt_message(hass, "homeassistant/switch/bla/config", json.dumps(config))
    await hass.async_block_till_done()
    assert hass.states.get("switch.test") is not None

    # A discovery update ignores the device config too
    async_fire_mqtt_message(
        hass,
        "homeassistant/switch/bla/config",
        json.dumps({**config, "name": "Updated"}),
    )
    await hass.async_block_till_done()
    assert not dr.async_entries_for_config_entry(
        device_registry, hass.config_entries.async_entries(mqtt.DOMAIN)[0].entry_id
    )
    assert ATTACH_DEVICE_WARNING not in caplog.text


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            mqtt.DOMAIN: {
                "switch": {
                    "name": "Test",
                    "command_topic": "test/set",
                    "device": DEVICE_WITH_VIA_DEVICE,
                }
            }
        }
    ],
)
async def test_yaml_without_unique_id_ignores_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the device config of a YAML entity without unique ID is ignored."""
    await mqtt_mock_entry()
    assert hass.states.get("switch.test") is not None
    assert not dr.async_entries_for_config_entry(
        device_registry, hass.config_entries.async_entries(mqtt.DOMAIN)[0].entry_id
    )
    assert ATTACH_DEVICE_WARNING not in caplog.text
