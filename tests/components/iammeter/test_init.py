"""Test IamMeter config entry setup."""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from requests import ConnectionError as RequestsConnectionError

from homeassistant.components.iammeter.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import MOCK_DATA


@pytest.mark.parametrize(
    "failure", [RequestsConnectionError(), {**MOCK_DATA, "sn": "replaced"}]
)
async def test_setup_retry(
    hass: HomeAssistant,
    mock_meter: MagicMock,
    mock_config_entry: MockConfigEntry,
    failure: Exception | dict[str, object],
) -> None:
    """Retry when the configured meter cannot be reached."""
    mock_meter.side_effect = [failure]
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_three_phase(
    hass: HomeAssistant,
    mock_meter: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Keep the existing power factor unit and 30 second polling interval."""
    data = {
        "Model": "WEM3080T",
        "sn": "test-meter",
        **{f"PF_{phase}": 0.95 for phase in ("A", "B", "C", "Net")},
    }
    mock_meter.return_value = data
    mock_config_entry.add_to_hass(hass)
    entity = entity_registry.async_get_or_create(
        Platform.SENSOR, DOMAIN, "test-meter_PF_A", suggested_object_id="existing_pf"
    )
    entity_registry.async_update_entity_options(
        entity.entity_id, "sensor", {"unit_of_measurement": "%"}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(entity.entity_id)
    assert state is not None
    assert state.state == "95.0"
    assert state.attributes["unit_of_measurement"] == "%"
    mock_meter.return_value = {**data, "PF_A": 0.75}
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (state := hass.states.get(entity.entity_id)) is not None
    assert state.state == "75.0"
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
