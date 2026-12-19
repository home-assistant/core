"""Tests for the VeSync coordinator."""

from datetime import timedelta
import time
from unittest.mock import AsyncMock, Mock

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import async_fire_time_changed
from pyvesync import VeSync
from pyvesync.utils.errors import VeSyncError, VeSyncLoginError

from homeassistant.components.vesync.const import (
    UPDATE_INTERVAL,
    UPDATE_INTERVAL_ENERGY,
    UPDATE_INTERVAL_FIRMWARE,
)
from homeassistant.components.vesync.coordinator import VeSyncDataCoordinator
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed


async def test_should_update_energy(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test energy data is only refreshed once per interval."""
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)

    # Nothing fetched yet
    assert coordinator.should_update_energy()

    coordinator.update_time = time.time()
    assert not coordinator.should_update_energy()

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_ENERGY - 1))
    assert not coordinator.should_update_energy()

    freezer.tick(timedelta(seconds=1))
    assert coordinator.should_update_energy()


async def test_firmware_checked_once_per_interval(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test firmware is checked at setup and then once per interval."""
    manager.check_firmware = AsyncMock()
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    config_entry.runtime_data.async_add_listener(lambda: None)
    assert manager.check_firmware.call_count == 1

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert manager.check_firmware.call_count == 1

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_FIRMWARE))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert manager.check_firmware.call_count == 2


async def test_update_failed_on_vesync_error(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test VeSync errors are surfaced as update failures."""
    manager.update_all_devices = AsyncMock(side_effect=VeSyncError("API failure"))
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)
    coordinator.async_add_listener(lambda: None)

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == "update_failed"


async def test_reauth_started_on_login_error(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    outlet: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a login error while polling starts a reauth flow."""
    manager.devices.outlets.append(outlet)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # update_all_devices logs device errors, so update_energy is what can raise
    outlet.update_energy = AsyncMock(side_effect=VeSyncLoginError("Login failed"))

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_ENERGY))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    flows = list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"


async def test_mfa_session_refresh_is_persisted(
    hass: HomeAssistant, config_entry: ConfigEntry, manager: VeSync
) -> None:
    """Store renewed MFA session credentials without reloading the entry."""
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "session_token": "old-session",
            "account_id": "account_id",
            "country_code": "HU",
            "current_region": "EU",
        },
    )
    manager.output_credentials_dict.return_value = {
        "token": "new-session",
        "account_id": "account_id",
        "country_code": "HU",
        "current_region": "EU",
    }
    coordinator = VeSyncDataCoordinator(hass, config_entry, manager)
    manager.update_all_devices = AsyncMock()
    await coordinator._async_update_data()
    assert config_entry.data["session_token"] == "new-session"
