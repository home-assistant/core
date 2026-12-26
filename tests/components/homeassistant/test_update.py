"""Tests for Container's built-in Core update notification."""

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.update import DOMAIN as UPDATE_DOMAIN, UpdateService
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.discovery import async_load_platform

CORE_UPDATE_ENTITY_ID = "update.home_assistant_core_update"


@pytest.mark.parametrize(
    ("running", "offered", "channel", "expected_state", "release_url"),
    [
        (
            "2026.11.1",
            "2026.12.0",
            "stable",
            "on",
            "https://www.home-assistant.io/latest-release-notes/",
        ),
        (
            "2026.12.0b1",
            "2026.12.0",
            "beta",
            "on",
            "https://www.home-assistant.io/latest-release-notes/",
        ),
        (
            "2026.12.0a1",
            "2026.12.0a2",
            "beta",
            "on",
            "https://rc.home-assistant.io/latest-release-notes/",
        ),
        (
            "2026.12.0rc1",
            "2026.12.0rc2",
            "beta",
            "on",
            "https://rc.home-assistant.io/latest-release-notes/",
        ),
        (
            "2027.1.0.dev202612060100",
            "2027.1.0.dev202612060217",
            "dev",
            "on",
            "https://github.com/home-assistant/core/commits/dev",
        ),
        (
            "2027.1.0.dev202612060217",
            "2027.1.0.dev202612060217",
            "dev",
            "off",
            "https://github.com/home-assistant/core/commits/dev",
        ),
        (
            "2026.12.0",
            "2026.12.0",
            "stable",
            "off",
            "https://www.home-assistant.io/latest-release-notes/",
        ),
    ],
)
async def test_container_core_update(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    running: str,
    offered: str,
    channel: str,
    expected_state: str,
    release_url: str,
) -> None:
    """Core update works without a config entry on every release channel."""
    aioclient_mock.get(
        f"https://version.home-assistant.io/{channel}.json",
        json={"channel": channel, "homeassistant": {"default": offered}},
    )
    with patch("homeassistant.components.homeassistant.update.HA_VERSION", running):
        await async_load_platform(hass, "update", "homeassistant", {}, {})
        await hass.async_block_till_done()

    update = hass.states.get(CORE_UPDATE_ENTITY_ID)
    assert update is not None
    assert update.state == expected_state
    assert update.attributes["installed_version"] == running
    assert update.attributes["latest_version"] == offered
    assert update.attributes["release_url"] == release_url
    assert update.attributes["supported_features"] == 0
    assert "common-tasks/container/#update" in update.attributes["release_summary"]
    registry_entry = entity_registry.async_get(update.entity_id)
    assert registry_entry is not None
    assert registry_entry.platform == "homeassistant"
    assert registry_entry.device_id is None
    assert registry_entry.config_entry_id is None
    assert not hass.config_entries.async_entries("version")


async def test_skip_and_new_version(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Skipping dismisses the offered version until a newer one is available."""
    url = "https://version.home-assistant.io/stable.json"
    aioclient_mock.get(
        url,
        json={"channel": "stable", "homeassistant": {"default": "2027.1.0"}},
    )
    with patch("homeassistant.components.homeassistant.update.HA_VERSION", "2026.12.0"):
        await async_load_platform(hass, "update", "homeassistant", {}, {})
        await hass.async_block_till_done()

    assert hass.states.is_state(CORE_UPDATE_ENTITY_ID, "on")
    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.SKIP,
        {TargetKey.ENTITY_ID: CORE_UPDATE_ENTITY_ID},
        blocking=True,
    )
    assert hass.states.is_state(CORE_UPDATE_ENTITY_ID, "off")

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        url,
        json={"channel": "stable", "homeassistant": {"default": "2027.1.1"}},
    )
    freezer.tick(timedelta(minutes=59))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 0
    assert hass.states.is_state(CORE_UPDATE_ENTITY_ID, "off")

    freezer.tick(timedelta(minutes=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1
    update = hass.states.get(CORE_UPDATE_ENTITY_ID)
    assert update is not None
    assert update.state == "on"
    assert update.attributes["latest_version"] == "2027.1.1"
    assert update.attributes["skipped_version"] is None


@pytest.mark.parametrize(
    "feed",
    [
        {"channel": "beta", "homeassistant": {"default": "2027.1.0"}},
        {"channel": "stable", "homeassistant": {"default": "bogus"}},
        {"channel": "stable", "homeassistant": {}},
        [],
    ],
)
async def test_invalid_feed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    feed: dict[str, object] | list[object],
) -> None:
    """Malformed or mismatched feeds never report fictitious updates."""
    aioclient_mock.get(
        "https://version.home-assistant.io/stable.json",
        json=feed,
    )
    with patch("homeassistant.components.homeassistant.update.HA_VERSION", "2026.12.0"):
        await async_load_platform(hass, "update", "homeassistant", {}, {})
        await hass.async_block_till_done()
    state = hass.states.get(CORE_UPDATE_ENTITY_ID)
    assert state is not None
    assert state.state == "unavailable"
