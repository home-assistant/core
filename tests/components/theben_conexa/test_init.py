"""Tests for the Theben Conexa coordinator."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import call, patch

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from theben_conexa_smgw import UnexpectedReturnCode

from homeassistant.components.theben_conexa.const import CONF_QUERY_OFFSET
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from tests.test_setup import FrozenDateTimeFactory


async def test_coordinator_client_creation_is_serialized(
    hass: HomeAssistant,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test client creation for entries with the same host is serialized."""
    second_entry = MockConfigEntry(
        domain=mock_config_entry.domain,
        unique_id="second-entry",
        data=mock_config_entry.data,
    )
    mock_config_entry.add_to_hass(hass)
    second_entry.add_to_hass(hass)
    active_requests = 0
    max_active_requests = 0

    async def contact_gateway(*args: object) -> object:
        nonlocal active_requests, max_active_requests
        active_requests += 1
        max_active_requests = max(max_active_requests, active_requests)
        try:
            await asyncio.sleep(0.01)
            return mock_conexa_smgw.client
        finally:
            active_requests -= 1

    mock_conexa_smgw.network.side_effect = contact_gateway
    mock_conexa_smgw.create.side_effect = contact_gateway
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert second_entry.state is ConfigEntryState.LOADED
    assert max_active_requests == 1
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert await hass.config_entries.async_unload(second_entry.entry_id)


async def test_coordinator_initial_refreshes_are_serialized(
    hass: HomeAssistant,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test config entry initial refreshes serialize requests."""
    second_entry = MockConfigEntry(
        domain=mock_config_entry.domain,
        unique_id="second-entry",
        data=mock_config_entry.data,
    )
    mock_config_entry.add_to_hass(hass)
    second_entry.add_to_hass(hass)

    active_requests = 0
    max_active_requests = 0
    request_started: list[float] = []
    loop = asyncio.get_running_loop()

    async def get_latest_values() -> dict[str, object]:
        nonlocal active_requests, max_active_requests
        active_requests += 1
        max_active_requests = max(max_active_requests, active_requests)
        request_started.append(loop.time())
        try:
            await asyncio.sleep(0.01)
            return {}
        finally:
            active_requests -= 1

    mock_conexa_smgw.client.getLatestValues.side_effect = get_latest_values

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert second_entry.state is ConfigEntryState.LOADED
    assert max_active_requests == 1
    assert request_started[1] - request_started[0] >= 0.5
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert await hass.config_entries.async_unload(second_entry.entry_id)


async def test_coordinator_initial_refreshes_for_different_hosts_are_not_serialized(
    hass: HomeAssistant,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test config entry initial refreshes use independent host locks."""
    second_entry = MockConfigEntry(
        domain=mock_config_entry.domain,
        unique_id="second-entry",
        data={**mock_config_entry.data, CONF_HOST: "2.2.2.2"},
    )
    mock_config_entry.add_to_hass(hass)
    second_entry.add_to_hass(hass)
    active_requests = 0
    max_active_requests = 0
    requests_started = asyncio.Barrier(2)

    async def get_latest_values() -> dict[str, object]:
        nonlocal active_requests, max_active_requests
        active_requests += 1
        max_active_requests = max(max_active_requests, active_requests)
        try:
            await asyncio.wait_for(requests_started.wait(), timeout=1)
            return {}
        finally:
            active_requests -= 1

    mock_conexa_smgw.client.getLatestValues.side_effect = get_latest_values

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert second_entry.state is ConfigEntryState.LOADED
    assert max_active_requests == 2
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert await hass.config_entries.async_unload(second_entry.entry_id)


async def test_setup_entry_initializes_correctly(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup initializes runtime coordinator data and schedules updates."""
    now = datetime(2026, 8, 6, 12, 33, 5, tzinfo=UTC)
    freezer.move_to(now)

    mock_config_entry.add_to_hass(hass)
    query_started = asyncio.Event()

    async def get_latest_values() -> dict[str, object]:
        query_started.set()
        return {}

    mock_conexa_smgw.client.getLatestValues.side_effect = get_latest_values
    setup_task = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await query_started.wait()
    # getLatestValues sleeps for 0.5 seconds, so we need to advance the freezer to allow the task to complete
    freezer.tick(1)
    assert await setup_task
    await hass.async_block_till_done()

    scheduled_call_count = mock_conexa_smgw.client.getLatestValues.call_count

    query_started.clear()
    freezer.tick(timedelta(minutes=12, seconds=35))

    async_fire_time_changed(hass)
    await query_started.wait()
    freezer.tick(1)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        mock_conexa_smgw.client.getLatestValues.call_count == scheduled_call_count + 1
    )

    # Unload to confirm the scheduled poll is cancelled and does not fire again.
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        mock_conexa_smgw.client.getLatestValues.call_count == scheduled_call_count + 1
    )


async def test_setup_entry_not_ready_when_gateway_unreachable(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup retries when gateway is unreachable and no entities are created."""
    mock_config_entry.add_to_hass(hass)

    mock_conexa_smgw.network.side_effect = TimeoutError
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert (
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
        == []
    )


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(TimeoutError, id="timeout"),
        pytest.param(aiohttp.ServerDisconnectedError, id="server-disconnected"),
    ],
)
async def test_setup_entry_auth_failed_starts_reauth(
    hass: HomeAssistant,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
    side_effect: type[Exception],
) -> None:
    """Test a reachable gateway rejecting the credentials starts a reauth flow."""
    mock_config_entry.add_to_hass(hass)

    mock_conexa_smgw.create.side_effect = side_effect
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


async def test_setup_entry_not_ready_on_unexpected_reply(
    hass: HomeAssistant,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup retries without reauth when the gateway replies unexpectedly."""
    mock_config_entry.add_to_hass(hass)

    mock_conexa_smgw.create.side_effect = UnexpectedReturnCode("boom")
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.config_entries.flow.async_progress() == []


async def test_scheduled_update_unexpected_reply(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an unexpected reply during a scheduled poll marks the update failed."""
    freezer.move_to(datetime(2026, 8, 6, 12, 33, 5, tzinfo=UTC))
    mock_config_entry.add_to_hass(hass)

    query_started = asyncio.Event()

    async def get_latest_values() -> dict[str, object]:
        query_started.set()
        return {}

    mock_conexa_smgw.client.getLatestValues.side_effect = get_latest_values
    setup_task = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await query_started.wait()
    # getLatestValues sleeps for 0.5 seconds, so we need to advance the freezer to allow the task to complete
    freezer.tick(1)
    assert await setup_task
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.last_update_success

    async def unexpected_return() -> dict[str, object]:
        query_started.set()
        raise UnexpectedReturnCode("boom")

    query_started.clear()
    mock_conexa_smgw.client.getLatestValues.side_effect = unexpected_return
    freezer.tick(timedelta(minutes=12, seconds=35))
    async_fire_time_changed(hass)
    await query_started.wait()
    freezer.tick(1)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_conexa_smgw.client.getLatestValues.call_count == 2
    assert not mock_config_entry.runtime_data.last_update_success
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.config_entries.flow.async_progress() == []


async def test_setup_entry_with_offset(
    hass: HomeAssistant,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup with query offset delays startup and adjusts schedule."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_QUERY_OFFSET: 15}
    )

    with (
        patch("homeassistant.components.theben_conexa.asyncio.sleep") as mock_sleep,
        patch(
            "homeassistant.components.theben_conexa.coordinator.async_track_utc_time_change"
        ) as mock_track,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_sleep.mock_calls[0] == call(15)
        mock_track.assert_called_once()
        _, kwargs = mock_track.call_args
        assert kwargs["minute"] == [0, 15, 30, 45]
        assert kwargs["second"] == 55


async def test_setup_entry_with_minute_wrap_offset(
    hass: HomeAssistant,
    mock_conexa_smgw: SimpleNamespace,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup with query offset wrapping past the minute boundary."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_QUERY_OFFSET: 30}
    )

    with (
        patch("homeassistant.components.theben_conexa.asyncio.sleep") as mock_sleep,
        patch(
            "homeassistant.components.theben_conexa.coordinator.async_track_utc_time_change"
        ) as mock_track,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_sleep.mock_calls[0] == call(30)
        mock_track.assert_called_once()
        _, kwargs = mock_track.call_args
        assert kwargs["minute"] == [1, 16, 31, 46]
        assert kwargs["second"] == 10
