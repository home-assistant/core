"""Tests for the OVHcloud AI Endpoints integration setup."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
import subprocess
import sys
from unittest.mock import AsyncMock

import httpx2
from openai import AuthenticationError, BadRequestError, OpenAIError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
import respx

from homeassistant.components import conversation
from homeassistant.components.ovhcloud_ai_endpoints.const import BASE_URL, DOMAIN
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_API_KEY, CONF_MODEL, CONF_PROMPT
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, intent
from homeassistant.util import dt as dt_util

from . import setup_integration

IMPORT_TIMEOUT = 60


async def test_setup_unload(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the integration is set up and torn down cleanly."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@respx.mock
async def test_stalled_endpoint(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a stalled endpoint fails the turn after two bounded attempts."""
    # The API key check treats a 400 as a valid key
    route = respx.post(f"{BASE_URL}/chat/completions").respond(400)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    first_attempt = asyncio.Event()

    def stall(request: httpx2.Request) -> httpx2.Response:
        first_attempt.set()
        raise httpx2.ReadTimeout("stalled", request=request)

    route.reset()
    route.mock(side_effect=stall)
    task = hass.async_create_task(
        conversation.async_converse(
            hass,
            "hello",
            None,
            Context(),
            agent_id="conversation.meta_llama_3_3_70b_instruct",
        )
    )
    # Wait for the first attempt, or for the turn if it fails before sending it
    await asyncio.wait(
        [task, hass.async_create_task(first_attempt.wait())],
        return_when=asyncio.FIRST_COMPLETED,
    )
    assert first_attempt.is_set(), await task
    # Skip the wait before the client retries
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    result = await task

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert [call.request.extensions["timeout"] for call in route.calls] == [
        {"connect": 5.0, "read": 60.0, "write": 60.0, "pool": 60.0},
        {"connect": 5.0, "read": 60.0, "write": 60.0, "pool": 60.0},
    ]


class _StallingStream(httpx2.AsyncByteStream):
    """Send the start of an answer, then stall."""

    def __init__(self, request: httpx2.Request) -> None:
        """Initialize the stream."""
        self.request = request

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Yield one chunk, then time out."""
        yield (
            b'data: {"id": "chatcmpl-1", "object": "chat.completion.chunk",'
            b' "created": 1700000000, "model": "Meta-Llama-3_3-70B-Instruct",'
            b' "choices": [{"index": 0, "delta": {"role": "assistant",'
            b' "content": "Hello"}, "finish_reason": null}]}\n\n'
        )
        raise httpx2.ReadTimeout("stalled", request=self.request)


@respx.mock
async def test_endpoint_stalled_mid_answer(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test an endpoint that stalls mid-answer fails the turn without a retry."""
    # The API key check treats a 400 as a valid key
    route = respx.post(f"{BASE_URL}/chat/completions").respond(400)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    route.reset()
    route.mock(
        side_effect=lambda request: httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_StallingStream(request),
        )
    )
    result = await conversation.async_converse(
        hass,
        "hello",
        None,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert [call.request.extensions["timeout"] for call in route.calls] == [
        {"connect": 5.0, "read": 60.0, "write": 60.0, "pool": 60.0},
    ]


@pytest.mark.parametrize(
    ("exception", "state"),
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
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            BadRequestError(
                message="invalid parameter",
                response=httpx2.Response(
                    status_code=400,
                    request=httpx2.Request(method="POST", url="https://example.com"),
                ),
                body=None,
            ),
            ConfigEntryState.LOADED,
        ),
        (OpenAIError("boom"), ConfigEntryState.SETUP_RETRY),
        (Exception("boom"), ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    state: ConfigEntryState,
) -> None:
    """Assert appropriate behavior according to various HTTP responses."""
    mock_openai_client.chat.completions.create.side_effect = exception

    await setup_integration(hass, mock_config_entry, mock_openai_client)
    assert mock_config_entry.state is state


@pytest.mark.parametrize(
    ("subentry_type", "domain"),
    [
        pytest.param("conversation", "conversation", id="conversation"),
        pytest.param("ai_task_data", "ai_task", id="ai-task"),
    ],
)
async def test_new_subentry_creates_entity_and_device(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    subentry_type: str,
    domain: str,
) -> None:
    """A subentry added after setup creates its own entity and device."""
    entry = MockConfigEntry(
        title="OVHcloud AI Endpoints",
        domain=DOMAIN,
        data={CONF_API_KEY: "bla"},
    )
    await setup_integration(hass, entry, mock_openai_client)
    assert entry.state is ConfigEntryState.LOADED
    assert not er.async_entries_for_config_entry(entity_registry, entry.entry_id)

    subentry = ConfigSubentry(
        data={
            CONF_MODEL: "Meta-Llama-3_3-70B-Instruct",
            CONF_PROMPT: "You are a helpful assistant.",
        },
        subentry_type=subentry_type,
        title="Meta-Llama-3_3-70B-Instruct",
        unique_id=None,
    )
    assert hass.config_entries.async_add_subentry(entry, subentry) is True
    await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert {(entity.domain, entity.unique_id) for entity in entities} == {
        (domain, subentry.subentry_id),
    }

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, subentry.subentry_id), entry.entry_id
    )
    assert device is not None
    assert device.name == "Meta-Llama-3_3-70B-Instruct"


CHECK_CLIENT_RESOURCE_IMPORTS = """
import importlib

import homeassistant.components.ovhcloud_ai_endpoints
import openai

imports = []
import_module = importlib.import_module


def record_import(name, package=None):
    imports.append(name)
    return import_module(name, package)


importlib.import_module = record_import
client = openai.AsyncOpenAI(api_key="test")
client.chat.completions
print(imports)
"""


def test_client_resources_are_imported_with_the_integration() -> None:
    """Accessing the client chat resource must not import anything in the event loop.

    The OpenAI client imports its chat resource on first use through
    importlib.import_module, which Home Assistant reports as a blocking call
    when it happens in the event loop. Having the submodules in sys.modules is
    not enough: the call uses a relative name that the check does not resolve.

    A clean interpreter is the only way to see this: anything the test suite
    imported first would hide it.
    """
    result = subprocess.run(
        [sys.executable, "-c", CHECK_CLIENT_RESOURCE_IMPORTS],
        capture_output=True,
        check=True,
        text=True,
        timeout=IMPORT_TIMEOUT,
    )

    assert result.stdout.strip() == "[]"
