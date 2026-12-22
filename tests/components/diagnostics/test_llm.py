"""Tests for the diagnostics LLM tools."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser, mock_platform
from pytest_homeassistant.components.diagnostics import (
    _get_diagnostics_for_config_entry,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.diagnostics import DOMAIN
from homeassistant.components.diagnostics.llm import async_get_tools
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir, llm
from homeassistant.helpers.json import json_dumps
from homeassistant.setup import async_setup_component

TOOL_NAME = "diagnostics__get_config_entry_diagnostics"

DATA = {
    "config_entry": "info",
    "devices": [{"name": "Lamp"}],
    "last_update": datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC),
    "a/b": {"c~d": True},
}
LARGE_DATA = {
    "log": "x" * 30000,
    "nodes": [{"id": node, "values": "v" * 100} for node in range(300)],
    "small": 1,
}


@pytest.fixture
def llm_context(hass_admin_user: MockUser) -> llm.LLMContext:
    """Return an LLM context of an admin user."""
    return llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="en",
        assistant="conversation",
        device_id=None,
    )


@pytest.fixture
def handler() -> AsyncMock:
    """Return the config entry diagnostics of the mocked integration."""
    return AsyncMock(return_value=DATA)


@pytest.fixture
async def config_entry(hass: HomeAssistant, handler: AsyncMock) -> MockConfigEntry:
    """Set up a config entry of an integration that has diagnostics."""
    hass.config.components.add("fake_integration")
    mock_platform(
        hass,
        "fake_integration.diagnostics",
        Mock(
            spec=["async_get_config_entry_diagnostics"],
            async_get_config_entry_diagnostics=handler,
        ),
    )
    hass.config.components.add("device_only")
    mock_platform(
        hass, "device_only.diagnostics", Mock(spec=["async_get_device_diagnostics"])
    )
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})
    entry = MockConfigEntry(domain="fake_integration")
    entry.add_to_hass(hass)
    return entry


async def _call(
    hass: HomeAssistant, llm_context: llm.LLMContext, tool_args: dict[str, Any]
) -> Any:
    """Call the tool through the Home Assistant API and return its data."""
    api = await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)
    result = await api.async_call_tool(llm.ToolInput(TOOL_NAME, tool_args))
    assert result.error is False
    return result.data


async def test_async_get_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test async_get_tools returns the tool only for the Home Assistant API."""
    assert async_get_tools(hass, llm_context, llm.LLM_API_ASSIST) is None

    ha_tools = async_get_tools(hass, llm_context, llm.LLM_API_HOME_ASSISTANT)
    assert ha_tools is not None
    assert [tool.name for tool in ha_tools.tools] == [TOOL_NAME]
    assert ha_tools.tools[0].integration == DOMAIN
    assert ha_tools.tools[0].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    assert ha_tools.prompt is None


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(
    "ignore_missing_translations",
    [
        [
            "component.fake_integration.issues.test_issue.title",
            "component.fake_integration.issues.test_issue.description",
        ]
    ],
)
async def test_get_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test the tool returns the diagnostics that the user can download."""
    ir.async_create_issue(
        hass,
        config_entry.domain,
        "entry_issue",
        config_entry_id=config_entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="test_issue",
    )
    result = await _call(hass, llm_context, {"entry_id": config_entry.entry_id})

    assert result["diagnostics"]["data"] == {
        "config_entry": "info",
        "devices": [{"name": "Lamp"}],
        "last_update": "2026-12-05T12:00:00+00:00",
        "a/b": {"c~d": True},
    }
    assert result == {
        "diagnostics": await _get_diagnostics_for_config_entry(
            hass, hass_client, config_entry
        )
    }


@pytest.mark.parametrize(
    ("pointer", "expected"),
    [
        ("/data/config_entry", "info"),
        ("/data/devices", [{"name": "Lamp"}]),
        ("/data/devices/0/name", "Lamp"),
        ("/data/a~1b/c~0d", True),
        ("/issues", []),
    ],
)
async def test_get_part_of_diagnostics(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    pointer: str,
    expected: Any,
) -> None:
    """Test a pointer returns a part of the diagnostics."""
    result = await _call(
        hass, llm_context, {"entry_id": config_entry.entry_id, "pointer": pointer}
    )
    assert result == {"diagnostics": expected}


@pytest.mark.parametrize(
    ("pointer", "error"),
    [
        ("data", "The pointer must be empty or start with '/'."),
        ("/data/missing", "The pointer '/data/missing' has no 'missing'."),
        ("/data/devices/1", "The pointer '/data/devices/1' has no '1'."),
        ("/data/devices/-1", "The pointer '/data/devices/-1' has no '-1'."),
        ("/data/config_entry/0", "The pointer '/data/config_entry/0' has no '0'."),
    ],
)
async def test_get_part_of_diagnostics_not_found(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    pointer: str,
    error: str,
) -> None:
    """Test a pointer to a part that the diagnostics do not have."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await _call(
            hass, llm_context, {"entry_id": config_entry.entry_id, "pointer": pointer}
        )
    assert str(exc_info.value) == error


@pytest.mark.parametrize("handler", [AsyncMock(return_value=LARGE_DATA)])
@pytest.mark.parametrize(
    ("pointer", "expected"),
    [
        (
            "/data",
            {
                "outline": {
                    "type": "object",
                    "sizes": {
                        "log": 30002,
                        "nodes": len(json_dumps(LARGE_DATA["nodes"])),
                        "small": 1,
                    },
                },
                "instructions": (
                    "This part of the diagnostics is too large. Get a part of it: "
                    "add '/<key>' or '/<index>' to the pointer '/data'."
                ),
            },
        ),
        (
            "/data/log",
            {
                "outline": {"type": "string", "length": 30000, "start": "x" * 20000},
                "instructions": (
                    "This part of the diagnostics is too large. Get a part of it: "
                    "add '/<key>' or '/<index>' to the pointer '/data/log'."
                ),
            },
        ),
        (
            "/data/nodes",
            {
                "outline": {"type": "array", "length": 300},
                "instructions": (
                    "This part of the diagnostics is too large. Get a part of it: "
                    "add '/<key>' or '/<index>' to the pointer '/data/nodes'."
                ),
            },
        ),
        ("/data/nodes/299", {"diagnostics": {"id": 299, "values": "v" * 100}}),
        ("/data/small", {"diagnostics": 1}),
    ],
)
async def test_get_large_diagnostics(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    pointer: str,
    expected: dict[str, Any],
) -> None:
    """Test a part that is too large is returned as an outline."""
    result = await _call(
        hass, llm_context, {"entry_id": config_entry.entry_id, "pointer": pointer}
    )
    assert result == expected


@pytest.mark.parametrize("handler", [AsyncMock(return_value=LARGE_DATA)])
@pytest.mark.usefixtures("enable_custom_integrations")
async def test_get_large_diagnostics_without_pointer(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test the outline of all the diagnostics."""
    result = await _call(hass, llm_context, {"entry_id": config_entry.entry_id})

    assert result["outline"]["type"] == "object"
    sizes = result["outline"]["sizes"]
    assert list(sizes) == [
        "home_assistant",
        "custom_components",
        "integration_manifest",
        "setup_times",
        "data",
        "issues",
    ]
    assert sizes["data"] == len(json_dumps(LARGE_DATA))
    assert sizes["issues"] == 2
    assert result["instructions"].endswith("to the pointer ''.")


async def test_config_entry_not_found(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test a config entry that does not exist."""
    with pytest.raises(HomeAssistantError, match="Config entry 'unknown' not found"):
        await _call(hass, llm_context, {"entry_id": "unknown"})


@pytest.mark.parametrize("domain", ["no_diagnostics", "device_only"])
async def test_integration_without_diagnostics(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    domain: str,
) -> None:
    """Test an integration that has no diagnostics for a config entry."""
    entry = MockConfigEntry(domain=domain)
    entry.add_to_hass(hass)

    with pytest.raises(
        HomeAssistantError,
        match=f"The integration '{domain}' has no diagnostics for a config entry",
    ):
        await _call(hass, llm_context, {"entry_id": entry.entry_id})


@pytest.mark.parametrize(
    ("handler", "error"),
    [
        (
            AsyncMock(side_effect=AttributeError("runtime_data")),
            "The integration 'fake_integration' failed to give its diagnostics, "
            "the state of the config entry is 'not_loaded': "
            "AttributeError('runtime_data')",
        ),
        (
            AsyncMock(return_value={("not", "a key"): 1}),
            "The diagnostics of the integration 'fake_integration' are not valid: "
            "keys must be str, int, float, bool or None, not tuple",
        ),
    ],
)
@pytest.mark.usefixtures("enable_custom_integrations")
async def test_diagnostics_fail(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    error: str,
) -> None:
    """Test diagnostics that fail or that are not valid."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await _call(hass, llm_context, {"entry_id": config_entry.entry_id})
    assert str(exc_info.value) == error
