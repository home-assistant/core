"""Tests for the ElevenLabs TTS entity."""

import subprocess
import sys
from unittest.mock import MagicMock

from elevenlabs.core import ApiError
from httpx2 import ConnectError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.elevenlabs.const import CONF_VOICE
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant

IMPORT_TIMEOUT = 60


async def test_setup(
    hass: HomeAssistant,
    mock_async_client: MagicMock,
    mock_entry: MockConfigEntry,
) -> None:
    """Test entry setup without any exceptions."""
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)
    assert mock_entry.state is ConfigEntryState.LOADED
    # Unload
    await hass.config_entries.async_unload(mock_entry.entry_id)
    assert mock_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_connect_error(
    hass: HomeAssistant,
    mock_async_client_connect_error: MagicMock,
    mock_entry: MockConfigEntry,
) -> None:
    """Test entry setup with a connection error."""
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)
    # Ensure is not ready
    assert mock_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_voices_connect_error_retries(
    hass: HomeAssistant,
    mock_async_client: MagicMock,
    mock_entry: MockConfigEntry,
) -> None:
    """Test a connection error while fetching voices retries setup."""
    mock_async_client.return_value.voices.get_all.side_effect = ConnectError(
        "Failed to connect"
    )
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)

    assert mock_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ApiError(status_code=401), id="unauthorized"),
        pytest.param(
            ApiError(
                status_code=400,
                body={"detail": {"status": "invalid_api_key", "message": "Invalid"}},
            ),
            id="invalid_api_key",
        ),
    ],
)
async def test_setup_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_async_client: MagicMock,
    mock_entry: MockConfigEntry,
    error: ApiError,
) -> None:
    """Test an invalid API key during setup starts a reauth flow."""
    mock_async_client.return_value.models.list.side_effect = error
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)

    assert mock_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_entry.entry_id


async def test_setup_api_error_retries(
    hass: HomeAssistant,
    mock_async_client: MagicMock,
    mock_entry: MockConfigEntry,
) -> None:
    """Test a non-authentication API error during setup retries setup."""
    mock_async_client.return_value.models.list.side_effect = ApiError(
        status_code=500, body="Internal Server Error"
    )
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)

    assert mock_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()


async def test_options_update_reloads_once(
    hass: HomeAssistant,
    mock_async_client: MagicMock,
    mock_entry: MockConfigEntry,
) -> None:
    """Test an options update reloads the entry once after earlier reloads."""
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.config_entries.async_reload(mock_entry.entry_id)
    await hass.config_entries.async_reload(mock_entry.entry_id)
    await hass.async_block_till_done()

    models_list = mock_async_client.return_value.models.list
    models_list.reset_mock()

    hass.config_entries.async_update_entry(
        mock_entry, options={**mock_entry.options, CONF_VOICE: "voice2"}
    )
    await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.LOADED
    assert models_list.await_count == 1


CHECK_MODEL_LIST_IMPORTS = """
import asyncio
import importlib

imports = []
import_module = importlib.import_module


def record_import(name, package=None):
    imports.append(name)
    return import_module(name, package)


# pydantic binds import_module when it is imported, so patch it first.
importlib.import_module = record_import

import homeassistant.components.elevenlabs
from elevenlabs import AsyncElevenLabs
import httpx2

MODELS = [
    {"model_id": "model1", "languages": [{"language_id": "en", "name": "English"}]}
]
transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json=MODELS))
client = AsyncElevenLabs(
    api_key="test", httpx_client=httpx2.AsyncClient(transport=transport)
)
imports.clear()
asyncio.run(client.models.list())
print(imports)
"""


def test_model_list_imports_nothing() -> None:
    """Listing the models must not import anything in the event loop.

    The client parses nested response fields, such as the model languages,
    with pydantic.TypeAdapter, which pydantic imports on first use through
    importlib.import_module. Setup lists the models inside the event loop, so
    Home Assistant reports that import as a blocking call.

    A clean interpreter is the only way to see this: anything the test suite
    imported first would hide it.
    """
    result = subprocess.run(
        [sys.executable, "-c", CHECK_MODEL_LIST_IMPORTS],
        capture_output=True,
        check=True,
        text=True,
        timeout=IMPORT_TIMEOUT,
    )

    assert result.stdout.strip() == "[]"
