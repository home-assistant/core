"""Test the OVHcloud AI Endpoints config flow."""

from unittest.mock import AsyncMock

import httpx2
from openai import AuthenticationError, OpenAIError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import ai_task, conversation
from homeassistant.components.ovhcloud_ai_endpoints.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_KEY, CONF_LLM_HASS_API, CONF_MODEL, CONF_PROMPT
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from . import setup_integration


@pytest.mark.usefixtures("mock_setup_entry")
async def test_full_flow(hass: HomeAssistant, mock_openai_client: AsyncMock) -> None:
    """Test the full config flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "bla"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "OVHcloud AI Endpoints"
    assert result["data"] == {CONF_API_KEY: "bla"}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_second_account(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a second account with a different API key can be added."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "different_key"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "OVHcloud AI Endpoints"
    assert result["data"] == {CONF_API_KEY: "different_key"}


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (
            AuthenticationError(
                message="invalid key",
                response=httpx2.Response(
                    status_code=401,
                    request=httpx2.Request(method="POST", url="https://example.com"),
                ),
                body=None,
            ),
            "invalid_auth",
        ),
        (OpenAIError("boom"), "cannot_connect"),
        (Exception("boom"), "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_errors(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    exception: Exception,
    error: str,
) -> None:
    """Test errors raised while validating the API key."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    mock_openai_client.chat.completions.create.side_effect = exception

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "bla"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_openai_client.chat.completions.create.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "bla"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_duplicate_entry(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test aborting the flow if an entry with the same API key already exists."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "bla"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_create_conversation_agent(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating a conversation agent subentry."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]
    assert result["step_id"] == "init"

    assert result["data_schema"].schema["model"].config["options"] == [
        {
            "value": "Meta-Llama-3_3-70B-Instruct",
            "label": "Meta-Llama-3_3-70B-Instruct",
        },
        {"value": "Mistral-Nemo-Instruct-2407", "label": "Mistral-Nemo-Instruct-2407"},
    ]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "Meta-Llama-3_3-70B-Instruct",
            CONF_PROMPT: "you are an assistant",
            CONF_LLM_HASS_API: ["assist"],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Meta-Llama-3_3-70B-Instruct"
    assert result["data"] == {
        CONF_MODEL: "Meta-Llama-3_3-70B-Instruct",
        CONF_PROMPT: "you are an assistant",
        CONF_LLM_HASS_API: ["assist"],
    }


async def test_create_conversation_agent_no_control(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creating a conversation agent without LLM API control."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "conversation"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_MODEL: "Mistral-Nemo-Instruct-2407",
            CONF_PROMPT: "you are an assistant",
            CONF_LLM_HASS_API: [],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_MODEL: "Mistral-Nemo-Instruct-2407",
        CONF_PROMPT: "you are an assistant",
        CONF_LLM_HASS_API: [],
    }


async def test_create_ai_task_agent(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test creating an AI task with its own model."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "ai_task_data"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert set(result["data_schema"].schema) == {CONF_MODEL}
    assert result["data_schema"].schema[CONF_MODEL].config["options"] == [
        {
            "value": "Meta-Llama-3_3-70B-Instruct",
            "label": "Meta-Llama-3_3-70B-Instruct",
        },
        {"value": "Mistral-Nemo-Instruct-2407", "label": "Mistral-Nemo-Instruct-2407"},
    ]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "Meta-Llama-3_3-70B-Instruct"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Meta-Llama-3_3-70B-Instruct"
    assert result["data"] == {CONF_MODEL: "Meta-Llama-3_3-70B-Instruct"}

    await hass.async_block_till_done()
    entity = entity_registry.async_get("ai_task.meta_llama_3_3_70b_instruct")
    assert entity is not None
    assert entity.config_subentry_id is not None
    subentry = mock_config_entry.subentries[entity.config_subentry_id]
    assert subentry.subentry_type == "ai_task_data"
    assert subentry.data[CONF_MODEL] == "Meta-Llama-3_3-70B-Instruct"


@pytest.mark.parametrize("subentry_type", ["conversation", "ai_task_data"])
@pytest.mark.parametrize(
    ("exception", "reason"),
    [
        (OpenAIError("boom"), "cannot_connect"),
        (Exception("boom"), "unknown"),
    ],
)
async def test_subentry_exceptions(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    reason: str,
    subentry_type: str,
) -> None:
    """Test the subentry flow aborts when the API call fails."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.models.list.side_effect = exception

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize("subentry_type", ["conversation", "ai_task_data"])
async def test_subentry_entry_not_loaded(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    subentry_type: str,
) -> None:
    """Test the subentry flow aborts when the parent entry is not loaded."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry_type),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


async def test_reauth_flow(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reauth flow updates the API key."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new_key"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new_key"


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (
            AuthenticationError(
                message="invalid key",
                response=httpx2.Response(
                    status_code=401,
                    request=httpx2.Request(method="POST", url="https://example.com"),
                ),
                body=None,
            ),
            "invalid_auth",
        ),
        (OpenAIError("boom"), "cannot_connect"),
        (Exception("boom"), "unknown"),
    ],
)
async def test_reauth_flow_errors(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    error: str,
) -> None:
    """Test errors during reauth and recovery."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    mock_openai_client.chat.completions.create.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new_key"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_openai_client.chat.completions.create.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new_key"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new_key"


async def test_reconfigure_flow(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reconfigure flow updates the API key."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new_key"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new_key"


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (
            AuthenticationError(
                message="invalid key",
                response=httpx2.Response(
                    status_code=401,
                    request=httpx2.Request(method="POST", url="https://example.com"),
                ),
                body=None,
            ),
            "invalid_auth",
        ),
        (OpenAIError("boom"), "cannot_connect"),
        (Exception("boom"), "unknown"),
    ],
)
async def test_reconfigure_flow_errors(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    error: str,
) -> None:
    """Test errors during reconfigure and recovery."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    mock_openai_client.chat.completions.create.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new_key"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_openai_client.chat.completions.create.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new_key"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new_key"


async def test_reconfigure_flow_duplicate(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure aborts when the new API key belongs to another entry."""
    mock_config_entry.add_to_hass(hass)
    other_entry = MockConfigEntry(
        title="OVHcloud AI Endpoints",
        domain=DOMAIN,
        data={CONF_API_KEY: "other_key"},
    )
    other_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "other_key"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_flow_same_key(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring with the same API key succeeds (entry excluded from match)."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "bla"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "bla"


async def test_reconfigure_conversation_agent_without_model_list(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test editing a conversation agent with an unavailable model list."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    subentry = mock_config_entry.subentries["AI_COMPLETION"]
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data={**subentry.data, CONF_MODEL: "removed-model"}
    )
    await hass.async_block_till_done()
    mock_openai_client.models.list.reset_mock()
    mock_openai_client.models.list.side_effect = OpenAIError("unavailable")

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    assert result["type"] is FlowResultType.FORM
    assert set(result["data_schema"].schema) == {CONF_PROMPT, CONF_LLM_HASS_API}
    user_input = result["data_schema"](
        {CONF_PROMPT: "updated prompt", CONF_LLM_HASS_API: ["assist"]}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[subentry.subentry_id].data == {
        CONF_MODEL: "removed-model",
        CONF_PROMPT: "updated prompt",
        CONF_LLM_HASS_API: ["assist"],
    }
    mock_openai_client.models.list.assert_not_called()


async def test_reconfigure_conversation_agent(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring the prompt and LLM APIs of a conversation agent."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    task_subentry = mock_config_entry.subentries["AI_TASK"]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        task_subentry,
        data={CONF_MODEL: "Meta-Llama-3_3-70B-Instruct"},
    )
    await hass.async_block_till_done()
    subentry_id = next(iter(mock_config_entry.subentries))

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert CONF_MODEL not in result["data_schema"].schema

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_PROMPT: "updated prompt",
            CONF_LLM_HASS_API: ["assist"],
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    subentry = mock_config_entry.subentries[subentry_id]
    assert subentry.data[CONF_PROMPT] == "updated prompt"
    assert subentry.data[CONF_LLM_HASS_API] == ["assist"]
    assert subentry.data[CONF_MODEL] == "Meta-Llama-3_3-70B-Instruct"
    assert mock_config_entry.subentries["AI_TASK"].data[CONF_MODEL] == (
        "Meta-Llama-3_3-70B-Instruct"
    )

    await hass.async_block_till_done()
    mock_openai_client.chat.completions.create.reset_mock()
    await conversation.async_converse(
        hass,
        "Hello",
        None,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )
    assert mock_openai_client.chat.completions.create.call_args.kwargs["model"] == (
        "Meta-Llama-3_3-70B-Instruct"
    )


async def test_reconfigure_ai_task_agent(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test changing the model for an AI task independently."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    conversation_subentry = mock_config_entry.subentries["AI_COMPLETION"]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        conversation_subentry,
        data={
            **conversation_subentry.data,
            CONF_MODEL: "Mistral-Nemo-Instruct-2407",
        },
    )
    await hass.async_block_till_done()
    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, "AI_TASK")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert set(result["data_schema"].schema) == {CONF_MODEL}
    model_key = next(k for k in result["data_schema"].schema if k == CONF_MODEL)
    assert model_key.description["suggested_value"] == "Mistral-Nemo-Instruct-2407"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL: "Meta-Llama-3_3-70B-Instruct"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries["AI_TASK"].data == {
        CONF_MODEL: "Meta-Llama-3_3-70B-Instruct"
    }
    assert mock_config_entry.subentries["AI_COMPLETION"].data[CONF_MODEL] == (
        "Mistral-Nemo-Instruct-2407"
    )

    await hass.async_block_till_done()
    mock_openai_client.chat.completions.create.reset_mock()
    await ai_task.async_generate_data(
        hass,
        task_name="Test task",
        entity_id="ai_task.mistral_nemo_instruct_2407",
        instructions="Generate test data",
    )
    assert mock_openai_client.chat.completions.create.call_args.kwargs["model"] == (
        "Meta-Llama-3_3-70B-Instruct"
    )


async def test_reconfigure_agent_entry_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test AI task reconfiguration aborts when the parent entry is not loaded."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, "AI_TASK")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.parametrize(
    ("exception", "reason"),
    [(OpenAIError("boom"), "cannot_connect"), (Exception("boom"), "unknown")],
)
async def test_reconfigure_model_list_errors(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    reason: str,
) -> None:
    """Test model-list errors during AI task reconfiguration."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    mock_openai_client.models.list.side_effect = exception

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, "AI_TASK")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize(
    ("stored_apis", "expected_apis"),
    [
        pytest.param(["assist"], ["assist"], id="valid-api"),
        pytest.param(["homeassistant"], ["homeassistant"], id="homeassistant-api"),
        pytest.param(["mcp-deleted-entry"], [], id="removed-api"),
        pytest.param(
            ["assist", "mcp-deleted-entry"], ["assist"], id="valid-and-removed-api"
        ),
    ],
)
async def test_reconfigure_conversation_agent_filters_removed_llm_api(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    stored_apis: list[str],
    expected_apis: list[str],
) -> None:
    """Test reconfiguration drops unavailable LLM APIs from the form default."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_LLM_HASS_API: stored_apis},
    )
    await hass.async_block_till_done()

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_LLM_HASS_API)
    assert [option["value"] for option in schema[key].config["options"]] == [
        "assist",
        "homeassistant",
    ]
    assert key.default() == expected_apis

    # An unchanged form submission must pass the selector's validation.
    user_input = result["data_schema"](
        {
            CONF_PROMPT: subentry.data[CONF_PROMPT],
            CONF_LLM_HASS_API: key.default(),
        }
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    updated_subentry = mock_config_entry.subentries[subentry.subentry_id]
    assert updated_subentry.data[CONF_LLM_HASS_API] == expected_apis
    assert updated_subentry.data[CONF_PROMPT] == subentry.data[CONF_PROMPT]
    assert updated_subentry.data[CONF_MODEL] == subentry.data[CONF_MODEL]


async def test_reconfigure_conversation_agent_clears_llm_api(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that clearing the LLM API removes the key from the subentry data."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    subentry_id = next(iter(mock_config_entry.subentries))

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_PROMPT: "updated prompt",
            CONF_LLM_HASS_API: [],
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    subentry = mock_config_entry.subentries[subentry_id]
    assert subentry.data[CONF_PROMPT] == "updated prompt"
    assert subentry.data[CONF_LLM_HASS_API] == []
    assert subentry.data[CONF_MODEL] == "Meta-Llama-3_3-70B-Instruct"

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)

    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_LLM_HASS_API)
    assert key.default() == []
