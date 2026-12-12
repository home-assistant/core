"""Tests for the WeatherFlow integration setup and lifecycle."""

import json
from unittest.mock import patch

from pytest_homeassistant.common import MockConfigEntry, async_load_json_object_fixture
from pytest_homeassistant.typing import WebSocketGenerator
from pyweatherflowudp.aioudp import LocalEndpoint

from homeassistant.components.weatherflow.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from . import HUB_ADDRESS, setup_integration


async def test_setup_entry_listener_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup retries when the UDP listener fails to start."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "pyweatherflowudp.client.open_local_endpoint",
        side_effect=OSError("UDP bind failed"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_udp_endpoint: LocalEndpoint,
) -> None:
    """Test unloading a config entry stops the UDP listener."""
    await setup_integration(hass, mock_config_entry, mock_udp_endpoint)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not mock_udp_endpoint.closed

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert mock_udp_endpoint.closed


async def test_ha_stop_stops_listener(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_udp_endpoint: LocalEndpoint,
) -> None:
    """Test stopping Home Assistant stops the UDP listener."""
    await setup_integration(hass, mock_config_entry, mock_udp_endpoint)

    assert not mock_udp_endpoint.closed

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert mock_udp_endpoint.closed


async def test_remove_config_entry_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_udp_endpoint: LocalEndpoint,
) -> None:
    """Test active devices cannot be removed while stale devices can."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry, mock_udp_endpoint)

    active_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "ST-00000001"), mock_config_entry.entry_id
    )
    assert active_device is not None

    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "ST-99999999")},
    )

    ws_client = await hass_ws_client(hass)

    response = await ws_client.remove_device(active_device.id)
    assert not response["success"]
    assert device_registry.async_get(active_device.id) is not None

    response = await ws_client.remove_device(stale_device.id)
    assert response["success"]
    assert device_registry.async_get(stale_device.id) is None


async def test_multiple_stations_single_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_udp_endpoint: LocalEndpoint,
) -> None:
    """Test a single config entry handles multiple WeatherFlow stations."""
    await setup_integration(hass, mock_config_entry, mock_udp_endpoint)

    second_device = await async_load_json_object_fixture(
        hass, "device.json", "weatherflow"
    )
    second_device["serial_number"] = "ST-00000002"
    second_device["hub_sn"] = "HB-00000002"

    second_obs = await async_load_json_object_fixture(
        hass, "obs_st.json", "weatherflow"
    )
    second_obs["serial_number"] = "ST-00000002"
    second_obs["hub_sn"] = "HB-00000002"
    second_obs["obs"][0][7] = 15.5

    for payload in (second_device, second_obs):
        mock_udp_endpoint.feed_datagram(json.dumps(payload).encode(), HUB_ADDRESS)
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "ST-00000001"), mock_config_entry.entry_id
        )
        is not None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "ST-00000002"), mock_config_entry.entry_id
        )
        is not None
    )
    assert hass.states.get("sensor.st_00000001_temperature").state == "22.37"
    assert hass.states.get("sensor.st_00000002_temperature").state == "15.5"
