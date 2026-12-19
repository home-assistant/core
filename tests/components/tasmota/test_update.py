"""Tests for the Tasmota update platform."""

import asyncio
from collections.abc import Callable
import copy
from datetime import timedelta
import json
import logging
from typing import Any
from unittest.mock import AsyncMock, call, patch

from aiogithubapi import GitHubConnectionException, GitHubRatelimitException
from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
from hatasmota.const import CONF_DEEP_SLEEP
from hatasmota.update import TasmotaUpdate
from hatasmota.utils import (
    config_get_state_online,
    get_topic_command,
    get_topic_command_status,
    get_topic_stat,
    get_topic_stat_status,
    get_topic_tele,
    get_topic_tele_will,
)
import pytest
from pytest_homeassistant.common import async_fire_mqtt_message, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant.typing import MqttMockHAClient, WebSocketGenerator

from homeassistant.components.tasmota import discovery
from homeassistant.components.tasmota.const import DEFAULT_PREFIX, DOMAIN
from homeassistant.components.tasmota.coordinator import RETRY_AFTER_UPDATE_FAILURE
from homeassistant.components.tasmota.update import INSTALL_TIMEOUT
from homeassistant.components.update import (
    DATA_COMPONENT,
    DOMAIN as UPDATE_DOMAIN,
    UpdateEntityFeature,
    UpdateEntityStateAttribute,
    UpdateService,
)
from homeassistant.const import (
    ATTR_SUPPORTED_FEATURES,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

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
        pytest.param("13.4.0(safeboot)", False, id="unmarked_safeboot"),
        # Intermediate images only keep an existing update entity
        pytest.param(f"{INSTALLED_VERSION}(release-minimal)", False, id="minimal"),
        pytest.param(
            f"{INSTALLED_VERSION}(release-safeboot)", False, id="release_safeboot"
        ),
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


# Firmware install tests
DEVICE_TOPIC = DEFAULT_CONFIG["t"]
ESP8266_OTA_URL = "http://ota.tasmota.com/tasmota/release/tasmota.bin.gz"
SOLO1_OTA_URL = "http://ota.tasmota.com/tasmota32/release/tasmota32solo1.bin"
CUSTOM_OTA_URL = "http://192.168.15.2/tasmota.bin.gz"


def _status2(version: str, hardware: str) -> str:
    """Return a STATUS2 payload."""
    return json.dumps(
        {
            "StatusFWR": {
                "Version": version,
                "BuildDateTime": "2026-10-16T07:42:00",
                "Core": "2_7_8",
                "SDK": "2.2.2-dev(38a443e)",
                "CpuFrequency": 80,
                "Hardware": hardware,
                "CR": "377/699",
            }
        }
    )


class FakeTasmota:
    """Answer the commands of the update entity like a Tasmota device does.

    The topics follow the device's discovery config, which tests may change.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        mqtt_mock: MqttMockHAClient,
        config: dict[str, Any],
        *,
        version: str = RELEASE_FIRMWARE,
        hardware: str = "ESP8266EX",
        ota_url: str = CUSTOM_OTA_URL,
        default_ota_url: str = ESP8266_OTA_URL,
        mqtt_response: bool = False,
        status_unknown: bool = False,
    ) -> None:
        """Initialize.

        With mqtt_response, command results go to stat/<COMMAND> like with
        SetOption4 instead of stat/RESULT.
        """
        self.hass = hass
        self.config = config
        self.version = version
        self.hardware = hardware
        self.ota_url = ota_url
        self.default_ota_url = default_ota_url
        self.mqtt_response = mqtt_response
        # OtaUrl payloads the device does not answer
        self.ignore_ota_url: set[str] = set()
        # tasmota-minimal doesn't know the Status command
        self.status_unknown = status_unknown
        self.upgrade_url: str | None = None
        # Commands whose publishing fails, e.g. MQTT disconnected
        self.fail_publish: set[tuple[str, str]] = set()
        self.on_upgrade: Callable[[], None] | None = None
        # Called with the OtaUrl payload before the device answers it
        self.on_ota_url: Callable[[str], None] | None = None
        self.published: list[tuple[str, str]] = []
        mqtt_mock.async_publish.side_effect = self._async_publish

    @property
    def cmnd(self) -> str:
        """Return the command topic."""
        return get_topic_command(self.config)

    @property
    def commands(self) -> list[tuple[str, str]]:
        """Return the commands sent to the device, except STATUS polls."""
        return [
            (topic.removeprefix(self.cmnd), payload)
            for topic, payload in self.published
            if topic.startswith(self.cmnd) and topic != f"{self.cmnd}STATUS"
        ]

    async def _async_publish(
        self, topic: str, payload: str, qos: int, retain: bool, **kwargs: Any
    ) -> None:
        """Record a published message and answer it."""
        if (topic.removeprefix(self.cmnd), payload) in self.fail_publish:
            raise HomeAssistantError("Cannot publish to MQTT")
        self.published.append((topic, payload))
        if topic == f"{self.cmnd}STATUS" and payload == "2":
            if self.status_unknown:
                self.fire(
                    "stat/RESULT",
                    json.dumps({"Command": "Unknown", "Input": "STATUS 2"}),
                )
                return
            self.fire("stat/STATUS2", _status2(self.version, self.hardware))
        elif topic == f"{self.cmnd}OtaUrl":
            if self.on_ota_url:
                self.on_ota_url(payload)
            if payload in self.ignore_ota_url:
                return
            if payload == "1":
                self.ota_url = self.default_ota_url
            elif payload:
                self.ota_url = payload
            self.respond("OtaUrl", self.ota_url)
        elif topic == f"{self.cmnd}Upgrade" and payload == "1":
            url = self.upgrade_url or self.ota_url
            self.respond("Upgrade", f"Version {self.version.split('(')[0]} from {url}")
            if self.on_upgrade:
                self.on_upgrade()

    def respond(self, command: str, value: str) -> None:
        """Publish a command result."""
        subtopic = f"stat/{command.upper()}" if self.mqtt_response else "stat/RESULT"
        self.fire(subtopic, json.dumps({command: value}))

    def fire(self, subtopic: str, payload: str, retain: bool = False) -> None:
        """Publish a message from the device, e.g. on "stat/RESULT"."""
        prefix, name = subtopic.split("/")
        base = (
            get_topic_stat(self.config)
            if prefix == "stat"
            else get_topic_tele(self.config)
        )
        async_fire_mqtt_message(self.hass, f"{base}{name}", payload, retain=retain)

    def info1(self, retain: bool = False) -> None:
        """Publish INFO1, which Tasmota sends once after it has booted."""
        info = {
            "Info1": {
                "Module": "Sonoff Basic",
                "Version": self.version,
                "FallbackTopic": "cmnd/DVES_49A3BC_fb/",
                "GroupTopic": "cmnd/tasmotas/",
            }
        }
        self.fire("tele/INFO1", json.dumps(info), retain=retain)

    def restart(self, version: str | None = None) -> None:
        """Boot the device, with new firmware if version is given."""
        if version is not None:
            self.version = version
        self.fire("tele/LWT", "Online")
        self.info1()


async def _setup_device(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    config_update: dict[str, Any] | None = None,
    **fake_kwargs: Any,
) -> tuple[str, FakeTasmota, dict[str, Any]]:
    """Set up Tasmota with one device online and return its update entity and fake."""
    await setup_tasmota_helper(hass)
    config = copy.deepcopy(DEVICE_CONFIG) | (config_update or {})
    fake = FakeTasmota(hass, mqtt_mock, config, **fake_kwargs)
    _discover(hass, config)
    await hass.async_block_till_done()
    # Home Assistant starts while the device is online: the device doesn't boot,
    # the retained LWT message triggers the STATUS2 poll
    fake.fire("tele/LWT", "Online", retain=True)
    await _settle(hass)
    await hass.async_block_till_done()
    entity_id = get_update_entity_id(entity_registry, config["mac"])
    assert entity_id is not None
    return entity_id, fake, config


def _discover(hass: HomeAssistant, config: dict[str, Any]) -> None:
    """Publish the discovery message of a device."""
    async_fire_mqtt_message(
        hass, f"{DEFAULT_PREFIX}/{config['mac']}/config", json.dumps(config)
    )


def _features(hass: HomeAssistant, entity_id: str) -> UpdateEntityFeature:
    """Return the supported features of the entity."""
    state = hass.states.get(entity_id)
    assert state is not None
    return UpdateEntityFeature(state.attributes[ATTR_SUPPORTED_FEATURES])


def _in_progress(hass: HomeAssistant, entity_id: str) -> bool:
    """Return the in_progress attribute of the entity."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state.attributes[UpdateEntityStateAttribute.IN_PROGRESS]


async def _install(hass: HomeAssistant, entity_id: str) -> None:
    """Call the install action."""
    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )


def _start_install(hass: HomeAssistant, entity_id: str) -> asyncio.Task[None]:
    """Start the install action without waiting for it."""
    return hass.async_create_background_task(_install(hass, entity_id), "install")


async def _settle(hass: HomeAssistant) -> None:
    """Let pending callbacks run without waiting for a running install."""
    for _ in range(10):
        await asyncio.sleep(0)


async def _restart(hass: HomeAssistant, fake: FakeTasmota) -> None:
    """Boot the device and wait for the STATUS2 poll this triggers."""
    fake.restart()
    await _settle(hass)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("version", "hardware", "install_supported"),
    [
        (f"{INSTALLED_VERSION}(release-tasmota)", "ESP8266EX", True),
        (f"{INSTALLED_VERSION}(release-sensors)", "ESP8285N08", True),
        (f"{INSTALLED_VERSION}(release-tasmota32)", "ESP32-C3", True),
        (f"{INSTALLED_VERSION}(release-tasmota32)", "ESP8685", True),
        (f"{INSTALLED_VERSION}(release-solo1)single-core", "ESP32-S0WD", True),
        ("14.0.0(release-lvgl-haspmota)", "ESP32-S3", True),
        (f"{INSTALLED_VERSION}(release-tasmota)", "ESP32-D0WD-V3", False),
    ],
)
async def test_install_supported(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    version: str,
    hardware: str,
    install_supported: bool,
) -> None:
    """Test install is only offered for images which can be upgraded over the air."""
    entity_id, fake, _ = await _setup_device(
        hass, mqtt_mock, entity_registry, version=version, hardware=hardware
    )
    assert hass.states.get(entity_id).state == STATE_ON
    assert (UpdateEntityFeature.INSTALL in _features(hass, entity_id)) is (
        install_supported
    )
    assert UpdateEntityFeature.RELEASE_NOTES in _features(hass, entity_id)
    # The entity reports in_progress itself
    assert UpdateEntityFeature.PROGRESS in _features(hass, entity_id)
    assert fake.commands == []


async def test_install_feature_follows_firmware(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test install is only offered while the firmware can be upgraded."""
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    # The device is upgraded without Home Assistant, the intermediate images
    # can be upgraded as well
    for version in (f"{INSTALLED_VERSION}(release-minimal)", "13.4.0(safeboot)"):
        fake.fire("stat/STATUS2", _status2(version, "ESP8266EX"))
        await hass.async_block_till_done()
        assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    # A release image this integration doesn't know the OTA URL of
    fake.fire("stat/STATUS2", _status2(RELEASE_FIRMWARE, "ESP32-D0WD-V3"))
    await hass.async_block_till_done()
    assert UpdateEntityFeature.INSTALL not in _features(hass, entity_id)

    # A boot announcement updates the firmware details too
    fake.version = "13.4.0(safeboot)"
    fake.info1()
    await hass.async_block_till_done()
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    # Messages without firmware details are ignored
    fake.fire("tele/INFO1", json.dumps({"Info2": {}}))
    fake.fire("stat/RESULT", "not json")
    fake.fire("stat/RESULT", '["OtaUrl"]')
    await hass.async_block_till_done()
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)


async def test_install_not_offered_with_deep_sleep(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test install is not offered for a device with deep sleep."""
    entity_id, fake, _ = await _setup_device(
        hass, mqtt_mock, entity_registry, config_update={CONF_DEEP_SLEEP: 1}
    )

    assert UpdateEntityFeature.INSTALL not in _features(hass, entity_id)
    update_entity = hass.data[DATA_COMPONENT].get_entity(entity_id)
    with pytest.raises(ServiceValidationError) as exc_info:
        await update_entity.async_install(None, False)
    assert exc_info.value.translation_key == "install_not_supported"
    assert fake.commands == []


@pytest.mark.parametrize(
    ("version", "hardware", "default_ota_url", "mqtt_response"),
    [
        (f"{INSTALLED_VERSION}(release-tasmota)", "ESP8266EX", ESP8266_OTA_URL, False),
        (f"{INSTALLED_VERSION}(release-tasmota)", "ESP8266EX", ESP8266_OTA_URL, True),
        (
            f"{INSTALLED_VERSION}(release-tasmota)",
            "ESP8266EX",
            "http://ota.tasmota.com/tasmota/release/tasmota-DE.bin.gz",
            False,
        ),
        (
            f"{INSTALLED_VERSION}(release-solo1)single-core",
            "ESP32-S0WD",
            SOLO1_OTA_URL,
            False,
        ),
        (
            f"{INSTALLED_VERSION}(release-tasmota32)",
            "ESP32-C3",
            "http://ota.tasmota.com/tasmota32/release/tasmota32c3.bin",
            False,
        ),
    ],
)
async def test_install(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    version: str,
    hardware: str,
    default_ota_url: str,
    mqtt_response: bool,
) -> None:
    """Test the device installs the image of its own variant."""
    aioclient_mock.head(default_ota_url, status=200)
    entity_id, fake, config = await _setup_device(
        hass,
        mqtt_mock,
        entity_registry,
        version=version,
        hardware=hardware,
        default_ota_url=default_ota_url,
        mqtt_response=mqtt_response,
    )
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    in_progress: list[bool] = []

    def upgrade() -> None:
        in_progress.append(_in_progress(hass, entity_id))
        fake.fire("stat/UPGRADE", json.dumps({"Upgrade": "Successful. Restarting"}))
        fake.restart(version.replace(INSTALLED_VERSION, NEWER_VERSION))
        config["sw"] = NEWER_VERSION
        _discover(hass, config)

    fake.on_upgrade = upgrade
    await _install(hass, entity_id)
    await hass.async_block_till_done()

    assert fake.commands == [("OtaUrl", ""), ("OtaUrl", "1"), ("Upgrade", "1")]
    assert not [topic for topic, _ in fake.published if "tasmotas" in topic]
    assert aioclient_mock.mock_calls[-1][0] == "HEAD"
    assert str(aioclient_mock.mock_calls[-1][1]) == default_ota_url
    assert in_progress == [True]
    state = hass.states.get(entity_id)
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == NEWER_VERSION
    )
    assert state.state == STATE_OFF
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)


async def test_install_finished_by_device_registry(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the install finishes when the device registry reports a new version."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)

    def upgrade() -> None:
        config["sw"] = NEWER_VERSION
        _discover(hass, config)

    fake.on_upgrade = upgrade
    await _install(hass, entity_id)

    assert hass.states.get(entity_id).attributes[
        UpdateEntityStateAttribute.INSTALLED_VERSION
    ] == (NEWER_VERSION)


@pytest.mark.parametrize(
    ("hardware", "default_ota_url", "intermediate_versions"),
    [
        # ESP8266 with too little flash: tasmota-minimal of the new release
        (
            "ESP8266EX",
            ESP8266_OTA_URL,
            [f"{NEWER_VERSION}(release-minimal)"],
        ),
        # ESP32 with a single OTA partition: safeboot from the factory flash,
        # which can have any version. It's only marked as release since 14.0.0.
        (
            "ESP32-S0WD",
            SOLO1_OTA_URL,
            [
                "13.4.0(safeboot)",
                "14.1.0(release-safeboot)",
                f"{INSTALLED_VERSION}(release-safeboot)",
            ],
        ),
    ],
)
async def test_install_intermediate_image(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    hardware: str,
    default_ota_url: str,
    intermediate_versions: list[str],
) -> None:
    """Test a minimal or safeboot image during the device's upgrade is no result."""
    image = "solo1" if hardware.startswith("ESP32") else "tasmota"
    aioclient_mock.head(default_ota_url, status=200)
    entity_id, fake, _ = await _setup_device(
        hass,
        mqtt_mock,
        entity_registry,
        version=f"{INSTALLED_VERSION}(release-{image})",
        hardware=hardware,
        default_ota_url=default_ota_url,
    )

    task = _start_install(hass, entity_id)
    await _settle(hass)
    assert fake.commands[-1] == ("Upgrade", "1")

    for intermediate_version in intermediate_versions:
        # Booted into the intermediate image, which answers the STATUS2 poll
        fake.restart(intermediate_version)
        await _settle(hass)
        assert not task.done()
        assert _in_progress(hass, entity_id) is True
        assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    fake.restart(f"{NEWER_VERSION}(release-{image})")
    await task
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)
    # The device registry shows the new version before discovery confirms it
    assert hass.states.get(entity_id).attributes[
        UpdateEntityStateAttribute.INSTALLED_VERSION
    ] == (NEWER_VERSION)


async def test_install_same_version_after_restart(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test an error when the device boots with the same version."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)

    task = _start_install(hass, entity_id)
    await _settle(hass)
    # Neither a MQTT reconnect (LWT, STATUS2 with the old version) nor a
    # retained INFO1 is a restart
    fake.fire("tele/LWT", "Online")
    fake.fire("tele/LWT", "Online", retain=True)
    fake.fire("stat/STATUS2", _status2(fake.version, fake.hardware))
    fake.info1(retain=True)
    await _settle(hass)
    assert not task.done()

    fake.restart()
    with pytest.raises(HomeAssistantError) as exc_info:
        await task
    assert exc_info.value.translation_key == "same_version"
    assert exc_info.value.translation_placeholders == {"version": INSTALLED_VERSION}
    assert _in_progress(hass, entity_id) is False
    # The OtaUrl the device had is restored
    assert fake.commands[-1] == ("OtaUrl", CUSTOM_OTA_URL)
    assert fake.ota_url == CUSTOM_OTA_URL


async def test_install_timeout(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an error when the device does not come back with a new version."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)

    task = _start_install(hass, entity_id)
    await _settle(hass)
    assert _in_progress(hass, entity_id) is True
    fake.fire("tele/LWT", "Offline")
    await _settle(hass)
    # The entity's availability does not follow the device during the update
    assert hass.states.get(entity_id).state == STATE_ON

    freezer.tick(INSTALL_TIMEOUT)
    async_fire_time_changed(hass)
    with pytest.raises(HomeAssistantError) as exc_info:
        await task
    assert exc_info.value.translation_key == "install_timeout"
    assert exc_info.value.translation_placeholders == {"minutes": "10"}
    assert _in_progress(hass, entity_id) is False


async def test_install_failed_in_intermediate_image(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test an upgrade which failed in the intermediate image can be retried."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)

    task = _start_install(hass, entity_id)
    await _settle(hass)
    fake.restart(f"{NEWER_VERSION}(release-minimal)")
    await _settle(hass)
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    fake.fire("stat/UPGRADE", json.dumps({"Upgrade": "Failed Stream Read Timeout"}))
    with pytest.raises(HomeAssistantError) as exc_info:
        await task
    assert exc_info.value.translation_key == "upgrade_failed"
    assert _in_progress(hass, entity_id) is False
    # The device needs the OtaUrl of the complete image to finish its upgrade
    assert fake.commands[-1] == ("Upgrade", "1")
    assert fake.ota_url == ESP8266_OTA_URL
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    # The retry neither resets the OtaUrl, which would select tasmota-minimal,
    # nor restores the previous one if it fails
    fake.published.clear()
    fake.on_upgrade = lambda: fake.fire(
        "stat/UPGRADE", json.dumps({"Upgrade": "Failed Stream Read Timeout"})
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "upgrade_failed"
    assert fake.commands == [("OtaUrl", ""), ("Upgrade", "1")]

    fake.published.clear()
    fake.on_upgrade = None
    task = _start_install(hass, entity_id)
    await _settle(hass)
    assert fake.commands == [("OtaUrl", ""), ("Upgrade", "1")]
    # The version of tasmota-minimal is no result
    fake.restart(f"{NEWER_VERSION}(release-minimal)")
    await _settle(hass)
    assert not task.done()
    fake.restart(f"{NEWER_VERSION}(release-tasmota)")
    await task
    assert hass.states.get(entity_id).state == STATE_OFF
    assert aioclient_mock.call_count == 3


@pytest.mark.parametrize(
    ("version", "hardware", "ota_url"),
    [
        # tasmota-minimal doesn't answer STATUS 2
        (f"{NEWER_VERSION}(release-minimal)", None, ESP8266_OTA_URL),
        ("13.4.0(safeboot)single-core", "ESP32-S0WD", SOLO1_OTA_URL),
        (f"{NEWER_VERSION}(release-safeboot)", "ESP32-C3", SOLO1_OTA_URL),
    ],
)
async def test_install_retried_after_restart(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    version: str,
    hardware: str | None,
    ota_url: str,
) -> None:
    """Test a device left in an intermediate image after a restart of Home Assistant."""
    aioclient_mock.head(ota_url, status=200)
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # A failed upgrade left the device in the intermediate image
    fake.version = version
    fake.ota_url = ota_url
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    _discover(hass, config)
    await hass.async_block_till_done()
    if hardware is None:
        fake.status_unknown = True
    else:
        fake.hardware = hardware
    fake.fire("tele/LWT", "Online", retain=True)
    await _settle(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_ON
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    fake.published.clear()
    task = _start_install(hass, entity_id)
    await _settle(hass)
    assert fake.commands == [("OtaUrl", ""), ("Upgrade", "1")]
    image = "tasmota" if hardware is None else "solo1"
    fake.restart(f"{NEWER_VERSION}(release-{image})")
    await task
    assert hass.states.get(entity_id).attributes[
        UpdateEntityStateAttribute.INSTALLED_VERSION
    ] == (NEWER_VERSION)


@pytest.mark.parametrize(
    ("version", "hardware", "ota_url"),
    [
        # tasmota-minimal reports its version only after a restart
        (f"{NEWER_VERSION}(release-minimal)", None, ESP8266_OTA_URL),
        (f"{NEWER_VERSION}(release-safeboot)", "ESP32-C3", SOLO1_OTA_URL),
    ],
)
async def test_install_intermediate_without_previous_version(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    version: str,
    hardware: str | None,
    ota_url: str,
) -> None:
    """Test a retry from an intermediate image when the previous version is unknown."""
    aioclient_mock.head(ota_url, status=200)
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    fake.version = version
    fake.ota_url = ota_url
    if hardware is None:
        fake.status_unknown = True
    else:
        fake.hardware = hardware
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    _discover(hass, config)
    await hass.async_block_till_done()
    fake.fire("tele/LWT", "Online", retain=True)
    await _settle(hass)
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, config["mac"]), entry.entry_id
    )
    assert device is not None
    device_registry.async_update_device(device.id, sw_version=None)
    await hass.async_block_till_done()

    # The intermediate image has the new version, a successful upgrade would
    # look like the same version
    await _restart(hass, fake)
    fake.fire("tele/LWT", "Online", retain=True)
    await _settle(hass)
    await hass.async_block_till_done()
    update_entity = hass.data[DATA_COMPONENT].get_entity(entity_id)
    with pytest.raises(ServiceValidationError) as exc_info:
        await update_entity.async_install(None, False)
    assert exc_info.value.translation_key == "install_not_supported"
    assert fake.commands == []

    # With the previous version known again the retry works, tasmota-minimal
    # keeps the version reported by INFO1 after the STATUS2 poll
    device_registry.async_update_device(device.id, sw_version=INSTALLED_VERSION)
    await hass.async_block_till_done()
    task = _start_install(hass, entity_id)
    await _settle(hass)
    assert fake.commands == [("OtaUrl", ""), ("Upgrade", "1")]
    image = "tasmota" if hardware is None else "solo1"
    fake.restart(f"{NEWER_VERSION}(release-{image})")
    await task
    assert hass.states.get(entity_id).attributes[
        UpdateEntityStateAttribute.INSTALLED_VERSION
    ] == (NEWER_VERSION)


async def test_no_update_entity_for_unknown_intermediate_image(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test no update entity for a device seen first in an intermediate image."""
    await setup_tasmota_helper(hass)
    config = copy.deepcopy(DEVICE_CONFIG)
    fake = FakeTasmota(hass, mqtt_mock, config, status_unknown=True)
    _discover(hass, config)
    await hass.async_block_till_done()

    # The previous firmware is unknown, it may be self-built
    for version in (f"{INSTALLED_VERSION}(release-minimal)", "13.4.0(safeboot)"):
        fake.restart(version)
        await _settle(hass)
        await hass.async_block_till_done()
        assert get_update_entity_id(entity_registry, config["mac"]) is None


@pytest.mark.parametrize(
    ("version", "hardware", "ota_url"),
    [
        (f"{NEWER_VERSION}(release-minimal)", "ESP8266EX", CUSTOM_OTA_URL),
        # The image of a variant for another chip family
        (f"{NEWER_VERSION}(release-minimal)", "ESP8266EX", SOLO1_OTA_URL),
        (
            "13.4.0(safeboot)",
            "ESP32-D0WD-V3",
            "http://ota.tasmota.com/tasmota32/release/tasmota32-safeboot.bin",
        ),
        # The chip family of safeboot is unknown
        ("13.4.0(safeboot)", "ESP99", SOLO1_OTA_URL),
    ],
)
async def test_install_retry_unexpected_ota_url(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    version: str,
    hardware: str,
    ota_url: str,
) -> None:
    """Test no retry if the OtaUrl of the intermediate image is not official."""
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)
    fake.version, fake.hardware, fake.ota_url = version, hardware, ota_url
    await _restart(hass, fake)
    fake.published.clear()

    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "intermediate_ota_url"
    assert exc_info.value.translation_placeholders == {"url": ota_url}
    assert fake.commands == [("OtaUrl", "")]
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    "message",
    ["Failed Not Enough Space", f"1 or >{INSTALLED_VERSION} to upgrade"],
)
async def test_install_upgrade_failed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    message: str,
) -> None:
    """Test an error when the device reports a failed upgrade."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)
    # Upgrade results outside of an install are ignored
    fake.fire("stat/UPGRADE", json.dumps({"Upgrade": message}))
    await hass.async_block_till_done()

    fake.on_upgrade = lambda: fake.fire(
        "stat/UPGRADE", json.dumps({"Upgrade": message})
    )
    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "upgrade_failed"
    assert exc_info.value.translation_placeholders == {"message": message}
    assert fake.commands == [
        ("OtaUrl", ""),
        ("OtaUrl", "1"),
        ("Upgrade", "1"),
        ("OtaUrl", CUSTOM_OTA_URL),
    ]


async def test_install_upgrade_url_mismatch(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test an error when the device downloads from another URL than checked."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)
    # A removed device stays in the discovery data, without config
    other = {**config, "mac": "00000049A3BD", "t": "other_plug"}
    _discover(hass, other)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, f"{DEFAULT_PREFIX}/{other['mac']}/config", "")
    await hass.async_block_till_done()
    fake.upgrade_url = CUSTOM_OTA_URL

    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "upgrade_url_mismatch"
    assert exc_info.value.translation_placeholders == {"url": CUSTOM_OTA_URL}


@pytest.mark.parametrize(
    ("ignored", "commands"),
    [
        # No answer at all, the OtaUrl of the device is unknown
        ({"", "1"}, [("OtaUrl", "")]),
        # No answer to OtaUrl 1, which the device may still have acted on
        ({"1"}, [("OtaUrl", ""), ("OtaUrl", "1"), ("OtaUrl", CUSTOM_OTA_URL)]),
    ],
)
async def test_install_no_ota_url_response(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    ignored: set[str],
    commands: list[tuple[str, str]],
) -> None:
    """Test an error when the device does not answer OtaUrl."""
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)
    fake.ignore_ota_url = ignored

    with (
        patch("homeassistant.components.tasmota.update.COMMAND_TIMEOUT", 0.01),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "no_response"
    assert fake.commands == commands


@pytest.mark.parametrize(
    ("ota_url", "default_ota_url"),
    [
        # Typo in the OTA_URL of the official tasmota-AD build
        (CUSTOM_OTA_URL, "http://ota.tasmota.com/tasmota/release/tasmot-AD.bin.gz"),
        # ESP32 image for an ESP8266
        (CUSTOM_OTA_URL, "http://ota.tasmota.com/tasmota32/release/tasmota32.bin"),
        # Image of another variant
        (
            CUSTOM_OTA_URL,
            "http://ota.tasmota.com/tasmota/release/tasmota-sensors.bin.gz",
        ),
        (CUSTOM_OTA_URL, "http://example.com/tasmota/release/tasmota.bin.gz"),
        ("", "http://example.com/tasmota/release/tasmota.bin.gz"),
    ],
)
async def test_install_unexpected_ota_url(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    ota_url: str,
    default_ota_url: str,
) -> None:
    """Test no upgrade when the device's default OtaUrl is not an official image."""
    entity_id, fake, _ = await _setup_device(
        hass,
        mqtt_mock,
        entity_registry,
        ota_url=ota_url,
        default_ota_url=default_ota_url,
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "unexpected_ota_url"
    assert exc_info.value.translation_placeholders == {"url": default_ota_url}
    restore = [("OtaUrl", ota_url)] if ota_url else []
    assert fake.commands == [("OtaUrl", ""), ("OtaUrl", "1"), *restore]
    assert fake.ota_url == (ota_url or default_ota_url)
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    ("head_kwargs", "translation_key", "error"),
    [
        ({"status": 404}, "firmware_not_available", None),
        ({"status": 302}, "firmware_not_available", None),
        ({"exc": ClientError("Connection reset")}, "download_check_failed", None),
        ({"exc": TimeoutError()}, "download_check_failed", "TimeoutError"),
    ],
)
async def test_install_firmware_not_downloadable(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    head_kwargs: dict[str, Any],
    translation_key: str,
    error: str | None,
) -> None:
    """Test no upgrade when the image can't be downloaded from ota.tasmota.com."""
    aioclient_mock.head(ESP8266_OTA_URL, **head_kwargs)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)

    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders["url"] == ESP8266_OTA_URL
    if error:
        assert exc_info.value.translation_placeholders["error"] == error
    assert fake.commands == [
        ("OtaUrl", ""),
        ("OtaUrl", "1"),
        ("OtaUrl", CUSTOM_OTA_URL),
    ]


async def test_install_restore_ota_url_fails(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the install error is raised when restoring OtaUrl fails."""
    aioclient_mock.head(ESP8266_OTA_URL, status=404)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)
    fake.ignore_ota_url = {CUSTOM_OTA_URL}

    with (
        patch("homeassistant.components.tasmota.update.COMMAND_TIMEOUT", 0.01),
        caplog.at_level(logging.WARNING),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "firmware_not_available"
    assert f"could not restore OtaUrl {CUSTOM_OTA_URL}" in caplog.text


async def test_install_device_offline(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test no commands are sent to an offline device."""
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)
    fake.fire("tele/LWT", "Offline")
    await hass.async_block_till_done()

    # The entity stays available, its availability follows the release lookup
    assert hass.states.get(entity_id).state == STATE_ON
    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "device_offline"
    assert fake.commands == []


async def test_install_topic_shared(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test no commands are sent to a topic another device uses as well."""
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    other = copy.deepcopy(config)
    other["mac"] = "00000049A3BD"
    _discover(hass, other)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(
        DOMAIN, f"topic_duplicated_{DEVICE_TOPIC}/cmnd/"
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "topic_duplicated"
    assert fake.commands == []


async def test_install_interrupted_by_unload(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test unloading aborts a running install and reloading restores the entity."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)

    task = _start_install(hass, entity_id)
    await _settle(hass)
    assert fake.commands[-1] == ("Upgrade", "1")

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError) as exc_info:
        await task
    assert exc_info.value.translation_key == "install_interrupted"
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # After a reload the entity polls the firmware details again
    fake.published.clear()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    _discover(hass, config)
    await hass.async_block_till_done()
    await _restart(hass, fake)
    assert (f"{DEVICE_TOPIC}/cmnd/STATUS", "2") in fake.published
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)


async def test_install_unloaded_during_download_check(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test no upgrade is started when the entity is removed during the checks."""
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    async def unload_during_head(
        method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        assert await hass.config_entries.async_unload(entry.entry_id)
        return AiohttpClientMockResponse(method, url, status=200)

    aioclient_mock.head(ESP8266_OTA_URL, side_effect=unload_during_head)

    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "install_interrupted"
    assert fake.commands == [("OtaUrl", ""), ("OtaUrl", "1")]


async def test_install_follows_topic_change(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test commands go to the new topic after the device topic was changed."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)

    # Unchanged discovery message
    _discover(hass, config)
    await hass.async_block_till_done()

    config["t"] = "kitchen_plug"
    _discover(hass, config)
    await hass.async_block_till_done()
    await _restart(hass, fake)

    fake.on_upgrade = lambda: fake.restart(f"{NEWER_VERSION}(release-tasmota)")
    fake.published.clear()
    await _install(hass, entity_id)
    assert fake.commands == [("OtaUrl", ""), ("OtaUrl", "1"), ("Upgrade", "1")]
    assert all(topic.startswith("kitchen_plug/") for topic, _ in fake.published)


async def test_install_older_version_after_restart(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test an error when the device boots with an older version."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)

    fake.on_upgrade = lambda: fake.restart("14.3.0(release-tasmota)")
    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "unexpected_version"
    assert exc_info.value.translation_placeholders == {
        "version": "14.3.0",
        "previous": INSTALLED_VERSION,
    }


async def test_install_already_running(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a second install is refused while the first one runs."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)

    task = _start_install(hass, entity_id)
    await _settle(hass)
    assert fake.commands[-1] == ("Upgrade", "1")

    # The update service sees in_progress and refuses
    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "update_in_progress"
    # A direct call is refused as well
    update_entity = hass.data[DATA_COMPONENT].get_entity(entity_id)
    with pytest.raises(HomeAssistantError) as exc_info:
        await update_entity.async_install(None, False)
    assert exc_info.value.translation_key == "install_in_progress"
    assert fake.commands.count(("Upgrade", "1")) == 1
    # The running install is still shown
    assert _in_progress(hass, entity_id) is True

    fake.restart(f"{NEWER_VERSION}(release-tasmota)")
    await task
    assert _in_progress(hass, entity_id) is False


async def test_install_withdrawn_when_deep_sleep_enabled(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test install is withdrawn when discovery reports deep sleep."""
    entity_id, _, config = await _setup_device(hass, mqtt_mock, entity_registry)
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    config[CONF_DEEP_SLEEP] = 1
    _discover(hass, config)
    # The device is polled, the poll is published from a debounce timer task
    for _ in range(3):
        await hass.async_block_till_done()
    assert UpdateEntityFeature.INSTALL not in _features(hass, entity_id)


async def test_install_topic_changed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test no commands are sent when discovery rejected a new topic."""
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)
    other = copy.deepcopy(config)
    other["mac"] = "00000049A3BD"
    other["t"] = "kitchen_plug"
    _discover(hass, other)
    await hass.async_block_till_done()

    # The device moves to the topic of the other device, discovery rejects it
    config["t"] = "kitchen_plug"
    _discover(hass, config)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "topic_changed"
    assert not [p for p in fake.published if "/cmnd/OtaUrl" in p[0]]


@pytest.mark.parametrize(
    ("config_update", "command_topic"),
    [
        ({"t": "tasmotas"}, "tasmotas/cmnd/"),
        # Below the group topic, devices subscribe to cmnd/tasmotas/#
        (
            {"ft": "%prefix%/%topic%/", "t": "tasmotas/kitchen"},
            "cmnd/tasmotas/kitchen/",
        ),
    ],
)
async def test_install_group_topic(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    config_update: dict[str, str],
    command_topic: str,
) -> None:
    """Test no commands are sent to a topic covered by Tasmota's group topic."""
    entity_id, fake, _ = await _setup_device(
        hass, mqtt_mock, entity_registry, config_update=config_update
    )
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    with pytest.raises(ServiceValidationError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "topic_group"
    assert exc_info.value.translation_placeholders == {"topic": command_topic}
    assert fake.commands == []


async def test_install_full_topic_without_topic(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test install with a FullTopic without %topic%, which has no group topic."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, _ = await _setup_device(
        hass, mqtt_mock, entity_registry, config_update={"ft": "%prefix%/%id%/"}
    )
    assert fake.cmnd == "cmnd/49A3BC/"

    fake.on_upgrade = lambda: fake.restart(f"{NEWER_VERSION}(release-tasmota)")
    await _install(hass, entity_id)
    assert fake.commands == [("OtaUrl", ""), ("OtaUrl", "1"), ("Upgrade", "1")]


async def test_install_topic_shared_during_download_check(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test no upgrade when another device takes the topic during the checks."""
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)
    other = copy.deepcopy(config)
    other["mac"] = "00000049A3BD"

    async def other_device_during_head(
        method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        _discover(hass, other)
        await _settle(hass)
        return AiohttpClientMockResponse(method, url, status=200)

    aioclient_mock.head(ESP8266_OTA_URL, side_effect=other_device_during_head)

    with pytest.raises(ServiceValidationError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "topic_duplicated"
    # Neither Upgrade nor the OtaUrl restore go to the shared topic
    assert fake.commands == [("OtaUrl", ""), ("OtaUrl", "1")]


@pytest.mark.parametrize(
    ("restart_version", "log"),
    [
        (f"{NEWER_VERSION}(release-tasmota)", None),
        (
            f"{INSTALLED_VERSION}(release-tasmota)",
            "firmware install failed: The device restarted, but still runs",
        ),
    ],
)
async def test_install_continues_when_caller_cancelled(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    restart_version: str,
    log: str | None,
) -> None:
    """Test the install is followed when the calling action is cancelled."""
    aioclient_mock.head(ESP8266_OTA_URL, status=200)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)

    task = _start_install(hass, entity_id)
    await _settle(hass)
    assert fake.commands[-1] == ("Upgrade", "1")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await _settle(hass)
    # The device is flashing, the install is still followed
    assert _in_progress(hass, entity_id) is True

    with caplog.at_level(logging.WARNING):
        fake.restart(restart_version)
        await _settle(hass)
        await hass.async_block_till_done()
    assert _in_progress(hass, entity_id) is False
    if log:
        assert log in caplog.text
    else:
        assert "firmware install failed" not in caplog.text


@pytest.mark.parametrize(
    ("topic", "other_topic"),
    [
        ("plug/kitchen", "plug"),
        # cmnd/plug/Upgrade/# also matches cmnd/plug/Upgrade
        ("plug", "plug/Upgrade"),
        ("plug", "plug/OtaUrl"),
    ],
)
async def test_install_topic_overlap(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    topic: str,
    other_topic: str,
) -> None:
    """Test no commands are sent when another device subscribes to them too."""
    layout = {"ft": "%prefix%/%topic%/"}
    entity_id, fake, config = await _setup_device(
        hass,
        mqtt_mock,
        entity_registry,
        config_update={**layout, "t": topic},
    )
    other = copy.deepcopy(config)
    other.update({"mac": "00000049A3BD", "t": other_topic})
    _discover(hass, other)
    await hass.async_block_till_done()
    await _restart(hass, fake)
    assert UpdateEntityFeature.INSTALL in _features(hass, entity_id)

    with pytest.raises(ServiceValidationError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "topic_overlap"
    assert exc_info.value.translation_placeholders == {
        "topic": f"cmnd/{topic}/",
        "other": f"cmnd/{other_topic}/",
    }
    assert not [p for p in fake.published if "OtaUrl" in p[0] or "Upgrade" in p[0]]


@pytest.mark.parametrize(
    ("change", "translation_key"),
    [
        ("intermediate_image", "firmware_changed"),
        ("newer_status2", "firmware_changed"),
        ("newer_discovery", "firmware_changed"),
        ("offline", "device_offline"),
    ],
)
async def test_install_device_changed_during_download_check(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    change: str,
    translation_key: str,
) -> None:
    """Test no upgrade when the device changes while its URL is checked."""
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)

    async def device_changes_during_head(
        method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        if change == "intermediate_image":
            version = f"{INSTALLED_VERSION}(release-minimal)"
            fake.fire("stat/STATUS2", _status2(version, "ESP8266EX"))
        elif change == "newer_status2":
            version = f"{NEWER_VERSION}(release-tasmota)"
            fake.fire("stat/STATUS2", _status2(version, "ESP8266EX"))
        elif change == "newer_discovery":
            _discover(hass, {**config, "sw": NEWER_VERSION})
        else:
            fake.fire("tele/LWT", "Offline")
        await _settle(hass)
        return AiohttpClientMockResponse(method, url, status=200)

    aioclient_mock.head(ESP8266_OTA_URL, side_effect=device_changes_during_head)

    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == translation_key
    assert ("Upgrade", "1") not in fake.commands
    if change == "intermediate_image":
        # The device is upgraded without Home Assistant
        assert fake.commands[-1] == ("OtaUrl", "1")
    else:
        assert fake.commands[-1] == ("OtaUrl", CUSTOM_OTA_URL)


@pytest.mark.parametrize(
    ("change", "translation_key"),
    [
        ("intermediate_image", "firmware_changed"),
        ("newer_status2", "firmware_changed"),
        ("offline", "device_offline"),
    ],
)
async def test_install_device_changed_during_ota_url_query(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    change: str,
    translation_key: str,
) -> None:
    """Test OtaUrl is not reset when the device changes while it is queried."""
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)

    def device_changes(payload: str) -> None:
        if payload:
            return
        if change == "intermediate_image":
            # The device started an upgrade of its own
            fake.restart(f"{INSTALLED_VERSION}(release-minimal)")
        elif change == "newer_status2":
            version = f"{NEWER_VERSION}(release-tasmota)"
            fake.fire("stat/STATUS2", _status2(version, "ESP8266EX"))
        else:
            fake.fire("tele/LWT", "Offline")

    fake.on_ota_url = device_changes

    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == translation_key
    assert fake.commands == [("OtaUrl", "")]
    assert fake.ota_url == CUSTOM_OTA_URL


async def test_install_restore_publish_fails(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the install error is kept when the OtaUrl restore can't be published."""
    aioclient_mock.head(ESP8266_OTA_URL, status=404)
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)
    fake.fail_publish = {("OtaUrl", CUSTOM_OTA_URL)}

    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "firmware_not_available"
    assert f"could not restore OtaUrl {CUSTOM_OTA_URL}" in caplog.text


async def test_install_removed_before_ota_url_reset(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test OtaUrl is not reset when the entity is removed while it is read."""
    entity_id, fake, _ = await _setup_device(hass, mqtt_mock, entity_registry)
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    async def unload_while_reading(
        tasmota_update: TasmotaUpdate, timeout: float
    ) -> str:
        assert await hass.config_entries.async_unload(entry.entry_id)
        return CUSTOM_OTA_URL

    with (
        patch.object(
            TasmotaUpdate,
            "get_ota_url",
            autospec=True,
            side_effect=unload_while_reading,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "install_interrupted"
    assert fake.commands == []


async def test_install_interrupted_by_custom_build(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test no upgrade when the device gets a custom build during the checks."""
    entity_id, fake, config = await _setup_device(hass, mqtt_mock, entity_registry)

    async def custom_build_during_head(
        method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        custom_build = f"{INSTALLED_VERSION}(tasmota)"
        fake.fire("stat/STATUS2", _status2(custom_build, "ESP8266EX"))
        await _settle(hass)
        return AiohttpClientMockResponse(method, url, status=200)

    aioclient_mock.head(ESP8266_OTA_URL, side_effect=custom_build_during_head)

    with pytest.raises(HomeAssistantError) as exc_info:
        await _install(hass, entity_id)
    assert exc_info.value.translation_key == "install_interrupted"
    assert get_update_entity_id(entity_registry, config["mac"]) is None
    assert ("Upgrade", "1") not in fake.commands
