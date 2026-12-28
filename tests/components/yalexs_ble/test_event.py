"""Test the Yale Access Bluetooth event entity."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
import time
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from yalexs_ble import (
    DoorActivity,
    DoorStatus,
    LockActivity,
    LockOperationSource,
    LockStatus,
)
from yalexs_ble.const import LockOperationRemoteType

from homeassistant.components.yalexs_ble.const import DOMAIN
from homeassistant.components.yalexs_ble.event import EVENT_TYPES
from homeassistant.const import ATTR_FRIENDLY_NAME, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template

ENTITY_ID = "event.mock_title_operation"
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.fixture
def callbacks(
    mock_lock: MagicMock,
) -> list[Callable[[DoorActivity | LockActivity], None]]:
    """Track activity subscriptions on the mocked lock."""
    registered: list[Callable[[DoorActivity | LockActivity], None]] = []

    def _register_activity_callback(
        callback: Callable[[DoorActivity | LockActivity], None],
    ) -> Callable[[], None]:
        registered.append(callback)
        return lambda: registered.remove(callback)

    mock_lock.register_activity_callback.side_effect = _register_activity_callback
    return registered


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("activity", "expected_attributes"),
    [
        pytest.param(
            LockActivity(
                WHEN,
                LockStatus.UNLOCKED,
                LockOperationSource.PIN,
                remote_type=None,
                slot=205,
            ),
            {
                ATTR_FRIENDLY_NAME: "Mock Title Operation",
                "event_types": EVENT_TYPES,
                "event_type": "lock_unlocked",
                "timestamp": WHEN,
                "source": "pin",
                "slot": 205,
            },
            id="lock-pin-unlocked",
        ),
        pytest.param(
            LockActivity(
                WHEN,
                LockStatus.LOCKED,
                LockOperationSource.REMOTE,
                remote_type=LockOperationRemoteType.BLE,
            ),
            {
                ATTR_FRIENDLY_NAME: "Mock Title Operation",
                "event_types": EVENT_TYPES,
                "event_type": "lock_locked",
                "timestamp": WHEN,
                "source": "remote",
                "remote_type": "ble",
            },
            id="lock-remote-locked",
        ),
        pytest.param(
            DoorActivity(WHEN, DoorStatus.OPENED),
            {
                ATTR_FRIENDLY_NAME: "Mock Title Operation",
                "event_types": EVENT_TYPES,
                "event_type": "door_opened",
                "timestamp": WHEN,
            },
            id="door-opened",
        ),
    ],
)
async def test_activity_attributes(
    hass: HomeAssistant,
    setup_lock: Callable[[], Awaitable[None]],
    callbacks: list[Callable[[DoorActivity | LockActivity], None]],
    activity: DoorActivity | LockActivity,
    expected_attributes: dict[str, datetime | list[str] | str | int],
) -> None:
    """Activities fire events with their details as flat attributes."""
    await setup_lock()
    assert len(callbacks) == 1
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    callbacks[0](activity)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes == expected_attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_timestamp_is_utc_when_host_and_ha_timezones_differ(
    hass: HomeAssistant,
    setup_lock: Callable[[], Awaitable[None]],
    callbacks: list[Callable[[DoorActivity | LockActivity], None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Naive activity timestamps are converted from host time to UTC."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        await hass.config.async_set_time_zone("America/New_York")
        await setup_lock()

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
    setup_lock: Callable[[], Awaitable[None]],
    callbacks: list[Callable[[DoorActivity | LockActivity], None]],
    freezer: FrozenDateTimeFactory,
    activity: DoorActivity | LockActivity,
    event_type: str,
    expected_attributes: dict[str, datetime | str],
) -> None:
    """An unmapped activity status fires a fallback event with its details."""
    freezer.move_to(WHEN)
    await setup_lock()

    callbacks[0](activity)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == WHEN.isoformat(timespec="milliseconds")
    assert state.attributes["event_type"] == event_type
    for attribute, value in expected_attributes.items():
        assert state.attributes[attribute] == value


async def test_event_entity_is_disabled_by_default(
    hass: HomeAssistant,
    setup_lock: Callable[[], Awaitable[None]],
    callbacks: list[Callable[[DoorActivity | LockActivity], None]],
) -> None:
    """The entity, and with it the log reads, stays off until a user enables it."""
    await setup_lock()
    assert hass.states.get(ENTITY_ID) is None
    assert callbacks == []


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_callback_is_removed_on_unload(
    hass: HomeAssistant,
    setup_lock: Callable[[], Awaitable[None]],
    callbacks: list[Callable[[DoorActivity | LockActivity], None]],
) -> None:
    """Unloading the config entry stops consuming the lock's activity log."""
    await setup_lock()
    assert len(callbacks) == 1

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert callbacks == []
