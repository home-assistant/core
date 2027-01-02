"""Test the Control4 integration setup."""

import logging
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pyControl4.error_handling import (
    BadCredentials,
    BadToken,
    C4CorruptResponse,
    C4Exception,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.control4.const import DOMAIN
from homeassistant.components.control4.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms which should be loaded during the test."""
    return [Platform.CLIMATE, Platform.COVER, Platform.LIGHT, Platform.MEDIA_PLAYER]


async def test_setup_bad_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_account: MagicMock,
) -> None:
    """Test setup fails with invalid credentials and starts a reauth flow."""
    mock_c4_account.get_account_bearer_token.side_effect = BadCredentials(
        "Invalid credentials"
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason == (
        "Error authenticating with the Control4 account API, incorrect username or"
        " password"
    )
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


@pytest.mark.usefixtures("mock_climate_update_variables")
async def test_bad_credentials_on_token_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_account: MagicMock,
    mock_c4_director: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a reauth flow starts when the login for a new token is rejected."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    mock_c4_director.get_all_item_variable_value.side_effect = BadToken("Expired")
    mock_c4_account.get_account_bearer_token.side_effect = BadCredentials(
        "Invalid credentials"
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.usefixtures("mock_c4_account")
@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(C4Exception("director unavailable"), id="api_error"),
        pytest.param(TimeoutError(), id="timeout"),
        pytest.param(
            C4CorruptResponse("Could not parse JSON response"), id="corrupt_response"
        ),
    ],
)
async def test_setup_retries_when_first_poll_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_director: MagicMock,
    exception: Exception,
) -> None:
    """Test setup is retried when the director does not answer the first poll."""
    mock_c4_director.get_all_item_variable_value.side_effect = exception

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.async_all() == []


@pytest.mark.usefixtures("mock_c4_account")
async def test_corrupt_response_body_not_logged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_director: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the body of an unparsable response stays out of the log.

    Only the opt-in debug traceback still carries the original exception.
    """
    mock_c4_director.get_all_item_variable_value.side_effect = C4CorruptResponse(
        "Could not parse JSON response (Expecting value): <html>secret-body</html>"
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert "Could not parse the response from the Control4 director" in caplog.text
    logged = [
        record
        for record in caplog.records
        if record.levelno >= logging.INFO and record.name.startswith("homeassistant")
    ]
    assert not any("secret-body" in record.getMessage() for record in logged)
    assert not any(record.exc_info for record in logged)


@pytest.mark.usefixtures("mock_c4_account", "mock_room_variables")
async def test_setup_when_only_rooms_have_variables(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup succeeds when no item has the climate, cover or light variables."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.async_entity_ids() == ["media_player.living_room"]


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("platform", "old_unique_id", "new_unique_id"),
    [
        (Platform.LIGHT, "345", "control4_model_00AA00AA00AA_345"),
        (
            Platform.SENSOR,
            "control4_model_00AA00AA00AA_123_temperature",
            "control4_model_00AA00AA00AA_123_temperature",
        ),
    ],
)
async def test_migrate_unique_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    platform: Platform,
    old_unique_id: str,
    new_unique_id: str,
) -> None:
    """Test the controller ID is added to unique IDs and customizations are kept."""
    mock_config_entry.add_to_hass(hass)
    entity = entity_registry.async_get_or_create(
        platform, DOMAIN, old_unique_id, config_entry=mock_config_entry
    )
    entity_registry.async_update_entity(entity.entity_id, name="My name")

    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.minor_version == 2
    entity_entry = entity_registry.async_get(entity.entity_id)
    assert entity_entry.unique_id == new_unique_id
    assert entity_entry.name == "My name"
