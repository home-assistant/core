"""Test the LiteLLM config flow."""

from typing import Any
from unittest.mock import AsyncMock, patch

import httpx2
from openai import (
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    PermissionDeniedError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.litellm.config_flow import (
    REASONING_EFFORT_UNSET,
    CannotConnect,
    InvalidAuth,
)
from homeassistant.components.litellm.const import (
    CONF_PROMPT,
    CONF_REASONING_EFFORT,
    CONF_STT_CUSTOM_PROMPT_KEYWORDS,
    CONF_STT_KEYWORDS,
    CONF_STT_PROMPT,
    CONF_TTS_PREFERRED_FORMAT,
    CONF_TTS_VOICE,
    CONF_WEB_SEARCH,
    DEFAULT_TTS_FORMAT,
    DOMAIN,
    SUPPORTED_TTS_FORMATS,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HEADERS,
    CONF_LLM_HASS_API,
    CONF_MODEL,
    CONF_URL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import llm

from . import get_subentry_id, setup_integration
from .conftest import TEST_URL, models_response

CONVERSATION_MODEL_OPTIONS = [
    {"value": "gpt-3.5-turbo", "label": "gpt-3.5-turbo"},
    {"value": "gpt-4", "label": "gpt-4"},
]


@pytest.mark.usefixtures("mock_setup_entry", "mock_models")
@pytest.mark.parametrize(
    "url_input",
    ["http://localhost:4000", "http://localhost:4000/", TEST_URL, f"{TEST_URL}/"],
)
async def test_full_flow(hass: HomeAssistant, url_input: str) -> None:
    """Test the full config flow normalizes the URL and stores the key."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: url_input, CONF_API_KEY: "bla"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "localhost"
    assert result["data"] == {CONF_URL: TEST_URL, CONF_API_KEY: "bla"}


@pytest.mark.usefixtures("mock_setup_entry", "mock_models")
async def test_full_flow_without_api_key(hass: HomeAssistant) -> None:
    """Test the config flow works without an API key."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "http://localhost:4000"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_URL: TEST_URL}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_full_flow_with_headers(hass: HomeAssistant) -> None:
    """Test the config flow stores the custom HTTP headers."""
    headers = {"x-bf-dim-user": "alice"}

    with patch(
        "homeassistant.components.litellm.config_flow._get_models",
        new_callable=AsyncMock,
        return_value=["gpt-4"],
    ) as mock_get_models:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_URL: "http://localhost:4000",
                CONF_API_KEY: "bla",
                CONF_HEADERS: headers,
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_URL: TEST_URL,
        CONF_API_KEY: "bla",
        CONF_HEADERS: headers,
    }
    assert mock_get_models.call_args.kwargs["headers"] == headers


@pytest.mark.usefixtures("mock_setup_entry")
async def test_full_flow_passes_headers_to_model_client(
    hass: HomeAssistant,
) -> None:
    """Test the header reaches the OpenAI client used to discover models."""
    headers = {"x-bf-dim-user": "alice"}

    with patch(
        "homeassistant.components.litellm.config_flow.AsyncOpenAI"
    ) as mock_client:
        mock_client.return_value.with_options.return_value.models.list.side_effect = (
            lambda *args, **kwargs: models_response("gpt-4")
        )

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_URL: "http://localhost:4000", CONF_HEADERS: headers},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_client.call_args.kwargs["default_headers"] == headers


@pytest.mark.usefixtures("mock_setup_entry", "mock_models")
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"invalid name": "value"}, id="space_in_name"),
        pytest.param({" X-Test": "value"}, id="leading_space_in_name"),
        pytest.param({"": "value"}, id="empty_name"),
        pytest.param({"X-Test": "line\nbreak"}, id="line_break_in_value"),
        pytest.param({"X-Test": "value\r\n"}, id="trailing_line_break_in_value"),
        pytest.param({"X-Test": "J\u00e4nek"}, id="non_ascii_value"),
        pytest.param(["X-Test", "value"], id="non_empty_list"),
        pytest.param([], id="empty_list"),
        pytest.param(False, id="false"),
        pytest.param(0, id="zero"),
        pytest.param("", id="empty_string"),
        pytest.param({1: "value"}, id="non_string_name"),
        pytest.param({"X-Test": 1}, id="non_string_value"),
    ],
)
async def test_invalid_headers(hass: HomeAssistant, headers: Any) -> None:
    """Test the config flow rejects malformed custom HTTP headers."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: "http://localhost:4000", CONF_HEADERS: headers},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_headers"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "http://localhost:4000"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry", "mock_models")
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        pytest.param(
            {"X-Test": " alice "},
            {"X-Test": "alice"},
            id="strips_surrounding_whitespace",
        ),
        pytest.param({"X-Test": "a\tb"}, {"X-Test": "a\tb"}, id="allows_tabs"),
    ],
)
async def test_valid_headers_are_stored(
    hass: HomeAssistant, headers: dict[str, str], expected: dict[str, str]
) -> None:
    """Test valid custom HTTP headers are normalized before storing."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: "http://localhost:4000", CONF_HEADERS: headers},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_URL: TEST_URL, CONF_HEADERS: expected}


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (InvalidAuth, "invalid_auth"),
        (CannotConnect, "cannot_connect"),
        (Exception, "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_errors(
    hass: HomeAssistant,
    exception: Exception,
    error: str,
) -> None:
    """Test we handle errors and can recover."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with patch(
        "homeassistant.components.litellm.config_flow._get_models",
        new_callable=AsyncMock,
    ) as mock_get_models:
        mock_get_models.side_effect = exception

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: "http://localhost:4000", CONF_API_KEY: "bla"}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": error}

        mock_get_models.side_effect = None
        mock_get_models.return_value = {"gpt-3.5-turbo": {}}

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: "http://localhost:4000", CONF_API_KEY: "bla"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


def _status_error(
    error: type[AuthenticationError | PermissionDeniedError], status_code: int
) -> AuthenticationError | PermissionDeniedError:
    """Build an OpenAI status error backed by a real httpx response."""
    return error(
        response=httpx2.Response(
            status_code=status_code, request=httpx2.Request("GET", TEST_URL)
        ),
        body=None,
        message="error",
    )


@pytest.mark.usefixtures("mock_setup_entry", "mock_models")
@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (_status_error(AuthenticationError, 401), "invalid_auth"),
        (_status_error(PermissionDeniedError, 403), "invalid_auth"),
        (APIConnectionError(request=httpx2.Request("GET", TEST_URL)), "cannot_connect"),
        (APITimeoutError(request=httpx2.Request("GET", TEST_URL)), "cannot_connect"),
    ],
)
async def test_user_step_proxy_errors(
    hass: HomeAssistant,
    side_effect: Exception,
    error: str,
) -> None:
    """Test the user step surfaces errors raised by the OpenAI client."""
    with patch(
        "homeassistant.components.litellm.config_flow.AsyncOpenAI"
    ) as mock_client:
        mock_client.return_value.with_options.return_value.models.list.side_effect = (
            side_effect
        )

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: "http://localhost:4000", CONF_API_KEY: "bla"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "http://localhost:4000", CONF_API_KEY: "bla"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_duplicate_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test aborting the flow if an entry with the same URL already exists."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "http://localhost:4000", CONF_API_KEY: "other"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_openai_client")
async def test_subentry_uses_custom_headers(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the subentry model lookup sends the custom HTTP headers."""
    headers = {"x-bf-dim-user": "alice"}
    await setup_integration(hass, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_HEADERS: headers}
    )
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.litellm.config_flow._get_models",
        new_callable=AsyncMock,
        return_value=["gpt-4"],
    ) as mock_get_models:
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "conversation"),
            context={"source": SOURCE_USER},
        )

    assert result["type"] is FlowResultType.FORM
    assert mock_get_models.call_args.kwargs["headers"] == headers


@pytest.mark.parametrize("subentry_type", ["ai_task_evaluate", "stt", "tts"])
@pytest.mark.parametrize(
    ("exception", "reason"),
    [
        (InvalidAuth(), "invalid_auth"),
        (CannotConnect(), "cannot_connect"),
        (Exception("unexpected"), "unknown"),
    ],
)
async def test_model_subentry_exceptions(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
    exception: Exception,
    reason: str,
) -> None:
    """Test model subentry flows abort when models cannot be fetched."""
    await setup_integration(hass, mock_config_entry)

    with patch(
        "homeassistant.components.litellm.config_flow._get_models",
        new_callable=AsyncMock,
        side_effect=exception,
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, subentry_type),
            context={"source": SOURCE_USER},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("mock_models")
async def test_create_stt_subentry(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating an STT subentry."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "stt"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_MODEL: "gpt-4", CONF_STT_CUSTOM_PROMPT_KEYWORDS: False},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "gpt-4"
    assert result["data"] == {
        CONF_MODEL: "gpt-4",
        CONF_STT_CUSTOM_PROMPT_KEYWORDS: False,
    }

    subentry_id = get_subentry_id(mock_config_entry, "stt")
    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_MODEL: "gpt-4", CONF_STT_CUSTOM_PROMPT_KEYWORDS: False},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
async def test_create_ai_task_evaluate_subentry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test creating an AI task evaluation subentry and changing its model."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_evaluate"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "openai/gpt-6-luna"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "openai/gpt-6-luna"
    assert result["data"] == {CONF_MODEL: "openai/gpt-6-luna"}

    subentry_id = get_subentry_id(mock_config_entry, "ai_task_evaluate")
    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "gpt-3.5-turbo"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = mock_config_entry.subentries[subentry_id]
    assert subentry.title == "gpt-3.5-turbo"
    assert subentry.data == {CONF_MODEL: "gpt-3.5-turbo"}


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
async def test_create_tts_subentry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test creating a TTS subentry and changing its voice and format."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    schema = result["data_schema"].schema
    format_key = next(k for k in schema if k == CONF_TTS_PREFERRED_FORMAT)
    assert format_key.default() == DEFAULT_TTS_FORMAT
    assert schema[format_key].config["options"] == SUPPORTED_TTS_FORMATS

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-4",
            CONF_TTS_VOICE: "alloy",
            CONF_TTS_PREFERRED_FORMAT: "wav",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "gpt-4"
    assert result["data"] == {
        CONF_MODEL: "gpt-4",
        CONF_TTS_VOICE: "alloy",
        CONF_TTS_PREFERRED_FORMAT: "wav",
    }

    subentry_id = get_subentry_id(mock_config_entry, "tts")
    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    format_key = next(k for k in schema if k == CONF_TTS_PREFERRED_FORMAT)
    assert format_key.default() == "wav"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-4",
            CONF_TTS_VOICE: "af_bella",
            CONF_TTS_PREFERRED_FORMAT: "opus",
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[subentry_id].data == {
        CONF_MODEL: "gpt-4",
        CONF_TTS_VOICE: "af_bella",
        CONF_TTS_PREFERRED_FORMAT: "opus",
    }


async def _create_stt_with_hints(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> str:
    """Create an STT subentry with both optional hints enabled."""
    await setup_integration(hass, mock_config_entry)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "stt"), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-4",
            CONF_STT_CUSTOM_PROMPT_KEYWORDS: True,
            CONF_STT_PROMPT: "Old prompt",
            CONF_STT_KEYWORDS: "Old, keywords",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    return get_subentry_id(mock_config_entry, "stt")


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
@pytest.mark.parametrize(
    ("hints", "expected_hints"),
    [
        pytest.param({}, {}, id="clear-both-omitted"),
        pytest.param(
            {CONF_STT_KEYWORDS: "Old, keywords"},
            {CONF_STT_KEYWORDS: "Old, keywords"},
            id="clear-prompt",
        ),
        pytest.param(
            {CONF_STT_PROMPT: "Old prompt"},
            {CONF_STT_PROMPT: "Old prompt"},
            id="clear-keywords",
        ),
        pytest.param(
            {CONF_STT_PROMPT: "", CONF_STT_KEYWORDS: ""},
            {},
            id="clear-both-empty",
        ),
        pytest.param(
            {CONF_STT_PROMPT: "New prompt", CONF_STT_KEYWORDS: "New, keywords"},
            {CONF_STT_PROMPT: "New prompt", CONF_STT_KEYWORDS: "New, keywords"},
            id="edit-both",
        ),
    ],
)
async def test_reconfigure_stt_hints(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hints: dict[str, str],
    expected_hints: dict[str, str],
) -> None:
    """Test saved STT hints reflect the submitted form fields."""
    subentry_id = await _create_stt_with_hints(hass, mock_config_entry)

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-4",
            CONF_STT_CUSTOM_PROMPT_KEYWORDS: True,
            **hints,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[subentry_id].data == {
        CONF_MODEL: "gpt-4",
        CONF_STT_CUSTOM_PROMPT_KEYWORDS: True,
        **expected_hints,
    }


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
async def test_reconfigure_stt_disable_hints(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test disabling hints does not save the hidden STT fields."""
    subentry_id = await _create_stt_with_hints(hass, mock_config_entry)

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-4",
            CONF_STT_CUSTOM_PROMPT_KEYWORDS: False,
            CONF_STT_PROMPT: "New prompt",
            CONF_STT_KEYWORDS: "New, keywords",
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[subentry_id].data == {
        CONF_MODEL: "gpt-4",
        CONF_STT_CUSTOM_PROMPT_KEYWORDS: False,
    }


@pytest.mark.usefixtures("mock_models")
@pytest.mark.parametrize("enable_web_search", [False, True])
async def test_create_conversation_agent(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    enable_web_search: bool,
) -> None:
    """Test creating a conversation agent."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    schema = result["data_schema"].schema
    assert schema["model"].config["options"] == CONVERSATION_MODEL_OPTIONS
    key = next(k for k in schema if k == CONF_LLM_HASS_API)
    assert key.default() == [llm.LLM_API_ASSIST]
    key = next(k for k in schema if k == CONF_WEB_SEARCH)
    assert key.default() is False

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-3.5-turbo",
            CONF_PROMPT: "you are an assistant",
            CONF_LLM_HASS_API: ["assist"],
            CONF_WEB_SEARCH: enable_web_search,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "gpt-3.5-turbo"
    assert result["data"] == {
        CONF_MODEL: "gpt-3.5-turbo",
        CONF_PROMPT: "you are an assistant",
        CONF_LLM_HASS_API: ["assist"],
        CONF_WEB_SEARCH: enable_web_search,
    }


@pytest.mark.usefixtures("mock_models")
async def test_create_conversation_agent_no_control(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating a conversation agent without control over the LLM API."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": SOURCE_USER},
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-3.5-turbo",
            CONF_PROMPT: "you are an assistant",
            CONF_LLM_HASS_API: [],
            CONF_WEB_SEARCH: False,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_MODEL: "gpt-3.5-turbo",
        CONF_PROMPT: "you are an assistant",
        CONF_LLM_HASS_API: [],
        CONF_WEB_SEARCH: False,
    }


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
@pytest.mark.parametrize(
    "proxy_models",
    [
        (
            "gpt-4o",
            "whisper-1",
            "tts-1",
            "text-embedding-3-small",
            "decider",
            "judge",
            "kokoro",
            "gpt-4o-alias",
        )
    ],
)
@pytest.mark.parametrize(
    "proxy_model_modes",
    [
        {
            "gpt-4o": "chat",
            "whisper-1": "audio_transcription",
            "tts-1": "audio_speech",
            "text-embedding-3-small": "embedding",
            "decider": "decisions",
            "judge": "evaluation",
            "kokoro": None,
        }
    ],
)
@pytest.mark.parametrize(
    ("subentry_type", "expected_models"),
    [
        pytest.param(
            "ai_task_evaluate",
            ["decider", "judge", "kokoro", "gpt-4o-alias"],
            id="ai_task_evaluate",
        ),
        pytest.param(
            "conversation", ["gpt-4o", "kokoro", "gpt-4o-alias"], id="conversation"
        ),
        pytest.param("stt", ["whisper-1", "kokoro", "gpt-4o-alias"], id="stt"),
        pytest.param("tts", ["tts-1", "kokoro", "gpt-4o-alias"], id="tts"),
    ],
)
async def test_subentry_model_options_by_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
    expected_models: list[str],
) -> None:
    """Test the model dropdown lists the models of the subentry's modes.

    Models without a mode, or missing from `/model/info`, stay in every list.
    """
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"].schema["model"].config["options"] == [
        {"value": model, "label": model} for model in expected_models
    ]


@pytest.mark.usefixtures("mock_openai_client")
@pytest.mark.parametrize("proxy_models", [("gpt-4o", "whisper-1")])
@pytest.mark.parametrize("proxy_model_modes", [{"whisper-1": "audio_transcription"}])
@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(_status_error(AuthenticationError, 401), id="auth"),
        pytest.param(
            APIConnectionError(request=httpx2.Request("GET", TEST_URL)),
            id="connection",
        ),
    ],
)
async def test_subentry_model_options_without_modes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_models: AsyncMock,
    side_effect: Exception,
) -> None:
    """Test the model dropdown lists every model when `/model/info` fails."""
    await setup_integration(hass, mock_config_entry)
    mock_models.get.side_effect = side_effect

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"].schema["model"].config["options"] == [
        {"value": "gpt-4o", "label": "gpt-4o"},
        {"value": "whisper-1", "label": "whisper-1"},
    ]


@pytest.mark.usefixtures("mock_openai_client")
@pytest.mark.parametrize("proxy_models", [("gpt-4o", "whisper-1")])
@pytest.mark.parametrize(
    "model_info",
    [
        "<!doctype html><html></html>",
        {},
        [],
        {"data": "not-a-list"},
        {"data": ["gpt-4o"]},
        {"data": [None]},
        {"data": [{"id": "gpt-4o"}]},
        {"data": [{"model_name": "gpt-4o", "model_info": "not-a-dict"}]},
        {"data": [{"model_name": "gpt-4o", "model_info": {"mode": []}}]},
        {"data": [{"model_name": "gpt-4o", "model_info": {"mode": 1}}]},
    ],
)
async def test_subentry_model_options_with_unreadable_model_info(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_models: AsyncMock,
    model_info: Any,
) -> None:
    """Test every model stays selectable when `/model/info` is unusable.

    A backend that is not a LiteLLM proxy may answer the endpoint with
    something other than the LiteLLM deployment list, such as its web page.
    """
    await setup_integration(hass, mock_config_entry)
    mock_models.get.return_value = model_info

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"].schema["model"].config["options"] == [
        {"value": "gpt-4o", "label": "gpt-4o"},
        {"value": "whisper-1", "label": "whisper-1"},
    ]


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
async def test_create_conversation_subentry_with_reasoning_effort(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the reasoning effort is offered and stored on the conversation agent."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert "reasoning_effort" in result["data_schema"].schema

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-4",
            CONF_PROMPT: "You are a helpful assistant.",
            CONF_REASONING_EFFORT: "none",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_REASONING_EFFORT] == "none"


@pytest.mark.usefixtures("mock_models")
@pytest.mark.parametrize(
    "conversation_subentry_data",
    [
        {
            CONF_MODEL: "gpt-3.5-turbo",
            CONF_PROMPT: "You are a helpful assistant.",
            CONF_REASONING_EFFORT: "none",
        }
    ],
)
async def test_reconfigure_conversation_agent_clears_reasoning_effort(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the proxy default removes a saved reasoning effort."""
    await setup_integration(hass, mock_config_entry)

    subentry_id = get_subentry_id(mock_config_entry, "conversation")
    assert (
        mock_config_entry.subentries[subentry_id].data[CONF_REASONING_EFFORT] == "none"
    )

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-4",
            CONF_PROMPT: "updated prompt",
            CONF_REASONING_EFFORT: REASONING_EFFORT_UNSET,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert CONF_REASONING_EFFORT not in mock_config_entry.subentries[subentry_id].data


@pytest.mark.parametrize(
    ("exception", "reason"),
    [
        (InvalidAuth, "invalid_auth"),
        (CannotConnect, "cannot_connect"),
        (Exception, "unknown"),
    ],
)
async def test_subentry_exceptions(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    reason: str,
) -> None:
    """Test subentry flow aborts on errors fetching models."""
    await setup_integration(hass, mock_config_entry)

    with patch(
        "homeassistant.components.litellm.config_flow._get_models",
        new_callable=AsyncMock,
        side_effect=exception,
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "conversation"),
            context={"source": SOURCE_USER},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
@pytest.mark.parametrize(
    ("subentry_type", "options"),
    [
        ("conversation", {CONF_WEB_SEARCH: False}),
        ("ai_task_evaluate", {}),
        ("stt", {}),
        ("tts", {CONF_TTS_VOICE: "alloy", CONF_TTS_PREFERRED_FORMAT: "wav"}),
    ],
)
async def test_reconfigure_keeps_custom_title(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
    options: dict[str, Any],
) -> None:
    """Test changing the model of a renamed subentry keeps its title."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": SOURCE_USER},
    )
    await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "gpt-4", **options}
    )
    subentry = list(mock_config_entry.subentries.values())[-1]
    assert subentry.title == "gpt-4"
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, title="Kitchen helper"
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "gpt-3.5-turbo", **options}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = mock_config_entry.subentries[subentry.subentry_id]
    assert subentry.title == "Kitchen helper"
    assert subentry.data[CONF_MODEL] == "gpt-3.5-turbo"


@pytest.mark.usefixtures("mock_models")
async def test_reconfigure_conversation_agent(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring a conversation agent."""
    await setup_integration(hass, mock_config_entry)

    subentry_id = get_subentry_id(mock_config_entry, "conversation")

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-4",
            CONF_PROMPT: "updated prompt",
            CONF_LLM_HASS_API: ["assist"],
            CONF_WEB_SEARCH: True,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    subentry = mock_config_entry.subentries[subentry_id]
    assert subentry.title == "gpt-4"
    assert subentry.data[CONF_MODEL] == "gpt-4"
    assert subentry.data[CONF_PROMPT] == "updated prompt"
    assert subentry.data[CONF_LLM_HASS_API] == ["assist"]
    assert subentry.data[CONF_WEB_SEARCH] is True


@pytest.mark.usefixtures("mock_models")
async def test_reconfigure_conversation_agent_web_search_default(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test web search defaults when reconfiguring legacy and enabled subentries."""
    await setup_integration(hass, mock_config_entry)

    subentry_id = get_subentry_id(mock_config_entry, "conversation")
    subentry = mock_config_entry.subentries[subentry_id]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            key: value for key, value in subentry.data.items() if key != CONF_WEB_SEARCH
        },
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_WEB_SEARCH)
    assert key.default() is False

    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_WEB_SEARCH: True},
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_WEB_SEARCH)
    assert key.default() is True


@pytest.mark.usefixtures("mock_models")
async def test_reconfigure_conversation_agent_disable_llm_api(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unchecking all LLM APIs is remembered when reopening the form."""
    await setup_integration(hass, mock_config_entry)

    subentry_id = get_subentry_id(mock_config_entry, "conversation")

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "gpt-4",
            CONF_PROMPT: "updated prompt",
            CONF_LLM_HASS_API: [],
            CONF_WEB_SEARCH: False,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[subentry_id].data[CONF_LLM_HASS_API] == []

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_LLM_HASS_API)
    assert key.default() == []


@pytest.mark.parametrize(
    "subentry_type", ["ai_task_evaluate", "conversation", "stt", "tts"]
)
async def test_reconfigure_entry_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
) -> None:
    """Test reconfiguring aborts when the main entry is not loaded."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.parametrize(
    ("current_llm_apis", "suggested_llm_apis", "expected_options"),
    [
        (["assist"], ["assist"], ["assist", "homeassistant"]),
        (["non-existent"], [], ["assist", "homeassistant"]),
        (["assist", "non-existent"], ["assist"], ["assist", "homeassistant"]),
        pytest.param(
            ["homeassistant"],
            ["homeassistant"],
            ["assist", "homeassistant"],
            id="homeassistant_list",
        ),
    ],
)
@pytest.mark.usefixtures("mock_models")
async def test_reconfigure_conversation_subentry_llm_api_schema(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    current_llm_apis: list[str],
    suggested_llm_apis: list[str],
    expected_options: list[str],
) -> None:
    """Test llm_hass_api field values when reconfiguring a conversation subentry."""
    await setup_integration(hass, mock_config_entry)

    subentry_id = get_subentry_id(mock_config_entry, "conversation")
    subentry = mock_config_entry.subentries[subentry_id]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_LLM_HASS_API: current_llm_apis},
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_LLM_HASS_API)
    assert key.default() == suggested_llm_apis

    field_schema = schema[key]
    assert field_schema.config
    assert [
        opt["value"] for opt in field_schema.config.get("options")
    ] == expected_options


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
async def test_reconfigure_entry_headers(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring the proxy connection stores custom HTTP headers."""
    await setup_integration(hass, mock_config_entry)
    headers = {"x-bf-dim-user": "alice"}

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_URL: TEST_URL, CONF_API_KEY: "bla", CONF_HEADERS: headers},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # A loaded entry has an update listener, so no extra reload is scheduled
    mock_schedule_reload.assert_not_called()
    assert mock_config_entry.data == {
        CONF_URL: TEST_URL,
        CONF_API_KEY: "bla",
        CONF_HEADERS: headers,
    }


@pytest.mark.usefixtures("mock_models")
async def test_reconfigure_schedules_reload_without_listener(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring reloads an entry that never registered a listener."""
    mock_config_entry.add_to_hass(hass)

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        result = await mock_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: TEST_URL, CONF_API_KEY: "bla"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    mock_schedule_reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
async def test_reconfigure_unchanged_schedules_reload(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test an unchanged reconfiguration still reloads the loaded entry."""
    await setup_integration(hass, mock_config_entry)

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        result = await mock_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: TEST_URL, CONF_API_KEY: "bla"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    mock_schedule_reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
async def test_reconfigure_entry_removes_headers(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test leaving the custom HTTP headers empty removes them."""
    await setup_integration(hass, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_HEADERS: {"x-bf-dim-user": "alice"}},
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: TEST_URL, CONF_API_KEY: "bla"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {CONF_URL: TEST_URL, CONF_API_KEY: "bla"}


@pytest.mark.usefixtures("mock_openai_client")
@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (InvalidAuth, "invalid_auth"),
        (CannotConnect, "cannot_connect"),
        (Exception, "unknown"),
    ],
)
async def test_reconfigure_entry_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    exception: type[Exception],
    error: str,
) -> None:
    """Test reconfiguration errors and recovery."""
    await setup_integration(hass, mock_config_entry)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.litellm.config_flow._get_models",
        new_callable=AsyncMock,
        side_effect=exception,
    ) as mock_get_models:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: TEST_URL, CONF_API_KEY: "bla"}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": error}

        mock_get_models.side_effect = None
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: TEST_URL, CONF_API_KEY: "bla"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
async def test_reconfigure_entry_duplicate_url(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring to another entry's URL aborts."""
    await setup_integration(hass, mock_config_entry)
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="other",
        data={CONF_URL: "http://other:4000/v1", CONF_API_KEY: "other"},
    )
    other_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: "http://other:4000", CONF_API_KEY: "bla"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_openai_client", "mock_models")
async def test_reconfigure_entry_invalid_headers(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring rejects malformed custom HTTP headers."""
    await setup_integration(hass, mock_config_entry)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: TEST_URL, CONF_HEADERS: {"invalid name": "value"}},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_headers"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: TEST_URL, CONF_API_KEY: "bla"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("mock_setup_entry", "mock_models")
async def test_reauth_flow(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the reauthentication flow."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"] == {
        "name": "localhost:4000",
        CONF_URL: TEST_URL,
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {CONF_URL: TEST_URL, CONF_API_KEY: "new-key"}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_flow_with_custom_headers(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reauthentication sends and preserves stored custom HTTP headers."""
    headers = {"x-bf-dim-user": "alice"}
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_HEADERS: headers}
    )

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    with patch(
        "homeassistant.components.litellm.config_flow.AsyncOpenAI"
    ) as mock_client:
        mock_client.return_value.with_options.return_value.models.list.side_effect = (
            lambda *args, **kwargs: models_response("gpt-4")
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new-key"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_client.call_args.kwargs["default_headers"] == headers
    assert mock_config_entry.data == {
        CONF_URL: TEST_URL,
        CONF_API_KEY: "new-key",
        CONF_HEADERS: headers,
    }


@pytest.mark.parametrize(
    "api_key",
    [
        pytest.param("new-key", id="new_key"),
        pytest.param("bla", id="same_key"),
    ],
)
@pytest.mark.usefixtures("mock_models")
async def test_reauth_flow_loaded_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    api_key: str,
) -> None:
    """Test reauthenticating a loaded entry reloads it once."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    result = await mock_config_entry.start_reauth_flow(hass)
    mock_openai_client.with_options.reset_mock()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: api_key}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {CONF_URL: TEST_URL, CONF_API_KEY: api_key}
    assert mock_config_entry.state is ConfigEntryState.LOADED
    # Each setup pings the proxy once, so one call means one reload
    mock_openai_client.with_options.assert_called_once()


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        pytest.param(InvalidAuth, "invalid_auth", id="invalid_auth"),
        pytest.param(CannotConnect, "cannot_connect", id="cannot_connect"),
        pytest.param(Exception, "unknown", id="unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_flow_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    exception: type[Exception],
    error: str,
) -> None:
    """Test reauthentication errors and recovery."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)

    with patch(
        "homeassistant.components.litellm.config_flow._get_models",
        new_callable=AsyncMock,
        side_effect=exception,
    ) as mock_get_models:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new-key"}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"
        assert result["errors"] == {"base": error}

        mock_get_models.side_effect = None
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new-key"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {CONF_URL: TEST_URL, CONF_API_KEY: "new-key"}
