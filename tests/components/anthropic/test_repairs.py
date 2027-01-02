"""Tests for the Anthropic repairs flow."""

import asyncio
import datetime as dt
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, call, patch

from anthropic import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    InternalServerError,
    NotFoundError,
)
from anthropic.pagination import AsyncPage
from anthropic.types import ModelInfo, ModelLine
from httpx2 import Request, Response
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.anthropic.const import (
    CONF_CHAT_MODEL,
    CONF_CODE_EXECUTION,
    CONF_EFFORT,
    CONF_FAST_MODE,
    CONF_MAX_TOKENS,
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
    DOMAIN,
)
from homeassistant.components.anthropic.coordinator import (
    AnthropicCoordinator,
    model_alias,
)
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.config_entries import (
    ConfigEntries,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.setup import async_setup_component

from . import model_list

WEB_SEARCH_OPTIONS = {
    CONF_WEB_SEARCH: True,
    CONF_WEB_SEARCH_MAX_USES: 3,
    CONF_WEB_SEARCH_USER_LOCATION: True,
    CONF_WEB_SEARCH_CITY: "San Francisco",
    CONF_WEB_SEARCH_REGION: "California",
    CONF_WEB_SEARCH_COUNTRY: "US",
    CONF_WEB_SEARCH_TIMEZONE: "America/Los_Angeles",
}
SERVER_TOOL_OPTIONS = {CONF_CODE_EXECUTION: True, **WEB_SEARCH_OPTIONS}


def _deprecated_model(
    model_id: str, line: ModelLine, retires_at: dt.datetime
) -> ModelInfo:
    """Return synthetic metadata for an obsolete model."""
    return ModelInfo(
        id=model_id,
        type="model",
        display_name=model_id,
        created_at=dt.datetime(2024, 1, 1, tzinfo=dt.UTC),
        deprecated_at=dt.datetime(2025, 8, 13, tzinfo=dt.UTC),
        retires_at=retires_at,
        lifecycle="deprecated",
        line=line,
    )


DEPRECATED_MODEL_LIST = [
    _deprecated_model(
        "claude-3-5-haiku-20241022",
        "haiku",
        dt.datetime(2026, 2, 19, tzinfo=dt.UTC),
    ),
    _deprecated_model(
        "claude-3-7-sonnet-20250219",
        "sonnet",
        dt.datetime(2026, 2, 19, tzinfo=dt.UTC),
    ),
    _deprecated_model(
        "claude-3-opus-20240229",
        "opus",
        dt.datetime(2026, 1, 5, tzinfo=dt.UTC),
    ),
]


def _copy_model_info(model_id: str) -> ModelInfo:
    """Return an independent copy of the live model metadata."""
    return next(
        model for model in model_list if model_alias(model.id) == model_alias(model_id)
    ).model_copy(deep=True)


def _model_info_without_thinking(
    model_id: str = "claude-haiku-4-5",
) -> ModelInfo:
    """Return metadata for a model without thinking support."""
    model_info = _copy_model_info(model_id)
    assert model_info.capabilities
    model_info.capabilities.thinking.supported = False
    model_info.capabilities.thinking.types.enabled.supported = False
    return model_info


def _model_info_without_xhigh_effort() -> ModelInfo:
    """Return metadata without the optional xhigh effort capability."""
    model_info = _copy_model_info("claude-haiku-5-5")
    assert model_info.capabilities
    model_info.capabilities.effort.xhigh = None
    return model_info


def _model_info_with_only_between_tools() -> ModelInfo:
    """Return metadata for a model that only supports between-tools thinking."""
    model_info = _copy_model_info("claude-sonnet-5-5")
    if TYPE_CHECKING:
        assert model_info.capabilities is not None
    model_info.capabilities.thinking.types.adaptive.supported = False
    return model_info


def _model_info_with_only_high_effort() -> ModelInfo:
    """Return metadata that supports only high effort."""
    model_info = _copy_model_info("claude-opus-4-5")
    assert model_info.capabilities
    model_info.capabilities.effort.low.supported = False
    model_info.capabilities.effort.medium.supported = False
    return model_info


def _model_info_with_server_tools(
    code_execution_supported: bool, web_search_supported: bool
) -> ModelInfo:
    """Return model metadata with independent server-tool capabilities."""
    model_info = _copy_model_info("claude-haiku-5-5")
    assert model_info.capabilities
    assert model_info.capabilities.code_execution.supported
    server_tools = model_info.capabilities.server_tools
    server_tools.code_execution.supported = code_execution_supported
    server_tools.web_search.supported = web_search_supported
    server_tools.supported = code_execution_supported or web_search_supported
    return model_info


def _make_entry(
    hass: HomeAssistant,
    *,
    title: str,
    api_key: str,
    subentries_data: list[ConfigSubentryData],
) -> MockConfigEntry:
    """Create a config entry with subentries and runtime data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        data={"api_key": api_key},
        version=2,
        subentries_data=subentries_data,
    )
    entry.add_to_hass(hass)
    object.__setattr__(entry, "state", ConfigEntryState.LOADED)
    entry.runtime_data = SimpleNamespace(
        client=MagicMock(
            models=MagicMock(
                list=AsyncMock(return_value=AsyncPage(data=model_list, has_more=False))
            )
        ),
        data=[*model_list, *DEPRECATED_MODEL_LIST],
    )
    entry.runtime_data.get_model_info = partial(
        AnthropicCoordinator.get_model_info, entry.runtime_data
    )
    return entry


def _get_subentry(
    entry: MockConfigEntry,
    subentry_type: str,
) -> ConfigSubentry:
    """Return the first subentry of a type."""
    return next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.subentry_type == subentry_type
    )


async def _setup_repairs(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    """Set up repairs and create an obsolete-model issue for an entry."""
    issue_id = f"model_deprecated_{entry.entry_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="model_deprecated",
        translation_placeholders={"entry_name": entry.title},
    )
    hass.config.components.add(DOMAIN)
    assert await async_setup_component(hass, "repairs", {})
    return issue_id


async def test_repair_flow_iterates_subentries(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair flow iterates across deprecated subentries."""
    entry_one: MockConfigEntry = _make_entry(
        hass,
        title="Entry One",
        api_key="key-one",
        subentries_data=[
            {
                "data": {CONF_CHAT_MODEL: "claude-3-5-haiku-20241022"},
                "subentry_type": "conversation",
                "title": "Conversation One",
                "unique_id": None,
            },
            {
                "data": {CONF_CHAT_MODEL: "claude-3-7-sonnet-20250219"},
                "subentry_type": "ai_task_data",
                "title": "AI task One",
                "unique_id": None,
            },
        ],
    )
    entry_two: MockConfigEntry = _make_entry(
        hass,
        title="Entry Two",
        api_key="key-two",
        subentries_data=[
            {
                "data": {CONF_CHAT_MODEL: "claude-3-opus-20240229"},
                "subentry_type": "conversation",
                "title": "Conversation Two",
                "unique_id": None,
            },
        ],
    )

    issue_one = await _setup_repairs(hass, entry_one)
    issue_two = await _setup_repairs(hass, entry_two)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_one)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"
    placeholders = result["description_placeholders"]
    assert placeholders["entry_name"] == entry_one.title
    assert placeholders["subentry_name"] == "Conversation One"
    assert placeholders["subentry_type"] == "Conversation agent"
    assert placeholders["retirement_date"] == "2026-02-19"

    flow_id = result["flow_id"]

    result = await process_repair_fix_flow(
        client,
        flow_id,
        json={CONF_CHAT_MODEL: "claude-haiku-4-5"},
    )
    assert result["type"] == FlowResultType.FORM
    assert (
        _get_subentry(entry_one, "conversation").data[CONF_CHAT_MODEL]
        == "claude-haiku-4-5"
    )

    placeholders = result["description_placeholders"]
    assert placeholders["entry_name"] == entry_one.title
    assert placeholders["subentry_name"] == "AI task One"
    assert placeholders["subentry_type"] == "AI task"
    assert placeholders["retirement_date"] == "2026-02-19"

    result = await process_repair_fix_flow(
        client,
        flow_id,
        json={CONF_CHAT_MODEL: "claude-sonnet-4-6"},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert _get_subentry(entry_one, "ai_task_data").data == {
        CONF_CHAT_MODEL: "claude-sonnet-4-6",
        CONF_THINKING_TYPE: "adaptive",
        CONF_THINKING_BUDGET: 1024,
        CONF_EFFORT: "low",
    }
    assert (
        _get_subentry(entry_one, "conversation").data[CONF_CHAT_MODEL]
        == "claude-haiku-4-5"
    )
    # The flow is scoped to its own entry
    assert (
        _get_subentry(entry_two, "conversation").data[CONF_CHAT_MODEL]
        == "claude-3-opus-20240229"
    )
    assert issue_registry.async_get_issue(DOMAIN, issue_one) is None
    assert issue_registry.async_get_issue(DOMAIN, issue_two) is not None

    result = await start_repair_fix_flow(client, DOMAIN, issue_two)
    assert result["type"] == FlowResultType.FORM
    flow_id = result["flow_id"]
    placeholders = result["description_placeholders"]
    assert placeholders["entry_name"] == entry_two.title
    assert placeholders["subentry_name"] == "Conversation Two"
    assert placeholders["subentry_type"] == "Conversation agent"
    assert placeholders["retirement_date"] == "2026-01-05"

    result = await process_repair_fix_flow(
        client,
        flow_id,
        json={CONF_CHAT_MODEL: "claude-opus-4-6"},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert (
        _get_subentry(entry_two, "conversation").data[CONF_CHAT_MODEL]
        == "claude-opus-4-6"
    )

    assert issue_registry.async_get_issue(DOMAIN, issue_two) is None


@pytest.mark.parametrize(
    ("setup_class", "setup_method", "expected_reloads"),
    [
        pytest.param(
            AnthropicCoordinator,
            "async_config_entry_first_refresh",
            1,
            id="before_runtime_data_is_set",
        ),
        pytest.param(
            ConfigEntries,
            "async_forward_entry_setups",
            2,
            id="after_entities_are_added",
        ),
    ],
)
@pytest.mark.usefixtures("mock_model_list")
async def test_repair_flow_during_reload(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    device_registry: dr.DeviceRegistry,
    setup_class: type[AnthropicCoordinator | ConfigEntries],
    setup_method: str,
    expected_reloads: int,
) -> None:
    """Continue repairing subentries while the first replacement reloads the entry."""
    for subentry in mock_config_entry.subentries.values():
        hass.config_entries.async_update_subentry(
            mock_config_entry, subentry, data={CONF_CHAT_MODEL: "claude-opus-4-5"}
        )
    issue_id = f"model_deprecated_{mock_config_entry.entry_id}"
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert result["type"] == FlowResultType.FORM
    flow_id = result["flow_id"]

    stage_reached = asyncio.Event()
    finish_reload = asyncio.Event()
    setup_step = getattr(setup_class, setup_method)

    async def pause_setup(*args: object, **kwargs: object) -> None:
        await setup_step(*args, **kwargs)
        stage_reached.set()
        await finish_reload.wait()

    with (
        patch.object(setup_class, setup_method, pause_setup),
        patch.object(
            hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
        ) as reload_entry,
    ):
        try:
            result = await process_repair_fix_flow(
                client, flow_id, json={CONF_CHAT_MODEL: "claude-sonnet-4-6"}
            )
            assert result["type"] == FlowResultType.FORM
            async with asyncio.timeout(10):
                await stage_reached.wait()
            assert mock_config_entry.state is ConfigEntryState.SETUP_IN_PROGRESS

            with patch(
                "anthropic.resources.models.AsyncModels.retrieve",
                return_value=_copy_model_info("claude-haiku-5-5").model_copy(
                    update={"id": "custom-model"}
                ),
            ) as retrieve:
                result = await process_repair_fix_flow(
                    client, flow_id, json={CONF_CHAT_MODEL: "custom-model"}
                )
            retrieve.assert_awaited_once_with("custom-model", timeout=10.0)
        finally:
            finish_reload.set()
            await hass.async_block_till_done()

    assert (
        reload_entry.await_args_list
        == [call(mock_config_entry.entry_id)] * expected_reloads
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    conversation, ai_task = mock_config_entry.subentries.values()
    assert conversation.data[CONF_CHAT_MODEL] == "claude-sonnet-4-6"
    assert ai_task.data[CONF_CHAT_MODEL] == "custom-model"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, ai_task.subentry_id), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.model_id == "custom-model"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    "state",
    [
        pytest.param(ConfigEntryState.SETUP_IN_PROGRESS, id="setup_in_progress"),
        pytest.param(ConfigEntryState.SETUP_RETRY, id="setup_retry"),
    ],
)
async def test_repair_flow_entry_not_loaded(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    state: ConfigEntryState,
) -> None:
    """Keep the repair issue available until its entry is loaded."""
    entry = _make_entry(
        hass,
        title="Entry One",
        api_key="key-one",
        subentries_data=[
            {
                "data": {CONF_CHAT_MODEL: "claude-3-opus-20240229"},
                "subentry_type": "conversation",
                "title": "Conversation One",
                "unique_id": None,
            }
        ],
    )
    object.__setattr__(entry, "state", state)

    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    assert (
        _get_subentry(entry, "conversation").data[CONF_CHAT_MODEL]
        == "claude-3-opus-20240229"
    )

    object.__setattr__(entry, "state", ConfigEntryState.LOADED)
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert result["type"] == FlowResultType.FORM


async def test_repair_flow_missing_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Clear a stale issue that references a missing config entry."""
    issue_id = await _setup_repairs(hass, mock_config_entry)
    client = await hass_client()

    with patch.object(hass.config_entries, "async_get_entry", return_value=None):
        result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("mock_model_list")
async def test_repair_flow_entry_removed_during_repair(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reject the submitted replacement if its entry was removed after opening the form."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        _get_subentry(mock_config_entry, "conversation"),
        data={CONF_CHAT_MODEL: "claude-opus-4-5"},
    )
    assert await async_setup_component(hass, "repairs", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(
        DOMAIN, context={"issue_id": f"model_deprecated_{mock_config_entry.entry_id}"}
    )
    assert result["type"] == FlowResultType.FORM

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    with pytest.raises(HomeAssistantError) as exc_info:
        await manager.async_configure(
            result["flow_id"], {CONF_CHAT_MODEL: "claude-sonnet-4-6"}
        )
    assert exc_info.value.translation_key == "subentry_not_found"


async def test_repair_flow_no_deprecated_models(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair flow completes when everything was fixed."""
    entry = _make_entry(
        hass,
        title="Entry One",
        api_key="key-one",
        subentries_data=[
            {
                "data": {CONF_CHAT_MODEL: "claude-sonnet-4-6"},
                "subentry_type": "conversation",
                "title": "Conversation One",
                "unique_id": None,
            }
        ],
    )

    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    ("model", "model_info", "model_options", "expected_options"),
    [
        pytest.param(
            "claude-opus-5-5",
            _copy_model_info("claude-opus-5-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="opus_5_5",
        ),
        pytest.param(
            "claude-fable-5",
            _copy_model_info("claude-fable-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="fable_5",
        ),
        pytest.param(
            "claude-fable-5-1",
            _copy_model_info("claude-fable-5-1"),
            {CONF_THINKING_TYPE: "disabled"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="fable_5_1",
        ),
        pytest.param(
            "claude-opus-5-5-20260921",
            _copy_model_info("claude-opus-5-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="versioned_opus_5_5",
        ),
        pytest.param(
            "claude-sonnet-5-5",
            _copy_model_info("claude-sonnet-5-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="sonnet_5_5",
        ),
        pytest.param(
            "claude-sonnet-5-5-20260928",
            _copy_model_info("claude-sonnet-5-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="versioned_sonnet_5_5",
        ),
        pytest.param(
            "claude-haiku-5-5",
            _copy_model_info("claude-haiku-5-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "low"},
            id="haiku_5_5",
        ),
        pytest.param(
            "claude-haiku-5-5-20261007",
            _copy_model_info("claude-haiku-5-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "low"},
            id="versioned_haiku_5_5",
        ),
        pytest.param(
            "claude-opus-5-5",
            _copy_model_info("claude-opus-5-5"),
            {CONF_EFFORT: "high"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "high"},
            id="adaptive_effort",
        ),
        pytest.param(
            "claude-haiku-5-5",
            _copy_model_info("claude-haiku-5-5"),
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "low"},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "low"},
            id="effort_with_disabled_thinking",
        ),
        pytest.param(
            "claude-opus-5-5",
            _model_info_without_thinking("claude-opus-5-5"),
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            {CONF_EFFORT: "low"},
            id="effort_without_thinking_support",
        ),
        pytest.param(
            "claude-opus-4-6",
            _copy_model_info("claude-opus-4-6"),
            {CONF_THINKING_TYPE: "disabled"},
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "low",
            },
            id="optional_thinking",
        ),
        pytest.param(
            "claude-opus-4-6-20260204",
            _copy_model_info("claude-opus-4-6"),
            {CONF_THINKING_TYPE: "disabled"},
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "low",
            },
            id="versioned_optional_thinking",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "low",
            },
            id="nonadaptive_disabled_thinking",
        ),
        pytest.param(
            "claude-opus-4-5-20251101",
            _copy_model_info("claude-opus-4-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "low",
            },
            id="versioned_nonadaptive_disabled_thinking",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {CONF_EFFORT: "high"},
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "high",
            },
            id="valid_nonadaptive_effort",
        ),
        pytest.param(
            "claude-haiku-4-5",
            _copy_model_info("claude-haiku-4-5"),
            {CONF_THINKING_TYPE: "disabled"},
            {CONF_THINKING_TYPE: "disabled", CONF_THINKING_BUDGET: 1024},
            id="disabled_thinking_without_effort",
        ),
        pytest.param(
            "claude-haiku-5-5",
            _copy_model_info("claude-haiku-5-5"),
            {CONF_THINKING_BUDGET: 4096, CONF_EFFORT: "high"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "high"},
            id="adaptive_removes_manual_budget",
        ),
        pytest.param(
            "claude-opus-4-6",
            _copy_model_info("claude-opus-4-6"),
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 4096,
                CONF_EFFORT: "low",
            },
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 4096,
                CONF_EFFORT: "low",
            },
            id="manual_thinking_on_adaptive_model",
        ),
        pytest.param(
            "claude-opus-4-6",
            _copy_model_info("claude-opus-4-6"),
            {CONF_THINKING_TYPE: "adaptive", CONF_THINKING_BUDGET: 4096},
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_THINKING_BUDGET: 4096,
                CONF_EFFORT: "low",
            },
            id="adaptive_preserves_supported_manual_budget",
        ),
        pytest.param(
            "claude-opus-5-5",
            _copy_model_info("claude-opus-5-5"),
            {CONF_THINKING_TYPE: "enabled", CONF_THINKING_BUDGET: 4096},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="unsupported_manual_thinking",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {CONF_THINKING_TYPE: "adaptive", CONF_THINKING_BUDGET: 4096},
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 4096,
                CONF_EFFORT: "low",
            },
            id="unsupported_adaptive_thinking",
        ),
        pytest.param(
            "claude-sonnet-5-5",
            _copy_model_info("claude-sonnet-5-5"),
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "low"},
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "low"},
            id="between_tools_preserved",
        ),
        pytest.param(
            "claude-sonnet-5-5",
            _copy_model_info("claude-sonnet-5-5"),
            {
                CONF_THINKING_TYPE: "between_tools",
                CONF_THINKING_BUDGET: 4096,
                CONF_EFFORT: "high",
            },
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "high"},
            id="between_tools_removes_manual_budget",
        ),
        pytest.param(
            "claude-sonnet-5-5",
            _copy_model_info("claude-sonnet-5-5"),
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "xhigh"},
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "high"},
            id="between_tools_xhigh_effort",
        ),
        pytest.param(
            "claude-sonnet-5-5",
            _copy_model_info("claude-sonnet-5-5"),
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "max"},
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "high"},
            id="between_tools_max_effort",
        ),
        pytest.param(
            "custom-model",
            _copy_model_info("claude-sonnet-5-5").model_copy(
                update={"id": "custom-model"}
            ),
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "max"},
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "high"},
            id="custom_between_tools_max_effort",
        ),
        pytest.param(
            "claude-haiku-5-5",
            _copy_model_info("claude-haiku-5-5"),
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "low"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="unsupported_between_tools",
        ),
        pytest.param(
            "claude-sonnet-5-5",
            _model_info_with_only_between_tools(),
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "max"},
            {CONF_THINKING_TYPE: "between_tools", CONF_EFFORT: "high"},
            id="between_tools_only",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {CONF_THINKING_BUDGET: 4096, CONF_EFFORT: "high"},
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 4096,
                CONF_EFFORT: "high",
            },
            id="manual_thinking_budget_and_effort",
        ),
        pytest.param(
            "claude-haiku-4-5",
            _copy_model_info("claude-haiku-4-5"),
            {CONF_THINKING_BUDGET: 4096, CONF_EFFORT: "high"},
            {CONF_THINKING_TYPE: "enabled", CONF_THINKING_BUDGET: 4096},
            id="manual_thinking_without_effort",
        ),
        pytest.param(
            "claude-haiku-4-5",
            _model_info_without_thinking(),
            {CONF_THINKING_BUDGET: 4096, CONF_EFFORT: "high"},
            {CONF_THINKING_TYPE: "disabled"},
            id="unsupported_thinking",
        ),
        pytest.param(
            "claude-haiku-5-5",
            _copy_model_info("claude-haiku-5-5").model_copy(
                update={"capabilities": None}, deep=True
            ),
            {CONF_THINKING_BUDGET: 4096, CONF_EFFORT: "high"},
            {},
            id="unknown_capabilities",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {CONF_EFFORT: "max"},
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "high",
            },
            id="unsupported_max_effort",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {CONF_EFFORT: "xhigh"},
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "high",
            },
            id="unsupported_xhigh_effort",
        ),
        pytest.param(
            "claude-opus-5-5",
            _copy_model_info("claude-opus-5-5"),
            {CONF_TOOL_SEARCH: True},
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_EFFORT: "low",
                CONF_TOOL_SEARCH: True,
            },
            id="supported_tool_search",
        ),
        pytest.param(
            "claude-haiku-5-5",
            _copy_model_info("claude-haiku-5-5"),
            {CONF_TOOL_SEARCH: True},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="unsupported_tool_search",
        ),
        pytest.param(
            "claude-opus-5-5",
            _copy_model_info("claude-opus-5-5"),
            {CONF_FAST_MODE: True},
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_EFFORT: "low",
                CONF_FAST_MODE: True,
            },
            id="supported_fast_mode",
        ),
        pytest.param(
            "claude-opus-5-5-20260921",
            _copy_model_info("claude-opus-5-5").model_copy(
                update={"id": "claude-opus-5-5-20260921"}
            ),
            {CONF_FAST_MODE: True},
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_EFFORT: "low",
                CONF_FAST_MODE: True,
            },
            id="versioned_supported_fast_mode",
        ),
        pytest.param(
            "claude-sonnet-5-5",
            _copy_model_info("claude-sonnet-5-5"),
            {CONF_FAST_MODE: True},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="unsupported_fast_mode",
        ),
        pytest.param(
            "claude-opus-5-5",
            _copy_model_info("claude-opus-5-5"),
            {},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "low"},
            id="unrelated_options",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {CONF_THINKING_BUDGET: 0},
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "low",
            },
            id="legacy_disabled_manual_thinking",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {CONF_THINKING_TYPE: "enabled", CONF_THINKING_BUDGET: 0},
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "low",
            },
            id="explicit_manual_thinking_budget_minimum",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {CONF_THINKING_TYPE: "enabled", CONF_THINKING_BUDGET: 8192},
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 8191,
                CONF_EFFORT: "low",
            },
            id="manual_thinking_budget_maximum",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_MAX_TOKENS: 1024,
            },
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_MAX_TOKENS: 1025,
                CONF_EFFORT: "low",
            },
            id="manual_thinking_requires_output_tokens",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 4096,
                CONF_MAX_TOKENS: 1024,
            },
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 4096,
                CONF_MAX_TOKENS: 1024,
                CONF_EFFORT: "low",
            },
            id="disabled_thinking_preserves_unused_budget",
        ),
        pytest.param(
            "claude-haiku-5-5",
            _model_info_without_xhigh_effort(),
            {CONF_EFFORT: "xhigh"},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "high"},
            id="missing_xhigh_capability",
        ),
        pytest.param(
            "claude-opus-4-5",
            _model_info_with_only_high_effort(),
            {CONF_EFFORT: "low"},
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 1024,
                CONF_EFFORT: "high",
            },
            id="no_lower_supported_effort",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 100000,
                CONF_MAX_TOKENS: 128000,
                CONF_EFFORT: "max",
            },
            {
                CONF_THINKING_TYPE: "enabled",
                CONF_THINKING_BUDGET: 63999,
                CONF_MAX_TOKENS: 64000,
                CONF_EFFORT: "high",
            },
            id="lower_output_limit_with_manual_thinking",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 100000,
                CONF_MAX_TOKENS: 128000,
            },
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 63999,
                CONF_MAX_TOKENS: 64000,
                CONF_EFFORT: "low",
            },
            id="lower_output_limit_with_disabled_thinking",
        ),
        pytest.param(
            "claude-opus-4-5",
            _copy_model_info("claude-opus-4-5"),
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 100000,
            },
            {
                CONF_THINKING_TYPE: "disabled",
                CONF_THINKING_BUDGET: 63999,
                CONF_EFFORT: "low",
            },
            id="lower_budget_limit_preserves_output_tokens",
        ),
        pytest.param(
            "claude-opus-4-6",
            _copy_model_info("claude-opus-4-6").model_copy(
                update={"max_tokens": 64000}
            ),
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_THINKING_BUDGET: 100000,
                CONF_MAX_TOKENS: 128000,
            },
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_THINKING_BUDGET: 63999,
                CONF_MAX_TOKENS: 64000,
                CONF_EFFORT: "low",
            },
            id="lower_output_limit_with_adaptive_thinking",
        ),
        pytest.param(
            "claude-haiku-5-5",
            _copy_model_info("claude-haiku-5-5"),
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "max"},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "high"},
            id="haiku_disabled_max_effort",
        ),
        pytest.param(
            "claude-haiku-5-5-20261007",
            _copy_model_info("claude-haiku-5-5").model_copy(
                update={"id": "claude-haiku-5-5-20261007"}
            ),
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "xhigh"},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "high"},
            id="versioned_haiku_disabled_xhigh_effort",
        ),
        pytest.param(
            "claude-opus-5",
            _copy_model_info("claude-opus-5"),
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "xhigh"},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "high"},
            id="opus_disabled_xhigh_effort",
        ),
        pytest.param(
            "claude-opus-5-20260720",
            _copy_model_info("claude-opus-5").model_copy(
                update={"id": "claude-opus-5-20260720"}
            ),
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "max"},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "high"},
            id="versioned_opus_disabled_max_effort",
        ),
        pytest.param(
            "claude-opus-4-7",
            _copy_model_info("claude-opus-4-7"),
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "max"},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "max"},
            id="opus_4_7_disabled_max_effort",
        ),
        pytest.param(
            "claude-opus-4-8",
            _copy_model_info("claude-opus-4-8"),
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "xhigh"},
            {CONF_THINKING_TYPE: "disabled", CONF_EFFORT: "xhigh"},
            id="opus_4_8_disabled_xhigh_effort",
        ),
    ],
)
async def test_repair_flow_model_options(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    model: str,
    model_info: ModelInfo,
    model_options: dict[str, int | str | bool],
    expected_options: dict[str, int | str | bool],
) -> None:
    """Reconcile stored model options against the selected model's capabilities."""
    preserved_options = {
        CONF_MAX_TOKENS: 8192,
        CONF_CODE_EXECUTION: True,
        CONF_WEB_SEARCH: True,
        CONF_WEB_SEARCH_MAX_USES: 3,
        CONF_WEB_SEARCH_USER_LOCATION: True,
        CONF_WEB_SEARCH_CITY: "San Francisco",
        CONF_WEB_SEARCH_REGION: "California",
        CONF_WEB_SEARCH_COUNTRY: "US",
        CONF_WEB_SEARCH_TIMEZONE: "America/Los_Angeles",
        CONF_WEB_FETCH: True,
        CONF_WEB_FETCH_MAX_USES: 7,
    }
    entry = _make_entry(
        hass,
        title="Claude",
        api_key="key",
        subentries_data=[
            {
                "data": {
                    CONF_CHAT_MODEL: "claude-3-7-sonnet-20250219",
                    **preserved_options,
                    **model_options,
                },
                "subentry_type": "conversation",
                "title": "Conversation",
                "unique_id": None,
            }
        ],
    )
    model_info = model_info.model_copy(
        update={"lifecycle": "active", "deprecated_at": None, "retires_at": None}
    )
    entry.runtime_data.client.models.list.return_value = AsyncPage(
        data=[model_info], has_more=False
    )
    retrieve = entry.runtime_data.client.models.retrieve = AsyncMock(
        return_value=model_info
    )
    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    result = await process_repair_fix_flow(
        client,
        result["flow_id"],
        json={CONF_CHAT_MODEL: model},
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert _get_subentry(entry, "conversation").data == {
        CONF_CHAT_MODEL: model,
        **preserved_options,
        **expected_options,
    }
    retrieve.assert_not_awaited()


@pytest.mark.parametrize(
    ("model", "expected_max_tokens"),
    [
        pytest.param("claude-haiku-4-5-20251001", 6000, id="exact_dated_model"),
        pytest.param("claude-haiku-4-5", 2048, id="alias"),
    ],
)
async def test_repair_flow_model_lookup(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    model: str,
    expected_max_tokens: int,
) -> None:
    """Prefer exact snapshot metadata while preserving alias fallback."""
    entry = _make_entry(
        hass,
        title="Claude",
        api_key="key",
        subentries_data=[
            {
                "data": {
                    CONF_CHAT_MODEL: "claude-3-7-sonnet-20250219",
                    CONF_MAX_TOKENS: 6000,
                },
                "subentry_type": "conversation",
                "title": "Conversation",
                "unique_id": None,
            }
        ],
    )
    entry.runtime_data.client.models.list.return_value = AsyncPage(
        data=[
            _copy_model_info("claude-haiku-4-5").model_copy(
                update={"id": "claude-haiku-4-5-20251101", "max_tokens": 2048}
            ),
            _copy_model_info("claude-haiku-4-5").model_copy(
                update={"max_tokens": 8192}
            ),
        ],
        has_more=False,
    )
    retrieve = entry.runtime_data.client.models.retrieve = AsyncMock()
    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    result = await process_repair_fix_flow(
        client,
        result["flow_id"],
        json={CONF_CHAT_MODEL: model},
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    subentry = _get_subentry(entry, "conversation")
    assert subentry.data[CONF_CHAT_MODEL] == model
    assert subentry.data[CONF_MAX_TOKENS] == expected_max_tokens
    retrieve.assert_not_awaited()


@pytest.mark.parametrize(
    "cached_model_count",
    [
        pytest.param(1, id="listed_model"),
        pytest.param(0, id="custom_model"),
    ],
)
@pytest.mark.parametrize(
    ("model_info", "server_tool_options", "expected_options"),
    [
        pytest.param(
            _model_info_with_server_tools(False, True),
            SERVER_TOOL_OPTIONS,
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_EFFORT: "high",
                **WEB_SEARCH_OPTIONS,
            },
            id="unsupported_code_execution",
        ),
        pytest.param(
            _model_info_with_server_tools(True, False),
            SERVER_TOOL_OPTIONS,
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_EFFORT: "high",
                CONF_CODE_EXECUTION: True,
            },
            id="unsupported_web_search",
        ),
        pytest.param(
            _model_info_with_server_tools(False, False),
            SERVER_TOOL_OPTIONS,
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "high"},
            id="unsupported_server_tools",
        ),
        pytest.param(
            _model_info_with_server_tools(True, True),
            SERVER_TOOL_OPTIONS,
            {
                CONF_THINKING_TYPE: "adaptive",
                CONF_EFFORT: "high",
                **SERVER_TOOL_OPTIONS,
            },
            id="supported_server_tools",
        ),
        pytest.param(
            _model_info_with_server_tools(False, False).model_copy(
                update={"capabilities": None}, deep=True
            ),
            SERVER_TOOL_OPTIONS,
            SERVER_TOOL_OPTIONS,
            id="unknown_capabilities",
        ),
        pytest.param(
            _model_info_with_server_tools(False, False),
            {CONF_CODE_EXECUTION: False, CONF_WEB_SEARCH: False},
            {CONF_THINKING_TYPE: "adaptive", CONF_EFFORT: "high"},
            id="disabled_unsupported_server_tools",
        ),
    ],
)
async def test_repair_flow_server_tool_options(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    cached_model_count: int,
    model_info: ModelInfo,
    server_tool_options: dict[str, bool | int | str],
    expected_options: dict[str, bool | int | str],
) -> None:
    """Clear unsupported server-tool options while preserving unrelated settings."""
    preserved_options = {
        CONF_MAX_TOKENS: 8192,
        CONF_WEB_FETCH: True,
        CONF_WEB_FETCH_MAX_USES: 7,
    }
    entry = _make_entry(
        hass,
        title="Claude",
        api_key="key",
        subentries_data=[
            {
                "data": {
                    CONF_CHAT_MODEL: "claude-3-7-sonnet-20250219",
                    CONF_EFFORT: "high",
                    CONF_TOOL_SEARCH: True,
                    **preserved_options,
                    **server_tool_options,
                },
                "subentry_type": "conversation",
                "title": "Conversation",
                "unique_id": None,
            }
        ],
    )
    entry.runtime_data.client.models.list.return_value = AsyncPage(
        data=[model_info][:cached_model_count], has_more=False
    )
    retrieve = entry.runtime_data.client.models.retrieve = AsyncMock(
        return_value=model_info
    )
    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    result = await process_repair_fix_flow(
        client,
        result["flow_id"],
        json={CONF_CHAT_MODEL: "claude-haiku-5-5-20261007"},
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert _get_subentry(entry, "conversation").data == {
        CONF_CHAT_MODEL: "claude-haiku-5-5-20261007",
        **preserved_options,
        **expected_options,
    }
    assert (
        retrieve.await_args_list
        == [call("claude-haiku-5-5-20261007", timeout=10.0)][: 1 - cached_model_count]
    )


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            APITimeoutError(request=Request("GET", "https://api.anthropic.com")),
            id="timeout",
        ),
        pytest.param(
            APIConnectionError(request=Request("GET", "https://api.anthropic.com")),
            id="connection_error",
        ),
        pytest.param(
            NotFoundError(
                "Model not found",
                response=Response(
                    404, request=Request("GET", "https://api.anthropic.com")
                ),
                body=None,
            ),
            id="not_found",
        ),
        pytest.param(
            InternalServerError(
                "Server unavailable",
                response=Response(
                    500, request=Request("GET", "https://api.anthropic.com")
                ),
                body=None,
            ),
            id="server_error",
        ),
    ],
)
async def test_repair_flow_model_lookup_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    error: APIError,
) -> None:
    """Keep the current repair available for retry when model lookup fails."""
    conversation_data = {
        CONF_CHAT_MODEL: "claude-3-7-sonnet-20250219",
        CONF_THINKING_TYPE: "disabled",
        CONF_MAX_TOKENS: 4096,
    }
    task_data = {CONF_CHAT_MODEL: "claude-3-5-haiku-20241022"}
    entry = _make_entry(
        hass,
        title="Claude",
        api_key="key",
        subentries_data=[
            {
                "data": conversation_data,
                "subentry_type": "conversation",
                "title": "Conversation",
                "unique_id": None,
            },
            {
                "data": task_data,
                "subentry_type": "ai_task_data",
                "title": "AI task",
                "unique_id": None,
            },
        ],
    )
    entry.runtime_data.client.models.list.side_effect = APIConnectionError(
        request=Request("GET", "https://api.anthropic.com")
    )
    retrieve = entry.runtime_data.client.models.retrieve = AsyncMock(
        side_effect=[
            error,
            next(model for model in model_list if model.id == "claude-opus-5-5"),
            _copy_model_info("claude-haiku-4-5"),
        ]
    )
    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    flow_id = result["flow_id"]
    placeholders = result["description_placeholders"]
    model_field = next(
        field for field in result["data_schema"] if field["name"] == CONF_CHAT_MODEL
    )
    assert model_field["selector"]["select"]["options"] == []
    assert model_field["selector"]["select"]["custom_value"] is True
    result = await process_repair_fix_flow(
        client,
        flow_id,
        json={CONF_CHAT_MODEL: "claude-opus-5-5"},
    )

    assert result["type"] == FlowResultType.FORM
    assert result["flow_id"] == flow_id
    assert result["step_id"] == "init"
    assert result["errors"] == {CONF_CHAT_MODEL: "api_error"}
    assert result["description_placeholders"] == {
        **placeholders,
        "message": error.message,
    }
    model_field = next(
        field for field in result["data_schema"] if field["name"] == CONF_CHAT_MODEL
    )
    assert model_field["description"]["suggested_value"] == "claude-opus-5-5"
    assert _get_subentry(entry, "conversation").data == conversation_data
    assert _get_subentry(entry, "ai_task_data").data == task_data
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    retrieve.assert_awaited_once_with("claude-opus-5-5", timeout=10.0)

    result = await process_repair_fix_flow(
        client,
        flow_id,
        json={CONF_CHAT_MODEL: "claude-opus-5-5"},
    )

    assert result["type"] == FlowResultType.FORM
    assert result["flow_id"] == flow_id
    assert not result["errors"]
    assert result["description_placeholders"] == {
        "entry_name": entry.title,
        "model": "claude-3-5-haiku-20241022",
        "subentry_name": "AI task",
        "subentry_type": "AI task",
        "retirement_date": "2026-02-19",
        "deprecation_date": "2025-08-13",
    }
    assert _get_subentry(entry, "conversation").data == {
        CONF_CHAT_MODEL: "claude-opus-5-5",
        CONF_MAX_TOKENS: 4096,
        CONF_THINKING_TYPE: "adaptive",
        CONF_EFFORT: "low",
    }
    assert _get_subentry(entry, "ai_task_data").data == task_data
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    assert retrieve.await_count == 2
    entry.runtime_data.client.models.list.assert_awaited_once_with(timeout=10.0)

    result = await process_repair_fix_flow(
        client,
        flow_id,
        json={CONF_CHAT_MODEL: "claude-haiku-4-5"},
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert _get_subentry(entry, "ai_task_data").data == {
        CONF_CHAT_MODEL: "claude-haiku-4-5",
        CONF_THINKING_TYPE: "enabled",
        CONF_THINKING_BUDGET: 1024,
    }
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert retrieve.await_count == 3
    retrieve.assert_awaited_with("claude-haiku-4-5", timeout=10.0)


@pytest.mark.parametrize(
    ("model_info", "expected_step", "deprecation_date", "retirement_date"),
    [
        pytest.param(
            DEPRECATED_MODEL_LIST[0].model_copy(update={"id": "custom-obsolete"}),
            "init",
            "2025-08-13",
            "2026-02-19",
            id="deprecated_with_past_retirement_date",
        ),
        pytest.param(
            DEPRECATED_MODEL_LIST[0].model_copy(
                update={"id": "custom-obsolete", "lifecycle": "retired"}
            ),
            "retired",
            "2025-08-13",
            "2026-02-19",
            id="retired",
        ),
        pytest.param(
            DEPRECATED_MODEL_LIST[0].model_copy(
                update={
                    "id": "custom-obsolete",
                    "deprecated_at": None,
                    "retires_at": None,
                }
            ),
            "init",
            "—",
            "—",
            id="missing_dates",
        ),
    ],
)
async def test_repair_flow_lifecycle_metadata(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    model_info: ModelInfo,
    expected_step: str,
    deprecation_date: str,
    retirement_date: str,
) -> None:
    """Use API lifecycle and dates for custom models."""
    entry = _make_entry(
        hass,
        title="Claude",
        api_key="key",
        subentries_data=[
            {
                "data": {CONF_CHAT_MODEL: "custom-obsolete"},
                "subentry_type": "conversation",
                "title": "Conversation",
                "unique_id": None,
            }
        ],
    )
    entry.runtime_data.data = [model_info]
    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == expected_step
    assert result["description_placeholders"] == {
        "entry_name": entry.title,
        "model": "custom-obsolete",
        "subentry_name": "Conversation",
        "subentry_type": "Conversation agent",
        "deprecation_date": deprecation_date,
        "retirement_date": retirement_date,
    }

    result = await process_repair_fix_flow(
        client,
        result["flow_id"],
        json={CONF_CHAT_MODEL: "claude-haiku-5-5"},
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert _get_subentry(entry, "conversation").data == {
        CONF_CHAT_MODEL: "claude-haiku-5-5",
        CONF_THINKING_TYPE: "adaptive",
        CONF_EFFORT: "low",
    }


@pytest.mark.parametrize(
    "metadata",
    [
        pytest.param(
            [DEPRECATED_MODEL_LIST[0].model_copy(update={"lifecycle": "active"})],
            id="active_model",
        ),
        pytest.param([], id="unknown_model_retired_fallback"),
    ],
)
async def test_repair_flow_skips_active_and_unknown_models(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    metadata: list[ModelInfo],
) -> None:
    """Only authoritative API deprecation or retirement metadata starts a repair."""
    entry = _make_entry(
        hass,
        title="Claude",
        api_key="key",
        subentries_data=[
            {
                "data": {CONF_CHAT_MODEL: "claude-3-5-haiku-20241022"},
                "subentry_type": "conversation",
                "title": "Conversation",
                "unique_id": None,
            }
        ],
    )
    entry.runtime_data.data = metadata
    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry.runtime_data.client.models.list.assert_not_awaited()
    assert _get_subentry(entry, "conversation").data == {
        CONF_CHAT_MODEL: "claude-3-5-haiku-20241022"
    }


@pytest.mark.parametrize(
    ("line", "expected_model"),
    [
        pytest.param("haiku", "claude-opus-1-20260101", id="metadata_line"),
        pytest.param(None, None, id="no_line"),
        pytest.param("mythos", None, id="no_active_model_in_line"),
    ],
)
async def test_repair_flow_model_selection(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    line: ModelLine | None,
    expected_model: str | None,
) -> None:
    """Use matching model lines in API order and offer only active models."""
    entry = _make_entry(
        hass,
        title="Claude",
        api_key="key",
        subentries_data=[
            {
                "data": {CONF_CHAT_MODEL: "claude-3-7-sonnet-20250219"},
                "subentry_type": "conversation",
                "title": "Conversation",
                "unique_id": None,
            }
        ],
    )
    entry.runtime_data.data = [
        DEPRECATED_MODEL_LIST[1].model_copy(update={"line": line})
    ]
    entry.runtime_data.client.models.list.return_value = AsyncPage(
        data=[
            DEPRECATED_MODEL_LIST[0],
            DEPRECATED_MODEL_LIST[0].model_copy(
                update={"id": "retired-haiku", "lifecycle": "retired"}
            ),
            _copy_model_info("claude-sonnet-5-5").model_copy(
                update={"id": "claude-haiku-99"}
            ),
            _copy_model_info("claude-haiku-5-5").model_copy(
                update={"id": "claude-opus-1-20260101"}
            ),
            _copy_model_info("claude-haiku-5-5").model_copy(
                update={"id": "claude-opus-1-20250101"}
            ),
        ],
        has_more=False,
    )
    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["type"] == FlowResultType.FORM
    model_field = next(
        field for field in result["data_schema"] if field["name"] == CONF_CHAT_MODEL
    )
    assert model_field.get("default") == expected_model
    assert model_field["selector"]["select"]["options"] == [
        {"label": "Claude Sonnet 5.5", "value": "claude-haiku-99"},
        {"label": "Claude Haiku 5.5", "value": "claude-opus-1-20260101"},
        {"label": "Claude Haiku 5.5", "value": "claude-opus-1-20250101"},
    ]


async def test_repair_flow_model_list_pagination(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
) -> None:
    """Find replacement models beyond the first API response page."""
    entry = _make_entry(
        hass,
        title="Claude",
        api_key="key",
        subentries_data=[
            {
                "data": {CONF_CHAT_MODEL: "claude-3-5-haiku-20241022"},
                "subentry_type": "conversation",
                "title": "Conversation",
                "unique_id": None,
            }
        ],
    )
    entry.runtime_data.client.models.list.return_value = AsyncPage(
        data=[_copy_model_info("claude-sonnet-5-5")], has_more=True
    )
    second_page = AsyncPage(data=[_copy_model_info("claude-haiku-5-5")], has_more=False)
    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    with (
        patch.object(AsyncPage, "has_next_page", side_effect=[True, False]),
        patch.object(AsyncPage, "get_next_page", return_value=second_page) as next_page,
    ):
        result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["type"] == FlowResultType.FORM
    model_field = next(
        field for field in result["data_schema"] if field["name"] == CONF_CHAT_MODEL
    )
    assert model_field["default"] == "claude-haiku-5-5"
    next_page.assert_awaited_once()

    result = await process_repair_fix_flow(
        client,
        result["flow_id"],
        json={CONF_CHAT_MODEL: "claude-haiku-5-5"},
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry.runtime_data.client.models.list.assert_awaited_once_with(timeout=10.0)
    entry.runtime_data.client.models.retrieve.assert_not_called()


@pytest.mark.parametrize(
    "lifecycle",
    [
        pytest.param("deprecated", id="deprecated_replacement"),
        pytest.param("retired", id="retired_replacement"),
    ],
)
@pytest.mark.parametrize(
    "current_lifecycle",
    [
        pytest.param("deprecated", id="deprecated_target"),
        pytest.param("retired", id="retired_target"),
    ],
)
async def test_repair_flow_inactive_custom_model(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    lifecycle: str,
    current_lifecycle: str,
) -> None:
    """Keep the current repair available when a custom replacement is inactive."""
    entry = _make_entry(
        hass,
        title="Claude",
        api_key="key",
        subentries_data=[
            {
                "data": {CONF_CHAT_MODEL: "claude-3-5-haiku-20241022"},
                "subentry_type": "conversation",
                "title": "Conversation",
                "unique_id": None,
            }
        ],
    )
    entry.runtime_data.data = [
        DEPRECATED_MODEL_LIST[0].model_copy(update={"lifecycle": current_lifecycle})
    ]
    inactive_model = _copy_model_info("claude-haiku-5-5").model_copy(
        update={"id": "custom-model", "lifecycle": lifecycle}
    )
    active_model = inactive_model.model_copy(update={"lifecycle": "active"})
    retrieve = entry.runtime_data.client.models.retrieve = AsyncMock(
        side_effect=[inactive_model, active_model]
    )
    issue_id = await _setup_repairs(hass, entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    flow_id = result["flow_id"]
    step_id = result["step_id"]
    placeholders = result["description_placeholders"]
    result = await process_repair_fix_flow(
        client, flow_id, json={CONF_CHAT_MODEL: "custom-model"}
    )

    assert result["type"] == FlowResultType.FORM
    assert result["flow_id"] == flow_id
    assert result["step_id"] == step_id
    assert result["errors"] == {CONF_CHAT_MODEL: "model_not_active"}
    assert result["description_placeholders"] == placeholders
    assert _get_subentry(entry, "conversation").data == {
        CONF_CHAT_MODEL: "claude-3-5-haiku-20241022"
    }
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    retrieve.assert_awaited_once_with("custom-model", timeout=10.0)

    result = await process_repair_fix_flow(
        client, flow_id, json={CONF_CHAT_MODEL: "custom-model"}
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert _get_subentry(entry, "conversation").data == {
        CONF_CHAT_MODEL: "custom-model",
        CONF_THINKING_TYPE: "adaptive",
        CONF_EFFORT: "low",
    }
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert retrieve.await_args_list == [call("custom-model", timeout=10.0)] * 2
