"""The tests for the State vacuum Mqtt platform."""

from copy import deepcopy
import json
from typing import Any
from unittest.mock import call, patch

import pytest
from pytest_homeassistant.common import async_fire_mqtt_message
from pytest_homeassistant.components.mqtt.common import (
    help_custom_config,
    help_test_availability_when_connection_lost,
    help_test_availability_without_topic,
    help_test_custom_availability_payload,
    help_test_default_availability_payload,
    help_test_discovery_broken,
    help_test_discovery_removal,
    help_test_discovery_update,
    help_test_discovery_update_attr,
    help_test_discovery_update_unchanged,
    help_test_encoding_subscribable_topics,
    help_test_entity_debug_info_message,
    help_test_entity_device_info_remove,
    help_test_entity_device_info_update,
    help_test_entity_device_info_with_connection,
    help_test_entity_device_info_with_identifier,
    help_test_entity_id_update_discovery_update,
    help_test_entity_id_update_subscriptions,
    help_test_publishing_with_custom_encoding,
    help_test_reloadable,
    help_test_setting_attribute_via_mqtt_json_message,
    help_test_setting_attribute_with_template,
    help_test_setting_blocked_attribute_via_mqtt_json_message,
    help_test_skipped_async_ha_write_state,
    help_test_unique_id,
    help_test_update_with_json_attrs_bad_json,
    help_test_update_with_json_attrs_not_dict,
)
from pytest_homeassistant.typing import (
    MqttMockHAClientGenerator,
    MqttMockPahoClient,
    WebSocketGenerator,
)

from homeassistant.components import vacuum
from homeassistant.components.mqtt import vacuum as mqttvacuum
from homeassistant.components.mqtt.const import (
    CONF_COMMAND_TOPIC,
    CONF_STATE_TOPIC,
    DOMAIN,
)
from homeassistant.components.mqtt.vacuum import (
    ALL_SERVICES,
    MQTT_VACUUM_ATTRIBUTES_BLOCKED,
    SERVICE_TO_STRING,
    services_to_strings,
)
from homeassistant.components.vacuum import (
    VacuumActivity,
    VacuumEntityCapabilityAttribute,
    VacuumEntityStateAttribute,
    VacuumService,
)
from homeassistant.const import (
    CONF_NAME,
    ENTITY_MATCH_ALL,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from tests.components.vacuum import common

COMMAND_TOPIC = "vacuum/command"
SEND_COMMAND_TOPIC = "vacuum/send_command"
STATE_TOPIC = "vacuum/state"

DEFAULT_CONFIG = {
    DOMAIN: {
        vacuum.DOMAIN: {
            CONF_NAME: "mqtttest",
            CONF_COMMAND_TOPIC: COMMAND_TOPIC,
            mqttvacuum.CONF_SEND_COMMAND_TOPIC: SEND_COMMAND_TOPIC,
            CONF_STATE_TOPIC: STATE_TOPIC,
            mqttvacuum.CONF_SET_FAN_SPEED_TOPIC: "vacuum/set_fan_speed",
            mqttvacuum.CONF_FAN_SPEED_LIST: ["min", "medium", "high", "max"],
        }
    }
}

CONFIG_CLEAN_SEGMENTS = {
    DOMAIN: {
        vacuum.DOMAIN: {
            CONF_NAME: "test",
            CONF_STATE_TOPIC: STATE_TOPIC,
            "unique_id": "veryunique",
            mqttvacuum.CONF_CLEAN_SEGMENTS_COMMAND_TOPIC: "vacuum/clean_segment",
        }
    }
}

DEFAULT_CONFIG_2 = {DOMAIN: {vacuum.DOMAIN: {"name": "test"}}}

CONFIG_ALL_SERVICES = help_custom_config(
    vacuum.DOMAIN,
    DEFAULT_CONFIG,
    (
        {
            mqttvacuum.CONF_SUPPORTED_FEATURES: services_to_strings(
                mqttvacuum.ALL_SERVICES, SERVICE_TO_STRING
            )
        },
    ),
)


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_default_supported_features(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test that the correct supported features."""
    await mqtt_mock_entry()
    entity = hass.states.get("vacuum.mqtttest")
    entity_features = entity.attributes.get(mqttvacuum.CONF_SUPPORTED_FEATURES, 0)
    assert sorted(services_to_strings(entity_features, SERVICE_TO_STRING)) == sorted(
        ["start", "stop", "return_home", "clean_spot"]
    )


@pytest.mark.parametrize("hass_config", [CONFIG_ALL_SERVICES])
async def test_all_commands(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test simple commands send to the vacuum."""
    mqtt_mock = await mqtt_mock_entry()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.START,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_called_once_with(
        COMMAND_TOPIC, "start", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.STOP,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_called_once_with(
        COMMAND_TOPIC, "stop", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.PAUSE,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_called_once_with(
        COMMAND_TOPIC, "pause", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.LOCATE,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_called_once_with(
        COMMAND_TOPIC, "locate", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.CLEAN_SPOT,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_called_once_with(
        COMMAND_TOPIC, "clean_spot", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.RETURN_TO_BASE,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_called_once_with(
        COMMAND_TOPIC, "return_to_base", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    await common.async_set_fan_speed(hass, "medium", "vacuum.mqtttest")
    mqtt_mock.async_publish.assert_called_once_with(
        "vacuum/set_fan_speed", "medium", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    await common.async_send_command(hass, "44 FE 93", entity_id="vacuum.mqtttest")
    mqtt_mock.async_publish.assert_called_once_with(
        "vacuum/send_command", "44 FE 93", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    await common.async_send_command(
        hass, "44 FE 93", {"key": "value"}, entity_id="vacuum.mqtttest"
    )
    assert json.loads(mqtt_mock.async_publish.mock_calls[-1][1][1]) == {
        "command": "44 FE 93",
        "key": "value",
    }


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            vacuum.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    mqttvacuum.CONF_SUPPORTED_FEATURES: services_to_strings(
                        mqttvacuum.STRING_TO_SERVICE["status"], SERVICE_TO_STRING
                    )
                },
            ),
        )
    ],
)
async def test_commands_without_supported_features(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test commands which are not supported by the vacuum."""
    mqtt_mock = await mqtt_mock_entry()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.START,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.PAUSE,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.STOP,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.RETURN_TO_BASE,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.LOCATE,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        vacuum.DOMAIN,
        VacuumService.CLEAN_SPOT,
        {"entity_id": ENTITY_MATCH_ALL},
        blocking=True,
    )
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()

    with pytest.raises(HomeAssistantError):
        await common.async_set_fan_speed(hass, "medium", "vacuum.mqtttest")
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()

    with pytest.raises(HomeAssistantError):
        await common.async_send_command(
            hass, "44 FE 93", {"key": "value"}, entity_id="vacuum.mqtttest"
        )
    mqtt_mock.async_publish.assert_not_called()


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            "mqtt": {
                "vacuum": {
                    "name": "test",
                    mqttvacuum.CONF_SUPPORTED_FEATURES: services_to_strings(
                        ALL_SERVICES, SERVICE_TO_STRING
                    ),
                }
            }
        }
    ],
)
async def test_command_without_command_topic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test commands which are not supported by the vacuum."""
    mqtt_mock = await mqtt_mock_entry()

    await common.async_start(hass, "vacuum.test")
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()

    await common.async_set_fan_speed(hass, "low", "vacuum.test")
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()

    await common.async_send_command(hass, "some command", entity_id="vacuum.test")
    mqtt_mock.async_publish.assert_not_called()
    mqtt_mock.async_publish.reset_mock()


@pytest.mark.parametrize("hass_config", [CONFIG_CLEAN_SEGMENTS])
async def test_clean_segments_initial_setup_without_repair_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test setup does not fire repair after segments are received."""
    await mqtt_mock_entry()
    # Receive a valid state
    state = hass.states.get("vacuum.test")
    assert state.state == STATE_UNKNOWN

    message = """{
        "battery_level": 54,
        "state": "cleaning",
        "segments":{
            "1":"Livingroom",
            "2":"Kitchen",
            "3":"Diningroom"
        }
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    await hass.async_block_till_done()
    state = hass.states.get("vacuum.test")
    assert state.state == VacuumActivity.CLEANING
    assert (
        state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES)
        & vacuum.VacuumEntityFeature.CLEAN_AREA
    )
    assert len(issue_registry.issues) == 0


@pytest.mark.parametrize("hass_config", [CONFIG_CLEAN_SEGMENTS])
async def test_clean_segments_command(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test cleaning segments and repair flow."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    entity_registry.async_get_or_create(
        vacuum.DOMAIN,
        DOMAIN,
        "veryunique",
        config_entry=config_entry,
        suggested_object_id="test",
    )
    entity_registry.async_update_entity_options(
        "vacuum.test",
        vacuum.DOMAIN,
        {
            "area_mapping": {"Nabu Casa": ["1", "2"]},
            "last_seen_segments": [
                {"id": "1", "name": "Livingroom"},
                {"id": "2", "name": "Kitchen"},
            ],
        },
    )
    mqtt_mock = await mqtt_mock_entry()
    await hass.async_block_till_done()
    message = """{
        "battery_level": 54,
        "state": "idle",
        "segments":{
            "1":"Livingroom",
            "2":"Kitchen"
        }
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    await hass.async_block_till_done()
    state = hass.states.get("vacuum.test")
    assert state.state == VacuumActivity.IDLE
    assert (
        state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES)
        & vacuum.VacuumEntityFeature.CLEAN_AREA
    )

    # We do not expect a repair flow as the segments did not change
    assert len(issue_registry.issues) == 0

    await common.async_clean_area(hass, ["Nabu Casa"], entity_id="vacuum.test")
    assert (
        call(
            "vacuum/clean_segment", '["1","2"]', 0, False, message_expiry_interval=None
        )
        in mqtt_mock.async_publish.mock_calls
    )
    await hass.async_block_till_done()
    message = """{
        "battery_level": 54,
        "state": "cleaning",
        "segments":{
            "1":"Livingroom",
            "2":"Kitchen",
            "3": "Diningroom"
        }
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    await hass.async_block_till_done()
    # We expect a repair issue now as the available segments have changed
    assert len(issue_registry.issues) == 1

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "vacuum/get_segments", "entity_id": "vacuum.test"}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"]["segments"] == [
        {"id": "1", "name": "Livingroom", "group": None},
        {"id": "2", "name": "Kitchen", "group": None},
        {"id": "3", "name": "Diningroom", "group": None},
    ]


SEGMENTS_MATCHING = {"1": "Livingroom", "2": "Kitchen"}
SEGMENTS_IDS_AS_NAMES = {"1": "1", "2": "2"}


@pytest.mark.parametrize("hass_config", [CONFIG_CLEAN_SEGMENTS])
@pytest.mark.parametrize(
    ("payload_after_mismatch", "expected_issues"),
    [
        pytest.param(
            {"state": "cleaning", "segments": SEGMENTS_MATCHING},
            0,
            id="segments_restored",
        ),
        pytest.param({"state": "cleaning", "segments": {}}, 1, id="empty_segments"),
        pytest.param({"state": "cleaning"}, 1, id="no_segments"),
    ],
)
async def test_clean_segments_repair_issue_cleared(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    payload_after_mismatch: dict[str, Any],
    expected_issues: int,
) -> None:
    """Test the repair issue is cleared when the mapped segments are reported again."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    entity_registry.async_get_or_create(
        vacuum.DOMAIN,
        DOMAIN,
        "veryunique",
        config_entry=config_entry,
        suggested_object_id="test",
    )
    entity_registry.async_update_entity_options(
        "vacuum.test",
        vacuum.DOMAIN,
        {
            "area_mapping": {"Nabu Casa": ["1", "2"]},
            "last_seen_segments": [
                {"id": "1", "name": "Livingroom"},
                {"id": "2", "name": "Kitchen"},
            ],
        },
    )
    await mqtt_mock_entry()
    await hass.async_block_till_done()

    async_fire_mqtt_message(
        hass,
        "vacuum/state",
        json.dumps({"state": "cleaning", "segments": SEGMENTS_IDS_AS_NAMES}),
    )
    await hass.async_block_till_done()
    assert len(issue_registry.issues) == 1

    async_fire_mqtt_message(hass, "vacuum/state", json.dumps(payload_after_mismatch))
    await hass.async_block_till_done()
    assert len(issue_registry.issues) == expected_issues


@pytest.mark.parametrize("hass_config", [CONFIG_CLEAN_SEGMENTS])
async def test_clean_segments_stale_repair_issue_cleared(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test a repair issue created by an earlier entity instance is cleared."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    entity_entry = entity_registry.async_get_or_create(
        vacuum.DOMAIN,
        DOMAIN,
        "veryunique",
        config_entry=config_entry,
        suggested_object_id="test",
    )
    entity_registry.async_update_entity_options(
        "vacuum.test",
        vacuum.DOMAIN,
        {
            "area_mapping": {"Nabu Casa": ["1", "2"]},
            "last_seen_segments": [
                {"id": "1", "name": "Livingroom"},
                {"id": "2", "name": "Kitchen"},
            ],
        },
    )
    issue_id = f"segments_changed_{entity_entry.id}"
    # Simulates an issue left open by an entity instance removed in a reload
    ir.async_create_issue(
        hass,
        vacuum.DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="segments_changed",
        translation_placeholders={"entity_id": "vacuum.test"},
    )
    await mqtt_mock_entry()
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(vacuum.DOMAIN, issue_id) is not None

    async_fire_mqtt_message(
        hass,
        "vacuum/state",
        json.dumps({"state": "idle", "segments": SEGMENTS_MATCHING}),
    )
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(vacuum.DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            vacuum.DOMAIN,
            CONFIG_CLEAN_SEGMENTS,
            ({"clean_segments_command_template": "{{ ';'.join(value) }}"},),
        )
    ],
)
async def test_clean_segments_command_template(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test clean segments with command template."""
    mqtt_mock = await mqtt_mock_entry()
    entity_registry.async_update_entity_options(
        "vacuum.test",
        vacuum.DOMAIN,
        {
            "area_mapping": {"Livingroom": ["1"], "Kitchen": ["2"]},
            "last_seen_segments": [
                {"id": "1", "name": "Livingroom"},
                {"id": "2", "name": "Kitchen"},
            ],
        },
    )
    await hass.async_block_till_done()
    message = """{
        "battery_level": 54,
        "state": "idle",
        "segments":{
            "1":"Livingroom",
            "2":"Kitchen"
        }
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    await hass.async_block_till_done()
    state = hass.states.get("vacuum.test")
    assert state.state == VacuumActivity.IDLE
    assert (
        state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES)
        & vacuum.VacuumEntityFeature.CLEAN_AREA
    )

    await common.async_clean_area(
        hass, ["Livingroom", "Kitchen"], entity_id="vacuum.test"
    )
    assert (
        call("vacuum/clean_segment", "1;2", 0, False, message_expiry_interval=None)
        in mqtt_mock.async_publish.mock_calls
    )

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "vacuum/get_segments", "entity_id": "vacuum.test"}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"]["segments"] == [
        {"id": "1", "name": "Livingroom", "group": None},
        {"id": "2", "name": "Kitchen", "group": None},
    ]


@pytest.mark.usefixtures("hass")
@pytest.mark.parametrize(
    ("hass_config", "error_message"),
    [
        (
            help_custom_config(
                vacuum.DOMAIN,
                DEFAULT_CONFIG,
                (
                    {
                        "clean_segments_command_topic": "test-topic",
                    },
                ),
            ),
            (
                "Option `clean_segments_command_topic`"
                " requires `unique_id` to be configured"
            ),
        ),
    ],
)
async def test_clean_segments_config_validation(
    mqtt_mock_entry: MqttMockHAClientGenerator,
    error_message: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test status clean segment config validation."""
    await mqtt_mock_entry()
    assert error_message in caplog.text


@pytest.mark.usefixtures("hass")
@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            vacuum.DOMAIN, DEFAULT_CONFIG, ({"state_topic": "$share/group/state"},)
        )
    ],
)
async def test_state_topic_shared_subscription(
    mqtt_mock_entry: MqttMockHAClientGenerator, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a shared subscription is not accepted as state topic."""
    await mqtt_mock_entry()
    assert "Shared subscriptions ($share/) are not supported" in caplog.text


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            vacuum.DOMAIN, DEFAULT_CONFIG, ({"state_topic": "vacuum/+/state"},)
        )
    ],
)
async def test_state_topic_wildcard(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the state topic accepts a wildcard."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, "vacuum/kitchen/state", '{"state": "cleaning"}')
    await hass.async_block_till_done()
    assert hass.states.get("vacuum.mqtttest").state == VacuumActivity.CLEANING


async def test_removing_clean_segments_command_topic_resets_feature(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test the clean area feature is reset if the vacuum is reconfigured.

    The `clean_segments_command_topic` is required to support clean area support.
    When this option is removed, the clean area feature should be reset.
    """
    await mqtt_mock_entry()

    config_with_clean_segments_command_topic = CONFIG_CLEAN_SEGMENTS[DOMAIN][
        vacuum.DOMAIN
    ]
    async_fire_mqtt_message(
        hass,
        "homeassistant/vacuum/bla/config",
        json.dumps(config_with_clean_segments_command_topic),
    )
    await hass.async_block_till_done()
    message = """{
        "battery_level": 54,
        "state": "idle",
        "segments":{
            "1":"Livingroom",
            "2":"Kitchen"
        }
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    await hass.async_block_till_done()
    state = hass.states.get("vacuum.test")
    assert state.state == VacuumActivity.IDLE
    assert (
        state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES)
        & vacuum.VacuumEntityFeature.CLEAN_AREA
    )

    config_without_clean_segments_command_topic = (
        config_with_clean_segments_command_topic.copy()
    )
    config_without_clean_segments_command_topic.pop(
        mqttvacuum.CONF_CLEAN_SEGMENTS_COMMAND_TOPIC
    )
    async_fire_mqtt_message(
        hass,
        "homeassistant/vacuum/bla/config",
        json.dumps(config_without_clean_segments_command_topic),
    )
    await hass.async_block_till_done()
    message = """{
        "battery_level": 30,
        "state": "cleaning",
        "segments":{
            "1":"Livingroom",
            "2":"Kitchen"
        }
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    await hass.async_block_till_done()
    state = hass.states.get("vacuum.test")
    assert state.state == VacuumActivity.CLEANING
    assert not (
        state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES)
        & vacuum.VacuumEntityFeature.CLEAN_AREA
    )


async def test_clean_area_feature_preserved_on_config_update(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test clean area is preserved when config is updated.

    When a new config arrives that still has `clean_segments_command_topic` and
    segments were previously received from state, the CLEAN_AREA feature should
    be preserved without needing another state message.
    """
    await mqtt_mock_entry()

    config = CONFIG_CLEAN_SEGMENTS[DOMAIN][vacuum.DOMAIN]
    async_fire_mqtt_message(
        hass,
        "homeassistant/vacuum/bla/config",
        json.dumps(config),
    )
    await hass.async_block_till_done()
    message = """{
        "battery_level": 54,
        "state": "idle",
        "segments":{
            "1":"Livingroom",
            "2":"Kitchen"
        }
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    await hass.async_block_till_done()
    state = hass.states.get("vacuum.test")
    assert (
        state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES)
        & vacuum.VacuumEntityFeature.CLEAN_AREA
    )

    updated_config = config.copy()
    updated_config["name"] = "renamed"
    async_fire_mqtt_message(
        hass,
        "homeassistant/vacuum/bla/config",
        json.dumps(updated_config),
    )
    await hass.async_block_till_done()
    state = hass.states.get("vacuum.test")
    assert (
        state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES)
        & vacuum.VacuumEntityFeature.CLEAN_AREA
    )


@pytest.mark.parametrize("hass_config", [CONFIG_ALL_SERVICES])
async def test_status(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test status updates from the vacuum."""
    await mqtt_mock_entry()
    state = hass.states.get("vacuum.mqtttest")
    assert state.state == STATE_UNKNOWN

    message = """{
        "battery_level": 54,
        "state": "cleaning",
        "fan_speed": "max"
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    state = hass.states.get("vacuum.mqtttest")
    assert state.state == VacuumActivity.CLEANING
    assert state.attributes.get(VacuumEntityStateAttribute.FAN_SPEED) == "max"

    message = """{
        "battery_level": 61,
        "state": "docked",
        "fan_speed": "min"
    }"""

    async_fire_mqtt_message(hass, "vacuum/state", message)
    state = hass.states.get("vacuum.mqtttest")
    assert state.state == VacuumActivity.DOCKED
    assert state.attributes.get(VacuumEntityStateAttribute.FAN_SPEED) == "min"
    assert state.attributes.get(VacuumEntityCapabilityAttribute.FAN_SPEED_LIST) == [
        "min",
        "medium",
        "high",
        "max",
    ]

    message = '{"state":null}'
    async_fire_mqtt_message(hass, "vacuum/state", message)
    state = hass.states.get("vacuum.mqtttest")
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            vacuum.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    mqttvacuum.CONF_SUPPORTED_FEATURES: services_to_strings(
                        mqttvacuum.DEFAULT_SERVICES,
                        SERVICE_TO_STRING,
                    )
                },
            ),
        )
    ],
)
async def test_no_fan_vacuum(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test status updates from the vacuum when fan is not supported."""
    await mqtt_mock_entry()

    message = """{
        "battery_level": 54,
        "state": "cleaning"
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    state = hass.states.get("vacuum.mqtttest")
    assert state.state == VacuumActivity.CLEANING
    assert state.attributes.get(VacuumEntityStateAttribute.FAN_SPEED) is None
    assert state.attributes.get(VacuumEntityCapabilityAttribute.FAN_SPEED_LIST) is None

    message = """{
        "battery_level": 54,
        "state": "cleaning",
        "fan_speed": "max"
    }"""
    async_fire_mqtt_message(hass, "vacuum/state", message)
    state = hass.states.get("vacuum.mqtttest")

    assert state.state == VacuumActivity.CLEANING
    assert state.attributes.get(VacuumEntityStateAttribute.FAN_SPEED) is None
    assert state.attributes.get(VacuumEntityCapabilityAttribute.FAN_SPEED_LIST) is None

    message = """{
        "battery_level": 61,
        "state": "docked"
    }"""

    async_fire_mqtt_message(hass, "vacuum/state", message)
    state = hass.states.get("vacuum.mqtttest")
    assert state.state == VacuumActivity.DOCKED


@pytest.mark.parametrize("hass_config", [CONFIG_ALL_SERVICES])
@pytest.mark.no_fail_on_log_exception
async def test_status_invalid_json(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test to make sure nothing breaks if the vacuum sends bad JSON."""
    await mqtt_mock_entry()

    async_fire_mqtt_message(hass, "vacuum/state", '{"asdfasas false}')
    state = hass.states.get("vacuum.mqtttest")
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG_2])
async def test_availability_when_connection_lost(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test availability after MQTT disconnection."""
    await help_test_availability_when_connection_lost(
        hass, mqtt_mock_entry, vacuum.DOMAIN
    )


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG_2])
async def test_availability_without_topic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test availability without defined availability topic."""
    await help_test_availability_without_topic(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_default_availability_payload(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test availability by default payload with defined topic."""
    await help_test_default_availability_payload(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_custom_availability_payload(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test availability by custom payload with defined topic."""
    await help_test_custom_availability_payload(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_setting_attribute_via_mqtt_json_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of attribute via MQTT with JSON payload."""
    await help_test_setting_attribute_via_mqtt_json_message(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_setting_blocked_attribute_via_mqtt_json_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of attribute via MQTT with JSON payload."""
    await help_test_setting_blocked_attribute_via_mqtt_json_message(
        hass,
        mqtt_mock_entry,
        vacuum.DOMAIN,
        DEFAULT_CONFIG_2,
        MQTT_VACUUM_ATTRIBUTES_BLOCKED,
    )


async def test_setting_attribute_with_template(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of attribute via MQTT with JSON payload."""
    await help_test_setting_attribute_with_template(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_update_with_json_attrs_not_dict(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test attributes get extracted from a JSON result."""
    await help_test_update_with_json_attrs_not_dict(
        hass, mqtt_mock_entry, caplog, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_update_with_json_attrs_bad_json(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test attributes get extracted from a JSON result."""
    await help_test_update_with_json_attrs_bad_json(
        hass, mqtt_mock_entry, caplog, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_discovery_update_attr(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test update of discovered MQTTAttributes."""
    await help_test_discovery_update_attr(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                vacuum.DOMAIN: [
                    {
                        "name": "Test 1",
                        "command_topic": "command-topic",
                        "unique_id": "TOTALLY_UNIQUE",
                    },
                    {
                        "name": "Test 2",
                        "command_topic": "command-topic",
                        "unique_id": "TOTALLY_UNIQUE",
                    },
                ]
            }
        }
    ],
)
async def test_unique_id(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test unique id option only creates one vacuum per unique_id."""
    await help_test_unique_id(hass, mqtt_mock_entry, vacuum.DOMAIN)


async def test_discovery_removal_vacuum(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test removal of discovered vacuum."""
    data = '{"name": "test", "command_topic": "test_topic"}'
    await help_test_discovery_removal(hass, mqtt_mock_entry, vacuum.DOMAIN, data)


async def test_discovery_update_vacuum(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test update of discovered vacuum."""
    config1 = {"name": "Beer", "command_topic": "test_topic"}
    config2 = {"name": "Milk", "command_topic": "test_topic"}
    await help_test_discovery_update(
        hass, mqtt_mock_entry, vacuum.DOMAIN, config1, config2
    )


async def test_discovery_update_unchanged_vacuum(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test update of discovered vacuum."""
    data1 = '{"name": "Beer", "command_topic": "test_topic"}'
    with patch(
        "homeassistant.components.mqtt.vacuum.MqttStateVacuum.discovery_update"
    ) as discovery_update:
        await help_test_discovery_update_unchanged(
            hass, mqtt_mock_entry, vacuum.DOMAIN, data1, discovery_update
        )


@pytest.mark.no_fail_on_log_exception
async def test_discovery_broken(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test handling of bad discovery message."""
    data1 = '{"name": "Beer", "command_topic": "test_topic#"}'
    data2 = '{"name": "Milk", "command_topic": "test_topic"}'
    await help_test_discovery_broken(hass, mqtt_mock_entry, vacuum.DOMAIN, data1, data2)


async def test_entity_device_info_with_connection(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT vacuum device registry integration."""
    await help_test_entity_device_info_with_connection(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_entity_device_info_with_identifier(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT vacuum device registry integration."""
    await help_test_entity_device_info_with_identifier(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_entity_device_info_update(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test device registry update."""
    await help_test_entity_device_info_update(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_entity_device_info_remove(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test device registry remove."""
    await help_test_entity_device_info_remove(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_entity_id_update_subscriptions(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT subscriptions are managed when entity_id is updated."""
    await help_test_entity_id_update_subscriptions(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_entity_id_update_discovery_update(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT discovery update when entity_id is updated."""
    await help_test_entity_id_update_discovery_update(
        hass, mqtt_mock_entry, vacuum.DOMAIN, DEFAULT_CONFIG_2
    )


async def test_entity_debug_info_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT debug info."""
    await help_test_entity_debug_info_message(
        hass,
        mqtt_mock_entry,
        vacuum.DOMAIN,
        DEFAULT_CONFIG_2,
        VacuumService.START,
        command_payload="start",
        state_payload="{}",
    )


@pytest.mark.parametrize(
    ("service", "topic", "parameters", "payload", "template"),
    [
        (VacuumService.START, "command_topic", None, "start", None),
        (VacuumService.CLEAN_SPOT, "command_topic", None, "clean_spot", None),
        (
            VacuumService.SET_FAN_SPEED,
            "set_fan_speed_topic",
            {"fan_speed": "medium"},
            "medium",
            None,
        ),
        (
            VacuumService.SEND_COMMAND,
            "send_command_topic",
            {"command": "custom command"},
            "custom command",
            None,
        ),
        (VacuumService.STOP, "command_topic", None, "stop", None),
    ],
)
async def test_publishing_with_custom_encoding(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    service: str,
    topic: str,
    parameters: dict[str, Any],
    payload: str,
    template: str | None,
) -> None:
    """Test publishing MQTT payload with different encoding."""
    domain = vacuum.DOMAIN
    config = deepcopy(DEFAULT_CONFIG)
    config[DOMAIN][domain]["supported_features"] = [
        "clean_spot",
        "fan_speed",
        "locate",
        "pause",
        "return_home",
        "send_command",
        "start",
        "status",
        "stop",
    ]

    await help_test_publishing_with_custom_encoding(
        hass,
        mqtt_mock_entry,
        caplog,
        domain,
        config,
        service,
        topic,
        parameters,
        payload,
        template,
    )


async def test_reloadable(
    hass: HomeAssistant, mqtt_client_mock: MqttMockPahoClient
) -> None:
    """Test reloading the MQTT platform."""
    domain = vacuum.DOMAIN
    config = DEFAULT_CONFIG
    await help_test_reloadable(hass, mqtt_client_mock, domain, config)


@pytest.mark.parametrize(
    ("topic", "value", "attribute", "attribute_value"),
    [
        (
            "state_topic",
            '{"battery_level": 61, "state": "docked", "fan_speed": "off"}',
            None,
            "docked",
        ),
        (
            "state_topic",
            '{"battery_level": 61, "state": "cleaning", "fan_speed": "medium"}',
            None,
            "cleaning",
        ),
    ],
)
async def test_encoding_subscribable_topics(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    topic: str,
    value: str,
    attribute: str | None,
    attribute_value: Any,
) -> None:
    """Test handling of incoming encoded payload."""
    await help_test_encoding_subscribable_topics(
        hass,
        mqtt_mock_entry,
        vacuum.DOMAIN,
        DEFAULT_CONFIG[DOMAIN][vacuum.DOMAIN],
        topic,
        value,
        attribute,
        attribute_value,
        skip_raw_test=True,
    )


@pytest.mark.parametrize(
    "hass_config",
    [DEFAULT_CONFIG, {"mqtt": [DEFAULT_CONFIG["mqtt"]]}],
    ids=["platform_key", "listed"],
)
async def test_setup_manual_entity_from_yaml(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setup manual configured MQTT entity."""
    await mqtt_mock_entry()
    platform = vacuum.DOMAIN
    assert hass.states.get(f"{platform}.mqtttest")


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            vacuum.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "availability_topic": "availability-topic",
                    "json_attributes_topic": "json-attributes-topic",
                },
            ),
        )
    ],
)
@pytest.mark.parametrize(
    ("topic", "payload1", "payload2"),
    [
        ("availability-topic", "online", "offline"),
        ("json-attributes-topic", '{"attr1": "val1"}', '{"attr1": "val2"}'),
        ("vacuum/state", '{"state": "cleaning"}', '{"state": "docked"}'),
        ("vacuum/state", '{"fan_speed": "max"}', '{"fan_speed": "min"}'),
    ],
)
async def test_skipped_async_ha_write_state(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    topic: str,
    payload1: str,
    payload2: str,
) -> None:
    """Test a write state command is only called when there is change."""
    await mqtt_mock_entry()
    await help_test_skipped_async_ha_write_state(hass, topic, payload1, payload2)
