"""Tests for the Tasmota update platform."""

import asyncio
import copy
from datetime import timedelta
import json
import logging
from typing import Any
from unittest.mock import AsyncMock, call, patch

from aiogithubapi import GitHubConnectionException, GitHubRatelimitException
from freezegun.api import FrozenDateTimeFactory
from hatasmota.const import CONF_DEEP_SLEEP
from hatasmota.update import TasmotaUpdate
from hatasmota.utils import (
    config_get_state_online,
    get_topic_command_status,
    get_topic_stat_status,
    get_topic_tele_will,
)
import pytest
from pytest_homeassistant.common import async_fire_mqtt_message, async_fire_time_changed
from pytest_homeassistant.typing import MqttMockHAClient, WebSocketGenerator

from homeassistant.components.tasmota import discovery
from homeassistant.components.tasmota.const import DEFAULT_PREFIX, DOMAIN
from homeassistant.components.tasmota.coordinator import RETRY_AFTER_UPDATE_FAILURE
from homeassistant.components.update import DATA_COMPONENT, UpdateEntityStateAttribute
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import setup_tasmota_helper
from .test_common import (
    DEFAULT_CONFIG,
    NEWER_VERSION,
    OLDER_VERSION,
    mock_github_release,
)

# Official release builds have "release-" in their build tag since Tasmota 14.0.0
INSTALLED_VERSION = "14.4.0"
RELEASE_FIRMWARE = f"{INSTALLED_VERSION}(release-tasmota)"
DEVICE_CONFIG = DEFAULT_CONFIG | {"sw": INSTALLED_VERSION}


@pytest.fixture
def update_entity_mqtt_disabled() -> bool:
    """Let the update platform use MQTT in these tests."""
    return False


async def async_report_firmware(
    hass: HomeAssistant, config: dict[str, Any], version: str
) -> None:
    """Send a STATUS2 message with the firmware version a device runs."""
    async_fire_mqtt_message(
        hass,
        get_topic_stat_status(config, 2),
        json.dumps({"StatusFWR": {"Version": version}}),
    )
    await hass.async_block_till_done()


def get_update_entity_id(entity_registry: er.EntityRegistry, mac: str) -> str | None:
    """Return the entity ID of the update entity of a device."""
    return entity_registry.async_get_entity_id(
        Platform.UPDATE, DOMAIN, dr.format_mac(mac)
    )


@pytest.fixture
def mock_github_latest_release(
    request: pytest.FixtureRequest, mock_github_api: AsyncMock
) -> str:
    """Mock the GitHub release API to return a specific version."""
    tag_name: str = request.param
    mock_github_api.repos.releases.latest.return_value = AsyncMock(
        data=mock_github_release(
            tag_name.removeprefix("v"),
            body="""\
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./tools/logo/TASMOTA_FullLogo_Vector_White.svg">
  <img alt="Logo" src="./tools/logo/TASMOTA_FullLogo_Vector.svg" align="right" height="76">
</picture>

# RELEASE NOTES

...        """,
        )
    )
    return tag_name


@pytest.mark.parametrize(
    ("mock_github_latest_release", "expected_update_state"),
    [
        ("v" + OLDER_VERSION, STATE_OFF),
        ("v" + INSTALLED_VERSION, STATE_OFF),
        ("v" + NEWER_VERSION, STATE_ON),
    ],
    indirect=["mock_github_latest_release"],
)
async def test_device_update_entity(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    mock_github_latest_release: str,
    expected_update_state: str,
) -> None:
    """Test that an update entity is created and reports correct version state."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]

    async_fire_mqtt_message(
        hass,
        f"{DEFAULT_PREFIX}/{mac}/config",
        json.dumps(config),
    )
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, mac),
        hass.config_entries.async_entries("tasmota")[0].entry_id,
    )
    assert device_entry is not None
    assert device_entry.sw_version == INSTALLED_VERSION

    await async_report_firmware(hass, config, RELEASE_FIRMWARE)

    entity_id = get_update_entity_id(entity_registry, mac)
    assert entity_id is not None, "Update entity should exist for a release build"

    state = hass.states.get(entity_id)
    assert state is not None
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == INSTALLED_VERSION
    )
    assert state.attributes[
        UpdateEntityStateAttribute.LATEST_VERSION
    ] == mock_github_latest_release.removeprefix("v")
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL]
    assert state.state == expected_update_state

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": entity_id}
    )
    result = await client.receive_json()
    assert result["success"]
    release_notes = result["result"]["release_notes"]
    assert release_notes
    assert "<picture>" not in release_notes
    assert "# RELEASE NOTES" in release_notes


async def test_device_update_entity_without_release_notes(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test a release without a body has no release notes."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]
    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)

    entity_id = get_update_entity_id(entity_registry, mac)
    assert entity_id is not None

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": entity_id}
    )
    result = await client.receive_json()
    assert result["success"]
    assert result["result"]["release_notes"] is None


async def test_device_update_entity_rediscovered(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the update entity is recreated when a device is rediscovered."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]
    config_topic = f"{DEFAULT_PREFIX}/{mac}/config"

    async_fire_mqtt_message(hass, config_topic, json.dumps(config))
    await hass.async_block_till_done()
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)

    assert get_update_entity_id(entity_registry, mac) is not None

    # Empty config removes the device and its update entity
    async_fire_mqtt_message(hass, config_topic, "")
    await hass.async_block_till_done()

    assert get_update_entity_id(entity_registry, mac) is None

    # Rediscovery creates a new update entity
    async_fire_mqtt_message(hass, config_topic, json.dumps(config))
    await hass.async_block_till_done()
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)

    entity_id = get_update_entity_id(entity_registry, mac)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == INSTALLED_VERSION
    )
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == NEWER_VERSION


@pytest.fixture
def mock_github_latest_release_failure(
    request: pytest.FixtureRequest, mock_github_api: AsyncMock
) -> AsyncMock:
    """Mock the GitHub release API to fail or return an empty response."""
    latest = mock_github_api.repos.releases.latest
    for name, value in request.param.items():
        setattr(latest, name, value)
    return latest


@pytest.mark.parametrize(
    ("mock_github_latest_release_failure", "log_level"),
    [
        pytest.param(
            {"side_effect": GitHubConnectionException("Unable to connect")},
            logging.INFO,
            id="connection_error",
        ),
        pytest.param(
            {"side_effect": GitHubRatelimitException("Rate limit exceeded")},
            logging.ERROR,
            id="ratelimit_error",
        ),
        pytest.param(
            {"return_value": AsyncMock(data=None)}, logging.ERROR, id="empty_response"
        ),
    ],
    indirect=["mock_github_latest_release_failure"],
)
async def test_device_update_entity_github_failure(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_github_latest_release_failure: AsyncMock,
    log_level: int,
) -> None:
    """Test the update entity handles GitHub outages, rate limits and empty responses.

    An unreachable GitHub, like on an offline installation, is only logged at info.
    """
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]

    async_fire_mqtt_message(
        hass,
        f"{DEFAULT_PREFIX}/{mac}/config",
        json.dumps(config),
    )
    await hass.async_block_till_done()
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)

    entity_id = get_update_entity_id(entity_registry, mac)
    assert entity_id is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert [
        record.levelno
        for record in caplog.records
        if record.name == "homeassistant.components.tasmota.coordinator"
        and record.levelno >= logging.INFO
    ] == [log_level]

    # When the API recovers, the entity becomes available again
    mock_github_latest_release_failure.side_effect = None
    mock_github_latest_release_failure.return_value = AsyncMock(
        data=mock_github_release(NEWER_VERSION)
    )
    freezer.tick(timedelta(seconds=RETRY_AFTER_UPDATE_FAILURE + 10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == INSTALLED_VERSION
    )
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == NEWER_VERSION
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] == (
        f"https://github.com/arendst/Tasmota/releases/tag/v{NEWER_VERSION}"
    )


async def test_device_update_entity_refreshes_on_firmware_change(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the update entity reflects firmware changes reported by the device."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]
    config_topic = f"{DEFAULT_PREFIX}/{mac}/config"

    async_fire_mqtt_message(hass, config_topic, json.dumps(config))
    await hass.async_block_till_done()
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)

    entity_id = get_update_entity_id(entity_registry, mac)
    assert entity_id is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == INSTALLED_VERSION
    )

    # Device reports a newer firmware version over MQTT
    updated_config = copy.deepcopy(config)
    updated_config["sw"] = NEWER_VERSION
    async_fire_mqtt_message(hass, config_topic, json.dumps(updated_config))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == NEWER_VERSION
    )
    assert state.state == STATE_OFF


async def test_latest_release_fetched_only_with_update_entities(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    mock_github_api: AsyncMock,
) -> None:
    """Test the latest release is only fetched while there are update entities."""
    latest = mock_github_api.repos.releases.latest
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]
    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()
    await async_report_firmware(hass, config, f"{INSTALLED_VERSION}(tasmota)")
    await hass.async_block_till_done(wait_background_tasks=True)

    # A self-built firmware gets no update entity, so there is nothing to fetch for
    assert get_update_entity_id(entity_registry, mac) is None
    assert latest.await_count == 0

    # The first update entity fetches the latest release
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert get_update_entity_id(entity_registry, mac) is not None
    assert latest.await_count == 1

    # Another update entity uses the release already fetched
    config2 = copy.deepcopy(DEVICE_CONFIG)
    config2["mac"] = mac2 = "00000049A3BD"
    config2["t"] = "tasmota_49A3BD"
    async_fire_mqtt_message(
        hass, f"{DEFAULT_PREFIX}/{mac2}/config", json.dumps(config2)
    )
    await hass.async_block_till_done()
    await async_report_firmware(hass, config2, RELEASE_FIRMWARE)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert get_update_entity_id(entity_registry, mac2) is not None
    assert latest.await_count == 1

    # Once the last update entity is gone, a new one fetches again
    await async_report_firmware(hass, config, f"{INSTALLED_VERSION}(tasmota)")
    await async_report_firmware(hass, config2, f"{INSTALLED_VERSION}(tasmota)")
    assert get_update_entity_id(entity_registry, mac) is None
    assert get_update_entity_id(entity_registry, mac2) is None
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert get_update_entity_id(entity_registry, mac) is not None
    assert latest.await_count == 2


async def test_update_entity_not_blocked_by_slow_github_refresh(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    mock_github_api: AsyncMock,
) -> None:
    """Test the update entity is added while the latest release is still fetched."""
    refresh_started = asyncio.Event()
    refresh_proceed = asyncio.Event()

    async def slow_latest(*_args: object, **_kwargs: object) -> AsyncMock:
        refresh_started.set()
        await refresh_proceed.wait()
        return AsyncMock(data=mock_github_release(NEWER_VERSION))

    mock_github_api.repos.releases.latest.side_effect = slow_latest
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]
    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)
    await asyncio.wait_for(refresh_started.wait(), timeout=10)

    entity_id = get_update_entity_id(entity_registry, mac)
    assert entity_id is not None
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data.coordinator
    assert coordinator.data is None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == INSTALLED_VERSION
    )

    refresh_proceed.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == NEWER_VERSION


@pytest.mark.parametrize(
    ("firmware", "is_release"),
    [
        pytest.param(RELEASE_FIRMWARE, True, id="release"),
        pytest.param(
            f"{INSTALLED_VERSION}(release-solo1)single-core", True, id="release_solo1"
        ),
        pytest.param(f"{INSTALLED_VERSION}(tasmota)", False, id="self_built"),
        pytest.param(
            f"{INSTALLED_VERSION}(85cff52-tasmota32)", False, id="development"
        ),
        pytest.param(f"{INSTALLED_VERSION}(TasmoCompiler-esp32)", False, id="compiler"),
        pytest.param("unknown", False, id="unparsable"),
    ],
)
async def test_update_entity_only_for_release_builds(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    firmware: str,
    is_release: bool,
) -> None:
    """Test the update entity is only created for official release builds."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]

    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()

    # The build is not known before STATUS2 is received
    assert get_update_entity_id(entity_registry, mac) is None

    await async_report_firmware(hass, config, firmware)

    assert (get_update_entity_id(entity_registry, mac) is not None) is is_release


@pytest.mark.parametrize(
    "firmware",
    [
        pytest.param(f"{INSTALLED_VERSION}(tasmota)", id="self_built"),
        pytest.param("unknown", id="unparsable"),
    ],
)
async def test_update_entity_removed_when_build_changes(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    firmware: str,
) -> None:
    """Test the update entity is removed when the device leaves the release build."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]

    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)

    entity_id = get_update_entity_id(entity_registry, mac)
    assert entity_id is not None
    assert hass.states.get(entity_id) is not None

    await async_report_firmware(hass, config, firmware)

    assert get_update_entity_id(entity_registry, mac) is None
    assert hass.states.get(entity_id) is None

    # Back on a release build, the update entity is offered again
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)

    entity_id = get_update_entity_id(entity_registry, mac)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON


async def test_firmware_polled_when_device_comes_online(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test STATUS2 is polled when the device comes online."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]

    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()
    mqtt_mock.async_publish.reset_mock()

    async_fire_mqtt_message(
        hass, get_topic_tele_will(config), config_get_state_online(config)
    )
    # The poll is published from a debounce timer task
    for _ in range(3):
        await hass.async_block_till_done()

    mqtt_mock.async_publish.assert_any_call(
        get_topic_command_status(config), "2", 0, False, message_expiry_interval=None
    )

    await async_report_firmware(hass, config, RELEASE_FIRMWARE)
    assert get_update_entity_id(entity_registry, mac) is not None


async def test_firmware_polled_on_discovery_with_deep_sleep(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test STATUS2 is polled on each discovery of a device with deep sleep."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    config[CONF_DEEP_SLEEP] = 1
    mac = config["mac"]
    poll = (get_topic_command_status(config), "2", 0, False)

    for _ in range(2):
        mqtt_mock.async_publish.reset_mock()
        # A device with deep sleep sends its discovery message when it wakes up
        async_fire_mqtt_message(
            hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config)
        )
        # The poll is published from a debounce timer task
        for _ in range(3):
            await hass.async_block_till_done()

        mqtt_mock.async_publish.assert_any_call(*poll, message_expiry_interval=None)

    await async_report_firmware(hass, config, RELEASE_FIRMWARE)
    assert get_update_entity_id(entity_registry, mac) is not None


async def test_firmware_tracking_follows_topic_change(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test STATUS2 is followed on the new topic after a discovery update."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]

    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()

    new_config = copy.deepcopy(config)
    new_config["t"] = "tasmota_new_topic"
    async_fire_mqtt_message(
        hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(new_config)
    )
    await hass.async_block_till_done()

    # The old topic is no longer followed
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)
    assert get_update_entity_id(entity_registry, mac) is None

    await async_report_firmware(hass, new_config, RELEASE_FIRMWARE)
    assert get_update_entity_id(entity_registry, mac) is not None


async def test_firmware_polled_on_discovery_after_deep_sleep_enabled(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Test a device is polled on discovery, not when online, once deep sleep is on."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]
    poll = call(
        get_topic_command_status(config), "2", 0, False, message_expiry_interval=None
    )

    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()

    config[CONF_DEEP_SLEEP] = 1
    mqtt_mock.async_publish.reset_mock()
    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    # The poll is published from a debounce timer task
    for _ in range(3):
        await hass.async_block_till_done()
    assert poll in mqtt_mock.async_publish.call_args_list

    # The availability topic is no longer followed
    mqtt_mock.async_publish.reset_mock()
    async_fire_mqtt_message(
        hass, get_topic_tele_will(config), config_get_state_online(config)
    )
    for _ in range(3):
        await hass.async_block_till_done()
    assert poll not in mqtt_mock.async_publish.call_args_list


async def test_firmware_tracking_stopped_when_device_removed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Test the STATUS2 subscription is dropped when the device is removed."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]

    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()

    with patch.object(TasmotaUpdate, "unsubscribe_topics") as unsubscribe_topics:
        async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", "")
        await hass.async_block_till_done()

    unsubscribe_topics.assert_awaited_once()


async def test_firmware_tracking_stopped_on_unload(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Test the STATUS2 subscriptions are dropped when the config entry is unloaded."""
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]

    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    with patch.object(TasmotaUpdate, "unsubscribe_topics") as unsubscribe_topics:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    unsubscribe_topics.assert_awaited_once()


async def test_firmware_ignored_during_unload(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a STATUS2 received while unloading does not re-add the update entity.

    The platforms are unloaded before discovery is stopped, the STATUS2
    subscriptions are only dropped after that.
    """
    await setup_tasmota_helper(hass)

    config = copy.deepcopy(DEVICE_CONFIG)
    mac = config["mac"]

    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{mac}/config", json.dumps(config))
    await hass.async_block_till_done()
    await async_report_firmware(hass, config, RELEASE_FIRMWARE)

    entity_id = get_update_entity_id(entity_registry, mac)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON

    async_stop = discovery.async_stop

    async def async_stop_after_status2(hass: HomeAssistant) -> None:
        await async_report_firmware(hass, config, RELEASE_FIRMWARE)
        await async_stop(hass)

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    with patch.object(discovery, "async_stop", side_effect=async_stop_after_status2):
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert hass.data[DATA_COMPONENT].get_entity(entity_id) is None
