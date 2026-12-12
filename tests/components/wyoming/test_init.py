"""Test init."""

from unittest.mock import patch

import pytest
from wyoming.info import Info

from homeassistant.components.wyoming import DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from . import (
    HANDLE_INFO,
    INTENT_INFO,
    STT_INFO,
    TTS_INFO,
    TTS_STREAMING_INFO,
    WAKE_WORD_INFO,
)


async def test_cannot_connect(
    hass: HomeAssistant, stt_config_entry: ConfigEntry
) -> None:
    """Test we handle cannot connect error."""
    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=None,
    ):
        assert not await hass.config_entries.async_setup(stt_config_entry.entry_id)


async def test_unload(
    hass: HomeAssistant, stt_config_entry: ConfigEntry, init_wyoming_stt
) -> None:
    """Test unload."""
    assert await hass.config_entries.async_unload(stt_config_entry.entry_id)


@pytest.mark.usefixtures("init_satellite")
async def test_satellite_deprecated_issue(
    issue_registry: ir.IssueRegistry, satellite_config_entry: ConfigEntry
) -> None:
    """Test a satellite entry creates a deprecation issue."""
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_satellite_{satellite_config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.translation_key == "deprecated_satellite"
    assert issue.translation_placeholders == {
        "name": "Test Satellite",
        "linux_voice_assistant_url": "https://github.com/OHF-Voice/linux-voice-assistant",
    }
    assert issue.config_entry_id == satellite_config_entry.entry_id


@pytest.mark.parametrize(
    "info",
    [
        pytest.param(STT_INFO, id="stt"),
        pytest.param(TTS_INFO, id="tts"),
        pytest.param(TTS_STREAMING_INFO, id="streaming_tts"),
        pytest.param(WAKE_WORD_INFO, id="wake_word"),
        pytest.param(INTENT_INFO, id="intent"),
        pytest.param(HANDLE_INFO, id="handle"),
    ],
)
async def test_no_deprecated_issue_for_service(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    stt_config_entry: ConfigEntry,
    info: Info,
) -> None:
    """Test entries for Wyoming services don't create a deprecation issue."""
    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=info,
    ):
        assert await hass.config_entries.async_setup(stt_config_entry.entry_id)

    assert not any(domain == DOMAIN for domain, _ in issue_registry.issues)


@pytest.mark.usefixtures("init_satellite")
async def test_satellite_deprecated_issue_removed_with_entry(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    satellite_config_entry: ConfigEntry,
) -> None:
    """Test the deprecation issue is removed with the satellite entry."""
    issue_id = f"deprecated_satellite_{satellite_config_entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    await hass.config_entries.async_remove(satellite_config_entry.entry_id)

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("init_satellite")
async def test_satellite_deprecated_issue_removed_for_service(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    satellite_config_entry: ConfigEntry,
) -> None:
    """Test the deprecation issue is removed when the entry now points at a service."""
    issue_id = f"deprecated_satellite_{satellite_config_entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=STT_INFO,
    ):
        assert await hass.config_entries.async_reload(satellite_config_entry.entry_id)

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
