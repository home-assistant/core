"""Tests for JustNimbus initialization."""

import asyncio
from unittest.mock import MagicMock

from justnimbus import JustNimbusLocalModel
from justnimbus.exceptions import JustNimbusConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.justnimbus.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    MAX_LENGTH_STATE_STATE,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant

from .conftest import (
    FIXTURE_OLD_USER_INPUT,
    FIXTURE_UNIQUE_ID,
    FakeLocalClient,
    setup_integration,
)

ENTITY_WATER_VOLUME = "sensor.justnimbus_water_volume"


async def test_config_entry_reauth_at_setup(hass: HomeAssistant) -> None:
    """Test that setting up with old config results in reauth."""
    mock_config = MockConfigEntry(
        domain=DOMAIN, unique_id=FIXTURE_UNIQUE_ID, data=FIXTURE_OLD_USER_INPUT
    )
    await setup_integration(hass, mock_config)

    assert mock_config.state is ConfigEntryState.SETUP_ERROR
    assert any(mock_config.async_get_active_flows(hass, {"reauth"}))


async def test_config_entry_connection_error_at_setup(
    hass: HomeAssistant,
    mock_cloud_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a cloud connection error during setup results in retry."""
    mock_cloud_client.get_data.side_effect = JustNimbusConnectionError(
        "connection failed"
    )
    await setup_integration(hass, mock_cloud_config_entry)

    assert mock_cloud_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert "Unexpected error fetching justnimbus data" not in caplog.text


async def test_local_setup_and_unload(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setting up and unloading a local MQTT config entry."""
    await setup_integration(hass, mock_local_config_entry)

    assert mock_local_config_entry.state is ConfigEntryState.LOADED
    assert mock_local_client.max_payload_bytes == MAX_LENGTH_STATE_STATE
    mock_local_client.connect.assert_awaited_once()

    await hass.config_entries.async_unload(mock_local_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_local_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_local_client.disconnect.assert_awaited_once()

    # Pushing state after unload has no effect on the unloaded entity.
    mock_local_client.push_state(JustNimbusLocalModel(water_volume=999))
    await hass.async_block_till_done()
    assert (state := hass.states.get(ENTITY_WATER_VOLUME)) is not None
    assert state.state == STATE_UNAVAILABLE

    # Stop event after unload does not trigger a second disconnect or listener error.
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    mock_local_client.disconnect.assert_awaited_once()
    assert "Unable to remove unknown job listener" not in caplog.text


async def test_local_setup_connection_error(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
) -> None:
    """Test that a local connection failure triggers setup retry and cleans up once."""
    mock_local_client.connect.side_effect = JustNimbusConnectionError(
        "connection failed"
    )
    await setup_integration(hass, mock_local_config_entry)

    assert mock_local_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_local_config_entry.error_reason_translation_key == "cannot_connect"
    assert mock_local_config_entry.error_reason_translation_placeholders == {
        "host": "192.168.178.100",
        "port": "1883",
    }
    mock_local_client.disconnect.assert_awaited_once()


async def test_local_shutdown_on_ha_stop(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that stopping Home Assistant disconnects cleanly without unload errors."""
    await setup_integration(hass, mock_local_config_entry)
    assert mock_local_config_entry.state is ConfigEntryState.LOADED

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    mock_local_client.disconnect.assert_awaited_once()

    await hass.config_entries.async_unload(mock_local_config_entry.entry_id)
    await hass.async_block_till_done()
    assert "Unable to remove unknown job listener" not in caplog.text


async def test_local_shutdown_during_connect(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
) -> None:
    """Test that HA stop during an in-flight connect triggers disconnect."""
    connect_started = asyncio.Event()
    release_connect = asyncio.Event()

    async def _slow_connect() -> None:
        connect_started.set()
        await release_connect.wait()
        raise JustNimbusConnectionError("aborted")

    async def _abort_connect() -> None:
        release_connect.set()

    mock_local_client.connect.side_effect = _slow_connect
    mock_local_client.disconnect.side_effect = _abort_connect

    mock_local_config_entry.add_to_hass(hass)
    setup_task = hass.async_create_task(
        hass.config_entries.async_setup(mock_local_config_entry.entry_id)
    )
    await connect_started.wait()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await setup_task
    await hass.async_block_till_done()

    assert mock_local_client.disconnect.await_count >= 1
