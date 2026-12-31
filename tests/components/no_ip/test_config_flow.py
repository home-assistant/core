"""Test the No-IP.com config flow."""

from typing import Any
from unittest.mock import AsyncMock

from aiohttp import ClientError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.components.no_ip.const import DOMAIN
from homeassistant.components.no_ip.helpers import UPDATE_URL
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.const import CONF_DOMAIN, CONF_TIMEOUT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import TEST_DOMAIN, TEST_USER_INPUT

ERRORS = [
    pytest.param({"text": "badauth"}, "invalid_auth", id="badauth"),
    pytest.param({"text": "nohost"}, "host_not_found", id="nohost"),
    pytest.param({"text": "abuse"}, "update_failed", id="abuse"),
    pytest.param({"text": "911"}, "update_failed", id="911"),
    pytest.param({"text": "<html>"}, "update_failed", id="unexpected_response"),
    pytest.param({"exc": ClientError}, "cannot_connect", id="client_error"),
    pytest.param({"exc": TimeoutError}, "cannot_connect", id="timeout"),
    pytest.param({"exc": ValueError}, "unknown", id="unknown"),
]


async def test_user_flow(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the user flow creates an entry."""
    aioclient_mock.get(
        UPDATE_URL, params={"hostname": TEST_DOMAIN}, text="good 0.0.0.0"
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], TEST_USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_DOMAIN
    assert result["data"] == TEST_USER_INPUT
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(("response", "error"), ERRORS)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    response: dict[str, Any],
    error: str,
) -> None:
    """Test the user flow shows errors and recovers from them."""
    aioclient_mock.get(UPDATE_URL, **response)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], TEST_USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    aioclient_mock.clear_requests()
    aioclient_mock.get(UPDATE_URL, text="nochg 0.0.0.0")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], TEST_USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the same hostname cannot be added twice."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], TEST_USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert aioclient_mock.call_count == 0


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_second_hostname(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test another hostname of the same account can be added."""
    mock_config_entry.add_to_hass(hass)
    aioclient_mock.get(UPDATE_URL, text="good 0.0.0.0")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**TEST_USER_INPUT, CONF_DOMAIN: "other.example.com"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_flow(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the YAML import creates an entry without the timeout."""
    aioclient_mock.get(UPDATE_URL, text="good 0.0.0.0")
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={**TEST_USER_INPUT, CONF_TIMEOUT: 30},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_DOMAIN
    assert result["data"] == TEST_USER_INPUT


@pytest.mark.parametrize(("response", "reason"), ERRORS)
async def test_import_flow_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    response: dict[str, Any],
    reason: str,
) -> None:
    """Test the YAML import aborts on errors."""
    aioclient_mock.get(UPDATE_URL, **response)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=TEST_USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize("source", [SOURCE_USER, SOURCE_IMPORT])
async def test_hostname_added_during_validation(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    source: str,
) -> None:
    """Test no duplicate is created if another flow finishes first."""

    async def add_entry(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        mock_config_entry.add_to_hass(hass)
        return AiohttpClientMockResponse(method, url, text="good 0.0.0.0")

    aioclient_mock.get(UPDATE_URL, side_effect=add_entry)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=TEST_USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert aioclient_mock.call_count == 1
    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
