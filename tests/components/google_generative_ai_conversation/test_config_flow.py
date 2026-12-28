"""Test the Google Generative AI Conversation config flow."""

from collections.abc import AsyncGenerator
from functools import partial
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from google import genai
from google.genai import types
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components import tts
from homeassistant.components.google_generative_ai_conversation.const import (
    CONF_CHAT_MODEL,
    CONF_DANGEROUS_BLOCK_THRESHOLD,
    CONF_HARASSMENT_BLOCK_THRESHOLD,
    CONF_HATE_BLOCK_THRESHOLD,
    CONF_MAX_TOKENS,
    CONF_RECOMMENDED,
    CONF_SEXUAL_BLOCK_THRESHOLD,
    CONF_TEMPERATURE,
    CONF_THINKING_BUDGET,
    CONF_THINKING_LEVEL,
    CONF_TOP_K,
    CONF_TOP_P,
    CONF_USE_GOOGLE_SEARCH_TOOL,
    CONF_VOICE,
    DEFAULT_AI_TASK_NAME,
    DEFAULT_CONVERSATION_NAME,
    DEFAULT_EVALUATION_NAME,
    DEFAULT_LIVE_NAME,
    DEFAULT_STT_NAME,
    DEFAULT_TTS_NAME,
    DOMAIN,
    RECOMMENDED_AI_TASK_OPTIONS,
    RECOMMENDED_CHAT_MODEL,
    RECOMMENDED_CONVERSATION_OPTIONS,
    RECOMMENDED_EVALUATION_MODEL,
    RECOMMENDED_EVALUATION_OPTIONS,
    RECOMMENDED_HARM_BLOCK_THRESHOLD,
    RECOMMENDED_LIVE_OPTIONS,
    RECOMMENDED_MAX_TOKENS,
    RECOMMENDED_STT_MODEL,
    RECOMMENDED_STT_OPTIONS,
    RECOMMENDED_THINKING_BUDGET,
    RECOMMENDED_THINKING_LEVEL,
    RECOMMENDED_TOP_K,
    RECOMMENDED_TOP_P,
    RECOMMENDED_TTS_MODEL,
    RECOMMENDED_TTS_OPTIONS,
    RECOMMENDED_USE_GOOGLE_SEARCH_TOOL,
    TIMEOUT_MILLIS,
)
from homeassistant.components.google_generative_ai_conversation.entity import (
    GoogleGenerativeAILLMBaseEntity,
)
from homeassistant.components.tts import TextToSpeechCommonOption
from homeassistant.const import CONF_API_KEY, CONF_LLM_HASS_API, CONF_NAME, CONF_PROMPT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import API_ERROR_500, CLIENT_ERROR_API_KEY_INVALID


def get_models_pager():
    """Return a generator that yields the models."""
    model_25_flash = Mock(
        supported_actions=["generateContent"],
    )
    model_25_flash.name = "models/gemini-3.1-flash-lite"

    model_20_flash = Mock(
        supported_actions=["generateContent"],
    )
    model_20_flash.name = "models/gemini-2.0-flash"

    model_15_flash = Mock(
        supported_actions=["generateContent"],
    )
    model_15_flash.name = "models/gemini-1.5-flash-latest"

    model_15_pro = Mock(
        supported_actions=["generateContent"],
    )
    model_15_pro.name = "models/gemini-1.5-pro-latest"

    model_31_flash_tts = Mock(
        supported_actions=["generateContent"],
    )
    model_31_flash_tts.name = "models/gemini-3.1-flash-tts-preview"

    model_38_flash_tts = Mock(
        supported_actions=["generateContent"],
    )
    model_38_flash_tts.name = "models/gemini-3.8-flash-tts"

    model_decision = Mock(
        supported_actions=["createDecision"],
    )
    model_decision.name = "models/gemini-decision-2"

    async def models_pager():
        yield model_25_flash
        yield model_20_flash
        yield model_15_flash
        yield model_15_pro
        yield model_31_flash_tts
        yield model_38_flash_tts
        yield model_decision

    return models_pager()


def get_prefix_collision_models_pager():
    """Return a pager of model ids that start with letters from "models/"."""
    models = []
    for name in (
        "models/gemini-2.5-pro",
        "models/embedding-001",
        "models/learnlm-2.0-flash-experimental",
        "models/lyria-realtime-exp",
    ):
        model = Mock(supported_actions=["generateContent"])
        model.name = name
        models.append(model)

    async def models_pager():
        for model in models:
            yield model

    return models_pager()


async def test_form(hass: HomeAssistant) -> None:
    """Test we get the form."""
    # Pretend we already set up a config entry.
    hass.config.components.add("google_generative_ai_conversation")
    MockConfigEntry(
        domain=DOMAIN,
        state=config_entries.ConfigEntryState.LOADED,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    client = await hass.async_add_executor_job(partial(genai.Client, api_key="bla"))
    with (
        patch(
            "homeassistant.components.google_generative_ai_conversation.config_flow.genai.Client",
            return_value=client,
        ) as mock_client,
        patch.object(client.aio.models, "list", new_callable=AsyncMock),
        patch.object(client.aio, "aclose", wraps=client.aio.aclose) as mock_aclose,
        patch(
            "homeassistant.components.google_generative_ai_conversation.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "api_key": "bla",
            },
        )
        await hass.async_block_till_done()

    mock_client.assert_called_once_with(
        api_key="bla", http_options=types.HttpOptions(api_version="v1beta")
    )
    mock_aclose.assert_awaited_once()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["data"] == {
        "api_key": "bla",
    }
    assert result2["options"] == {}
    assert result2["subentries"] == [
        {
            "subentry_type": "conversation",
            "data": RECOMMENDED_CONVERSATION_OPTIONS,
            "title": DEFAULT_CONVERSATION_NAME,
            "unique_id": None,
        },
        {
            "subentry_type": "tts",
            "data": RECOMMENDED_TTS_OPTIONS,
            "title": DEFAULT_TTS_NAME,
            "unique_id": None,
        },
        {
            "subentry_type": "ai_task_data",
            "data": RECOMMENDED_AI_TASK_OPTIONS,
            "title": DEFAULT_AI_TASK_NAME,
            "unique_id": None,
        },
        {
            "subentry_type": "ai_task_evaluate",
            "data": RECOMMENDED_EVALUATION_OPTIONS,
            "title": DEFAULT_EVALUATION_NAME,
            "unique_id": None,
        },
        {
            "subentry_type": "stt",
            "data": RECOMMENDED_STT_OPTIONS,
            "title": DEFAULT_STT_NAME,
            "unique_id": None,
        },
        {
            "subentry_type": "live",
            "data": RECOMMENDED_LIVE_OPTIONS,
            "title": DEFAULT_LIVE_NAME,
            "unique_id": None,
        },
    ]
    assert len(mock_setup_entry.mock_calls) == 1


async def test_duplicate_entry(hass: HomeAssistant) -> None:
    """Test we get the form."""
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: "bla"},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "bla",
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("subentry_type", "options"),
    [
        ("conversation", RECOMMENDED_CONVERSATION_OPTIONS),
        ("stt", RECOMMENDED_STT_OPTIONS),
        ("tts", RECOMMENDED_TTS_OPTIONS),
        ("ai_task_data", RECOMMENDED_AI_TASK_OPTIONS),
        ("live", RECOMMENDED_LIVE_OPTIONS),
    ],
)
async def test_creating_subentry(
    hass: HomeAssistant,
    mock_init_component: None,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
    options: dict[str, Any],
) -> None:
    """Test creating a subentry."""
    old_subentries = set(mock_config_entry.subentries)

    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, subentry_type),
            context={"source": config_entries.SOURCE_USER},
        )

    assert result["type"] is FlowResultType.FORM, result
    assert result["step_id"] == "set_options"
    assert not result["errors"]

    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result2 = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            result["data_schema"]({CONF_NAME: "Mock name", **options}),
        )
        await hass.async_block_till_done()

    expected_options = options.copy()
    if CONF_PROMPT in expected_options:
        expected_options[CONF_PROMPT] = expected_options[CONF_PROMPT].strip()
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Mock name"
    assert result2["data"] == expected_options

    assert len(mock_config_entry.subentries) == len(old_subentries) + 1

    new_subentry_id = list(set(mock_config_entry.subentries) - old_subentries)[0]
    new_subentry = mock_config_entry.subentries[new_subentry_id]

    assert new_subentry.subentry_type == subentry_type
    assert new_subentry.data == expected_options
    assert new_subentry.title == "Mock name"


@pytest.mark.parametrize(
    ("subentry_type", "recommended_model", "options"),
    [
        (
            "conversation",
            RECOMMENDED_CHAT_MODEL,
            {
                CONF_PROMPT: "You are Mario",
                CONF_LLM_HASS_API: ["assist"],
                CONF_RECOMMENDED: False,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TEMPERATURE: 1.0,
                CONF_TOP_P: 1.0,
                CONF_TOP_K: 1,
                CONF_MAX_TOKENS: 1024,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_HATE_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_SEXUAL_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_DANGEROUS_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_USE_GOOGLE_SEARCH_TOOL: RECOMMENDED_USE_GOOGLE_SEARCH_TOOL,
            },
        ),
        (
            "stt",
            RECOMMENDED_STT_MODEL,
            {
                CONF_PROMPT: "Transcribe this",
                CONF_RECOMMENDED: False,
                CONF_CHAT_MODEL: RECOMMENDED_STT_MODEL,
                CONF_TEMPERATURE: 1.0,
                CONF_TOP_P: 1.0,
                CONF_TOP_K: 1,
                CONF_MAX_TOKENS: 1024,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_HATE_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_SEXUAL_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_DANGEROUS_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
            },
        ),
        (
            "tts",
            RECOMMENDED_TTS_MODEL,
            {
                CONF_RECOMMENDED: False,
                CONF_CHAT_MODEL: RECOMMENDED_TTS_MODEL,
                CONF_TEMPERATURE: 1.0,
            },
        ),
        (
            "ai_task_data",
            RECOMMENDED_CHAT_MODEL,
            {
                CONF_RECOMMENDED: False,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TEMPERATURE: 1.0,
                CONF_TOP_P: 1.0,
                CONF_TOP_K: 1,
                CONF_MAX_TOKENS: 1024,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_HATE_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_SEXUAL_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
                CONF_DANGEROUS_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
            },
        ),
    ],
)
async def test_creating_subentry_custom_options(
    hass: HomeAssistant,
    mock_init_component: None,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
    recommended_model: str,
    options: dict[str, Any],
) -> None:
    """Test creating a subentry with custom options."""
    old_subentries = set(mock_config_entry.subentries)

    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, subentry_type),
            context={"source": config_entries.SOURCE_USER},
        )

    assert result["type"] is FlowResultType.FORM, result
    assert result["step_id"] == "set_options"
    assert not result["errors"]

    # Find the schema key for CONF_CHAT_MODEL and check its default
    schema_dict = result["data_schema"].schema
    chat_model_key = next(key for key in schema_dict if key.schema == CONF_CHAT_MODEL)
    assert chat_model_key.default() == recommended_model
    models_in_selector = [
        opt["value"] for opt in schema_dict[chat_model_key].config["options"]
    ]
    assert recommended_model in models_in_selector

    # Submit the form
    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result2 = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            result["data_schema"]({CONF_NAME: "Mock name", **options}),
        )
        await hass.async_block_till_done()

    expected_options = options.copy()
    if CONF_PROMPT in expected_options:
        expected_options[CONF_PROMPT] = expected_options[CONF_PROMPT].strip()
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Mock name"
    assert result2["data"] == expected_options

    assert len(mock_config_entry.subentries) == len(old_subentries) + 1

    new_subentry_id = list(set(mock_config_entry.subentries) - old_subentries)[0]
    new_subentry = mock_config_entry.subentries[new_subentry_id]

    assert new_subentry.subentry_type == subentry_type
    assert new_subentry.data == expected_options
    assert new_subentry.title == "Mock name"


async def test_creating_conversation_subentry_google_search_error(
    hass: HomeAssistant,
    mock_init_component: None,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Google Search tool cannot be combined with an LLM API."""
    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "conversation"),
            context={"source": config_entries.SOURCE_USER},
        )
    user_input = {
        CONF_NAME: "Mock name",
        CONF_PROMPT: "You are Mario",
        CONF_LLM_HASS_API: ["assist"],
        CONF_RECOMMENDED: False,
        CONF_USE_GOOGLE_SEARCH_TOOL: True,
    }
    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        CONF_USE_GOOGLE_SEARCH_TOOL: "invalid_google_search_option"
    }
    name_key = next(key for key in result["data_schema"].schema if key == CONF_NAME)
    assert name_key.default() == "Mock name"

    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {**user_input, CONF_USE_GOOGLE_SEARCH_TOOL: False}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Mock name"
    assert result["data"][CONF_USE_GOOGLE_SEARCH_TOOL] is False


async def test_creating_conversation_subentry_not_loaded(
    hass: HomeAssistant,
    mock_init_component: None,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that subentry fails to init if entry not loaded."""
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "conversation"),
            context={"source": config_entries.SOURCE_USER},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.parametrize(
    ("current_options", "new_options", "expected_options", "errors"),
    [
        (
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "bla",
            },
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_TEMPERATURE: 0.3,
            },
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_TEMPERATURE: 0.3,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TOP_P: RECOMMENDED_TOP_P,
                CONF_TOP_K: RECOMMENDED_TOP_K,
                CONF_MAX_TOKENS: RECOMMENDED_MAX_TOKENS,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_HATE_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_SEXUAL_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_DANGEROUS_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_USE_GOOGLE_SEARCH_TOOL: RECOMMENDED_USE_GOOGLE_SEARCH_TOOL,
            },
            None,
        ),
        (
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_TEMPERATURE: 0.3,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TOP_P: RECOMMENDED_TOP_P,
                CONF_TOP_K: RECOMMENDED_TOP_K,
                CONF_MAX_TOKENS: RECOMMENDED_MAX_TOKENS,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_USE_GOOGLE_SEARCH_TOOL: True,
            },
            {
                CONF_RECOMMENDED: True,
                CONF_LLM_HASS_API: ["assist"],
                CONF_PROMPT: "",
                CONF_TEMPERATURE: 0.3,
                CONF_USE_GOOGLE_SEARCH_TOOL: True,
            },
            {
                CONF_RECOMMENDED: True,
                CONF_LLM_HASS_API: ["assist"],
                CONF_PROMPT: "",
            },
            None,
        ),
        (
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_TEMPERATURE: 0.3,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TOP_P: RECOMMENDED_TOP_P,
                CONF_TOP_K: RECOMMENDED_TOP_K,
                CONF_MAX_TOKENS: RECOMMENDED_MAX_TOKENS,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_HATE_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_SEXUAL_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_DANGEROUS_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_USE_GOOGLE_SEARCH_TOOL: RECOMMENDED_USE_GOOGLE_SEARCH_TOOL,
            },
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_TEMPERATURE: 0.3,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TOP_P: RECOMMENDED_TOP_P,
                CONF_TOP_K: RECOMMENDED_TOP_K,
                CONF_MAX_TOKENS: RECOMMENDED_MAX_TOKENS,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_HATE_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_SEXUAL_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_DANGEROUS_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_USE_GOOGLE_SEARCH_TOOL: True,
            },
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_TEMPERATURE: 0.3,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TOP_P: RECOMMENDED_TOP_P,
                CONF_TOP_K: RECOMMENDED_TOP_K,
                CONF_MAX_TOKENS: RECOMMENDED_MAX_TOKENS,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_HATE_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_SEXUAL_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_DANGEROUS_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_USE_GOOGLE_SEARCH_TOOL: True,
            },
            None,
        ),
        (
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_TEMPERATURE: 0.3,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TOP_P: RECOMMENDED_TOP_P,
                CONF_TOP_K: RECOMMENDED_TOP_K,
                CONF_MAX_TOKENS: RECOMMENDED_MAX_TOKENS,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_HATE_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_SEXUAL_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_DANGEROUS_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_USE_GOOGLE_SEARCH_TOOL: True,
            },
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_LLM_HASS_API: ["assist"],
                CONF_TEMPERATURE: 0.3,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TOP_P: RECOMMENDED_TOP_P,
                CONF_TOP_K: RECOMMENDED_TOP_K,
                CONF_MAX_TOKENS: RECOMMENDED_MAX_TOKENS,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_HATE_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_SEXUAL_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_DANGEROUS_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_USE_GOOGLE_SEARCH_TOOL: True,
            },
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_TEMPERATURE: 0.3,
                CONF_CHAT_MODEL: RECOMMENDED_CHAT_MODEL,
                CONF_TOP_P: RECOMMENDED_TOP_P,
                CONF_TOP_K: RECOMMENDED_TOP_K,
                CONF_MAX_TOKENS: RECOMMENDED_MAX_TOKENS,
                CONF_THINKING_BUDGET: RECOMMENDED_THINKING_BUDGET,
                CONF_THINKING_LEVEL: RECOMMENDED_THINKING_LEVEL,
                CONF_HARASSMENT_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_HATE_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_SEXUAL_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_DANGEROUS_BLOCK_THRESHOLD: RECOMMENDED_HARM_BLOCK_THRESHOLD,
                CONF_USE_GOOGLE_SEARCH_TOOL: True,
            },
            {CONF_USE_GOOGLE_SEARCH_TOOL: "invalid_google_search_option"},
        ),
        (
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "",
                CONF_LLM_HASS_API: "assist",
            },
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "",
                CONF_LLM_HASS_API: ["assist"],
            },
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "",
                CONF_LLM_HASS_API: ["assist"],
            },
            None,
        ),
        (
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "",
                CONF_LLM_HASS_API: ["assist"],
            },
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "",
                CONF_LLM_HASS_API: [],
            },
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "",
                CONF_LLM_HASS_API: [],
            },
            None,
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_subentry_options_switching(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    current_options,
    new_options,
    expected_options,
    errors,
) -> None:
    """Test the options form."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    with patch("google.genai.models.AsyncModels.get"):
        hass.config_entries.async_update_subentry(
            mock_config_entry, subentry, data=current_options
        )
        await hass.async_block_till_done()
    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        options_flow = await mock_config_entry.start_subentry_reconfigure_flow(
            hass, subentry.subentry_id
        )
    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        options = await hass.config_entries.subentries.async_configure(
            options_flow["flow_id"],
            new_options,
        )
        await hass.async_block_till_done()
    if errors is None:
        assert options["type"] is FlowResultType.ABORT
        assert options["reason"] == "reconfigure_successful"
        assert subentry.data == expected_options

    else:
        assert options["type"] is FlowResultType.FORM
    # pylint: disable-next=home-assistant-tests-config-flow-error-recovery
    assert options.get("errors", None) == errors


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(API_ERROR_500, "cannot_connect", id="api_error_500"),
        pytest.param(
            TimeoutError("deadline exceeded"),
            "cannot_connect",
            id="timeout",
        ),
        pytest.param(
            aiohttp.ClientConnectionError("Cannot connect"),
            "cannot_connect",
            id="client_connection_error",
        ),
        pytest.param(
            CLIENT_ERROR_API_KEY_INVALID,
            "invalid_auth",
            id="invalid_api_key",
        ),
        pytest.param(Exception, "unknown", id="unexpected_exception"),
    ],
)
async def test_form_errors(
    hass: HomeAssistant, side_effect: Exception | type[Exception], error: str
) -> None:
    """Test we handle errors."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    failed_client = await hass.async_add_executor_job(
        partial(genai.Client, api_key="bla")
    )
    with (
        patch(
            "homeassistant.components.google_generative_ai_conversation.config_flow.genai.Client",
            return_value=failed_client,
        ),
        patch.object(
            failed_client.aio.models,
            "list",
            new_callable=AsyncMock,
            side_effect=side_effect,
        ),
        patch.object(
            failed_client.aio, "aclose", wraps=failed_client.aio.aclose
        ) as mock_failed_aclose,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "api_key": "bla",
            },
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": error}
    mock_failed_aclose.assert_awaited_once()

    valid_client = await hass.async_add_executor_job(
        partial(genai.Client, api_key="bla")
    )
    with (
        patch(
            "homeassistant.components.google_generative_ai_conversation.config_flow.genai.Client",
            return_value=valid_client,
        ),
        patch.object(valid_client.aio.models, "list", new_callable=AsyncMock),
        patch.object(
            valid_client.aio, "aclose", wraps=valid_client.aio.aclose
        ) as mock_valid_aclose,
        patch(
            "homeassistant.components.google_generative_ai_conversation.async_setup_entry",
            return_value=None,
        ),
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {
                "api_key": "bla",
            },
        )
    assert result3["type"] is FlowResultType.CREATE_ENTRY
    mock_valid_aclose.assert_awaited_once()


async def test_reauth_flow(hass: HomeAssistant) -> None:
    """Test the reauth flow."""
    hass.config.components.add("google_generative_ai_conversation")
    mock_config_entry = MockConfigEntry(
        domain=DOMAIN,
        state=config_entries.ConfigEntryState.LOADED,
        title="Gemini",
        version=2,
        minor_version=4,
    )
    mock_config_entry.add_to_hass(hass)
    mock_config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"
    assert result["context"]["source"] == "reauth"
    assert result["context"]["title_placeholders"] == {"name": "Gemini"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "api"
    assert "api_key" in result["data_schema"].schema
    assert not result["errors"]

    with (
        patch(
            "google.genai.models.AsyncModels.list",
        ),
        patch(
            "homeassistant.components.google_generative_ai_conversation.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.google_generative_ai_conversation.async_unload_entry",
            return_value=None,
        ) as mock_unload_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"api_key": "1234"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert hass.config_entries.async_entries(DOMAIN)[0].data == {"api_key": "1234"}
    assert len(mock_unload_entry.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_init_component")
async def test_reauth_flow_loaded_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the reauth flow of a loaded entry, which has an update listener."""
    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "api"

    with (
        patch("google.genai.models.AsyncModels.list"),
        patch.object(hass.config_entries, "async_reload") as mock_reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"api_key": "1234"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {"api_key": "1234"}
    mock_reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("current_llm_apis", "suggested_llm_apis", "expected_options"),
    [
        ("assist", ["assist"], ["assist", "homeassistant"]),
        (["assist"], ["assist"], ["assist", "homeassistant"]),
        ("non-existent", [], ["assist", "homeassistant"]),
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
async def test_reconfigure_conversation_subentry_llm_api_schema(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_init_component,
    current_llm_apis: str | list[str],
    suggested_llm_apis: list[str],
    expected_options: list[str],
) -> None:
    """Test llm_hass_api field values when reconfiguring a conversation subentry."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={CONF_LLM_HASS_API: current_llm_apis},
    )
    await hass.async_block_till_done()

    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        subentry_flow = await mock_config_entry.start_subentry_reconfigure_flow(
            hass, subentry.subentry_id
        )

    assert subentry_flow["type"] is FlowResultType.FORM
    assert subentry_flow["step_id"] == "set_options"

    # Only valid LLM APIs should be suggested and shown as options
    schema = subentry_flow["data_schema"].schema
    key = next(k for k in schema if k == CONF_LLM_HASS_API)
    assert key.description
    assert key.description.get("suggested_value") == suggested_llm_apis
    field_schema = schema[key]
    assert field_schema.config
    assert [
        opt["value"] for opt in field_schema.config.get("options")
    ] == expected_options


async def test_creating_live_subentry(
    hass: HomeAssistant,
    mock_init_component: None,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a Live agent has a voice, and no model to select."""
    with patch("google.genai.models.AsyncModels.list") as mock_list_models:
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "live"),
            context={"source": config_entries.SOURCE_USER},
        )

    assert result["type"] is FlowResultType.FORM
    assert {key.schema for key in result["data_schema"].schema} == {
        CONF_NAME,
        CONF_PROMPT,
        CONF_LLM_HASS_API,
        CONF_VOICE,
    }
    mock_list_models.assert_not_called()

    options = {
        CONF_PROMPT: "You are Mario",
        CONF_LLM_HASS_API: ["assist"],
        CONF_VOICE: "kore",
    }
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Mock name", **options}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == options


async def test_subentry_chat_model_labels_keep_the_full_model_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_init_component,
) -> None:
    """Test the chat model selector labels only drop the "models/" prefix."""
    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_prefix_collision_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "conversation"),
            context={"source": config_entries.SOURCE_USER},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "set_options"
    schema_dict = result["data_schema"].schema
    chat_model_key = next(key for key in schema_dict if key.schema == CONF_CHAT_MODEL)
    assert [opt["label"] for opt in schema_dict[chat_model_key].config["options"]] == [
        "embedding-001",
        "gemini-2.5-pro",
        "learnlm-2.0-flash-experimental",
        "lyria-realtime-exp",
    ]


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "subentry_id", ["ulid-conversation", "ulid-ai-task", "ulid-stt"]
)
async def test_sampling_options_model_switch_and_reset(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_genai_transport: AsyncMock,
    subentry_id: str,
) -> None:
    """Reconfigure and reload saved choices before building actual SDK requests."""

    async def sampling_models_pager() -> AsyncGenerator[Mock]:
        async for model in get_models_pager():
            yield model
        for name in (
            "models/gemini-3.8-flash",
            "models/gemini-3.6-flash",
            "models/gemini-2.5-pro",
        ):
            model = Mock(supported_actions=["generateContent"])
            model.name = name
            yield model

    subentry = mock_config_entry.subentries[subentry_id]
    advanced = {
        **subentry.data,
        CONF_RECOMMENDED: False,
        CONF_TEMPERATURE: 0.2,
        CONF_TOP_P: 0.7,
        CONF_TOP_K: 17,
        CONF_THINKING_LEVEL: "minimal",
        CONF_THINKING_BUDGET: 512,
        CONF_MAX_TOKENS: 900,
    }
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=advanced
    )
    await hass.async_block_till_done()
    preserved = {"temperature": 0.2, "topP": 0.7, "topK": 17}
    minimal = {"include_thoughts": True, "thinking_level": "MINIMAL"}
    default = {"include_thoughts": True}
    budget = {"include_thoughts": True, "thinking_budget": 512}
    for model, expected, thinking in (
        ("models/gemini-3.1-flash-lite", preserved, minimal),
        ("models/gemini-3.8-flash", {}, default),
        ("models/gemini-3.1-flash-lite", preserved, minimal),
        ("models/gemini-3.6-flash", {}, minimal),
        ("models/gemini-3.8-flash", {}, default),
        ("models/gemini-3.6-flash", {}, minimal),
        ("models/gemini-2.5-pro", preserved, budget),
        ("models/gemini-3.8-flash", {}, default),
        ("models/gemini-2.5-pro", preserved, budget),
    ):
        with patch(
            "google.genai.models.AsyncModels.list", return_value=sampling_models_pager()
        ):
            flow = await mock_config_entry.start_subentry_reconfigure_flow(
                hass, subentry_id
            )
            result = await hass.config_entries.subentries.async_configure(
                flow["flow_id"], {**advanced, CONF_CHAT_MODEL: model}
            )
        await hass.async_block_till_done()
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        assert subentry.data[CONF_TEMPERATURE] == 0.2
        assert subentry.data[CONF_THINKING_LEVEL] == "minimal"
        assert subentry.data[CONF_THINKING_BUDGET] == 512
        mock_genai_transport.return_value = [
            {"candidates": [{"content": {"parts": [{"text": "Done"}]}}]}
        ]
        entity = GoogleGenerativeAILLMBaseEntity(mock_config_entry, subentry)
        await mock_config_entry.runtime_data.aio.models.generate_content(
            model=subentry.data[CONF_CHAT_MODEL],
            contents="Hello",
            config=entity.create_generate_content_config(),
        )
        config = mock_genai_transport.call_args.kwargs["http_request"].data[
            "generationConfig"
        ]
        assert {
            key: config[key] for key in ("temperature", "topP", "topK") if key in config
        } == expected
        assert config["thinkingConfig"] == thinking
        assert config["maxOutputTokens"] == 900
    with patch(
        "google.genai.models.AsyncModels.list", return_value=sampling_models_pager()
    ):
        flow = await mock_config_entry.start_subentry_reconfigure_flow(
            hass, subentry_id
        )
        result = await hass.config_entries.subentries.async_configure(
            flow["flow_id"], {CONF_RECOMMENDED: True}
        )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert subentry.data == {CONF_RECOMMENDED: True}
    mock_genai_transport.return_value = [
        {"candidates": [{"content": {"parts": [{"text": "Done"}]}}]}
    ]
    entity = GoogleGenerativeAILLMBaseEntity(mock_config_entry, subentry)
    await mock_config_entry.runtime_data.aio.models.generate_content(
        model=RECOMMENDED_CHAT_MODEL,
        contents="Hello",
        config=entity.create_generate_content_config(),
    )
    config = mock_genai_transport.call_args.kwargs["http_request"].data[
        "generationConfig"
    ]
    assert config["temperature"] == 1.0
    assert config["topP"] == RECOMMENDED_TOP_P
    assert config["topK"] == RECOMMENDED_TOP_K


@pytest.mark.usefixtures("mock_init_component")
async def test_tts_sampling_options_model_switch_and_reset(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_genai_transport: AsyncMock,
) -> None:
    """TTS keeps dormant temperature through actual reconfigure/reload requests."""

    sampling_model = "models/gemini-3.1-flash-tts-preview"

    subentry = mock_config_entry.subentries["ulid-tts"]
    advanced = {
        CONF_RECOMMENDED: False,
        CONF_TEMPERATURE: 0.2,
        CONF_CHAT_MODEL: sampling_model,
    }
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=advanced
    )
    await hass.async_block_till_done()
    for model, expected in (
        (sampling_model, {"temperature": 0.2}),
        (RECOMMENDED_TTS_MODEL, {}),
        (sampling_model, {"temperature": 0.2}),
    ):
        with patch(
            "google.genai.models.AsyncModels.list", return_value=get_models_pager()
        ):
            flow = await mock_config_entry.start_subentry_reconfigure_flow(
                hass, subentry.subentry_id
            )
            result = await hass.config_entries.subentries.async_configure(
                flow["flow_id"], {**advanced, CONF_CHAT_MODEL: model}
            )
        await hass.async_block_till_done()
        assert result["type"] is FlowResultType.ABORT
        assert subentry.data[CONF_TEMPERATURE] == 0.2
        mock_genai_transport.return_value = [
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "data": "YXVkaW8=",
                                        "mimeType": "audio/L16;rate=24000",
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        ]
        entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")
        with patch(
            "homeassistant.components.google_generative_ai_conversation.tts.convert_to_wav",
            return_value=b"wav",
        ):
            assert await entity.async_get_tts_audio(
                "Hello", "en-US", {TextToSpeechCommonOption.VOICE: "zephyr"}
            ) == ("wav", b"wav")
        config = mock_genai_transport.call_args.kwargs["http_request"].data[
            "generationConfig"
        ]
        assert {
            key: config[key] for key in ("temperature", "topP", "topK") if key in config
        } == expected
        assert "thinkingConfig" not in config
    with patch("google.genai.models.AsyncModels.list", return_value=get_models_pager()):
        flow = await mock_config_entry.start_subentry_reconfigure_flow(
            hass, subentry.subentry_id
        )
        result = await hass.config_entries.subentries.async_configure(
            flow["flow_id"], {CONF_RECOMMENDED: True}
        )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert subentry.data == {CONF_RECOMMENDED: True}
    mock_genai_transport.return_value = [
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "inlineData": {
                                    "data": "YXVkaW8=",
                                    "mimeType": "audio/L16;rate=24000",
                                }
                            }
                        ]
                    }
                }
            ]
        }
    ]
    entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")
    with patch(
        "homeassistant.components.google_generative_ai_conversation.tts.convert_to_wav",
        return_value=b"wav",
    ):
        assert await entity.async_get_tts_audio(
            "Hello", "en-US", {TextToSpeechCommonOption.VOICE: "zephyr"}
        ) == ("wav", b"wav")
    config = mock_genai_transport.call_args.kwargs["http_request"].data[
        "generationConfig"
    ]
    assert "temperature" not in config
    assert "thinkingConfig" not in config


@pytest.mark.usefixtures("mock_init_component")
async def test_creating_evaluation_subentry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating an ai_task_evaluate subentry filters createDecision models."""
    extra_decision = Mock(supported_actions=["createDecision"])
    extra_decision.name = "models/gemini-decision-1"

    async def decision_models_pager() -> AsyncGenerator[Mock]:
        async for model in get_models_pager():
            yield model
        yield extra_decision

    old_subentries = set(mock_config_entry.subentries)
    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=decision_models_pager(),
    ) as mock_list:
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "ai_task_evaluate"),
            context={"source": config_entries.SOURCE_USER},
        )

    mock_list.assert_called_once_with(
        config={"http_options": {"timeout": TIMEOUT_MILLIS}, "query_base": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "set_options"
    schema = result["data_schema"].schema
    assert {key.schema for key in schema} == {CONF_NAME, CONF_CHAT_MODEL}
    model_key = next(key for key in schema if key == CONF_CHAT_MODEL)
    assert model_key.description is not None
    assert model_key.description["suggested_value"] == RECOMMENDED_EVALUATION_MODEL
    model_selector = schema[model_key]
    # The frontend sorts the options; they are listed in API order.
    assert [opt["value"] for opt in model_selector.config["options"]] == [
        "models/gemini-decision-2",
        "models/gemini-decision-1",
    ]
    assert model_selector.config["custom_value"] is True
    assert model_selector.config["sort"] is True

    result2 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: "Custom Eval", CONF_CHAT_MODEL: "models/gemini-decision-1"},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Custom Eval"
    assert result2["data"] == {CONF_CHAT_MODEL: "models/gemini-decision-1"}
    assert len(mock_config_entry.subentries) == len(old_subentries) + 1


@pytest.mark.usefixtures("mock_init_component")
async def test_creating_evaluation_subentry_custom_model_and_fallback(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Ensure recommended decision model fallback and custom values work."""

    async def non_decision_models_pager() -> AsyncGenerator[Mock]:
        model = Mock(supported_actions=["generateContent"])
        model.name = "models/gemini-3.1-flash-lite"
        yield model

    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=non_decision_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "ai_task_evaluate"),
            context={"source": config_entries.SOURCE_USER},
        )

    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    model_key = next(key for key in schema if key == CONF_CHAT_MODEL)
    model_selector = schema[model_key]
    assert [opt["value"] for opt in model_selector.config["options"]] == [
        RECOMMENDED_EVALUATION_MODEL
    ]

    result2 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: "Custom", CONF_CHAT_MODEL: "custom-decision-model"},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Custom"
    assert result2["data"] == {CONF_CHAT_MODEL: "custom-decision-model"}


@pytest.mark.usefixtures("mock_init_component")
async def test_creating_evaluation_subentry_strips_model(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Ensure surrounding whitespace is stripped from a custom model."""
    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "ai_task_evaluate"),
            context={"source": config_entries.SOURCE_USER},
        )

    result2 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: "Custom", CONF_CHAT_MODEL: "  gemini-decision-2  "},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["data"] == {CONF_CHAT_MODEL: "gemini-decision-2"}


@pytest.mark.usefixtures("mock_init_component")
async def test_creating_evaluation_subentry_rejects_empty_model(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reject blank or whitespace-only custom model names when creating."""
    with patch(
        "google.genai.models.AsyncModels.list",
        side_effect=lambda *args, **kwargs: get_models_pager(),
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "ai_task_evaluate"),
            context={"source": config_entries.SOURCE_USER},
        )
        result2 = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {CONF_NAME: "Custom", CONF_CHAT_MODEL: "   "},
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "set_options"
    assert result2["errors"] == {CONF_CHAT_MODEL: "empty_model"}
    first_schema = result["data_schema"].schema
    first_model_key = next(key for key in first_schema if key == CONF_CHAT_MODEL)
    schema = result2["data_schema"].schema
    model_key = next(key for key in schema if key == CONF_CHAT_MODEL)
    assert [opt["value"] for opt in schema[model_key].config["options"]] == [
        opt["value"] for opt in first_schema[first_model_key].config["options"]
    ]
    name_key = next(key for key in schema if key == CONF_NAME)
    assert name_key.description is not None
    assert name_key.description["suggested_value"] == "Custom"

    result3 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: "Custom", CONF_CHAT_MODEL: "gemini-decision-2"},
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] == "Custom"
    assert result3["data"] == {CONF_CHAT_MODEL: "gemini-decision-2"}


@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_evaluation_subentry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring an ai_task_evaluate subentry."""
    subentry = mock_config_entry.subentries["ulid-ai-task-evaluate"]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={CONF_CHAT_MODEL: "models/gemini-decision-1"},
    )
    await hass.async_block_till_done()
    with patch(
        "google.genai.models.AsyncModels.list",
        return_value=get_models_pager(),
    ):
        result = await mock_config_entry.start_subentry_reconfigure_flow(
            hass, subentry.subentry_id
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "set_options"
    schema = result["data_schema"].schema
    assert CONF_NAME not in schema
    model_key = next(key for key in schema if key == CONF_CHAT_MODEL)
    assert model_key.description is not None
    assert model_key.description["suggested_value"] == "models/gemini-decision-1"

    result2 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_CHAT_MODEL: " custom-decision-model\n"},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    updated = mock_config_entry.subentries[subentry.subentry_id]
    assert updated.title == subentry.title
    assert updated.data == {CONF_CHAT_MODEL: "custom-decision-model"}


@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_evaluation_subentry_rejects_empty_model(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reject blank or whitespace-only custom model names when reconfiguring."""
    subentry = mock_config_entry.subentries["ulid-ai-task-evaluate"]
    with patch(
        "google.genai.models.AsyncModels.list",
        side_effect=lambda *args, **kwargs: get_models_pager(),
    ):
        result = await mock_config_entry.start_subentry_reconfigure_flow(
            hass, subentry.subentry_id
        )
        result2 = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {CONF_CHAT_MODEL: " \t\n "},
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "set_options"
    assert result2["errors"] == {CONF_CHAT_MODEL: "empty_model"}
    first_schema = result["data_schema"].schema
    first_model_key = next(key for key in first_schema if key == CONF_CHAT_MODEL)
    schema = result2["data_schema"].schema
    model_key = next(key for key in schema if key == CONF_CHAT_MODEL)
    assert [opt["value"] for opt in schema[model_key].config["options"]] == [
        opt["value"] for opt in first_schema[first_model_key].config["options"]
    ]
    assert (
        mock_config_entry.subentries[subentry.subentry_id].data
        == RECOMMENDED_EVALUATION_OPTIONS
    )

    result3 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_CHAT_MODEL: "gemini-decision-2"},
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[subentry.subentry_id].data == {
        CONF_CHAT_MODEL: "gemini-decision-2"
    }


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "side_effect", [API_ERROR_500, TimeoutError(), aiohttp.ClientError()]
)
async def test_evaluation_subentry_model_list_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
) -> None:
    """Show cannot_connect and fall back to the recommended model on list errors."""
    with patch("google.genai.models.AsyncModels.list", side_effect=side_effect):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "ai_task_evaluate"),
            context={"source": config_entries.SOURCE_USER},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}
        schema = result["data_schema"].schema
        model_key = next(key for key in schema if key == CONF_CHAT_MODEL)
        assert [opt["value"] for opt in schema[model_key].config["options"]] == [
            RECOMMENDED_EVALUATION_MODEL
        ]
        result2 = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {CONF_NAME: "Custom", CONF_CHAT_MODEL: RECOMMENDED_EVALUATION_MODEL},
        )
        await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["data"] == {CONF_CHAT_MODEL: RECOMMENDED_EVALUATION_MODEL}


async def test_evaluation_subentry_entry_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Require the parent integration to be loaded before configuring evaluation."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_evaluate"),
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"
