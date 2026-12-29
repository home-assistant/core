"""Tests for the Google Wifi update platform."""

from datetime import timedelta
from unittest.mock import patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.google_wifi.const import DOMAIN
from homeassistant.components.update import UpdateEntityStateAttribute
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import RESOURCE_URL, UPDATED_RESPONSE, build_response

UPDATE_ENTITY_ID = "update.google_wifi_firmware"


@pytest.mark.usefixtures("mock_default_status_response")
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the update entity created for a config entry."""
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.google_wifi._PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("device_response", "expected_state", "expected_installed", "expected_latest"),
    [
        pytest.param(
            UPDATED_RESPONSE,
            STATE_ON,
            "newVersion",
            "1.2.3.4",
            id="update_available_sample",
        ),
        pytest.param(
            build_response(
                software_version="14150.376.32",
                update_new_version="14150.376.33",
            ),
            STATE_ON,
            "14150.376.32",
            "14150.376.33",
            id="update_available_version_numbers",
        ),
        pytest.param(
            build_response(
                software_version="14150.376.32",
                update_new_version="",
            ),
            STATE_OFF,
            "14150.376.32",
            "14150.376.32",
            id="empty_new_version",
        ),
    ],
    indirect=["device_response"],
)
@pytest.mark.usefixtures("mock_device_response")
async def test_update_states(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    expected_state: str,
    expected_installed: str,
    expected_latest: str,
) -> None:
    """Test update entity state and versions for different firmware responses."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(UPDATE_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == expected_installed
    )
    assert (
        state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == expected_latest
    )


@pytest.mark.usefixtures("mock_default_status_response")
async def test_update_failure_and_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the update entity becomes unavailable on failure and recovers."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(UPDATE_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == "softwareVersion"
    )
    assert (
        state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "softwareVersion"
    )

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        RESOURCE_URL,
        exc=aiohttp.ClientConnectionError("connection refused"),
    )
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(UPDATE_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, json=UPDATED_RESPONSE)
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(UPDATE_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "newVersion"
    )
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1.2.3.4"


@pytest.mark.parametrize(
    ("current_version_object_id", "new_version_object_id"),
    [
        pytest.param(
            "google_wifi_current_version",
            "google_wifi_new_version",
            id="default_entity_ids",
        ),
        pytest.param(
            "custom_wifi_current_version",
            "custom_wifi_new_version",
            id="custom_entity_ids",
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_legacy_version_sensors_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    current_version_object_id: str,
    new_version_object_id: str,
) -> None:
    """Test legacy version sensors are removed from the entity registry on setup."""
    mock_config_entry.add_to_hass(hass)
    current_version_entry = entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        f"{mock_config_entry.entry_id}_current_version",
        config_entry=mock_config_entry,
        suggested_object_id=current_version_object_id,
    )
    new_version_entry = entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        f"{mock_config_entry.entry_id}_new_version",
        config_entry=mock_config_entry,
        suggested_object_id=new_version_object_id,
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(current_version_entry.entity_id) is None
    assert entity_registry.async_get(new_version_entry.entity_id) is None
    assert entity_registry.async_get("sensor.google_wifi_local_ip") is not None
    assert entity_registry.async_get(UPDATE_ENTITY_ID) is not None
    assert hass.states.get(UPDATE_ENTITY_ID) is not None
