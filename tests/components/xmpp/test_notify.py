"""Tests for XMPP notifications."""

from threading import get_ident
from unittest.mock import patch

import pytest

from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


async def test_disallowed_attachment(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Check attachment permissions off the event loop before upload."""
    assert await async_setup_component(
        hass,
        NOTIFY_DOMAIN,
        {
            NOTIFY_DOMAIN: {
                "platform": "xmpp",
                "name": "test_xmpp",
                "sender": "sender@example.com",
                "password": "password",
                "recipient": "recipient@example.com",
            }
        },
    )
    await hass.async_block_till_done()

    def deny_path(path: str) -> bool:
        assert get_ident() != hass.loop_thread_id
        assert path == "/private/photo.jpg"
        return False

    with (
        patch("slixmpp.ClientXMPP.connect", autospec=True) as connect,
        patch.object(hass.config, "is_allowed_path", deny_path),
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            "test_xmpp",
            {
                NotifyServiceArgument.MESSAGE: "Photo",
                NotifyServiceArgument.DATA: {"path": "/private/photo.jpg"},
            },
            blocking=True,
        )
        client = connect.call_args.args[0]
        await client.event_async("session_start")
        await client.event_async("disconnected")

    assert "Could not access file. Path not allowed" in caplog.text
