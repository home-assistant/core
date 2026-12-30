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


@pytest.mark.parametrize("gateway_id", [GATEWAY_ID, None])
async def test_migrate_old_ids(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    gateway_id: str | None,
    mock_legacy_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test ids from before multiple gateways are renamed in place, once."""
    mock_get_units.side_effect = units_by_type(mock_unit(SwitchUnit, 3, "Outlet"))
    entry = mock_legacy_config_entry
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "12")}
    )
    entity = entity_registry.async_get_or_create(
        "switch",
        DOMAIN,
        "12-3",
        config_entry=entry,
        device_id=device.id,
        suggested_object_id="kitchen",
    )

    def assert_migrated() -> None:
        assert entry.state is ConfigEntryState.LOADED
        assert entry.minor_version == 2
        assert entry.unique_id == gateway_id
        entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        assert [(e.id, e.entity_id, e.unique_id) for e in entities] == [
            (entity.id, "switch.kitchen", f"{entry.entry_id}-12-3")
        ]
        devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        assert [(d.id, d.identifiers) for d in devices] == [
            (device.id, {(DOMAIN, f"{entry.entry_id}-12")})
        ]

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert_migrated()

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert_migrated()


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
            minor_version=2,
        )
        for gateway_id, host in ((GATEWAY_ID, "1.1.1.1"), ("185649", "2.2.2.2"))
    }

    def assert_apart() -> None:
        for entry in entries.values():
            assert entry.state is ConfigEntryState.LOADED
            entities = er.async_entries_for_config_entry(
                entity_registry, entry.entry_id
            )
            assert [e.unique_id for e in entities] == [f"{entry.entry_id}-12-3"]
            devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
            assert [d.identifiers for d in devices] == [
                {(DOMAIN, f"{entry.entry_id}-12")}
            ]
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
) -> None:
    """Test a gateway id that only the gateway info request reads is used."""

    async def fetch_gateway_info() -> None:
        mock_controller["gateway_id"].return_value = GATEWAY_ID

    mock_controller["fetch_gateway_info"].side_effect = fetch_gateway_info
    mock_legacy_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_controller["fetch_gateway_info"].assert_awaited_once()
    assert mock_legacy_config_entry.unique_id == GATEWAY_ID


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
