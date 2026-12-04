"""Tests for the Pironman sensor platform."""

import math
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.pironman5.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import MAC, SENSOR_DATA


@pytest.mark.usefixtures("mock_client")
async def test_sensor_values(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test sensor registration and device association."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MAC),
        mock_config_entry.entry_id,
    )

    assert device is not None
    assert device.manufacturer == "SunFounder"

    for key, expected in SENSOR_DATA.items():
        entity_id = entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{MAC}_{key}"
        )

        assert entity_id is not None

        state = hass.states.get(entity_id)

        assert state is not None
        assert float(state.state) == expected

        entity = entity_registry.async_get(entity_id)

        assert entity is not None
        assert entity.device_id == device.id


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(None, id="missing"),
        pytest.param(True, id="boolean"),
        pytest.param("invalid", id="string"),
        pytest.param(math.nan, id="nan"),
        pytest.param(math.inf, id="infinite"),
        pytest.param(10**400, id="positive-overflow"),
        pytest.param(-(10**400), id="negative-overflow"),
    ],
)
async def test_invalid_sensor_value(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    value: object,
) -> None:
    """Report unknown for invalid sensor measurements."""
    mock_client.async_get_data.return_value = {
        **SENSOR_DATA,
        "cpu_temperature": value,
    }

    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR,
        DOMAIN,
        f"{MAC}_cpu_temperature",
    )

    assert entity_id is not None

    state = hass.states.get(entity_id)

    assert state is not None
    assert state.state == STATE_UNKNOWN
