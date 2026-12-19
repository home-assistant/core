"""Tests for the Alexa Devices coordinator."""

from unittest.mock import AsyncMock

from aioamazondevices.exceptions import (
    CannotAuthenticate,
    CannotConnect,
    CannotRetrieveData,
)
from aioamazondevices.structures import (
    AmazonListInfo,
    AmazonListItem,
    AmazonListItemStatus,
    AmazonListType,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.alexa_devices.const import DOMAIN
from homeassistant.components.alexa_devices.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import slugify

from . import setup_integration
from .const import (
    TEST_DEVICE_1,
    TEST_DEVICE_1_SN,
    TEST_DEVICE_2,
    TEST_DEVICE_2_SN,
    TEST_NOTIFICATIONS,
    TEST_USERNAME,
)

SYNC_METHODS = ["sync_dnd_state", "sync_media_state", "sync_notifications"]

SHOPPING_LIST_ENTITY_ID = f"todo.{slugify(TEST_USERNAME)}_shopping_list"
TODO_LIST_ENTITY_ID = f"todo.{slugify(TEST_USERNAME)}_to_do_list"


async def test_coordinator_stale_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test coordinator data update removes stale Alexa devices."""

    entity_id_0 = "binary_sensor.echo_test_connectivity"
    entity_id_1 = "binary_sensor.echo_test_2_connectivity"

    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
        TEST_DEVICE_2_SN: TEST_DEVICE_2,
    }

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(entity_id_0))
    assert state.state == STATE_ON
    assert (state := hass.states.get(entity_id_1))
    assert state.state == STATE_ON

    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
    }

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id_0))
    assert state.state == STATE_ON

    # Entity is removed
    assert not hass.states.get(entity_id_1)


async def test_coordinator_stale_device_clears_dnd_state(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a removed device's DND state does not linger after resync."""
    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
        TEST_DEVICE_2_SN: TEST_DEVICE_2,
    }

    await setup_integration(hass, mock_config_entry)

    coordinator = mock_config_entry.runtime_data
    assert TEST_DEVICE_2_SN in coordinator.dnd_states

    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
    }

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert TEST_DEVICE_2_SN not in coordinator.dnd_states


async def test_coordinator_load_previous_devices_from_registry(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test coordinator preloads previous devices from registry excluding services."""
    mock_config_entry.add_to_hass(hass)

    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_1_SN)},
        name="Echo Test",
        manufacturer="Amazon",
        model="Echo Dot",
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, mock_config_entry.entry_id)},
        name=mock_config_entry.title,
        manufacturer="Amazon",
        model="Echo Dot",
        entry_type=dr.DeviceEntryType.SERVICE,
    )

    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    assert coordinator.previous_devices == {TEST_DEVICE_1_SN}


@pytest.mark.parametrize(
    ("side_effect", "expected_state"),
    [
        pytest.param(
            CannotConnect,
            ConfigEntryState.SETUP_RETRY,
            id="cannot_connect",
        ),
        pytest.param(
            CannotRetrieveData,
            ConfigEntryState.SETUP_RETRY,
            id="cannot_retrieve_data",
        ),
        pytest.param(
            CannotAuthenticate,
            ConfigEntryState.SETUP_ERROR,
            id="cannot_authenticate",
        ),
        pytest.param(
            ValueError,
            ConfigEntryState.SETUP_RETRY,
            id="value_error",
        ),
    ],
)
async def test_async_update_data_errors(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    side_effect: type[Exception],
    expected_state: ConfigEntryState,
) -> None:
    """Test _async_update_data error handling."""
    mock_amazon_devices_client.get_devices_data.side_effect = side_effect

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state


@pytest.mark.parametrize(
    ("side_effect", "expected_state"),
    [
        pytest.param(
            CannotAuthenticate,
            ConfigEntryState.SETUP_ERROR,
            id="cannot_authenticate",
        ),
        pytest.param(
            CannotConnect,
            ConfigEntryState.LOADED,
            id="cannot_connect",
        ),
        pytest.param(
            CannotRetrieveData,
            ConfigEntryState.LOADED,
            id="cannot_retrieve_data",
        ),
    ],
)
async def test_sync_history_state_error(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    side_effect: type[Exception],
    expected_state: ConfigEntryState,
) -> None:
    """Test sync_history_state error handling does not block setup."""
    mock_amazon_devices_client.sync_history_state.side_effect = side_effect

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state


@pytest.mark.parametrize("method_name", SYNC_METHODS)
@pytest.mark.parametrize(
    ("side_effect", "expected_state"),
    [
        pytest.param(
            CannotAuthenticate,
            ConfigEntryState.SETUP_ERROR,
            id="cannot_authenticate",
        ),
        pytest.param(
            CannotConnect,
            ConfigEntryState.LOADED,
            id="cannot_connect",
        ),
        pytest.param(
            TimeoutError,
            ConfigEntryState.LOADED,
            id="timeout_error",
        ),
        pytest.param(
            CannotRetrieveData,
            ConfigEntryState.LOADED,
            id="cannot_retrieve_data",
        ),
        pytest.param(
            ValueError,
            ConfigEntryState.LOADED,
            id="value_error",
        ),
    ],
)
async def test_sync_state_error(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    method_name: str,
    side_effect: type[Exception],
    expected_state: ConfigEntryState,
) -> None:
    """Test setup state when a sync method raises during setup."""
    getattr(mock_amazon_devices_client, method_name).side_effect = side_effect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is expected_state


@pytest.mark.parametrize("method_name", SYNC_METHODS)
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            CannotConnect("429 - Too Many Requests"),
            id="http_429_too_many_requests",
        ),
        pytest.param(
            CannotRetrieveData("503 - Service Unavailable"),
            id="http_503_service_unavailable",
        ),
    ],
)
async def test_device_state_sync_failure_logged_on_first_refresh(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    method_name: str,
    error: Exception,
) -> None:
    """Test a failing sync on first refresh is logged but does not block setup."""
    getattr(mock_amazon_devices_client, method_name).side_effect = error

    await setup_integration(hass, mock_config_entry)

    assert f"Sync failed for {method_name}:" in caplog.text
    assert str(error) in caplog.text
    assert (
        "Data may be missing or incomplete until updates are pushed by Amazon"
        in caplog.text
    )
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("method_name", SYNC_METHODS)
async def test_device_state_sync_on_device_list_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    method_name: str,
) -> None:
    """Test per-device state is synced on setup and resynced when a device is added."""
    sync_mock: AsyncMock = getattr(mock_amazon_devices_client, method_name)
    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
    }

    await setup_integration(hass, mock_config_entry)

    sync_mock.assert_awaited_once()

    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_1_SN: TEST_DEVICE_1,
        TEST_DEVICE_2_SN: TEST_DEVICE_2,
    }

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert sync_mock.await_count == 2

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Device list unchanged: no additional resync
    assert sync_mock.await_count == 2


async def test_initial_notification_sync_populates_cache(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the initial notification sync populates the coordinator cache."""
    await setup_integration(hass, mock_config_entry)

    mock_amazon_devices_client.on_notification_event.append.assert_called_once()
    assert mock_config_entry.runtime_data.notifications == TEST_NOTIFICATIONS


async def test_coordinator_polls_todo_lists(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test coordinator refresh polls todo list items as push fallback."""
    mock_amazon_devices_client.todo_lists = [
        AmazonListInfo(id="shopping_list_id", name=None, list_type=AmazonListType.SHOP),
        AmazonListInfo(id="todo_list_id", name=None, list_type=AmazonListType.TODO),
    ]
    list_items: dict[str, dict[str, AmazonListItem]] = {
        "shopping_list_id": {},
        "todo_list_id": {},
    }
    mock_amazon_devices_client.get_todo_list_items = AsyncMock(
        side_effect=lambda list_id: dict(list_items.get(list_id, {}))
    )

    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data

    assert hass.states.get(SHOPPING_LIST_ENTITY_ID).state == "0"
    assert hass.states.get(TODO_LIST_ENTITY_ID).state == "0"

    # Items changed outside Home Assistant (e.g. via the Alexa app);
    # no push event is delivered, so only the poll can pick them up.
    list_items["shopping_list_id"]["item_1"] = AmazonListItem(
        id="item_1",
        name="Bubble tea",
        status=AmazonListItemStatus.ACTIVE,
        version=1,
    )
    list_items["todo_list_id"]["item_2"] = AmazonListItem(
        id="item_2",
        name="Task 1",
        status=AmazonListItemStatus.ACTIVE,
        version=1,
    )
    mock_amazon_devices_client.get_todo_list_items.reset_mock()

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_amazon_devices_client.get_todo_list_items.await_count == 2
    polled_ids = {
        call.args[0]
        for call in mock_amazon_devices_client.get_todo_list_items.await_args_list
    }
    assert polled_ids == {"shopping_list_id", "todo_list_id"}

    # The polled items are exposed by the todo entities
    assert set(coordinator.todo_list_items["shopping_list_id"]) == {"item_1"}
    assert set(coordinator.todo_list_items["todo_list_id"]) == {"item_2"}
    assert hass.states.get(SHOPPING_LIST_ENTITY_ID).state == "1"
    assert hass.states.get(TODO_LIST_ENTITY_ID).state == "1"


@pytest.mark.parametrize(
    "list_error",
    [
        pytest.param(CannotRetrieveData("boom"), id="cannot_retrieve_data"),
        pytest.param(TimeoutError("timed out"), id="timeout"),
    ],
)
async def test_coordinator_todo_poll_failure_is_isolated(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    list_error: Exception,
) -> None:
    """Test a failing todo list poll does not fail the coordinator refresh."""
    mock_amazon_devices_client.todo_lists = [
        AmazonListInfo(id="shopping_list_id", name=None, list_type=AmazonListType.SHOP),
        AmazonListInfo(id="todo_list_id", name=None, list_type=AmazonListType.TODO),
    ]
    mock_amazon_devices_client.get_todo_list_items = AsyncMock(return_value={})

    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    mock_amazon_devices_client.get_todo_list_items.reset_mock()

    polled_item = AmazonListItem(
        id="item_2",
        name="Task 1",
        status=AmazonListItemStatus.ACTIVE,
        version=1,
    )

    async def get_todo_list_items(list_id: str) -> dict[str, AmazonListItem]:
        if list_id == "shopping_list_id":
            raise list_error
        return {"item_2": polled_item}

    mock_amazon_devices_client.get_todo_list_items.side_effect = get_todo_list_items

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_config_entry.state == ConfigEntryState.LOADED
    # Polling continued to the second list after the first one failed
    assert mock_amazon_devices_client.get_todo_list_items.await_count == 2

    # The failed list keeps its previously synced items, the other list
    # shows the newly polled ones, and both entities stay available
    assert coordinator.todo_list_items["shopping_list_id"] == {}
    assert coordinator.todo_list_items["todo_list_id"] == {"item_2": polled_item}
    assert hass.states.get(SHOPPING_LIST_ENTITY_ID).state == "0"
    assert hass.states.get(TODO_LIST_ENTITY_ID).state == "1"


async def test_coordinator_todo_poll_auth_failure_triggers_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an auth failure while polling todo lists propagates for reauth."""
    mock_amazon_devices_client.todo_lists = [
        AmazonListInfo(id="shopping_list_id", name=None, list_type=AmazonListType.SHOP),
        AmazonListInfo(id="todo_list_id", name=None, list_type=AmazonListType.TODO),
    ]
    mock_amazon_devices_client.get_todo_list_items = AsyncMock(return_value={})

    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    mock_amazon_devices_client.get_todo_list_items.reset_mock()

    async def get_todo_list_items(list_id: str) -> dict[str, AmazonListItem]:
        if list_id == "todo_list_id":
            raise CannotAuthenticate("expired")
        return {}

    mock_amazon_devices_client.get_todo_list_items.side_effect = get_todo_list_items

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # The auth failure on the second list aborts polling instead of being
    # logged and swallowed. The successful first fetch must not have
    # published the entities as available mid-refresh: the coordinator
    # ends the failed refresh unavailable.
    assert mock_amazon_devices_client.get_todo_list_items.await_count == 2
    assert coordinator.last_update_success is False
    assert hass.states.get(SHOPPING_LIST_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get(TODO_LIST_ENTITY_ID).state == STATE_UNAVAILABLE
