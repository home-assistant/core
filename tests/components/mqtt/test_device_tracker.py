"""The tests for the MQTT device_tracker platform."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_mqtt_message
from pytest_homeassistant.components.mqtt.common import (
    help_custom_config,
    help_test_reloadable,
    help_test_setting_blocked_attribute_via_mqtt_json_message,
    help_test_skipped_async_ha_write_state,
)
from pytest_homeassistant.typing import (
    MqttMockHAClientGenerator,
    MqttMockPahoClient,
    WebSocketGenerator,
)

from homeassistant.components import device_tracker
from homeassistant.components.mqtt.const import DOMAIN
from homeassistant.const import STATE_HOME, STATE_NOT_HOME, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

DEFAULT_CONFIG = {
    DOMAIN: {
        device_tracker.DOMAIN: {
            "name": "test",
            "json_attributes_topic": "json-attributes-topic",
        }
    }
}


async def test_discover_device_tracker(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test discovering an MQTT device tracker component."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "test", "state_topic": "test_topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.test")

    assert state is not None
    assert state.name == "test"
    assert ("device_tracker", "bla") in hass.data["mqtt"].discovery_already_discovered


@pytest.mark.no_fail_on_log_exception
async def test_discovery_broken(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test handling of bad discovery message."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Beer" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.beer")
    assert state is None

    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Beer", "state_topic": "required-topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.beer")
    assert state is not None
    assert state.name == "Beer"


async def test_non_duplicate_device_tracker_discovery(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for a non duplicate component."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.beer")
    state_duplicate = hass.states.get("device_tracker.beer1")

    assert state is not None
    assert state.name == "Beer"
    assert state_duplicate is None
    assert "Component has already been discovered: device_tracker bla" in caplog.text


async def test_device_tracker_removal(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test removal of component through empty discovery message."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()
    state = hass.states.get("device_tracker.beer")
    assert state is not None

    async_fire_mqtt_message(hass, "homeassistant/device_tracker/bla/config", "")
    await hass.async_block_till_done()
    state = hass.states.get("device_tracker.beer")
    assert state is None


async def test_device_tracker_rediscover(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test rediscover of removed component."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()
    state = hass.states.get("device_tracker.beer")
    assert state is not None

    async_fire_mqtt_message(hass, "homeassistant/device_tracker/bla/config", "")
    await hass.async_block_till_done()
    state = hass.states.get("device_tracker.beer")
    assert state is None

    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()
    state = hass.states.get("device_tracker.beer")
    assert state is not None


async def test_duplicate_device_tracker_removal(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for a non duplicate component."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "homeassistant/device_tracker/bla/config", "")
    await hass.async_block_till_done()
    assert "Component has already been discovered: device_tracker bla" in caplog.text
    caplog.clear()
    async_fire_mqtt_message(hass, "homeassistant/device_tracker/bla/config", "")
    await hass.async_block_till_done()

    assert (
        "Component has already been discovered: device_tracker bla" not in caplog.text
    )


async def test_device_tracker_discovery_update(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test for a discovery update event."""
    freezer.move_to("2023-08-22 19:15:00+00:00")
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Beer", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.beer")
    assert state is not None
    assert state.name == "Beer"
    assert state.last_updated == datetime(2023, 8, 22, 19, 15, tzinfo=UTC)

    freezer.move_to("2023-08-22 19:16:00+00:00")
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Cider", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.beer")
    assert state is not None
    assert state.name == "Cider"
    assert state.last_updated == datetime(2023, 8, 22, 19, 16, tzinfo=UTC)

    freezer.move_to("2023-08-22 19:20:00+00:00")
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "Cider", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.beer")
    assert state is not None
    assert state.name == "Cider"
    # Entity was not updated as the state was not changed
    assert state.last_updated == datetime(2023, 8, 22, 19, 16, tzinfo=UTC)

    await hass.async_block_till_done(wait_background_tasks=True)


async def test_cleanup_device_tracker(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test discovered device is cleaned up when removed from registry."""
    assert await async_setup_component(hass, "config", {})
    await hass.async_block_till_done()
    mqtt_mock = await mqtt_mock_entry()
    ws_client = await hass_ws_client(hass)

    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "device":{"identifiers":["0AFFD2"]},'
        '  "state_topic": "foobar/tracker",'
        '  "unique_id": "unique" }',
    )
    await hass.async_block_till_done()

    mqtt_config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    # Verify device and registry entries are created
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), mqtt_config_entry.entry_id
    )
    assert device_entry is not None
    entity_entry = entity_registry.async_get("device_tracker.mqtt")
    assert entity_entry is not None

    state = hass.states.get("device_tracker.mqtt")
    assert state is not None

    # Remove MQTT from the device
    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # Verify device and registry entries are cleared
    device_entry = device_registry.async_get_device_by_identifier(
        ("mqtt", "0AFFD2"), mqtt_config_entry.entry_id
    )
    assert device_entry is None
    entity_entry = entity_registry.async_get("device_tracker.mqtt")
    assert entity_entry is None

    # Verify state is removed
    state = hass.states.get("device_tracker.mqtt")
    assert state is None
    await hass.async_block_till_done()

    # Verify retained discovery topic has been cleared
    mqtt_mock.async_publish.assert_called_once_with(
        "homeassistant/device_tracker/bla/config",
        None,
        0,
        True,
        message_expiry_interval=None,
    )


async def test_setting_device_tracker_value_via_mqtt_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of the value via MQTT."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "test", "state_topic": "test-topic" }',
    )

    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.test")

    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "test-topic", "home")
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_HOME

    async_fire_mqtt_message(hass, "test-topic", "not_home")
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_NOT_HOME

    # Test an empty value is ignored and the state is retained
    async_fire_mqtt_message(hass, "test-topic", "")
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_NOT_HOME


async def test_state_topic_home_reports_home_zone_in_zones(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test a `home` payload on the deprecated state topic reports `zone.home`."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "test", "state_topic": "test-topic" }',
    )
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "test-topic", "home")
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_HOME
    assert state.attributes["in_zones"] == ["zone.home"]

    async_fire_mqtt_message(hass, "test-topic", "not_home")
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_NOT_HOME
    assert state.attributes["in_zones"] == []

    async_fire_mqtt_message(hass, "test-topic", "home")
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]

    async_fire_mqtt_message(hass, "test-topic", "None")
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_UNKNOWN
    assert state.attributes["in_zones"] == []

    async_fire_mqtt_message(hass, "test-topic", "home")
    async_fire_mqtt_message(hass, "test-topic", "Work")
    state = hass.states.get("device_tracker.test")
    assert state.state == "Work"
    assert state.attributes["in_zones"] == []


async def test_state_topic_home_keeps_location_from_json_attributes(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the `home` payload does not override a location from the attributes."""
    hass.config.latitude = 32.87336
    hass.config.longitude = -117.22743
    hass.states.async_set(
        "zone.school",
        "zoning",
        {
            "latitude": 30.0,
            "longitude": -100.0,
            "radius": 100,
            "friendly_name": "School",
        },
    )

    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "test", "state_topic": "test-topic", '
        '"json_attributes_topic": "attributes-topic" }',
    )
    await hass.async_block_till_done()

    # Attributes take over from the zone reported for the `home` payload
    async_fire_mqtt_message(hass, "test-topic", "home")
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]
    async_fire_mqtt_message(
        hass, "attributes-topic", '{"latitude": 30.0, "longitude": -100.0}'
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.school"]
    async_fire_mqtt_message(hass, "test-topic", "not_home")
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.school"]

    # Location from the attributes is kept when `home` is received
    async_fire_mqtt_message(
        hass, "attributes-topic", '{"latitude": 30.0, "longitude": -100.0}'
    )
    async_fire_mqtt_message(hass, "test-topic", "home")
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.school"]

    # Zones from the attributes are kept when `home` and `not_home` are received
    async_fire_mqtt_message(hass, "attributes-topic", '{"in_zones": ["zone.school"]}')
    async_fire_mqtt_message(hass, "test-topic", "home")
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.school"]
    async_fire_mqtt_message(hass, "test-topic", "not_home")
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.school"]


async def test_state_topic_home_restores_in_zones_after_reset_location(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the home zone is published again when the location was reset."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "test", "state_topic": "test-topic", '
        '"json_attributes_topic": "attributes-topic" }',
    )
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "test-topic", "home")
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]

    # Invalid coordinates reset the location
    async_fire_mqtt_message(
        hass, "attributes-topic", '{"latitude": null, "longitude": null}'
    )
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_HOME
    assert state.attributes["in_zones"] == []

    async_fire_mqtt_message(hass, "test-topic", "home")
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]


@pytest.mark.parametrize(
    ("discovery_payload", "warning_expected"),
    [
        pytest.param(
            '{"name": "test", "state_topic": "test-topic", '
            '"value_template": "{{ value }}", "payload_home": "home", '
            '"payload_not_home": "not_home", "payload_reset": "None"}',
            True,
            id="state_topic",
        ),
        pytest.param(
            '{"name": "test", "json_attributes_topic": "attributes-topic"}',
            False,
            id="json_attributes_topic",
        ),
    ],
)
async def test_deprecated_state_topic_discovery_warning(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
    discovery_payload: str,
    warning_expected: bool,
) -> None:
    """Test discovered deprecated options are logged, without a repair issue."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass, "homeassistant/device_tracker/bla/config", discovery_payload
    )
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.test") is not None
    assert (
        "The MQTT device tracker device_tracker.test, discovered on topic "
        "homeassistant/device_tracker/bla/config, uses the deprecated option(s) "
        "state_topic, value_template, payload_home, payload_not_home, "
        "payload_reset, which will stop working in Home Assistant 2027.7.0"
        in caplog.text
    ) is warning_expected
    assert not issue_registry.issues


@pytest.mark.parametrize(
    ("hass_config", "issue_expected"),
    [
        pytest.param(
            {
                DOMAIN: {
                    device_tracker.DOMAIN: {
                        "name": "test",
                        "state_topic": "test-topic",
                        "payload_home": "home",
                    }
                }
            },
            True,
            id="state_topic",
        ),
        pytest.param(DEFAULT_CONFIG, False, id="json_attributes_topic"),
    ],
)
async def test_deprecated_state_topic_yaml_issue(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    issue_expected: bool,
) -> None:
    """Test a repair issue is raised for deprecated options in YAML."""
    await mqtt_mock_entry()

    issue = issue_registry.async_get_issue(
        DOMAIN, "deprecated_device_tracker_state_topic_device_tracker.test"
    )
    assert (issue is not None) is issue_expected


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                device_tracker.DOMAIN: {
                    "name": "test",
                    "state_topic": "test-topic",
                    "payload_home": "home",
                }
            }
        }
    ],
)
async def test_deprecated_state_topic_yaml_issue_details(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair issue for deprecated options in YAML."""
    await mqtt_mock_entry()

    issue = issue_registry.async_get_issue(
        DOMAIN, "deprecated_device_tracker_state_topic_device_tracker.test"
    )
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.issue_domain == device_tracker.DOMAIN
    assert issue.learn_more_url == (
        "https://www.home-assistant.io/integrations/device_tracker.mqtt/#in_zones"
    )
    assert issue.translation_key == "deprecated_device_tracker_state_topic"
    assert issue.translation_placeholders == {
        "entity_id": "device_tracker.test",
        "options": "`state_topic`, `payload_home`",
        "breaks_in_ha_version": "2027.7.0",
    }


DEPRECATED_YAML_CONFIG = {
    DOMAIN: {
        device_tracker.DOMAIN: {
            "name": "test",
            "state_topic": "test-topic",
            "payload_home": "home",
        }
    }
}
DEPRECATED_ISSUE_ID = "deprecated_device_tracker_state_topic_device_tracker.test"


async def _reload_yaml(hass: HomeAssistant, config: dict[str, Any]) -> None:
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await hass.services.async_call(DOMAIN, "reload", {}, blocking=True)
    await hass.async_block_till_done()


@pytest.mark.parametrize("hass_config", [DEPRECATED_YAML_CONFIG])
@pytest.mark.parametrize(
    ("reload_config", "expected_issue_ids"),
    [
        pytest.param(
            {
                DOMAIN: {
                    device_tracker.DOMAIN: {"name": "test", "state_topic": "test-topic"}
                }
            },
            {DEPRECATED_ISSUE_ID},
            id="unchanged",
        ),
        pytest.param(
            {
                DOMAIN: {
                    device_tracker.DOMAIN: {
                        "name": "test",
                        "json_attributes_topic": "attributes-topic",
                    }
                }
            },
            set(),
            id="migrated",
        ),
        pytest.param({DOMAIN: {}}, set(), id="removed"),
        pytest.param(
            {
                DOMAIN: {
                    device_tracker.DOMAIN: {
                        "name": "renamed",
                        "state_topic": "test-topic",
                    }
                }
            },
            {"deprecated_device_tracker_state_topic_device_tracker.renamed"},
            id="renamed",
        ),
    ],
)
async def test_deprecated_state_topic_yaml_issue_refreshed_on_reload(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    reload_config: dict[str, Any],
    expected_issue_ids: set[str],
) -> None:
    """Test the repair issue follows the YAML config on a reload."""
    await mqtt_mock_entry()
    assert issue_registry.async_get_issue(DOMAIN, DEPRECATED_ISSUE_ID) is not None

    await _reload_yaml(hass, reload_config)

    assert {
        issue_id for domain, issue_id in issue_registry.issues if domain == DOMAIN
    } == expected_issue_ids


@pytest.mark.parametrize("hass_config", [DEPRECATED_YAML_CONFIG])
async def test_ignored_deprecated_state_topic_yaml_issue_kept_on_reload(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an ignored repair issue stays ignored when the tracker is unchanged."""
    await mqtt_mock_entry()
    ir.async_ignore_issue(hass, DOMAIN, DEPRECATED_ISSUE_ID, True)

    await _reload_yaml(hass, DEPRECATED_YAML_CONFIG)

    issue = issue_registry.async_get_issue(DOMAIN, DEPRECATED_ISSUE_ID)
    assert issue is not None
    assert issue.dismissed_version is not None


DEPRECATED_YAML_CONFIG_UNIQUE_ID = {
    DOMAIN: {
        device_tracker.DOMAIN: {
            **DEPRECATED_YAML_CONFIG[DOMAIN][device_tracker.DOMAIN],
            "unique_id": "veryunique",
        }
    }
}


@pytest.mark.parametrize("hass_config", [DEPRECATED_YAML_CONFIG_UNIQUE_ID])
async def test_deprecated_state_topic_yaml_issue_follows_entity_id_change(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair issue of a registered tracker survives an entity ID change."""
    await mqtt_mock_entry()
    entry = entity_registry.async_get("device_tracker.test")
    assert entry is not None
    issue_id = f"deprecated_device_tracker_state_topic_{entry.id}"
    ir.async_ignore_issue(hass, DOMAIN, issue_id, True)

    entity_registry.async_update_entity(
        "device_tracker.test", new_entity_id="device_tracker.renamed"
    )
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders["entity_id"] == "device_tracker.renamed"
    assert issue.dismissed_version is not None

    # The registry keeps the new entity ID for the unique ID on a reload
    await _reload_yaml(hass, DEPRECATED_YAML_CONFIG_UNIQUE_ID)

    assert hass.states.get("device_tracker.renamed") is not None
    assert {
        issue_id for domain, issue_id in issue_registry.issues if domain == DOMAIN
    } == {issue_id}
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.dismissed_version is not None


@pytest.mark.parametrize(
    ("payload", "expected_state", "expected_in_zones"),
    [
        pytest.param("work", "work", [], id="zone_name"),
        pytest.param("home", STATE_HOME, ["zone.home"], id="home"),
    ],
)
async def test_discovery_update_from_state_topic_to_in_zones(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    payload: str,
    expected_state: str,
    expected_in_zones: list[str],
) -> None:
    """Test the location is reset when the state topic is removed."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{"name": "test", "state_topic": "test-topic"}',
    )
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "test-topic", payload)
    state = hass.states.get("device_tracker.test")
    assert state.state == expected_state
    assert state.attributes["in_zones"] == expected_in_zones

    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{"name": "test", "json_attributes_topic": "attributes-topic"}',
    )
    await hass.async_block_till_done()
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_UNKNOWN
    assert state.attributes["in_zones"] == []

    async_fire_mqtt_message(hass, "attributes-topic", '{"in_zones": ["zone.home"]}')
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]
    assert state.state == STATE_HOME

    # The removed state topic is unsubscribed and cannot override in_zones
    async_fire_mqtt_message(hass, "test-topic", "work")
    assert hass.states.get("device_tracker.test").state == STATE_HOME


async def test_setting_device_tracker_value_via_mqtt_message_and_template(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of the value via MQTT."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        "{"
        '"name": "test", '
        '"state_topic": "test-topic", '
        '"value_template": "{% if value is equalto \\"proxy_for_home\\"'
        ' %}home{% else %}not_home{% endif %}" '
        "}",
    )
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "test-topic", "proxy_for_home")
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_HOME

    async_fire_mqtt_message(hass, "test-topic", "anything_for_not_home")
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_NOT_HOME


async def test_setting_device_tracker_value_via_mqtt_message_and_template2(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of the value via MQTT."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        "{"
        '"name": "test", '
        '"state_topic": "test-topic", '
        '"value_template": "{{ value | lower }}" '
        "}",
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "test-topic", "HOME")
    state = hass.states.get("device_Tracker.test")
    assert state.state == STATE_HOME

    async_fire_mqtt_message(hass, "test-topic", "NOT_HOME")
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_NOT_HOME


async def test_setting_device_tracker_location_via_mqtt_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of the location via MQTT."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "test", "state_topic": "test-topic", "source_type": "router" }',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.test")
    assert state.attributes["source_type"] == "router"

    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "test-topic", "test-location")
    state = hass.states.get("device_tracker.test")
    assert state.state == "test-location"


async def test_setting_device_tracker_location_via_lat_lon_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of the latitude and longitude via MQTT without state topic."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "test", "json_attributes_topic": "attributes-topic"}',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.test")
    assert state.attributes["source_type"] == "gps"

    assert state.state == STATE_UNKNOWN

    hass.config.latitude = 32.87336
    hass.config.longitude = -117.22743

    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude":32.87336,"longitude": -117.22743,'
        ' "gps_accuracy":1.5, "source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["latitude"] == 32.87336
    assert state.attributes["longitude"] == -117.22743
    assert state.attributes["gps_accuracy"] == 1.5
    # assert source_type is overridden with the update
    assert state.attributes["source_type"] == "router"
    assert state.state == STATE_HOME

    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude":50.1,"longitude": -2.1}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["latitude"] == 50.1
    assert state.attributes["longitude"] == -2.1
    assert state.attributes["gps_accuracy"] == 0
    assert state.attributes["source_type"] == "gps"
    assert state.state == STATE_NOT_HOME

    # incomplete coordinates results in unknown state
    async_fire_mqtt_message(hass, "attributes-topic", '{"longitude": -117.22743}')
    state = hass.states.get("device_tracker.test")
    assert "latitude" not in state.attributes
    assert "longitude" not in state.attributes
    assert state.attributes["source_type"] == "gps"
    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "attributes-topic", '{"latitude":32.87336}')
    state = hass.states.get("device_tracker.test")
    assert "latitude" not in state.attributes
    assert "longitude" not in state.attributes
    assert state.attributes["source_type"] == "gps"
    assert state.state == STATE_UNKNOWN

    # invalid coordinates results in unknown state
    async_fire_mqtt_message(
        hass, "attributes-topic", '{"longitude": -117.22743, "latitude":null}'
    )
    state = hass.states.get("device_tracker.test")
    assert "latitude" not in state.attributes
    assert "longitude" not in state.attributes
    assert state.attributes["source_type"] == "gps"
    assert state.state == STATE_UNKNOWN

    # Test number validation
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude": "32.87336","longitude": "-117.22743",'
        ' "gps_accuracy": "1.5", "source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert "latitude" not in state.attributes
    assert "longitude" not in state.attributes
    assert "gps_accuracy" not in state.attributes
    # assert source_type is overridden with the update
    assert state.attributes["source_type"] == "router"
    assert state.state == STATE_UNKNOWN

    # Test with invalid GPS accuracy should default to 0,
    # but location updates as expected
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude": 32.871234,"longitude": -117.21234,'
        ' "gps_accuracy": "invalid", "source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_NOT_HOME
    assert state.attributes["latitude"] == 32.871234
    assert state.attributes["longitude"] == -117.21234
    assert state.attributes["gps_accuracy"] == 0
    assert state.attributes["source_type"] == "router"

    # Test with invalid latitude
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude": null,"longitude": "-117.22743",'
        ' "gps_accuracy": 1, "source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert "latitude" not in state.attributes
    assert "longitude" not in state.attributes
    assert state.state == STATE_UNKNOWN

    # Test with invalid longitude
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude": 32.87336,"longitude": "unknown",'
        ' "gps_accuracy": 1, "source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert "latitude" not in state.attributes
    assert "longitude" not in state.attributes
    assert state.state == STATE_UNKNOWN


async def test_setting_device_tracker_location_via_in_zones_message(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the in_zones setting in combination with GPS coordinates."""
    hass.config.latitude = 32.87336
    hass.config.longitude = -117.22743

    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        '{ "name": "test", "json_attributes_topic": "attributes-topic"}',
    )
    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.test")
    assert state.attributes["source_type"] == "gps"

    assert state.state == STATE_UNKNOWN

    # Test in_zones with known `home` zone entity_id
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"in_zones": ["zone.home"],"source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]
    assert state.attributes.get("latitude") is None
    assert state.attributes.get("longitude") is None
    assert state.attributes.get("gps_accuracy") is None
    # assert source_type is overridden with the update
    assert state.attributes["source_type"] == "router"
    assert state.state == STATE_HOME

    # An invalid in_zones attribute resets the location,
    # other attributes are still updated
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"in_zones": "zone.home", "source_type": "gps", "battery": 70}',
    )
    assert (
        "Extra state attributes received at attributes-topic and template "
        "None contains invalid in_zones attribute" in caplog.text
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == []
    assert state.attributes["source_type"] == "gps"
    assert state.attributes["battery"] == 70
    assert state.state == STATE_UNKNOWN

    # Non zone entity IDs are ignored and logged
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"in_zones": ["sensor.foo", "zone.home"],"source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]
    assert state.state == STATE_HOME
    assert (
        "contain in_zones that do not match an existing zone entity ID: "
        "['sensor.foo']" in caplog.text
    )

    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"in_zones": [],"source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == []
    # assert source_type is overridden with the update
    assert state.attributes["source_type"] == "router"
    assert state.attributes.get("latitude") is None
    assert state.attributes.get("longitude") is None
    assert state.attributes.get("gps_accuracy") is None
    assert state.state == STATE_NOT_HOME

    # Fire GPS coordinates for an unknown GPS based location
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude":50.1,"longitude": -2.1}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == []
    assert state.attributes["latitude"] == 50.1
    assert state.attributes["longitude"] == -2.1
    assert state.attributes["gps_accuracy"] == 0
    assert state.attributes["source_type"] == "gps"
    assert state.state == STATE_NOT_HOME

    # Fire GPS coordinates for the home location
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude":32.87336,"longitude": -117.22743,'
        ' "gps_accuracy":1.5, "source_type": "gps"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]
    assert state.attributes["latitude"] == 32.87336
    assert state.attributes["longitude"] == -117.22743
    assert state.attributes["gps_accuracy"] == 1.5
    assert state.attributes["source_type"] == "gps"
    assert state.state == STATE_HOME

    # Test in_zones with an unknown zone name
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"in_zones": ["unknown"],"source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == []
    # assert source_type is overridden with the update
    assert state.attributes["source_type"] == "router"
    assert state.attributes.get("latitude") is None
    assert state.attributes.get("longitude") is None
    assert state.attributes.get("gps_accuracy") is None
    assert state.state == STATE_NOT_HOME

    # Only zone entity_ids are matched, not object_ids or display names
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"in_zones": ["home", "test home"],"source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == []
    assert state.attributes["source_type"] == "router"
    assert state.attributes.get("latitude") is None
    assert state.attributes.get("longitude") is None
    assert state.attributes.get("gps_accuracy") is None
    assert state.state == STATE_NOT_HOME

    # Test in_zones with a known zone entity_id as a list
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"in_zones": ["zone.home"],"source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]
    # assert source_type is overridden with the update
    assert state.attributes["source_type"] == "router"
    assert state.attributes.get("latitude") is None
    assert state.attributes.get("longitude") is None
    assert state.attributes.get("gps_accuracy") is None
    assert state.state == STATE_HOME

    # Test with a custom zone
    hass.states.async_set(
        "zone.school",
        "zoning",
        {
            "latitude": 30.0,
            "longitude": -100.0,
            "radius": 100,
            "friendly_name": "School",
        },
    )
    await hass.async_block_till_done()

    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"in_zones": ["zone.school"],"source_type": "router"}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.school"]
    # assert source_type is overridden with the update
    assert state.attributes["source_type"] == "router"
    assert state.attributes.get("latitude") is None
    assert state.attributes.get("longitude") is None
    assert state.attributes.get("gps_accuracy") is None
    assert state.state == "School"

    # Invalid coordinates also reset the zones reported via in_zones
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude": null, "longitude": null}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == []
    assert state.attributes.get("latitude") is None
    assert state.attributes.get("longitude") is None
    assert state.state == STATE_UNKNOWN

    # Coordinates take precedence over in_zones in the same payload
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude": 32.87336, "longitude": -117.22743, "in_zones": []}',
    )
    state = hass.states.get("device_tracker.test")
    assert state.attributes["in_zones"] == ["zone.home"]
    assert state.attributes["latitude"] == 32.87336
    assert state.attributes["longitude"] == -117.22743
    assert state.state == STATE_HOME


async def test_setting_device_tracker_location_via_reset_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the automatic inference of zones via MQTT via reset."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        "{ "
        '"name": "test", '
        '"state_topic": "test-topic", '
        '"json_attributes_topic": "attributes-topic" '
        "}",
    )

    hass.states.async_set(
        "zone.school",
        "zoning",
        {
            "latitude": 30.0,
            "longitude": -100.0,
            "radius": 100,
            "friendly_name": "School",
        },
    )

    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.test")
    assert state.attributes["source_type"] == "gps"

    assert state.state == STATE_UNKNOWN

    hass.config.latitude = 32.87336
    hass.config.longitude = -117.22743

    # test reset and gps attributes
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude":32.87336,"longitude": -117.22743, "gps_accuracy":1.5}',
    )
    async_fire_mqtt_message(hass, "test-topic", "None")

    state = hass.states.get("device_tracker.test")
    assert state.attributes["latitude"] == 32.87336
    assert state.attributes["longitude"] == -117.22743
    assert state.attributes["gps_accuracy"] == 1.5
    assert state.attributes["source_type"] == "gps"
    assert state.state == STATE_HOME

    # test manual state override
    async_fire_mqtt_message(hass, "test-topic", "Work")

    state = hass.states.get("device_tracker.test")
    assert state.state == "Work"

    # test reset
    async_fire_mqtt_message(hass, "test-topic", "None")

    state = hass.states.get("device_tracker.test")
    assert state.state == STATE_HOME

    # test reset inferring correct school area
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude":30.0,"longitude":-100.0,"gps_accuracy":1.5}',
    )

    state = hass.states.get("device_tracker.test")
    assert state.state == "School"


async def test_setting_device_tracker_location_via_abbr_reset_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of reset via abbreviated names and custom payloads via MQTT."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/device_tracker/bla/config",
        "{ "
        '"name": "test", '
        '"state_topic": "test-topic", '
        '"json_attributes_topic": "attributes-topic", '
        '"pl_rst": "reset" '
        "}",
    )

    await hass.async_block_till_done()

    state = hass.states.get("device_tracker.test")
    assert state.attributes["source_type"] == "gps"

    assert state.state == STATE_UNKNOWN

    hass.config.latitude = 32.87336
    hass.config.longitude = -117.22743

    # test custom reset payload and gps attributes
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude":32.87336,"longitude": -117.22743, "gps_accuracy":1.5}',
    )
    async_fire_mqtt_message(hass, "test-topic", "reset")

    state = hass.states.get("device_tracker.test")
    assert state.attributes["latitude"] == 32.87336
    assert state.attributes["longitude"] == -117.22743
    assert state.attributes["gps_accuracy"] == 1.5
    assert state.attributes["source_type"] == "gps"
    assert state.state == STATE_HOME

    # Override the GPS state via a direct state update
    async_fire_mqtt_message(hass, "test-topic", "office")
    state = hass.states.get("device_tracker.test")
    assert state.state == "office"

    # Test a GPS attributes update without a reset
    async_fire_mqtt_message(
        hass,
        "attributes-topic",
        '{"latitude":32.87336,"longitude": -117.22743, "gps_accuracy":1.5}',
    )

    state = hass.states.get("device_tracker.test")
    assert state.state == "office"

    # Reset the manual set location
    # This should calculate the location from GPS attributes
    async_fire_mqtt_message(hass, "test-topic", "reset")
    state = hass.states.get("device_tracker.test")
    assert state.attributes["latitude"] == 32.87336
    assert state.attributes["longitude"] == -117.22743
    assert state.attributes["gps_accuracy"] == 1.5
    assert state.attributes["source_type"] == "gps"
    assert state.state == STATE_HOME


async def test_setting_blocked_attribute_via_mqtt_json_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of attribute via MQTT with JSON payload."""
    await help_test_setting_blocked_attribute_via_mqtt_json_message(
        hass, mqtt_mock_entry, device_tracker.DOMAIN, DEFAULT_CONFIG, None
    )


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                device_tracker.DOMAIN: {"name": "jan", "state_topic": "/location/jan"}
            }
        }
    ],
)
async def test_setup_with_modern_schema(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setup using the modern schema."""
    await mqtt_mock_entry()
    dev_id = "jan"
    entity_id = f"{device_tracker.DOMAIN}.{dev_id}"
    assert hass.states.get(entity_id) is not None


async def test_reloadable(
    hass: HomeAssistant, mqtt_client_mock: MqttMockPahoClient
) -> None:
    """Test reloading the MQTT platform."""
    domain = device_tracker.DOMAIN
    config = DEFAULT_CONFIG
    await help_test_reloadable(hass, mqtt_client_mock, domain, config)


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            device_tracker.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "state_topic": "test-topic",
                    "availability_topic": "availability-topic",
                },
            ),
        )
    ],
)
@pytest.mark.parametrize(
    ("topic", "payload1", "payload2"),
    [
        ("test-topic", "home", "work"),
        ("availability-topic", "online", "offline"),
        ("json-attributes-topic", '{"attr1": "val1"}', '{"attr1": "val2"}'),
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


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            device_tracker.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "state_topic": "test-topic",
                    "value_template": "{{ value_json.some_var * 1 }}",
                },
            ),
        )
    ],
)
async def test_value_template_fails(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the rendering of MQTT value template fails."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, "test-topic", '{"some_var": null }')
    assert (
        "TypeError: unsupported operand type(s) for *:"
        " 'NoneType' and 'int' rendering template" in caplog.text
    )
