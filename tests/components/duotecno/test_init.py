"""Test the duotecno setup, unload and id migration."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from duotecno.unit import SwitchUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.duotecno.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .conftest import GATEWAY_ID, USER_INPUT, mock_unit, units_by_type


def _add_old_ids(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> tuple[dr.DeviceEntry, er.RegistryEntry]:
    """Register a device and an entity the way older versions did."""
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "12")}
    )
    entity = entity_registry.async_get_or_create(
        "light",
        DOMAIN,
        "12-3",
        config_entry=entry,
        device_id=device.id,
        suggested_object_id="kitchen",
    )
    return device, entity


async def test_migrate_old_ids(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_legacy_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test old ids are renamed in place to the gateway's id."""
    mock_legacy_config_entry.add_to_hass(hass)
    device, entity = _add_old_ids(
        hass, mock_legacy_config_entry, device_registry, entity_registry
    )

    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_legacy_config_entry.state is ConfigEntryState.LOADED
    assert mock_legacy_config_entry.unique_id == GATEWAY_ID
    mock_controller["fetch_gateway_info"].assert_not_awaited()
    migrated = entity_registry.async_get(entity.entity_id)
    assert migrated is not None
    assert migrated.entity_id == "light.kitchen"
    assert migrated.unique_id == f"{GATEWAY_ID}-12-3"
    migrated_device = device_registry.async_get(device.id)
    assert migrated_device is not None
    assert migrated_device.identifiers == {(DOMAIN, f"{GATEWAY_ID}-12")}


@pytest.mark.parametrize("gateway_id", [None])
async def test_migrate_old_ids_without_gateway_id(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_legacy_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test old ids get the config entry id when the gateway has no id."""
    mock_legacy_config_entry.add_to_hass(hass)
    device, entity = _add_old_ids(
        hass, mock_legacy_config_entry, device_registry, entity_registry
    )

    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
    await hass.async_block_till_done()

    prefix = mock_legacy_config_entry.entry_id
    assert mock_legacy_config_entry.unique_id is None
    mock_controller["fetch_gateway_info"].assert_awaited_once()
    migrated = entity_registry.async_get(entity.entity_id)
    assert migrated is not None
    assert migrated.unique_id == f"{prefix}-12-3"
    migrated_device = device_registry.async_get(device.id)
    assert migrated_device is not None
    assert migrated_device.identifiers == {(DOMAIN, f"{prefix}-12")}


async def test_gateway_id_owned_by_other_entry(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_legacy_config_entry: MockConfigEntry,
) -> None:
    """Test a gateway that another entry already has is not set up twice."""
    MockConfigEntry(domain=DOMAIN, unique_id=GATEWAY_ID, data=USER_INPUT).add_to_hass(
        hass
    )
    mock_legacy_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_legacy_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_legacy_config_entry.unique_id is None
    mock_controller["disconnect"].assert_awaited_once()


async def test_unload_disconnects(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unloading closes the gateway connection."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_controller["disconnect"].assert_not_awaited()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_controller["disconnect"].assert_awaited_once()


async def test_setup_retry(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup is retried and the connection closed when it fails."""
    mock_controller["connect"].side_effect = OSError
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_controller["disconnect"].assert_awaited_once()


async def test_setup_cancelled(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the connection is closed when setup is cancelled after connecting."""
    lookup_started = asyncio.Event()

    async def wait_for_gateway_info() -> None:
        lookup_started.set()
        await asyncio.Event().wait()

    mock_controller["gateway_id"].return_value = None
    mock_controller["fetch_gateway_info"].side_effect = wait_for_gateway_info
    mock_config_entry.add_to_hass(hass)

    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    async with asyncio.timeout(5):
        await lookup_started.wait()
    mock_controller["disconnect"].assert_not_awaited()

    setup.cancel()
    with pytest.raises(asyncio.CancelledError):
        await setup
    mock_controller["disconnect"].assert_awaited_once()


async def test_setup_uses_shared_session(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the library gets Home Assistant's shared aiohttp session."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.duotecno.PyDuotecno", autospec=True
    ) as mock_controller:
        mock_controller.return_value.gateway_id = GATEWAY_ID
        mock_controller.return_value.get_units.return_value = []
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    mock_controller.assert_called_once_with(session=async_get_clientsession(hass))


@pytest.mark.parametrize("gateway_id", ["185649", None])
async def test_other_gateway_at_address(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup is retried when another or an unknown gateway answers."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_controller["disconnect"].assert_awaited_once()


async def test_adopts_gateway_id_later(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_legacy_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test ids set up without a gateway id move to it once it is known."""
    entry = mock_legacy_config_entry
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{entry.entry_id}-12")}
    )
    entity = entity_registry.async_get_or_create(
        "light",
        DOMAIN,
        f"{entry.entry_id}-12-3",
        config_entry=entry,
        device_id=device.id,
        suggested_object_id="kitchen",
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.unique_id == GATEWAY_ID
    migrated = entity_registry.async_get(entity.entity_id)
    assert migrated is not None
    assert migrated.unique_id == f"{GATEWAY_ID}-12-3"
    migrated_device = device_registry.async_get(device.id)
    assert migrated_device is not None
    assert migrated_device.identifiers == {(DOMAIN, f"{GATEWAY_ID}-12")}


async def test_gateway_info_error(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup is retried when the gateway info can't be read."""
    mock_controller["gateway_id"].return_value = None
    mock_controller["fetch_gateway_info"].side_effect = OSError
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_controller["disconnect"].assert_awaited_once()


async def test_two_gateways(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_get_units: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test two gateways with the same node and unit numbers stay apart."""
    mock_get_units.side_effect = units_by_type(mock_unit(SwitchUnit, 3, "Outlet"))
    entries = {
        gateway_id: MockConfigEntry(
            domain=DOMAIN,
            unique_id=gateway_id,
            data={**USER_INPUT, "host": host},
        )
        for gateway_id, host in ((GATEWAY_ID, "1.1.1.1"), ("185649", "2.2.2.2"))
    }

    def assert_apart() -> None:
        for gateway_id, entry in entries.items():
            assert entry.state is ConfigEntryState.LOADED
            entities = er.async_entries_for_config_entry(
                entity_registry, entry.entry_id
            )
            assert [e.unique_id for e in entities] == [f"{gateway_id}-12-3"]
            devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
            assert [d.identifiers for d in devices] == [{(DOMAIN, f"{gateway_id}-12")}]
        assert len(hass.states.async_entity_ids("switch")) == 2

    for gateway_id, entry in entries.items():
        mock_controller["gateway_id"].return_value = gateway_id
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert_apart()

    for gateway_id, entry in entries.items():
        mock_controller["gateway_id"].return_value = gateway_id
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert_apart()


@pytest.mark.parametrize("gateway_id", [None])
async def test_gateway_id_read_during_setup(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_legacy_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a gateway id that only the gateway info request reads is used."""

    async def fetch_gateway_info() -> None:
        mock_controller["gateway_id"].return_value = GATEWAY_ID

    mock_controller["fetch_gateway_info"].side_effect = fetch_gateway_info
    mock_legacy_config_entry.add_to_hass(hass)
    device, entity = _add_old_ids(
        hass, mock_legacy_config_entry, device_registry, entity_registry
    )

    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_controller["fetch_gateway_info"].assert_awaited_once()
    assert mock_legacy_config_entry.unique_id == GATEWAY_ID
    migrated = entity_registry.async_get(entity.entity_id)
    assert migrated is not None
    assert migrated.unique_id == f"{GATEWAY_ID}-12-3"
    migrated_device = device_registry.async_get(device.id)
    assert migrated_device is not None
    assert migrated_device.identifiers == {(DOMAIN, f"{GATEWAY_ID}-12")}


@pytest.mark.parametrize("gateway_id", [None])
async def test_other_gateway_read_during_setup(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test another gateway found by the gateway info request is refused."""

    async def fetch_gateway_info() -> None:
        mock_controller["gateway_id"].return_value = "185649"

    mock_controller["fetch_gateway_info"].side_effect = fetch_gateway_info
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_controller["disconnect"].assert_awaited_once()
