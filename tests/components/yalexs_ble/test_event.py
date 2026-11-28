"""Test the Yale Access Bluetooth event entity."""

from collections.abc import Callable
from datetime import UTC, datetime
import time
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from yalexs_ble import (
    ConnectionInfo,
    DoorActivity,
    DoorStatus,
    LockActivity,
    LockInfo,
    LockOperationSource,
    LockState,
    LockStatus,
    PushLock,
)
from yalexs_ble.const import LockOperationRemoteType

from homeassistant.components.yalexs_ble.const import (
    CONF_KEY,
    CONF_LOCAL_NAME,
    CONF_SLOT,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template

from . import YALE_ACCESS_LOCK_DISCOVERY_INFO

ENTITY_ID = "event.mock_title_operation"
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


async def _setup_lock(
    hass: HomeAssistant,
) -> list[Callable[[DoorActivity | LockActivity], None]]:
    """Set up the integration with a mocked lock; return its activity callbacks."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_LOCAL_NAME: YALE_ACCESS_LOCK_DISCOVERY_INFO.name,
            CONF_ADDRESS: YALE_ACCESS_LOCK_DISCOVERY_INFO.address,
            CONF_KEY: "2fd51b8621c6a139eaffbedcb846b60f",
            CONF_SLOT: 66,
        },
        unique_id=YALE_ACCESS_LOCK_DISCOVERY_INFO.address,
    )
    entry.add_to_hass(hass)

    callbacks: list[Callable[[DoorActivity | LockActivity], None]] = []
    push_lock = MagicMock(spec=PushLock)
    push_lock.address = YALE_ACCESS_LOCK_DISCOVERY_INFO.address
    push_lock.start = AsyncMock(return_value=MagicMock())
    push_lock.wait_for_first_update = AsyncMock()
    push_lock.lock_state = LockState(
        lock=LockStatus.LOCKED,
        door=DoorStatus.CLOSED,
        battery=None,
        auth=None,
        auto_lock=None,
        auto_lock_prev=None,
    )
    push_lock.lock_info = LockInfo(
        manufacturer="Yale/August", model="ASL-03", serial="M1012LU", firmware="2.0"
    )
    push_lock.connection_info = ConnectionInfo(rssi=-60)
    push_lock.register_callback = MagicMock(return_value=lambda: None)

    def _register_activity_callback(
        callback: Callable[[DoorActivity | LockActivity], None],
    ) -> Callable[[], None]:
        callbacks.append(callback)
        return lambda: callbacks.remove(callback)

    push_lock.register_activity_callback = MagicMock(
        side_effect=_register_activity_callback
    )

    with (
        patch("homeassistant.components.yalexs_ble.close_stale_connections_by_address"),
        patch("homeassistant.components.yalexs_ble.PushLock", return_value=push_lock),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    return callbacks


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_lock_activity_is_delivered_as_an_event(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A keypad unlock fires an event with the activity details as flat attributes."""
    freezer.move_to(WHEN)
    callbacks = await _setup_lock(hass)
    assert len(callbacks) == 1
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    callbacks[0](
        LockActivity(
            WHEN,
            LockStatus.UNLOCKED,
            LockOperationSource.PIN,
            remote_type=None,
            slot=205,
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == WHEN.isoformat(timespec="milliseconds")
    assert state.attributes["event_type"] == "lock_unlocked"
    assert state.attributes["timestamp"] == WHEN
    assert state.attributes["source"] == "pin"
    assert state.attributes["slot"] == 205


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_timestamp_is_utc_when_host_and_ha_timezones_differ(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Naive activity timestamps are converted from host time to UTC."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        await hass.config.async_set_time_zone("America/New_York")
        callbacks = await _setup_lock(hass)

        callbacks[0](
            LockActivity(
                datetime.fromtimestamp(WHEN.timestamp()),
                LockStatus.UNLOCKED,
                LockOperationSource.PIN,
                remote_type=None,
                slot=205,
            )
        )
        await hass.async_block_till_done()

        state = hass.states.get(ENTITY_ID)
        assert state is not None
        assert state.attributes["timestamp"] == WHEN
        assert (
            Template(
                "{{ as_timestamp(state_attr('event.mock_title_operation', 'timestamp')) }}",
                hass,
            ).async_render()
            == WHEN.timestamp()
        )
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_remote_and_door_activity_attributes(hass: HomeAssistant) -> None:
    """A remote lock carries its remote type; a door record carries only its time."""
    callbacks = await _setup_lock(hass)

    callbacks[0](
        LockActivity(
            WHEN,
            LockStatus.LOCKED,
            LockOperationSource.REMOTE,
            remote_type=LockOperationRemoteType.BLE,
        )
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    attributes = state.attributes
    assert attributes["event_type"] == "lock_locked"
    assert attributes["timestamp"] == WHEN
    assert attributes["source"] == "remote"
    assert attributes["remote_type"] == "ble"
    assert "slot" not in attributes

    callbacks[0](DoorActivity(WHEN, DoorStatus.OPENED))
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    attributes = state.attributes
    assert attributes["event_type"] == "door_opened"
    assert attributes["timestamp"] == WHEN
    assert "source" not in attributes
    assert "remote_type" not in attributes
    assert "slot" not in attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("activity", "event_type", "expected_attributes"),
    [
        pytest.param(
            DoorActivity(WHEN, DoorStatus.UNKNOWN),
            "door_unknown",
            {"timestamp": WHEN},
            id="door-unknown",
        ),
        pytest.param(
            DoorActivity(WHEN, DoorStatus.UNKNOWN_04),
            "door_unknown_04",
            {"timestamp": WHEN},
            id="door-unknown-04",
        ),
        pytest.param(
            LockActivity(WHEN, LockStatus.UNKNOWN, LockOperationSource.UNKNOWN),
            "lock_unknown",
            {"timestamp": WHEN, "source": "unknown"},
            id="lock-unknown",
        ),
        pytest.param(
            LockActivity(WHEN, LockStatus.UNKNOWN_01, LockOperationSource.UNKNOWN),
            "lock_unknown_01",
            {"timestamp": WHEN, "source": "unknown"},
            id="lock-unknown-01",
        ),
        pytest.param(
            LockActivity(WHEN, LockStatus.UNKNOWN_06, LockOperationSource.UNKNOWN),
            "lock_unknown_06",
            {"timestamp": WHEN, "source": "unknown"},
            id="lock-unknown-06",
        ),
    ],
)
async def test_unknown_activity_fires_fallback_event(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    activity: DoorActivity | LockActivity,
    event_type: str,
    expected_attributes: dict[str, datetime | str],
) -> None:
    """An unmapped activity status fires a fallback event with its details."""
    freezer.move_to(WHEN)
    callbacks = await _setup_lock(hass)

    callbacks[0](activity)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == WHEN.isoformat(timespec="milliseconds")
    assert state.attributes["event_type"] == event_type
    for attribute, value in expected_attributes.items():
        assert state.attributes[attribute] == value


async def test_event_entity_is_disabled_by_default(hass: HomeAssistant) -> None:
    """The entity, and with it the log reads, stays off until a user enables it."""
    callbacks = await _setup_lock(hass)
    assert hass.states.get(ENTITY_ID) is None
    assert callbacks == []


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_callback_is_removed_on_unload(hass: HomeAssistant) -> None:
    """Unloading the config entry stops consuming the lock's activity log."""
    callbacks = await _setup_lock(hass)
    assert len(callbacks) == 1

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert callbacks == []
