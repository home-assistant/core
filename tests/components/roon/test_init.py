"""Tests for the Roon integration setup."""

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.roon.const import CONF_ROON_ID, CONF_ROON_NAME, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant


async def test_setup_failed(hass: HomeAssistant) -> None:
    """Test setup fails when the Roon server can't be set up."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "1.1.1.1", CONF_ROON_NAME: "Roon Core"},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.roon.RoonServer.async_setup", return_value=False
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == "Failed to set up the Roon server Roon Core"


@pytest.mark.parametrize(
    "discovery",
    [
        {"return_value": (None, None)},
        {"side_effect": OSError("Network is unreachable")},
    ],
)
async def test_setup_retried_until_server_is_discovered(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, discovery: dict
) -> None:
    """Test setup is retried when discovery doesn't find the server yet."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: None,
            CONF_PORT: None,
            CONF_API_KEY: "token",
            CONF_ROON_ID: "core_id",
            CONF_ROON_NAME: "Roon Core",
        },
    )
    entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.roon.server.RoonDiscovery") as mock_discovery,
        patch("homeassistant.components.roon.server.RoonApi") as mock_api,
        patch("homeassistant.components.roon.server.RoonServer.async_do_loop"),
    ):
        mock_api.return_value.zones = {}
        mock_discovery.return_value.first.configure_mock(**discovery)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert entry.reason == "The Roon server was not found on the network"
        mock_discovery.return_value.stop.assert_called_once()
        mock_api.assert_not_called()

        mock_discovery.return_value.first.configure_mock(
            return_value=("1.1.1.1", 9330), side_effect=None
        )
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert entry.state is ConfigEntryState.LOADED

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
