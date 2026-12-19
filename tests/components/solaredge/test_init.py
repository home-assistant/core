"""Tests for the SolarEdge integration."""

from unittest.mock import AsyncMock, Mock, patch

from aiohttp import ClientError
from aiosolaredge.v2 import (
    AuthenticationError,
    RateLimitError,
    Site,
    SolarEdgeV2ConnectionError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, mock_storage
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.recorder import Recorder
from homeassistant.components.solaredge.const import CONF_SITE_ID, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.config_entry_oauth2_flow import (
    async_get_config_entry_implementation,
)
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import CLIENT_ID, CLIENT_SECRET, PASSWORD, SITE_ID, TOKEN, USERNAME


@pytest.mark.usefixtures("recorder_mock")
async def test_setup_with_stored_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test stored credentials are available when the entry starts."""
    credentials = {
        "application_credentials": {
            "version": 1,
            "data": {
                "items": [
                    {
                        "id": "solaredge.client_id",
                        "domain": DOMAIN,
                        "auth_domain": DOMAIN,
                        "client_id": CLIENT_ID,
                        "client_secret": CLIENT_SECRET,
                    }
                ]
            },
        }
    }
    mock_config_entry.add_to_hass(hass)
    with (
        mock_storage(credentials),
        patch(
            "homeassistant.components.solaredge.config_entry_oauth2_flow."
            "async_get_config_entry_implementation",
            new=async_get_config_entry_implementation,
        ),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    solaredge_client.site.assert_awaited_once()


@patch(
    "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
    return_value=True,
)
async def test_setup_unload_api_key(
    mock_unload_platforms: AsyncMock,
    recorder_mock: Recorder,
    hass: HomeAssistant,
    solaredge_client: Mock,
) -> None:
    """Test successful setup and unload of a config entry with API key."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SITE_ID: SITE_ID, CONF_TOKEN: TOKEN},
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    # The site fetched during setup is reused by the details sensor.
    solaredge_client.site.assert_awaited_once()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # Unloading should be attempted because sensors were set up.
    mock_unload_platforms.assert_awaited_once()
    assert entry.state is ConfigEntryState.NOT_LOADED


@patch(
    "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
    return_value=True,
)
async def test_setup_unload_web_login(
    mock_unload_platforms: AsyncMock,
    recorder_mock: Recorder,
    hass: HomeAssistant,
    solaredge_web_api: AsyncMock,
) -> None:
    """Test successful setup and unload of a config entry with web login."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SITE_ID: SITE_ID,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    solaredge_web_api.async_get_equipment.assert_awaited_once()
    solaredge_web_api.async_get_energy_data.assert_awaited_once()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # Unloading should NOT be attempted because sensors were not set up.
    mock_unload_platforms.assert_not_called()
    assert entry.state is ConfigEntryState.NOT_LOADED


@patch(
    "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
    return_value=True,
)
async def test_setup_unload_both(
    mock_unload_platforms: AsyncMock,
    recorder_mock: Recorder,
    hass: HomeAssistant,
    solaredge_client: Mock,
    solaredge_web_api: AsyncMock,
) -> None:
    """Test successful setup and unload of a config entry with both auth methods."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SITE_ID: SITE_ID,
            CONF_TOKEN: TOKEN,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    # The site fetched during setup is reused by the details sensor.
    solaredge_client.site.assert_awaited_once()
    solaredge_web_api.async_get_equipment.assert_awaited_once()
    solaredge_web_api.async_get_energy_data.assert_awaited_once()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    mock_unload_platforms.assert_awaited_once()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_api_key_config_not_ready(
    recorder_mock: Recorder, hass: HomeAssistant, solaredge_client: Mock
) -> None:
    """Test for setup failure with API key."""
    solaredge_client.site.side_effect = SolarEdgeV2ConnectionError()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SITE_ID: SITE_ID, CONF_TOKEN: TOKEN},
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_rate_limit_retry_after_is_preserved(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test setup preserves the provider retry delay."""
    solaredge_client.site.side_effect = RateLimitError(120, False)
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.config_entries.async_call_later") as mock_call:
        await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert int(mock_call.call_args.args[1]) == 120


async def test_web_login_config_not_ready(
    recorder_mock: Recorder, hass: HomeAssistant, solaredge_web_api: AsyncMock
) -> None:
    """Test for setup failure with web login."""
    solaredge_web_api.async_get_equipment.side_effect = ClientError()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SITE_ID: SITE_ID,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    ("site_call", "expected_state"),
    [
        ({"side_effect": AuthenticationError()}, ConfigEntryState.SETUP_ERROR),
        ({"side_effect": RateLimitError(None, True)}, ConfigEntryState.SETUP_RETRY),
        (
            {"return_value": Site.from_api({"activationStatus": "Disabled"})},
            ConfigEntryState.SETUP_ERROR,
        ),
    ],
    ids=["unauthorized", "monthly_limit", "site_not_active"],
)
async def test_setup_failure(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    site_call: dict,
    expected_state: ConfigEntryState,
) -> None:
    """Test the setup failure paths in async_setup_entry."""
    solaredge_client.site.configure_mock(**site_call)

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is expected_state


async def test_setup_site_not_active(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test the setup error reason when the site is not active."""
    solaredge_client.site.return_value = Site.from_api({"activationStatus": "Disabled"})

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason == "The SolarEdge site is not active"


async def test_remove_device(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test removing a device is only allowed without monitoring credentials."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, SITE_ID), mock_config_entry.entry_id
    )
    assert device_entry is not None

    client = await hass_ws_client(hass)

    # Cannot remove the device while OAuth monitoring is configured.
    response = await client.remove_device(device_entry.id)
    assert not response["success"]
    assert device_registry.async_get(device_entry.id) is not None

    # After switching to web login only, the device can be removed.
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            CONF_SITE_ID: SITE_ID,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    response = await client.remove_device(device_entry.id)
    assert response["success"]
    assert device_registry.async_get(device_entry.id) is None


async def test_setup_monthly_limit_waits_for_reset(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Without Retry-After, setup retries when the monthly allowance resets."""
    solaredge_client.site.side_effect = RateLimitError(None, True)
    with patch(
        "homeassistant.components.solaredge.seconds_until_month_reset",
        return_value=86400.0,
    ) as reset:
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    reset.assert_called_once()
