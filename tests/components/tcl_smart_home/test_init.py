"""Test the TCL Smart Home integration setup."""

from unittest.mock import AsyncMock, MagicMock, patch

from pytest_homeassistant.common import MockConfigEntry
from tcl_iot_cloud import TCLConnectionError

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setting up and unloading the integration creates climate."""
    assert mock_loaded_entry.state is ConfigEntryState.LOADED
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_loaded_entry.entry_id
    )
    climate = [item for item in entities if item.domain == CLIMATE_DOMAIN]
    assert len(climate) == 1
    assert hass.states.get(climate[0].entity_id) is not None

    assert await hass.config_entries.async_unload(mock_loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_loaded_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_not_ready_on_connection_error(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup retries when the cloud is unreachable."""
    mock_api.async_get_devices = AsyncMock(side_effect=TCLConnectionError("offline"))
    mock_config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.tcl_smart_home.create_api",
            return_value=mock_api,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.async_setup_qr_frontend",
            new_callable=AsyncMock,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.application_secret",
            return_value="test-secret",
        ),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
