"""Test the SmartTub switch platform."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Limit the loaded platforms to switch."""
    with patch("homeassistant.components.smarttub.PLATFORMS", [Platform.SWITCH]):
        yield


async def test_pump_state(
    setup_entry,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
) -> None:
    """Test pump entity initial state."""
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("pump_id", "entity_suffix"),
    [
        ("CP", "circulation_pump"),
        ("P1", "jet_p1"),
        ("P2", "jet_p2"),
    ],
)
async def test_pump_toggle(
    spa, setup_entry, hass: HomeAssistant, pump_id, entity_suffix
) -> None:
    """Test toggling a pump."""
    status = await spa.get_status_full()
    pump = next(pump for pump in status.pumps if pump.id == pump_id)
    entity_id = f"switch.{spa.brand}_{spa.model}_{entity_suffix}"

    await hass.services.async_call(
        "switch", "toggle", {"entity_id": entity_id}, blocking=True
    )
    pump.toggle.assert_called()


@pytest.mark.parametrize(
    ("pump_id", "entity_suffix"),
    [
        ("CP", "circulation_pump"),
        ("P1", "jet_p1"),
    ],
)
async def test_pump_turn_on(
    spa, setup_entry, hass: HomeAssistant, pump_id, entity_suffix
) -> None:
    """Test turning on an off pump toggles it."""
    status = await spa.get_status_full()
    pump = next(pump for pump in status.pumps if pump.id == pump_id)
    entity_id = f"switch.{spa.brand}_{spa.model}_{entity_suffix}"

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    pump.toggle.assert_called()


async def test_pump_turn_off(spa, setup_entry, hass: HomeAssistant) -> None:
    """Test turning off an on pump toggles it."""
    status = await spa.get_status_full()
    pump = next(pump for pump in status.pumps if pump.id == "P2")
    entity_id = f"switch.{spa.brand}_{spa.model}_jet_p2"

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    pump.toggle.assert_called()
