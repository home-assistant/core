"""Tests for the De Lijn integration setup."""

from types import MappingProxyType

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.delijn.const import (
    CONF_NUMBER_OF_DEPARTURES,
    CONF_STOP_NUMBER,
    SUBENTRY_TYPE_STOP,
)
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
)
from homeassistant.core import HomeAssistant

from .conftest import OTHER_STOP

ENTITY_ID = "sensor.brugsepoort_begijnhoflaan_gent"
OTHER_ENTITY_ID = "sensor.rabot"


@pytest.mark.usefixtures("mock_client")
async def test_setup_and_unload(
    hass: HomeAssistant, mock_config_entry_with_stop: MockConfigEntry
) -> None:
    """Test setting up and unloading an entry."""
    mock_config_entry_with_stop.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry_with_stop.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry_with_stop.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is not None

    await hass.config_entries.async_unload(mock_config_entry_with_stop.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry_with_stop.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("mock_client")
async def test_reload_when_subentry_added(
    hass: HomeAssistant, mock_config_entry_with_stop: MockConfigEntry
) -> None:
    """Test the entry reloads and the new stop appears when a subentry is added."""
    mock_config_entry_with_stop.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry_with_stop.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(OTHER_ENTITY_ID) is None

    hass.config_entries.async_add_subentry(
        mock_config_entry_with_stop,
        ConfigSubentry(
            data=MappingProxyType(
                {
                    CONF_STOP_NUMBER: OTHER_STOP.number,
                    CONF_NUMBER_OF_DEPARTURES: 3,
                }
            ),
            subentry_type=SUBENTRY_TYPE_STOP,
            title=OTHER_STOP.name,
            unique_id=OTHER_STOP.number,
        ),
    )
    await hass.async_block_till_done()

    assert mock_config_entry_with_stop.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is not None
    assert hass.states.get(OTHER_ENTITY_ID) is not None


@pytest.mark.usefixtures("mock_client")
async def test_reload_when_subentry_removed(
    hass: HomeAssistant,
    mock_config_entry_with_stop: MockConfigEntry,
    stop_subentry_data: ConfigSubentryData,
) -> None:
    """Test the stop sensor is removed when its subentry is removed."""
    mock_config_entry_with_stop.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry_with_stop.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) is not None

    hass.config_entries.async_remove_subentry(
        mock_config_entry_with_stop, stop_subentry_data["subentry_id"]
    )
    await hass.async_block_till_done()

    assert mock_config_entry_with_stop.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is None
