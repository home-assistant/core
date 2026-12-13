"""Tests for Bosch Alarm firmware update entities."""

from collections.abc import AsyncGenerator
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from bosch_alarm_mode2.firmware import FirmwareCatalogError
from bosch_alarm_mode2.panel import NetworkModule
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.update import UpdateEntityStateAttribute
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import call_observable, setup_integration

PANEL_ENTITY_ID = "update.bosch_solution_3000_firmware"
MODULE_ENTITY_ID = "update.bosch_solution_3000_network_module_1_firmware"


@pytest.fixture(autouse=True)
async def platforms() -> AsyncGenerator[None]:
    """Return the platforms to be loaded for this test."""
    with patch("homeassistant.components.bosch_alarm.PLATFORMS", [Platform.UPDATE]):
        yield


@pytest.mark.parametrize("model", ["solution_3000", "b5512"])
async def test_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the update entities."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("model", ["amax_3000"])
async def test_no_catalog_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test panels the firmware catalog does not cover get no update entities."""
    await setup_integration(hass, mock_config_entry)

    assert not er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_catalog_unavailable(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_fetch_catalog: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the update entities follow the availability of the firmware catalog."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_ON

    mock_fetch_catalog.side_effect = FirmwareCatalogError
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get(MODULE_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_fetch_catalog.side_effect = None
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_installed_version_after_reconnect(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the installed versions refresh when the panel reconnects after an update."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(MODULE_ENTITY_ID).state == STATE_ON

    mock_panel.application_version = "v2.1.3"
    mock_panel.network_modules = [NetworkModule(1, 0x3BC45B194AFB, "v3.15.232")]
    await call_observable(hass, mock_panel.connection_status_observer)

    panel_state = hass.states.get(PANEL_ENTITY_ID)
    assert (
        panel_state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v2.1.3"
    )
    module_state = hass.states.get(MODULE_ENTITY_ID)
    assert (
        module_state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == "v3.15.232"
    )
    assert module_state.state == STATE_OFF
