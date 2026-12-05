"""Tests for the SolarEdge integration."""

from unittest.mock import AsyncMock, Mock, patch

from aiohttp import ClientError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.recorder import Recorder
from homeassistant.components.solaredge import async_remove_config_entry_device
from homeassistant.components.solaredge.const import CONF_SITE_ID, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import API_KEY, PASSWORD, SITE_ID, USERNAME


@pytest.mark.parametrize(
    "web_login",
    [
        pytest.param({}, id="api_key"),
        pytest.param({CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}, id="both"),
    ],
)
async def test_api_key_entry_starts_reauth(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    solaredge_web_api: AsyncMock,
    web_login: dict[str, str],
) -> None:
    """An entry still on a retired API key asks the user to sign in."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SITE_ID: SITE_ID, CONF_API_KEY: API_KEY, **web_login},
    )
    await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == (
        "SolarEdge no longer accepts API keys. "
        "Sign in to SolarEdge to keep using this site"
    )
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
    solaredge_web_api.async_get_equipment.assert_not_awaited()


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


async def test_remove_device(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_config_entry_web_login: MockConfigEntry,
    solaredge_web_api: AsyncMock,
) -> None:
    """Devices of a loaded entry can be removed."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry_web_login)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry_web_login.entry_id,
        identifiers={(DOMAIN, SITE_ID)},
    )

    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)
    assert response["success"]
    assert device_registry.async_get(device_entry.id) is None


async def test_remove_device_v2(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """The site and active batteries cannot be removed; stale devices can."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "123", "api_version": 2})
    entry.add_to_hass(hass)
    coordinator = Mock(
        state={"inventory": {"batteries": [{"serialNumber": "B1", "active": True}]}}
    )
    entry.runtime_data = {"v2_coordinator": coordinator}

    def device(identifier: str) -> dr.DeviceEntry:
        return device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, identifier)}
        )

    assert not await async_remove_config_entry_device(hass, entry, device("123"))
    assert not await async_remove_config_entry_device(hass, entry, device("123_B1"))
    assert await async_remove_config_entry_device(hass, entry, device("123_OLD"))


async def test_remove_device_v2_unloaded(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """An unloaded entry still protects its site device without failing."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "123", "api_version": 2})
    entry.add_to_hass(hass)

    def device(identifier: str) -> dr.DeviceEntry:
        return device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, identifier)}
        )

    assert not await async_remove_config_entry_device(hass, entry, device("123"))
    assert await async_remove_config_entry_device(hass, entry, device("123_OLD"))
