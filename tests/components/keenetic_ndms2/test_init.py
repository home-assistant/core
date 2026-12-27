"""Test the Keenetic NDMS2 integration setup."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from ndms2_client import ConnectionException, Device
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.keenetic_ndms2.const import (
    DEFAULT_INTERFACE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from . import CLIENT_MAC

STALE_MAC = "11:22:33:44:55:66"
# The library reports MACs in upper case, the device registry stores lower case
CLIENT = Device(
    mac=CLIENT_MAC.upper(), name="Phone", ip="192.168.1.2", interface=DEFAULT_INTERFACE
)


@pytest.mark.parametrize(
    ("setup_error", "state", "connected_client_removable"),
    [
        pytest.param(None, ConfigEntryState.LOADED, False, id="loaded"),
        pytest.param(
            ConnectionException(), ConfigEntryState.SETUP_RETRY, True, id="not_loaded"
        ),
    ],
)
async def test_remove_config_entry_device(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    setup_error: Exception | None,
    state: ConfigEntryState,
    connected_client_removable: bool,
) -> None:
    """Test only the devices of clients which are not connected can be removed."""
    assert await async_setup_component(hass, "config", {})
    entry_id = mock_config_entry.entry_id
    router_device = device_registry.async_get_or_create(
        config_entry_id=entry_id, identifiers={(DOMAIN, f"router-{entry_id}")}
    )
    connected_device = device_registry.async_get_or_create(
        config_entry_id=entry_id, connections={(dr.CONNECTION_NETWORK_MAC, CLIENT_MAC)}
    )
    # A device left behind after its tracker entity was deleted
    stale_device = device_registry.async_get_or_create(
        config_entry_id=entry_id, connections={(dr.CONNECTION_NETWORK_MAC, STALE_MAC)}
    )
    mock_client.get_devices.return_value = [CLIENT]
    mock_client.get_router_info.side_effect = setup_error
    await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is state

    ws_client = await hass_ws_client(hass)
    for device, removable in (
        (router_device, False),
        (connected_device, connected_client_removable),
        (stale_device, True),
    ):
        response = await ws_client.remove_device(device.id)
        assert response["success"] is removable
        assert (device_registry.async_get(device.id) is None) is removable


async def test_remove_config_entry_device_after_failed_poll(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test no client can be removed until the clients were polled successfully."""
    assert await async_setup_component(hass, "config", {})
    entry_id = mock_config_entry.entry_id
    device = device_registry.async_get_or_create(
        config_entry_id=entry_id, connections={(dr.CONNECTION_NETWORK_MAC, CLIENT_MAC)}
    )
    mock_client.get_devices.side_effect = ConnectionException()
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert not response["success"]
    assert device_registry.async_get(device.id) is not None

    mock_client.get_devices.side_effect = None
    mock_client.get_devices.return_value = []
    freezer.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device.id)
    assert response["success"]
    assert device_registry.async_get(device.id) is None


async def test_removed_client_returns(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed client is added again when it reconnects."""
    assert await async_setup_component(hass, "config", {})
    entry_id = mock_config_entry.entry_id
    mock_client.get_devices.return_value = [CLIENT]
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    async def poll(clients: list[Device]) -> None:
        mock_client.get_devices.return_value = clients
        freezer.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    def client_entries() -> tuple[dr.DeviceEntry | None, str | None]:
        return (
            device_registry.async_get_device_by_connection(
                (dr.CONNECTION_NETWORK_MAC, CLIENT_MAC), entry_id
            ),
            entity_registry.async_get_entity_id(
                "device_tracker", DOMAIN, f"{CLIENT.mac}_{entry_id}"
            ),
        )

    await poll([])
    device, _ = client_entries()
    assert device is not None

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert response["success"]
    assert client_entries() == (None, None)

    await poll([])
    assert client_entries() == (None, None)

    await poll([CLIENT])
    device, entity_id = client_entries()
    assert device is not None
    assert entity_id is not None
