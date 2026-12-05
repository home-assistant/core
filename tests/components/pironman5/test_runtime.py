"""Tests for Pironman runtime behavior."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from pironman import PironmanConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.pironman5.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .const import MAC, SENSOR_DATA

SECOND_MAC = "88:a2:9e:00:00:20"

ENTITY_ID = "sensor.pironman_5_cpu_temperature"


async def async_poll(hass: HomeAssistant) -> None:
    """Advance the clock to the next polling interval."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("method", "failure"),
    [
        pytest.param(
            "async_get_device_identity",
            PironmanConnectionError("Connection lost"),
            id="connection-lost",
        ),
        pytest.param(
            "async_get_data",
            PironmanConnectionError("Data request failed"),
            id="data-request-failed",
        ),
        pytest.param(
            "async_get_device_identity",
            SECOND_MAC,
            id="identity-mismatch",
        ),
        pytest.param(
            "async_get_data",
            {},
            id="empty-telemetry",
        ),
        pytest.param(
            "async_get_data",
            {"unrelated_field": 123},
            id="unsupported-telemetry",
        ),
    ],
)
async def test_runtime_recovery(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    method: str,
    failure: object,
) -> None:
    """Verify availability recovery after a failed update."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert float(state.state) == SENSOR_DATA["cpu_temperature"]

    api_method = getattr(mock_client, method)
    original_value = api_method.return_value

    api_method.side_effect = [failure]

    await async_poll(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    api_method.side_effect = None
    api_method.return_value = original_value

    mock_client.async_get_data.return_value = {
        **SENSOR_DATA,
        "cpu_temperature": 49.5,
    }

    await async_poll(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert float(state.state) == 49.5


async def test_multiple_devices(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Verify independent device configurations and updates."""
    mock_config_entry.add_to_hass(hass)

    second_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Pironman 5 Secondary",
        unique_id=SECOND_MAC,
        data={
            CONF_HOST: "192.0.2.20",
            CONF_PORT: 34001,
        },
    )
    second_client = MagicMock()
    second_client.async_get_device_identity = AsyncMock(return_value=SECOND_MAC)
    second_client.async_get_data = AsyncMock(
        return_value={
            "cpu_temperature": 52.5,
            "cpu_percent": 23.0,
            "memory_percent": 48.0,
        }
    )

    clients = {
        mock_config_entry.data[CONF_HOST]: mock_client,
        second_entry.data[CONF_HOST]: second_client,
    }

    with patch(
        "homeassistant.components.pironman5.coordinator.PironmanClient",
        side_effect=lambda host, *args, **kwargs: clients[host],
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        second_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(second_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert second_entry.state is ConfigEntryState.LOADED

    first_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MAC),
        mock_config_entry.entry_id,
    )
    second_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SECOND_MAC),
        second_entry.entry_id,
    )

    assert first_device is not None
    assert second_device is not None
    assert first_device.id != second_device.id

    first_entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    second_entities = er.async_entries_for_config_entry(
        entity_registry, second_entry.entry_id
    )

    assert len(first_entities) == 3
    assert len(second_entities) == 3

    assert {entity.unique_id for entity in first_entities}.isdisjoint(
        entity.unique_id for entity in second_entities
    )

    first_id = "sensor.pironman_5_cpu_temperature"
    second_id = "sensor.pironman_5_secondary_cpu_temperature"

    assert hass.states.get(first_id).state == "45.5"
    assert hass.states.get(second_id).state == "52.5"

    mock_client.async_get_device_identity.side_effect = PironmanConnectionError(
        "First device unavailable"
    )

    second_client.async_get_data.return_value = {
        "cpu_temperature": 53.5,
        "cpu_percent": 24.0,
        "memory_percent": 49.0,
    }

    await async_poll(hass)

    assert hass.states.get(first_id).state == STATE_UNAVAILABLE
    assert hass.states.get(second_id).state == "53.5"

    mock_client.async_get_device_identity.side_effect = None
    mock_client.async_get_data.return_value = {
        **SENSOR_DATA,
        "cpu_temperature": 47.5,
    }

    await async_poll(hass)

    assert hass.states.get(first_id).state == "47.5"
    assert hass.states.get(second_id).state == "53.5"
