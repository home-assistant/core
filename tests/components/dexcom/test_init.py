"""Test the Dexcom config flow."""

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pydexcom import Region
from pydexcom.errors import AccountError, SessionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components import dexcom as dexcom_integration
from homeassistant.components.dexcom.const import CONF_ACCOUNT_ID, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant

from . import CONFIG, TEST_ACCOUNT_ID, init_integration


async def test_setup_entry_account_error(hass: HomeAssistant) -> None:
    """Test entry setup failed due to account error starts reauth."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="test_username",
        unique_id="test_username",
        data=CONFIG,
        options=None,
    )
    with patch(
        "homeassistant.components.dexcom.Dexcom",
        side_effect=AccountError,
    ):
        entry.add_to_hass(hass)
        result = await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert result is False
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert (
        entry.reason
        == "Failed to log in to Dexcom, the account credentials are invalid"
    )
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


async def test_setup_entry_session_error(hass: HomeAssistant) -> None:
    """Test entry setup failed due to session error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="test_username",
        unique_id="test_username",
        data=CONFIG,
        options=None,
    )
    with patch(
        "homeassistant.components.dexcom.Dexcom",
        side_effect=SessionError,
    ):
        entry.add_to_hass(hass)
        result = await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert result is False


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test successful unload of entry."""
    entry = await init_integration(hass)

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


async def test_update_account_error_starts_reauth(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test an account error during a data update starts reauth."""
    entry = await init_integration(hass)

    with patch(
        "homeassistant.components.dexcom.Dexcom.get_current_glucose_reading",
        side_effect=AccountError,
    ):
        freezer.tick(timedelta(seconds=180))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


async def test_setup_entry_stores_account_id(hass: HomeAssistant) -> None:
    """Test setup stores the account ID returned by the username login."""
    entry = await init_integration(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == CONFIG | {CONF_ACCOUNT_ID: TEST_ACCOUNT_ID}


@pytest.mark.usefixtures("mock_dexcom")
async def test_setup_entry_with_account_id(hass: HomeAssistant) -> None:
    """Test setup logs in by the stored account ID instead of the username."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="test_username",
        unique_id="test_username",
        data=CONFIG | {CONF_ACCOUNT_ID: TEST_ACCOUNT_ID},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    dexcom_integration.Dexcom.assert_called_once_with(
        account_id=TEST_ACCOUNT_ID,
        username=None,
        password=CONFIG[CONF_PASSWORD],
        region=Region.US,
    )
