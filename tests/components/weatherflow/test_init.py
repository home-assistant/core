"""Tests for the WeatherFlow integration setup and lifecycle."""

from datetime import timedelta
import json
import logging
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    async_load_json_object_fixture,
)
from pytest_homeassistant.typing import WebSocketGenerator
from pyweatherflowudp.aioudp import LocalEndpoint

from homeassistant.components.weatherflow.const import DOMAIN
from homeassistant.components.weatherflow.coordinator import DEVICE_TIMEOUT
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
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


async def test_device_unavailable_and_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_udp_endpoint: LocalEndpoint,
) -> None:
    """Test device entities mark unavailable on timeout and log once per transition."""
    caplog.set_level(logging.INFO, logger="homeassistant.components.weatherflow")
    await setup_integration(hass, mock_config_entry, mock_udp_endpoint)

    temp_entity = "sensor.st_00000001_temperature"
    event_entity = "event.st_00000001_lightning_strike"
    obs_packet = (await async_load_fixture(hass, "obs_st.json", "weatherflow")).encode()

    assert hass.states.get(temp_entity).state == "22.37"
    assert hass.states.get(event_entity).state != STATE_UNAVAILABLE

    # Activity before timeout resets the watchdog.
    freezer.tick(DEVICE_TIMEOUT - timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    mock_udp_endpoint.feed_datagram(obs_packet, HUB_ADDRESS)
    await hass.async_block_till_done()

    freezer.tick(DEVICE_TIMEOUT - timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(temp_entity).state == "22.37"

    # Missing broadcasts past the timeout marks entities unavailable and logs once.
    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(temp_entity).state == STATE_UNAVAILABLE
    assert hass.states.get(event_entity).state == STATE_UNAVAILABLE
    unavailable_logs = [
        record
        for record in caplog.records
        if record.levelno == logging.INFO
        and "WeatherFlow device ST-00000001 is unavailable" in record.message
    ]
    assert len(unavailable_logs) == 1

    # Staying offline does not log again.
    freezer.tick(DEVICE_TIMEOUT)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        sum(
            1
            for record in caplog.records
            if "WeatherFlow device ST-00000001 is unavailable" in record.message
        )
        == 1
    )

    # A new broadcast with a changed value restores availability without
    # publishing the stale pre-timeout reading first, and logs recovery once.
    recovery_states: list[str] = []

    @callback
    def _record_temp_state(event: Event[EventStateChangedData]) -> None:
        if (
            event.data["entity_id"] == temp_entity
            and (new_state := event.data["new_state"]) is not None
        ):
            recovery_states.append(new_state.state)

    unsub = hass.bus.async_listen(EVENT_STATE_CHANGED, _record_temp_state)
    recovery_obs = await async_load_json_object_fixture(
        hass, "obs_st.json", "weatherflow"
    )
    recovery_obs["obs"][0][7] = 18.5
    mock_udp_endpoint.feed_datagram(json.dumps(recovery_obs).encode(), HUB_ADDRESS)
    await hass.async_block_till_done()
    unsub()

    assert recovery_states == ["18.5"]
    assert hass.states.get(temp_entity).state == "18.5"
    assert hass.states.get(event_entity).state != STATE_UNAVAILABLE
    online_logs = [
        record
        for record in caplog.records
        if record.levelno == logging.INFO
        and "WeatherFlow device ST-00000001 is back online" in record.message
    ]
    assert len(online_logs) == 1

    # Subsequent broadcasts do not log recovery again.
    mock_udp_endpoint.feed_datagram(obs_packet, HUB_ADDRESS)
    await hass.async_block_till_done()
    assert (
        sum(
            1
            for record in caplog.records
            if "WeatherFlow device ST-00000001 is back online" in record.message
        )
        == 1
    )


async def test_device_timeout_scales_with_report_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_udp_endpoint: LocalEndpoint,
) -> None:
    """Test device timeout honors longer power-save report intervals."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    obs_data = await async_load_json_object_fixture(hass, "obs_st.json", "weatherflow")
    obs_data["obs"][0][17] = 5

    mock_udp_endpoint.feed_datagram(
        (await async_load_fixture(hass, "device.json", "weatherflow")).encode(),
        HUB_ADDRESS,
    )
    mock_udp_endpoint.feed_datagram(json.dumps(obs_data).encode(), HUB_ADDRESS)
    await hass.async_block_till_done()

    temp_entity = "sensor.st_00000001_temperature"
    assert hass.states.get(temp_entity).state == "22.37"

    freezer.tick(DEVICE_TIMEOUT + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(temp_entity).state == "22.37"

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(temp_entity).state == STATE_UNAVAILABLE
