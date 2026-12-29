"""Test the wmspro coordinator."""

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.wmspro.coordinator import WebControlProCoordinator
from homeassistant.core import HomeAssistant

from . import setup_config_entry, unload_config_entry


@pytest.mark.parametrize(
    ("complete", "expected_reads"),
    [(True, 1), (False, 3)],
)
@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_awning.json")],
    indirect=True,
)
async def test_destination_follow_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    complete: bool,
    expected_reads: int,
) -> None:
    """Test that a follow-up only refreshes its destination."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    first_dest, second_dest = coordinator.hub.dests.values()

    with (
        patch.object(first_dest, "refresh", return_value=True) as first_refresh,
        patch.object(second_dest, "refresh", return_value=True) as second_refresh,
        patch(
            "homeassistant.components.wmspro.coordinator.asyncio.sleep",
            new_callable=AsyncMock,
        ),
    ):
        coordinator.async_schedule_destination_refresh(
            first_dest, lambda: complete, max_reads=3
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert first_refresh.await_count == expected_reads
    second_refresh.assert_not_awaited()


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_awning.json")],
    indirect=True,
)
async def test_debounces_destination_availability(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
) -> None:
    """Test that one failed read does not make a destination unavailable."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator: WebControlProCoordinator = mock_config_entry.runtime_data
    dest = next(iter(coordinator.hub.dests.values()))
    assert coordinator.destination_available(dest)

    with patch.object(dest, "refresh", return_value=False):
        await coordinator.async_refresh_destination(dest)
        assert coordinator.destination_available(dest)
        await coordinator.async_refresh_destination(dest)
        assert coordinator.destination_available(dest)
        await coordinator.async_refresh_destination(dest)
        assert not coordinator.destination_available(dest)


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_awning.json")],
    indirect=True,
)
async def test_handles_destination_refresh_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
) -> None:
    """Test that a connection error is handled as a failed destination read."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator: WebControlProCoordinator = mock_config_entry.runtime_data
    dest = next(iter(coordinator.hub.dests.values()))

    with patch.object(dest, "refresh", side_effect=TimeoutError):
        assert not await coordinator.async_refresh_destination(dest)

    assert coordinator.destination_available(dest)


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_awning.json")],
    indirect=True,
)
async def test_failed_destination_requeued_last(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
) -> None:
    """Test that a failed destination is polled after successful ones."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator: WebControlProCoordinator = mock_config_entry.runtime_data
    first_dest, second_dest = coordinator.hub.dests.values()
    refresh_order: list[int] = []

    async def refresh_first(**_kwargs) -> bool:
        refresh_order.append(first_dest.id)
        return False

    async def refresh_second(**_kwargs) -> bool:
        refresh_order.append(second_dest.id)
        return True

    with (
        patch.object(first_dest, "refresh", side_effect=refresh_first),
        patch.object(second_dest, "refresh", side_effect=refresh_second),
    ):
        await coordinator._async_update_data()
        refresh_order.clear()
        await coordinator._async_update_data()

    assert refresh_order == [second_dest.id, first_dest.id]


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_awning.json")],
    indirect=True,
)
async def test_coordinator_skips_destination_with_follow_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
) -> None:
    """Test that the normal cycle skips a destination with a follow-up."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator: WebControlProCoordinator = mock_config_entry.runtime_data
    first_dest, second_dest = coordinator.hub.dests.values()

    async def wait_for_cancel(_delay: float) -> None:
        await asyncio.Event().wait()

    with (
        patch.object(first_dest, "refresh") as first_refresh,
        patch.object(second_dest, "refresh", return_value=True) as second_refresh,
        patch(
            "homeassistant.components.wmspro.coordinator.asyncio.sleep",
            side_effect=wait_for_cancel,
        ),
    ):
        coordinator.async_schedule_destination_refresh(first_dest)
        await coordinator._async_update_data()

    first_refresh.assert_not_awaited()
    second_refresh.assert_awaited_once()
    coordinator.async_cancel_destination_follow_up(first_dest)


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_awning.json")],
    indirect=True,
)
async def test_new_command_replaces_destination_follow_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
) -> None:
    """Test that a new command replaces a destination follow-up."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator: WebControlProCoordinator = mock_config_entry.runtime_data
    dest = next(iter(coordinator.hub.dests.values()))
    continue_destination_follow_up = asyncio.Event()

    async def wait_for_test(_delay: float) -> None:
        await continue_destination_follow_up.wait()

    with (
        patch.object(dest, "refresh", return_value=True) as dest_refresh,
        patch(
            "homeassistant.components.wmspro.coordinator.asyncio.sleep",
            side_effect=wait_for_test,
        ),
    ):
        coordinator.async_schedule_destination_refresh(dest, max_reads=3)
        coordinator.async_schedule_destination_refresh(dest, max_reads=1)
        continue_destination_follow_up.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert dest_refresh.await_count == 1


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_awning.json")],
    indirect=True,
)
async def test_cancel_shared_destination_follow_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
) -> None:
    """Test that canceling one destination cancels a shared follow-up."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator: WebControlProCoordinator = mock_config_entry.runtime_data
    first_dest, second_dest = coordinator.hub.dests.values()

    shared_task = Mock()
    coordinator._destination_follow_up_tasks = {
        first_dest.id: shared_task,
        second_dest.id: shared_task,
    }
    coordinator.async_cancel_destination_follow_up(first_dest)
    assert not coordinator._destination_follow_up_tasks
    shared_task.cancel.assert_called_once_with()

    first_task = Mock()
    second_task = Mock()
    coordinator._destination_follow_up_tasks = {
        first_dest.id: first_task,
        second_dest.id: second_task,
    }
    coordinator.async_cancel_destination_follow_up(first_dest)
    assert coordinator._destination_follow_up_tasks == {second_dest.id: second_task}
    first_task.cancel.assert_called_once_with()
    second_task.cancel.assert_not_called()


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_awning.json")],
    indirect=True,
)
async def test_unload_cancels_destination_follow_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
) -> None:
    """Test that unloading cancels pending destination follow-ups."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator: WebControlProCoordinator = mock_config_entry.runtime_data
    dest = next(iter(coordinator.hub.dests.values()))

    with patch.object(dest, "refresh") as dest_refresh:
        coordinator.async_schedule_destination_refresh(dest)
        assert await unload_config_entry(hass, mock_config_entry)
        await hass.async_block_till_done(wait_background_tasks=True)

    dest_refresh.assert_not_awaited()
