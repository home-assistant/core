"""Tests helpers."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Generator
from contextlib import asynccontextmanager
import json
from types import MappingProxyType
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock, patch

from google.genai._api_client import HttpRequest, HttpResponse
from google.genai.types import HttpOptionsOrDict, LiveServerMessage
from google.genai.voices import VoiceListResponse
import httpx
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.google_generative_ai_conversation.const import (
    CONF_USE_GOOGLE_SEARCH_TOOL,
    DEFAULT_AI_TASK_NAME,
    DEFAULT_CONVERSATION_NAME,
    DEFAULT_EVALUATION_NAME,
    DEFAULT_LIVE_NAME,
    DEFAULT_STT_NAME,
    DEFAULT_TTS_NAME,
    DOMAIN,
    RECOMMENDED_AI_TASK_OPTIONS,
    RECOMMENDED_CONVERSATION_OPTIONS,
    RECOMMENDED_EVALUATION_OPTIONS,
    RECOMMENDED_LIVE_OPTIONS,
    RECOMMENDED_STT_OPTIONS,
    RECOMMENDED_TTS_OPTIONS,
)
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component


@pytest.fixture
def mock_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Mock a config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Google Generative AI Conversation",
        data={
            "api_key": "bla",
        },
        version=2,
        minor_version=6,
        subentries_data=[
            {
                "data": RECOMMENDED_CONVERSATION_OPTIONS,
                "subentry_type": "conversation",
                "title": DEFAULT_CONVERSATION_NAME,
                "subentry_id": "ulid-conversation",
                "unique_id": None,
            },
            {
                "data": RECOMMENDED_STT_OPTIONS,
                "subentry_type": "stt",
                "title": DEFAULT_STT_NAME,
                "subentry_id": "ulid-stt",
                "unique_id": None,
            },
            {
                "data": RECOMMENDED_TTS_OPTIONS,
                "subentry_type": "tts",
                "title": DEFAULT_TTS_NAME,
                "subentry_id": "ulid-tts",
                "unique_id": None,
            },
            {
                "data": RECOMMENDED_AI_TASK_OPTIONS,
                "subentry_type": "ai_task_data",
                "title": DEFAULT_AI_TASK_NAME,
                "subentry_id": "ulid-ai-task",
                "unique_id": None,
            },
            {
                "data": RECOMMENDED_EVALUATION_OPTIONS,
                "subentry_type": "ai_task_evaluate",
                "title": DEFAULT_EVALUATION_NAME,
                "subentry_id": "ulid-ai-task-evaluate",
                "unique_id": None,
            },
        ],
    )
    entry.runtime_data = Mock()
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def mock_config_entry_with_assist(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Mock a config entry with assist."""
    with patch("google.genai.models.AsyncModels.get"):
        hass.config_entries.async_update_subentry(
            mock_config_entry,
            next(iter(mock_config_entry.subentries.values())),
            data={CONF_LLM_HASS_API: llm.LLM_API_ASSIST},
        )
        await hass.async_block_till_done()
    return mock_config_entry


@pytest.fixture
async def mock_config_entry_with_google_search(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Mock a config entry with assist."""
    with patch("google.genai.models.AsyncModels.get"):
        hass.config_entries.async_update_subentry(
            mock_config_entry,
            next(iter(mock_config_entry.subentries.values())),
            data={
                CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
                CONF_USE_GOOGLE_SEARCH_TOOL: True,
            },
        )
        await hass.async_block_till_done()
    return mock_config_entry


@pytest.fixture
async def mock_init_component(
    hass: HomeAssistant, mock_config_entry: ConfigEntry
) -> AsyncGenerator[None]:
    """Initialize integration."""
    with patch("google.genai.models.AsyncModels.get"):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        yield


@pytest.fixture
async def mock_init_live_component(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Set up the integration with a Live agent."""
    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType(RECOMMENDED_LIVE_OPTIONS),
            subentry_type="live",
            title=DEFAULT_LIVE_NAME,
            subentry_id="ulid-live",
            unique_id=None,
        ),
    )
    with patch("google.genai.models.AsyncModels.get"):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()


class MockLiveSession:
    """Live session that answers each model step with prepared messages."""

    def __init__(self) -> None:
        """Initialize the session."""
        self.steps: list[list[LiveServerMessage | Exception] | Exception] = []
        self.send_client_content = AsyncMock()
        self.send_realtime_input = AsyncMock()
        self.send_tool_response = AsyncMock()

    async def receive(self) -> AsyncGenerator[LiveServerMessage]:
        """Yield the messages of the next model step, until its turn completes.

        A step without a completed turn waits for more messages forever.
        """
        step = self.steps.pop(0) if self.steps else []
        if isinstance(step, Exception):
            raise step
        for message in step:
            # Like waiting for the websocket
            await asyncio.sleep(0)
            if isinstance(message, Exception):
                raise message
            yield message
        if not (
            step
            and isinstance(step[-1], LiveServerMessage)
            and step[-1].server_content is not None
            and step[-1].server_content.turn_complete
        ):
            await asyncio.Event().wait()


@pytest.fixture
def mock_live_session() -> MockLiveSession:
    """Return the Live session of the agent."""
    return MockLiveSession()


@pytest.fixture
def mock_live_connect(mock_live_session: MockLiveSession) -> Generator[MagicMock]:
    """Mock connecting to the Live API."""

    @asynccontextmanager
    async def connect(**kwargs: object) -> AsyncIterator[MockLiveSession]:
        yield mock_live_session

    with patch(
        "google.genai.live.AsyncLive.connect", MagicMock(side_effect=connect)
    ) as mock_connect:
        yield mock_connect


@pytest.fixture(autouse=True)
async def setup_ha(hass: HomeAssistant) -> None:
    """Set up Home Assistant."""
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture
def mock_chat_create() -> Generator[AsyncMock]:
    """Mock stream response."""

    async def mock_generator(stream):
        for value in stream:
            yield value

    mock_send_message_stream = AsyncMock()
    mock_send_message_stream.side_effect = lambda **kwargs: mock_generator(
        mock_send_message_stream.return_value.pop(0)
    )

    with patch(
        "google.genai.chats.AsyncChats.create",
        return_value=AsyncMock(send_message_stream=mock_send_message_stream),
    ) as mock_create:
        yield mock_create


@pytest.fixture
def mock_send_message_stream(mock_chat_create) -> Generator[AsyncMock]:
    """Mock stream response."""
    return mock_chat_create.return_value.send_message_stream


@pytest.fixture
def mock_generate_content() -> Generator[AsyncMock]:
    """Mock generate_content response."""
    with patch(
        "google.genai.models.AsyncModels.generate_content",
    ) as mock:
        yield mock


@pytest.fixture
def mock_genai_transport() -> Generator[AsyncMock]:
    """Capture real SDK request construction, without making HTTP requests."""
    mock = AsyncMock()
    mock.return_value = [
        {
            "candidates": [
                {
                    "content": {"role": "model", "parts": [{"text": "Done"}]},
                    "finishReason": "STOP",
                }
            ]
        }
    ]

    async def request(
        http_request: HttpRequest,
        http_options: HttpOptionsOrDict | None = None,
        stream: bool = False,
    ) -> HttpResponse:
        return HttpResponse({}, [json.dumps(mock.return_value.pop(0))])

    mock.side_effect = request
    with patch("google.genai._api_client.BaseApiClient._async_request", mock):
        yield mock


@pytest.fixture
def mock_genai_interactions_transport() -> Generator[Mock]:
    """Capture real SDK Interactions request construction, without HTTP requests."""
    mock = Mock()

    async def send(
        self: httpx.AsyncClient, request: httpx.Request, **kwargs: object
    ) -> httpx.Response:
        mock(request)
        return httpx.Response(
            200,
            json={
                "id": "interaction-id",
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": "Done"}],
                    }
                ],
            },
            request=request,
        )

    with patch("httpx.AsyncClient.send", send):
        yield mock


@pytest.fixture(autouse=True)
def mock_genai_voices() -> Generator[Mock]:
    """Avoid loading the voice library from the real API."""
    with patch("google.genai.Client.voices", new_callable=PropertyMock) as mock:
        mock.return_value.list.return_value = VoiceListResponse(voices=[])
        yield mock.return_value.list
