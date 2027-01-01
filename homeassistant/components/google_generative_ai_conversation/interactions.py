"""Interactions API support for the Google Generative AI Conversation integration."""

from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from google.genai import interactions
import probatio

from homeassistant.helpers import llm

from .const import (
    CONF_DANGEROUS_BLOCK_THRESHOLD,
    CONF_HARASSMENT_BLOCK_THRESHOLD,
    CONF_HATE_BLOCK_THRESHOLD,
    CONF_MAX_TOKENS,
    CONF_SEXUAL_BLOCK_THRESHOLD,
    CONF_TEMPERATURE,
    CONF_THINKING_BUDGET,
    CONF_THINKING_LEVEL,
    CONF_TOP_P,
    LOGGER,
    RECOMMENDED_HARM_BLOCK_THRESHOLD,
    RECOMMENDED_MAX_TOKENS,
    RECOMMENDED_TEMPERATURE,
    RECOMMENDED_THINKING_BUDGET,
    RECOMMENDED_THINKING_LEVEL,
    RECOMMENDED_TOP_P,
)
from .entity import resolve_thinking_level, supports_custom_sampling

_SAFETY_SETTING_CATEGORIES: tuple[tuple[str, interactions.HarmCategory], ...] = (
    (CONF_HATE_BLOCK_THRESHOLD, "hate_speech"),
    (CONF_HARASSMENT_BLOCK_THRESHOLD, "harassment"),
    (CONF_DANGEROUS_BLOCK_THRESHOLD, "dangerous_content"),
    (CONF_SEXUAL_BLOCK_THRESHOLD, "sexually_explicit"),
)


def format_tools_for_interactions(
    tools: list[llm.Tool] | None = None,
    *,
    custom_serializer: Callable[[Any], Any] | None = None,
    enable_google_search: bool = False,
) -> list[interactions.Tool]:
    """Format tools for the Gemini Interactions API."""
    formatted_tools: list[interactions.Tool] = []

    if tools:
        serializer = custom_serializer or llm.selector_serializer
        formatted_tools.extend(
            interactions.Function(
                name=tool.name,
                description=tool.description,
                parameters=(
                    probatio.to_openapi(
                        tool.parameters,
                        custom_serializer=serializer,
                    )
                    if tool.parameters.schema
                    else None
                ),
            )
            for tool in tools
        )

    if enable_google_search:
        formatted_tools.append(interactions.GoogleSearch())

    return formatted_tools


def format_response_format(
    structure: probatio.Schema | None,
    *,
    custom_serializer: Callable[[Any], Any] | None = None,
) -> interactions.TextResponseFormat | None:
    """Format structured output response_format for the Gemini Interactions API."""
    if not structure:
        return None

    serializer = custom_serializer or llm.selector_serializer
    return interactions.TextResponseFormat(
        type="text",
        mime_type="application/json",
        schema_=probatio.to_openapi(
            structure,
            custom_serializer=serializer,
        ),
    )


def format_safety_settings(
    options: Mapping[str, Any],
) -> list[interactions.SafetySettingParam]:
    """Format configured safety thresholds for the Interactions API."""
    return [
        {
            "type": harm_category,
            "threshold": cast(
                interactions.Threshold,
                str(options.get(option_key, RECOMMENDED_HARM_BLOCK_THRESHOLD)).lower(),
            ),
        }
        for option_key, harm_category in _SAFETY_SETTING_CATEGORIES
    ]


def build_interaction_request(
    *,
    model: str,
    input_content: (
        str
        | Sequence[interactions.Step]
        | Sequence[interactions.StepParam]
        | Sequence[interactions.Content]
        | Sequence[interactions.ContentParam]
    ),
    options: Mapping[str, Any] | None = None,
    system_instruction: str | None = None,
    tools: Sequence[interactions.Tool] | None = None,
    response_format: (
        interactions.ResponseFormat | Sequence[interactions.ResponseFormat] | None
    ) = None,
    default_max_tokens: int | None = None,
    stream: bool = True,
) -> dict[str, Any]:
    """Build the request dictionary for a Gemini Interactions API call.

    Always sets store=False for stateless conversation handling.
    """
    options = options or {}

    request: dict[str, Any] = {
        "model": model,
        "input": input_content,
        "stream": stream,
        "store": False,
        "safety_settings": format_safety_settings(options),
    }

    if system_instruction:
        request["system_instruction"] = system_instruction

    if tools:
        request["tools"] = tools

    if response_format:
        request["response_format"] = response_format

    generation_config: dict[str, Any] = {
        "max_output_tokens": options.get(
            CONF_MAX_TOKENS,
            default_max_tokens
            if default_max_tokens is not None
            else RECOMMENDED_MAX_TOKENS,
        ),
    }

    if supports_custom_sampling(model):
        generation_config["temperature"] = options.get(
            CONF_TEMPERATURE, RECOMMENDED_TEMPERATURE
        )
        generation_config["top_p"] = options.get(CONF_TOP_P, RECOMMENDED_TOP_P)

    if (
        thinking_level := resolve_thinking_level(
            model, options.get(CONF_THINKING_LEVEL, RECOMMENDED_THINKING_LEVEL)
        )
    ) is not None:
        generation_config["thinking_level"] = thinking_level
    elif (
        options.get(CONF_THINKING_BUDGET, RECOMMENDED_THINKING_BUDGET)
        != RECOMMENDED_THINKING_BUDGET
    ):
        LOGGER.debug(
            "Ignoring thinking_budget for %s: not supported by Interactions API",
            model,
        )

    request["generation_config"] = generation_config

    return request
