"""The tests for MQTT device triggers."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
    async_get_device_automations,
)
from pytest_homeassistant.components.mqtt.common import help_test_unload_config_entry
from pytest_homeassistant.typing import MqttMockHAClientGenerator, WebSocketGenerator
from pytest_unordered import unordered

from homeassistant.components import automation, mqtt
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.mqtt import _LOGGER, DOMAIN, debug_info
from homeassistant.components.mqtt.models import DATA_MQTT
from homeassistant.config_entries import (
    RELOAD_AFTER_UPDATE_DELAY,
    ConfigEntry,
    ConfigEntryState,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.trigger import async_initialize_triggers
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.mark.parametrize(
    ("discovery_topic", "data"),
    [
        (
            "homeassistant/device_automation/0AFFD2/bla/config",
            '{ "automation_type":"trigger",'
            '  "device":{"identifiers":["0AFFD2"]},'
            '  "payload": "short_press",'
            '  "topic": "foobar/triggers/button1",'
            '  "type": "button_short_press",'
            '  "subtype": "button_1" }',
        ),
        (
            "homeassistant/device/0AFFD2/config",
            '{ "device":{"identifiers":["0AFFD2"]},'
            '  "o": {"name": "foobar"}, "cmps": '
            '{ "bla": {'
            '  "automation_type":"trigger", '
            '  "payload": "short_press",'
            '  "topic": "foobar/triggers/button1",'
            '  "type": "button_short_press",'
            '  "subtype": "button_1",'
            '  "platform":"device_automation"}}}',
        ),
    ],
)
async def test_get_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    discovery_topic: str,
    data: str,
) -> None:
    """Test we get the expected triggers from a discovered mqtt device."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, discovery_topic, data)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    expected_triggers: list[dict[str, Any]] = [
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device_entry.id,
            "type": "button_short_press",
            "subtype": "button_1",
            "metadata": {},
        },
    ]
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert triggers == unordered(expected_triggers)


async def test_get_unknown_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test we don't get unknown triggers."""
    await mqtt_mock_entry()
    # Discover a sensor (without device triggers)
    data1 = (
        '{ "device":{"identifiers":["0AFFD2"]},'
        '  "state_topic": "foobar/sensor",'
        '  "unique_id": "unique" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/config", data1)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla1",
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
            ]
        },
    )

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert triggers == []


async def test_get_non_existing_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test getting non existing triggers."""
    await mqtt_mock_entry()
    # Discover a sensor (without device triggers)
    data1 = (
        '{ "device":{"identifiers":["0AFFD2"]},'
        '  "state_topic": "foobar/sensor",'
        '  "unique_id": "unique" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla/config", data1)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert triggers == []


@pytest.mark.no_fail_on_log_exception
async def test_discover_bad_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test bad discovery message."""
    await mqtt_mock_entry()
    # Test sending bad data
    data0 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payloads": "short_press",'
        '  "topics": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data0)
    await hass.async_block_till_done()
    assert (
        device_registry.async_get_device_by_identifier(
            ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
        )
        is None
    )

    # Test sending correct data
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "short_press",'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data1)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    expected_triggers: list[dict[str, Any]] = [
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device_entry.id,
            "type": "button_short_press",
            "subtype": "button_1",
            "metadata": {},
        },
    ]
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert triggers == unordered(expected_triggers)


async def test_update_remove_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test triggers can be updated and removed."""
    await mqtt_mock_entry()
    config1 = {
        "automation_type": "trigger",
        "device": {"identifiers": ["0AFFD2"], "name": "milk"},
        "payload": "short_press",
        "topic": "foobar/triggers/button1",
        "type": "button_short_press",
        "subtype": "button_1",
    }
    config1["some_future_option_1"] = "future_option_1"
    data1 = json.dumps(config1)

    config2 = {
        "automation_type": "trigger",
        "device": {"identifiers": ["0AFFD2"], "name": "beer"},
        "payload": "short_press",
        "topic": "foobar/triggers/button1",
        "type": "button_short_press",
        "subtype": "button_1",
    }
    config2["topic"] = "foobar/tag_scanned2"
    data2 = json.dumps(config2)

    config3 = {
        "automation_type": "trigger",
        "device": {"identifiers": ["0AFFD2"], "name": "beer"},
        "payload": "short_press",
        "topic": "foobar/triggers/button1",
        "type": "button_short_press",
        "subtype": "button_2",
    }
    config3["topic"] = "foobar/tag_scanned2"
    data3 = json.dumps(config3)

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data1)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry.name == "milk"
    expected_triggers1: list[dict[str, Any]] = [
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device_entry.id,
            "type": "button_short_press",
            "subtype": "button_1",
            "metadata": {},
        },
    ]
    expected_triggers2 = [dict(expected_triggers1[0])]
    expected_triggers2[0]["subtype"] = "button_2"

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert triggers == unordered(expected_triggers1)
    assert device_entry.name == "milk"

    # Update trigger topic
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data2)
    await hass.async_block_till_done()
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert triggers == unordered(expected_triggers1)
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry.name == "beer"

    # Update trigger type / subtype
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data3)
    await hass.async_block_till_done()
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert triggers == unordered(expected_triggers2)

    # Remove trigger
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", "")
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
        )
        is None
    )


async def test_if_fires_on_mqtt_message(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test triggers firing."""
    await mqtt_mock_entry()
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "short_press",'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    data2 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "long_press",'
        '  "topic": "foobar/triggers/button2",'
        '  "type": "button_long_press",'
        '  "subtype": "button_2" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", data2)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla1",
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla2",
                        "type": "button_long_press",
                        "subtype": "button_2",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("long_press")},
                    },
                },
            ]
        },
    )

    # Fake short press.
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "short_press"

    # Fake long press.
    async_fire_mqtt_message(hass, "foobar/triggers/button2", "long_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == "long_press"


async def test_if_discovery_id_is_prefered(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test if discovery is preferred over referencing by type/subtype.

    The use of CONF_DISCOVERY_ID was deprecated in HA Core 2024.2.
    By default, a MQTT device trigger now will be referenced by
    device_id, type and subtype instead.
    If discovery_id is found an an automation it will have a higher
    priority and than type and subtype.
    """
    await mqtt_mock_entry()
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "short_press",'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    # type and subtype of data 2 do not match with the type and subtype
    # in the automation, because discovery_id matches, the trigger will fire
    data2 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "long_press",'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_long_press",'
        '  "subtype": "button_2" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", data2)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla2",
                        "type": "completely_different_type",
                        "subtype": "completely_different_sub_type",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("long_press")},
                    },
                },
            ]
        },
    )

    # Fake short press, matching on type and subtype
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "short_press"

    # Fake long press, matching on discovery_id
    service_calls.clear()
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "long_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "long_press"


async def test_non_unique_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test non unique triggers."""
    await mqtt_mock_entry()
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"], "name": "milk"},'
        '  "payload": "short_press",'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "press",'
        '  "subtype": "button" }'
    )
    data2 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"], "name": "beer"},'
        '  "payload": "long_press",'
        '  "topic": "foobar/triggers/button2",'
        '  "type": "press",'
        '  "subtype": "button" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry.name == "milk"

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", data2)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    # The device entry was updated, but the trigger was not unique
    # and therefore it was not set up.
    assert device_entry.name == "beer"
    assert (
        "Config for device trigger bla2 conflicts with existing"
        " device trigger, cannot set up trigger" in caplog.text
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "press",
                        "subtype": "button",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("press1")},
                    },
                },
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "press",
                        "subtype": "button",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("press2")},
                    },
                },
            ]
        },
    )

    # Try to trigger first config.
    # and triggers both attached instances.
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    all_calls = {service_calls[0].data["some"], service_calls[1].data["some"]}
    assert all_calls == {"press1", "press2"}

    # Trigger second config references to same trigger
    # and triggers both attached instances.
    async_fire_mqtt_message(hass, "foobar/triggers/button2", "long_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    all_calls = {service_calls[0].data["some"], service_calls[1].data["some"]}
    assert all_calls == {"press1", "press2"}

    # Removing the first trigger will clean up
    service_calls.clear()
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", "")
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    assert (
        "Device trigger ('device_automation', 'bla1') has been removed" in caplog.text
    )
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    assert len(service_calls) == 0


async def test_if_fires_on_mqtt_message_template(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test triggers firing with a message template and a shared topic."""
    await mqtt_mock_entry()
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        "  \"payload\": \"{{ 'foo_press'|regex_replace('foo', 'short') }}\","
        '  "topic": "foobar/triggers/button{{ sqrt(16)|round }}",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1",'
        '  "value_template": "{{ value_json.button }}"}'
    )
    data2 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        "  \"payload\": \"{{ 'foo_press'|regex_replace('foo', 'long') }}\","
        '  "topic": "foobar/triggers/button{{ 1 + 3 }}",'
        '  "type": "button_long_press",'
        '  "subtype": "button_2",'
        '  "value_template": "{{ value_json.button }}"}'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", data2)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla1",
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla2",
                        "type": "button_long_press",
                        "subtype": "button_2",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("long_press")},
                    },
                },
            ]
        },
    )

    # Fake short press.
    async_fire_mqtt_message(hass, "foobar/triggers/button4", '{"button":"short_press"}')
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "short_press"

    # Fake long press.
    async_fire_mqtt_message(hass, "foobar/triggers/button4", '{"button":"long_press"}')
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == "long_press"


async def test_if_fires_on_mqtt_message_late_discover(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test triggers firing of MQTT device triggers discovered after setup."""
    await mqtt_mock_entry()
    data0 = (
        '{ "device":{"identifiers":["0AFFD2"]},'
        '  "state_topic": "foobar/sensor",'
        '  "unique_id": "unique" }'
    )
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "short_press",'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    data2 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "long_press",'
        '  "topic": "foobar/triggers/button2",'
        '  "type": "button_long_press",'
        '  "subtype": "button_2" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla0/config", data0)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla1",
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla2",
                        "type": "button_long_press",
                        "subtype": "button_2",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("long_press")},
                    },
                },
            ]
        },
    )

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", data2)
    await hass.async_block_till_done()

    # Fake short press.
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "short_press"

    # Fake long press.
    async_fire_mqtt_message(hass, "foobar/triggers/button2", "long_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == "long_press"


async def test_if_fires_on_mqtt_message_after_update(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test triggers firing after update."""
    await mqtt_mock_entry()
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    data2 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_2" }'
    )
    data3 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "topic": "foobar/triggers/buttonOne",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", data2)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla1",
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
            ]
        },
    )
    await hass.async_block_till_done()

    # Fake short press.
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Update the trigger with existing type/subtype change
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", data1)
    await hass.async_block_till_done()
    assert "Cannot update device trigger ('device_automation', 'bla2')" in caplog.text

    # Update the trigger with different topic
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data3)
    await hass.async_block_till_done()

    service_calls.clear()
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    service_calls.clear()
    async_fire_mqtt_message(hass, "foobar/triggers/buttonOne", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Update the trigger with same topic
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data3)
    await hass.async_block_till_done()

    service_calls.clear()
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 0

    service_calls.clear()
    async_fire_mqtt_message(hass, "foobar/triggers/buttonOne", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 1


async def test_duplicate_trigger_update_does_not_register_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a rejected duplicate trigger update does not register its new device."""
    await mqtt_mock_entry()
    config: dict[str, Any] = {
        "automation_type": "trigger",
        "device": {"identifiers": ["0AFFD2"]},
        "topic": "foobar/triggers/button1",
        "type": "button_short_press",
        "subtype": "button_1",
    }
    async_fire_mqtt_message(
        hass, "homeassistant/device_automation/bla1/config", json.dumps(config)
    )
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_automation/bla2/config",
        json.dumps({**config, "subtype": "button_2"}),
    )
    await hass.async_block_till_done()

    # Update the trigger to the type and subtype of the other trigger
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_automation/bla2/config",
        json.dumps({**config, "device": {"identifiers": ["NEW"]}}),
    )
    await hass.async_block_till_done()
    assert "Cannot update device trigger ('device_automation', 'bla2')" in caplog.text
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "NEW"), hass.config_entries.async_entries(DOMAIN)[0].entry_id
        )
        is None
    )


@pytest.mark.parametrize(
    ("invalid_config", "schema_error"),
    [
        pytest.param(
            {"qos": 3},
            "Error 'value must be one of [0, 1, 2] at 'qos'' when processing",
            id="qos",
        ),
        pytest.param(
            {"topic": "$share/group/button1"},
            "Error 'Shared subscriptions ($share/) are not supported. at 'topic''",
            id="shared_subscription",
        ),
        pytest.param(
            {"topic": " $share/group/button1"},
            "Error 'Shared subscriptions ($share/) are not supported. at 'topic''",
            id="shared_subscription_leading_space",
        ),
    ],
)
async def test_invalid_trigger_update_keeps_current_payload(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    invalid_config: dict[str, Any],
    schema_error: str,
) -> None:
    """Test an invalid trigger update does not replace the current payload.

    The debug info keeps the current payload, and the invalid update is rejected
    again when it is received again, instead of being ignored as unchanged.
    """
    await mqtt_mock_entry()
    config: dict[str, Any] = {
        "automation_type": "trigger",
        "device": {"identifiers": ["0AFFD2"]},
        "topic": "foobar/triggers/button1",
        "type": "button_short_press",
        "subtype": "button_1",
    }
    async_fire_mqtt_message(
        hass, "homeassistant/device_automation/bla1/config", json.dumps(config)
    )
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    update = json.dumps({**config, **invalid_config})

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", update)
    await hass.async_block_till_done()
    assert schema_error in caplog.text
    trigger_info = debug_info.info_for_device(hass, device_entry.id)["triggers"][0]
    assert trigger_info["discovery_data"]["payload"] == config

    caplog.clear()
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", update)
    await hass.async_block_till_done()
    assert schema_error in caplog.text


@pytest.mark.parametrize(
    "invalid_topic",
    [
        pytest.param("{{ 'foo+bar' }}", id="invalid_wildcard"),
        pytest.param("{{ '$share/group/button1' }}", id="shared_subscription"),
    ],
)
async def test_invalid_topic_template_update_keeps_trigger(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    invalid_topic: str,
) -> None:
    """Test a topic template that renders to an invalid topic keeps the trigger."""
    await mqtt_mock_entry()
    config: dict[str, Any] = {
        "automation_type": "trigger",
        "device": {"identifiers": ["0AFFD2"]},
        "topic": "foobar/triggers/button1",
        "type": "button_short_press",
        "subtype": "button_1",
    }
    discovery_topic = "homeassistant/device_automation/bla1/config"
    async_fire_mqtt_message(hass, discovery_topic, json.dumps(config))
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {
                    "platform": "device",
                    "domain": DOMAIN,
                    "device_id": device_entry.id,
                    "type": "button_short_press",
                    "subtype": "button_1",
                },
                "action": {"service": "test.automation"},
            }
        },
    )
    await hass.async_block_till_done()

    async_fire_mqtt_message(
        hass, discovery_topic, json.dumps({**config, "topic": invalid_topic})
    )
    await hass.async_block_till_done()
    assert "when processing MQTT discovery message topic" in caplog.text
    trigger_info = debug_info.info_for_device(hass, device_entry.id)["triggers"][0]
    assert trigger_info["discovery_data"]["payload"] == config
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # A later valid update replaces the kept subscription
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        json.dumps({**config, "topic": "foobar/triggers/button2"}),
    )
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    async_fire_mqtt_message(hass, "foobar/triggers/button2", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 2


async def test_late_discovery_after_invalid_topic_template(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test rejected late discoveries do not affect a later valid discovery."""
    await mqtt_mock_entry()
    device_entry = device_registry.async_get_or_create(
        config_entry_id=hass.config_entries.async_entries("mqtt")[0].entry_id,
        identifiers={("mqtt", "0AFFD2")},
    )
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {
                    "platform": "device",
                    "domain": DOMAIN,
                    "device_id": device_entry.id,
                    "type": "button_short_press",
                    "subtype": "button_1",
                },
                "action": {"service": "test.automation"},
            }
        },
    )
    await hass.async_block_till_done()
    config: dict[str, Any] = {
        "automation_type": "trigger",
        "device": {"identifiers": ["0AFFD2"]},
        "topic": "{{ '$share/group/button1' }}",
        "type": "button_short_press",
        "subtype": "button_1",
    }
    discovery_topic = "homeassistant/device_automation/bla1/config"
    # Two are needed, a single leaked listener does not cause a conflict
    for payload in ("rejected_1", "rejected_2"):
        async_fire_mqtt_message(
            hass, discovery_topic, json.dumps({**config, "payload": payload})
        )
        await hass.async_block_till_done()
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        json.dumps({**config, "topic": "foobar/triggers/button1"}),
    )
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "foobar/triggers/button1", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Listeners left behind by the rejected discoveries would also handle this update
    async_fire_mqtt_message(
        hass,
        discovery_topic,
        json.dumps(
            {
                **config,
                "topic": "foobar/triggers/button2",
                "type": "button_long_press",
            }
        ),
    )
    await hass.async_block_till_done()
    assert "Cannot update device trigger" not in caplog.text
    async_fire_mqtt_message(hass, "foobar/triggers/button2", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 2


async def test_topic_template_invalid_for_one_automation(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an automation that could not attach does not block updates for another."""
    await mqtt_mock_entry()
    config: dict[str, Any] = {
        "automation_type": "trigger",
        "device": {"identifiers": ["0AFFD2"]},
        "topic": "{{ prefix }}/button1",
        "type": "button_short_press",
        "subtype": "button_1",
    }
    discovery_topic = "homeassistant/device_automation/bla1/config"
    async_fire_mqtt_message(hass, discovery_topic, json.dumps(config))
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger_variables": {"prefix": prefix},
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {"service": "test.automation"},
                }
                for prefix in ("$share/group", "foobar")
            ]
        },
    )
    await hass.async_block_till_done()
    assert "Shared subscriptions ($share/) are not supported" in caplog.text
    async_fire_mqtt_message(hass, "foobar/button1", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # The automation that could not attach does not block an update
    async_fire_mqtt_message(
        hass, discovery_topic, json.dumps({**config, "topic": "{{ prefix }}/button2"})
    )
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "foobar/button2", "")
    await hass.async_block_till_done()
    assert len(service_calls) == 2


async def test_no_resubscribe_same_topic(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test subscription to topics without change."""
    mqtt_mock = await mqtt_mock_entry()
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla1",
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
            ]
        },
    )

    call_count = mqtt_mock.async_subscribe.call_count
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    assert mqtt_mock.async_subscribe.call_count == call_count


async def test_not_fires_on_mqtt_message_after_remove_by_mqtt(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test triggers not firing after removal."""
    await mqtt_mock_entry()
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla1",
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
            ]
        },
    )
    await hass.async_block_till_done()

    # Fake short press.
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Remove the trigger
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", "")
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Rediscover the trigger
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 2


async def test_not_fires_on_mqtt_message_after_remove_from_registry(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test triggers not firing after removal."""
    assert await async_setup_component(hass, "config", {})
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await mqtt_mock_entry()

    ws_client = await hass_ws_client(hass)

    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla1",
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
            ]
        },
    )

    # Fake short press.
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Remove MQTT from the device
    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1


async def test_remove_from_registry_after_late_discovery(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test removal of a trigger an automation used before it was discovered."""
    assert await async_setup_component(hass, "config", {})
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await mqtt_mock_entry()

    ws_client = await hass_ws_client(hass)

    # A sensor adds the device, so an automation can use its trigger
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/bla0/config",
        '{ "device":{"identifiers":["0AFFD2"]},'
        '  "state_topic": "foobar/sensor",'
        '  "unique_id": "unique" }',
    )
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
            ]
        },
    )

    async_fire_mqtt_message(
        hass,
        "homeassistant/device_automation/bla1/config",
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }',
    )
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Remove MQTT from the device
    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1


async def test_attach_remove(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test attach and removal of trigger."""
    await mqtt_mock_entry()
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "short_press",'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    callback_calls: list[dict[str, Any]] = []

    def trigger_callback(trigger):
        callback_calls.append(trigger["trigger"]["payload"])

    remove = await async_initialize_triggers(
        hass,
        [
            {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": device_entry.id,
                "discovery_id": "bla1",
                "type": "button_short_press",
                "subtype": "button_1",
            },
        ],
        trigger_callback,
        DOMAIN,
        "mock-name",
        _LOGGER.log,
    )

    # Fake short press.
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(callback_calls) == 1
    assert callback_calls[0] == "short_press"

    # Remove the trigger
    remove()
    await hass.async_block_till_done()

    # Verify the triggers are no longer active
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(callback_calls) == 1


async def test_attach_remove_late(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test attach and removal of trigger ."""
    await mqtt_mock_entry()
    data0 = (
        '{ "device":{"identifiers":["0AFFD2"]},'
        '  "state_topic": "foobar/sensor",'
        '  "unique_id": "unique" }'
    )
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "short_press",'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla0/config", data0)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    callback_calls: list[dict[str, Any]] = []

    def trigger_callback(trigger):
        callback_calls.append(trigger["trigger"]["payload"])

    remove = await async_initialize_triggers(
        hass,
        [
            {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": device_entry.id,
                "discovery_id": "bla1",
                "type": "button_short_press",
                "subtype": "button_1",
            },
        ],
        trigger_callback,
        DOMAIN,
        "mock-name",
        _LOGGER.log,
    )

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()

    # Fake short press.
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(callback_calls) == 1
    assert callback_calls[0] == "short_press"

    # Remove the trigger
    remove()
    await hass.async_block_till_done()

    # Verify the triggers are no longer active
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(callback_calls) == 1


async def test_attach_remove_late2(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test attach and removal of trigger ."""
    await mqtt_mock_entry()
    data0 = (
        '{ "device":{"identifiers":["0AFFD2"]},'
        '  "state_topic": "foobar/sensor",'
        '  "unique_id": "unique" }'
    )
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "short_press",'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/sensor/bla0/config", data0)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    callback_calls: list[dict[str, Any]] = []

    def trigger_callback(trigger):
        callback_calls.append(trigger["trigger"]["payload"])

    remove = await async_initialize_triggers(
        hass,
        [
            {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": device_entry.id,
                "discovery_id": "bla1",
                "type": "button_short_press",
                "subtype": "button_1",
            },
        ],
        trigger_callback,
        DOMAIN,
        "mock-name",
        _LOGGER.log,
    )

    # Remove the trigger
    remove()
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()

    # Verify the triggers are no longer active
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(callback_calls) == 0

    # Try to remove the trigger twice
    with pytest.raises(HomeAssistantError):
        remove()


async def test_entity_device_info_with_connection(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test MQTT device registry integration."""
    await mqtt_mock_entry()

    data = json.dumps(
        {
            "automation_type": "trigger",
            "topic": "test-topic",
            "type": "foo",
            "subtype": "bar",
            "device": {
                "connections": [[dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12"]],
                "manufacturer": "Whatever",
                "name": "Beer",
                "model": "Glass",
                "hw_version": "rev1",
                "serial_number": "1234deadbeef",
                "sw_version": "0.1-beta",
            },
        }
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )
    assert device is not None
    assert device.connections == {(dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12")}
    assert device.manufacturer == "Whatever"
    assert device.name == "Beer"
    assert device.model == "Glass"
    assert device.hw_version == "rev1"
    assert device.serial_number == "1234deadbeef"
    assert device.sw_version == "0.1-beta"


async def test_entity_device_info_with_identifier(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test MQTT device registry integration."""
    await mqtt_mock_entry()

    data = json.dumps(
        {
            "automation_type": "trigger",
            "topic": "test-topic",
            "type": "foo",
            "subtype": "bar",
            "device": {
                "identifiers": ["helloworld"],
                "manufacturer": "Whatever",
                "name": "Beer",
                "model": "Glass",
                "hw_version": "rev1",
                "serial_number": "1234deadbeef",
                "sw_version": "0.1-beta",
            },
        }
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None
    assert device.identifiers == {("mqtt", "helloworld")}
    assert device.manufacturer == "Whatever"
    assert device.name == "Beer"
    assert device.model == "Glass"
    assert device.hw_version == "rev1"
    assert device.serial_number == "1234deadbeef"
    assert device.sw_version == "0.1-beta"


async def test_entity_device_info_with_via_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test device_trigger device registry integration links via_device_id."""
    await mqtt_mock_entry()
    mqtt_config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    hub = device_registry.async_get_or_create(
        config_entry_id=mqtt_config_entry.entry_id,
        identifiers={("mqtt", "hub-id")},
        manufacturer="manufacturer",
        model="hub",
    )

    data = json.dumps(
        {
            "automation_type": "trigger",
            "topic": "test-topic",
            "type": "foo",
            "subtype": "bar",
            "device": {"identifiers": ["helloworld"], "via_device": "hub-id"},
        }
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), mqtt_config_entry.entry_id
    )
    assert device is not None
    assert device.via_device_id == hub.id


async def test_entity_device_info_update(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test device registry update."""
    await mqtt_mock_entry()

    config: dict[str, Any] = {
        "automation_type": "trigger",
        "topic": "test-topic",
        "type": "foo",
        "subtype": "bar",
        "device": {
            "identifiers": ["helloworld"],
            "connections": [[dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12"]],
            "manufacturer": "Whatever",
            "name": "Beer",
            "model": "Glass",
            "serial_number": "1234deadbeef",
            "sw_version": "0.1-beta",
        },
    }

    data = json.dumps(config)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None
    assert device.name == "Beer"

    config["device"]["name"] = "Milk"
    data = json.dumps(config)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None
    assert device.name == "Milk"


async def test_cleanup_trigger(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test trigger discovery topic is cleaned when device is removed from registry."""
    mqtt_mock = await mqtt_mock_entry()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)

    config = {
        "automation_type": "trigger",
        "topic": "test-topic",
        "type": "foo",
        "subtype": "bar",
        "device": {"identifiers": ["helloworld"]},
    }

    data = json.dumps(config)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data)
    await hass.async_block_till_done()

    # Verify device registry entry is created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert triggers[0]["type"] == "foo"

    # Remove MQTT from the device
    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Verify device registry entry is cleared
    assert (
        device_registry.async_get_device_by_identifier(
            ("mqtt", "helloworld"),
            hass.config_entries.async_entries("mqtt")[0].entry_id,
        )
        is None
    )

    # Verify retained discovery topic has been cleared
    mqtt_mock.async_publish.assert_called_once_with(
        "homeassistant/device_automation/bla/config",
        None,
        0,
        True,
        message_expiry_interval=None,
    )


async def test_cleanup_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test removal from device registry when trigger is removed."""
    await mqtt_mock_entry()
    config = {
        "automation_type": "trigger",
        "topic": "test-topic",
        "type": "foo",
        "subtype": "bar",
        "device": {"identifiers": ["helloworld"]},
    }

    data = json.dumps(config)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", data)
    await hass.async_block_till_done()

    # Verify device registry entry is created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert triggers[0]["type"] == "foo"

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla/config", "")
    await hass.async_block_till_done()

    # Verify device registry entry is cleared
    assert (
        device_registry.async_get_device_by_identifier(
            ("mqtt", "helloworld"),
            hass.config_entries.async_entries("mqtt")[0].entry_id,
        )
        is None
    )


async def test_cleanup_device_several_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test removal from device registry when the last trigger is removed."""
    await mqtt_mock_entry()
    config1 = {
        "automation_type": "trigger",
        "topic": "test-topic",
        "type": "foo",
        "subtype": "bar",
        "device": {"identifiers": ["helloworld"]},
    }

    config2 = {
        "automation_type": "trigger",
        "topic": "test-topic",
        "type": "foo2",
        "subtype": "bar",
        "device": {"identifiers": ["helloworld"]},
    }

    data1 = json.dumps(config1)
    data2 = json.dumps(config2)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", data2)
    await hass.async_block_till_done()

    # Verify device registry entry is created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert len(triggers) == 2
    assert triggers[0]["type"] == "foo"
    assert triggers[1]["type"] == "foo2"

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", "")
    await hass.async_block_till_done()

    # Verify device registry entry is not cleared
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert len(triggers) == 1
    assert triggers[0]["type"] == "foo2"

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", "")
    await hass.async_block_till_done()

    # Verify device registry entry is cleared
    assert (
        device_registry.async_get_device_by_identifier(
            ("mqtt", "helloworld"),
            hass.config_entries.async_entries("mqtt")[0].entry_id,
        )
        is None
    )


async def test_cleanup_device_with_entity1(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test removal from device registry for device with entity.

    Trigger removed first, then entity.
    """
    await mqtt_mock_entry()
    config1 = {
        "automation_type": "trigger",
        "topic": "test-topic",
        "type": "foo",
        "subtype": "bar",
        "device": {"identifiers": ["helloworld"]},
    }

    config2 = {
        "name": "test_binary_sensor",
        "state_topic": "test-topic",
        "device": {"identifiers": ["helloworld"]},
        "unique_id": "veryunique",
    }

    data1 = json.dumps(config1)
    data2 = json.dumps(config2)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla2/config", data2)
    await hass.async_block_till_done()

    # Verify device registry entry is created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert len(triggers) == 3  # 2 binary_sensor triggers + device trigger

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", "")
    await hass.async_block_till_done()

    # Verify device registry entry is not cleared
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert len(triggers) == 2  # 2 binary_sensor triggers

    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla2/config", "")
    await hass.async_block_till_done()

    # Verify device registry entry is cleared
    assert (
        device_registry.async_get_device_by_identifier(
            ("mqtt", "helloworld"),
            hass.config_entries.async_entries("mqtt")[0].entry_id,
        )
        is None
    )


async def test_cleanup_device_with_entity2(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test removal from device registry for device with entity.

    Entity removed first, then trigger.
    """
    await mqtt_mock_entry()
    config1 = {
        "automation_type": "trigger",
        "topic": "test-topic",
        "type": "foo",
        "subtype": "bar",
        "device": {"identifiers": ["helloworld"]},
    }

    config2 = {
        "name": "test_binary_sensor",
        "state_topic": "test-topic",
        "device": {"identifiers": ["helloworld"]},
        "unique_id": "veryunique",
    }

    data1 = json.dumps(config1)
    data2 = json.dumps(config2)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla2/config", data2)
    await hass.async_block_till_done()

    # Verify device registry entry is created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert len(triggers) == 3  # 2 binary_sensor triggers + device trigger

    async_fire_mqtt_message(hass, "homeassistant/binary_sensor/bla2/config", "")
    await hass.async_block_till_done()

    # Verify device registry entry is not cleared
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device_entry is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert len(triggers) == 1  # device trigger

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", "")
    await hass.async_block_till_done()

    # Verify device registry entry is cleared
    assert (
        device_registry.async_get_device_by_identifier(
            ("mqtt", "helloworld"),
            hass.config_entries.async_entries("mqtt")[0].entry_id,
        )
        is None
    )


async def test_trigger_debug_info(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test debug_info.

    This is a test helper for MQTT debug_info.
    """
    await mqtt_mock_entry()

    config1 = {
        "platform": "mqtt",
        "automation_type": "trigger",
        "topic": "test-topic1",
        "type": "foo",
        "subtype": "bar1",
        "device": {
            "connections": [[dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12"]],
            "manufacturer": "Whatever",
            "name": "Beer",
            "model": "Glass",
            "sw_version": "0.1-beta",
        },
    }
    config2 = {
        "platform": "mqtt",
        "automation_type": "trigger",
        "topic": "test-topic2",
        "type": "foo",
        "subtype": "bar2",
        "device": {
            "connections": [[dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12"]],
        },
    }
    data = json.dumps(config1)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data)
    data = json.dumps(config2)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla2/config", data)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )
    assert device is not None

    debug_info_data = debug_info.info_for_device(hass, device.id)
    assert len(debug_info_data["entities"]) == 0
    assert len(debug_info_data["triggers"]) == 2
    topic_map = {
        "homeassistant/device_automation/bla1/config": config1,
        "homeassistant/device_automation/bla2/config": config2,
    }
    assert (
        topic_map[debug_info_data["triggers"][0]["discovery_data"]["topic"]]
        != topic_map[debug_info_data["triggers"][1]["discovery_data"]["topic"]]
    )
    assert (
        debug_info_data["triggers"][0]["discovery_data"]["payload"]
        == topic_map[debug_info_data["triggers"][0]["discovery_data"]["topic"]]
    )
    assert (
        debug_info_data["triggers"][1]["discovery_data"]["payload"]
        == topic_map[debug_info_data["triggers"][1]["discovery_data"]["topic"]]
    )

    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", "")
    await hass.async_block_till_done()
    debug_info_data = debug_info.info_for_device(hass, device.id)
    assert len(debug_info_data["entities"]) == 0
    assert len(debug_info_data["triggers"]) == 1
    assert (
        debug_info_data["triggers"][0]["discovery_data"]["topic"]
        == "homeassistant/device_automation/bla2/config"
    )
    assert debug_info_data["triggers"][0]["discovery_data"]["payload"] == config2


@patch("homeassistant.components.mqtt.client.DISCOVERY_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.INITIAL_SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.UNSUBSCRIBE_COOLDOWN", 0.0)
async def test_unload_entry(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test unloading the MQTT entry."""

    await mqtt_mock_entry()
    data1 = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "topic": "foobar/triggers/button1",'
        '  "type": "button_short_press",'
        '  "subtype": "button_1" }'
    )
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "discovery_id": "bla1",
                        "type": "button_short_press",
                        "subtype": "button_1",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": ("short_press")},
                    },
                },
            ]
        },
    )
    await hass.async_block_till_done()

    # Fake short press 1
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    await help_test_unload_config_entry(hass)

    # Rediscover message and fake short press 2 (non impact)
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Start entry again
    mqtt_entry = hass.config_entries.async_entries("mqtt")[0]
    await hass.config_entries.async_setup(mqtt_entry.entry_id)

    # Rediscover and fake short press 3
    async_fire_mqtt_message(hass, "homeassistant/device_automation/bla1/config", data1)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "foobar/triggers/button1", "short_press")
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    await hass.async_block_till_done(wait_background_tasks=True)


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the MQTT config entry."""
    assert await hass.config_entries.async_reload(entry.entry_id)


async def _async_enable_disabled_entity(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Enable a disabled entity, which makes the entity registry reload the entry."""
    entity_registry = er.async_get(hass)
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, "0AFFD2_battery"
    )
    assert entity_id is not None
    entity_registry.async_update_entity(entity_id, disabled_by=None)
    await hass.async_block_till_done()
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1)
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "reload_entry",
    [
        pytest.param(_async_reload_entry, id="reload"),
        pytest.param(_async_enable_disabled_entity, id="enable_entity"),
    ],
)
@pytest.mark.usefixtures("mqtt_client_mock")
@patch("homeassistant.components.mqtt.client.DISCOVERY_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.INITIAL_SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.SUBSCRIBE_COOLDOWN", 0.0)
@patch("homeassistant.components.mqtt.client.UNSUBSCRIBE_COOLDOWN", 0.0)
async def test_fires_once_after_entry_reload(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    reload_entry: Callable[[HomeAssistant, ConfigEntry], Awaitable[None]],
) -> None:
    """Test a device trigger fires once per message after the MQTT entry reloads."""
    # Uses a real MQTT client, so subscriptions are restored on reload
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={mqtt.CONF_BROKER: "mock-broker"},
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    trigger_discovery_topic = "homeassistant/device_automation/0AFFD2/scene_1/config"
    trigger_config = (
        '{ "automation_type":"trigger",'
        '  "device":{"identifiers":["0AFFD2"]},'
        '  "payload": "scene_1",'
        '  "topic": "zigbee2mqtt/0AFFD2/action",'
        '  "type": "action",'
        '  "subtype": "scene_1" }'
    )
    async_fire_mqtt_message(hass, trigger_discovery_topic, trigger_config, retain=True)
    async_fire_mqtt_message(
        hass,
        "homeassistant/sensor/0AFFD2/battery/config",
        '{ "name": "Battery",'
        '  "unique_id": "0AFFD2_battery",'
        '  "state_topic": "zigbee2mqtt/0AFFD2",'
        '  "enabled_by_default": false,'
        '  "device":{"identifiers":["0AFFD2"]} }',
        retain=True,
    )
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), entry.entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "action",
                        "subtype": "scene_1",
                    },
                    "action": {"service": "test.automation"},
                },
            ]
        },
    )
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "zigbee2mqtt/0AFFD2/action", "scene_1")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    client_before_reload = hass.data[DATA_MQTT].client
    await reload_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.data[DATA_MQTT].client is not client_before_reload

    # The broker replays the retained discovery payload after the reload
    async_fire_mqtt_message(hass, trigger_discovery_topic, trigger_config, retain=True)
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "zigbee2mqtt/0AFFD2/action", "scene_1")
    await hass.async_block_till_done()
    assert len(service_calls) == 2
