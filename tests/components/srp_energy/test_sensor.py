"""Tests for the srp_energy sensor platform."""

from unittest.mock import patch

from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from requests.models import HTTPError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.recorder import Recorder
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


async def test_loading_sensors(
    recorder_mock: Recorder, hass: HomeAssistant, init_integration
) -> None:
    """Test the srp energy sensors."""
    # Validate the Config Entry was initialized
    assert init_integration.state is ConfigEntryState.LOADED

    # Check sensors were loaded
    assert len(hass.states.async_all()) == 1


async def test_srp_entity(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    init_integration: MockConfigEntry,
) -> None:
    """Test the SrpEntity."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


async def test_srp_entity_update_failed(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the SrpEntity."""

    with patch(
        "homeassistant.components.srp_energy.SrpEnergyClient", autospec=True
    ) as srp_energy_mock:
        client = srp_energy_mock.return_value
        client.validate.return_value = True
        client.usage.side_effect = HTTPError
        mock_config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    usage_state = hass.states.get("sensor.srp_energy_mock_title_energy_usage")
    assert usage_state is None


async def test_srp_entity_timeout(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the SrpEntity timing out."""

    with (
        patch(
            "homeassistant.components.srp_energy.SrpEnergyClient", autospec=True
        ) as srp_energy_mock,
        patch("homeassistant.components.srp_energy.coordinator.TIMEOUT", 0),
    ):
        client = srp_energy_mock.return_value
        client.validate.return_value = True
        client.usage = lambda _, __, ___: None
        mock_config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    usage_state = hass.states.get("sensor.srp_energy_mock_title_energy_usage")
    assert usage_state is None
