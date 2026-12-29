"""The tests for the Google Wifi binary sensor platform."""

from datetime import timedelta
from unittest.mock import patch

import aiohttp
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.google_wifi.const import ATTR_STATUS, DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import (
    DEFAULT_RESPONSE,
    LEAF_RESPONSE,
    RESOURCE_URL,
    SPEAKER_RESPONSE,
    UPDATED_RESPONSE,
)

CONNECTIVITY_ENTITY_ID = "binary_sensor.google_wifi_connectivity"


@pytest.mark.usefixtures("mock_default_status_response")
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the binary sensor created for a config entry."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.google_wifi._PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("device_response", "expected_state"),
    [
        pytest.param(LEAF_RESPONSE, STATE_ON, id="mesh-point"),
        pytest.param(SPEAKER_RESPONSE, STATE_OFF, id="speaker"),
    ],
    indirect=["device_response"],
)
@pytest.mark.usefixtures("mock_device_response")
async def test_connectivity_for_limited_device_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    expected_state: str,
) -> None:
    """Test connectivity state with leaf and speaker responses."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.google_wifi._PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(CONNECTIVITY_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state


@pytest.mark.usefixtures("mock_default_status_response")
async def test_connectivity_updates_after_failure_and_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test connectivity goes offline, unavailable on failure, and recovers."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.google_wifi._PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(CONNECTIVITY_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, json=UPDATED_RESPONSE)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()

    state = hass.states.get(CONNECTIVITY_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        RESOURCE_URL,
        exc=aiohttp.ClientConnectionError("connection refused"),
    )
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=62))
    await hass.async_block_till_done()

    state = hass.states.get(CONNECTIVITY_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, json=DEFAULT_RESPONSE)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=93))
    await hass.async_block_till_done()

    state = hass.states.get(CONNECTIVITY_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    "object_id",
    [
        pytest.param("google_wifi_status", id="default"),
        pytest.param("custom_wifi_status", id="custom"),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_legacy_status_sensor_cleanup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    object_id: str,
) -> None:
    """Test setup removes the legacy status sensor from the entity registry."""
    mock_config_entry.add_to_hass(hass)
    legacy_entity = entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        f"{mock_config_entry.entry_id}_{ATTR_STATUS}",
        config_entry=mock_config_entry,
        suggested_object_id=object_id,
    )
    assert legacy_entity.entity_id == f"sensor.{object_id}"

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(legacy_entity.entity_id) is None
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR,
            DOMAIN,
            f"{mock_config_entry.entry_id}_{ATTR_STATUS}",
        )
        is None
    )
    state = hass.states.get(CONNECTIVITY_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
