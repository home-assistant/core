"""Tests for the Open ERZ sensor."""

from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.openerz.const import DOMAIN
from homeassistant.components.openerz.coordinator import SCAN_INTERVAL
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from .conftest import NEXT_PICKUP, set_api_failure


async def test_sensor_state(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_openerz_connector: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensor shows the next pickup date."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.paper_8001")
    assert state is not None
    assert state.state == NEXT_PICKUP
    assert state.name == "Paper 8001"
    entity_entry = entity_registry.async_get("sensor.paper_8001")
    assert entity_entry is not None
    assert entity_entry.unique_id == mock_config_entry.entry_id
    device = device_registry.async_get(entity_entry.device_id)
    assert device is not None
    assert device.name == "Paper 8001"
    assert device.entry_type is dr.DeviceEntryType.SERVICE
    mock_openerz_connector.assert_called_once_with(8001, "paper")
    mock_openerz_connector.return_value.find_next_pickup.assert_called_once_with(
        day_offset=365
    )


@pytest.mark.parametrize("failure", ["connection_error", "http_error", "invalid_json"])
async def test_sensor_unavailable_when_api_unreachable(
    hass: HomeAssistant,
    mock_openerz_connector: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    failure: str,
) -> None:
    """Test the sensor is unavailable during an outage and recovers after it."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    connector = mock_openerz_connector.return_value

    set_api_failure(mock_openerz_connector, failure)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.paper_8001").state == STATE_UNAVAILABLE

    set_api_failure(mock_openerz_connector, None)
    connector.find_next_pickup.return_value = "2026-12-23"
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.paper_8001").state == "2026-12-23"
    # Every update uses a new connector, so no response is reused
    assert mock_openerz_connector.call_count == 3


@pytest.mark.parametrize(
    ("yaml_config", "entity_id", "title"),
    [
        (
            {"name": "test_name", "zip": 1234, "waste_type": "glass"},
            "sensor.test_name",
            "test_name",
        ),
        # Without a name, the YAML sensor was sensor.unnamed_device
        ({"zip": 8001}, "sensor.waste_8001", "Waste 8001"),
    ],
)
async def test_yaml_import(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_openerz_connector: MagicMock,
    yaml_config: dict[str, str | int],
    entity_id: str,
    title: str,
) -> None:
    """Test the YAML platform is imported into a config entry."""
    assert await async_setup_component(
        hass, SENSOR_DOMAIN, {SENSOR_DOMAIN: {"platform": DOMAIN, **yaml_config}}
    )
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].title == title

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == NEXT_PICKUP

    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )


async def test_yaml_import_same_zip_and_type(
    hass: HomeAssistant, mock_openerz_connector: MagicMock
) -> None:
    """Test named YAML sensors with the same postcode and waste type are all kept."""
    yaml_config = {
        SENSOR_DOMAIN: [
            {"platform": DOMAIN, "name": "A", "zip": 8001, "waste_type": "paper"},
            {"platform": DOMAIN, "name": "B", "zip": 8001, "waste_type": "paper"},
        ]
    }
    assert await async_setup_component(hass, SENSOR_DOMAIN, yaml_config)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert sorted(entry.unique_id for entry in entries) == [
        "8001_paper_A",
        "8001_paper_B",
    ]
    assert hass.states.get("sensor.a").state == NEXT_PICKUP
    assert hass.states.get("sensor.b").state == NEXT_PICKUP

    # Importing the same YAML again, as on every restart, adds nothing
    for platform_config in yaml_config[SENSOR_DOMAIN]:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=platform_config
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2
