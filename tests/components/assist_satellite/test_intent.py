"""Test assist satellite intents."""

import asyncio
from typing import Any
from unittest.mock import patch

import pytest

from homeassistant.components.assist_satellite.entity import AssistSatelliteState
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent
from homeassistant.setup import async_setup_component

from .conftest import TEST_DOMAIN, MockAssistSatellite

from tests.components.tts.common import MockResultStream


@pytest.fixture
async def mock_tts(hass: HomeAssistant):
    """Mock TTS service."""
    assert await async_setup_component(hass, "tts", {})
    with (
        patch(
            "homeassistant.components.tts.generate_media_source_id",
            return_value="media-source://bla",
        ),
        patch(
            "homeassistant.components.tts.async_create_stream",
            return_value=MockResultStream(hass, "wav", b""),
        ),
    ):
        yield


async def test_broadcast_intent(
    hass: HomeAssistant,
    init_components: ConfigEntry,
    entity: MockAssistSatellite,
    entity2: MockAssistSatellite,
    entity_no_features: MockAssistSatellite,
    mock_tts: None,
) -> None:
    """Test we can invoke a broadcast intent."""

    with patch(
        "homeassistant.components.tts.async_resolve_engine",
        return_value="tts.cloud",
    ):
        result = await intent.async_handle(
            hass, "test", intent.INTENT_BROADCAST, {"message": {"value": "Hello"}}
        )

    assert result.as_dict() == {
        "card": {},
        "data": {
            "failed": [],
            "success": [
                {
                    "id": "assist_satellite.test_entity",
                    "name": "Test Entity",
                    "type": intent.IntentResponseTargetType.ENTITY,
                },
                {
                    "id": "assist_satellite.test_entity_2",
                    "name": "Test Entity 2",
                    "type": intent.IntentResponseTargetType.ENTITY,
                },
            ],
        },
        "language": "en",
        "response_type": "action_done",
        "speech": {},  # response comes from intents
    }
    assert len(entity.announcements) == 1
    assert len(entity2.announcements) == 1
    assert len(entity_no_features.announcements) == 0

    with patch(
        "homeassistant.components.tts.async_resolve_engine",
        return_value="tts.cloud",
    ):
        result = await intent.async_handle(
            hass,
            "test",
            intent.INTENT_BROADCAST,
            {"message": {"value": "Hello"}},
            device_id=entity.device_entry.id,
        )
    # Broadcast doesn't targets device that triggered it.
    assert result.as_dict() == {
        "card": {},
        "data": {
            "failed": [],
            "success": [
                {
                    "id": "assist_satellite.test_entity_2",
                    "name": "Test Entity 2",
                    "type": intent.IntentResponseTargetType.ENTITY,
                },
            ],
        },
        "language": "en",
        "response_type": "action_done",
        "speech": {},  # response comes from intents
    }
    assert len(entity.announcements) == 1
    assert len(entity2.announcements) == 2


async def test_broadcast_intent_reports_announce_error(
    hass: HomeAssistant,
    init_components: ConfigEntry,
    entity: MockAssistSatellite,
    mock_tts: None,
) -> None:
    """Test an announcement that fails right away fails the intent."""
    with (
        patch(
            "homeassistant.components.tts.async_resolve_engine",
            return_value="tts.cloud",
        ),
        patch.object(
            entity, "async_announce", side_effect=HomeAssistantError("Offline")
        ),
        pytest.raises(intent.IntentUnexpectedError) as exc_info,
    ):
        await intent.async_handle(
            hass, "test", intent.INTENT_BROADCAST, {"message": {"value": "Hello"}}
        )

    assert isinstance(exc_info.value.__cause__, HomeAssistantError)
    assert str(exc_info.value.__cause__) == "Offline"


async def test_broadcast_intent_reports_error_while_other_satellite_plays(
    hass: HomeAssistant,
    init_components: ConfigEntry,
    entity: MockAssistSatellite,
    entity2: MockAssistSatellite,
    mock_tts: None,
) -> None:
    """Test a failed satellite fails the intent while another one still plays."""
    playback_done = asyncio.Event()

    async def _async_play(*_: Any) -> None:
        await playback_done.wait()

    with (
        patch(
            "homeassistant.components.tts.async_resolve_engine",
            return_value="tts.cloud",
        ),
        patch.object(entity, "async_announce", side_effect=_async_play),
        patch.object(
            entity2, "async_announce", side_effect=HomeAssistantError("Offline")
        ),
    ):
        async with asyncio.timeout(1):
            with pytest.raises(intent.IntentUnexpectedError) as exc_info:
                await intent.async_handle(
                    hass,
                    "test",
                    intent.INTENT_BROADCAST,
                    {"message": {"value": "Hello"}},
                )

        assert str(exc_info.value.__cause__) == "Offline"
        assert (state := hass.states.get("assist_satellite.test_entity"))
        assert state.state == AssistSatelliteState.RESPONDING

        playback_done.set()
        await hass.async_block_till_done()


async def test_broadcast_intent_logs_error_after_playback_started(
    hass: HomeAssistant,
    init_components: ConfigEntry,
    entity: MockAssistSatellite,
    mock_tts: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an announcement that fails during playback is logged."""
    playback_failed = asyncio.Event()

    async def _async_play(*_: Any) -> None:
        await playback_failed.wait()
        raise HomeAssistantError("Offline")

    with (
        patch(
            "homeassistant.components.tts.async_resolve_engine",
            return_value="tts.cloud",
        ),
        patch.object(entity, "async_announce", side_effect=_async_play),
    ):
        async with asyncio.timeout(1):
            result = await intent.async_handle(
                hass, "test", intent.INTENT_BROADCAST, {"message": {"value": "Hello"}}
            )

        assert result.response_type is intent.IntentResponseType.ACTION_DONE
        assert "Error broadcasting" not in caplog.text

        playback_failed.set()
        await hass.async_block_till_done()

    assert "Error broadcasting on assist_satellite.test_entity" in caplog.text
    assert "Offline" in caplog.text


async def test_broadcast_intent_does_not_wait_for_playback(
    hass: HomeAssistant,
    init_components: ConfigEntry,
    entity: MockAssistSatellite,
    mock_tts: None,
) -> None:
    """Test the intent returns while the announcement still plays."""
    playback_done = asyncio.Event()

    async def _async_play(*_: Any) -> None:
        await playback_done.wait()

    with (
        patch(
            "homeassistant.components.tts.async_resolve_engine",
            return_value="tts.cloud",
        ),
        patch.object(entity, "async_announce", side_effect=_async_play),
    ):
        async with asyncio.timeout(1):
            result = await intent.async_handle(
                hass, "test", intent.INTENT_BROADCAST, {"message": {"value": "Hello"}}
            )

        assert result.response_type is intent.IntentResponseType.ACTION_DONE
        assert (state := hass.states.get("assist_satellite.test_entity"))
        assert state.state == AssistSatelliteState.RESPONDING

        playback_done.set()
        await hass.async_block_till_done()

    assert (state := hass.states.get("assist_satellite.test_entity"))
    assert state.state == AssistSatelliteState.IDLE


async def test_broadcast_intent_excluded_domains(
    hass: HomeAssistant,
    init_components: ConfigEntry,
    entity: MockAssistSatellite,
    entity2: MockAssistSatellite,
    mock_tts: None,
) -> None:
    """Test that the broadcast intent filters out entities in excluded domains."""

    # Exclude the "test" domain
    with patch(
        "homeassistant.components.assist_satellite.intent.EXCLUDED_DOMAINS",
        new={TEST_DOMAIN},
    ):
        result = await intent.async_handle(
            hass, "test", intent.INTENT_BROADCAST, {"message": {"value": "Hello"}}
        )
        assert result.as_dict() == {
            "card": {},
            "data": {
                "failed": [],
                "success": [],  # no satellites
            },
            "language": "en",
            "response_type": "action_done",
            "speech": {},
        }
