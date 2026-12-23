"""Test the duotecno setup and unload."""

from unittest.mock import patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.duotecno.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession


async def test_unload_disconnects(hass: HomeAssistant) -> None:
    """Test unloading the entry closes the connection to the gateway."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "1.1.1.1", CONF_PORT: 1234, CONF_PASSWORD: "test-password"},
    )
    entry.add_to_hass(hass)

    with (
        patch("duotecno.controller.PyDuotecno.connect"),
        patch("duotecno.controller.PyDuotecno.disconnect") as mock_disconnect,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        mock_disconnect.assert_not_called()

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    mock_disconnect.assert_awaited_once()


async def test_setup_uses_shared_session(hass: HomeAssistant) -> None:
    """Test the library gets Home Assistant's shared aiohttp session."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "1.1.1.1", CONF_PORT: 1234, CONF_PASSWORD: "test-password"},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.duotecno.PyDuotecno", autospec=True
    ) as mock_controller:
        mock_controller.return_value.get_units.return_value = []
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    mock_controller.assert_called_once_with(session=async_get_clientsession(hass))
