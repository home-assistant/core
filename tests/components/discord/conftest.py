"""Discord notification test helpers."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import nextcord
import pytest

MESSAGE = "Testing Discord Messenger platform"
CONTENT = b"TestContent"
TARGET = "1234567890"
ALLOWED_URL = "https://allowed.example"
OTHER_URL = "https://other.example"


@pytest.fixture
def discord_client() -> Generator[MagicMock]:
    """Mock the Discord client and record the files that it sends."""
    client = MagicMock()
    client.login = AsyncMock()
    client.close = AsyncMock()
    client.sent_files = []

    async def send(message: str, files: list[nextcord.File], **kwargs: Any) -> None:
        # The files are closed after sending
        client.sent_files.append([(file.filename, file.fp.read()) for file in files])

    channel = MagicMock(send=AsyncMock(side_effect=send))
    client.fetch_channel = AsyncMock(return_value=channel)
    with patch(
        "homeassistant.components.discord.notify.nextcord.Client",
        return_value=client,
    ):
        yield client
