"""Test the lock mode on local Mill devices."""

from datetime import timedelta
from unittest.mock import MagicMock, call

from aiohttp import ClientConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.mill.const import CLOUD
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import setup_integration

LOCK_MODE = "select.mill_heatergen3panel_lock_mode"


async def select_option(hass: HomeAssistant, option: str) -> None:
    """Select a lock mode through Home Assistant."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: LOCK_MODE, SelectServiceArgument.OPTION: option},
        blocking=True,
    )


async def test_disabled_default(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Register a single disabled configuration entity on the heater."""
    entity = entity_registry.async_get(LOCK_MODE)
    assert entity == snapshot
    assert (
        entity.device_id
        == entity_registry.async_get("climate.mill_heatergen3panel").device_id
    )
    assert hass.states.get(LOCK_MODE) is None
    entity_registry.async_update_entity(LOCK_MODE, disabled_by=None)
    assert await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(LOCK_MODE) == snapshot
    mock_mill_local_client.set_child_lock.assert_not_awaited()
    mock_mill_local_client.set_commercial_lock.assert_not_awaited()
    mock_mill_local_client.fetch_child_lock.assert_not_awaited()
    mock_mill_local_client.fetch_commercial_lock.assert_not_awaited()


@pytest.mark.parametrize("lock_state", [None, "Unknown"])
async def test_unsupported_lock(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    entity_registry: er.EntityRegistry,
    lock_state: str | None,
) -> None:
    """Only create a lock mode when the local device reports support."""
    mock_mill_local_client.fetch_heater_and_sensor_data.return_value = {
        **mock_mill_local_client.fetch_heater_and_sensor_data.return_value,
        "lock_active": lock_state,
    }
    await setup_integration(hass, mock_config_entry)
    assert entity_registry.async_get(LOCK_MODE) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
@pytest.mark.parametrize(
    ("start", "option", "reported", "setter"),
    [
        pytest.param(
            "No lock",
            "child_lock",
            "Child lock",
            "set_child_lock",
            id="enable-child",
        ),
        pytest.param(
            "No lock",
            "commercial_lock",
            "Commercial lock",
            "set_commercial_lock",
            id="enable-commercial",
        ),
        pytest.param(
            "Child lock",
            "commercial_lock",
            "Commercial lock",
            "set_commercial_lock",
            id="child-to-commercial",
        ),
        pytest.param(
            "Commercial lock",
            "child_lock",
            "Child lock",
            "set_child_lock",
            id="commercial-to-child",
        ),
    ],
)
async def test_select_lock(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    start: str,
    option: str,
    reported: str,
    setter: str,
) -> None:
    """Select either lock directly and confirm it with a fresh status read."""
    fetch = mock_mill_local_client.fetch_heater_and_sensor_data
    fetch.return_value = {**fetch.return_value, "lock_active": start}
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    mock_mill_local_client.reset_mock()
    fetch.return_value = {**fetch.return_value, "lock_active": reported}
    await select_option(hass, option)
    mock_mill_local_client.assert_has_calls(
        [getattr(call, setter)(True), call.fetch_heater_and_sensor_data()]
    )
    assert (
        mock_mill_local_client.set_child_lock.await_count
        + mock_mill_local_client.set_commercial_lock.await_count
        == 1
    )
    assert hass.states.get(LOCK_MODE).state == option


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
@pytest.mark.parametrize(
    ("active", "setter"),
    [
        pytest.param("Child lock", "set_child_lock", id="child"),
        pytest.param("Commercial lock", "set_commercial_lock", id="commercial"),
    ],
)
async def test_clear_active_lock(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    active: str,
    setter: str,
) -> None:
    """Clear the lock that is currently active even when the cached mode is stale."""
    assert hass.states.get(LOCK_MODE).state == "no_lock"
    fetch = mock_mill_local_client.fetch_heater_and_sensor_data
    fetch.side_effect = [
        {**fetch.return_value, "lock_active": active},
        {**fetch.return_value, "lock_active": "No lock"},
    ]
    mock_mill_local_client.reset_mock()
    await select_option(hass, "no_lock")
    mock_mill_local_client.assert_has_calls(
        [getattr(call, setter)(False), call.fetch_heater_and_sensor_data()]
    )
    assert fetch.await_count == 2
    assert (
        mock_mill_local_client.set_child_lock.await_count
        + mock_mill_local_client.set_commercial_lock.await_count
        == 1
    )
    assert hass.states.get(LOCK_MODE).state == "no_lock"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_already_unlocked(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Selecting no lock on an unlocked heater only reads its state."""
    mock_mill_local_client.reset_mock()
    await select_option(hass, "no_lock")
    mock_mill_local_client.fetch_heater_and_sensor_data.assert_awaited_once()
    mock_mill_local_client.set_child_lock.assert_not_awaited()
    mock_mill_local_client.set_commercial_lock.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(None, id="unknown-mode"),
        pytest.param(ClientConnectionError(), id="read-failed"),
    ],
)
async def test_clear_with_unavailable_status(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    error: ClientConnectionError | None,
) -> None:
    """A failed or unrecognized status read must not clear either lock."""
    fetch = mock_mill_local_client.fetch_heater_and_sensor_data
    original = fetch.return_value
    fetch.return_value = {**original, "lock_active": "Unknown"}
    fetch.side_effect = error
    with pytest.raises(HomeAssistantError, match="Could not determine"):
        await select_option(hass, "no_lock")
    assert hass.states.get(LOCK_MODE).state == STATE_UNAVAILABLE
    mock_mill_local_client.set_child_lock.assert_not_awaited()
    mock_mill_local_client.set_commercial_lock.assert_not_awaited()
    fetch.side_effect = None
    fetch.return_value = original
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    assert hass.states.get(LOCK_MODE).state == "no_lock"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
@pytest.mark.parametrize("error", [ClientConnectionError(), TimeoutError()])
async def test_write_failure(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    error: Exception,
) -> None:
    """Surface a failed write without changing the selected option."""
    mock_mill_local_client.set_child_lock.side_effect = error
    with pytest.raises(HomeAssistantError, match="Could not change"):
        await select_option(hass, "child_lock")
    assert hass.states.get(LOCK_MODE).state == "no_lock"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
@pytest.mark.parametrize("readback", ["No lock", "Commercial lock", "Unknown"])
async def test_unconfirmed_write(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    readback: str,
) -> None:
    """Reject a successful write when control status does not confirm the mode."""
    fetch = mock_mill_local_client.fetch_heater_and_sensor_data
    fetch.return_value = {**fetch.return_value, "lock_active": readback}
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await select_option(hass, "child_lock")


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_failed_readback(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Report a failed status read after a successful write as a read failure."""
    mock_mill_local_client.fetch_heater_and_sensor_data.side_effect = (
        ClientConnectionError()
    )
    with pytest.raises(HomeAssistantError, match="Could not determine"):
        await select_option(hass, "child_lock")
    mock_mill_local_client.set_child_lock.assert_awaited_once_with(True)


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize("connection_type", [CLOUD])
async def test_no_cloud_lock_mode(
    init_integration: MockConfigEntry, entity_registry: er.EntityRegistry
) -> None:
    """Keep the local lock mode off cloud devices."""
    entries = er.async_entries_for_config_entry(
        entity_registry, init_integration.entry_id
    )
    assert entries
    assert not any(entry.translation_key == "lock_mode" for entry in entries)
