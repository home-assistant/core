"""Test init."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import httpx2
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.iotawatt.coordinator import IotawattUpdater
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant

from . import INPUT_SENSOR


async def test_setup_unload(
    hass: HomeAssistant, mock_iotawatt: MagicMock, entry: MockConfigEntry
) -> None:
    """Test we can setup and unload an entry."""
    mock_iotawatt.getSensors.return_value["sensors"]["my_sensor_key"] = INPUT_SENSOR
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_connection_failed(
    hass: HomeAssistant, mock_iotawatt: MagicMock, entry: MockConfigEntry
) -> None:
    """Test connection error during startup."""
    mock_iotawatt.connect.side_effect = httpx2.ConnectError("")
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_auth_failed(
    hass: HomeAssistant, mock_iotawatt: MagicMock, entry: MockConfigEntry
) -> None:
    """Test auth error during startup starts a reauth flow."""
    mock_iotawatt.connect.return_value = False
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == "auth_failed"
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_REAUTH]


async def test_setup_update_failed(
    hass: HomeAssistant, mock_iotawatt: MagicMock, entry: MockConfigEntry
) -> None:
    """Test error while fetching sensor data during startup."""
    mock_iotawatt.update.side_effect = httpx2.HTTPStatusError(
        "", request=MagicMock(), response=MagicMock()
    )
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


def _unauthorized() -> httpx2.HTTPStatusError:
    """Return the error the library raises when the device answers 401."""
    request = httpx2.Request("GET", "http://1.2.3.4/query")
    return httpx2.HTTPStatusError(
        "401", request=request, response=httpx2.Response(401, request=request)
    )


async def _async_refresh(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Run the next scheduled update."""
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_update_auth_failed(
    hass: HomeAssistant,
    mock_iotawatt: MagicMock,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a password change while running starts a reauth flow."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    mock_iotawatt.update.side_effect = _unauthorized()
    mock_iotawatt.connect.return_value = False
    await _async_refresh(hass, freezer)

    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_REAUTH]


@pytest.mark.parametrize(
    ("update_error", "connect_error"),
    [
        pytest.param(_unauthorized(), None, id="stray_401"),
        pytest.param(_unauthorized(), httpx2.ConnectError(""), id="401_then_offline"),
        pytest.param(httpx2.ConnectError(""), None, id="offline"),
    ],
)
async def test_update_error_does_not_start_reauth(
    hass: HomeAssistant,
    mock_iotawatt: MagicMock,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    update_error: Exception,
    connect_error: Exception | None,
) -> None:
    """Test a failed update starts no reauth flow if the login was not rejected."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    mock_iotawatt.update.side_effect = update_error
    mock_iotawatt.connect.side_effect = connect_error
    await _async_refresh(hass, freezer)

    coordinator: IotawattUpdater = entry.runtime_data
    assert not coordinator.last_update_success
    assert not hass.config_entries.flow.async_progress()
