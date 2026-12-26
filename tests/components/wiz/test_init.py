"""Tests for wiz integration."""

import datetime as dt
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.wiz.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    EVENT_HOMEASSISTANT_STOP,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.dt import utcnow

from . import (
    FAKE_IP,
    FAKE_MAC,
    FAKE_SOCKET,
    _mocked_wizlight,
    _patch_discovery,
    _patch_wizlight,
    async_setup_integration,
)


async def test_setup_empty_dns_result(hass: HomeAssistant) -> None:
    """Retry setup when the configured hostname has no addresses."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=FAKE_MAC, data={CONF_HOST: "bulb.local"}
    )
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.wiz.discovery.find_wizlights", return_value=[]),
        patch(
            "homeassistant.helpers.aiohttp_client.HomeAssistantTCPConnector.async_resolve_host",
            return_value=[],
        ),
        patch("homeassistant.components.wiz.wizlight") as create,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    create.assert_not_called()


@pytest.mark.parametrize("new_address", ["192.0.2.42", "2001:db8::1"])
async def test_hostname_address_change(hass: HomeAssistant, new_address: str) -> None:
    """Prefer IPv4 initially and reload with the only address left after a failure."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=FAKE_MAC, data={CONF_HOST: "bulb.local"}
    )
    entry.add_to_hass(hass)
    bulb = _mocked_wizlight(None, None, FAKE_SOCKET)
    bulb.ip = FAKE_IP
    replacement = _mocked_wizlight(None, None, FAKE_SOCKET)
    with (
        _patch_discovery(),
        patch(
            "homeassistant.helpers.aiohttp_client.HomeAssistantTCPConnector.async_resolve_host",
            return_value=[{"host": "2001:db8::1"}, {"host": FAKE_IP}],
        ) as resolve,
        patch(
            "homeassistant.components.wiz.wizlight", side_effect=[bulb, replacement]
        ) as create,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        create.assert_called_once_with(FAKE_IP)
        bulb.updateState.side_effect = OSError
        resolve.side_effect = OSError
        async_fire_time_changed(hass, utcnow() + dt.timedelta(seconds=16))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert resolve.await_count == 2
        create.assert_called_once_with(FAKE_IP)
        resolve.side_effect = None
        resolve.return_value = [{"host": new_address}]
        async_fire_time_changed(hass, utcnow() + dt.timedelta(seconds=32))
        await hass.async_block_till_done(wait_background_tasks=True)
        create.assert_called_with(new_address)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_HOST] == "bulb.local"


async def test_setup_retry(hass: HomeAssistant) -> None:
    """Test setup is retried on error."""
    bulb = _mocked_wizlight(None, None, FAKE_SOCKET)
    bulb.getMac = AsyncMock(side_effect=OSError)
    _, entry = await async_setup_integration(hass, wizlight=bulb)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    bulb.getMac = AsyncMock(return_value=FAKE_MAC)

    with _patch_discovery(), _patch_wizlight(device=bulb):
        await hass.async_block_till_done(wait_background_tasks=True)
        async_fire_time_changed(hass, utcnow() + dt.timedelta(minutes=15))
        await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED


async def test_cleanup_on_shutdown(hass: HomeAssistant) -> None:
    """Test the socket is cleaned up on shutdown."""
    bulb = _mocked_wizlight(None, None, FAKE_SOCKET)
    _, entry = await async_setup_integration(hass, wizlight=bulb)
    assert entry.state is ConfigEntryState.LOADED
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done(wait_background_tasks=True)
    bulb.async_close.assert_called_once()


async def test_cleanup_on_failed_first_update(hass: HomeAssistant) -> None:
    """Test the socket is cleaned up on failed first update."""
    bulb = _mocked_wizlight(None, None, FAKE_SOCKET)
    bulb.updateState = AsyncMock(side_effect=OSError)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=FAKE_MAC,
        data={CONF_HOST: FAKE_IP},
    )
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.wiz.discovery.find_wizlights", return_value=[]),
        _patch_wizlight(device=bulb),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    bulb.async_close.assert_called_once()


async def test_wrong_device_now_has_our_ip(hass: HomeAssistant) -> None:
    """Test setup is retried when the wrong device is found."""
    bulb = _mocked_wizlight(None, None, FAKE_SOCKET)
    bulb.mac = "dddddddddddd"
    _, entry = await async_setup_integration(hass, wizlight=bulb)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    # Each retry creates a new bulb, so every attempt must close its socket
    assert bulb.async_close.call_count == bulb.getMac.call_count

    with _patch_wizlight():
        await hass.async_block_till_done(wait_background_tasks=True)


async def test_reload_on_title_change(hass: HomeAssistant) -> None:
    """Test the integration gets reloaded when the title is updated."""
    bulb = _mocked_wizlight(None, None, FAKE_SOCKET)
    _, entry = await async_setup_integration(hass, wizlight=bulb)
    assert entry.state is ConfigEntryState.LOADED
    await hass.async_block_till_done(wait_background_tasks=True)

    with _patch_discovery(), _patch_wizlight(device=bulb):
        hass.config_entries.async_update_entry(entry, title="Shop Switch")
        assert entry.title == "Shop Switch"
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        hass.states.get("switch.mock_title").attributes[
            EntityStateAttribute.FRIENDLY_NAME
        ]
        == "Shop Switch"
    )
