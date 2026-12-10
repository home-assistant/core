"""Test local Mill lock controls through Home Assistant."""

from datetime import timedelta
from unittest.mock import AsyncMock, call

from aiohttp import ClientConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

CHILD = "switch.mill_heatergen3panel_child_lock"
COMMERCIAL = "switch.mill_heatergen3panel_commercial_lock"


async def test_disabled_defaults(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Register both controls on the existing device without changing locks."""
    child = entity_registry.async_get(CHILD)
    commercial = entity_registry.async_get(COMMERCIAL)
    assert child == snapshot
    assert commercial == snapshot
    assert (
        child.device_id
        == entity_registry.async_get("climate.mill_heatergen3panel").device_id
    )
    assert child.device_id == commercial.device_id
    assert hass.states.get(CHILD) is None
    assert hass.states.get(COMMERCIAL) is None
    mock_local_api.set_child_lock.assert_not_awaited()
    mock_local_api.set_commercial_lock.assert_not_awaited()
    mock_local_api.fetch_child_lock.assert_not_awaited()
    mock_local_api.fetch_commercial_lock.assert_not_awaited()
    assert await hass.config_entries.async_unload(setup_local.entry_id)


@pytest.mark.parametrize("lock_state", [None, "Unknown"])
async def test_unsupported_locks(
    hass: HomeAssistant,
    mock_local_entry: MockConfigEntry,
    mock_local_api: AsyncMock,
    entity_registry: er.EntityRegistry,
    lock_state: str | None,
) -> None:
    """Do not expose controls without a supported lock status."""
    mock_local_api.fetch_heater_and_sensor_data.return_value = {
        **mock_local_api.fetch_heater_and_sensor_data.return_value,
        "lock_active": lock_state,
    }
    mock_local_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_local_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(CHILD) is None
    assert entity_registry.async_get(COMMERCIAL) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("lock_state", "child", "commercial"),
    [
        ("No lock", STATE_OFF, STATE_OFF),
        ("Child lock", STATE_ON, STATE_OFF),
        ("Commercial lock", STATE_OFF, STATE_ON),
        ("Unknown", STATE_UNAVAILABLE, STATE_UNAVAILABLE),
    ],
)
async def test_lock_states(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    lock_state: str,
    child: str,
    commercial: str,
) -> None:
    """Both switches follow the device's mutually exclusive lock state."""
    mock_local_api.fetch_heater_and_sensor_data.return_value = {
        **mock_local_api.fetch_heater_and_sensor_data.return_value,
        "lock_active": lock_state,
    }
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    assert hass.states.get(CHILD).state == child
    assert hass.states.get(COMMERCIAL).state == commercial


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("entity_id", "method", "lock_state"),
    [
        (CHILD, "set_child_lock", "Child lock"),
        (COMMERCIAL, "set_commercial_lock", "Commercial lock"),
    ],
)
async def test_set_lock(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    entity_id: str,
    method: str,
    lock_state: str,
) -> None:
    """Turn locks on and off with immediate readback, including consecutive calls."""
    mock_local_api.fetch_heater_and_sensor_data.return_value = {
        **mock_local_api.fetch_heater_and_sensor_data.return_value,
        "lock_active": lock_state,
    }
    await hass.services.async_call(
        SWITCH_DOMAIN, "turn_on", {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    getattr(mock_local_api, method).assert_awaited_once_with(True)
    mock_local_api.assert_has_calls(
        [getattr(call, method)(True), call.fetch_heater_and_sensor_data()]
    )
    assert hass.states.get(entity_id).state == STATE_ON
    mock_local_api.fetch_heater_and_sensor_data.return_value = {
        **mock_local_api.fetch_heater_and_sensor_data.return_value,
        "lock_active": "No lock",
    }
    await hass.services.async_call(
        SWITCH_DOMAIN, "turn_off", {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    getattr(mock_local_api, method).assert_awaited_with(False)
    mock_local_api.assert_has_calls(
        [getattr(call, method)(False), call.fetch_heater_and_sensor_data()]
    )
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("error", [ClientConnectionError(), TimeoutError()])
@pytest.mark.parametrize(
    ("entity_id", "method"),
    [(CHILD, "set_child_lock"), (COMMERCIAL, "set_commercial_lock")],
)
async def test_write_failure(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    entity_id: str,
    method: str,
    error: Exception,
) -> None:
    """Report failed writes without an optimistic state change."""
    getattr(mock_local_api, method).side_effect = error
    with pytest.raises(HomeAssistantError, match="Could not change"):
        await hass.services.async_call(
            SWITCH_DOMAIN, "turn_on", {ATTR_ENTITY_ID: entity_id}, blocking=True
        )
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("lock_state", ["No lock", "Unknown"])
async def test_unconfirmed_write(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    lock_state: str,
) -> None:
    """Report an unconfirmed or invalid readback as a failed action."""
    mock_local_api.fetch_heater_and_sensor_data.return_value = {
        **mock_local_api.fetch_heater_and_sensor_data.return_value,
        "lock_active": lock_state,
    }
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await hass.services.async_call(
            SWITCH_DOMAIN, "turn_on", {ATTR_ENTITY_ID: CHILD}, blocking=True
        )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_poll_failure_and_recovery(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
) -> None:
    """Communication failure makes locks unavailable and subsequent polling recovers."""
    mock_local_api.fetch_heater_and_sensor_data.side_effect = ClientConnectionError()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    assert hass.states.get(CHILD).state == STATE_UNAVAILABLE
    assert hass.states.get(COMMERCIAL).state == STATE_UNAVAILABLE
    mock_local_api.fetch_heater_and_sensor_data.side_effect = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()
    assert hass.states.get(CHILD).state == STATE_OFF


async def test_enabled_setting_survives_reload(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Reload an enabled control without writing a default to the heater."""
    entity_registry.async_update_entity(CHILD, disabled_by=None)
    assert await hass.config_entries.async_reload(setup_local.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(CHILD).state == STATE_OFF
    mock_local_api.set_child_lock.assert_not_awaited()
    mock_local_api.set_commercial_lock.assert_not_awaited()


@pytest.mark.usefixtures("recorder_mock")
async def test_no_cloud_local_controls(
    setup_cloud: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Do not add local controls to cloud devices."""
    entries = er.async_entries_for_config_entry(entity_registry, setup_cloud.entry_id)
    assert not [entry for entry in entries if entry.domain == SWITCH_DOMAIN]
