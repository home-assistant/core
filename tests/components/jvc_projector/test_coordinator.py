"""Tests for JVC Projector config entry."""

from datetime import timedelta
import logging
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from jvcprojector import (
    JvcProjectorCommandError,
    JvcProjectorConnectionError,
    JvcProjectorTimeoutError,
    command as cmd,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.jvc_projector.const import DOMAIN
from homeassistant.components.jvc_projector.coordinator import (
    INTERVAL_FAST,
    INTERVAL_SLOW,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.update_coordinator import UpdateFailedUnreachable
from homeassistant.util.dt import utcnow

from . import MOCK_MAC

STATUS_ENTITY_ID = "sensor.jvc_projector_status"


@pytest.mark.parametrize(
    "mock_device",
    [{"fixture": "standby"}],
    indirect=True,
)
async def test_coordinator_update(
    hass: HomeAssistant,
    mock_device: AsyncMock,
    mock_integration: MockConfigEntry,
) -> None:
    """Test coordinator update runs."""
    async_fire_time_changed(
        hass, utcnow() + timedelta(seconds=INTERVAL_SLOW.seconds + 1)
    )
    await hass.async_block_till_done()
    coordinator = mock_integration.runtime_data
    assert coordinator.update_interval == INTERVAL_SLOW


async def test_coordinator_device_on(
    hass: HomeAssistant,
    mock_device: AsyncMock,
    mock_integration: MockConfigEntry,
) -> None:
    """Test coordinator changes update interval when device is on."""
    coordinator = mock_integration.runtime_data
    assert coordinator.update_interval == INTERVAL_FAST


@pytest.mark.parametrize(
    "mock_device",
    [
        pytest.param(
            {"fixture_override": {cmd.Power: JvcProjectorTimeoutError}}, id="timeout"
        ),
        pytest.param(
            {"fixture_override": {cmd.Power: JvcProjectorConnectionError}},
            id="connection",
        ),
    ],
    indirect=True,
)
async def test_coordinator_setup_connect_error(
    hass: HomeAssistant,
    mock_device: AsyncMock,
    mock_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test coordinator connect error."""
    assert mock_integration.state is ConfigEntryState.SETUP_RETRY
    # The integration is set up in a fixture, so its logs are in the setup phase.
    assert not [r for r in caplog.get_records("setup") if r.levelno >= logging.ERROR]


async def test_coordinator_connection_error_during_update(
    hass: HomeAssistant,
    mock_device: AsyncMock,
    mock_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a connection error marks entities unavailable without retries or errors."""
    assert mock_integration.state is ConfigEntryState.LOADED
    state = hass.states.get(STATUS_ENTITY_ID)
    assert state is not None
    assert state.state == "on"

    initial_get = mock_device.get.side_effect
    mock_device.get.reset_mock()
    mock_device.get.side_effect = JvcProjectorConnectionError("network unreachable")

    # Sleep 0 so a regression that retries finishes under the frozen clock.
    with patch("homeassistant.components.jvc_projector.coordinator.TIMEOUT_SLEEP", 0):
        freezer.tick(INTERVAL_FAST + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_device.get.call_count == 1
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "is unavailable: network unreachable" in caplog.text
    assert isinstance(
        mock_integration.runtime_data.last_exception, UpdateFailedUnreachable
    )
    state = hass.states.get(STATUS_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    mock_device.get.side_effect = initial_get
    freezer.tick(INTERVAL_FAST + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(STATUS_ENTITY_ID)
    assert state is not None
    assert state.state == "on"


@pytest.mark.parametrize(
    "mock_device",
    [{"fixture_override": {cmd.Power: JvcProjectorCommandError}}],
    indirect=True,
)
async def test_coordinator_setup_power_command_error(
    hass: HomeAssistant,
    mock_device: AsyncMock,
    mock_integration: MockConfigEntry,
) -> None:
    """Test coordinator fails setup when Power command errors with no cached value."""
    assert mock_integration.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "mock_device",
    [{"fixture_override": {cmd.Input: JvcProjectorCommandError}}],
    indirect=True,
)
async def test_coordinator_command_error_keeps_other_entities_available(
    hass: HomeAssistant,
    mock_device: AsyncMock,
    mock_integration: MockConfigEntry,
) -> None:
    """Test a failing command does not take every entity offline."""
    assert mock_integration.state is ConfigEntryState.LOADED

    coordinator = mock_integration.runtime_data
    assert coordinator.last_update_success is True

    power = hass.states.get(STATUS_ENTITY_ID)
    assert power is not None
    assert power.state == "on"

    light_time = hass.states.get("sensor.jvc_projector_light_time")
    assert light_time is not None
    assert light_time.state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "mock_device",
    [{"fixture_override": {cmd.Version: JvcProjectorTimeoutError}}],
    indirect=True,
)
async def test_coordinator_version_timeout_recovers_and_updates_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_device: AsyncMock,
    mock_integration: MockConfigEntry,
) -> None:
    """Test a version timeout does not prevent setup and later recovers."""
    assert mock_integration.state is ConfigEntryState.LOADED

    initial_get = mock_device.get.side_effect

    async def recover_version(command) -> str:
        if command is cmd.Version:
            return "0301PJ"
        return await initial_get(command)

    mock_device.get.side_effect = recover_version

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, format_mac(MOCK_MAC)), mock_integration.entry_id
    )
    assert device is not None
    assert device.sw_version is None

    async_fire_time_changed(
        hass, utcnow() + timedelta(seconds=INTERVAL_FAST.seconds + 1)
    )
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, format_mac(MOCK_MAC)), mock_integration.entry_id
    )
    assert device is not None
    assert device.sw_version == "3.01"
