"""Tests for JustNimbus sensor platform."""

import logging

from justnimbus import JustNimbusLocalModel
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.homeassistant.const import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.justnimbus.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import LOCAL_MODEL_DATA, FakeLocalClient, setup_integration

ENTITY_WATER_VOLUME = "sensor.justnimbus_water_volume"
ENTITY_WATER_PRESSURE = "sensor.justnimbus_water_pressure"


@pytest.mark.usefixtures("mock_cloud_client")
async def test_cloud_sensors(
    hass: HomeAssistant,
    mock_cloud_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test cloud sensor entities and device metadata match snapshot."""
    await setup_integration(hass, mock_cloud_config_entry)

    assert mock_cloud_config_entry.state is ConfigEntryState.LOADED

    devices = dr.async_entries_for_config_entry(
        device_registry, mock_cloud_config_entry.entry_id
    )
    assert len(devices) == 1
    assert devices[0].identifiers == {(DOMAIN, "test_id")}
    assert devices[0].name == "JustNimbus Sensor"
    assert devices[0].manufacturer == "JustNimbus"
    assert devices[0].sw_version == "1.0.0"

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_cloud_config_entry.entry_id
    )


async def test_local_sensors(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test local MQTT sensor entities and device metadata match snapshot."""
    await setup_integration(hass, mock_local_config_entry)

    assert mock_local_config_entry.state is ConfigEntryState.LOADED

    devices = dr.async_entries_for_config_entry(
        device_registry, mock_local_config_entry.entry_id
    )
    assert len(devices) == 1
    assert devices[0].identifiers == {(DOMAIN, mock_local_config_entry.entry_id)}
    assert devices[0].name == "JustNimbus"
    assert devices[0].manufacturer == "JustNimbus"
    assert devices[0].sw_version is None

    mock_local_client.push_state(LOCAL_MODEL_DATA)
    await hass.async_block_till_done()

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_local_config_entry.entry_id
    )


async def test_local_sensor_push_and_availability(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test local push updates, reconnect logging, and availability transitions."""
    caplog.set_level(logging.INFO)
    await setup_integration(hass, mock_local_config_entry)

    assert (volume := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert volume.state == STATE_UNKNOWN
    assert (pressure := hass.states.get(ENTITY_WATER_PRESSURE)) is not None
    assert pressure.state == STATE_UNKNOWN
    assert "Reconnected to JustNimbus broker" not in caplog.text

    mock_local_client.push_state(
        JustNimbusLocalModel(water_volume=2500, water_pressure=3.4)
    )
    await hass.async_block_till_done()

    assert (volume := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert volume.state == "2500"
    assert (pressure := hass.states.get(ENTITY_WATER_PRESSURE)) is not None
    assert pressure.state == "3.4"

    # A cleared field transitions back to unknown without affecting other sensors.
    mock_local_client.push_state(
        JustNimbusLocalModel(water_volume=2500, water_pressure=None)
    )
    await hass.async_block_till_done()

    assert (volume := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert volume.state == "2500"
    assert (pressure := hass.states.get(ENTITY_WATER_PRESSURE)) is not None
    assert pressure.state == STATE_UNKNOWN

    mock_local_client.push_connection(False)
    await hass.async_block_till_done()

    assert (volume := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert volume.state == STATE_UNAVAILABLE
    assert (pressure := hass.states.get(ENTITY_WATER_PRESSURE)) is not None
    assert pressure.state == STATE_UNAVAILABLE

    mock_local_client.push_connection(True)
    await hass.async_block_till_done()

    assert (volume := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert volume.state == "2500"
    assert "Reconnected to JustNimbus broker" in caplog.text


async def test_local_sensor_manual_update_entity(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
) -> None:
    """Test homeassistant.update_entity while connected keeps availability intact."""
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await setup_integration(hass, mock_local_config_entry)

    mock_local_client.push_state(JustNimbusLocalModel(water_volume=1800))
    await hass.async_block_till_done()

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {ATTR_ENTITY_ID: ENTITY_WATER_VOLUME},
        blocking=True,
    )
    assert (volume := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert volume.state == "1800"

    # Disconnecting after a manual refresh still marks the entity unavailable.
    mock_local_client.push_connection(False)
    await hass.async_block_till_done()
    assert (volume := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert volume.state == STATE_UNAVAILABLE


async def test_local_sensor_manual_update_entity_offline(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
) -> None:
    """Test homeassistant.update_entity while offline keeps the entity unavailable."""
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await setup_integration(hass, mock_local_config_entry)

    mock_local_client.push_connection(False)
    await hass.async_block_till_done()
    assert (volume := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert volume.state == STATE_UNAVAILABLE

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {ATTR_ENTITY_ID: ENTITY_WATER_VOLUME},
        blocking=True,
    )
    assert (volume := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert volume.state == STATE_UNAVAILABLE
