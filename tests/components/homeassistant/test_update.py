"""Tests for Container's built-in Core update notification."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.homeassistant.update import release_channel
from homeassistant.components.update.const import DATA_COMPONENT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.discovery import async_load_platform


@pytest.mark.parametrize(
    ("running", "channel"),
    [
        ("2026.12.0", "stable"),
        ("2026.12.0b1", "beta"),
        ("2026.12.0rc1", "beta"),
        ("2026.12.0a1", "beta"),
        ("2027.1.0.dev202612060217", "dev"),
    ],
)
def test_release_channel(running: str, channel: str) -> None:
    """Development, pre-release and stable builds select their own feeds."""
    assert release_channel(running) == channel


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

    update = hass.states.get("update.home_assistant_core_update")
    assert update is not None
    assert update.state == expected_state
    assert update.attributes["installed_version"] == running
    assert update.attributes["latest_version"] == offered
    assert update.attributes["release_url"] == release_url
    assert update.attributes["supported_features"] == 0
    assert "common-tasks/container/#update" in update.attributes["release_summary"]
    registry_entry = er.async_get(hass).async_get(update.entity_id)
    assert registry_entry.platform == "homeassistant"
    assert registry_entry.device_id is None
    assert registry_entry.config_entry_id is None
    assert not hass.config_entries.async_entries("version")


async def test_skip_and_new_version(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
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

    update = hass.states.get("update.home_assistant_core_update")
    assert update.state == "on"
    entity = hass.data[DATA_COMPONENT].get_entity(update.entity_id)
    await entity.async_skip()
    assert hass.states.get(update.entity_id).state == "off"

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        url,
        json={"channel": "stable", "homeassistant": {"default": "2027.1.1"}},
    )
    await entity.coordinator.async_refresh()
    update = hass.states.get(update.entity_id)
    assert update.state == "on"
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
    feed,
) -> None:
    """Malformed or mismatched feeds never report fictitious updates."""
    aioclient_mock.get(
        "https://version.home-assistant.io/stable.json",
        json=feed,
    )
    with patch("homeassistant.components.homeassistant.update.HA_VERSION", "2026.12.0"):
        await async_load_platform(hass, "update", "homeassistant", {}, {})
        await hass.async_block_till_done()
    state = hass.states.get("update.home_assistant_core_update")
    assert state is not None
    assert state.state == "unavailable"
