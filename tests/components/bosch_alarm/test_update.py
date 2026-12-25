"""Tests for Bosch Alarm firmware update entities."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from bosch_alarm_mode2.firmware import FirmwareCatalog, FirmwareCatalogError
from bosch_alarm_mode2.panel import NetworkModule
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.bosch_alarm.const import DOMAIN
from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateEntityStateAttribute,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from . import call_observable, setup_integration

PANEL_ENTITY_ID = "update.bosch_solution_3000_firmware"
MODULE_ENTITY_ID = "update.bosch_solution_3000_network_module_1_firmware"


@pytest.fixture(autouse=True)
async def platforms() -> AsyncGenerator[None]:
    """Return the platforms to be loaded for this test."""
    with patch("homeassistant.components.bosch_alarm.PLATFORMS", [Platform.UPDATE]):
        yield


@pytest.mark.parametrize("model", ["solution_3000", "amax_3000", "b5512"])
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
    freezer.tick(timedelta(hours=1))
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

    mock_panel.firmware_version = "v2.1.3"
    mock_panel.network_modules = [
        NetworkModule(1, 0x3BC45B194AFB, "v2.0.0", "v3.16.202")
    ]
    await call_observable(hass, mock_panel.connection_status_observer)

    panel_state = hass.states.get(PANEL_ENTITY_ID)
    assert (
        panel_state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v2.1.3"
    )
    module_state = hass.states.get(MODULE_ENTITY_ID)
    assert (
        module_state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == "v3.16.202"
    )
    assert module_state.state == STATE_OFF


@pytest.mark.parametrize("model", ["solution_3000"])
@pytest.mark.parametrize(
    "network_modules",
    [[NetworkModule(1, 0x3BC45B194AFB, "v3.0.0", "v0.9.16")]],
)
async def test_b428_m_firmware(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a module with B428-M hardware gets the B428-M firmware."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(MODULE_ENTITY_ID)
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.0.0"


@pytest.mark.parametrize("model", ["solution_3000"])
@pytest.mark.parametrize(
    "network_modules",
    [[NetworkModule(1, 0x3BC45B194AFB, "v4.0.0", "v1.0.0")]],
)
async def test_unknown_network_module(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a module with unknown hardware gets no update entity."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(PANEL_ENTITY_ID)
    assert hass.states.get(MODULE_ENTITY_ID) is None


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_slow_catalog_fetch(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_fetch_catalog: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a pending catalog fetch is shared, blocks no panel and survives a reload."""
    second_entry = MockConfigEntry(
        domain=DOMAIN, unique_id="second_panel", data=mock_config_entry.data
    )
    second_entry.add_to_hass(hass)
    catalog = mock_fetch_catalog.return_value
    fetch_done = asyncio.Event()

    async def slow_fetch(*args: object) -> FirmwareCatalog:
        await fetch_done.wait()
        return catalog

    mock_fetch_catalog.side_effect = slow_fetch
    async with asyncio.timeout(5):
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert second_entry.state is ConfigEntryState.LOADED
    assert [state.state for state in hass.states.async_all(UPDATE_DOMAIN)] == [
        STATE_UNAVAILABLE
    ] * 4

    async with asyncio.timeout(5):
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    fetch_done.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_fetch_catalog.call_count == 1
    assert [state.state for state in hass.states.async_all(UPDATE_DOMAIN)] == [
        STATE_ON
    ] * 4


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_network_module_replaced(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a module replaced at the same index gets its own firmware and details."""
    await setup_integration(hass, mock_config_entry)

    mock_panel.network_modules = [NetworkModule(1, 0x2D1A5B194C02, "v3.0.0", "v0.9.16")]
    await call_observable(hass, mock_panel.connection_status_observer)

    state = hass.states.get(MODULE_ENTITY_ID)
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v0.9.16"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.0.0"
    device = device_registry.async_get(
        entity_registry.async_get(MODULE_ENTITY_ID).device_id
    )
    assert device.serial_number == str(0x2D1A5B194C02)
    assert device.hw_version == "v3.0.0"


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_first_catalog_fetch_failed(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_fetch_catalog: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed first catalog fetch is retried within the hour."""
    mock_fetch_catalog.side_effect = FirmwareCatalogError
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_fetch_catalog.side_effect = None
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_malformed_catalog_entry(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_fetch_catalog: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a malformed catalog entry leaves the latest version unknown."""
    mock_fetch_catalog.return_value = FirmwareCatalog(
        {
            "Solution_2000_3000": {"latest_version": 1},
            "Module_B426_M": {"latest_version": "v3.16.202"},
        }
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_UNKNOWN
    assert hass.states.get(MODULE_ENTITY_ID).state == STATE_UNKNOWN


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_manual_update_refreshes_catalog(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_fetch_catalog: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test updating the entity fetches the firmware catalog again."""
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    mock_fetch_catalog.side_effect = FirmwareCatalogError
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_fetch_catalog.side_effect = None
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {ATTR_ENTITY_ID: PANEL_ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_network_module_removed(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the update entity of a removed module becomes unavailable."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(MODULE_ENTITY_ID).state == STATE_ON

    mock_panel.network_modules = []
    await call_observable(hass, mock_panel.connection_status_observer)

    assert hass.states.get(MODULE_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize("model", ["solution_3000"])
@pytest.mark.parametrize("network_modules", [[]])
async def test_network_module_added(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a module the panel reports after a reconnect gets an update entity."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(MODULE_ENTITY_ID) is None

    mock_panel.network_modules = [
        NetworkModule(1, 0x3BC45B194AFB, "v2.0.0", "v3.13.218")
    ]
    await call_observable(hass, mock_panel.connection_status_observer)
    assert hass.states.get(MODULE_ENTITY_ID).state == STATE_ON

    # A later reconnect must not add the same module again.
    await call_observable(hass, mock_panel.connection_status_observer)
    assert len(hass.states.async_entity_ids(UPDATE_DOMAIN)) == 2


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_network_module_readded_after_device_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a module in the slot of a removed module device gets an entity again."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client(hass)
    modules = mock_panel.network_modules

    mock_panel.network_modules = []
    await call_observable(hass, mock_panel.connection_status_observer)
    module_device_id = entity_registry.async_get(MODULE_ENTITY_ID).device_id
    response = await client.remove_device(module_device_id)
    assert response["success"]
    await hass.async_block_till_done()
    assert hass.states.get(MODULE_ENTITY_ID) is None

    mock_panel.network_modules = modules
    await call_observable(hass, mock_panel.connection_status_observer)
    assert hass.states.get(MODULE_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_reload_retries_failed_catalog_fetch(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_fetch_catalog: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reloading the entry retries a failed catalog fetch."""
    mock_fetch_catalog.side_effect = FirmwareCatalogError
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_fetch_catalog.side_effect = None
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_catalog_shared_between_panels(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_panel: AsyncMock,
    mock_fetch_catalog: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test panels share one catalog fetch that keeps running when one unloads."""
    second_entry = MockConfigEntry(
        domain=DOMAIN, unique_id="second_panel", data=mock_config_entry.data
    )
    second_entry.add_to_hass(hass)
    # Setting up the integration sets up both panels at the same time.
    await setup_integration(hass, mock_config_entry)
    assert second_entry.state is ConfigEntryState.LOADED
    assert mock_fetch_catalog.call_count == 1
    assert [state.state for state in hass.states.async_all(UPDATE_DOMAIN)] == [
        STATE_ON
    ] * 4

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_fetch_catalog.call_count == 2
    assert [
        hass.states.get(entry.entity_id).state
        for entry in er.async_entries_for_config_entry(
            entity_registry, second_entry.entry_id
        )
    ] == [STATE_ON] * 2
