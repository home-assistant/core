"""Tests for push updates of the Bring! integration."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from bring_api import (
    BringListChangedMessage,
    BringNotificationType,
    BringPushMessage,
    BringPushState,
    BringRequestException,
    BringUserNotificationMessage,
)
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.bring.const import CONF_INSTALLATION_ID, DOMAIN
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .conftest import EMAIL, INSTALLATION_ID, PASSWORD, UUID

LIST_UUID = "e542eef6-dba7-4c31-a52c-29e6ab9d83a5"
OTHER_LIST_UUID = "b4776778-7f6c-496e-951b-92a35d3db0dd"


async def setup_push(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
) -> tuple[Callable[[BringPushMessage], None], Callable[[BringPushState], None]]:
    """Set up the integration and return the listener's callbacks, with reset mocks."""
    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()
    assert bring_config_entry.state is ConfigEntryState.LOADED

    kwargs: dict[str, Any] = mock_push_listener.call_args.kwargs
    mock_bring_client.reset_mock()
    return kwargs["on_message"], kwargs["on_state_change"]


async def tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Advance time and run what is due."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_listener_started(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
) -> None:
    """Test the listener runs with the installation id of the config entry."""
    await setup_push(hass, bring_config_entry, mock_bring_client, mock_push_listener)

    assert mock_push_listener.call_args.args == (mock_bring_client, INSTALLATION_ID)
    mock_push_listener.return_value.run.assert_awaited_once()


async def test_push_connected_polls_hourly(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test connecting right after setup does not refresh again, then polls hourly."""
    _, on_state_change = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )
    await tick(hass, freezer, timedelta(minutes=1))

    on_state_change(BringPushState.CONNECTED)
    await tick(hass, freezer, timedelta(minutes=55))
    mock_bring_client.load_lists.assert_not_awaited()
    mock_bring_client.get_activity.assert_not_awaited()

    await tick(hass, freezer, timedelta(minutes=5))
    assert mock_bring_client.load_lists.await_count == 1
    assert mock_bring_client.get_activity.await_count == 2


async def test_push_disconnected_polls(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test losing push falls back to polling at the polling interval without a refresh."""
    _, on_state_change = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )
    on_state_change(BringPushState.CONNECTED)
    await hass.async_block_till_done()
    mock_bring_client.reset_mock()

    on_state_change(BringPushState.DISCONNECTED)
    await hass.async_block_till_done()
    mock_bring_client.load_lists.assert_not_awaited()

    await tick(hass, freezer, timedelta(minutes=5))
    assert mock_bring_client.load_lists.await_count == 1
    mock_bring_client.get_activity.assert_not_awaited()

    await tick(hass, freezer, timedelta(minutes=5))
    assert mock_bring_client.get_activity.await_count == 2


async def test_reconnect_after_short_outage(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test reconnecting within 2 minutes leaves missed changes to the safety poll."""
    _, on_state_change = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )
    on_state_change(BringPushState.CONNECTED)
    await tick(hass, freezer, timedelta(minutes=10))

    on_state_change(BringPushState.DISCONNECTED)
    await tick(hass, freezer, timedelta(minutes=1))
    on_state_change(BringPushState.CONNECTED)
    await tick(hass, freezer, timedelta(minutes=10))

    mock_bring_client.load_lists.assert_not_awaited()
    mock_bring_client.get_activity.assert_not_awaited()


async def test_reconnect_after_long_outage(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test reconnecting after more than 2 minutes refreshes after a random delay."""
    _, on_state_change = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )
    on_state_change(BringPushState.CONNECTED)
    await tick(hass, freezer, timedelta(minutes=10))

    on_state_change(BringPushState.DISCONNECTED)
    await tick(hass, freezer, timedelta(minutes=2, seconds=1))
    on_state_change(BringPushState.DISCONNECTED)
    with patch(
        "homeassistant.components.bring.push.random.uniform", return_value=200
    ) as uniform:
        on_state_change(BringPushState.CONNECTED)
    uniform.assert_called_once_with(0, 300)
    # the outage itself was covered by polling
    assert mock_bring_client.load_lists.await_count == 1
    mock_bring_client.reset_mock()

    await tick(hass, freezer, timedelta(seconds=199))
    mock_bring_client.load_lists.assert_not_awaited()

    await tick(hass, freezer, timedelta(seconds=1))
    assert mock_bring_client.load_lists.await_count == 1
    assert mock_bring_client.get_activity.await_count == 2


async def test_unload_cancels_delayed_refresh(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new outage replaces a pending refresh and unloading cancels it."""
    _, on_state_change = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )
    with patch("homeassistant.components.bring.push.random.uniform", return_value=300):
        await tick(hass, freezer, timedelta(minutes=3))
        on_state_change(BringPushState.CONNECTED)
        on_state_change(BringPushState.DISCONNECTED)
        await tick(hass, freezer, timedelta(minutes=3))
        on_state_change(BringPushState.CONNECTED)
    mock_bring_client.reset_mock()

    await hass.config_entries.async_unload(bring_config_entry.entry_id)
    await tick(hass, freezer, timedelta(minutes=5))

    mock_bring_client.load_lists.assert_not_awaited()


async def test_list_changed_refreshes_list(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a burst of changes fetches only the changed list once, after a delay."""
    on_message, _ = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )

    message = BringListChangedMessage(listUuid=LIST_UUID)
    on_message(message)
    on_message(message)
    await hass.async_block_till_done()
    mock_bring_client.get_list.assert_not_awaited()

    await tick(hass, freezer, timedelta(seconds=3))

    mock_bring_client.load_lists.assert_not_awaited()
    mock_bring_client.get_list.assert_awaited_once_with(LIST_UUID)
    mock_bring_client.get_activity.assert_awaited_once_with(LIST_UUID)
    mock_bring_client.get_list_users.assert_not_awaited()


async def test_unknown_list_refreshes_lists(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a change of an unknown list refreshes the lists overview."""
    on_message, _ = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )

    on_message(BringListChangedMessage(listUuid="unknown"))
    await tick(hass, freezer, timedelta(seconds=3))

    assert mock_bring_client.load_lists.await_count == 1
    mock_bring_client.get_activity.assert_not_awaited()


async def test_failed_list_refresh_refreshes_all(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed list refresh falls back to a full refresh that reports errors."""
    on_message, _ = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )
    mock_bring_client.get_list.side_effect = BringRequestException

    on_message(BringListChangedMessage(listUuid=LIST_UUID))
    await tick(hass, freezer, timedelta(seconds=3))

    assert mock_bring_client.load_lists.await_count == 1
    assert not bring_config_entry.runtime_data.data.last_update_success


async def test_failed_safety_poll_retries_soon(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed safety poll is retried at the polling interval, not after an hour."""
    _, on_state_change = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )
    on_state_change(BringPushState.CONNECTED)
    mock_bring_client.load_lists.side_effect = BringRequestException
    await tick(hass, freezer, timedelta(minutes=60))
    assert not bring_config_entry.runtime_data.data.last_update_success
    mock_bring_client.load_lists.side_effect = None
    mock_bring_client.reset_mock()

    await tick(hass, freezer, timedelta(minutes=5))

    assert mock_bring_client.load_lists.await_count == 1
    assert bring_config_entry.runtime_data.data.last_update_success


async def test_notification_event(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
) -> None:
    """Test a notification triggers the notification event of its list."""
    on_message, _ = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )

    on_message(
        BringUserNotificationMessage(
            listUuid=LIST_UUID,
            notificationType=BringNotificationType.URGENT_MESSAGE,
            senderPublicUuid="sender",
            senderName="Bring",
            arguments=["Milk"],
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get("event.einkauf_notifications")
    assert state
    assert state.attributes["event_type"] == "urgent_message"
    assert state.attributes["sender_name"] == "Bring"
    assert state.attributes["sender_public_uuid"] == "sender"
    assert state.attributes["items"] == ["Milk"]
    assert hass.states.get("event.baumarkt_notifications").state == "unknown"
    mock_bring_client.get_list.assert_not_awaited()


async def test_migrate_adds_installation_id(
    hass: HomeAssistant,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
) -> None:
    """Test entries from before push get an installation id."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD},
        unique_id=UUID,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    installation_id = entry.data[CONF_INSTALLATION_ID]
    assert len(installation_id) == 36
    assert mock_push_listener.call_args.args[1] == installation_id


async def test_remove_entry_unregisters(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
) -> None:
    """Test removing the config entry unregisters the installation."""
    await setup_push(hass, bring_config_entry, mock_bring_client, mock_push_listener)

    await hass.config_entries.async_remove(bring_config_entry.entry_id)

    mock_bring_client.login.assert_awaited_once()
    mock_bring_client.unregister_push_client.assert_awaited_once_with(INSTALLATION_ID)


async def test_remove_entry_unregister_fails(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
) -> None:
    """Test removing the config entry succeeds even if unregistering fails."""
    await setup_push(hass, bring_config_entry, mock_bring_client, mock_push_listener)
    mock_bring_client.unregister_push_client.side_effect = BringRequestException

    await hass.config_entries.async_remove(bring_config_entry.entry_id)

    assert not hass.config_entries.async_entries(DOMAIN)


async def test_failed_activity_refresh_refreshes_all(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed activity refresh refreshes all activity, also on the next push."""
    on_message, _ = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )
    mock_bring_client.get_activity.side_effect = BringRequestException

    on_message(BringListChangedMessage(listUuid=LIST_UUID))
    await tick(hass, freezer, timedelta(seconds=3))

    # one for the list, one for the full refresh failing on the first list
    assert mock_bring_client.get_activity.await_count == 2
    assert not bring_config_entry.runtime_data.activity.last_update_success

    mock_bring_client.get_activity.side_effect = None
    mock_bring_client.reset_mock()
    on_message(BringListChangedMessage(listUuid=LIST_UUID))
    await tick(hass, freezer, timedelta(seconds=3))

    assert mock_bring_client.get_activity.await_count == 2
    assert bring_config_entry.runtime_data.activity.last_update_success


async def test_disabled_list_not_refreshed(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
    mock_push_listener: AsyncMock,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test changes of a list with disabled entities are not fetched."""
    on_message, _ = await setup_push(
        hass, bring_config_entry, mock_bring_client, mock_push_listener
    )
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{UUID}_{OTHER_LIST_UUID}"), bring_config_entry.entry_id
    )
    device_registry.async_update_device(device.id, disabled_by=ConfigEntryDisabler.USER)
    await tick(hass, freezer, timedelta(minutes=5))
    mock_bring_client.reset_mock()

    on_message(BringListChangedMessage(listUuid=OTHER_LIST_UUID))
    await tick(hass, freezer, timedelta(seconds=3))

    mock_bring_client.load_lists.assert_not_awaited()
    mock_bring_client.get_list.assert_not_awaited()
    mock_bring_client.get_activity.assert_not_awaited()


async def test_remove_entry_without_installation_id(
    hass: HomeAssistant, mock_bring_client: AsyncMock
) -> None:
    """Test removing an entry that was never migrated does not unregister."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD},
        unique_id=UUID,
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_remove(entry.entry_id)

    mock_bring_client.unregister_push_client.assert_not_awaited()
