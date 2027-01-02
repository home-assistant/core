"""Tests for the Interactions API helpers in Google Generative AI Conversation."""

from typing import override

from google.genai import interactions
import probatio
import pytest

from homeassistant.components.google_generative_ai_conversation.const import (
    CONF_CHAT_MODEL,
    CONF_DANGEROUS_BLOCK_THRESHOLD,
    CONF_HARASSMENT_BLOCK_THRESHOLD,
    CONF_HATE_BLOCK_THRESHOLD,
    CONF_MAX_TOKENS,
    CONF_SEXUAL_BLOCK_THRESHOLD,
    CONF_TEMPERATURE,
    CONF_THINKING_BUDGET,
    CONF_THINKING_LEVEL,
    CONF_TOP_K,
    CONF_TOP_P,
    RECOMMENDED_CHAT_MODEL,
)
from homeassistant.components.google_generative_ai_conversation.interactions import (
    build_interaction_request,
    format_response_format,
    format_safety_settings,
    format_tools_for_interactions,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm


def test_format_tools_for_interactions() -> None:
    """Test formatting LLM tools for Interactions API."""

    class MockTool(llm.Tool):
        name = "test_tool"
        description = "A test tool"
        parameters = probatio.Schema(
            {
                probatio.Required("location"): str,
                probatio.Required("count"): int,
            }
        )

        @override
        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            return llm.ToolResult(data={})

    formatted = format_tools_for_interactions([MockTool()])
    assert formatted == [
        interactions.Function(
            name="test_tool",
            description="A test tool",
            parameters={
                "type": "object",
                "properties": {
                    "location": {"type": "string"},
                    "count": {"type": "integer"},
                },
                "required": ["location", "count"],
                "additionalProperties": False,
            },
        )
    ]


@pytest.mark.parametrize(
    "tools",
    [
        pytest.param([], id="empty_list"),
        pytest.param(None, id="none"),
    ],
)
def test_format_tools_google_search(tools: list[llm.Tool] | None) -> None:
    """Test formatting Google Search tool for Interactions API."""
    formatted = format_tools_for_interactions(tools, enable_google_search=True)
    assert formatted == [interactions.GoogleSearch()]


def test_format_response_format() -> None:
    """Test formatting response_format for structured output."""
    assert format_response_format(None) is None

    schema = probatio.Schema({probatio.Required("status"): str})
    formatted = format_response_format(schema)
    assert formatted == interactions.TextResponseFormat(
        type="text",
        mime_type="application/json",
        schema_={
            "type": "object",
            "properties": {
                "status": {"type": "string"},
            },
            "required": ["status"],
            "additionalProperties": False,
        },
    )


def test_format_safety_settings() -> None:
    """Test safety settings use lowercase Interactions API enums."""
    assert format_safety_settings(
        {
            CONF_HATE_BLOCK_THRESHOLD: "BLOCK_ONLY_HIGH",
            CONF_HARASSMENT_BLOCK_THRESHOLD: "BLOCK_NONE",
            CONF_DANGEROUS_BLOCK_THRESHOLD: "BLOCK_LOW_AND_ABOVE",
            CONF_SEXUAL_BLOCK_THRESHOLD: "BLOCK_MEDIUM_AND_ABOVE",
        }
    ) == [
        {"type": "hate_speech", "threshold": "block_only_high"},
        {"type": "harassment", "threshold": "block_none"},
        {"type": "dangerous_content", "threshold": "block_low_and_above"},
        {"type": "sexually_explicit", "threshold": "block_medium_and_above"},
    ]


def test_build_interaction_request_defaults() -> None:
    """Test build_interaction_request enforces store=False and default settings."""
    request = build_interaction_request(
        model=RECOMMENDED_CHAT_MODEL,
        input_content="Hello world",
    )
    assert request["store"] is False
    assert request["stream"] is True
    assert request["safety_settings"] == [
        {"type": "hate_speech", "threshold": "block_medium_and_above"},
        {"type": "harassment", "threshold": "block_medium_and_above"},
        {"type": "dangerous_content", "threshold": "block_medium_and_above"},
        {"type": "sexually_explicit", "threshold": "block_medium_and_above"},
    ]


def test_build_interaction_request_full_parameters() -> None:
    """Test build_interaction_request includes supported parameters and omits top_k."""
    options = {
        CONF_CHAT_MODEL: "gemini-3.1-flash-lite",
        CONF_TEMPERATURE: 0.7,
        CONF_TOP_P: 0.9,
        CONF_TOP_K: 40,
        CONF_MAX_TOKENS: 1500,
        CONF_THINKING_LEVEL: "high",
        CONF_HATE_BLOCK_THRESHOLD: "BLOCK_ONLY_HIGH",
    }
    tools = [interactions.GoogleSearch()]
    response_format = interactions.TextResponseFormat(
        type="text", mime_type="application/json", schema_={}
    )

    request = build_interaction_request(
        model="gemini-3.1-flash-lite",
        input_content=[
            {"type": "user_input", "content": [{"type": "text", "text": "Hi"}]}
        ],
        options=options,
        system_instruction="You are a helpful assistant.",
        tools=tools,
        response_format=response_format,
        stream=True,
    )

    assert request["model"] == "gemini-3.1-flash-lite"
    assert request["store"] is False
    assert request["stream"] is True
    assert request["system_instruction"] == "You are a helpful assistant."
    assert request["tools"] == tools
    assert request["response_format"] == response_format
    assert request["safety_settings"][0] == {
        "type": "hate_speech",
        "threshold": "block_only_high",
    }
    assert request["generation_config"] == {
        "temperature": 0.7,
        "top_p": 0.9,
        "max_output_tokens": 1500,
        "thinking_level": "high",
    }


def test_build_interaction_request_omits_sampling_for_newer_models() -> None:
    """Test temperature and top_p are omitted for models that disallow sampling."""
    request = build_interaction_request(
        model="models/gemini-3.6-flash",
        input_content="Hello",
        options={CONF_TEMPERATURE: 0.5, CONF_TOP_P: 0.8, CONF_MAX_TOKENS: 1000},
    )
    assert request["generation_config"] == {"max_output_tokens": 1000}


@pytest.mark.parametrize(
    ("model", "thinking_level", "expected"),
    [
        pytest.param("models/gemini-2.5-flash", "high", None, id="gemini_2_5_omitted"),
        pytest.param(
            "models/gemini-3.1-pro-preview",
            "minimal",
            None,
            id="gemini_3_pro_minimal_omitted",
        ),
        pytest.param(
            "models/gemini-3.1-pro-preview", "low", "low", id="gemini_3_pro_low"
        ),
        pytest.param(
            "models/gemini-3.1-flash-lite",
            "minimal",
            "minimal",
            id="gemini_3_flash_minimal",
        ),
        pytest.param(
            "models/gemini-4-helium", "minimal", "minimal", id="gemini_4_helium_minimal"
        ),
        pytest.param(
            "models/gemini-4-argon",
            "minimal",
            None,
            id="gemini_4_argon_minimal_omitted",
        ),
        pytest.param(
            "models/gemini-4-argon", "medium", "medium", id="gemini_4_argon_medium"
        ),
        pytest.param("models/gemma-4-27b", "minimal", "minimal", id="gemma_4_minimal"),
        pytest.param("models/gemma-4-27b", "high", "high", id="gemma_4_high"),
        pytest.param("models/gemma-4-27b", "low", None, id="gemma_4_low_omitted"),
        pytest.param("models/gemini-3.1-flash-lite", "auto", None, id="auto_omitted"),
    ],
)
def test_build_interaction_request_thinking_level(
    model: str, thinking_level: str, expected: str | None
) -> None:
    """Test thinking_level resolution across model families."""
    request = build_interaction_request(
        model=model,
        input_content="Hello",
        options={CONF_THINKING_LEVEL: thinking_level},
    )
    assert request["generation_config"].get("thinking_level") == expected


def test_build_interaction_request_logs_ignored_thinking_budget(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test ignoring a non-default thinking_budget is logged at debug level."""
    request = build_interaction_request(
        model="models/gemini-2.5-flash",
        input_content="Hello",
        options={CONF_THINKING_BUDGET: 0},
    )
    assert "thinking_budget" not in request["generation_config"]
    assert "Ignoring thinking_budget for models/gemini-2.5-flash" in caplog.text


def test_format_tools_empty_and_combined() -> None:
    """Test empty tool list, empty schema, and combining tools with Google Search."""
    assert format_tools_for_interactions() == []

    class EmptyTool(llm.Tool):
        name = "ping"
        description = "Ping tool"
        parameters = probatio.Schema({})

        @override
        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            return llm.ToolResult(data={})

    formatted = format_tools_for_interactions(
        tools=[EmptyTool()],
        enable_google_search=True,
    )
    assert len(formatted) == 2
    assert isinstance(formatted[0], interactions.Function)
    assert formatted[0].parameters is None
    assert isinstance(formatted[1], interactions.GoogleSearch)


def test_format_custom_serializer_forwarding() -> None:
    """Test custom_serializer is forwarded for tools and response_format."""
    seen: list[object] = []

    def _serializer(value: object) -> object:
        seen.append(value)
        return {"type": "string"}

    schema = probatio.Schema({"x": int})

    class CustomTool(llm.Tool):
        name = "custom"
        description = "Custom tool"
        parameters = schema

        @override
        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            return llm.ToolResult(data={})

    format_tools_for_interactions(tools=[CustomTool()], custom_serializer=_serializer)
    assert seen
    seen.clear()

    format_response_format(schema, custom_serializer=_serializer)
    assert seen


def test_build_interaction_request_defaults_and_stream_false() -> None:
    """Test default_max_tokens fallback, CONF_MAX_TOKENS override, and stream=False."""
    req_default = build_interaction_request(
        model=RECOMMENDED_CHAT_MODEL,
        input_content="Hi",
        default_max_tokens=1234,
        stream=False,
    )
    assert req_default["stream"] is False
    assert req_default["generation_config"]["max_output_tokens"] == 1234

    req_override = build_interaction_request(
        model=RECOMMENDED_CHAT_MODEL,
        input_content="Hi",
        options={CONF_MAX_TOKENS: 999},
        default_max_tokens=1234,
    )
    assert req_override["generation_config"]["max_output_tokens"] == 999
