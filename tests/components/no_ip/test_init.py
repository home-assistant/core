"""Test the NO-IP component."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.no_ip.const import DOMAIN
from homeassistant.components.no_ip.helpers import UPDATE_URL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_TIMEOUT
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from .conftest import TEST_DOMAIN, TEST_USER_INPUT


async def test_setup_update_unload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the hostname is updated periodically until the entry is unloaded."""
    aioclient_mock.get(
        UPDATE_URL, params={"hostname": TEST_DOMAIN}, text="nochg 0.0.0.0"
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert aioclient_mock.call_count == 1

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 2

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 2


@pytest.mark.parametrize(
    ("response", "state"),
    [
        pytest.param({"text": "badauth"}, ConfigEntryState.SETUP_ERROR, id="badauth"),
        pytest.param({"text": "nohost"}, ConfigEntryState.SETUP_ERROR, id="nohost"),
        pytest.param({"text": "911"}, ConfigEntryState.SETUP_RETRY, id="911"),
        pytest.param(
            {"exc": ClientError}, ConfigEntryState.SETUP_RETRY, id="client_error"
        ),
        pytest.param({"exc": TimeoutError}, ConfigEntryState.SETUP_RETRY, id="timeout"),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    response: dict[str, Any],
    state: ConfigEntryState,
) -> None:
    """Test only temporary errors are retried."""
    aioclient_mock.get(UPDATE_URL, **response)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is state


@pytest.mark.parametrize(
    ("response", "message"),
    [
        pytest.param(
            {"text": "911"}, "Updating NO-IP failed: test.example.com", id="911"
        ),
        pytest.param(
            {"exc": ClientError}, "Can't connect to NO-IP API", id="client_error"
        ),
        pytest.param({"exc": TimeoutError}, "Timeout from NO-IP API", id="timeout"),
    ],
)
async def test_update_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    response: dict[str, Any],
    message: str,
) -> None:
    """Test failing periodic updates are logged and keep the entry loaded."""
    aioclient_mock.get(UPDATE_URL, text="good 0.0.0.0")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert message not in caplog.text

    aioclient_mock.clear_requests()
    aioclient_mock.get(UPDATE_URL, **response)
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert message in caplog.text
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_yaml_import(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test YAML is imported and the deprecation issue is created."""
    aioclient_mock.get(UPDATE_URL, text="good 0.0.0.0")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: TEST_USER_INPUT})
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )


async def test_yaml_import_already_configured(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the deprecation issue is kept while the YAML is still present."""
    aioclient_mock.get(UPDATE_URL, text="good 0.0.0.0")
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: TEST_USER_INPUT})
    await hass.async_block_till_done()

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        pytest.param({"text": "badauth"}, "invalid_auth", id="badauth"),
        pytest.param({"text": "nohost"}, "host_not_found", id="nohost"),
        pytest.param({"text": "911"}, "update_failed", id="911"),
        pytest.param({"exc": ClientError}, "cannot_connect", id="client_error"),
        pytest.param({"exc": ValueError}, "unknown", id="unknown"),
    ],
)
async def test_yaml_import_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    issue_registry: ir.IssueRegistry,
    response: dict[str, Any],
    reason: str,
) -> None:
    """Test a failed YAML import creates an issue for the reason."""
    aioclient_mock.get(UPDATE_URL, **response)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: TEST_USER_INPUT})
    await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)
    assert issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_{reason}"
    )


@pytest.mark.parametrize(
    ("data", "timeout"),
    [
        pytest.param(TEST_USER_INPUT, 10, id="default"),
        pytest.param({**TEST_USER_INPUT, CONF_TIMEOUT: 30}, 30, id="imported"),
    ],
)
async def test_timeout(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    data: dict[str, Any],
    timeout: int,
) -> None:
    """Test a timeout imported from YAML is used for the request."""
    aioclient_mock.get(UPDATE_URL, text="good 0.0.0.0")
    config_entry = MockConfigEntry(domain=DOMAIN, data=data)
    config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.no_ip.helpers.asyncio.timeout",
        wraps=asyncio.timeout,
    ) as mock_timeout:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    mock_timeout.assert_any_call(timeout)
