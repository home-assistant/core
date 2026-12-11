"""Tests for the Velux binary sensor platform."""

import asyncio
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyvlx import Position
from pyvlx.exception import PyVLXException

from homeassistant.components.velux import DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry

from . import update_polled_entities


@pytest.fixture
def platform() -> Platform:
    """Fixture to specify platform to test."""
    return Platform.BINARY_SENSOR


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_pyvlx")
async def test_rain_sensor_first_read_does_not_block_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_window: MagicMock,
) -> None:
    """Test that setup finishes while the first gateway response is pending."""
    reading_started = asyncio.Event()
    release_reading = asyncio.Event()
    entity_id = "binary_sensor.test_window_rain_sensor"

    async def read_limitation() -> Position:
        reading_started.set()
        await release_reading.wait()
        return Position(position_percent=93)

    mock_window.get_limitation_min.side_effect = read_limitation
    mock_config_entry.add_to_hass(hass)
    try:
        with patch(
            "homeassistant.components.velux.PLATFORMS", [Platform.BINARY_SENSOR]
        ):
            async with asyncio.timeout(5):
                assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
                await reading_started.wait()
                await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
    finally:
        release_reading.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "setup_integration")
async def test_rain_sensor_state(
    hass: HomeAssistant,
    mock_window: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the rain sensor."""

    test_entity_id = "binary_sensor.test_window_rain_sensor"

    # simulate no rain detected
    await update_polled_entities(hass, freezer)
    state = hass.states.get(test_entity_id)
    assert state is not None
    assert state.state == STATE_OFF

    # simulate rain detected (Velux GPU reports 100)
    mock_window.get_limitation_min.return_value.position_percent = 100
    await update_polled_entities(hass, freezer)
    state = hass.states.get(test_entity_id)
    assert state is not None
    assert state.state == STATE_ON

    # simulate rain detected (most Velux models report 93)
    mock_window.get_limitation_min.return_value.position_percent = 93
    await update_polled_entities(hass, freezer)
    state = hass.states.get(test_entity_id)
    assert state is not None
    assert state.state == STATE_ON

    # simulate rain detected (other Velux models report 89)
    mock_window.get_limitation_min.return_value.position_percent = 89
    await update_polled_entities(hass, freezer)
    state = hass.states.get(test_entity_id)
    assert state is not None
    assert state.state == STATE_ON

    # simulate other limits which do not indicate rain detected
    mock_window.get_limitation_min.return_value.position_percent = 88
    await update_polled_entities(hass, freezer)
    state = hass.states.get(test_entity_id)
    assert state is not None
    assert state.state == STATE_OFF

    # simulate no rain detected again
    mock_window.get_limitation_min.return_value.position_percent = 0
    await update_polled_entities(hass, freezer)
    state = hass.states.get(test_entity_id)
    assert state is not None
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "setup_integration")
async def test_rain_sensor_device_association(
    hass: HomeAssistant,
    mock_window: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
) -> None:
    """Test the rain sensor is properly associated with its device."""

    test_entity_id = "binary_sensor.test_window_rain_sensor"

    # Verify entity exists
    state = hass.states.get(test_entity_id)
    assert state is not None

    # Get entity entry
    entity_entry = entity_registry.async_get(test_entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id is not None

    # Get device entry
    device_entry = device_registry.async_get(entity_entry.device_id)
    assert device_entry is not None

    # Verify device has correct identifiers
    assert ("velux", mock_window.serial_number) in device_entry.identifiers
    assert device_entry.name == mock_window.name

    # Verify via_device is gateway
    assert device_entry.via_device_id is not None
    via_device_entry = device_registry.async_get(device_entry.via_device_id)
    assert via_device_entry is not None
    assert via_device_entry.identifiers == {
        (DOMAIN, f"gateway_{mock_config_entry.entry_id}")
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "setup_integration")
async def test_rain_sensor_unavailability(
    hass: HomeAssistant,
    mock_window: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test rain sensor becomes unavailable on errors and recovers."""

    test_entity_id = "binary_sensor.test_window_rain_sensor"

    # Entity should be available initially
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(test_entity_id)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    # Simulate communication error
    mock_window.get_limitation_min.side_effect = PyVLXException("Connection failed")
    mock_window.get_limitation_max.side_effect = PyVLXException("Connection failed")
    await update_polled_entities(hass, freezer)

    # Entity should now be unavailable
    state = hass.states.get(test_entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # Simulate recovery
    mock_window.get_limitation_min.side_effect = None
    mock_window.get_limitation_min.return_value.position_percent = 0
    mock_window.get_limitation_max.side_effect = None
    await update_polled_entities(hass, freezer)
    # Entity should be available again
    state = hass.states.get(test_entity_id)
    assert state is not None
    assert state.state == STATE_OFF
