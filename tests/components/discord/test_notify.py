"""Test Discord notify."""

from contextlib import AbstractContextManager, nullcontext
import logging
from pathlib import Path
import threading
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import nextcord
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.discord.notify import DiscordNotificationService
from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import TARGET_NAME, create_entry, setup_integration
from .conftest import CONTENT, MESSAGE, TARGET, URL_ATTACHMENT


async def test_send_message_without_target_logs_error(
    discord_notification_service: DiscordNotificationService,
    discord_aiohttp_mock_factory: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test send message."""
    discord_aiohttp_mock = discord_aiohttp_mock_factory()
    with caplog.at_level(
        logging.ERROR, logger="homeassistant.components.discord.notify"
    ):
        await discord_notification_service.async_send_message(MESSAGE)
    assert "No target specified" in caplog.text
    assert discord_aiohttp_mock.call_count == 0


async def test_send_message_communication_error(
    discord_notification_service: DiscordNotificationService,
) -> None:
    """Test send message raises on a Discord communication error."""
    client = MagicMock()
    client.login = AsyncMock()
    client.close = AsyncMock()
    client.fetch_channel = AsyncMock(
        side_effect=nextcord.HTTPException(
            MagicMock(status=500, reason="Server Error"), "error"
        )
    )
    with (
        patch(
            "homeassistant.components.discord.notify.nextcord.Client",
            return_value=client,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await discord_notification_service.async_send_message(
            MESSAGE, **{NotifyServiceArgument.TARGET: [TARGET]}
        )
    assert exc_info.value.translation_key == "communication_error"
    client.close.assert_awaited_once()


async def test_send_message_images_to_multiple_targets(
    hass: HomeAssistant,
    discord_notification_service: DiscordNotificationService,
    discord_aiohttp_mock_factory: AiohttpClientMocker,
    tmp_path: Path,
) -> None:
    """Test every target receives the content of every image."""
    discord_aiohttp_mock_factory()
    image = tmp_path / "local.jpg"
    image.write_bytes(b"LocalContent")
    hass.config.allowlist_external_dirs.add(str(tmp_path))

    sent: list[dict[str, bytes]] = []

    async def send(message: str, files: list[nextcord.File], **kwargs: Any) -> None:
        sent.append({file.filename: file.fp.read() for file in files})

    client = MagicMock()
    client.login = AsyncMock()
    client.close = AsyncMock()
    client.fetch_channel = AsyncMock(return_value=MagicMock(send=send))
    with patch(
        "homeassistant.components.discord.notify.nextcord.Client",
        return_value=client,
    ):
        await discord_notification_service.async_send_message(
            MESSAGE,
            **{
                NotifyServiceArgument.TARGET: [TARGET, "9876543210"],
                NotifyServiceArgument.DATA: {
                    "images": [str(image)],
                    "urls": [URL_ATTACHMENT],
                },
            },
        )

    assert sent == [{"local.jpg": b"LocalContent", "image.jpg": CONTENT}] * 2


@pytest.mark.parametrize(
    ("send_error", "expectation"),
    [
        pytest.param(None, nullcontext(), id="sent"),
        pytest.param(
            nextcord.HTTPException(
                MagicMock(status=500, reason="Server Error"), "error"
            ),
            pytest.raises(HomeAssistantError),
            id="failed",
        ),
    ],
)
async def test_send_message_local_images_opened_in_executor_and_closed(
    hass: HomeAssistant,
    discord_notification_service: DiscordNotificationService,
    tmp_path: Path,
    send_error: Exception | None,
    expectation: AbstractContextManager[Any],
) -> None:
    """Test local images are read from disk while sending and closed afterwards."""
    image = tmp_path / "local.jpg"
    image.write_bytes(CONTENT)
    hass.config.allowlist_external_dirs.add(str(tmp_path))

    opened: list[tuple[nextcord.File, int]] = []
    file_class = nextcord.File

    def open_file(*args: Any) -> nextcord.File:
        file = file_class(*args)
        opened.append((file, threading.get_ident()))
        return file

    client = MagicMock()
    client.login = AsyncMock()
    client.close = AsyncMock()
    client.fetch_channel = AsyncMock(
        return_value=MagicMock(send=AsyncMock(side_effect=send_error))
    )
    with (
        patch(
            "homeassistant.components.discord.notify.nextcord.Client",
            return_value=client,
        ),
        patch(
            "homeassistant.components.discord.notify.nextcord.File",
            side_effect=open_file,
        ),
        expectation,
    ):
        await discord_notification_service.async_send_message(
            MESSAGE,
            **{
                NotifyServiceArgument.TARGET: [TARGET],
                NotifyServiceArgument.DATA: {"images": [str(image)]},
            },
        )

    [(file, thread_id)] = opened
    assert file.fp.name == str(image)
    assert file.fp.closed
    assert thread_id != threading.get_ident()


async def test_get_file_from_url(
    discord_notification_service: DiscordNotificationService,
    discord_aiohttp_mock_factory: AiohttpClientMocker,
) -> None:
    """Test getting a file from a URL."""
    headers = {"Content-Length": str(len(CONTENT))}
    discord_aiohttp_mock = discord_aiohttp_mock_factory(headers)
    result = await discord_notification_service.async_get_file_from_url(
        URL_ATTACHMENT, True, len(CONTENT)
    )

    assert discord_aiohttp_mock.call_count == 1
    assert result == bytearray(CONTENT)


async def test_get_file_from_url_not_on_allowlist(
    discord_notification_service: DiscordNotificationService,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test getting file from URL that isn't on the allowlist."""
    url = "http://dodgyurl.com"
    with caplog.at_level(
        logging.WARNING, logger="homeassistant.components.discord.notify"
    ):
        result = await discord_notification_service.async_get_file_from_url(
            url, True, len(CONTENT)
        )

    assert f"URL not allowed: {url}" in caplog.text
    assert result is None


async def test_get_file_from_url_with_large_attachment(
    discord_notification_service: DiscordNotificationService,
    discord_aiohttp_mock_factory: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test getting file from URL with large attachment throws error."""
    headers = {"Content-Length": str(len(CONTENT) + 1)}
    discord_aiohttp_mock = discord_aiohttp_mock_factory(headers)
    with caplog.at_level(
        logging.WARNING, logger="homeassistant.components.discord.notify"
    ):
        result = await discord_notification_service.async_get_file_from_url(
            URL_ATTACHMENT, True, len(CONTENT)
        )

    assert discord_aiohttp_mock.call_count == 1
    assert "Attachment too large (Content-Length reports" in caplog.text
    assert result is None


async def test_get_file_from_url_with_large_attachment_no_header(
    discord_notification_service: DiscordNotificationService,
    discord_aiohttp_mock_factory: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test getting file from URL with large attachment without header throws error."""
    discord_aiohttp_mock = discord_aiohttp_mock_factory()
    with caplog.at_level(
        logging.WARNING, logger="homeassistant.components.discord.notify"
    ):
        result = await discord_notification_service.async_get_file_from_url(
            URL_ATTACHMENT, True, len(CONTENT) - 1
        )

    assert discord_aiohttp_mock.call_count == 1
    assert "Attachment too large (Stream reports" in caplog.text
    assert result is None


async def test_notify_entity_send_message(hass: HomeAssistant) -> None:
    """Test sending a message through the notify entity."""
    entry = create_entry(hass, with_subentry=True)
    await setup_integration(hass, entry)

    channel = Mock()
    channel.send = AsyncMock()

    with (
        patch("homeassistant.components.discord.notify.nextcord.Client.login"),
        patch(
            "homeassistant.components.discord.notify.nextcord.Client.fetch_channel",
            new=AsyncMock(return_value=channel),
        ),
        patch("homeassistant.components.discord.notify.nextcord.Client.close"),
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {TargetKey.ENTITY_ID: f"notify.{TARGET_NAME}", "message": MESSAGE},
            blocking=True,
        )

    channel.send.assert_awaited_once_with(MESSAGE)


async def test_notify_entity_target_not_found(hass: HomeAssistant) -> None:
    """Test the notify entity raises an error for an unknown target."""
    entry = create_entry(hass, with_subentry=True)
    await setup_integration(hass, entry)

    not_found = nextcord.NotFound(Mock(status=404), "")

    with (
        patch("homeassistant.components.discord.notify.nextcord.Client.login"),
        patch(
            "homeassistant.components.discord.notify.nextcord.Client.fetch_channel",
            new=AsyncMock(side_effect=not_found),
        ),
        patch(
            "homeassistant.components.discord.notify.nextcord.Client.fetch_user",
            new=AsyncMock(side_effect=not_found),
        ),
        patch("homeassistant.components.discord.notify.nextcord.Client.close"),
        pytest.raises(HomeAssistantError, match=f"Target not found for ID: {TARGET}"),
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {TargetKey.ENTITY_ID: f"notify.{TARGET_NAME}", "message": MESSAGE},
            blocking=True,
        )


async def test_notify_entity_communication_error(hass: HomeAssistant) -> None:
    """Test the notify entity raises an error when sending fails."""
    entry = create_entry(hass, with_subentry=True)
    await setup_integration(hass, entry)

    channel = Mock()
    channel.send = AsyncMock(side_effect=nextcord.HTTPException(Mock(status=400), ""))

    with (
        patch("homeassistant.components.discord.notify.nextcord.Client.login"),
        patch(
            "homeassistant.components.discord.notify.nextcord.Client.fetch_channel",
            new=AsyncMock(return_value=channel),
        ),
        patch("homeassistant.components.discord.notify.nextcord.Client.close"),
        pytest.raises(HomeAssistantError, match="Error communicating with Discord"),
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {TargetKey.ENTITY_ID: f"notify.{TARGET_NAME}", "message": MESSAGE},
            blocking=True,
        )
