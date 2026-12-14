"""PyTest fixtures and test helpers."""

import asyncio
from collections.abc import (
    AsyncGenerator,
    AsyncIterable,
    Awaitable,
    Callable,
    Coroutine,
    Generator,
)
from contextlib import suppress
import time
from typing import Any, override
from unittest.mock import AsyncMock, MagicMock, patch

from gassist_text import AssistEvent
from google.oauth2.credentials import Credentials
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.application_credentials import (
    DOMAIN as APPLICATION_CREDENTIALS_DOMAIN,
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.google_assistant_sdk.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

type ComponentSetup = Callable[[], Awaitable[None]]

CLIENT_ID = "1234"
CLIENT_SECRET = "5678"
ACCESS_TOKEN = "mock-access-token"


@pytest.fixture(autouse=True)
async def setup_homeassistant(hass: HomeAssistant) -> None:
    """Set up the homeassistant integration, which the conversation agent needs."""
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture
async def setup_credentials(hass: HomeAssistant) -> None:
    """Fixture to setup credentials."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential(CLIENT_ID, CLIENT_SECRET),
    )


@pytest.fixture(name="scopes")
def mock_scopes() -> list[str]:
    """Fixture to set the scopes present in the OAuth token."""
    return ["https://www.googleapis.com/auth/assistant-sdk-prototype"]


@pytest.fixture(name="expires_at")
def mock_expires_at() -> float:
    """Fixture to set the oauth token expiration time."""
    return time.time() + 3600


@pytest.fixture(name="config_entry")
def mock_config_entry(expires_at: float, scopes: list[str]) -> MockConfigEntry:
    """Fixture for MockConfigEntry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": ACCESS_TOKEN,
                "refresh_token": "mock-refresh-token",
                "expires_at": expires_at,
                "scope": " ".join(scopes),
            },
        },
    )


@pytest.fixture(name="setup_integration")
async def mock_setup_integration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_credentials: None,
) -> Callable[[], Coroutine[Any, Any, None]]:
    """Fixture for setting up the component."""
    config_entry.add_to_hass(hass)

    async def func() -> None:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    return func


class ExpectedCredentials:
    """Assert credentials have the expected access token."""

    def __init__(self, expected_access_token: str = ACCESS_TOKEN) -> None:
        """Initialize ExpectedCredentials."""
        self.expected_access_token = expected_access_token

    @override
    def __eq__(self, other: object) -> bool:
        """Return true if credentials have the expected access token."""
        return (
            isinstance(other, Credentials) and other.token == self.expected_access_token
        )


class MockAssistantClient:
    """Fake AssistantAsync yielding scripted AssistEvent sequences."""

    def __init__(
        self,
        credentials: Credentials | None = None,
        *,
        access_token_provider: Callable[[], Awaitable[str]] | None = None,
        steps: list[list[AssistEvent | Exception] | Exception] | None = None,
    ) -> None:
        """Initialize the fake client."""
        self.credentials = credentials
        self.access_token_provider = access_token_provider
        self.steps: list[list[AssistEvent | Exception] | Exception] = (
            steps if steps is not None else []
        )
        self.calls: list[dict[str, Any]] = []
        self.received_tokens: list[str] = []
        self.received_audio: list[list[bytes]] = []
        self.audio_ended_cleanly: list[bool] = []
        self.close = AsyncMock()
        self.stream_handler: Callable[..., AsyncGenerator[AssistEvent]] | None = None

    async def assist_stream(self, **kwargs: Any) -> AsyncGenerator[AssistEvent]:
        """Yield scripted events for one assist_stream call."""
        if self.access_token_provider is not None:
            self.received_tokens.append(await self.access_token_provider())
        self.calls.append(kwargs)
        if self.stream_handler is not None:
            async for event in self.stream_handler(**kwargs):
                yield event
            return

        audio_in: AsyncIterable[bytes] | None = kwargs.get("audio_in")
        received: list[bytes] = []
        self.received_audio.append(received)
        reader_task: asyncio.Task[None] | None = None
        if audio_in is not None:

            async def _read_audio() -> None:
                async for chunk in audio_in:
                    received.append(chunk)  # noqa: PERF401

            reader_task = asyncio.create_task(_read_audio())
            # Drain all immediately available PCM chunks before server events arrive.
            idle_ticks = 0
            last_count = -1
            while idle_ticks < 6:
                await asyncio.sleep(0)
                if len(received) != last_count:
                    last_count = len(received)
                    idle_ticks = 0
                else:
                    idle_ticks += 1

        try:
            step = self.steps.pop(0) if self.steps else []
            if isinstance(step, Exception):
                raise step
            for item in step:
                await asyncio.sleep(0)
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            if reader_task is not None:
                for _ in range(10):
                    if reader_task.done():
                        break
                    await asyncio.sleep(0)
                if not reader_task.done():
                    self.audio_ended_cleanly.append(False)
                    reader_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await reader_task
                else:
                    ended_cleanly = (
                        not reader_task.cancelled() and reader_task.exception() is None
                    )
                    self.audio_ended_cleanly.append(ended_cleanly)
                    if not reader_task.cancelled():
                        await reader_task


@pytest.fixture(name="mock_assistant_clients")
def fixture_mock_assistant_clients() -> list[MockAssistantClient]:
    """Collect created MockAssistantClient instances."""
    return []


@pytest.fixture(name="mock_assistant")
def fixture_mock_assistant(
    mock_assistant_clients: list[MockAssistantClient],
) -> Generator[MagicMock]:
    """Patch AssistantAsync in the conversation module."""
    shared_steps: list[list[AssistEvent | Exception] | Exception] = []

    def create_client(
        credentials: Credentials | None = None,
        *,
        access_token_provider: Callable[[], Awaitable[str]] | None = None,
    ) -> MockAssistantClient:
        client = MockAssistantClient(
            credentials,
            access_token_provider=access_token_provider,
            steps=shared_steps,
        )
        client.stream_handler = mock_cls.stream_handler
        mock_assistant_clients.append(client)
        return client

    with patch(
        "homeassistant.components.google_assistant_sdk.conversation.AssistantAsync",
        side_effect=create_client,
    ) as mock_cls:
        mock_cls.steps = shared_steps
        mock_cls.stream_handler = None
        yield mock_cls
