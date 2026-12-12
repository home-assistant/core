"""Sensor tests for the Dremel 3D Printer integration."""

from datetime import datetime
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import UTC


@pytest.mark.usefixtures("connection", "entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test we get sensor data."""
    freezer.move_to(datetime(2023, 5, 31, 13, 30, tzinfo=UTC))
    with patch(
        "homeassistant.components.dremel_3d_printer.PLATFORMS",
        [Platform.SENSOR],
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)
