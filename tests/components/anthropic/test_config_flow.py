"""Test the Anthropic config flow."""

import datetime as dt
from typing import Literal, cast
from unittest.mock import AsyncMock, patch

from anthropic import (
    APIConnectionError,
    APIError,
    APIResponseValidationError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    types,
)
from anthropic.pagination import AsyncPage
from anthropic.types import ModelInfo
from httpx2 import URL, Request, Response
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant import config_entries, data_entry_flow
from homeassistant.components.anthropic.config_flow import (
    DEFAULT_AI_TASK_OPTIONS,
    DEFAULT_CONVERSATION_OPTIONS,
)
from homeassistant.components.anthropic.const import (
    CONF_CHAT_MODEL,
    CONF_CODE_EXECUTION,
    CONF_EFFORT,
    CONF_FAST_MODE,
    CONF_MAX_TOKENS,
    CONF_PROMPT_CACHING,
    CONF_RECOMMENDED,
    CONF_THINKING_BUDGET,
    CONF_THINKING_TYPE,
    CONF_TOOL_SEARCH,
    CONF_WEB_FETCH,
    CONF_WEB_FETCH_MAX_USES,
    CONF_WEB_SEARCH,
    CONF_WEB_SEARCH_CITY,
    CONF_WEB_SEARCH_COUNTRY,
    CONF_WEB_SEARCH_MAX_USES,
    CONF_WEB_SEARCH_REGION,
    CONF_WEB_SEARCH_TIMEZONE,
    CONF_WEB_SEARCH_USER_LOCATION,
    DEFAULT,
    DEFAULT_AI_TASK_NAME,
    DEFAULT_CONVERSATION_NAME,
    DOMAIN,
)
from homeassistant.const import CONF_API_KEY, CONF_LLM_HASS_API, CONF_NAME, CONF_PROMPT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData

from . import model_list


@pytest.fixture
def mock_model_catalogue(mock_model_list: AsyncMock) -> list[ModelInfo]:
    """Allow tests to update the catalogue returned by the API."""
    models = list(model_list)

    def models_list(
        *,
        lifecycle: list[Literal["active", "deprecated", "retired"]] | None = None,
        timeout: float = 10.0,
    ) -> AsyncPage[ModelInfo]:
        """Return the catalogue matching the requested lifecycle stages."""
        lifecycles = lifecycle if lifecycle is not None else ["active", "deprecated"]
        return AsyncPage(
            data=[model for model in models if model.lifecycle in lifecycles],
            has_more=False,
        )

    mock_model_list.side_effect = models_list
    return models


async def test_form(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    with patch(
        "homeassistant.components.anthropic.config_flow.anthropic.resources.models.AsyncModels.list",
        new_callable=AsyncMock,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "api_key": "bla",
            },
        )

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["data"] == {
        "api_key": "bla",
    }
    assert result2["options"] == {}
    assert result2["subentries"] == [
        {
            "subentry_type": "conversation",
            "data": DEFAULT_CONVERSATION_OPTIONS,
            "title": DEFAULT_CONVERSATION_NAME,
            "unique_id": None,
        },
        {
            "subentry_type": "ai_task_data",
            "data": DEFAULT_AI_TASK_OPTIONS,
            "title": DEFAULT_AI_TASK_NAME,
            "unique_id": None,
        },
    ]
    assert len(mock_setup_entry.mock_calls) == 1


async def test_duplicate_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort on duplicate config entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    with patch(
        "homeassistant.components.anthropic.config_flow.anthropic.resources.models.AsyncModels.list",
        new_callable=AsyncMock,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_API_KEY: mock_config_entry.data[CONF_API_KEY],
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_init_component")
async def test_creating_conversation_subentry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating a conversation subentry."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": config_entries.SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert not result["errors"]

    result2 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: "Mock name", **DEFAULT_CONVERSATION_OPTIONS},
    )

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Mock name"

    processed_options = DEFAULT_CONVERSATION_OPTIONS.copy()
    processed_options[CONF_PROMPT] = processed_options[CONF_PROMPT].strip()

    assert result2["data"] == processed_options


@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_recommended_settings_hide_advanced_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
) -> None:
    """Hide model settings and ignore their stale values with recommended settings."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": config_entries.SOURCE_USER},
    )
    assert {
        key.schema: key.visible
        for key in result["data_schema"].schema
        if isinstance(key, data_entry_flow.Optional)
    } == {
        CONF_CHAT_MODEL: {"field": CONF_RECOMMENDED, "value": False},
        CONF_PROMPT_CACHING: {"field": CONF_RECOMMENDED, "value": False},
    }

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Recommended",
            CONF_RECOMMENDED: True,
            CONF_CHAT_MODEL: "invalid-model",
            CONF_PROMPT_CACHING: "invalid-strategy",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_CHAT_MODEL not in result["data"]
    assert CONF_PROMPT_CACHING not in result["data"]


@pytest.mark.usefixtures("mock_init_component")
async def test_creating_conversation_subentry_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating a conversation subentry when entry is not loaded."""
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    with patch(
        "anthropic.resources.models.AsyncModels.list",
        return_value=[],
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, "conversation"),
            context={"source": config_entries.SOURCE_USER},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(
            APIConnectionError(request=None), "cannot_connect", id="connection_error"
        ),
        pytest.param(APITimeoutError(request=None), "timeout_connect", id="timeout"),
        pytest.param(
            BadRequestError(
                message=(
                    "Your credit balance is too low to access"
                    " the Claude API. Please go to Plans &"
                    " Billing to upgrade or purchase credits."
                ),
                response=Response(
                    status_code=400,
                    request=Request(method="POST", url=URL()),
                ),
                body={"type": "error", "error": {"type": "invalid_request_error"}},
            ),
            "unknown",
            id="insufficient_credit",
        ),
        pytest.param(
            AuthenticationError(
                message="invalid x-api-key",
                response=Response(
                    status_code=401,
                    request=Request(method="POST", url=URL()),
                ),
                body={"type": "error", "error": {"type": "authentication_error"}},
            ),
            "authentication_error",
            id="authentication_error",
        ),
        pytest.param(
            InternalServerError(
                message=None,
                response=Response(
                    status_code=500,
                    request=Request(method="POST", url=URL()),
                ),
                body=None,
            ),
            "unknown",
            id="server_error",
        ),
        pytest.param(
            APIResponseValidationError(
                response=Response(
                    status_code=200,
                    request=Request(method="POST", url=URL()),
                ),
                body=None,
            ),
            "unknown",
            id="invalid_response",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_api_error(
    hass: HomeAssistant,
    side_effect: APIError,
    error: str,
) -> None:
    """Test that we handle API errors."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "homeassistant.components.anthropic.config_flow.anthropic.resources.models.AsyncModels.list",
        new_callable=AsyncMock,
        side_effect=side_effect,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "api_key": "bla",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    with patch(
        "homeassistant.components.anthropic.config_flow.anthropic.resources.models.AsyncModels.list",
        new_callable=AsyncMock,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "api_key": "blabla",
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "api_key": "blabla",
    }


@pytest.mark.usefixtures("mock_init_component")
async def test_subentry_options_thinking_budget_more_than_max(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test error about thinking budget being more than max tokens."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    options = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )

    # Configure initial step
    options = await hass.config_entries.subentries.async_configure(
        options["flow_id"],
        {
            "prompt": "Speak like a pirate",
            "recommended": False,
            "chat_model": "claude-haiku-4-5",
        },
    )
    assert options["type"] is FlowResultType.FORM
    assert options["step_id"] == "model"

    # Configure model step
    options = await hass.config_entries.subentries.async_configure(
        options["flow_id"],
        {
            "max_tokens": 8192,
            "thinking_budget": 16384,
        },
    )
    await hass.async_block_till_done()
    assert options["type"] is FlowResultType.FORM
    assert options["errors"] == {"thinking_budget": "thinking_budget_too_large"}

    # Try again
    options = await hass.config_entries.subentries.async_configure(
        options["flow_id"],
        {
            "max_tokens": 16384,
            "thinking_budget": 8192,
        },
    )
    await hass.async_block_till_done()
    assert options["type"] is FlowResultType.ABORT
    assert options["reason"] == "reconfigure_successful"
    assert subentry.data["max_tokens"] == 16384
    assert subentry.data["thinking_budget"] == 8192


@pytest.mark.parametrize(
    "model",
    [
        pytest.param("claude-opus-5-5", id="opus_5_5"),
        pytest.param("claude-fable-5", id="fable_5"),
        pytest.param("claude-fable-5-1", id="fable_5_1"),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.parametrize(
    "unsupported_type",
    [
        pytest.param("disabled", id="disabled"),
        pytest.param("between_tools", id="between_tools"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_creating_subentry_with_required_thinking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    model: str,
    subentry_type: str,
    unsupported_type: str,
) -> None:
    """Test models that require adaptive thinking exclude disabled thinking."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Adaptive thinking",
            CONF_RECOMMENDED: False,
            CONF_CHAT_MODEL: model,
        },
    )
    assert result["step_id"] == "model"
    assert CONF_THINKING_TYPE not in result["data_schema"].schema
    assert "none" not in result["data_schema"].schema[CONF_EFFORT].config["options"]
    assert CONF_THINKING_BUDGET not in result["data_schema"].schema

    with pytest.raises(InvalidData):
        await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_EFFORT: "none"}
        )

    with pytest.raises(InvalidData):
        await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_THINKING_TYPE: unsupported_type}
        )

    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_THINKING_TYPE] == "adaptive"
    assert result["data"][CONF_EFFORT] == "low"


@pytest.mark.parametrize(
    "model",
    [
        pytest.param("claude-haiku-5-5", id="haiku_5_5"),
        pytest.param("claude-opus-4-6", id="opus_4_6"),
        pytest.param("claude-opus-4-7", id="opus_4_7"),
        pytest.param("claude-opus-4-8", id="opus_4_8"),
        pytest.param("claude-opus-5", id="opus_5"),
        pytest.param("claude-sonnet-4-6", id="sonnet_4_6"),
        pytest.param("claude-sonnet-5", id="sonnet_5"),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_subentry_with_optional_thinking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    model: str,
    subentry_type: str,
) -> None:
    """Test supported adaptive models preserve disabled thinking on reconfiguration."""
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            CONF_CHAT_MODEL: "claude-opus-4-6",
            CONF_THINKING_TYPE: "disabled",
        },
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: model}
    )
    assert result["step_id"] == "model"
    assert (
        "disabled"
        in (result["data_schema"].schema[CONF_THINKING_TYPE].config["options"])
    )
    effort_key = next(
        key for key in result["data_schema"].schema if key == CONF_THINKING_TYPE
    )
    assert effort_key.description["suggested_value"] == "disabled"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_THINKING_TYPE: "disabled"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert subentry.data[CONF_THINKING_TYPE] == "disabled"
    assert subentry.data[CONF_EFFORT] == "low"


@pytest.mark.parametrize(
    "model",
    [
        pytest.param("claude-opus-5-5", id="opus_5_5"),
        pytest.param("claude-fable-5", id="fable_5"),
        pytest.param("claude-fable-5-1", id="fable_5_1"),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.parametrize(
    ("source_model", "current_thinking_type", "user_input", "expected_effort"),
    [
        pytest.param("claude-opus-4-6", "disabled", {}, "low", id="enable_thinking"),
        pytest.param(
            "claude-opus-4-6",
            "adaptive",
            {CONF_EFFORT: "high"},
            "high",
            id="preserve_thinking",
        ),
        pytest.param(
            "claude-sonnet-5-5", "between_tools", {}, "low", id="between_tools"
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_subentry_with_required_thinking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    model: str,
    subentry_type: str,
    source_model: str,
    current_thinking_type: str,
    user_input: dict[str, str],
    expected_effort: str,
) -> None:
    """Test migrating to a model that rejects disabled thinking clears disabled thinking."""
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            CONF_CHAT_MODEL: source_model,
            CONF_THINKING_TYPE: current_thinking_type,
            CONF_EFFORT: expected_effort,
        },
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: model}
    )
    assert result["step_id"] == "model"
    effort_key = next(key for key in result["data_schema"].schema if key == CONF_EFFORT)
    assert (effort_key.description or {}).get(
        "suggested_value", effort_key.default()
    ) == expected_effort

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert subentry.data[CONF_CHAT_MODEL] == model
    assert subentry.data[CONF_EFFORT] == expected_effort

    assert subentry.data[CONF_THINKING_TYPE] == "adaptive"


@pytest.mark.parametrize(
    ("model", "current_effort", "expected_thinking_options", "hidden_options"),
    [
        pytest.param(
            "claude-opus-4-5",
            "max",
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "high",
            },
            set(),
            id="unsupported_max",
        ),
        pytest.param(
            "claude-opus-4-5",
            "xhigh",
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "high",
            },
            set(),
            id="unsupported_xhigh",
        ),
        pytest.param(
            "claude-opus-4-6",
            "xhigh",
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "high",
            },
            set(),
            id="unsupported_xhigh_with_max",
        ),
        pytest.param(
            "claude-haiku-4-5",
            "high",
            {CONF_THINKING_TYPE: "enabled", CONF_THINKING_BUDGET: 1024},
            set(),
            id="unsupported_effort",
        ),
        pytest.param(
            "claude-fable-5",
            "max",
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "max"},
            {CONF_THINKING_TYPE},
            id="supported_max",
        ),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_subentry_thinking_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
    model: str,
    current_effort: str,
    expected_thinking_options: dict[str, str | int],
    hidden_options: set[str],
) -> None:
    """Test model changes clear invalid thinking settings before showing the form."""
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            CONF_CHAT_MODEL: "claude-fable-5",
            CONF_EFFORT: current_effort,
        },
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: model}
    )
    assert result["step_id"] == "model"
    thinking_options = {CONF_THINKING_TYPE, CONF_THINKING_BUDGET, CONF_EFFORT}
    visible_options = {
        option: expected_thinking_options[option]
        for option in expected_thinking_options.keys() - hidden_options
    }
    assert (
        set(result["data_schema"].schema) & thinking_options == visible_options.keys()
    )
    for option, expected_value in visible_options.items():
        key = next(key for key in result["data_schema"].schema if key == option)
        assert (key.description or {}).get(
            "suggested_value", key.default()
        ) == expected_value

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], visible_options
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert {
        option: subentry.data[option]
        for option in thinking_options & subentry.data.keys()
    } == expected_thinking_options


@pytest.mark.parametrize(
    ("code_execution_supported", "web_search_supported", "expected_tool_options"),
    [
        pytest.param(
            True,
            True,
            {
                CONF_CODE_EXECUTION: True,
                CONF_WEB_SEARCH: True,
                CONF_WEB_SEARCH_MAX_USES: 4,
                CONF_WEB_SEARCH_USER_LOCATION: False,
            },
            id="all_tools",
        ),
        pytest.param(
            False,
            True,
            {
                CONF_WEB_SEARCH: True,
                CONF_WEB_SEARCH_MAX_USES: 4,
                CONF_WEB_SEARCH_USER_LOCATION: False,
            },
            id="web_search_only",
        ),
        pytest.param(
            True,
            False,
            {CONF_CODE_EXECUTION: True},
            id="code_execution_only",
        ),
        pytest.param(False, False, {}, id="no_tools"),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_subentry_server_tools(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_catalogue: list[ModelInfo],
    subentry_type: str,
    code_execution_supported: bool,
    web_search_supported: bool,
    expected_tool_options: dict[str, bool | int],
) -> None:
    """Test model changes hide unsupported tools and remove their saved options."""
    model = next(
        model for model in model_list if model.id.startswith("claude-haiku-4-5")
    ).model_copy(deep=True)
    assert model.capabilities is not None
    assert not model.capabilities.code_execution.supported
    model.capabilities.server_tools.code_execution.supported = code_execution_supported
    model.capabilities.server_tools.web_search.supported = web_search_supported
    model.capabilities.server_tools.supported = (
        code_execution_supported or web_search_supported
    )

    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            CONF_CHAT_MODEL: "claude-sonnet-4-5",
            CONF_CODE_EXECUTION: True,
            CONF_WEB_SEARCH: True,
            CONF_WEB_SEARCH_MAX_USES: 4,
            CONF_WEB_SEARCH_USER_LOCATION: True,
            CONF_WEB_SEARCH_CITY: "San Francisco",
            CONF_WEB_SEARCH_REGION: "California",
            CONF_WEB_SEARCH_COUNTRY: "US",
            CONF_WEB_SEARCH_TIMEZONE: "America/Los_Angeles",
            CONF_WEB_FETCH: True,
            CONF_WEB_FETCH_MAX_USES: 6,
        },
    )
    await hass.async_block_till_done()
    mock_model_catalogue[:] = [model]

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: "claude-haiku-4-5"},
    )
    assert result["step_id"] == "model"
    tool_options = {
        CONF_CODE_EXECUTION,
        CONF_WEB_SEARCH,
        CONF_WEB_SEARCH_MAX_USES,
        CONF_WEB_SEARCH_USER_LOCATION,
    }
    assert set(result["data_schema"].schema) & tool_options == set(
        expected_tool_options
    )
    assert CONF_WEB_FETCH in result["data_schema"].schema
    assert CONF_WEB_FETCH_MAX_USES in result["data_schema"].schema

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            **expected_tool_options,
            CONF_WEB_FETCH: True,
            CONF_WEB_FETCH_MAX_USES: 6,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert {
        option: subentry.data[option] for option in tool_options & subentry.data.keys()
    } == expected_tool_options
    assert {
        CONF_WEB_SEARCH_CITY,
        CONF_WEB_SEARCH_REGION,
        CONF_WEB_SEARCH_COUNTRY,
        CONF_WEB_SEARCH_TIMEZONE,
    }.isdisjoint(subentry.data)
    assert subentry.data[CONF_WEB_FETCH] is True
    assert subentry.data[CONF_WEB_FETCH_MAX_USES] == 6


@pytest.mark.usefixtures("mock_init_component")
async def test_subentry_web_search_user_location(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test fetching user location."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    options_flow = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )

    # Configure initial step
    options = await hass.config_entries.subentries.async_configure(
        options_flow["flow_id"],
        {
            "prompt": "You are a helpful assistant",
            "recommended": False,
            "chat_model": "claude-sonnet-4-6",
        },
    )
    assert options["type"] is FlowResultType.FORM
    assert options["step_id"] == "model"

    hass.config.country = "US"
    hass.config.time_zone = "America/Los_Angeles"
    hass.states.async_set(
        "zone.home", "0", {"latitude": 37.7749, "longitude": -122.4194}
    )

    with patch(
        "anthropic.resources.messages.AsyncMessages.create",
        new_callable=AsyncMock,
        return_value=types.Message(
            type="message",
            id="mock_message_id",
            role="assistant",
            model=DEFAULT[CONF_CHAT_MODEL],
            usage=types.Usage(input_tokens=100, output_tokens=100),
            content=[
                types.TextBlock(
                    type="text",
                    text='{"city": "San Francisco", "region": "California"}',
                )
            ],
        ),
    ) as mock_create:
        # Configure model step
        options = await hass.config_entries.subentries.async_configure(
            options["flow_id"],
            {
                "max_tokens": 8192,
                "web_search": True,
                "web_search_max_uses": 5,
                "user_location": True,
            },
        )

    assert (
        mock_create.call_args.kwargs["messages"][0]["content"] == "Where are the "
        "following coordinates located: (37.7749, -122.4194)?"
    )
    assert options["type"] is FlowResultType.ABORT
    assert options["reason"] == "reconfigure_successful"
    assert subentry.data == {
        "chat_model": "claude-sonnet-4-6",
        "city": "San Francisco",
        "country": "US",
        "effort": "low",
        "max_tokens": 8192,
        "prompt": "You are a helpful assistant",
        "prompt_caching": "prompt",
        "recommended": False,
        "region": "California",
        "thinking_budget": 1024,
        "thinking_type": "adaptive",
        "timezone": "America/Los_Angeles",
        "tool_search": False,
        "user_location": True,
        "web_fetch": False,
        "web_search": True,
        "web_search_max_uses": 5,
        "code_execution": False,
    }


@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_model_list_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_list: AsyncMock,
    mock_model_catalogue: list[ModelInfo],
    subentry_type: str,
) -> None:
    """Refresh the catalogue before showing it and reuse it on submission."""
    mock_model_catalogue[:] = [
        model_list[0].model_copy(
            update={"id": "new-model", "display_name": "New model"}
        )
    ]
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    mock_model_list.reset_mock()

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["data_schema"].schema[CONF_CHAT_MODEL].config["options"] == [
        {"label": "New model", "value": "new-model"}
    ]
    assert mock_model_list.await_count == 2

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: "new-model"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "model"
    assert mock_model_list.await_count == 2


@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_model_list_refresh_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_list: AsyncMock,
    subentry_type: str,
) -> None:
    """Keep the cached catalogue available when its refresh fails."""
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    mock_model_list.reset_mock()
    mock_model_list.side_effect = APIConnectionError(request=None)

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert not result["errors"]
    models = result["data_schema"].schema[CONF_CHAT_MODEL].config["options"]
    assert len(models) == len(model_list)
    assert models[0] == {
        "label": model_list[0].display_name,
        "value": model_list[0].id,
    }
    mock_model_list.assert_awaited_once_with(lifecycle=["active"], timeout=10.0)


@pytest.mark.usefixtures("mock_init_component")
async def test_model_list(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_catalogue: list[ModelInfo],
    snapshot: SnapshotAssertion,
) -> None:
    """Test the model selector excludes retired models from the catalogue."""
    mock_model_catalogue.append(
        model_list[0].model_copy(update={"id": "retired-model", "lifecycle": "retired"})
    )
    mock_config_entry.runtime_data.async_set_updated_data(mock_model_catalogue)
    subentry = next(iter(mock_config_entry.subentries.values()))
    options = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    assert options["type"] is FlowResultType.FORM
    assert options["step_id"] == "init"
    assert options["data_schema"].schema["chat_model"].config["options"] == snapshot


@pytest.mark.parametrize(
    ("subentry_type", "expected_values"),
    [
        pytest.param(
            "ai_task_data", ["supported-model"], id="ai_task_structured_outputs"
        ),
        pytest.param(
            "conversation",
            ["supported-model", "unsupported-model", "unknown-model"],
            id="conversation_all_models",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_model_list_structured_outputs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_catalogue: list[ModelInfo],
    subentry_type: str,
    expected_values: list[str],
) -> None:
    """Only offer models with known structured output support for AI Tasks."""
    supported_model = model_list[0].model_copy(update={"id": "supported-model"})
    unsupported_model = model_list[0].model_copy(
        update={"id": "unsupported-model"}, deep=True
    )
    assert unsupported_model.capabilities is not None
    unsupported_model.capabilities.structured_outputs.supported = False
    unknown_model = model_list[0].model_copy(
        update={"id": "unknown-model", "capabilities": None}
    )
    mock_model_catalogue[:] = [supported_model, unsupported_model, unknown_model]
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert [
        option["value"]
        for option in result["data_schema"].schema[CONF_CHAT_MODEL].config["options"]
    ] == expected_values


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize("cached_model_count", [0, 1], ids=["retrieved", "cached"])
async def test_retired_model(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_catalogue: list[ModelInfo],
    cached_model_count: int,
) -> None:
    """Reject retired models entered as a custom model ID."""
    retired_model = model_list[0].model_copy(
        update={"id": "retired-model", "lifecycle": "retired"}
    )
    mock_model_catalogue[:] = [retired_model][:cached_model_count]
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": config_entries.SOURCE_USER},
    )
    with patch(
        "anthropic.resources.models.AsyncModels.retrieve", return_value=retired_model
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {
                CONF_NAME: "Claude",
                CONF_RECOMMENDED: False,
                CONF_CHAT_MODEL: retired_model.id,
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["errors"] == {CONF_CHAT_MODEL: "model_retired"}

    suggested = {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
        if isinstance(key.description, dict) and "suggested_value" in key.description
    }
    assert suggested.get(CONF_RECOMMENDED) is False
    assert suggested.get(CONF_CHAT_MODEL) == retired_model.id

    with patch(
        "anthropic.resources.models.AsyncModels.retrieve", return_value=model_list[0]
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {
                CONF_NAME: "Claude",
                CONF_RECOMMENDED: False,
                CONF_CHAT_MODEL: model_list[0].id,
            },
        )
    assert result["step_id"] == "model"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CHAT_MODEL] == model_list[0].id


@pytest.mark.usefixtures("mock_init_component")
async def test_invalid_model(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test exceptions during fetching model info."""
    options = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": config_entries.SOURCE_USER},
    )

    user_input = {
        CONF_NAME: "Mock name",
        **DEFAULT_CONVERSATION_OPTIONS,
        CONF_RECOMMENDED: False,
    }

    # Configure initial step but with api error
    with patch(
        "homeassistant.components.anthropic.config_flow.anthropic.resources.models.AsyncModels.retrieve",
        new_callable=AsyncMock,
        side_effect=InternalServerError(
            message="Mock server error",
            response=Response(
                status_code=500,
                request=Request(method="POST", url=URL()),
            ),
            body=None,
        ),
    ):
        options = await hass.config_entries.subentries.async_configure(
            options["flow_id"],
            {**user_input, CONF_CHAT_MODEL: "invalid-model-2-0"},
        )
    assert options["type"] is FlowResultType.FORM
    assert options["errors"] == {"chat_model": "api_error"}
    assert options["description_placeholders"] == {"message": "Mock server error"}

    # Try again
    with patch(
        "homeassistant.components.anthropic.config_flow.anthropic.resources.models.AsyncModels.retrieve",
        new_callable=AsyncMock,
        side_effect=NotFoundError(
            message="Model not found",
            response=Response(
                status_code=404,
                request=Request(method="GET", url=URL()),
            ),
            body={
                "type": "error",
                "error": {
                    "type": "not_found_error",
                    "message": "model: invalid-model-2-0",
                },
            },
        ),
    ):
        options = await hass.config_entries.subentries.async_configure(
            options["flow_id"],
            {**user_input, CONF_CHAT_MODEL: "invalid-model-2-0"},
        )
    assert options["type"] is FlowResultType.FORM
    assert options["errors"] == {"chat_model": "model_not_found"}

    # Try again with a valid model
    with patch(
        "homeassistant.components.anthropic.config_flow.anthropic.resources.models.AsyncModels.retrieve",
        new_callable=AsyncMock,
        return_value=ModelInfo(
            type="model",
            id="valid-model-4-5",
            created_at=dt.datetime(1970, 1, 1, tzinfo=dt.UTC),
            display_name="Valid Model 4-5",
            lifecycle="active",
        ),
    ):
        options = await hass.config_entries.subentries.async_configure(
            options["flow_id"],
            {**user_input, CONF_CHAT_MODEL: "valid-model-4-5"},
        )

    assert options["type"] is FlowResultType.FORM
    assert not options["errors"]
    assert options["step_id"] == "model"

    assert {
        CONF_CODE_EXECUTION,
        CONF_WEB_SEARCH,
        CONF_WEB_SEARCH_MAX_USES,
        CONF_WEB_SEARCH_USER_LOCATION,
        CONF_WEB_FETCH,
        CONF_WEB_FETCH_MAX_USES,
    } <= options["data_schema"].schema.keys()

    options = await hass.config_entries.subentries.async_configure(
        options["flow_id"],
        {},
    )

    assert options["type"] is FlowResultType.CREATE_ENTRY
    assert options["data"][CONF_CHAT_MODEL] == "valid-model-4-5"


@pytest.mark.parametrize(
    ("current_options", "new_options", "expected_options"),
    [
        pytest.param(  # Test converting single llm api format to list
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "",
                CONF_LLM_HASS_API: "assist",
            },
            (
                {
                    CONF_RECOMMENDED: True,
                    CONF_PROMPT: "",
                    CONF_LLM_HASS_API: ["assist"],
                },
            ),
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "",
                CONF_LLM_HASS_API: ["assist"],
            },
            id="recommended_to_recommended",
        ),
        pytest.param(  # Model with web search options
            {
                CONF_RECOMMENDED: False,
                CONF_CHAT_MODEL: "claude-sonnet-4-5",
                CONF_PROMPT: "bla",
                CONF_PROMPT_CACHING: "prompt",
                CONF_TOOL_SEARCH: False,
                CONF_WEB_FETCH: True,
                CONF_WEB_FETCH_MAX_USES: 6,
                CONF_WEB_SEARCH: True,
                CONF_WEB_SEARCH_MAX_USES: 4,
                CONF_WEB_SEARCH_USER_LOCATION: True,
                CONF_WEB_SEARCH_CITY: "San Francisco",
                CONF_WEB_SEARCH_REGION: "California",
                CONF_WEB_SEARCH_COUNTRY: "US",
                CONF_WEB_SEARCH_TIMEZONE: "America/Los_Angeles",
            },
            (
                {
                    CONF_RECOMMENDED: False,
                    CONF_PROMPT: "Speak like a pirate",
                    CONF_LLM_HASS_API: [],
                    CONF_CHAT_MODEL: "claude-haiku-4-5",
                    CONF_PROMPT_CACHING: "off",
                },
                {
                    CONF_WEB_FETCH: False,
                    CONF_WEB_FETCH_MAX_USES: 7,
                    CONF_WEB_SEARCH: False,
                    CONF_WEB_SEARCH_MAX_USES: 10,
                    CONF_WEB_SEARCH_USER_LOCATION: False,
                    CONF_TOOL_SEARCH: True,
                    CONF_CODE_EXECUTION: False,
                },
            ),
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_LLM_HASS_API: [],
                CONF_PROMPT_CACHING: "off",
                CONF_CHAT_MODEL: "claude-haiku-4-5",
                CONF_MAX_TOKENS: DEFAULT[CONF_MAX_TOKENS],
                CONF_THINKING_BUDGET: DEFAULT[CONF_THINKING_BUDGET],
                CONF_THINKING_TYPE: "enabled",
                CONF_TOOL_SEARCH: True,
                CONF_WEB_FETCH: False,
                CONF_WEB_FETCH_MAX_USES: 6,
                CONF_WEB_SEARCH: False,
                CONF_WEB_SEARCH_MAX_USES: 4,
                CONF_WEB_SEARCH_USER_LOCATION: True,
                CONF_CODE_EXECUTION: False,
            },
            id="disable_web_tools",
        ),
        pytest.param(  # Model with thinking budget options
            {
                CONF_RECOMMENDED: False,
                CONF_CHAT_MODEL: "claude-sonnet-4-6",
                CONF_PROMPT: "bla",
                CONF_LLM_HASS_API: ["assist"],
                CONF_PROMPT_CACHING: "off",
                CONF_TOOL_SEARCH: False,
                CONF_WEB_FETCH: False,
                CONF_WEB_FETCH_MAX_USES: 5,
                CONF_WEB_SEARCH: False,
                CONF_WEB_SEARCH_MAX_USES: 5,
                CONF_WEB_SEARCH_USER_LOCATION: False,
                CONF_MAX_TOKENS: 8192,
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 4096,
                CONF_CODE_EXECUTION: True,
            },
            (
                {
                    CONF_RECOMMENDED: False,
                    CONF_PROMPT: "Speak like a pirate",
                    CONF_CHAT_MODEL: "claude-sonnet-4-6",
                    CONF_PROMPT_CACHING: "automatic",
                },
                {
                    CONF_WEB_FETCH: False,
                    CONF_WEB_FETCH_MAX_USES: 8,
                    CONF_WEB_SEARCH: False,
                    CONF_WEB_SEARCH_MAX_USES: 10,
                    CONF_WEB_SEARCH_USER_LOCATION: False,
                    CONF_TOOL_SEARCH: True,
                    CONF_CODE_EXECUTION: False,
                    CONF_MAX_TOKENS: DEFAULT[CONF_MAX_TOKENS],
                    CONF_THINKING_BUDGET: 2048,
                },
            ),
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_PROMPT_CACHING: "automatic",
                CONF_CHAT_MODEL: "claude-sonnet-4-6",
                CONF_MAX_TOKENS: DEFAULT[CONF_MAX_TOKENS],
                CONF_EFFORT: "low",
                CONF_THINKING_BUDGET: 2048,
                CONF_THINKING_TYPE: "enabled",
                CONF_TOOL_SEARCH: True,
                CONF_WEB_FETCH: False,
                CONF_WEB_FETCH_MAX_USES: 5,
                CONF_WEB_SEARCH: False,
                CONF_WEB_SEARCH_MAX_USES: 5,
                CONF_WEB_SEARCH_USER_LOCATION: False,
                CONF_CODE_EXECUTION: False,
            },
            id="update_thinking_budget",
        ),
        pytest.param(  # Model with thinking effort options
            {
                CONF_RECOMMENDED: False,
                CONF_CHAT_MODEL: "claude-fable-5",
                CONF_PROMPT: "bla",
                CONF_PROMPT_CACHING: "automatic",
                CONF_TOOL_SEARCH: True,
                CONF_WEB_FETCH: False,
                CONF_WEB_FETCH_MAX_USES: 5,
                CONF_WEB_SEARCH: False,
                CONF_WEB_SEARCH_MAX_USES: 5,
                CONF_WEB_SEARCH_USER_LOCATION: False,
                CONF_CODE_EXECUTION: False,
                CONF_EFFORT: "max",
            },
            (
                {
                    CONF_RECOMMENDED: False,
                    CONF_PROMPT: "Speak like a pirate",
                    CONF_LLM_HASS_API: [],
                    CONF_CHAT_MODEL: "claude-opus-4-7",
                    CONF_PROMPT_CACHING: "prompt",
                },
                {
                    CONF_WEB_FETCH: False,
                    CONF_WEB_FETCH_MAX_USES: 9,
                    CONF_WEB_SEARCH: False,
                    CONF_WEB_SEARCH_MAX_USES: 10,
                    CONF_WEB_SEARCH_USER_LOCATION: False,
                    CONF_TOOL_SEARCH: False,
                    CONF_CODE_EXECUTION: True,
                    CONF_EFFORT: "xhigh",
                },
            ),
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_LLM_HASS_API: [],
                CONF_PROMPT_CACHING: "prompt",
                CONF_CHAT_MODEL: "claude-opus-4-7",
                CONF_MAX_TOKENS: DEFAULT[CONF_MAX_TOKENS],
                CONF_EFFORT: "xhigh",
                CONF_THINKING_TYPE: "adaptive",
                CONF_TOOL_SEARCH: False,
                CONF_WEB_FETCH: False,
                CONF_WEB_FETCH_MAX_USES: 5,
                CONF_WEB_SEARCH: False,
                CONF_WEB_SEARCH_MAX_USES: 5,
                CONF_WEB_SEARCH_USER_LOCATION: False,
                CONF_CODE_EXECUTION: True,
            },
            id="update_effort",
        ),
        pytest.param(  # Test switching from recommended to custom options
            {
                CONF_RECOMMENDED: True,
                CONF_PROMPT: "bla",
            },
            (
                {
                    CONF_RECOMMENDED: False,
                    CONF_PROMPT: "Speak like a pirate",
                    CONF_LLM_HASS_API: [],
                    CONF_CHAT_MODEL: "claude-haiku-4-5",
                    CONF_PROMPT_CACHING: "automatic",
                },
                {},
            ),
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_LLM_HASS_API: [],
                CONF_PROMPT_CACHING: "automatic",
                CONF_CHAT_MODEL: "claude-haiku-4-5",
                CONF_MAX_TOKENS: DEFAULT[CONF_MAX_TOKENS],
                CONF_THINKING_BUDGET: DEFAULT[CONF_THINKING_BUDGET],
                CONF_THINKING_TYPE: "enabled",
                CONF_TOOL_SEARCH: False,
                CONF_WEB_SEARCH: False,
                CONF_WEB_FETCH: False,
                CONF_CODE_EXECUTION: False,
            },
            id="recommended_to_custom",
        ),
        pytest.param(  # Test switching from custom to recommended options
            {
                CONF_RECOMMENDED: False,
                CONF_PROMPT: "Speak like a pirate",
                CONF_PROMPT_CACHING: "off",
                CONF_CHAT_MODEL: DEFAULT[CONF_CHAT_MODEL],
                CONF_MAX_TOKENS: DEFAULT[CONF_MAX_TOKENS],
                CONF_THINKING_TYPE: "adaptive",
                CONF_TOOL_SEARCH: True,
                CONF_WEB_FETCH: False,
                CONF_WEB_FETCH_MAX_USES: 5,
                CONF_WEB_SEARCH: False,
                CONF_WEB_SEARCH_MAX_USES: 5,
                CONF_WEB_SEARCH_USER_LOCATION: False,
                CONF_CODE_EXECUTION: True,
            },
            (
                {
                    CONF_RECOMMENDED: True,
                    CONF_LLM_HASS_API: ["assist"],
                    CONF_PROMPT: "",
                },
            ),
            {
                CONF_RECOMMENDED: True,
                CONF_LLM_HASS_API: ["assist"],
                CONF_PROMPT: "",
            },
            id="custom_to_recommended",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_subentry_options_switching(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    current_options: dict[str, str | int | bool | list[str]],
    new_options: tuple[dict[str, str | int | bool | list[str]], ...],
    expected_options: dict[str, str | int | bool | list[str]],
) -> None:
    """Test the subentry options form."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=current_options
    )
    await hass.async_block_till_done()

    subentry_flow = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    assert subentry_flow["step_id"] == "init"

    for step_options in new_options:
        assert subentry_flow["type"] is FlowResultType.FORM
        assert not subentry_flow["errors"]

        # Test that current options are showed as suggested values:
        for key in subentry_flow["data_schema"].schema:
            if (
                isinstance(key.description, dict)
                and "suggested_value" in key.description
                and key in current_options
            ):
                current_option = current_options[key]
                if key == CONF_LLM_HASS_API and isinstance(current_option, str):
                    current_option = [current_option]
                assert key.description["suggested_value"] == current_option

        # Configure current step
        subentry_flow = await hass.config_entries.subentries.async_configure(
            subentry_flow["flow_id"],
            step_options,
        )

    assert "errors" not in subentry_flow
    assert subentry_flow["type"] is FlowResultType.ABORT
    assert subentry_flow["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert subentry.data == expected_options


@pytest.mark.usefixtures("mock_init_component")
async def test_creating_ai_task_subentry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating an AI task subentry."""
    old_subentries = set(mock_config_entry.subentries)
    # Original conversation + original ai_task
    assert len(mock_config_entry.subentries) == 2

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_data"),
        context={"source": config_entries.SOURCE_USER},
    )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "init"
    assert not result.get("errors")

    result2 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            "name": "Custom AI Task",
            CONF_RECOMMENDED: True,
        },
    )

    assert result2.get("type") is FlowResultType.CREATE_ENTRY
    assert result2.get("title") == "Custom AI Task"
    assert result2.get("data") == {
        CONF_RECOMMENDED: True,
    }

    assert (
        len(mock_config_entry.subentries) == 3
    )  # Original conversation + original ai_task + new ai_task

    new_subentry_id = list(set(mock_config_entry.subentries) - old_subentries)[0]
    new_subentry = mock_config_entry.subentries[new_subentry_id]
    assert new_subentry.subentry_type == "ai_task_data"
    assert new_subentry.title == "Custom AI Task"


async def test_ai_task_subentry_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating an AI task subentry when entry is not loaded."""
    # Don't call mock_init_component to simulate not loaded state
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_data"),
        context={"source": config_entries.SOURCE_USER},
    )

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "entry_not_loaded"


@pytest.mark.usefixtures("mock_init_component")
async def test_creating_ai_task_subentry_additional(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating an AI task subentry with additional settings."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_data"),
        context={"source": config_entries.SOURCE_USER},
    )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "init"

    result2 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            "name": "Advanced AI Task",
            CONF_RECOMMENDED: False,
            CONF_CHAT_MODEL: "claude-sonnet-4-6",
        },
    )

    assert result2.get("type") is FlowResultType.FORM
    assert result2.get("step_id") == "model"

    # Configure model settings
    result4 = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MAX_TOKENS: 1200,
            CONF_WEB_SEARCH: False,
        },
    )

    assert result4.get("type") is FlowResultType.CREATE_ENTRY
    assert result4.get("title") == "Advanced AI Task"
    assert result4.get("data") == {
        CONF_RECOMMENDED: False,
        CONF_CHAT_MODEL: "claude-sonnet-4-6",
        CONF_MAX_TOKENS: 1200,
        CONF_EFFORT: "low",
        CONF_TOOL_SEARCH: False,
        CONF_WEB_FETCH: False,
        CONF_WEB_SEARCH: False,
        CONF_THINKING_BUDGET: 1024,
        CONF_THINKING_TYPE: "adaptive",
        CONF_CODE_EXECUTION: False,
        CONF_PROMPT_CACHING: "prompt",
    }


@pytest.fixture
async def setup_api_key_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    initial_state: config_entries.ConfigEntryState,
) -> None:
    """Optionally load the entry to register its real update listener."""
    if initial_state is config_entries.ConfigEntryState.LOADED:
        with patch(
            "anthropic.resources.models.AsyncModels.list",
            new_callable=AsyncMock,
            return_value=AsyncPage(data=model_list, has_more=False),
        ):
            assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
            await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("source", "step_id", "reason"),
    [
        pytest.param(
            config_entries.SOURCE_REAUTH,
            "reauth_confirm",
            "reauth_successful",
            id="reauth",
        ),
        pytest.param(
            config_entries.SOURCE_RECONFIGURE,
            "reconfigure",
            "reconfigure_successful",
            id="reconfigure",
        ),
    ],
)
@pytest.mark.parametrize(
    "initial_state",
    [
        pytest.param(config_entries.ConfigEntryState.NOT_LOADED, id="not_loaded"),
        pytest.param(
            config_entries.ConfigEntryState.LOADED,
            id="loaded",
        ),
    ],
)
@pytest.mark.usefixtures("setup_api_key_entry")
async def test_update_api_key(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source: str,
    step_id: str,
    reason: str,
    initial_state: config_entries.ConfigEntryState,
) -> None:
    """Test updating the key preserves subentries and reloads exactly once."""
    assert mock_config_entry.state is initial_state
    subentries = dict(mock_config_entry.subentries)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source, "entry_id": mock_config_entry.entry_id},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id

    with (
        patch(
            "anthropic.resources.models.AsyncModels.list",
            new_callable=AsyncMock,
            return_value=AsyncPage(data=model_list, has_more=False),
        ),
        patch.object(
            hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
        ) as mock_reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_API_KEY: "new_api_key"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert mock_config_entry.data[CONF_API_KEY] == "new_api_key"
    assert mock_config_entry.subentries == subentries
    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
    assert mock_config_entry.state is config_entries.ConfigEntryState.LOADED
    mock_reload.assert_awaited_once_with(mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("source", "step_id", "reason"),
    [
        pytest.param(
            config_entries.SOURCE_REAUTH,
            "reauth_confirm",
            "reauth_successful",
            id="reauth",
        ),
        pytest.param(
            config_entries.SOURCE_RECONFIGURE,
            "reconfigure",
            "reconfigure_successful",
            id="reconfigure",
        ),
    ],
)
@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(
            AuthenticationError(
                message="invalid x-api-key",
                response=Response(
                    401, request=Request("GET", "https://api.anthropic.com")
                ),
                body={"error": {"type": "authentication_error"}},
            ),
            "authentication_error",
            id="invalid_key",
        ),
        pytest.param(
            APIConnectionError(request=None), "cannot_connect", id="cannot_connect"
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_update_api_key_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source: str,
    step_id: str,
    reason: str,
    side_effect: APIError,
    error: str,
) -> None:
    """Test errors preserve the current key and allow retrying the same step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source, "entry_id": mock_config_entry.entry_id},
    )
    with patch("anthropic.resources.models.AsyncModels.list", side_effect=side_effect):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "invalid_api_key"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] == {"base": error}
    assert mock_config_entry.data[CONF_API_KEY] == "bla"

    with patch("anthropic.resources.models.AsyncModels.list", new_callable=AsyncMock):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new_api_key"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert mock_config_entry.data[CONF_API_KEY] == "new_api_key"


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(config_entries.SOURCE_REAUTH, id="reauth"),
        pytest.param(config_entries.SOURCE_RECONFIGURE, id="reconfigure"),
    ],
)
async def test_update_api_key_duplicate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source: str,
) -> None:
    """Test a key belonging to another entry cannot be used."""
    MockConfigEntry(domain=DOMAIN, data={CONF_API_KEY: "other_key"}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source, "entry_id": mock_config_entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "other_key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_API_KEY] == "bla"


@pytest.mark.parametrize(
    ("current_llm_apis", "suggested_llm_apis", "expected_options"),
    [
        pytest.param(
            "assist", ["assist"], ["assist", "homeassistant"], id="assist_string"
        ),
        pytest.param(
            ["assist"], ["assist"], ["assist", "homeassistant"], id="assist_list"
        ),
        pytest.param(
            "non-existent", [], ["assist", "homeassistant"], id="unknown_string"
        ),
        pytest.param(
            ["non-existent"], [], ["assist", "homeassistant"], id="unknown_list"
        ),
        pytest.param(
            ["assist", "non-existent"],
            ["assist"],
            ["assist", "homeassistant"],
            id="mixed_list",
        ),
        pytest.param(
            ["homeassistant"],
            ["homeassistant"],
            ["assist", "homeassistant"],
            id="homeassistant_list",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_conversation_subentry_llm_api_schema(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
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

    subentry_flow = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )

    assert subentry_flow["type"] is FlowResultType.FORM
    assert subentry_flow["step_id"] == "init"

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


@pytest.mark.parametrize(
    (
        "thinking_supported",
        "supported_types",
        "effort_supported",
        "supported_efforts",
        "expected_selectors",
        "expected_options",
    ),
    [
        pytest.param(
            True,
            ["disabled", "enabled", "adaptive", "between_tools"],
            True,
            ["low", "medium", "high"],
            {
                CONF_THINKING_TYPE: [
                    "disabled",
                    "enabled",
                    "adaptive",
                    "between_tools",
                ],
                CONF_EFFORT: ["low", "medium", "high"],
            },
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "low",
            },
            id="all_thinking_types",
        ),
        pytest.param(
            False,
            ["disabled", "enabled", "adaptive", "between_tools"],
            True,
            ["low", "high"],
            {CONF_EFFORT: ["low", "high"]},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "low"},
            id="effort_without_thinking",
        ),
        pytest.param(
            True,
            ["between_tools"],
            True,
            ["high"],
            {CONF_EFFORT: ["high"]},
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "high"},
            id="between_tools_only",
        ),
        pytest.param(
            True,
            ["between_tools"],
            False,
            [],
            {},
            {CONF_THINKING_TYPE: "between_tools"},
            id="between_tools_without_effort",
        ),
        pytest.param(
            True,
            ["between_tools"],
            True,
            ["high", "xhigh", "max"],
            {CONF_EFFORT: ["high", "xhigh", "max"]},
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "high"},
            id="between_tools_compatible_default_effort",
        ),
        pytest.param(
            True,
            ["disabled", "between_tools"],
            False,
            [],
            {CONF_THINKING_TYPE: ["disabled", "between_tools"]},
            {CONF_THINKING_TYPE: "disabled"},
            id="disabled_preferred_to_between_tools",
        ),
        pytest.param(
            True,
            ["disabled", "enabled"],
            False,
            ["low", "high"],
            {CONF_THINKING_TYPE: ["disabled", "enabled"]},
            {CONF_THINKING_TYPE: "enabled", CONF_THINKING_BUDGET: 1024},
            id="thinking_without_effort",
        ),
        pytest.param(
            True,
            ["enabled"],
            False,
            [],
            {},
            {CONF_THINKING_TYPE: "enabled", CONF_THINKING_BUDGET: 1024},
            id="enabled_only",
        ),
        pytest.param(
            True,
            ["adaptive"],
            True,
            ["low", "medium", "high"],
            {CONF_EFFORT: ["low", "medium", "high"]},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="adaptive_only",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_model_thinking_and_effort_capabilities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_catalogue: list[ModelInfo],
    thinking_supported: bool,
    supported_types: list[str],
    effort_supported: bool,
    supported_efforts: list[str],
    expected_selectors: dict[str, list[str]],
    expected_options: dict[str, str | int],
) -> None:
    """Build independent thinking and effort selectors from the API capabilities."""
    model = model_list[0].model_copy(deep=True, update={"id": "custom-model"})
    capabilities = cast(types.ModelCapabilities, model.capabilities)
    capabilities.thinking.supported = thinking_supported
    for thinking_type in ("disabled", "enabled", "adaptive", "between_tools"):
        getattr(capabilities.thinking.types, thinking_type).supported = (
            thinking_type in supported_types
        )
    capabilities.effort.supported = effort_supported
    for effort in ("low", "medium", "high", "xhigh", "max"):
        setattr(
            capabilities.effort,
            effort,
            types.CapabilitySupport(supported=effort in supported_efforts),
        )
    mock_model_catalogue[:] = [model]

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Custom",
            CONF_RECOMMENDED: False,
            CONF_CHAT_MODEL: model.id,
        },
    )
    assert result["step_id"] == "model"
    schema = result["data_schema"].schema
    assert {
        option: schema[option].config["options"]
        for option in {CONF_THINKING_TYPE, CONF_EFFORT} & schema.keys()
    } == expected_selectors
    thinking_options = {CONF_THINKING_TYPE, CONF_THINKING_BUDGET, CONF_EFFORT}
    assert thinking_options & schema.keys() == expected_selectors.keys() | (
        expected_options.keys() & {CONF_THINKING_BUDGET}
    )

    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert {
        option: result["data"][option]
        for option in thinking_options & result["data"].keys()
    } == expected_options


@pytest.mark.parametrize(
    ("thinking_budget", "expected_thinking_type"),
    [
        pytest.param(0, "disabled", id="disabled"),
        pytest.param(1024, "enabled", id="enabled"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_legacy_thinking_budget(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    thinking_budget: int,
    expected_thinking_type: str,
) -> None:
    """Preserve legacy manual thinking when adding an explicit thinking type."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            CONF_CHAT_MODEL: "claude-haiku-4-5",
            CONF_THINKING_BUDGET: thinking_budget,
        },
    )
    await hass.async_block_till_done()
    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: "claude-haiku-4-5"},
    )
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert subentry.data[CONF_THINKING_TYPE] == expected_thinking_type
    assert subentry.data[CONF_THINKING_BUDGET] == 1024


@pytest.mark.parametrize(
    "thinking_type",
    [
        pytest.param("disabled", id="disabled"),
        pytest.param("adaptive", id="adaptive"),
    ],
)
@pytest.mark.parametrize(
    "thinking_budget",
    [
        pytest.param(-1, id="negative_budget"),
        pytest.param("invalid", id="invalid_budget"),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_hidden_model_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    thinking_type: str,
    thinking_budget: int | str,
    subentry_type: str,
) -> None:
    """Hide dependent settings and ignore stale invalid values before validation."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Claude",
            CONF_RECOMMENDED: False,
            CONF_CHAT_MODEL: "claude-sonnet-4-6",
        },
    )
    assert {
        key.schema: key.visible
        for key in result["data_schema"].schema
        if isinstance(key, data_entry_flow.Optional)
    } == {
        CONF_THINKING_BUDGET: {"field": CONF_THINKING_TYPE, "value": "enabled"},
        CONF_WEB_SEARCH_MAX_USES: {"field": CONF_WEB_SEARCH, "value": True},
        CONF_WEB_SEARCH_USER_LOCATION: {"field": CONF_WEB_SEARCH, "value": True},
        CONF_WEB_FETCH_MAX_USES: {"field": CONF_WEB_FETCH, "value": True},
    }
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_THINKING_TYPE: thinking_type,
            CONF_MAX_TOKENS: 1024,
            CONF_THINKING_BUDGET: thinking_budget,
            CONF_EFFORT: "high",
            CONF_WEB_SEARCH: False,
            CONF_WEB_SEARCH_MAX_USES: -1,
            CONF_WEB_SEARCH_USER_LOCATION: "invalid",
            CONF_WEB_FETCH: False,
            CONF_WEB_FETCH_MAX_USES: -1,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_THINKING_TYPE] == thinking_type
    assert result["data"][CONF_THINKING_BUDGET] == DEFAULT[CONF_THINKING_BUDGET]
    assert result["data"][CONF_EFFORT] == "high"
    assert {
        CONF_WEB_SEARCH_MAX_USES,
        CONF_WEB_SEARCH_USER_LOCATION,
        CONF_WEB_FETCH_MAX_USES,
    }.isdisjoint(result["data"])


@pytest.mark.parametrize(
    "user_input",
    [
        pytest.param(
            {CONF_THINKING_TYPE: "enabled", CONF_THINKING_BUDGET: -1},
            id="thinking_budget",
        ),
        pytest.param(
            {CONF_WEB_SEARCH: True, CONF_WEB_SEARCH_MAX_USES: -1},
            id="web_search_limit",
        ),
        pytest.param(
            {CONF_WEB_SEARCH: True, CONF_WEB_SEARCH_USER_LOCATION: "invalid"},
            id="web_search_location",
        ),
        pytest.param(
            {CONF_WEB_FETCH: True, CONF_WEB_FETCH_MAX_USES: -1},
            id="web_fetch_limit",
        ),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_visible_model_options_validation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    user_input: dict[str, str | bool | int],
    subentry_type: str,
) -> None:
    """Validate dependent fields when their controlling option enables them."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Claude",
            CONF_RECOMMENDED: False,
            CONF_CHAT_MODEL: "claude-sonnet-4-6",
        },
    )
    with pytest.raises(InvalidData):
        await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input
        )


@pytest.mark.parametrize(
    "thinking_type",
    [
        pytest.param("disabled", id="disabled"),
        pytest.param("adaptive", id="adaptive"),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_preserves_hidden_model_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    thinking_type: str,
    subentry_type: str,
) -> None:
    """Retain saved preferences while their dependent controls are hidden."""
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    dormant_options = {
        CONF_THINKING_BUDGET: 2048,
        CONF_WEB_SEARCH_MAX_USES: 7,
        CONF_WEB_SEARCH_USER_LOCATION: True,
        CONF_WEB_FETCH_MAX_USES: 9,
    }
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            CONF_CHAT_MODEL: "claude-sonnet-4-6",
            CONF_THINKING_TYPE: "enabled",
            **dormant_options,
        },
    )
    await hass.async_block_till_done()
    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: "claude-sonnet-4-6"},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_THINKING_TYPE: thinking_type,
            CONF_THINKING_BUDGET: -1,
            CONF_WEB_SEARCH: False,
            CONF_WEB_SEARCH_MAX_USES: -1,
            CONF_WEB_SEARCH_USER_LOCATION: "invalid",
            CONF_WEB_FETCH: False,
            CONF_WEB_FETCH_MAX_USES: -1,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert {key: subentry.data[key] for key in dormant_options} == dormant_options
    assert subentry.data[CONF_THINKING_TYPE] == thinking_type
    assert subentry.data[CONF_WEB_SEARCH] is False
    assert subentry.data[CONF_WEB_FETCH] is False


@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_required_enabled_thinking_budget(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_catalogue: list[ModelInfo],
    subentry_type: str,
) -> None:
    """Validate the budget when the only supported thinking type is hidden."""
    model = model_list[0].model_copy(deep=True, update={"id": "custom-model"})
    assert model.capabilities is not None
    model.capabilities.thinking.types.adaptive.supported = False
    model.capabilities.thinking.types.disabled.supported = False
    model.capabilities.thinking.types.enabled.supported = True
    mock_model_catalogue[:] = [model]

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Claude",
            CONF_RECOMMENDED: False,
            CONF_CHAT_MODEL: model.id,
        },
    )
    assert CONF_THINKING_TYPE not in result["data_schema"].schema
    budget_field = next(
        key for key in result["data_schema"].schema if key == CONF_THINKING_BUDGET
    )
    assert budget_field.visible is True
    with pytest.raises(InvalidData):
        await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_THINKING_BUDGET: -1}
        )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_MAX_TOKENS: 1024, CONF_THINKING_BUDGET: 1024},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_THINKING_BUDGET: "thinking_budget_too_large"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_THINKING_BUDGET: 2048}
    )
    assert result["errors"] == {CONF_THINKING_BUDGET: "thinking_budget_too_large"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MAX_TOKENS: 4096}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_THINKING_TYPE] == "enabled"
    assert result["data"][CONF_THINKING_BUDGET] == 2048


@pytest.mark.parametrize(
    ("source_model_id", "model_id", "thinking_type"),
    [
        pytest.param(
            "claude-haiku-5-5", "claude-haiku-5-5", "disabled", id="haiku_5_5"
        ),
        pytest.param("claude-opus-5", "claude-opus-5", "disabled", id="opus_5"),
        pytest.param(
            "claude-sonnet-5-5",
            "claude-sonnet-5-5",
            "between_tools",
            id="sonnet_5_5",
        ),
        pytest.param(
            "claude-sonnet-5-5",
            "custom-model",
            "between_tools",
            id="custom_model",
        ),
    ],
)
@pytest.mark.parametrize(
    "version_suffix",
    [pytest.param("", id="alias"), pytest.param("-20260724", id="versioned")],
)
@pytest.mark.parametrize(
    "effort",
    [pytest.param("xhigh", id="xhigh"), pytest.param("max", id="max")],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_effort_requires_thinking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_catalogue: list[ModelInfo],
    source_model_id: str,
    model_id: str,
    thinking_type: str,
    version_suffix: str,
    effort: str,
) -> None:
    """Reject incompatible combinations even when each field is supported."""
    model = next(
        model for model in model_list if model.id == source_model_id
    ).model_copy(deep=True, update={"id": model_id + version_suffix})
    mock_model_catalogue[:] = [model]
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Claude",
            CONF_RECOMMENDED: False,
            CONF_CHAT_MODEL: model.id,
        },
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_THINKING_TYPE: thinking_type, CONF_EFFORT: effort},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_EFFORT: "effort_requires_thinking"}
    assert {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key in {CONF_THINKING_TYPE, CONF_EFFORT}
    } == {CONF_THINKING_TYPE: thinking_type, CONF_EFFORT: effort}

    # Retrying without changed values must preserve the incompatible combination.
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["errors"] == {CONF_EFFORT: "effort_requires_thinking"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: effort},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_THINKING_TYPE] == "adaptive"
    assert result["data"][CONF_EFFORT] == effort


@pytest.mark.parametrize(
    ("model", "thinking_type", "effort"),
    [
        pytest.param("claude-opus-4-7", "disabled", "xhigh", id="opus_4_7_xhigh"),
        pytest.param("claude-opus-4-7", "disabled", "max", id="opus_4_7_max"),
        pytest.param("claude-opus-4-8", "disabled", "xhigh", id="opus_4_8_xhigh"),
        pytest.param("claude-opus-4-8", "disabled", "max", id="opus_4_8_max"),
        pytest.param(
            "claude-sonnet-5-5", "between_tools", "low", id="between_tools_low"
        ),
        pytest.param(
            "claude-sonnet-5-5", "between_tools", "medium", id="between_tools_medium"
        ),
        pytest.param(
            "claude-sonnet-5-5", "between_tools", "high", id="between_tools_high"
        ),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_effort_without_thinking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    model: str,
    thinking_type: str,
    effort: str,
    subentry_type: str,
) -> None:
    """Allow effort without thinking when the model supports the combination."""
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: "Claude", CONF_RECOMMENDED: False, CONF_CHAT_MODEL: model},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_THINKING_TYPE: thinking_type, CONF_EFFORT: effort},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_THINKING_TYPE] == thinking_type
    assert result["data"][CONF_EFFORT] == effort


@pytest.mark.usefixtures("mock_init_component")
async def test_missing_effort_level_capability(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_catalogue: list[ModelInfo],
) -> None:
    """Exclude an effort level that the Models API does not report."""
    model = model_list[0].model_copy(deep=True, update={"id": "custom-model"})
    assert model.capabilities is not None
    model.capabilities.effort.xhigh = None
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={CONF_CHAT_MODEL: "claude-haiku-5-5", CONF_EFFORT: "xhigh"},
    )
    await hass.async_block_till_done()
    mock_model_catalogue[:] = [model]
    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: model.id}
    )
    assert result["data_schema"].schema[CONF_EFFORT].config["options"] == [
        "low",
        "medium",
        "high",
        "max",
    ]
    with pytest.raises(InvalidData):
        await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_EFFORT: "xhigh"}
        )
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert subentry.data[CONF_EFFORT] == "high"


@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_model_token_limits(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
) -> None:
    """Clamp token limits to the new model before showing its configuration form."""
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    original_options = {
        CONF_CHAT_MODEL: "claude-sonnet-4-6",
        CONF_THINKING_TYPE: "enabled",
        CONF_MAX_TOKENS: 128000,
        CONF_THINKING_BUDGET: 100000,
    }
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=original_options
    )
    await hass.async_block_till_done()
    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: "claude-haiku-4-5"},
    )
    assert result["step_id"] == "model"
    assert {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key in {CONF_MAX_TOKENS, CONF_THINKING_BUDGET}
    } == {CONF_MAX_TOKENS: 64000, CONF_THINKING_BUDGET: 63999}
    assert subentry.data == original_options

    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    await hass.async_block_till_done()
    assert subentry.data[CONF_MAX_TOKENS] == 64000
    assert subentry.data[CONF_THINKING_BUDGET] == 63999


FAST_MODE_SHOWN = ({CONF_FAST_MODE: False}, {CONF_FAST_MODE: True}, True)
FAST_MODE_HIDDEN = ({}, {}, None)


@pytest.mark.parametrize(
    (
        "model_id",
        "source_model_id",
        "expected_defaults",
        "user_input",
        "expected_fast_mode",
    ),
    [
        pytest.param("claude-opus-5-5", None, *FAST_MODE_SHOWN, id="opus_5_5"),
        pytest.param(
            "claude-opus-5-5-20261101",
            "claude-opus-5-5",
            *FAST_MODE_SHOWN,
            id="dated_opus_5_5",
        ),
        pytest.param(
            "claude-fable-5-2", "claude-fable-5-1", *FAST_MODE_SHOWN, id="fable_5_2"
        ),
        pytest.param(
            "claude-mythos-5-2", "claude-fable-5-1", *FAST_MODE_SHOWN, id="mythos_5_2"
        ),
        pytest.param("claude-opus-5", None, *FAST_MODE_HIDDEN, id="opus_5"),
        pytest.param("claude-sonnet-5-5", None, *FAST_MODE_HIDDEN, id="sonnet_5_5"),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_fast_mode_option(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_catalogue: list[ModelInfo],
    model_id: str,
    source_model_id: str | None,
    expected_defaults: dict[str, bool],
    user_input: dict[str, bool],
    expected_fast_mode: bool | None,
    subentry_type: str,
) -> None:
    """Offer fast mode only on models that support it."""
    if source_model_id is not None:
        mock_model_catalogue.append(
            next(
                model for model in model_list if model.id == source_model_id
            ).model_copy(update={"id": model_id})
        )
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_NAME: "Claude", CONF_RECOMMENDED: False, CONF_CHAT_MODEL: model_id},
    )
    assert result["step_id"] == "model"
    assert {
        key.schema: key.default()
        for key in result["data_schema"].schema
        if key == CONF_FAST_MODE
    } == expected_defaults

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"].get(CONF_FAST_MODE) is expected_fast_mode


@pytest.mark.parametrize(
    ("model_id", "expected_suggested", "user_input", "expected_fast_mode"),
    [
        pytest.param(
            "claude-opus-5-5",
            {CONF_FAST_MODE: True},
            {CONF_FAST_MODE: True},
            True,
            id="supported",
        ),
        pytest.param("claude-sonnet-5-5", {}, {}, None, id="unsupported"),
    ],
)
@pytest.mark.parametrize(
    "subentry_type",
    [
        pytest.param("conversation", id="conversation"),
        pytest.param("ai_task_data", id="ai_task"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_reconfigure_fast_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    model_id: str,
    expected_suggested: dict[str, bool],
    user_input: dict[str, bool],
    expected_fast_mode: bool | None,
    subentry_type: str,
) -> None:
    """Keep fast mode on supported models and drop it when switching away."""
    subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={CONF_CHAT_MODEL: "claude-opus-5-5", CONF_FAST_MODE: True},
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_RECOMMENDED: False, CONF_CHAT_MODEL: model_id}
    )
    assert result["step_id"] == "model"
    assert {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key == CONF_FAST_MODE
    } == expected_suggested

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert subentry.data.get(CONF_FAST_MODE) is expected_fast_mode
