"""Tests for JustNimbus binary sensor platform."""

from unittest.mock import patch

from justnimbus import JustNimbusLocalModel
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import LOCAL_MODEL_DATA, FakeLocalClient, setup_integration

ENTITY_PUMP = "binary_sensor.justnimbus_pump"
ENTITY_INLET_VALVE = "binary_sensor.justnimbus_inlet_valve"
ENTITY_OUTLET_VALVE = "binary_sensor.justnimbus_outlet_valve"
ENTITY_OVERFLOW = "binary_sensor.justnimbus_overflow"


async def test_local_binary_sensors(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test local MQTT binary sensor entities match snapshot."""
    with patch(
        "homeassistant.components.justnimbus.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        await setup_integration(hass, mock_local_config_entry)

    assert mock_local_config_entry.state is ConfigEntryState.LOADED

    mock_local_client.push_state(LOCAL_MODEL_DATA)
    await hass.async_block_till_done()

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_local_config_entry.entry_id
    )


@pytest.mark.usefixtures("mock_cloud_client")
async def test_cloud_has_no_binary_sensors(
    hass: HomeAssistant,
    mock_cloud_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test cloud config entries do not create binary sensor entities."""
    with patch(
        "homeassistant.components.justnimbus.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        await setup_integration(hass, mock_cloud_config_entry)

    assert mock_cloud_config_entry.state is ConfigEntryState.LOADED
    assert (
        er.async_entries_for_config_entry(
            entity_registry, mock_cloud_config_entry.entry_id
        )
        == []
    )


async def test_local_binary_sensor_updates_and_availability(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
) -> None:
    """Test local binary sensor push transitions and disconnect availability."""
    with patch(
        "homeassistant.components.justnimbus.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        await setup_integration(hass, mock_local_config_entry)

    assert (pump := hass.states.get(ENTITY_PUMP)) is not None
    assert pump.state == STATE_UNKNOWN

    mock_local_client.push_state(
        JustNimbusLocalModel(
            pump_active=True,
            valve_in_active=True,
            valve_out_active=False,
            overflow=False,
        )
    )
    await hass.async_block_till_done()

    assert (pump := hass.states.get(ENTITY_PUMP)) is not None
    assert pump.state == STATE_ON
    assert (valve_in := hass.states.get(ENTITY_INLET_VALVE)) is not None
    assert valve_in.state == STATE_ON
    assert (valve_out := hass.states.get(ENTITY_OUTLET_VALVE)) is not None
    assert valve_out.state == STATE_OFF
    assert (overflow := hass.states.get(ENTITY_OVERFLOW)) is not None
    assert overflow.state == STATE_OFF

    mock_local_client.push_state(
        JustNimbusLocalModel(
            pump_active=False,
            valve_in_active=None,
            valve_out_active=True,
            overflow=True,
        )
    )
    await hass.async_block_till_done()

    assert (pump := hass.states.get(ENTITY_PUMP)) is not None
    assert pump.state == STATE_OFF
    assert (valve_in := hass.states.get(ENTITY_INLET_VALVE)) is not None
    assert valve_in.state == STATE_UNKNOWN
    assert (valve_out := hass.states.get(ENTITY_OUTLET_VALVE)) is not None
    assert valve_out.state == STATE_ON
    assert (overflow := hass.states.get(ENTITY_OVERFLOW)) is not None
    assert overflow.state == STATE_ON

    mock_local_client.push_connection(False)
    await hass.async_block_till_done()
    assert (pump := hass.states.get(ENTITY_PUMP)) is not None
    assert pump.state == STATE_UNAVAILABLE
