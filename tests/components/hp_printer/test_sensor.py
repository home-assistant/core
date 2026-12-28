"""Test the HP Printer sensor platform."""

from collections.abc import Generator
from dataclasses import replace
from datetime import datetime
from unittest.mock import AsyncMock, patch

from aiohpprinter import HpConsumable, HpPrinterData, HpPrinterStatus
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.hp_printer.coordinator import UPDATE_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

STATUS = "sensor.hp_officejet_pro_9020_series_status"
CYAN_LEVEL = "sensor.hp_officejet_pro_9020_series_cyan_level"
PRINTED_PAGES = "sensor.hp_officejet_pro_9020_series_printed_pages"
BLACK_PAGES_REMAINING = "sensor.hp_officejet_pro_9020_series_black_pages_remaining"
BLACK_TANK_LEVEL = "sensor.hp_officejet_pro_9020_series_black_tank_level"


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Only set up the sensor platform."""
    with patch("homeassistant.components.hp_printer.PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_hp_printer")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_sensors_added_when_data_appears(
    hass: HomeAssistant,
    mock_hp_printer: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_data: HpPrinterData,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors are created once the printer first reports their data."""
    mock_hp_printer.update.return_value = HpPrinterData(
        online=True,
        device=replace(mock_data.device, manufactured_at=None),
        status=mock_data.status,
    )
    await setup_integration(hass, mock_config_entry)

    assert [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    ] == [STATUS]

    mock_hp_printer.update.return_value = mock_data
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(CYAN_LEVEL))
    assert state.state == "40.0"
    assert (state := hass.states.get(PRINTED_PAGES))
    assert state.state == "875"
    assert (state := hass.states.get(BLACK_PAGES_REMAINING))
    assert state.state == "550"


@pytest.mark.parametrize(
    "status",
    [
        pytest.param(HpPrinterStatus(device_status="somethingnew"), id="unknown"),
        pytest.param(
            HpPrinterStatus(device_status="unknown"), id="reported_as_unknown"
        ),
        pytest.param(HpPrinterStatus(device_status=None), id="missing"),
        pytest.param(None, id="no_status"),
    ],
)
async def test_status_not_reported(
    hass: HomeAssistant,
    mock_hp_printer: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_data: HpPrinterData,
    status: HpPrinterStatus | None,
) -> None:
    """Test the status sensor is created as unknown without a known status."""
    mock_hp_printer.update.return_value = replace(mock_data, status=status)
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(STATUS))
    assert state.state == STATE_UNKNOWN


async def test_consumable_removed(
    hass: HomeAssistant,
    mock_hp_printer: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_data: HpPrinterData,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a consumable sensor is unavailable while its cartridge is missing."""
    await setup_integration(hass, mock_config_entry)
    assert (state := hass.states.get(CYAN_LEVEL))
    assert state.state == "40.0"

    mock_hp_printer.update.return_value = replace(
        mock_data,
        consumables={
            consumable_id: consumable
            for consumable_id, consumable in mock_data.consumables.items()
            if consumable_id != "C"
        },
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(CYAN_LEVEL))
    assert state.state == STATE_UNAVAILABLE

    mock_hp_printer.update.return_value = mock_data
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(CYAN_LEVEL))
    assert state.state == "40.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ink_tank(
    hass: HomeAssistant,
    mock_hp_printer: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_data: HpPrinterData,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an ink tank gets only a level sensor, named apart from its cartridge."""
    mock_hp_printer.update.return_value = replace(
        mock_data,
        consumables={
            "K": HpConsumable(
                consumable_id="K",
                brand="HP",
                station="2",
                manufactured_at=datetime(2026, 7, 1),
            ),
            "K_tank": HpConsumable(
                consumable_id="K_tank",
                state="ok",
                station="3",
                percentage_level_remaining=100.0,
                estimated_pages_remaining=6000,
            ),
        },
    )
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(BLACK_TANK_LEVEL))
    assert state.state == "100.0"
    assert state.name == "HP OfficeJet Pro 9020 series Black tank level"
    assert {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.unique_id.startswith(f"{mock_config_entry.unique_id}_K")
    } == {
        f"{mock_config_entry.unique_id}_K_manufacturing_date",
        f"{mock_config_entry.unique_id}_K_tank_level",
    }
