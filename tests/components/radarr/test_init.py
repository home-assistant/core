"""Test Radarr integration."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.radarr.const import DEFAULT_NAME, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import (
    CONF_DATA,
    create_entry,
    mock_calendar,
    mock_connection,
    mock_connection_invalid_auth,
    setup_integration,
)


@pytest.mark.freeze_time("2021-12-03 00:00:00+00:00")
async def test_setup(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test unload."""
    entry = await setup_integration(hass, aioclient_mock)
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


async def test_async_setup_entry_not_ready(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test that it throws ConfigEntryNotReady when exception occurs during setup."""
    entry = await setup_integration(hass, aioclient_mock, connection_error=True)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.data.get(DOMAIN)


async def test_async_setup_entry_auth_failed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test that it throws ConfigEntryAuthFailed when authentication fails."""
    entry = create_entry(hass)
    mock_connection_invalid_auth(aioclient_mock)
    await hass.config_entries.async_setup(entry.entry_id)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not hass.data.get(DOMAIN)


@pytest.mark.freeze_time("2021-12-03 00:00:00+00:00")
@pytest.mark.parametrize(
    ("entry_url", "request_url"),
    [
        pytest.param("http://media-pc:7878/", "http://media-pc:7878", id="hyphen"),
        pytest.param(
            "https://radarr-se.example.com:8443/radarr/",
            "https://radarr-se.example.com:8443/radarr",
            id="hyphen_with_path",
        ),
        pytest.param("http://[fd00::1]:7878/", "http://[fd00::1]:7878", id="ipv6"),
        pytest.param(
            "http://user:pass@radarr.local:8080/",
            "http://user:pass@radarr.local:8080",
            id="credentials",
        ),
        pytest.param(
            "http://192.168.1.189", "http://192.168.1.189:7878", id="without_port"
        ),
        pytest.param(
            "http://user:pass@radarr.local",
            "http://user:pass@radarr.local",
            id="credentials_without_port",
        ),
    ],
)
async def test_setup_url(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    entry_url: str,
    request_url: str,
) -> None:
    """Test requests and the device link use the configured URL."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONF_DATA | {CONF_URL: entry_url})
    entry.add_to_hass(hass)
    mock_connection(aioclient_mock, url=request_url)
    mock_calendar(aioclient_mock, url=request_url)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )
    assert device.configuration_url == entry_url
    assert {
        str(call[1]).partition("/api/")[0] for call in aioclient_mock.mock_calls
    } == {request_url}


@pytest.mark.freeze_time("2021-12-03 00:00:00+00:00")
async def test_device_info(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test device info."""
    entry = await setup_integration(hass, aioclient_mock)
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )

    assert device.configuration_url == "http://192.168.1.189:7887/test"
    assert device.identifiers == {(DOMAIN, entry.entry_id)}
    assert device.manufacturer == DEFAULT_NAME
    assert device.name == "Mock Title"
    assert device.sw_version == "10.0.0.34882"
