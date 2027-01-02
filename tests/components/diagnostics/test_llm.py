"""Tests for the diagnostics LLM tools."""

from datetime import UTC, datetime
import math
from typing import Any
from unittest.mock import ANY, AsyncMock, Mock

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser, mock_platform
from pytest_homeassistant.components.diagnostics import (
    _get_diagnostics_for_config_entry,
    _get_diagnostics_for_device,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.diagnostics import DOMAIN, REDACTED
from homeassistant.components.diagnostics.llm import async_get_tools
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, llm
from homeassistant.helpers.json import json_dumps
from homeassistant.setup import async_setup_component

TOOL_NAME = "diagnostics__get_diagnostics"

DATA = {
    "config_entry": "info",
    "devices": [{"name": "Lamp"}],
    "last_update": datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC),
    "a/b": {"c~d": True},
}
SECRET_DATA = {
    "api_key": "abc123",
    "Password": "hunter2",
    "token_expired": True,
    "token_expiry": "2026-12-31T12:00:00+00:00",
    "max_tokens": 1000,
    "accessToken": "abc",
    "clientSecret": "s3cr3t",
    "userPassword": "hunter2",
    "maxTokens": 1000,
    "tokenExpiry": "2026-12-31T12:00:00+00:00",
    "headers": ["Authorization: Bearer abc.def", "Accept: text/plain"],
    "refresh_token": REDACTED,
    "client_secret": "s3cr3t",
    "api_keys": ["abc", 123],
    "password": {"value": "hunter2", "enabled": True, "hint": None, "old": ""},
    "secret": 1234,
    "latitude": 38.723,
    "Longitude": -9.139,
    "location": {"lat": 38.723, "lon": -9.139},
    "relative": 5,
    "message": '{"password": "hunter2", "state": "on"}',
    "request": {"Authorization": "Token abc", "Proxy-Authorization": "Basic x"},
    "log": "Login with password='hunter2' to https://x.invalid/api?api_key=abc&a=1",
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
def device_handler() -> AsyncMock:
    """Return the device diagnostics of the mocked integration."""
    return AsyncMock(return_value={"device": "info"})


@pytest.fixture
async def config_entry(
    hass: HomeAssistant, handler: AsyncMock, device_handler: AsyncMock
) -> MockConfigEntry:
    """Set up a config entry of an integration that has diagnostics."""
    hass.config.components.add("fake_integration")
    mock_platform(
        hass,
        "fake_integration.diagnostics",
        Mock(
            spec=[
                "async_get_config_entry_diagnostics",
                "async_get_device_diagnostics",
            ],
            async_get_config_entry_diagnostics=handler,
            async_get_device_diagnostics=device_handler,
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
        read_only=False, destructive=False, idempotent=False, open_world=True
    )
    assert ha_tools.prompt is None


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_get_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test the tool returns the diagnostics that the user can download."""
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
                    "keys": 3,
                    "sizes": {
                        "log": 30002,
                        "nodes": len(json_dumps(LARGE_DATA["nodes"])),
                        "small": 1,
                    },
                },
                "instructions": (
                    "This part of the diagnostics is too large. Get a part of it: "
                    "add '/<key>' to the pointer you used."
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
    assert result["instructions"].endswith("to the pointer you used.")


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
    "handler", [AsyncMock(side_effect=AttributeError("runtime_data"))]
)
async def test_diagnostics_fail(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an integration that fails to give its diagnostics."""
    api = await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)
    result = await api.async_call_tool(
        llm.ToolInput(TOOL_NAME, {"entry_id": config_entry.entry_id})
    )

    assert result.error is True
    assert result.data == {
        "error": "The integration 'fake_integration' failed to give its "
        "diagnostics. The state of the config entry is 'not_loaded'."
    }
    assert "The integration fake_integration failed to give its diagnostics" in (
        caplog.text
    )
    assert "AttributeError: runtime_data" in caplog.text


@pytest.mark.parametrize("handler", [AsyncMock(return_value={("not", "a key"): 1})])
@pytest.mark.usefixtures("enable_custom_integrations")
async def test_diagnostics_not_valid(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test diagnostics that are not valid."""
    with pytest.raises(
        HomeAssistantError,
        match="The diagnostics of the integration 'fake_integration' are not "
        "valid: keys must be str, int, float, bool or None, not tuple",
    ):
        await _call(hass, llm_context, {"entry_id": config_entry.entry_id})


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        pytest.param(
            AsyncMock(return_value={"log": "x" * 30000}),
            {
                "length": 30000,
                "text": "x" * 19932,
                "next_offset": 19932,
                "checksum": ANY,
            },
            id="first_page",
        ),
        pytest.param(
            AsyncMock(return_value={"log": '\n"\\' * 10000}),
            {
                "length": 30000,
                "text": ('\n"\\' * 10000)[:9966],
                "next_offset": 9966,
                "checksum": ANY,
            },
            id="escaped",
        ),
        pytest.param(
            AsyncMock(return_value={"log": "x" * 19982}),
            {"diagnostics": "x" * 19982},
            id="fits_with_wrapper",
        ),
        pytest.param(
            AsyncMock(return_value={"log": "x" * 19983}),
            {
                "length": 19983,
                "text": "x" * 19932,
                "next_offset": 19932,
                "checksum": ANY,
            },
            id="too_large_with_wrapper",
        ),
    ],
)
async def test_get_long_text(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    expected: dict[str, Any],
) -> None:
    """Test a long text is returned in pages."""
    result = await _call(
        hass, llm_context, {"entry_id": config_entry.entry_id, "pointer": "/data/log"}
    )
    assert result == expected
    assert len(json_dumps(result)) <= 20000


@pytest.mark.parametrize(
    "log",
    [
        pytest.param("x" * 30000 + "y" * 100, id="grown"),
        # Small enough to return whole, but the next page must not repeat the first
        pytest.param("x" * 19950, id="shrunk"),
    ],
)
async def test_get_long_text_next_page(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    handler: AsyncMock,
    log: str,
) -> None:
    """Test the next page of a text that changed after the offset."""
    handler.side_effect = [{"log": "x" * 30000}, {"log": log}]
    args = {"entry_id": config_entry.entry_id, "pointer": "/data/log"}
    first = await _call(hass, llm_context, args)
    second = await _call(
        hass,
        llm_context,
        {**args, "offset": first["next_offset"], "checksum": first["checksum"]},
    )

    assert second == {"length": len(log), "text": log[first["next_offset"] :]}


@pytest.mark.parametrize(
    ("handler", "pointer", "page_key"),
    [
        pytest.param(
            AsyncMock(side_effect=[{"log": "x" * 30000}, {"log": "y" + "x" * 30000}]),
            "/data/log",
            None,
            id="text",
        ),
        pytest.param(
            AsyncMock(
                side_effect=[
                    {f"key{i:04}": i for i in range(3000)},
                    {"new": 1} | {f"key{i:04}": i for i in range(3000)},
                ]
            ),
            "/data",
            "outline",
            id="object",
        ),
        pytest.param(
            AsyncMock(
                side_effect=[{"items": ["x" * 10] * 8000}, {"items": ["x" * 10] * 7999}]
            ),
            "/data/items",
            "array",
            id="array",
        ),
        pytest.param(
            AsyncMock(side_effect=[{"log": "x" * 30000}, {"log": "y" * 100}]),
            "/data/log",
            None,
            id="now_small",
        ),
        pytest.param(
            AsyncMock(side_effect=[{"log": "x" * 30000}, {"log": None}]),
            "/data/log",
            None,
            id="now_null",
        ),
    ],
)
async def test_next_page_of_changed_diagnostics(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    pointer: str,
    page_key: str | None,
) -> None:
    """Test an offset is rejected when the diagnostics before it changed."""
    args = {"entry_id": config_entry.entry_id, "pointer": pointer}
    first = await _call(hass, llm_context, args)
    page = first.get(page_key, first)

    with pytest.raises(HomeAssistantError, match="The checksum does not match"):
        await _call(
            hass,
            llm_context,
            {
                **args,
                "offset": page["next_offset"],
                "checksum": first["checksum"],
            },
        )


@pytest.mark.parametrize("handler", [AsyncMock(return_value={"log": "x" * 30000})])
async def test_next_page_without_checksum(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test an offset is rejected without the checksum of the previous result."""
    with pytest.raises(HomeAssistantError, match="The checksum does not match"):
        await _call(
            hass,
            llm_context,
            {"entry_id": config_entry.entry_id, "pointer": "/data/log", "offset": 1},
        )


@pytest.mark.parametrize(
    "handler", [AsyncMock(return_value={f"key{i:04}": i for i in range(3000)})]
)
async def test_get_outline_in_pages(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test an outline with many keys is returned in pages."""
    args = {"entry_id": config_entry.entry_id, "pointer": "/data"}
    first = await _call(hass, llm_context, args)
    assert len(json_dumps(first)) <= 20000
    outline = first["outline"]
    assert outline["keys"] == 3000
    next_offset = outline["next_offset"]
    assert list(outline["sizes"]) == [f"key{i:04}" for i in range(next_offset)]

    second = await _call(
        hass,
        llm_context,
        {**args, "offset": next_offset, "checksum": first["checksum"]},
    )
    assert list(second["outline"]["sizes"])[0] == f"key{next_offset:04}"


@pytest.mark.parametrize(
    "handler", [AsyncMock(return_value={"k" * 30000: 1, "small": 2})]
)
async def test_get_outline_with_long_key(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test the outline moves on past a key that does not fit."""
    args = {"entry_id": config_entry.entry_id, "pointer": "/data"}
    first = await _call(hass, llm_context, args)
    second = await _call(
        hass, llm_context, {**args, "offset": 1, "checksum": first["checksum"]}
    )

    assert first["outline"] == {
        "type": "object",
        "keys": 2,
        "sizes": {},
        "long_key": {"length": 30000, "size": 1},
        "next_offset": 1,
    }
    assert len(json_dumps(first)) <= 20000
    assert second["outline"] == {"type": "object", "keys": 2, "sizes": {"small": 1}}
    assert "checksum" not in second


@pytest.mark.parametrize(
    "handler",
    [AsyncMock(return_value={"k" * 25000: {"a": "v" * 12000, "b": "v" * 12000}})],
)
async def test_get_outline_with_long_pointer(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test a long pointer to an outline is not in the result."""
    result = await _call(
        hass,
        llm_context,
        {"entry_id": config_entry.entry_id, "pointer": "/data/" + "k" * 25000},
    )

    assert result["outline"] == {
        "type": "object",
        "keys": 2,
        "sizes": {"a": 12002, "b": 12002},
    }
    assert len(json_dumps(result)) <= 20000


@pytest.mark.parametrize(
    "handler",
    [AsyncMock(return_value={"items": [f"line {i:04}" for i in range(2000)]})],
)
async def test_get_array_pages(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test a large array is returned as the items that fit, in pages."""
    args = {"entry_id": config_entry.entry_id, "pointer": "/data/items"}
    first = await _call(hass, llm_context, args)
    next_offset = first["array"]["next_offset"]
    second = await _call(
        hass,
        llm_context,
        {**args, "offset": next_offset, "checksum": first["checksum"]},
    )

    assert first["array"]["offset"] == 0
    assert first["array"]["items"] == [f"line {i:04}" for i in range(next_offset)]
    assert second["array"]["items"] == [
        f"line {i:04}" for i in range(next_offset, 2000)
    ]
    assert "next_offset" not in second["array"]
    assert "checksum" not in second
    assert len(json_dumps(first)) <= 20000


@pytest.mark.parametrize(
    "handler",
    [
        AsyncMock(
            return_value={"items": ["a" * 500, "x" * 30000, "b" * 500, "y" * 19500]}
        )
    ],
)
async def test_get_array_with_too_large_items(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test an item too large for a page is null, with its size."""
    args = {"entry_id": config_entry.entry_id, "pointer": "/data/items"}
    first = await _call(hass, llm_context, args)
    second = await _call(
        hass,
        llm_context,
        {
            **args,
            "offset": first["array"]["next_offset"],
            "checksum": first["checksum"],
        },
    )

    assert first == {
        "array": {
            "type": "array",
            "length": 4,
            "offset": 0,
            "items": ["a" * 500, None, "b" * 500],
            "too_large": {"1": 30002},
            "next_offset": 3,
        },
        "checksum": ANY,
    }
    assert second == {
        "array": {"type": "array", "length": 4, "offset": 3, "items": ["y" * 19500]}
    }
    assert len(json_dumps(first)) <= 20000


@pytest.mark.parametrize("handler", [AsyncMock(return_value=SECRET_DATA)])
async def test_secrets_are_masked(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test values that look like credentials or locations are masked."""
    result = await _call(
        hass, llm_context, {"entry_id": config_entry.entry_id, "pointer": "/data"}
    )
    assert result == {
        "diagnostics": {
            "api_key": REDACTED,
            "Password": REDACTED,
            "token_expired": True,
            "token_expiry": "2026-12-31T12:00:00+00:00",
            "max_tokens": 1000,
            "accessToken": REDACTED,
            "clientSecret": REDACTED,
            "userPassword": REDACTED,
            "maxTokens": 1000,
            "tokenExpiry": "2026-12-31T12:00:00+00:00",
            "headers": ["Authorization: Bearer ***", "Accept: text/plain"],
            "refresh_token": REDACTED,
            "client_secret": REDACTED,
            "api_keys": [REDACTED, REDACTED],
            "password": {"value": REDACTED, "enabled": True, "hint": None, "old": ""},
            "secret": REDACTED,
            "latitude": REDACTED,
            "Longitude": REDACTED,
            "location": {"lat": REDACTED, "lon": REDACTED},
            "relative": 5,
            "message": '{"password": "***", "state": "on"}',
            "request": {"Authorization": REDACTED, "Proxy-Authorization": REDACTED},
            "log": "Login with password='***' to https://x.invalid/api?api_key=***&a=1",
        }
    }


@pytest.mark.parametrize(
    "handler",
    [
        AsyncMock(
            return_value={
                "big": 2**64,
                "small": -(2**63) - 1,
                "max": 2**64 - 1,
                "nan": math.nan,
                "infinity": math.inf,
            }
        )
    ],
)
async def test_numbers_outside_json_range(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test integers outside 64 bits become text and non-finite numbers null."""
    result = await _call(
        hass, llm_context, {"entry_id": config_entry.entry_id, "pointer": "/data"}
    )
    assert result == {
        "diagnostics": {
            "big": str(2**64),
            "small": str(-(2**63) - 1),
            "max": 2**64 - 1,
            "nan": None,
            "infinity": None,
        }
    }


async def test_short_entry_id(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test a short entry_id finds the config entry."""
    result = await _call(
        hass,
        llm_context,
        {
            "entry_id": f"fake_integration:{config_entry.entry_id[-4:]}",
            "pointer": "/data/config_entry",
        },
    )
    assert result == {"diagnostics": "info"}


@pytest.mark.parametrize(
    "entry_id",
    [
        pytest.param("fake_integration:", id="no_suffix"),
        pytest.param("fake_integration:abc", id="short_suffix"),
        pytest.param("other:abcd", id="other_domain"),
        pytest.param("other:ABCD", id="ambiguous"),
    ],
)
async def test_short_entry_id_not_found(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    entry_id: str,
) -> None:
    """Test a short entry_id that does not find one config entry."""
    for suffix in ("01ABCD", "02ABCD"):
        MockConfigEntry(domain="other", entry_id=suffix).add_to_hass(hass)
    with pytest.raises(
        HomeAssistantError, match=f"Config entry '{entry_id}' not found"
    ):
        await _call(hass, llm_context, {"entry_id": entry_id})


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_get_device_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    device_registry: dr.DeviceRegistry,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test the tool returns the diagnostics of a device."""
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("fake_integration", "1")}
    )

    result = await _call(
        hass,
        llm_context,
        {"entry_id": config_entry.entry_id, "device_id": device.id},
    )

    assert result["diagnostics"]["data"] == {"device": "info"}
    assert result == {
        "diagnostics": await _get_diagnostics_for_device(
            hass, hass_client, config_entry, device
        )
    }


async def test_device_not_found(
    hass: HomeAssistant, llm_context: llm.LLMContext, config_entry: MockConfigEntry
) -> None:
    """Test a device that does not exist."""
    with pytest.raises(
        HomeAssistantError,
        match=f"Device 'unknown' of config entry '{config_entry.entry_id}' not found",
    ):
        await _call(
            hass,
            llm_context,
            {"entry_id": config_entry.entry_id, "device_id": "unknown"},
        )


async def test_device_of_other_config_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test a device of another config entry is not found."""
    other_entry = MockConfigEntry(domain="fake_integration")
    other_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id, identifiers={("fake_integration", "1")}
    )

    with pytest.raises(
        HomeAssistantError,
        match=f"Device '{device.id}' of config entry '{config_entry.entry_id}' "
        "not found",
    ):
        await _call(
            hass,
            llm_context,
            {"entry_id": config_entry.entry_id, "device_id": device.id},
        )


@pytest.mark.parametrize("domain", ["no_diagnostics", "device_only_entry"])
async def test_integration_without_device_diagnostics(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    llm_context: llm.LLMContext,
    config_entry: MockConfigEntry,
    domain: str,
) -> None:
    """Test an integration that has no diagnostics for a device."""
    hass.config.components.add("device_only_entry")
    mock_platform(
        hass,
        "device_only_entry.diagnostics",
        Mock(spec=["async_get_config_entry_diagnostics"]),
    )
    await hass.async_block_till_done()
    entry = MockConfigEntry(domain=domain)
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(domain, "1")}
    )

    with pytest.raises(
        HomeAssistantError,
        match=f"The integration '{domain}' has no diagnostics for a device",
    ):
        await _call(
            hass, llm_context, {"entry_id": entry.entry_id, "device_id": device.id}
        )
