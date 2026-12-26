"""The tests for the notify demo platform."""

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from homeassistant.components import media_source, notify
from homeassistant.components.demo import DOMAIN, notify as demo
from homeassistant.components.notify import NotifyService, NotifyServiceArgument
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.setup import async_setup_component


@pytest.fixture
def notify_only() -> Generator[None]:
    """Enable only the notify platform."""
    with patch(
        "homeassistant.components.demo.COMPONENTS_WITH_CONFIG_ENTRY_DEMO_PLATFORM",
        [Platform.NOTIFY],
    ):
        yield


@pytest.fixture(autouse=True)
async def setup_notify(hass: HomeAssistant, notify_only: None) -> None:
    """Initialize setup demo Notify entity."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get("notify.notifier")
    assert state is not None


@pytest.fixture
def events(hass: HomeAssistant) -> list[Event]:
    """Fixture that catches notify events."""
    return async_capture_events(hass, demo.EVENT_NOTIFY)


async def test_sending_message(hass: HomeAssistant, events: list[Event]) -> None:
    """Test sending a message."""
    data = {
        "entity_id": "notify.notifier",
        NotifyServiceArgument.MESSAGE: "Test message",
    }
    await hass.services.async_call(notify.DOMAIN, NotifyService.SEND_MESSAGE, data)
    await hass.async_block_till_done()
    last_event = events[-1]
    assert last_event.data == {"message": "Test message"}

    data[NotifyServiceArgument.TITLE] = "My title"
    # Test with Title
    await hass.services.async_call(notify.DOMAIN, NotifyService.SEND_MESSAGE, data)
    await hass.async_block_till_done()
    last_event = events[-1]
    assert last_event.data == {
        "message": "Test message",
        "title": "My title",
    }


async def test_calling_notify_from_script_loaded_from_yaml(
    hass: HomeAssistant, events: list[Event]
) -> None:
    """Test if we can call a notify from a script."""
    step = {
        "service": "notify.send_message",
        "data": {
            "entity_id": "notify.notifier",
        },
        "data_template": {"message": "Test 123 {{ 2 + 2 }}\n"},
    }
    await async_setup_component(
        hass, "script", {"script": {"test": {"sequence": step}}}
    )
    await hass.services.async_call("script", "test")
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data == {
        "message": "Test 123 4",
    }


async def test_sending_message_with_attachments(
    hass: HomeAssistant, events: list[Event], tmp_path: Path
) -> None:
    """Test sending a message with attachments."""
    local_file = tmp_path / "video.mp4"
    local_file.write_bytes(b"video")
    with patch(
        "homeassistant.components.media_source.async_resolve_media",
        return_value=media_source.PlayMedia(
            url="/media/local/video.mp4", mime_type="video/mp4", path=local_file
        ),
    ):
        await hass.services.async_call(
            notify.DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                "entity_id": "notify.notifier",
                NotifyServiceArgument.MESSAGE: "Test message",
                NotifyServiceArgument.ATTACHMENTS: [
                    {
                        "media_content_id": "media-source://media_source/local/video.mp4",
                        "media_content_type": "video/mp4",
                    }
                ],
            },
            blocking=True,
        )

    assert events[-1].data == {
        "message": "Test message",
        "attachments": [
            {
                "media_content_id": "media-source://media_source/local/video.mp4",
                "mime_type": "video/mp4",
            }
        ],
    }
