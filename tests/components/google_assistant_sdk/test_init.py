"""Tests for Google Assistant SDK."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import timedelta
import http
import time
from typing import Any
from unittest.mock import MagicMock, call, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from gassist_text import AssistEvent, DialogStateEvent, MicrophoneMode
from grpc import RpcError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components import conversation
from homeassistant.components.google_assistant_sdk import DOMAIN
from homeassistant.components.google_assistant_sdk.const import SUPPORTED_LANGUAGE_CODES
from homeassistant.components.google_assistant_sdk.conversation import (
    UNLOAD_CLOSE_TIMEOUT,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import chat_session, entity_registry as er
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)
from homeassistant.setup import async_setup_component

from .conftest import (
    ACCESS_TOKEN,
    ComponentSetup,
    ExpectedCredentials,
    MockAssistantClient,
)


async def fetch_api_url(hass_client, url):
    """Fetch an API URL and return HTTP status and contents."""
    client = await hass_client()
    response = await client.get(url)
    contents = await response.read()
    return response.status, contents


async def test_setup_success(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    config_entry: MockConfigEntry,
) -> None:
    """Test successful setup, unload, and re-setup."""
    # Initial setup
    await setup_integration()
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.services.has_service(DOMAIN, "send_text_command")

    # Unload the entry
    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.data.get(DOMAIN)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert hass.services.has_service(DOMAIN, "send_text_command")

    # Re-setup the entry
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.services.has_service(DOMAIN, "send_text_command")


@pytest.mark.parametrize("expires_at", [time.time() - 3600], ids=["expired"])
async def test_expired_token_refresh_success(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    """Test expired token is refreshed."""

    aioclient_mock.post(
        "https://oauth2.googleapis.com/token",
        json={
            "access_token": "updated-access-token",
            "refresh_token": "updated-refresh-token",
            "expires_at": time.time() + 3600,
            "expires_in": 3600,
        },
    )

    await setup_integration()

    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.data["token"]["access_token"] == "updated-access-token"
    assert config_entry.data["token"]["expires_in"] == 3600


@pytest.mark.parametrize(
    ("expires_at", "status", "expected_state"),
    [
        (
            time.time() - 3600,
            http.HTTPStatus.UNAUTHORIZED,
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            time.time() - 3600,
            http.HTTPStatus.INTERNAL_SERVER_ERROR,
            ConfigEntryState.SETUP_RETRY,
        ),
    ],
    ids=["failure_requires_reauth", "transient_failure"],
)
async def test_expired_token_refresh_failure(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    aioclient_mock: AiohttpClientMocker,
    status: http.HTTPStatus,
    expected_state: ConfigEntryState,
    config_entry: MockConfigEntry,
) -> None:
    """Test failure while refreshing token with a transient error."""

    aioclient_mock.post(
        "https://oauth2.googleapis.com/token",
        status=status,
    )

    await setup_integration()

    # Verify a transient failure has occurred
    assert config_entry.state is expected_state


@pytest.mark.parametrize("expires_at", [time.time() - 3600], ids=["expired"])
async def test_setup_client_error(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    """Test setup handling aiohttp.ClientError."""
    aioclient_mock.post(
        "https://oauth2.googleapis.com/token",
        exc=aiohttp.ClientError,
    )

    await setup_integration()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN, "send_text_command", {"command": "some command"}, blocking=True
        )
    assert exc.value.translation_key == "entry_not_loaded"


@pytest.mark.parametrize(
    ("options", "expected_language_code"),
    [
        ({}, "en-US"),
        ({"language_code": "en-US"}, "en-US"),
        ({"language_code": "es-ES"}, "es-ES"),
    ],
    ids=["default", "english", "spanish"],
)
async def test_send_text_command(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    options: dict[str, str],
    expected_language_code: str,
    config_entry: MockConfigEntry,
) -> None:
    """Test service call send_text_command calls TextAssistantAsync."""
    await setup_integration()

    assert config_entry.state is ConfigEntryState.LOADED

    hass.config_entries.async_update_entry(config_entry, options=options)
    await hass.async_block_till_done()

    command = "turn on home assistant unsupported device"
    with patch(
        "homeassistant.components.google_assistant_sdk.helpers.TextAssistantAsync"
    ) as mock_text_assistant:
        await hass.services.async_call(
            DOMAIN,
            "send_text_command",
            {"command": command},
            blocking=True,
        )
    mock_text_assistant.assert_called_once_with(
        ExpectedCredentials(), expected_language_code, audio_out=False
    )
    # pylint:disable-next=unnecessary-dunder-call
    mock_text_assistant.assert_has_calls([call().__aenter__().assist(command)])


async def test_send_text_commands(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    config_entry: MockConfigEntry,
) -> None:
    """Test service call send_text_command calls TextAssistantAsync."""
    await setup_integration()

    assert config_entry.state is ConfigEntryState.LOADED

    command1 = "open the garage door"
    command2 = "1234"
    command1_response = "what's the PIN?"
    command2_response = "opened the garage door"
    with patch(
        "homeassistant.components.google_assistant_sdk.helpers.TextAssistantAsync.assist",
        side_effect=[
            (command1_response, None, None),
            (command2_response, None, None),
        ],
    ) as mock_assist_call:
        response = await hass.services.async_call(
            DOMAIN,
            "send_text_command",
            {"command": [command1, command2]},
            blocking=True,
            return_response=True,
        )
        assert response == {
            "responses": [{"text": command1_response}, {"text": command2_response}]
        }
    mock_assist_call.assert_has_calls([call(command1), call(command2)])


@pytest.mark.parametrize(
    ("status", "requires_reauth"),
    [
        (
            http.HTTPStatus.UNAUTHORIZED,
            True,
        ),
        (
            http.HTTPStatus.INTERNAL_SERVER_ERROR,
            False,
        ),
    ],
    ids=["failure_requires_reauth", "transient_failure"],
)
async def test_send_text_command_expired_token_refresh_failure(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    aioclient_mock: AiohttpClientMocker,
    status: http.HTTPStatus,
    requires_reauth: ConfigEntryState,
    config_entry: MockConfigEntry,
) -> None:
    """Test failure refreshing token in send_text_command."""
    await async_setup_component(hass, "homeassistant", {})
    await setup_integration()

    assert config_entry.state is ConfigEntryState.LOADED

    config_entry.data["token"]["expires_at"] = time.time() - 3600
    aioclient_mock.post(
        "https://oauth2.googleapis.com/token",
        status=status,
    )

    with pytest.raises(aiohttp.ClientResponseError):
        await hass.services.async_call(
            DOMAIN,
            "send_text_command",
            {"command": "turn on tv"},
            blocking=True,
        )

    assert any(config_entry.async_get_active_flows(hass, {"reauth"})) == requires_reauth


async def test_send_text_command_grpc_error(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
) -> None:
    """Test service call send_text_command when RpcError is raised."""
    await setup_integration()

    command = "turn on home assistant unsupported device"
    with (
        patch(
            "homeassistant.components.google_assistant_sdk.helpers.TextAssistantAsync.assist",
            side_effect=RpcError(),
        ) as mock_assist_call,
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN,
            "send_text_command",
            {"command": command},
            blocking=True,
        )
    mock_assist_call.assert_called_once_with(command)


async def test_send_text_command_media_player(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test send_text_command with media_player."""
    await setup_integration()

    play_media_calls = async_mock_service(hass, "media_player", "play_media")

    command = "tell me a joke"
    media_player = "media_player.office_speaker"
    audio_response1 = b"joke1 audio response bytes"
    audio_response2 = b"joke2 audio response bytes"
    with patch(
        "homeassistant.components.google_assistant_sdk.helpers.TextAssistantAsync.assist",
        side_effect=[
            ("joke1 text", None, audio_response1),
            ("joke2 text", None, audio_response2),
        ],
    ) as mock_assist_call:
        # Run the same command twice, getting different audio response each time.
        await hass.services.async_call(
            DOMAIN,
            "send_text_command",
            {
                "command": command,
                "media_player": media_player,
            },
            blocking=True,
        )
        await hass.services.async_call(
            DOMAIN,
            "send_text_command",
            {
                "command": command,
                "media_player": media_player,
            },
            blocking=True,
        )

    mock_assist_call.assert_has_calls([call(command), call(command)])
    assert len(play_media_calls) == 2
    for play_media_call in play_media_calls:
        assert play_media_call.data["entity_id"] == [media_player]
        assert play_media_call.data["media_content_id"].startswith(
            "/api/google_assistant_sdk/audio/"
        )

    audio_url1 = play_media_calls[0].data["media_content_id"]
    audio_url2 = play_media_calls[1].data["media_content_id"]
    assert audio_url1 != audio_url2

    # Assert that both audio responses can be served
    status, response = await fetch_api_url(hass_client, audio_url1)
    assert status == http.HTTPStatus.OK
    assert response == audio_response1
    status, response = await fetch_api_url(hass_client, audio_url2)
    assert status == http.HTTPStatus.OK
    assert response == audio_response2

    # Assert a nonexistent URL returns 404
    status, _ = await fetch_api_url(
        hass_client, "/api/google_assistant_sdk/audio/nonexistent"
    )
    assert status == http.HTTPStatus.NOT_FOUND

    # Assert that both audio responses can still be served before
    # the 5 minutes expiration
    freezer.tick(timedelta(minutes=4, seconds=59))
    async_fire_time_changed(hass)
    status, response = await fetch_api_url(hass_client, audio_url1)
    assert status == http.HTTPStatus.OK
    assert response == audio_response1
    status, response = await fetch_api_url(hass_client, audio_url2)
    assert status == http.HTTPStatus.OK
    assert response == audio_response2

    # Assert that they cannot be served after the 5 minutes expiration
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    status, _ = await fetch_api_url(hass_client, audio_url1)
    assert status == http.HTTPStatus.NOT_FOUND
    status, _ = await fetch_api_url(hass_client, audio_url2)
    assert status == http.HTTPStatus.NOT_FOUND


async def test_conversation_agent(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    config_entry: MockConfigEntry,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test the Google Assistant SDK conversation agent."""
    await setup_integration()

    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})

    assert config_entry.state is ConfigEntryState.LOADED

    agent = conversation.get_agent_manager(hass).async_get_agent(config_entry.entry_id)
    assert agent is not None
    assert agent.supported_languages == SUPPORTED_LANGUAGE_CODES

    text1 = "tell me a joke"
    text2 = "tell me another one"
    mock_assistant.steps.extend(
        [
            [
                DialogStateEvent(
                    text="Joke 1",
                    conversation_state=b"state-1",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
            [
                DialogStateEvent(
                    text="Joke 2",
                    conversation_state=b"state-2",
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
        ]
    )
    await conversation.async_converse(
        hass, text1, None, Context(), "en-US", config_entry.entry_id
    )
    await conversation.async_converse(
        hass, text2, None, Context(), "en-US", config_entry.entry_id
    )

    # Assert constructor is called only once since it's reused across requests
    mock_assistant.assert_called_once()
    assert mock_assistant_clients[0].received_tokens == [ACCESS_TOKEN, ACCESS_TOKEN]
    assert [c["text_query"] for c in mock_assistant_clients[0].calls] == [text1, text2]
    assert [c["language_code"] for c in mock_assistant_clients[0].calls] == [
        "en-US",
        "en-US",
    ]


async def test_conversation_entity_chat_log(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_assistant: MagicMock,
) -> None:
    """Test the conversation entity stores the answer in the chat log."""
    await setup_integration()

    entity_id = entity_registry.async_get_entity_id(
        Platform.CONVERSATION, DOMAIN, config_entry.entry_id
    )
    assert entity_id is not None

    mock_assistant.steps.append(
        [
            DialogStateEvent(
                text="A joke",
                conversation_state=b"state-1",
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            )
        ]
    )
    result = await conversation.async_converse(
        hass, "tell me a joke", None, Context(), "en-US", entity_id
    )

    assert result.response.speech["plain"]["speech"] == "A joke"
    with (
        chat_session.async_get_chat_session(
            hass, result.conversation_id, context=None
        ) as session,
        conversation.async_get_chat_log(hass, session) as chat_log,
    ):
        assert [(c.role, c.content) for c in chat_log.content[1:]] == [
            ("user", "tell me a joke"),
            ("assistant", "A joke"),
        ]


async def test_conversation_agent_refresh_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    aioclient_mock: AiohttpClientMocker,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test the Google Assistant SDK conversation agent when token is expired."""
    await setup_integration()

    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})

    assert config_entry.state is ConfigEntryState.LOADED

    text1 = "tell me a joke"
    text2 = "tell me another one"
    mock_assistant.steps.extend(
        [
            [
                DialogStateEvent(
                    text="Joke 1",
                    conversation_state=None,
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
            [
                DialogStateEvent(
                    text="Joke 2",
                    conversation_state=None,
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
        ]
    )
    await conversation.async_converse(
        hass, text1, None, Context(), "en-US", config_entry.entry_id
    )

    # Expire the token between requests
    config_entry.data["token"]["expires_at"] = time.time() - 3600
    updated_access_token = "updated-access-token"
    aioclient_mock.post(
        "https://oauth2.googleapis.com/token",
        json={
            "access_token": updated_access_token,
            "refresh_token": "updated-refresh-token",
            "expires_at": time.time() + 3600,
            "expires_in": 3600,
        },
    )

    await conversation.async_converse(
        hass, text2, None, Context(), "en-US", config_entry.entry_id
    )

    # The single client is reused across token refreshes via access_token_provider
    mock_assistant.assert_called_once()
    assert mock_assistant_clients[0].received_tokens == [
        ACCESS_TOKEN,
        updated_access_token,
    ]
    assert [c["text_query"] for c in mock_assistant_clients[0].calls] == [text1, text2]
    mock_assistant_clients[0].close.assert_not_awaited()


async def test_conversation_agent_language_changed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test the conversation agent reuses one client across languages."""
    await setup_integration()

    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})

    assert config_entry.state is ConfigEntryState.LOADED

    text1 = "tell me a joke"
    text2 = "cuéntame un chiste"
    mock_assistant.steps.extend(
        [
            [
                DialogStateEvent(
                    text="Joke",
                    conversation_state=None,
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
            [
                DialogStateEvent(
                    text="Chiste",
                    conversation_state=None,
                    microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
                )
            ],
        ]
    )
    await conversation.async_converse(
        hass, text1, None, Context(), "en-US", config_entry.entry_id
    )
    await conversation.async_converse(
        hass, text2, None, Context(), "es-ES", config_entry.entry_id
    )

    mock_assistant.assert_called_once()
    assert mock_assistant_clients[0].received_tokens == [ACCESS_TOKEN, ACCESS_TOKEN]
    assert [
        (c["language_code"], c["text_query"]) for c in mock_assistant_clients[0].calls
    ] == [
        ("en-US", text1),
        ("es-ES", text2),
    ]
    mock_assistant_clients[0].close.assert_not_awaited()


async def test_conversation_agent_concurrent_requests(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test concurrent conversations share the multiplexed channel without blocking."""
    await setup_integration()

    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})

    assert config_entry.state is ConfigEntryState.LOADED

    both_started = asyncio.Event()
    in_flight = 0

    async def concurrent_stream(**kwargs: Any) -> AsyncGenerator[AssistEvent]:
        nonlocal in_flight
        in_flight += 1
        if in_flight == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=2)
        yield DialogStateEvent(
            text=kwargs["text_query"],
            conversation_state=None,
            microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
        )

    def create_client(
        *, access_token_provider: Callable[[], Awaitable[str]] | None = None
    ) -> MockAssistantClient:
        client = MockAssistantClient(access_token_provider=access_token_provider)
        client.stream_handler = concurrent_stream
        mock_assistant_clients.append(client)
        return client

    mock_assistant.side_effect = create_client
    result1, result2 = await asyncio.gather(
        conversation.async_converse(
            hass, "one", None, Context(), "en-US", config_entry.entry_id
        ),
        conversation.async_converse(
            hass, "two", None, Context(), "es-ES", config_entry.entry_id
        ),
    )

    mock_assistant.assert_called_once()
    assert mock_assistant_clients[0].received_tokens == [ACCESS_TOKEN, ACCESS_TOKEN]
    assert result1.response.speech["plain"]["speech"] == "one"
    assert result2.response.speech["plain"]["speech"] == "two"


async def test_conversation_agent_closed_on_unload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    setup_integration: ComponentSetup,
    mock_assistant: MagicMock,
    mock_assistant_clients: list[MockAssistantClient],
) -> None:
    """Test unloading the entry closes the assistant the agent was holding."""
    await setup_integration()

    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})

    assert config_entry.state is ConfigEntryState.LOADED

    mock_assistant.steps.append(
        [
            DialogStateEvent(
                text="A joke",
                conversation_state=None,
                microphone_mode=MicrophoneMode.CLOSE_MICROPHONE,
            )
        ]
    )
    await conversation.async_converse(
        hass, "tell me a joke", None, Context(), "en-US", config_entry.entry_id
    )
    mock_assistant_clients[0].close.assert_not_awaited()

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.NOT_LOADED
    mock_assistant_clients[0].close.assert_awaited_once_with(grace=UNLOAD_CLOSE_TIMEOUT)


async def test_oauth_implementation_not_available(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test that unavailable OAuth implementation raises ConfigEntryNotReady."""
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.google_assistant_sdk.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
