"""Test when the Anova BLE integration connects and disconnects."""

from collections.abc import Generator
import logging
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyanova_ble import AnovaBLEError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.anova_ble.const import (
    IDLE_UPDATE_INTERVAL,
    RUNNING_UPDATE_INTERVAL,
)
from homeassistant.components.anova_ble.coordinator import MAX_RECOVERY_ATTEMPTS
from homeassistant.components.bluetooth import BluetoothChange
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from . import ANOVA_DISCOVERY_INFO
from .conftest import RUNNING_STATE

ENTITY_ID = "climate.anova"
IDLE_SECONDS = IDLE_UPDATE_INTERVAL.total_seconds()
RUNNING_SECONDS = RUNNING_UPDATE_INTERVAL.total_seconds()


@pytest.fixture
def mock_address_present() -> Generator[MagicMock]:
    """Report the cooker as advertising unless a test says otherwise."""
    with patch(
        "homeassistant.components.anova_ble.coordinator.bluetooth.async_address_present",
        return_value=True,
    ) as mock:
        yield mock


@pytest.fixture
def mock_register_callback() -> Generator[MagicMock]:
    """Capture the advertisement callback the coordinator registers."""
    with patch(
        "homeassistant.components.anova_ble.coordinator.bluetooth.async_register_callback"
    ) as mock:
        yield mock


@pytest.fixture
def mock_register_advertisement_callback() -> Generator[MagicMock]:
    """Capture the every-advertisement callback the coordinator registers."""
    with patch(
        "homeassistant.components.anova_ble.coordinator.bluetooth.async_register_advertisement_callback"
    ) as mock:
        yield mock


@pytest.fixture
def mock_track_unavailable() -> Generator[MagicMock]:
    """Capture the callback for when the cooker is no longer seen."""
    with patch(
        "homeassistant.components.anova_ble.coordinator.bluetooth.async_track_unavailable"
    ) as mock:
        yield mock


@pytest.fixture
async def frozen_entry(
    freezer: FrozenDateTimeFactory,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    mock_address_present: MagicMock,
    mock_register_callback: MagicMock,
    mock_register_advertisement_callback: MagicMock,
    mock_track_unavailable: MagicMock,
) -> MockConfigEntry:
    """Set up the integration after freezing time, so polls can be stepped."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.anova_ble.bluetooth.async_ble_device_from_address",
        return_value=ANOVA_DISCOVERY_INFO.device,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    return mock_config_entry


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(seconds)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _advertise(mock_register_advertisement_callback: MagicMock) -> None:
    mock_register_advertisement_callback.call_args.args[1](ANOVA_DISCOVERY_INFO)


async def test_stopped_disconnects_after_each_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    frozen_entry: MockConfigEntry,
    mock_anova: MagicMock,
) -> None:
    """Test a stopped cooker is polled rarely and the connection is closed."""
    mock_anova.async_disconnect.assert_awaited_once()

    await _advance(hass, freezer, RUNNING_SECONDS)
    assert mock_anova.async_get_state.await_count == 1

    await _advance(hass, freezer, IDLE_SECONDS)
    assert mock_anova.async_get_state.await_count == 2
    assert mock_anova.async_disconnect.await_count == 2


async def test_running_keeps_connection(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    frozen_entry: MockConfigEntry,
    mock_anova: MagicMock,
) -> None:
    """Test a running cooker keeps its connection and is polled often."""
    mock_anova.async_get_state.return_value = RUNNING_STATE
    mock_anova.async_disconnect.reset_mock()

    await _advance(hass, freezer, IDLE_SECONDS)
    assert mock_anova.async_get_state.await_count == 2
    assert hass.states.get(ENTITY_ID).state == "heat"

    await _advance(hass, freezer, RUNNING_SECONDS)
    assert mock_anova.async_get_state.await_count == 3
    mock_anova.async_disconnect.assert_not_called()


async def test_poll_error_returns_to_idle_polling(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    frozen_entry: MockConfigEntry,
    mock_anova: MagicMock,
) -> None:
    """Test a failed poll makes the entity unavailable and drops to idle polling."""
    mock_anova.async_get_state.return_value = RUNNING_STATE
    await _advance(hass, freezer, IDLE_SECONDS)

    mock_anova.async_get_state.side_effect = AnovaBLEError("boom")
    await _advance(hass, freezer, RUNNING_SECONDS)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    await _advance(hass, freezer, RUNNING_SECONDS)
    assert mock_anova.async_get_state.await_count == 3


async def test_not_in_range_skips_connecting(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    frozen_entry: MockConfigEntry,
    mock_anova: MagicMock,
    mock_address_present: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test no connection is tried while the cooker is not advertising."""
    mock_address_present.return_value = False
    await _advance(hass, freezer, IDLE_SECONDS)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert mock_anova.async_get_state.await_count == 1
    # Out of range is expected, so it is not logged as an error.
    assert "not in range" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_connected_skips_range_check(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    frozen_entry: MockConfigEntry,
    mock_anova: MagicMock,
    mock_address_present: MagicMock,
) -> None:
    """Test a connected cooker is polled although it no longer advertises."""
    mock_anova.is_connected = True
    mock_address_present.return_value = False
    await _advance(hass, freezer, IDLE_SECONDS)
    assert mock_anova.async_get_state.await_count == 2
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_advertisement_after_failure_polls(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    frozen_entry: MockConfigEntry,
    mock_anova: MagicMock,
    mock_register_advertisement_callback: MagicMock,
) -> None:
    """Test advertisements after a failed poll trigger one poll right away."""
    mock_anova.async_get_state.side_effect = AnovaBLEError("boom")
    await _advance(hass, freezer, IDLE_SECONDS)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    mock_anova.async_get_state.side_effect = None

    _advertise(mock_register_advertisement_callback)
    _advertise(mock_register_advertisement_callback)
    await hass.async_block_till_done()
    assert mock_anova.async_get_state.await_count == 3
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_advertisement_recovery_is_limited(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    frozen_entry: MockConfigEntry,
    mock_anova: MagicMock,
    mock_register_advertisement_callback: MagicMock,
    mock_track_unavailable: MagicMock,
) -> None:
    """Test a cooker that advertises but does not answer is left to idle polls."""
    mock_anova.async_get_state.side_effect = AnovaBLEError("boom")
    await _advance(hass, freezer, IDLE_SECONDS)
    assert mock_anova.async_get_state.await_count == 2

    for _ in range(MAX_RECOVERY_ATTEMPTS + 2):
        _advertise(mock_register_advertisement_callback)
        # Past the refresh debouncer's cooldown.
        await _advance(hass, freezer, 11)
    assert mock_anova.async_get_state.await_count == 2 + MAX_RECOVERY_ATTEMPTS

    # Once the cooker has left range, it is retried again when it returns.
    mock_track_unavailable.call_args.args[1](ANOVA_DISCOVERY_INFO)
    _advertise(mock_register_advertisement_callback)
    await _advance(hass, freezer, 11)
    assert mock_anova.async_get_state.await_count == 3 + MAX_RECOVERY_ATTEMPTS

    mock_anova.async_get_state.side_effect = None
    await _advance(hass, freezer, IDLE_SECONDS)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_advertisement_while_available_does_not_poll(
    hass: HomeAssistant,
    frozen_entry: MockConfigEntry,
    mock_anova: MagicMock,
    mock_register_advertisement_callback: MagicMock,
) -> None:
    """Test advertisements do not poll while polls succeed."""
    _advertise(mock_register_advertisement_callback)
    await hass.async_block_till_done()
    assert mock_anova.async_get_state.await_count == 1


async def test_bluetooth_event_updates_device(
    hass: HomeAssistant,
    frozen_entry: MockConfigEntry,
    mock_anova: MagicMock,
    mock_register_callback: MagicMock,
) -> None:
    """Test a new path to the cooker, e.g. a closer proxy, is used next time."""
    mock_register_callback.call_args.args[1](
        ANOVA_DISCOVERY_INFO, BluetoothChange.ADVERTISEMENT
    )
    mock_anova.set_ble_device.assert_called_once_with(ANOVA_DISCOVERY_INFO.device)
    assert mock_anova.async_get_state.await_count == 1
