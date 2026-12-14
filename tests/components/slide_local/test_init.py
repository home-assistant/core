"""Tests for the Slide Local integration."""

from unittest.mock import AsyncMock

from goslideapi.goslideapi import ClientConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.config import DOMAIN as CONFIG_DOMAIN
from homeassistant.components.slide_local.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_MAC, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from . import setup_platform


async def test_entry_uses_unique_id_when_stored_mac_differs(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test recovery of an entry with conflicting stored MAC addresses."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=mock_config_entry.unique_id,
        data={**mock_config_entry.data, CONF_MAC: "11:22:33:44:55:66"},
        options=dict(mock_config_entry.options),
    )

    await setup_platform(hass, entry, [Platform.COVER])

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_MAC] == "12:34:56:78:90:ab"
    assert hass.states.get("cover.slide_bedroom") is not None


@pytest.mark.parametrize(
    ("connections", "expected_result"),
    [
        pytest.param({("mac", "11:22:33:44:55:66")}, True, id="wrong-mac"),
        pytest.param({("mac", "12:34:56:78:90:ab")}, False, id="configured-mac"),
        pytest.param(
            {("mac", "12:34:56:78:90:ab"), ("mac", "11:22:33:44:55:66")},
            False,
            id="includes-configured-mac",
        ),
        pytest.param(set(), False, id="no-mac"),
    ],
)
async def test_remove_stale_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    connections: set[tuple[str, str]],
    expected_result: bool,
) -> None:
    """Only devices known to have a different MAC can be removed."""
    assert await async_setup_component(hass, CONFIG_DOMAIN, {})
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="11:22:33:44:55:66")
    other_entry.add_to_hass(hass)
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66")},
    )
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "removal-test")},
        connections=connections,
    )
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "config/device_registry/remove", "device_id": device.id}
    )
    response = await client.receive_json()

    assert response["success"] is expected_result
    assert (device_registry.async_get(device.id) is None) is expected_result
    assert device_registry.async_get(other_device.id) is not None
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "1234567890ab"), mock_config_entry.entry_id
    )


async def test_remove_stale_device_while_setup_is_retrying(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A stale device can be removed even when the Slide is offline."""
    assert await async_setup_component(hass, CONFIG_DOMAIN, {})
    mock_slide_api.slide_info.side_effect = ClientConnectionError
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66")},
    )
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "config/device_registry/remove", "device_id": device.id}
    )
    response = await client.receive_json()

    assert response["success"]
    assert device_registry.async_get(device.id) is None


async def test_remove_child_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a child device without its own MAC cannot be removed."""
    assert await async_setup_component(hass, CONFIG_DOMAIN, {})
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    parent = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "1234567890ab"), mock_config_entry.entry_id
    )
    assert parent is not None
    child = device_registry.async_get_or_create_child(
        config_entry_id=mock_config_entry.entry_id,
        parent_device_id=parent.id,
        identifiers={(DOMAIN, "child")},
    )

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "config/device_registry/remove", "device_id": child.id}
    )
    response = await client.receive_json()

    assert not response["success"]
    assert device_registry.async_get(child.id) is not None
    assert device_registry.async_get(parent.id) is not None


async def test_remove_device_matching_config_entry_unique_id(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A device matching the entry's unique ID is protected if entry data differs."""
    assert await async_setup_component(hass, CONFIG_DOMAIN, {})
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    hass.config_entries.async_update_entry(
        mock_config_entry, unique_id="11:22:33:44:55:66"
    )
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "11:22:33:44:55:66")},
    )
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "config/device_registry/remove", "device_id": device.id}
    )
    response = await client.receive_json()

    assert not response["success"]
    assert device_registry.async_get(device.id) is not None


async def test_device_info(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device registry integration."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "1234567890ab"), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry == snapshot


async def test_raise_config_entry_not_ready_when_offline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_slide_api: AsyncMock,
) -> None:
    """Config entry state is SETUP_RETRY when slide is offline."""

    mock_slide_api.slide_info.side_effect = [ClientConnectionError, None]

    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    assert len(hass.config_entries.flow.async_progress()) == 0


async def test_raise_config_entry_not_ready_when_empty_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_slide_api: AsyncMock,
) -> None:
    """Config entry state is SETUP_RETRY when slide is offline."""

    mock_slide_api.slide_info.return_value = None

    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    assert len(hass.config_entries.flow.async_progress()) == 0
