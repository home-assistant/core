"""Test the Dexcom config flow."""

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pydexcom.errors import AccountError, SessionError
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.dexcom.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant

from . import CONFIG, TEST_ACCOUNT_ID, TEST_SESSION_ID, init_integration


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
    """Test a persistent account error during data updates starts reauth."""
    entry = await init_integration(hass)

    with patch(
        "homeassistant.components.dexcom.Dexcom.get_current_glucose_reading",
        side_effect=AccountError,
    ):
        for _ in range(2):
            freezer.tick(timedelta(seconds=180))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            # A single rejection can be transient, keep polling
            assert not hass.config_entries.flow.async_progress()
            assert not entry.runtime_data.last_update_success

        freezer.tick(timedelta(seconds=180))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


async def test_update_transient_account_error_recovers(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a successful update resets the account error count."""
    entry = await init_integration(hass)

    for side_effect in (AccountError, AccountError, None, AccountError, AccountError):
        with patch(
            "homeassistant.components.dexcom.Dexcom.get_current_glucose_reading",
            side_effect=side_effect,
            return_value=None,
        ):
            freezer.tick(timedelta(seconds=180))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

    assert not hass.config_entries.flow.async_progress()
    assert entry.state is ConfigEntryState.LOADED


async def test_update_account_errors_must_be_consecutive(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a different error resets the account error count."""
    entry = await init_integration(hass)

    for side_effect in (
        AccountError,
        AccountError,
        SessionError,
        AccountError,
        AccountError,
        TimeoutError,
        AccountError,
        AccountError,
    ):
        with patch(
            "homeassistant.components.dexcom.Dexcom.get_current_glucose_reading",
            side_effect=side_effect,
        ) as mock_reading:
            freezer.tick(timedelta(seconds=180))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            mock_reading.assert_called_once()

    assert not hass.config_entries.flow.async_progress()
    assert entry.state is ConfigEntryState.LOADED


async def test_setup_account_error_on_first_read_starts_reauth(
    hass: HomeAssistant,
) -> None:
    """Test an account error on the first data read starts reauth."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="test_username", unique_id="test_username", data=CONFIG
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dexcom.Dexcom.get_current_glucose_reading",
            side_effect=AccountError,
        ),
        patch(
            "homeassistant.components.dexcom.Dexcom._get_account_id",
            return_value=TEST_ACCOUNT_ID,
        ),
        patch(
            "homeassistant.components.dexcom.Dexcom._get_session_id",
            return_value=TEST_SESSION_ID,
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
