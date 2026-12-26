"""Test the entity helper."""

import asyncio
from collections.abc import Callable, Iterable
import dataclasses
from datetime import timedelta
import inspect
import logging
import threading
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

from freezegun.api import FrozenDateTimeFactory
import probatio
from propcache.api import cached_property
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockEntityPlatform,
    MockModule,
    MockPlatform,
    RegistryEntryWithDefaults,
    async_capture_events,
    mock_integration,
    mock_registry,
)
from pytest_unordered import unordered
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.camera import Camera
from homeassistant.components.device_tracker import ScannerEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry, ConfigSubentryData
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
)
from homeassistant.core import (
    Context,
    HassJobType,
    HomeAssistant,
    ReleaseChannel,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, NoEntitySpecifiedError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity,
    entity_registry as er,
)
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import (
    async_track_state_added_domain,
    async_track_state_removed_domain,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import Undefined
from homeassistant.helpers.update_coordinator import CoordinatorEntity


def test_generate_entity_id_requires_hass_or_ids() -> None:
    """Ensure we require at least hass or current ids."""
    with pytest.raises(ValueError):
        entity.generate_entity_id("test.{}", "hello world")


def test_generate_entity_id_given_keys() -> None:
    """Test generating an entity id given current ids."""
    assert (
        entity.generate_entity_id(
            "test.{}",
            "overwrite hidden true",
            current_ids=["test.overwrite_hidden_true"],
        )
        == "test.overwrite_hidden_true_2"
    )
    assert (
        entity.generate_entity_id(
            "test.{}", "overwrite hidden true", current_ids=["test.another_entity"]
        )
        == "test.overwrite_hidden_true"
    )


async def test_generate_entity_id_given_hass(hass: HomeAssistant) -> None:
    """Test generating an entity id given hass object."""
    hass.states.async_set("test.overwrite_hidden_true", "test")

    fmt = "test.{}"
    assert (
        entity.generate_entity_id(fmt, "overwrite hidden true", hass=hass)
        == "test.overwrite_hidden_true_2"
    )


async def test_async_update_support(hass: HomeAssistant) -> None:
    """Test async update getting called."""
    sync_update = []
    async_update = []

    class AsyncEntity(entity.Entity):
        """A test entity."""

        entity_id = "sensor.test"

        def update(self):
            """Update entity."""
            sync_update.append([1])

    ent = AsyncEntity()
    ent.hass = hass

    await ent.async_update_ha_state(True)

    assert len(sync_update) == 1
    assert len(async_update) == 0

    async def async_update_func():
        """Async update."""
        async_update.append(1)

    # pylint: disable-next=attribute-defined-outside-init
    ent.async_update = async_update_func

    await ent.async_update_ha_state(True)

    assert len(sync_update) == 1
    assert len(async_update) == 1


async def test_device_class(hass: HomeAssistant) -> None:
    """Test device class attribute."""
    ent = entity.Entity()
    ent.entity_id = "test.overwrite_hidden_true"
    ent.hass = hass
    ent.async_write_ha_state()
    state = hass.states.get(ent.entity_id)
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) is None

    ent._attr_device_class = "test_class"
    ent.async_write_ha_state()
    state = hass.states.get(ent.entity_id)
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == "test_class"


async def test_warn_slow_update(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Warn we log when entity update takes a long time."""
    update_call = False

    async def async_update():
        """Mock async update."""
        nonlocal update_call
        await asyncio.sleep(0.00001)
        update_call = True

    mock_entity = entity.Entity()
    mock_entity.hass = hass
    mock_entity.entity_id = "comp_test.test_entity"
    mock_entity.async_update = async_update

    fast_update_time = 0.0000001

    with patch.object(entity, "SLOW_UPDATE_WARNING", fast_update_time):
        await mock_entity.async_update_ha_state(True)
        assert str(fast_update_time) in caplog.text
        assert mock_entity.entity_id in caplog.text
        assert update_call


async def test_warn_slow_update_with_exception(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Warn we log when entity update takes a long time and trow exception."""
    update_call = False

    async def async_update():
        """Mock async update."""
        nonlocal update_call
        update_call = True
        await asyncio.sleep(0.00001)
        raise AssertionError("Fake update error")

    mock_entity = entity.Entity()
    mock_entity.hass = hass
    mock_entity.entity_id = "comp_test.test_entity"
    mock_entity.async_update = async_update

    fast_update_time = 0.0000001

    with patch.object(entity, "SLOW_UPDATE_WARNING", fast_update_time):
        await mock_entity.async_update_ha_state(True)
        assert str(fast_update_time) in caplog.text
        assert mock_entity.entity_id in caplog.text
        assert update_call


async def test_warn_slow_device_update_disabled(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Disable slow update warning with async_device_update."""
    update_call = False

    async def async_update():
        """Mock async update."""
        nonlocal update_call
        await asyncio.sleep(0.00001)
        update_call = True

    mock_entity = entity.Entity()
    mock_entity.hass = hass
    mock_entity.entity_id = "comp_test.test_entity"
    mock_entity.async_update = async_update

    fast_update_time = 0.0000001

    with patch.object(entity, "SLOW_UPDATE_WARNING", fast_update_time):
        await mock_entity.async_device_update(warning=False)
        assert str(fast_update_time) not in caplog.text
        assert mock_entity.entity_id not in caplog.text
        assert update_call


async def test_async_schedule_update_ha_state(hass: HomeAssistant) -> None:
    """Warn we log when entity update takes a long time and trow exception."""
    update_call = False

    async def async_update():
        """Mock async update."""
        nonlocal update_call
        update_call = True

    mock_entity = entity.Entity()
    mock_entity.hass = hass
    mock_entity.entity_id = "comp_test.test_entity"
    mock_entity.async_update = async_update

    mock_entity.async_schedule_update_ha_state(True)
    await hass.async_block_till_done()

    assert update_call is True


async def test_async_async_request_call_without_lock(hass: HomeAssistant) -> None:
    """Test for async_requests_call works without a lock."""
    updates = []

    class AsyncEntity(entity.Entity):
        """Test entity."""

        def __init__(self, entity_id: str) -> None:
            """Initialize Async test entity."""
            self.entity_id = entity_id
            self.hass = hass

        async def testhelper(self, count: int) -> None:
            """Helper function."""
            updates.append(count)

    ent_1 = AsyncEntity("light.test_1")
    ent_2 = AsyncEntity("light.test_2")
    try:
        job1 = ent_1.async_request_call(ent_1.testhelper(1))
        job2 = ent_2.async_request_call(ent_2.testhelper(2))

        await asyncio.gather(job1, job2)
        while True:
            if len(updates) >= 2:
                break
            await asyncio.sleep(0)
    finally:
        pass

    assert len(updates) == 2
    updates.sort()
    assert updates == [1, 2]


async def test_async_async_request_call_with_lock(hass: HomeAssistant) -> None:
    """Test for async_requests_call works with a semaphore."""
    updates = []

    test_semaphore = asyncio.Semaphore(1)

    class AsyncEntity(entity.Entity):
        """Test entity."""

        def __init__(self, entity_id: str, lock: asyncio.Semaphore) -> None:
            """Initialize Async test entity."""
            self.entity_id = entity_id
            self.hass = hass
            self.parallel_updates = lock

        async def testhelper(self, count):
            """Helper function."""
            updates.append(count)

    ent_1 = AsyncEntity("light.test_1", test_semaphore)
    ent_2 = AsyncEntity("light.test_2", test_semaphore)

    try:
        assert test_semaphore.locked() is False
        await test_semaphore.acquire()
        assert test_semaphore.locked()

        job1 = ent_1.async_request_call(ent_1.testhelper(1))
        job2 = ent_2.async_request_call(ent_2.testhelper(2))

        hass.async_create_task(job1)
        hass.async_create_task(job2)

        assert len(updates) == 0
        assert updates == []
        assert test_semaphore._value == 0

        test_semaphore.release()

        while True:
            if len(updates) >= 2:
                break
            await asyncio.sleep(0)
    finally:
        test_semaphore.release()

    assert len(updates) == 2
    updates.sort()
    assert updates == [1, 2]


async def test_async_parallel_updates_with_zero(hass: HomeAssistant) -> None:
    """Test parallel updates with 0 (disabled)."""
    updates = []
    test_lock = asyncio.Event()

    class AsyncEntity(entity.Entity):
        """Test entity."""

        def __init__(self, entity_id: str, count: int) -> None:
            """Initialize Async test entity."""
            self.entity_id = entity_id
            self.hass = hass
            self._count = count

        async def async_update(self) -> None:
            """Test update."""
            updates.append(self._count)
            await test_lock.wait()

    ent_1 = AsyncEntity("sensor.test_1", 1)
    ent_2 = AsyncEntity("sensor.test_2", 2)

    try:
        ent_1.async_schedule_update_ha_state(True)
        ent_2.async_schedule_update_ha_state(True)

        while True:
            if len(updates) >= 2:
                break
            await asyncio.sleep(0)

        assert len(updates) == 2
        assert updates == [1, 2]
    finally:
        test_lock.set()


async def test_async_parallel_updates_with_zero_on_sync_update(
    hass: HomeAssistant,
) -> None:
    """Test parallel updates with 0 (disabled)."""
    updates = []
    test_lock = threading.Event()

    class AsyncEntity(entity.Entity):
        """Test entity."""

        def __init__(self, entity_id: str, count: int) -> None:
            """Initialize Async test entity."""
            self.entity_id = entity_id
            self.hass = hass
            self._count = count

        def update(self):
            """Test update."""
            updates.append(self._count)
            if not test_lock.wait(timeout=1):
                # if timeout populate more data to fail the test
                updates.append(self._count)

    ent_1 = AsyncEntity("sensor.test_1", 1)
    ent_2 = AsyncEntity("sensor.test_2", 2)

    try:
        ent_1.async_schedule_update_ha_state(True)
        ent_2.async_schedule_update_ha_state(True)

        while True:
            if len(updates) >= 2:
                break
            await asyncio.sleep(0)

        assert len(updates) == 2
        assert updates == unordered([1, 2])
    finally:
        test_lock.set()
        await asyncio.sleep(0)


async def test_async_parallel_updates_with_one(hass: HomeAssistant) -> None:
    """Test parallel updates with 1 (sequential)."""
    updates = []
    test_lock = asyncio.Lock()
    test_semaphore = asyncio.Semaphore(1)

    class AsyncEntity(entity.Entity):
        """Test entity."""

        def __init__(self, entity_id: str, count: int) -> None:
            """Initialize Async test entity."""
            self.entity_id = entity_id
            self.hass = hass
            self._count = count
            self.parallel_updates = test_semaphore

        async def async_update(self) -> None:
            """Test update."""
            updates.append(self._count)
            await test_lock.acquire()

    ent_1 = AsyncEntity("sensor.test_1", 1)
    ent_2 = AsyncEntity("sensor.test_2", 2)
    ent_3 = AsyncEntity("sensor.test_3", 3)

    await test_lock.acquire()

    try:
        ent_1.async_schedule_update_ha_state(True)
        ent_2.async_schedule_update_ha_state(True)
        ent_3.async_schedule_update_ha_state(True)

        while True:
            if len(updates) >= 1:
                break
            await asyncio.sleep(0)

        assert len(updates) == 1
        assert updates == [1]

        updates.clear()
        test_lock.release()
        await asyncio.sleep(0)

        while True:
            if len(updates) >= 1:
                break
            await asyncio.sleep(0)

        assert len(updates) == 1
        assert updates == [2]

        updates.clear()
        test_lock.release()
        await asyncio.sleep(0)

        while True:
            if len(updates) >= 1:
                break
            await asyncio.sleep(0)

        assert len(updates) == 1
        assert updates == [3]

        updates.clear()
        test_lock.release()
        await asyncio.sleep(0)

    finally:
        # we may have more than one lock need to release in case test failed
        for _ in updates:
            test_lock.release()
            await asyncio.sleep(0)
        test_lock.release()


async def test_update_cancelled_while_waiting_for_parallel_updates(
    hass: HomeAssistant,
) -> None:
    """Test a cancelled update does not block later updates."""
    updates = 0
    semaphore = asyncio.Semaphore(1)

    class AsyncEntity(entity.Entity):
        """Test entity."""

        def __init__(self) -> None:
            """Initialize Async test entity."""
            self.entity_id = "sensor.test"
            self.hass = hass
            self.parallel_updates = semaphore

        async def async_update(self) -> None:
            """Test update."""
            nonlocal updates
            updates += 1

    ent = AsyncEntity()

    await semaphore.acquire()
    task = hass.async_create_task(ent.async_device_update())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    semaphore.release()

    await ent.async_device_update()

    assert updates == 1


async def test_request_call_cancelled_while_waiting_for_parallel_updates(
    hass: HomeAssistant,
) -> None:
    """Test a request call cancelled while waiting for a slot closes its coroutine."""
    semaphore = asyncio.Semaphore(1)
    ent = entity.Entity()
    ent.hass = hass
    ent.parallel_updates = semaphore

    async def request() -> None:
        """Test request."""

    coro = request()

    await semaphore.acquire()
    task = hass.async_create_task(ent.async_request_call(coro))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED


async def test_async_parallel_updates_with_two(hass: HomeAssistant) -> None:
    """Test parallel updates with 2 (parallel)."""
    updates = []
    test_lock = asyncio.Lock()
    test_semaphore = asyncio.Semaphore(2)

    class AsyncEntity(entity.Entity):
        """Test entity."""

        def __init__(self, entity_id: str, count: int) -> None:
            """Initialize Async test entity."""
            self.entity_id = entity_id
            self.hass = hass
            self._count = count
            self.parallel_updates = test_semaphore

        async def async_update(self) -> None:
            """Test update."""
            updates.append(self._count)
            await test_lock.acquire()

    ent_1 = AsyncEntity("sensor.test_1", 1)
    ent_2 = AsyncEntity("sensor.test_2", 2)
    ent_3 = AsyncEntity("sensor.test_3", 3)
    ent_4 = AsyncEntity("sensor.test_4", 4)

    await test_lock.acquire()

    try:
        ent_1.async_schedule_update_ha_state(True)
        ent_2.async_schedule_update_ha_state(True)
        ent_3.async_schedule_update_ha_state(True)
        ent_4.async_schedule_update_ha_state(True)

        while True:
            if len(updates) >= 2:
                break
            await asyncio.sleep(0)

        assert len(updates) == 2
        assert updates == [1, 2]

        updates.clear()
        test_lock.release()
        await asyncio.sleep(0)
        test_lock.release()
        await asyncio.sleep(0)

        while True:
            if len(updates) >= 2:
                break
            await asyncio.sleep(0)

        assert len(updates) == 2
        assert updates == [3, 4]

        updates.clear()
        test_lock.release()
        await asyncio.sleep(0)
        test_lock.release()
        await asyncio.sleep(0)
    finally:
        # we may have more than one lock need to release in case test failed
        for _ in updates:
            test_lock.release()
            await asyncio.sleep(0)
        test_lock.release()


async def test_async_parallel_updates_with_one_using_executor(
    hass: HomeAssistant,
) -> None:
    """Test parallel updates with 1 (sequential) using the executor."""
    test_semaphore = asyncio.Semaphore(1)
    locked = []

    class SyncEntity(entity.Entity):
        """Test entity."""

        def __init__(self, entity_id: str) -> None:
            """Initialize sync test entity."""
            self.entity_id = entity_id
            self.hass = hass
            self.parallel_updates = test_semaphore

        def update(self) -> None:
            """Test update."""
            locked.append(self.parallel_updates.locked())

    entities = [SyncEntity(f"sensor.test_{i}") for i in range(3)]

    await asyncio.gather(
        *[
            hass.async_create_task(
                ent.async_update_ha_state(True),
                f"Entity schedule update ha state {ent.entity_id}",
            )
            for ent in entities
        ]
    )

    assert locked == [True, True, True]


async def test_async_remove_no_platform(hass: HomeAssistant) -> None:
    """Test async_remove method when no platform set."""
    ent = entity.Entity()
    ent.hass = hass
    ent.entity_id = "test.test"
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    ent.async_write_ha_state()
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    assert len(hass.states.async_entity_ids()) == 1
    await ent.async_remove()
    assert len(hass.states.async_entity_ids()) == 0
    assert ent._platform_state is entity.EntityPlatformState.REMOVED


async def test_async_remove_runs_callbacks(hass: HomeAssistant) -> None:
    """Test async_remove runs on_remove callback."""
    result = []

    platform = MockEntityPlatform(hass, domain="test")
    ent = entity.Entity()
    ent.entity_id = "test.test"
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])
    assert ent._platform_state is entity.EntityPlatformState.ADDED
    ent.async_on_remove(lambda: result.append(1))
    await ent.async_remove()
    assert len(result) == 1
    assert ent._platform_state == entity.EntityPlatformState.REMOVED


async def test_async_remove_reports_the_original_error(hass: HomeAssistant) -> None:
    """Test a failing removal surfaces its own exception."""

    class MockEntityFailingRemoval(entity.Entity):
        """Entity that cannot be removed cleanly."""

        async def async_will_remove_from_hass(self) -> None:
            """Fail while being removed."""
            raise ValueError("Boom")

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntityFailingRemoval()
    ent.entity_id = "test.test"
    await platform.async_add_entities([ent])

    with pytest.raises(ValueError, match="Boom"):
        await ent.async_remove()


async def test_async_remove_removes_state_when_will_remove_fails(
    hass: HomeAssistant,
) -> None:
    """Test a failing removal hook still removes the state."""

    class MockEntityFailingRemoval(entity.Entity):
        """Entity that cannot be removed cleanly."""

        async def async_will_remove_from_hass(self) -> None:
            """Fail while being removed."""
            raise ValueError("Boom")

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntityFailingRemoval()
    ent.entity_id = "test.test"
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test") is not None

    with pytest.raises(ValueError, match="Boom"):
        await ent.async_remove()

    assert hass.states.get("test.test") is None


async def test_async_remove_ignores_in_flight_polling(hass: HomeAssistant) -> None:
    """Test in flight polling is ignored after removing."""
    result = []

    platform = MockEntityPlatform(hass, domain="test")
    ent = entity.Entity()
    ent.entity_id = "test.test"
    ent.async_on_remove(lambda: result.append(1))
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test").state == STATE_UNKNOWN

    # Remove the entity from the entity registry
    await ent.async_remove()
    assert len(result) == 1
    assert hass.states.get("test.test") is None

    # Simulate an in-flight poll after the entity was removed
    ent.async_write_ha_state()
    assert len(result) == 1
    assert hass.states.get("test.test") is None


async def test_async_remove_twice(hass: HomeAssistant) -> None:
    """Test removing an entity twice only cleans up once."""
    result = []

    class MockEntity(entity.Entity):
        def __init__(self) -> None:
            self.remove_calls = []

        async def async_will_remove_from_hass(self) -> None:
            self.remove_calls.append(None)

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    ent.hass = hass
    ent.entity_id = "test.test"
    ent.async_on_remove(lambda: result.append(1))
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test").state == STATE_UNKNOWN

    await ent.async_remove()
    assert len(result) == 1
    assert len(ent.remove_calls) == 1
    assert ent._platform_state is entity.EntityPlatformState.REMOVED

    await ent.async_remove()
    assert len(result) == 1
    assert len(ent.remove_calls) == 1
    assert ent._platform_state is entity.EntityPlatformState.REMOVED


async def test_async_remove_cancel_concurrent_waiter(hass: HomeAssistant) -> None:
    """Test cancelling a concurrent remove does not break the in-progress remove."""
    release = asyncio.Event()

    class MockEntitySlowRemoval(entity.Entity):
        """Entity that blocks while being removed."""

        async def async_will_remove_from_hass(self) -> None:
            """Block until released."""
            await release.wait()

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntitySlowRemoval()
    ent.entity_id = "test.test"
    await platform.async_add_entities([ent])

    owner = hass.async_create_task(ent.async_remove())
    await asyncio.sleep(0)
    waiter = hass.async_create_task(ent.async_remove())
    other_waiter = hass.async_create_task(ent.async_remove())
    await asyncio.sleep(0)

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    release.set()
    await owner
    await other_waiter
    assert hass.states.get("test.test") is None


async def test_set_context(hass: HomeAssistant) -> None:
    """Test setting context."""
    context = Context()
    ent = entity.Entity()
    ent.hass = hass
    ent.entity_id = "hello.world"
    ent.async_set_context(context)
    ent.async_write_ha_state()
    assert hass.states.get("hello.world").context == context


async def test_set_context_expired(hass: HomeAssistant) -> None:
    """Test setting context."""
    context = Context()

    with patch("homeassistant.helpers.entity.CONTEXT_RECENT_TIME_SECONDS", -5):
        ent = entity.Entity()
        ent.hass = hass
        ent.entity_id = "hello.world"
        ent.async_set_context(context)
        ent.async_write_ha_state()

    assert hass.states.get("hello.world").context != context
    assert ent._context is None
    assert ent._context_set is None


async def test_warn_disabled(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test we warn once if we write to a disabled entity."""
    entry = RegistryEntryWithDefaults(
        entity_id="hello.world",
        unique_id="test-unique-id",
        platform="test-platform",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    mock_registry(hass, {"hello.world": entry})

    ent = entity.Entity()
    ent.hass = hass
    ent.entity_id = "hello.world"
    ent.registry_entry = entry
    ent.platform = MagicMock(platform_name="test-platform")

    caplog.clear()
    ent.async_write_ha_state()
    assert hass.states.get("hello.world") is None
    assert "Entity hello.world is incorrectly being triggered" in caplog.text

    caplog.clear()
    ent.async_write_ha_state()
    assert hass.states.get("hello.world") is None
    assert caplog.text == ""


async def test_disabled_in_entity_registry(hass: HomeAssistant) -> None:
    """Test entity is removed if we disable entity registry entry."""
    entry = RegistryEntryWithDefaults(
        entity_id="hello.world",
        unique_id="test-unique-id",
        platform="test-platform",
        disabled_by=None,
    )
    registry = mock_registry(hass, {"hello.world": entry})

    ent = entity.Entity()
    ent.hass = hass
    ent.entity_id = "hello.world"
    ent.registry_entry = entry
    assert ent.enabled is True

    ent.add_to_platform_start(hass, MagicMock(platform_name="test-platform"), None)
    await ent.add_to_platform_finish()
    assert hass.states.get("hello.world") is not None

    entry2 = registry.async_update_entity(
        "hello.world", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert entry2 != entry
    assert ent.registry_entry == entry2
    assert ent.enabled is False
    assert hass.states.get("hello.world") is None

    entry3 = registry.async_update_entity("hello.world", disabled_by=None)
    await hass.async_block_till_done()
    assert entry3 != entry2
    # Entry is no longer updated, entity is no longer tracking changes
    assert ent.registry_entry == entry2


async def test_capability_attrs(hass: HomeAssistant) -> None:
    """Test we still include capabilities even when unavailable."""
    with (
        patch.object(entity.Entity, "available", PropertyMock(return_value=False)),
        patch.object(
            entity.Entity,
            "capability_attributes",
            PropertyMock(return_value={"always": "there"}),
        ),
    ):
        ent = entity.Entity()
        ent.hass = hass
        ent.entity_id = "hello.world"
        ent.async_write_ha_state()

    state = hass.states.get("hello.world")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes["always"] == "there"


async def test_warn_slow_write_state(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Check that we log a warning if reading properties takes too long."""
    mock_entity = entity.Entity()
    mock_entity.hass = hass
    mock_entity.entity_id = "comp_test.test_entity"
    mock_entity.platform_data = MagicMock(platform_name="hue")
    mock_entity._platform_state = entity.EntityPlatformState.ADDED

    with patch("homeassistant.helpers.entity.timer", side_effect=[0, 10]):
        mock_entity.async_write_ha_state()

    assert (
        "Updating state for comp_test.test_entity "
        "(<class 'homeassistant.helpers.entity.Entity'>) "
        "took 10.000 seconds. Please create a bug report at "
        "https://github.com/home-assistant/core/issues?"
        "q=is%3Aopen+is%3Aissue+label%3A%22integration%3A+hue%22"
    ) in caplog.text


async def test_warn_slow_write_state_custom_component(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Check that we log a warning if reading properties takes too long."""

    class CustomComponentEntity(entity.Entity):
        """Custom component entity."""

        __module__ = "custom_components.bla.sensor"

    mock_entity = CustomComponentEntity()
    mock_entity.hass = hass
    mock_entity.entity_id = "comp_test.test_entity"
    mock_entity.platform_data = MagicMock(platform_name="hue")
    mock_entity._platform_state = entity.EntityPlatformState.ADDED

    with patch("homeassistant.helpers.entity.timer", side_effect=[0, 10]):
        mock_entity.async_write_ha_state()

    assert (
        "Updating state for comp_test.test_entity (<class 'custom_components.bla.sensor"
        ".test_warn_slow_write_state_custom_component.<locals>.CustomComponentEntity'>)"
        " took 10.000 seconds. Please report it to the author of the 'hue' custom "
        "integration"
    ) in caplog.text


async def test_setup_source(hass: HomeAssistant) -> None:
    """Check that we register sources correctly."""
    platform = MockEntityPlatform(hass)

    entity_platform = MockEntity(name="Platform Config Source")
    await platform.async_add_entities([entity_platform])

    platform.config_entry = MockConfigEntry()
    entity_entry = MockEntity(name="Config Entry Source")
    await platform.async_add_entities([entity_entry])

    assert entity.entity_sources(hass) == {
        "test_domain.platform_config_source": {
            "domain": "test_platform",
        },
        "test_domain.config_entry_source": {
            "config_entry": platform.config_entry.entry_id,
            "domain": "test_platform",
        },
    }

    await platform.async_reset()

    assert entity.entity_sources(hass) == {}


async def test_removing_entity_unavailable(hass: HomeAssistant) -> None:
    """Test removing an entity that is still registered creates an unavailable state."""
    platform = MockEntityPlatform(hass, domain="hello")
    ent = entity.Entity()
    ent.entity_id = "hello.world"
    ent._attr_unique_id = "test-unique-id"
    await platform.async_add_entities([ent])

    state = hass.states.get("hello.world")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    await ent.async_remove()

    state = hass.states.get("hello.world")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_get_supported_features_entity_registry(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test get_supported_features falls back to entity registry."""
    entity_id = entity_registry.async_get_or_create(
        "hello", "world", "5678", supported_features=456
    ).entity_id
    assert entity.get_supported_features(hass, entity_id) == 456


async def test_get_supported_features_prioritize_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test get_supported_features gives priority to state."""
    entity_id = entity_registry.async_get_or_create(
        "hello", "world", "5678", supported_features=456
    ).entity_id
    assert entity.get_supported_features(hass, entity_id) == 456

    hass.states.async_set(entity_id, None, {"supported_features": 123})

    assert entity.get_supported_features(hass, entity_id) == 123


async def test_get_supported_features_raises_on_unknown(hass: HomeAssistant) -> None:
    """Test get_supported_features raises on unknown entity_id."""
    with pytest.raises(HomeAssistantError):
        entity.get_supported_features(hass, "hello.world")


async def test_float_conversion(hass: HomeAssistant) -> None:
    """Test conversion of float state to string rounds."""
    assert 2.4 + 1.2 != 3.6
    with patch.object(entity.Entity, "state", PropertyMock(return_value=2.4 + 1.2)):
        ent = entity.Entity()
        ent.hass = hass
        ent.entity_id = "hello.world"
        ent.async_write_ha_state()

    state = hass.states.get("hello.world")
    assert state is not None
    assert state.state == "3.6"


async def test_attribution_attribute(hass: HomeAssistant) -> None:
    """Test attribution attribute."""
    mock_entity = entity.Entity()
    mock_entity.hass = hass
    mock_entity.entity_id = "hello.world"
    mock_entity._attr_attribution = "Home Assistant"

    mock_entity.async_schedule_update_ha_state(True)
    await hass.async_block_till_done()

    state = hass.states.get(mock_entity.entity_id)
    assert state.attributes.get(EntityStateAttribute.ATTRIBUTION) == "Home Assistant"


async def test_entity_category_property(hass: HomeAssistant) -> None:
    """Test entity category property."""
    mock_entity1 = entity.Entity()
    mock_entity1.hass = hass
    mock_entity1.entity_description = entity.EntityDescription(
        key="abc", entity_category="ignore_me"
    )
    mock_entity1.entity_id = "hello.world"
    mock_entity1._attr_entity_category = EntityCategory.CONFIG
    assert mock_entity1.entity_category == "config"

    mock_entity2 = entity.Entity()
    mock_entity2.hass = hass
    mock_entity2.entity_description = entity.EntityDescription(
        key="abc", entity_category=EntityCategory.CONFIG
    )
    mock_entity2.entity_id = "hello.world"
    assert mock_entity2.entity_category == "config"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("config", EntityCategory.CONFIG),
        ("diagnostic", EntityCategory.DIAGNOSTIC),
    ],
)
def test_entity_category_schema(value, expected) -> None:
    """Test entity category schema."""
    schema = probatio.Schema(entity.ENTITY_CATEGORIES_SCHEMA)
    result = schema(value)
    assert result == expected
    assert isinstance(result, EntityCategory)


@pytest.mark.parametrize("value", [None, "non_existing"])
def test_entity_category_schema_error(value) -> None:
    """Test entity category schema."""
    schema = probatio.Schema(entity.ENTITY_CATEGORIES_SCHEMA)
    with pytest.raises(
        probatio.Invalid,
        match=r"expected EntityCategory or one of 'config', 'diagnostic'",
    ):
        schema(value)


async def test_entity_description_fallback() -> None:
    """Test entity description has same defaults as entity."""
    ent = entity.Entity()
    ent_with_description = entity.Entity()
    ent_with_description.entity_description = entity.EntityDescription(key="test")

    for field in dataclasses.fields(entity.EntityDescription._dataclass):
        if field.name == "key":
            continue

        assert getattr(ent, field.name) == getattr(ent_with_description, field.name)


async def _test_friendly_name(
    hass: HomeAssistant,
    ent: entity.Entity,
    expected_friendly_name: str | None,
) -> None:
    """Test friendly name."""

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([ent])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1
    state = hass.states.async_all()[0]
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == expected_friendly_name
    )

    await async_update_entity(hass, ent.entity_id)
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == expected_friendly_name
    )


@pytest.mark.parametrize("has_entity_name", [False, True])
async def test_friendly_name_empty_override_uses_device_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    has_entity_name: bool,
) -> None:
    """Test an empty name follows the device until the override is reset."""
    ent = MockEntity(
        unique_id="empty_name",
        device_info={
            "identifiers": {("test", "device")},
            "name": "Device Bla",
        },
        has_entity_name=has_entity_name,
        name="Temperature",
    )
    await _test_friendly_name(hass, ent, "Device Bla Temperature")

    entry = entity_registry.async_update_entity(ent.entity_id, name="")
    await hass.async_block_till_done()
    assert (
        hass.states.get(ent.entity_id).attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "Device Bla"
    )

    assert entry.device_id is not None
    device_registry.async_update_device(entry.device_id, name_by_user="Living room")
    await hass.async_block_till_done()
    assert (
        hass.states.get(ent.entity_id).attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "Living room"
    )

    entity_registry.async_update_entity(ent.entity_id, name=None)
    await hass.async_block_till_done()
    assert (
        hass.states.get(ent.entity_id).attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "Living room Temperature"
    )


@pytest.mark.parametrize(
    (
        "has_entity_name",
        "entity_name",
        "device_name",
        "expected_friendly_name",
    ),
    [
        (False, "Entity Blu", "Device Bla", "Device Bla Entity Blu"),
        (False, "Device Bla Entity Blu", "Device Bla", "Device Bla Entity Blu"),
        (False, None, "Device Bla", "Device Bla"),
        (True, "Entity Blu", "Device Bla", "Device Bla Entity Blu"),
        (True, None, "Device Bla", "Device Bla"),
        (True, "Entity Blu", Undefined, "Mock Title Entity Blu"),
        (True, "Entity Blu", None, "Mock Title Entity Blu"),
    ],
)
async def test_friendly_name_attr(
    hass: HomeAssistant,
    has_entity_name: bool,
    entity_name: str | None,
    device_name: str | Undefined | None,
    expected_friendly_name: str | None,
) -> None:
    """Test friendly name when the entity uses _attr_*."""

    ent = MockEntity(
        unique_id="qwer",
        device_info={
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": device_name,
        },
    )
    ent._attr_has_entity_name = has_entity_name
    ent._attr_name = entity_name
    await _test_friendly_name(
        hass,
        ent,
        expected_friendly_name,
    )


@pytest.mark.parametrize(
    ("has_entity_name", "entity_name", "expected_friendly_name"),
    [
        (False, "Entity Blu", "Device Bla Entity Blu"),
        (False, "Device Bla Entity Blu", "Device Bla Entity Blu"),
        (False, None, "Device Bla"),
        (False, Undefined, "Device Bla"),
        (True, "Entity Blu", "Device Bla Entity Blu"),
        (True, None, "Device Bla"),
        (True, Undefined, "Device Bla"),
    ],
)
async def test_friendly_name_description(
    hass: HomeAssistant,
    has_entity_name: bool,
    entity_name: str | None,
    expected_friendly_name: str | None,
) -> None:
    """Test friendly name when the entity has an entity description."""

    ent = MockEntity(
        unique_id="qwer",
        device_info={
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": "Device Bla",
        },
    )
    ent.entity_description = entity.EntityDescription(
        "test", has_entity_name=has_entity_name, name=entity_name
    )
    await _test_friendly_name(
        hass,
        ent,
        expected_friendly_name,
    )


@pytest.mark.parametrize(
    ("has_entity_name", "entity_name", "expected_friendly_name"),
    [
        (False, "Entity Blu", "Device Bla Entity Blu"),
        (False, "Device Bla Entity Blu", "Device Bla Entity Blu"),
        (False, None, "Device Bla"),
        (False, Undefined, "Device Bla"),
        (True, "Entity Blu", "Device Bla Entity Blu"),
        (True, None, "Device Bla"),
        (True, Undefined, "Device Bla English cls"),
    ],
)
async def test_friendly_name_description_device_class_name(
    hass: HomeAssistant,
    has_entity_name: bool,
    entity_name: str | None,
    expected_friendly_name: str | None,
) -> None:
    """Test friendly name when the entity has an entity description."""

    translations = {
        "en": {"component.test_domain.entity_component.test_class.name": "English cls"},
    }

    async def async_get_translations(
        hass: HomeAssistant,
        language: str,
        category: str,
        integrations: Iterable[str] | None = None,
        config_flow: bool | None = None,
    ) -> dict[str, Any]:
        """Return all backend translations."""
        return translations[language]

    class DeviceClassNameMockEntity(MockEntity):
        def _default_to_device_class_name(self) -> bool:
            """Return True if an unnamed entity should be named by its device class."""
            return True

    ent = DeviceClassNameMockEntity(
        unique_id="qwer",
        device_info={
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": "Device Bla",
        },
    )
    ent.entity_description = entity.EntityDescription(
        "test",
        device_class="test_class",
        has_entity_name=has_entity_name,
        name=entity_name,
    )
    with patch(
        "homeassistant.helpers.entity_platform.translation.async_get_translations",
        side_effect=async_get_translations,
    ):
        await _test_friendly_name(
            hass,
            ent,
            expected_friendly_name,
        )


@pytest.mark.parametrize(
    (
        "has_entity_name",
        "translation_key",
        "translations",
        "placeholders",
        "expected_friendly_name",
    ),
    [
        (False, None, None, None, "Device Bla Entity Blu"),
        (True, None, None, None, "Device Bla Entity Blu"),
        (
            True,
            "test_entity",
            {
                "en": {
                    "component.test.entity.test_domain.test_entity.name": "English ent"
                },
            },
            None,
            "Device Bla English ent",
        ),
        (
            True,
            "test_entity",
            {
                "en": {
                    "component.test.entity.test_domain"
                    ".test_entity.name": "{placeholder} English ent"
                },
            },
            {"placeholder": "special"},
            "Device Bla special English ent",
        ),
        (
            True,
            "test_entity",
            {
                "en": {
                    "component.test.entity.test_domain"
                    ".test_entity.name": "English ent {placeholder}"
                },
            },
            {"placeholder": "special"},
            "Device Bla English ent special",
        ),
    ],
)
async def test_entity_name_translation_placeholders(
    hass: HomeAssistant,
    has_entity_name: bool,
    translation_key: str | None,
    translations: dict[str, str] | None,
    placeholders: dict[str, str] | None,
    expected_friendly_name: str | None,
) -> None:
    """Test friendly name when the entity name translation has placeholders."""

    async def async_get_translations(
        hass: HomeAssistant,
        language: str,
        category: str,
        integrations: Iterable[str] | None = None,
        config_flow: bool | None = None,
    ) -> dict[str, Any]:
        """Return all backend translations."""
        return translations[language]

    ent = MockEntity(
        unique_id="qwer",
        device_info={
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": "Device Bla",
        },
    )
    ent.entity_description = entity.EntityDescription(
        "test",
        has_entity_name=has_entity_name,
        translation_key=translation_key,
        name="Entity Blu",
    )
    if placeholders is not None:
        ent._attr_translation_placeholders = placeholders
    with patch(
        "homeassistant.helpers.entity_platform.translation.async_get_translations",
        side_effect=async_get_translations,
    ):
        await _test_friendly_name(hass, ent, expected_friendly_name)


@pytest.mark.parametrize(
    (
        "translation_key",
        "translations",
        "placeholders",
        "release_channel",
        "expected_error",
    ),
    [
        (
            "test_entity",
            {
                "en": {
                    "component.test.entity.test_domain"
                    ".test_entity.name": "{placeholder} English ent {2ndplaceholder}"
                },
            },
            {"placeholder": "special"},
            ReleaseChannel.STABLE,
            (
                "has translation placeholders '{'placeholder': 'special'}' which do "
                "not match the name '{placeholder} English ent {2ndplaceholder}'"
            ),
        ),
        (
            "test_entity",
            {
                "en": {
                    "component.test.entity.test_domain"
                    ".test_entity.name": "{placeholder} English ent {2ndplaceholder}"
                },
            },
            {"placeholder": "special"},
            ReleaseChannel.BETA,
            "HomeAssistantError: Missing placeholder '2ndplaceholder'",
        ),
        (
            "test_entity",
            {
                "en": {
                    "component.test.entity.test_domain"
                    ".test_entity.name": "{placeholder} English ent"
                },
            },
            None,
            ReleaseChannel.STABLE,
            (
                "has translation placeholders '{}' which do "
                "not match the name '{placeholder} English ent'"
            ),
        ),
    ],
)
async def test_entity_name_translation_placeholder_errors(
    hass: HomeAssistant,
    translation_key: str | None,
    translations: dict[str, str] | None,
    placeholders: dict[str, str] | None,
    release_channel: ReleaseChannel,
    expected_error: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test entity name translation has placeholder issues."""

    async def async_get_translations(
        hass: HomeAssistant,
        language: str,
        category: str,
        integrations: Iterable[str] | None = None,
        config_flow: bool | None = None,
    ) -> dict[str, Any]:
        """Return all backend translations."""
        return translations[language]

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([ent])

    ent = MockEntity(
        unique_id="qwer",
    )
    ent.entity_description = entity.EntityDescription(
        "test",
        has_entity_name=True,
        translation_key=translation_key,
        name="Entity Blu",
    )
    if placeholders is not None:
        ent._attr_translation_placeholders = placeholders

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    caplog.clear()

    with (
        patch(
            "homeassistant.helpers.entity_platform.translation.async_get_translations",
            side_effect=async_get_translations,
        ),
        patch(
            "homeassistant.helpers.entity.get_release_channel",
            return_value=release_channel,
        ),
    ):
        await entity_platform.async_setup_entry(config_entry)

    assert expected_error in caplog.text


@pytest.mark.parametrize(
    ("has_entity_name", "entity_name", "expected_friendly_name"),
    [
        (False, "Entity Blu", "Device Bla Entity Blu"),
        (False, "Device Bla Entity Blu", "Device Bla Entity Blu"),
        (False, None, "Device Bla"),
        (False, Undefined, "Device Bla"),
        (True, "Entity Blu", "Device Bla Entity Blu"),
        (True, None, "Device Bla"),
        (True, Undefined, "Device Bla"),
    ],
)
async def test_friendly_name_property(
    hass: HomeAssistant,
    has_entity_name: bool,
    entity_name: str | None,
    expected_friendly_name: str | None,
) -> None:
    """Test friendly name when the entity has overridden the name property."""

    ent = MockEntity(
        unique_id="qwer",
        device_info={
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": "Device Bla",
        },
        has_entity_name=has_entity_name,
        name=entity_name,
    )
    await _test_friendly_name(
        hass,
        ent,
        expected_friendly_name,
    )


@pytest.mark.parametrize(
    ("has_entity_name", "entity_name", "expected_friendly_name"),
    [
        (False, "Entity Blu", "Device Bla Entity Blu"),
        (False, "Device Bla Entity Blu", "Device Bla Entity Blu"),
        (False, None, "Device Bla"),
        (False, Undefined, "Device Bla"),
        (True, "Entity Blu", "Device Bla Entity Blu"),
        (True, None, "Device Bla"),
        # Won't use the device class name because the entity overrides the name property
        (True, Undefined, "Device Bla"),
    ],
)
async def test_friendly_name_property_device_class_name(
    hass: HomeAssistant,
    has_entity_name: bool,
    entity_name: str | None,
    expected_friendly_name: str | None,
) -> None:
    """Test friendly name when the entity has overridden the name property."""

    translations = {
        "en": {"component.test_domain.entity_component.test_class.name": "English cls"},
    }

    async def async_get_translations(
        hass: HomeAssistant,
        language: str,
        category: str,
        integrations: Iterable[str] | None = None,
        config_flow: bool | None = None,
    ) -> dict[str, Any]:
        """Return all backend translations."""
        return translations[language]

    class DeviceClassNameMockEntity(MockEntity):
        def _default_to_device_class_name(self) -> bool:
            """Return True if an unnamed entity should be named by its device class."""
            return True

    ent = DeviceClassNameMockEntity(
        unique_id="qwer",
        device_class="test_class",
        device_info={
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": "Device Bla",
        },
        has_entity_name=has_entity_name,
        name=entity_name,
    )
    with patch(
        "homeassistant.helpers.entity_platform.translation.async_get_translations",
        side_effect=async_get_translations,
    ):
        await _test_friendly_name(
            hass,
            ent,
            expected_friendly_name,
        )


@pytest.mark.parametrize(
    ("has_entity_name", "expected_friendly_name"),
    [
        (False, "Device Bla"),
        (True, "Device Bla English cls"),
    ],
)
async def test_friendly_name_device_class_name(
    hass: HomeAssistant,
    has_entity_name: bool,
    expected_friendly_name: str | None,
) -> None:
    """Test friendly name when the entity has not set the name in any way."""

    translations = {
        "en": {"component.test_domain.entity_component.test_class.name": "English cls"},
    }

    async def async_get_translations(
        hass: HomeAssistant,
        language: str,
        category: str,
        integrations: Iterable[str] | None = None,
        config_flow: bool | None = None,
    ) -> dict[str, Any]:
        """Return all backend translations."""
        return translations[language]

    class DeviceClassNameMockEntity(MockEntity):
        def _default_to_device_class_name(self) -> bool:
            """Return True if an unnamed entity should be named by its device class."""
            return True

    ent = DeviceClassNameMockEntity(
        unique_id="qwer",
        device_class="test_class",
        device_info={
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": "Device Bla",
        },
        has_entity_name=has_entity_name,
    )
    with patch(
        "homeassistant.helpers.entity_platform.translation.async_get_translations",
        side_effect=async_get_translations,
    ):
        await _test_friendly_name(
            hass,
            ent,
            expected_friendly_name,
        )


async def test_friendly_name_ignores_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that the entity's area is not included in the friendly name."""
    area = area_registry.async_create("Living Room")
    entry = entity_registry.async_get_or_create(
        "test_domain",
        "test",
        "qwer",
        original_name="Entity Blu",
        has_entity_name=True,
    )
    entity_registry.async_update_entity(entry.entity_id, area_id=area.id)

    ent = MockEntity(
        unique_id="qwer",
        device_info={
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": "Device Bla",
        },
    )
    ent._attr_has_entity_name = True
    ent._attr_name = "Entity Blu"

    await _test_friendly_name(hass, ent, "Device Bla Entity Blu")

    assert entity_registry.async_get(ent.entity_id).area_id == area.id


@pytest.mark.parametrize(
    (
        "entity_name",
        "expected_friendly_name1",
        "expected_friendly_name2",
        "expected_friendly_name3",
    ),
    [
        (
            "Entity Blu",
            "Device Bla Entity Blu",
            "Device Bla2 Entity Blu",
            "New Device Entity Blu",
        ),
        (
            None,
            "Device Bla",
            "Device Bla2",
            "New Device",
        ),
    ],
)
async def test_friendly_name_updated(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    entity_name: str | None,
    expected_friendly_name1: str,
    expected_friendly_name2: str,
    expected_friendly_name3: str,
) -> None:
    """Test friendly name is updated when device or entity registry updates."""

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                MockEntity(
                    unique_id="qwer",
                    device_info={
                        "identifiers": {("hue", "1234")},
                        "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
                        "name": "Device Bla",
                    },
                    has_entity_name=True,
                    name=entity_name,
                ),
            ]
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1
    state = hass.states.async_all()[0]
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == expected_friendly_name1
    )

    device = device_registry.async_get_device_by_identifier(
        ("hue", "1234"), config_entry.entry_id
    )
    device_registry.async_update_device(device.id, name_by_user="Device Bla2")
    await hass.async_block_till_done()

    state = hass.states.async_all()[0]
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == expected_friendly_name2
    )

    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("hue", "5678")},
        name="New Device",
    )
    entity_registry.async_update_entity(state.entity_id, device_id=device.id)
    await hass.async_block_till_done()

    state = hass.states.async_all()[0]
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == expected_friendly_name3
    )


@pytest.mark.parametrize(
    (
        "entity_kwargs",
        "new_device_identifier",
        "expected_device_identifier",
        "expected_friendly_name_after_move",
        "expected_friendly_name_final",
    ),
    [
        pytest.param(
            {},
            ("test", "new"),
            ("test", "new"),
            "New Device Entity",
            "New renamed Entity",
            id="no_device_to_device",
        ),
        pytest.param(
            {"device_info": {"identifiers": {("test", "old")}}},
            ("test", "new"),
            ("test", "new"),
            "New Device Entity",
            "New renamed Entity",
            id="device_to_other_device",
        ),
        pytest.param(
            {"device_info": {"identifiers": {("test", "old")}}},
            None,
            None,
            "Entity",
            "Entity",
            id="device_to_no_device",
        ),
    ],
)
async def test_device_updates_follow_device_id_change(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    entity_kwargs: dict[str, Any],
    new_device_identifier: tuple[str, str] | None,
    expected_device_identifier: tuple[str, str] | None,
    expected_friendly_name_after_move: str,
    expected_friendly_name_final: str,
) -> None:
    """Test device registry updates track the entity's current device.

    After a device_id change, updates of the new device must be applied, and
    updates of the previous device must not be.
    """
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    old_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "old")},
        name="Old Device",
    )
    new_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "new")},
        name="New Device",
    )
    devices = {("test", "old"): old_device, ("test", "new"): new_device, None: None}
    device_ids = {("test", "old"): old_device.id, ("test", "new"): new_device.id}

    ent = MockEntity(
        unique_id="qwer", has_entity_name=True, name="Entity", **entity_kwargs
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([ent])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )
    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    entity_registry.async_update_entity(
        ent.entity_id, device_id=device_ids.get(new_device_identifier)
    )
    await hass.async_block_till_done()
    expected_device = devices[expected_device_identifier]
    assert ent.device_entry == expected_device
    state = hass.states.get(ent.entity_id)
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME]
        == expected_friendly_name_after_move
    )

    # Renaming the previous device must not affect the entity
    device_registry.async_update_device(old_device.id, name_by_user="Old renamed")
    await hass.async_block_till_done()
    assert ent.device_entry == expected_device
    state = hass.states.get(ent.entity_id)
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME]
        == expected_friendly_name_after_move
    )

    # Renaming the new device must update the entity
    device_registry.async_update_device(new_device.id, name_by_user="New renamed")
    await hass.async_block_till_done()
    state = hass.states.get(ent.entity_id)
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME]
        == expected_friendly_name_final
    )


async def test_device_entry_cleared_when_detached_from_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test device_entry of an entity attached to another entry's device.

    When the device is removed, the entity registry detaches the cross-entry
    entity (a device_id=None update) instead of removing it; the detach must
    clear the cached device_entry.
    """
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id, identifiers={("other", "dev1")}
    )

    ent = MockEntity(unique_id="qwer")

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([ent])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    # Attach the entity to the other config entry's device, as e.g. a
    # ScannerEntity attaches to the tracked device by MAC
    entity_registry.async_update_entity(ent.entity_id, device_id=device.id)
    await hass.async_block_till_done()
    assert ent.device_entry is not None

    device_registry.async_remove_device(device.id)
    await hass.async_block_till_done()

    # The registry entry was detached from the removed device, clearing the
    # cached device entry
    registry_entry = entity_registry.async_get(ent.entity_id)
    assert registry_entry is not None
    assert registry_entry.device_id is None
    assert ent.device_entry is None


async def test_device_entry_cleared_on_registry_detach(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the cached device entry is cleared when the entity is detached.

    A registry update setting device_id to None must clear the cached
    device_entry, even while the device itself still exists.
    """
    ent = MockEntity(unique_id="qwer")

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([ent])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "dev1")}
    )
    entity_registry.async_update_entity(ent.entity_id, device_id=device.id)
    await hass.async_block_till_done()
    assert ent.device_entry is not None
    assert ent.device_entry.id == device.id

    # Detach the entity while the device remains; the cache must still clear
    entity_registry.async_update_entity(ent.entity_id, device_id=None)
    await hass.async_block_till_done()

    assert device_registry.async_get(device.id) is not None
    assert ent.device_entry is None


async def test_device_entry_cleared_on_device_removal(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the cached device entry is cleared when the device is removed."""

    ent = MockEntity(
        unique_id="qwer",
        device_info={
            "identifiers": {("hue", "1234")},
            "name": "Device Bla",
        },
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([ent])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        ("hue", "1234"), config_entry.entry_id
    )
    assert device is not None
    assert ent.device_entry is not None
    assert ent.device_entry.id == device.id

    device_registry.async_remove_device(device.id)
    # Cleared synchronously while the removal event is dispatched, so removal
    # callbacks of sibling entities sharing the device cannot see a stale entry
    assert ent.device_entry is None
    await hass.async_block_till_done()


async def test_shared_device_removal_from_entity_callbacks(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test sibling entities removing their shared device from callbacks.

    Integrations remove their own device from entity callbacks (e.g. a remove
    signal fanned out to every entity of the device); callbacks running after
    the first removal must observe device_entry as None, not a stale entry.
    """
    ent1 = MockEntity(unique_id="qwer", device_info={"identifiers": {("hue", "1234")}})
    ent2 = MockEntity(unique_id="asdf", device_info={"identifiers": {("hue", "1234")}})

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([ent1, ent2])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert ent1.device_entry is not None
    assert ent2.device_entry is not None

    # Both entities react to the same removal signal; without the synchronous
    # clearing, the second iteration raises KeyError on the stale device id
    for ent in (ent1, ent2):
        if ent.device_entry:
            device_registry.async_remove_device(ent.device_entry.id)

    assert ent1.device_entry is None
    assert ent2.device_entry is None
    await hass.async_block_till_done()


async def test_translation_key(hass: HomeAssistant) -> None:
    """Test translation key property."""
    mock_entity1 = entity.Entity()
    mock_entity1.hass = hass
    mock_entity1.entity_description = entity.EntityDescription(
        key="abc", translation_key="from_entity_description"
    )
    mock_entity1.entity_id = "hello.world"
    mock_entity1._attr_translation_key = "from_attr"
    assert mock_entity1.translation_key == "from_attr"

    mock_entity2 = entity.Entity()
    mock_entity2.hass = hass
    mock_entity2.entity_description = entity.EntityDescription(
        key="abc", translation_key="from_entity_description"
    )
    mock_entity2.entity_id = "hello.world"
    assert mock_entity2.translation_key == "from_entity_description"


async def test_repr(hass: HomeAssistant) -> None:
    """Test Entity.__repr__."""

    class MyEntity(MockEntity):
        """Mock entity."""

        @property
        def state(self):
            """Return the state."""
            raise ValueError("Boom")

    platform = MockEntityPlatform(hass, domain="test")
    my_entity = MyEntity(entity_id="test.test", available=False)

    # Not yet added
    assert str(my_entity) == "<entity unknown.unknown=unknown>"

    # Added
    await platform.async_add_entities([my_entity])
    assert str(my_entity) == "<entity test.test=unavailable>"

    # Removed
    await platform.async_remove_entity(my_entity.entity_id)
    assert str(my_entity) == "<entity unknown.unknown=unknown>"


async def test_warn_using_async_update_ha_state(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test we warn once when using async_update_ha_state without force_update."""
    ent = entity.Entity()
    ent.hass = hass
    ent.platform = MockEntityPlatform(hass)
    ent.entity_id = "hello.world"
    error_message = "is using self.async_update_ha_state()"

    # When forcing, it should not trigger the warning
    caplog.clear()
    await ent.async_update_ha_state(force_refresh=True)
    assert error_message not in caplog.text

    # When not forcing, it should trigger the warning
    caplog.clear()
    await ent.async_update_ha_state()
    assert error_message in caplog.text

    # When not forcing, it should not trigger the warning again
    caplog.clear()
    await ent.async_update_ha_state()
    assert error_message not in caplog.text


async def test_warn_no_platform(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test we warn am entity does not have a platform."""
    ent = entity.Entity()
    ent.hass = hass
    ent.platform = MockEntityPlatform(hass)
    ent.entity_id = "hello.world"
    error_message = "does not have a platform"

    # Without a platform, it should trigger the warning
    ent.platform = None
    caplog.clear()
    ent.async_write_ha_state()
    assert error_message in caplog.text

    # Without a platform, it should not trigger the warning again
    caplog.clear()
    ent.async_write_ha_state()
    assert error_message not in caplog.text

    # No warning if the entity has a platform
    caplog.clear()
    ent.async_write_ha_state()
    assert error_message not in caplog.text


async def test_invalid_state(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the entity helper catches InvalidState and sets state to unknown."""
    ent = entity.Entity()
    ent.entity_id = "test.test"
    ent.hass = hass

    ent._attr_state = "x" * 255
    ent.async_write_ha_state()
    assert hass.states.get("test.test").state == "x" * 255

    caplog.clear()
    long_state = "x" * 256
    ent._attr_state = long_state
    ent.async_write_ha_state()
    assert hass.states.get("test.test").state == STATE_UNKNOWN
    assert (
        "homeassistant.core",
        logging.ERROR,
        f"State {long_state} for test.test is longer than 255, "
        f"falling back to {STATE_UNKNOWN}",
    ) in caplog.record_tuples

    ent._attr_state = "x" * 255
    ent.async_write_ha_state()
    assert hass.states.get("test.test").state == "x" * 255


async def test_suggest_report_issue_built_in(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test _suggest_report_issue for an entity from a built-in integration."""
    mock_entity = entity.Entity()
    mock_entity.entity_id = "comp_test.test_entity"

    suggestion = mock_entity._suggest_report_issue()
    assert suggestion == (
        "create a bug report at https://github.com/home-assistant/core/issues"
        "?q=is%3Aopen+is%3Aissue"
    )

    mock_integration(hass, MockModule(domain="test"), built_in=True)
    platform = MockEntityPlatform(hass, domain="comp_test", platform_name="test")
    await platform.async_add_entities([mock_entity])

    suggestion = mock_entity._suggest_report_issue()
    assert suggestion == (
        "create a bug report at https://github.com/home-assistant/core/issues"
        "?q=is%3Aopen+is%3Aissue+label%3A%22integration%3A+test%22"
    )


async def test_suggest_report_issue_custom_component(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test _suggest_report_issue for an entity from a custom component."""

    class CustomComponentEntity(entity.Entity):
        """Custom component entity."""

        __module__ = "custom_components.bla.sensor"

    mock_entity = CustomComponentEntity()
    mock_entity.entity_id = "comp_test.test_entity"

    suggestion = mock_entity._suggest_report_issue()
    assert suggestion == "report it to the custom integration author"

    mock_integration(
        hass,
        MockModule(
            domain="test", partial_manifest={"issue_tracker": "https://some_url"}
        ),
        built_in=False,
    )
    platform = MockEntityPlatform(hass, domain="comp_test", platform_name="test")
    await platform.async_add_entities([mock_entity])

    suggestion = mock_entity._suggest_report_issue()
    assert suggestion == "create a bug report at https://some_url"


async def test_reuse_entity_object_after_abort(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test reuse entity object."""
    platform = MockEntityPlatform(hass, domain="test")
    ent = entity.Entity()
    ent.entity_id = "invalid"
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])
    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert "Invalid entity ID: invalid" in caplog.text
    await platform.async_add_entities([ent])
    assert ent._platform_state == entity.EntityPlatformState.REMOVED
    assert (
        "Entity 'invalid' cannot be added a second time to an entity platform"
        in caplog.text
    )


async def test_reuse_entity_object_after_entity_registry_remove(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test reuse entity object."""
    entry = entity_registry.async_get_or_create("test", "test", "5678")
    platform = MockEntityPlatform(hass, domain="test", platform_name="test")
    ent = entity.Entity()
    ent._attr_unique_id = "5678"
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])
    assert ent.registry_entry is entry
    assert len(hass.states.async_entity_ids()) == 1
    assert ent._platform_state is entity.EntityPlatformState.ADDED

    entity_registry.async_remove(entry.entity_id)
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids()) == 0
    assert ent._platform_state == entity.EntityPlatformState.REMOVED

    await platform.async_add_entities([ent])
    assert "Entity 'test.test_5678' cannot be added a second time" in caplog.text
    assert len(hass.states.async_entity_ids()) == 0
    assert ent._platform_state == entity.EntityPlatformState.REMOVED


async def test_reuse_entity_object_after_entity_registry_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test reuse entity object."""
    entry = entity_registry.async_get_or_create("test", "test", "5678")
    platform = MockEntityPlatform(hass, domain="test", platform_name="test")
    ent = entity.Entity()
    ent._attr_unique_id = "5678"
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])
    assert ent.registry_entry is entry
    assert len(hass.states.async_entity_ids()) == 1
    assert ent._platform_state is entity.EntityPlatformState.ADDED

    entity_registry.async_update_entity(
        entry.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids()) == 0
    assert ent._platform_state == entity.EntityPlatformState.REMOVED

    await platform.async_add_entities([ent])
    assert len(hass.states.async_entity_ids()) == 0
    assert "Entity 'test.test_5678' cannot be added a second time" in caplog.text
    assert ent._platform_state == entity.EntityPlatformState.REMOVED


class _LifecycleTrackingEntity(entity.Entity):
    """Entity which records calls to its add and remove hooks."""

    _attr_unique_id = "5678"

    def __init__(self) -> None:
        """Initialize the entity."""
        self.added_calls = 0
        self.remove_calls = 0
        self.on_remove_calls = 0

    async def async_added_to_hass(self) -> None:
        """Run when the entity has been added to hass."""
        self.added_calls += 1
        self.async_on_remove(self._handle_remove)

    def _handle_remove(self) -> None:
        """Run when the entity is removed."""
        self.on_remove_calls += 1

    async def async_will_remove_from_hass(self) -> None:
        """Run when the entity is about to be removed from hass."""
        self.remove_calls += 1


class _RenameTrackingEntity(_LifecycleTrackingEntity):
    """Entity which also records calls to async_entity_id_changed."""

    def __init__(self) -> None:
        """Initialize the entity."""
        super().__init__()
        self.entity_id_changed_calls: list[tuple[str, str]] = []

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Run when the entity_id has been changed."""
        self.entity_id_changed_calls.append((old_entity_id, self.entity_id))


def _assert_entity_bookkeeping(
    hass: HomeAssistant,
    platform: MockEntityPlatform,
    ent: entity.Entity,
    entity_ids: list[str],
) -> None:
    """Assert which entity_ids core tracks the entity by."""
    assert list(entity.entity_sources(hass)) == entity_ids
    expected = dict.fromkeys(entity_ids, ent)
    assert platform.entities == expected
    assert platform.domain_entities == expected
    assert platform.domain_platform_entities == expected


async def test_change_entity_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test changing entity id moves the entity without removing it."""
    entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    platform = MockEntityPlatform(hass, domain="test")
    ent = _RenameTrackingEntity()
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test").state == STATE_UNKNOWN
    assert ent.added_calls == 1
    _assert_entity_bookkeeping(hass, platform, ent, ["test.test"])

    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    added_to_domain: list[str] = []
    removed_from_domain: list[str] = []
    async_track_state_added_domain(
        hass, "test", lambda event: added_to_domain.append(event.data["entity_id"])
    )
    async_track_state_removed_domain(
        hass, "test", lambda event: removed_from_domain.append(event.data["entity_id"])
    )

    entity_registry.async_update_entity("test.test", new_entity_id="test.test2")
    await hass.async_block_till_done()

    assert ent.entity_id == "test.test2"
    assert ent.entity_id_changed_calls == [("test.test", "test.test2")]
    assert ent._platform_state is entity.EntityPlatformState.ADDED
    assert hass.states.get("test.test") is None
    assert hass.states.get("test.test2").state == STATE_UNKNOWN
    # The old state is removed and the new state is written as a new state
    assert [
        (
            event.data["entity_id"],
            event.data["old_state"] is None,
            event.data["new_state"] is None,
        )
        for event in state_changes
    ] == [("test.test", False, True), ("test.test2", True, False)]
    assert removed_from_domain == ["test.test"]
    assert added_to_domain == ["test.test2"]
    _assert_entity_bookkeeping(hass, platform, ent, ["test.test2"])

    entity_registry.async_update_entity("test.test2", new_entity_id="test.test3")
    await hass.async_block_till_done()

    assert ent.entity_id == "test.test3"
    assert ent.entity_id_changed_calls == [
        ("test.test", "test.test2"),
        ("test.test2", "test.test3"),
    ]
    assert hass.states.get("test.test2") is None
    assert hass.states.get("test.test3").state == STATE_UNKNOWN
    assert removed_from_domain == ["test.test", "test.test2"]
    assert added_to_domain == ["test.test2", "test.test3"]
    _assert_entity_bookkeeping(hass, platform, ent, ["test.test3"])

    # The entity was never removed nor added again
    assert ent.added_calls == 1
    assert ent.remove_calls == 0
    assert ent.on_remove_calls == 0


@pytest.mark.parametrize(
    "update_registry",
    [
        pytest.param(
            lambda entity_registry: entity_registry.async_update_entity(
                "test.test2", disabled_by=er.RegistryEntryDisabler.USER
            ),
            id="disable",
        ),
        pytest.param(
            lambda entity_registry: entity_registry.async_remove("test.test2"),
            id="remove",
        ),
    ],
)
async def test_change_entity_id_then_remove(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    update_registry: Callable[[er.EntityRegistry], Any],
) -> None:
    """Test entity registry updates are still tracked after changing entity id."""
    entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    platform = MockEntityPlatform(hass, domain="test")
    ent = _RenameTrackingEntity()
    await platform.async_add_entities([ent])
    entity_registry.async_update_entity("test.test", new_entity_id="test.test2")
    await hass.async_block_till_done()
    assert ent.remove_calls == 0

    update_registry(entity_registry)
    await hass.async_block_till_done()

    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert ent.remove_calls == 1
    assert ent.on_remove_calls == 1
    assert hass.states.async_entity_ids() == []
    _assert_entity_bookkeeping(hass, platform, ent, [])


class _PhaseTrackingEntity(entity.Entity):
    """Entity recording the phases of an entity_id change."""

    _attr_unique_id = "5678"

    def __init__(self) -> None:
        """Initialize the entity."""
        self.phases: list[str] = []
        self.state_after_write: State | None = None
        self._key: str | None = None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return an attribute derived from the entity_id."""
        return {"key": self._key}

    async def async_added_to_hass(self) -> None:
        """Run when the entity has been added to hass."""
        self._key = self.entity_id

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Re-key what the attributes are derived from."""
        super().async_entity_id_changed(old_entity_id)
        self.phases.append("changed")
        self._key = self.entity_id

    @callback
    def _async_write_ha_state(self) -> None:
        """Record writing the state."""
        self.phases.append("write")
        super()._async_write_ha_state()


class _WritingEntity(_PhaseTrackingEntity):
    """Entity writing the state itself to work with it under the new entity_id."""

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Re-key, write the state, then read it."""
        super().async_entity_id_changed(old_entity_id)
        self.async_write_ha_state()
        self.phases.append("after write")
        self.state_after_write = self.hass.states.get(self.entity_id)


class _NoSuperEntity(_PhaseTrackingEntity):
    """Entity whose async_entity_id_changed does not call super()."""

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Re-key without calling super()."""
        self.phases.append("changed")
        self._key = self.entity_id


@pytest.mark.parametrize(
    ("entity_class", "phases", "key_after_write"),
    [
        pytest.param(
            _PhaseTrackingEntity, ["changed", "write"], None, id="core_writes"
        ),
        pytest.param(
            _WritingEntity,
            ["changed", "write", "after write"],
            "test.test2",
            id="hook_writes",
        ),
        pytest.param(_NoSuperEntity, ["changed", "write"], None, id="no_super"),
    ],
)
async def test_change_entity_id_phases(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_class: type[_PhaseTrackingEntity],
    phases: list[str],
    key_after_write: str | None,
) -> None:
    """Test the state is written once, by the hook or else by core after it."""
    entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    platform = MockEntityPlatform(hass, domain="test")
    ent = entity_class()
    await platform.async_add_entities([ent])
    ent.phases.clear()
    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    entity_registry.async_update_entity("test.test", new_entity_id="test.test2")

    # The change completes synchronously while the registry event is dispatched
    assert ent.phases == phases
    await hass.async_block_till_done()
    assert ent.phases == phases
    # Work after the hook's own write sees the state under the new entity_id
    assert (
        ent.state_after_write and ent.state_after_write.attributes["key"]
    ) == key_after_write
    # The added state already carries the re-keyed attribute, no extra event
    assert [
        (
            event.data["entity_id"],
            event.data["old_state"] is None,
            event.data["new_state"] and event.data["new_state"].attributes["key"],
        )
        for event in state_changes
    ] == [("test.test", False, None), ("test.test2", True, "test.test2")]


class _SuspendingEntity(entity.Entity):
    """Entity whose async_entity_id_changed starts a suspending task."""

    _attr_unique_id = "5678"

    def __init__(self) -> None:
        """Initialize the entity."""
        self.resume = asyncio.Event()
        self.calls: list[tuple[str, str]] = []
        self.entity_ids_after_resume: list[str] = []

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Record the change, then start a task which waits until resumed."""
        super().async_entity_id_changed(old_entity_id)
        self.calls.append((old_entity_id, self.entity_id))
        self.hass.async_create_task(self._async_wait_for_resume())

    async def _async_wait_for_resume(self) -> None:
        """Wait until resumed."""
        await self.resume.wait()
        self.entity_ids_after_resume.append(self.entity_id)


async def test_change_entity_id_again_while_task_awaits(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test an entity_id change while a task started by the hook awaits."""
    entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="a"
    )
    platform = MockEntityPlatform(hass, domain="test")
    ent = _SuspendingEntity()
    await platform.async_add_entities([ent])

    entity_registry.async_update_entity("test.a", new_entity_id="test.b")
    # Registry events are not serialized with the task started by the first
    # async_entity_id_changed, the second change runs while it awaits
    entity_registry.async_update_entity("test.b", new_entity_id="test.c")
    ent.resume.set()
    await hass.async_block_till_done()

    assert ent.calls == [("test.a", "test.b"), ("test.b", "test.c")]
    assert ent.entity_ids_after_resume == ["test.c", "test.c"]
    assert hass.states.async_entity_ids() == ["test.c"]
    _assert_entity_bookkeeping(hass, platform, ent, ["test.c"])

    # The registry update tracker follows the latest entity_id
    entity_registry.async_update_entity("test.c", new_entity_id="test.d")
    await hass.async_block_till_done()

    assert ent.calls[-1] == ("test.c", "test.d")
    assert hass.states.async_entity_ids() == ["test.d"]
    _assert_entity_bookkeeping(hass, platform, ent, ["test.d"])


async def test_remove_while_entity_id_change_task_awaits(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test removing the entity while a task started by the hook awaits."""
    entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="a"
    )
    platform = MockEntityPlatform(hass, domain="test")
    ent = _SuspendingEntity()
    await platform.async_add_entities([ent])

    entity_registry.async_update_entity("test.a", new_entity_id="test.b")
    entity_registry.async_remove("test.b")
    ent.resume.set()
    await hass.async_block_till_done()

    assert ent.calls == [("test.a", "test.b")]
    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert hass.states.async_entity_ids() == []
    _assert_entity_bookkeeping(hass, platform, ent, [])


class _RaisingBeforeWriteEntity(_PhaseTrackingEntity):
    """Entity whose async_entity_id_changed raises before the state is written."""

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Re-key, then raise."""
        super().async_entity_id_changed(old_entity_id)
        raise ValueError("Boom")


class _RaisingAfterWriteEntity(_WritingEntity):
    """Entity whose async_entity_id_changed raises after writing the state."""

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Write the state, then raise."""
        super().async_entity_id_changed(old_entity_id)
        raise ValueError("Boom")


@pytest.mark.parametrize(
    ("entity_class", "phases"),
    [
        pytest.param(
            _RaisingBeforeWriteEntity, ["changed", "write"], id="before_write"
        ),
        pytest.param(
            _RaisingAfterWriteEntity,
            ["changed", "write", "after write"],
            id="after_write",
        ),
    ],
)
async def test_change_entity_id_hook_raises(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    entity_class: type[_PhaseTrackingEntity],
    phases: list[str],
) -> None:
    """Test a raising hook is logged and still leaves the new state written once."""
    entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    platform = MockEntityPlatform(hass, domain="test")
    ent = entity_class()
    await platform.async_add_entities([ent])
    ent.phases.clear()

    entity_registry.async_update_entity("test.test", new_entity_id="test.test2")
    await hass.async_block_till_done()

    assert ent.phases == phases
    assert hass.states.get("test.test") is None
    assert hass.states.get("test.test2").attributes["key"] == "test.test2"
    assert "Error handling entity_id change of test.test2 from test.test" in caplog.text
    assert "ValueError: Boom" in caplog.text


async def test_change_entity_id_then_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test entity and device registry updates still apply after entity id change."""

    class DeviceEntity(entity.Entity):
        _attr_device_info = dr.DeviceInfo(identifiers={("test", "device")})
        _attr_has_entity_name = True
        _attr_name = "Sensor"
        _attr_unique_id = "5678"

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([ent])

    ent = DeviceEntity()
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "device")},
        name="Device",
    )
    platform = MockEntityPlatform(
        hass,
        platform_name=config_entry.domain,
        platform=MockPlatform(async_setup_entry=async_setup_entry),
    )
    assert await platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()
    old_entity_id = ent.entity_id
    assert hass.states.get(old_entity_id).name == "Device Sensor"

    entity_registry.async_update_entity(
        old_entity_id, new_entity_id="test_domain.renamed"
    )
    await hass.async_block_till_done()
    assert hass.states.get("test_domain.renamed").name == "Device Sensor"

    device_registry.async_update_device(
        ent.device_entry.id, name_by_user="Renamed device"
    )
    await hass.async_block_till_done()
    assert hass.states.get("test_domain.renamed").name == "Renamed device Sensor"

    entity_registry.async_update_entity("test_domain.renamed", name="New name")
    await hass.async_block_till_done()
    assert hass.states.get("test_domain.renamed").name == "Renamed device New name"
    assert hass.states.async_entity_ids() == ["test_domain.renamed"]


async def _async_added_to_hass(self: entity.Entity) -> None:
    """Run when the entity has been added to hass."""


def _async_entity_id_changed(self: entity.Entity, old_entity_id: str) -> None:
    """Run when the entity_id has been changed."""


def _entity_class(
    module: str,
    methods: dict[str, Any],
    base: type[entity.Entity] = entity.Entity,
) -> type[entity.Entity]:
    """Return an entity class defined in module with the given methods."""
    return type(
        "GeneratedEntity",
        (base,),
        {"__module__": module, "_attr_unique_id": "5678", **methods},
    )


_CORE_MODULE = "homeassistant.components.test.sensor"
_CUSTOM_MODULE = "custom_components.test.sensor"
_ADDED_METHODS = {"async_added_to_hass": _async_added_to_hass}
_ADDED_HOOK_METHODS = _ADDED_METHODS | {
    "async_entity_id_changed": _async_entity_id_changed
}
_CORE_ADDED = _entity_class(_CORE_MODULE, _ADDED_METHODS)
_CUSTOM_ADDED = _entity_class(_CUSTOM_MODULE, _ADDED_METHODS)
_CORE_ADDED_HOOK = _entity_class(_CORE_MODULE, _ADDED_HOOK_METHODS)
_CUSTOM_ADDED_HOOK = _entity_class(_CUSTOM_MODULE, _ADDED_HOOK_METHODS)
_CUSTOM_SUBCLASS_OF_CORE_ADDED = _entity_class(_CUSTOM_MODULE, {}, _CORE_ADDED)
_CUSTOM_ADDED_SUBCLASS_OF_CORE_ADDED = _entity_class(
    _CUSTOM_MODULE, _ADDED_METHODS, _CORE_ADDED
)


class _AddedEntity(entity.Entity):
    """Entity which implements async_added_to_hass."""

    _attr_unique_id = "5678"

    async def async_added_to_hass(self) -> None:
        """Run when the entity has been added to hass."""


class _RemovedEntity(entity.Entity):
    """Entity which implements async_will_remove_from_hass."""

    _attr_unique_id = "5678"

    async def async_will_remove_from_hass(self) -> None:
        """Run when the entity is about to be removed from hass."""


class _PreparedEntity(entity.Entity):
    """Entity which implements async_prepare_to_add_to_hass."""

    _attr_unique_id = "5678"

    async def async_prepare_to_add_to_hass(self) -> None:
        """Run before the entity is added to hass."""


class _PlainEntity(entity.Entity):
    """Entity which implements none of the add or remove methods."""

    _attr_unique_id = "5678"


class _HookOnly(entity.Entity):
    """Entity which only implements async_entity_id_changed."""

    _attr_unique_id = "5678"

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Run when the entity_id has been changed."""


class _HookAboveAdded(_AddedEntity):
    """Entity whose subclass hook covers the add code of its base."""

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Run when the entity_id has been changed."""


class _AddedBelowHook(_HookOnly):
    """Entity adding its own add code below the class with the hook."""

    async def async_added_to_hass(self) -> None:
        """Run when the entity has been added to hass."""


class _AddedMixin(entity.Entity):
    """Mixin which implements async_added_to_hass calling super()."""

    async def async_added_to_hass(self) -> None:
        """Run when the entity has been added to hass."""
        await super().async_added_to_hass()


class _HookMixin(entity.Entity):
    """Mixin which implements async_entity_id_changed calling super()."""

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Run when the entity_id has been changed."""
        super().async_entity_id_changed(old_entity_id)


class _AddedMixinBeforeHookMixin(_AddedMixin, _HookMixin):
    """Entity with a mixin running add code before the hook in the MRO."""

    _attr_unique_id = "5678"


class _HookMixinBeforeAddedMixin(_HookMixin, _AddedMixin):
    """Entity with a sibling hook before a mixin running add code in the MRO."""

    _attr_unique_id = "5678"


class _DeadMixin:
    """Mixin whose async_added_to_hass is shadowed by Entity's."""

    async def async_added_to_hass(self) -> None:
        """Never called, Entity comes first in the MRO."""


class _DeadMixinEntity(entity.Entity, _DeadMixin):
    """Entity with a mixin after Entity in the MRO."""

    _attr_unique_id = "5678"


class _RestoreSubclass(RestoreEntity):
    """Entity inheriting the add and remove methods of a safe core base."""

    _attr_unique_id = "5678"


class _RestoreSubclassAdded(RestoreEntity):
    """Entity adding its own add code below a safe core base."""

    _attr_unique_id = "5678"

    async def async_added_to_hass(self) -> None:
        """Run when the entity has been added to hass."""


class _CoordinatorSubclass(CoordinatorEntity):
    """Entity inheriting the add method of a safe core base."""


class _CoordinatorSubclassRemoved(CoordinatorEntity):
    """Entity adding its own remove code below a safe core base."""

    async def async_will_remove_from_hass(self) -> None:
        """Run when the entity is about to be removed from hass."""


class _HookCoveringMixins(_AddedMixin, _HookMixin):
    """Entity whose own hook covers the add code of its mixins."""

    _attr_unique_id = "5678"

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Run when the entity_id has been changed."""
        super().async_entity_id_changed(old_entity_id)


class _CoordinatorCamera(CoordinatorEntity, Camera):
    """Camera with a coordinator mixin before it in the MRO."""


class _CameraCoordinator(Camera, CoordinatorEntity):
    """Camera with a coordinator mixin after it in the MRO."""


class _PlainCamera(Camera):
    """Camera which runs no add or remove code of its own."""


class _HookCamera(Camera):
    """Camera which opts in to in-place entity_id changes."""

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Run when the entity_id has been changed."""
        super().async_entity_id_changed(old_entity_id)


class _RestoreSensor(RestoreEntity, SensorEntity):
    """Sensor with a restore mixin, both opted in."""


class _CoordinatorSensor(CoordinatorEntity, SensorEntity):
    """Sensor with a coordinator mixin, both opted in."""


class _CoordinatorScanner(CoordinatorEntity, ScannerEntity):
    """Scanner with a coordinator mixin before it in the MRO."""


class _PlainScanner(ScannerEntity):
    """Scanner which runs no add or remove code of its own."""


class _AddedCamera(Camera):
    """Camera extending async_added_to_hass without opting in."""

    async def async_added_to_hass(self) -> None:
        """Run when the entity has been added to hass."""


class _InternalAddedEntity(entity.Entity):
    """Entity which only extends the internal add and remove methods."""

    _attr_unique_id = "5678"

    async def async_internal_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        await super().async_internal_added_to_hass()

    async def async_internal_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        await super().async_internal_will_remove_from_hass()


class _AddToPlatformEntity(entity.Entity):
    """Entity which only extends add_to_platform_* methods."""

    _attr_unique_id = "5678"

    async def add_to_platform_finish(self) -> None:
        """Finish adding an entity to a platform."""
        await super().add_to_platform_finish()


class _InternalAndAddedEntity(_InternalAddedEntity):
    """Entity which extends both internal and public add methods."""

    async def async_added_to_hass(self) -> None:
        """Run when the entity has been added to hass."""


@pytest.mark.parametrize(
    ("entity_class", "requires_readd"),
    [
        pytest.param(entity.Entity, False, id="entity"),
        pytest.param(_PlainEntity, False, id="plain"),
        pytest.param(_AddedEntity, True, id="added"),
        pytest.param(_RemovedEntity, True, id="removed"),
        pytest.param(_PreparedEntity, True, id="prepared"),
        pytest.param(_CORE_ADDED, False, id="core_module_added"),
        pytest.param(_CUSTOM_ADDED, True, id="custom_module_added"),
        pytest.param(_CORE_ADDED_HOOK, False, id="core_module_added_hook"),
        pytest.param(_CUSTOM_ADDED_HOOK, False, id="custom_module_added_hook"),
        pytest.param(
            _CUSTOM_SUBCLASS_OF_CORE_ADDED, False, id="custom_subclass_of_core_added"
        ),
        pytest.param(
            _CUSTOM_ADDED_SUBCLASS_OF_CORE_ADDED,
            True,
            id="custom_added_subclass_of_core_added",
        ),
        pytest.param(_HookOnly, False, id="hook_only"),
        pytest.param(_HookAboveAdded, False, id="hook_above_added"),
        pytest.param(_AddedBelowHook, True, id="added_below_hook"),
        pytest.param(
            _AddedMixinBeforeHookMixin, True, id="added_mixin_before_hook_mixin"
        ),
        pytest.param(
            _HookMixinBeforeAddedMixin, True, id="hook_mixin_before_added_mixin"
        ),
        pytest.param(_HookCoveringMixins, False, id="hook_covering_mixins"),
        pytest.param(_DeadMixinEntity, True, id="dead_mixin_after_entity"),
        pytest.param(_InternalAddedEntity, False, id="internal_only"),
        pytest.param(_AddToPlatformEntity, False, id="add_to_platform_only"),
        pytest.param(_InternalAndAddedEntity, True, id="internal_and_added"),
        pytest.param(_CoordinatorCamera, False, id="coordinator_camera"),
        pytest.param(_CameraCoordinator, False, id="camera_coordinator"),
        pytest.param(_PlainCamera, False, id="plain_camera"),
        pytest.param(_HookCamera, False, id="hook_camera"),
        pytest.param(_AddedCamera, True, id="added_camera"),
        pytest.param(_RestoreSensor, False, id="restore_sensor"),
        pytest.param(_CoordinatorSensor, False, id="coordinator_sensor"),
        pytest.param(_PlainScanner, False, id="plain_scanner"),
        pytest.param(_CoordinatorScanner, False, id="coordinator_scanner"),
        pytest.param(RestoreEntity, False, id="restore_entity"),
        pytest.param(_RestoreSubclass, False, id="restore_subclass"),
        pytest.param(_RestoreSubclassAdded, True, id="restore_subclass_added"),
        pytest.param(CoordinatorEntity, False, id="coordinator_entity"),
        pytest.param(_CoordinatorSubclass, False, id="coordinator_subclass"),
        pytest.param(
            _CoordinatorSubclassRemoved, True, id="coordinator_subclass_removed"
        ),
    ],
)
def test_entity_class_requires_readd(
    entity_class: type[entity.Entity], requires_readd: bool
) -> None:
    """Test which entity classes are removed and re-added on entity_id change."""
    assert entity._entity_class_requires_readd(entity_class) is requires_readd


def _custom_on_remove() -> None:
    """Remove callback which is not registered by the entity class."""


@pytest.mark.parametrize(
    ("entity_class", "re_added"),
    [
        pytest.param(_PlainEntity, False, id="plain"),
        pytest.param(_AddedEntity, True, id="added"),
        pytest.param(_RemovedEntity, True, id="removed"),
        pytest.param(_CORE_ADDED, False, id="core_module_added"),
        pytest.param(_CUSTOM_ADDED, True, id="custom_module_added"),
        pytest.param(_CORE_ADDED_HOOK, False, id="core_module_added_hook"),
        pytest.param(_CUSTOM_ADDED_HOOK, False, id="custom_module_added_hook"),
        pytest.param(
            _CUSTOM_SUBCLASS_OF_CORE_ADDED, False, id="custom_subclass_of_core_added"
        ),
        pytest.param(
            _CUSTOM_ADDED_SUBCLASS_OF_CORE_ADDED,
            True,
            id="custom_added_subclass_of_core_added",
        ),
        pytest.param(_HookAboveAdded, False, id="hook_above_added"),
        pytest.param(_AddedBelowHook, True, id="added_below_hook"),
        pytest.param(
            _AddedMixinBeforeHookMixin, True, id="added_mixin_before_hook_mixin"
        ),
        pytest.param(
            _HookMixinBeforeAddedMixin, True, id="hook_mixin_before_added_mixin"
        ),
        pytest.param(_HookCoveringMixins, False, id="hook_covering_mixins"),
        pytest.param(_RestoreSubclass, False, id="restore_subclass"),
        pytest.param(_RestoreSubclassAdded, True, id="restore_subclass_added"),
        pytest.param(_InternalAddedEntity, False, id="internal_only"),
        pytest.param(_AddToPlatformEntity, False, id="add_to_platform_only"),
        pytest.param(_InternalAndAddedEntity, True, id="internal_and_added"),
    ],
)
async def test_change_entity_id_opt_in(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_class: type[entity.Entity],
    re_added: bool,
) -> None:
    """Test only entities which have not opted in are removed and re-added."""
    entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    platform = MockEntityPlatform(hass, domain="test")
    ent = entity_class()
    await platform.async_add_entities([ent])

    with patch.object(
        entity.Entity,
        "_async_readd_on_entity_id_change",
        autospec=True,
        side_effect=entity.Entity._async_readd_on_entity_id_change,
    ) as mock_readd:
        entity_registry.async_update_entity("test.test", new_entity_id="test.test2")
        await hass.async_block_till_done()

    assert mock_readd.called is re_added
    assert ent.entity_id == "test.test2"
    assert ent._platform_state is entity.EntityPlatformState.ADDED
    assert hass.states.get("test.test") is None
    assert hass.states.get("test.test2").state == STATE_UNKNOWN
    _assert_entity_bookkeeping(hass, platform, ent, ["test.test2"])

    # Registry updates are still tracked after the entity_id change
    entity_registry.async_remove("test.test2")
    await hass.async_block_till_done()
    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert hass.states.async_entity_ids() == []
    _assert_entity_bookkeeping(hass, platform, ent, [])


async def test_change_entity_id_remove_and_add(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test entities which have not opted in are removed and re-added."""
    entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    platform = MockEntityPlatform(hass, domain="test")
    ent = _LifecycleTrackingEntity()
    await platform.async_add_entities([ent])

    entity_registry.async_update_entity("test.test", new_entity_id="test.test2")
    await hass.async_block_till_done()

    assert ent.added_calls == 2
    assert ent.remove_calls == 1
    assert ent.on_remove_calls == 1
    assert ent._platform_state is entity.EntityPlatformState.ADDED
    assert hass.states.get("test.test") is None
    assert hass.states.get("test.test2").state == STATE_UNKNOWN
    _assert_entity_bookkeeping(hass, platform, ent, ["test.test2"])

    entity_registry.async_update_entity("test.test2", new_entity_id="test.test3")
    await hass.async_block_till_done()

    assert ent.added_calls == 3
    assert ent.remove_calls == 2
    assert ent.on_remove_calls == 2
    assert hass.states.get("test.test3").state == STATE_UNKNOWN
    _assert_entity_bookkeeping(hass, platform, ent, ["test.test3"])


async def test_change_entity_id_on_remove_from_setup(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a remove callback registered by platform code does not cause a re-add."""
    on_remove = MagicMock()
    ent = _PlainEntity()

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        ent.async_on_remove(on_remove)
        async_add_entities([ent])

    config_entry = MockConfigEntry(domain="test_platform")
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(
        hass,
        domain="test",
        platform_name="test_platform",
        platform=MockPlatform(async_setup_entry=async_setup_entry),
    )
    assert await platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()
    old_entity_id = ent.entity_id

    entity_registry.async_update_entity(old_entity_id, new_entity_id="test.new")
    await hass.async_block_till_done()

    # The callback is kept, a re-add would run it and never register it again
    on_remove.assert_not_called()
    assert hass.states.get(old_entity_id) is None
    assert hass.states.get("test.new").state == STATE_UNKNOWN

    entity_registry.async_remove("test.new")
    await hass.async_block_till_done()
    on_remove.assert_called_once_with()


@pytest.mark.parametrize("config_subentry_id", [None, "mock-subentry-id-1"])
async def test_change_entity_id_config_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_subentry_id: str | None,
) -> None:
    """Test changing entity id does not effect the config entry."""

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([MockEntity()], config_subentry_id=config_subentry_id)

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(
        entry_id="super-mock-id",
        subentries_data=[
            ConfigSubentryData(
                data={},
                subentry_id="mock-subentry-id-1",
                subentry_type="test",
                title="Mock title",
                unique_id="test",
            ),
        ],
    )
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    ent = entity_registry.async_get(next(iter(hass.states.async_entity_ids())))
    assert ent == snapshot
    # The snapshot check asserts on any (sub)entry ID
    assert ent.config_entry_id == config_entry.entry_id
    assert ent.config_subentry_id == config_subentry_id

    state = hass.states.async_all()[0]
    assert state == snapshot

    entity_registry.async_update_entity(
        ent.entity_id, new_entity_id="test_domain.test2"
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    new_ent = entity_registry.async_get("test_domain.test2")
    assert new_ent == snapshot
    # The snapshot check asserts on any (sub)entry ID
    assert new_ent.config_entry_id == config_entry.entry_id
    assert new_ent.config_subentry_id == config_subentry_id

    new_state = hass.states.get("test_domain.test2")
    assert new_state == snapshot


def test_entity_description_as_dataclass(snapshot: SnapshotAssertion) -> None:
    """Test EntityDescription behaves like a dataclass."""

    obj = entity.EntityDescription("blah", device_class="test")
    with pytest.raises(dataclasses.FrozenInstanceError):
        obj.name = "mutate"
    with pytest.raises(dataclasses.FrozenInstanceError):
        delattr(obj, "name")

    assert dataclasses.is_dataclass(obj)
    assert obj == snapshot
    assert obj == entity.EntityDescription("blah", device_class="test")
    assert repr(obj) == snapshot


def test_extending_entity_description(snapshot: SnapshotAssertion) -> None:
    """Test extending entity descriptions."""

    @dataclasses.dataclass(frozen=True)
    class FrozenEntityDescription(entity.EntityDescription):
        extra: str = None

    obj = FrozenEntityDescription("blah", extra="foo", name="name")
    assert obj == snapshot
    assert obj == FrozenEntityDescription("blah", extra="foo", name="name")
    assert repr(obj) == snapshot

    # Try mutating
    with pytest.raises(dataclasses.FrozenInstanceError):
        obj.name = "mutate"
    with pytest.raises(dataclasses.FrozenInstanceError):
        delattr(obj, "name")

    @dataclasses.dataclass
    class ThawedEntityDescription(entity.EntityDescription):
        extra: str = None

    obj = ThawedEntityDescription("blah", extra="foo", name="name")
    assert obj == snapshot
    assert obj == ThawedEntityDescription("blah", extra="foo", name="name")
    assert repr(obj) == snapshot

    # Try mutating
    obj.name = "mutate"
    assert obj.name == "mutate"
    delattr(obj, "key")
    assert not hasattr(obj, "key")

    # Try multiple levels of FrozenOrThawed
    class ExtendedEntityDescription(entity.EntityDescription, frozen_or_thawed=True):
        extension: str = None

    @dataclasses.dataclass(frozen=True)
    class MyExtendedEntityDescription(ExtendedEntityDescription):
        extra: str = None

    obj = MyExtendedEntityDescription("blah", extension="ext", extra="foo", name="name")
    assert obj == snapshot
    assert obj == MyExtendedEntityDescription(
        "blah", extension="ext", extra="foo", name="name"
    )
    assert repr(obj) == snapshot

    # Try multiple direct parents
    @dataclasses.dataclass(frozen=True)
    class MyMixin1:
        mixin: str

    @dataclasses.dataclass
    class MyMixin2:
        mixin: str

    @dataclasses.dataclass(frozen=True)
    class MyMixin3:
        mixin: str = None

    @dataclasses.dataclass
    class MyMixin4:
        mixin: str = None

    @dataclasses.dataclass(frozen=True, kw_only=True)
    class ComplexEntityDescription1A(MyMixin1, entity.EntityDescription):
        extra: str = None

    obj = ComplexEntityDescription1A(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription1A(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass(frozen=True, kw_only=True)
    class ComplexEntityDescription1B(entity.EntityDescription, MyMixin1):
        extra: str = None

    obj = ComplexEntityDescription1B(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription1B(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass(frozen=True)
    class ComplexEntityDescription1C(MyMixin1, entity.EntityDescription):
        extra: str = None

    obj = ComplexEntityDescription1C(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription1C(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass(frozen=True)
    class ComplexEntityDescription1D(entity.EntityDescription, MyMixin1):
        extra: str = None

    obj = ComplexEntityDescription1D(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription1D(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass(kw_only=True)
    class ComplexEntityDescription2A(MyMixin2, entity.EntityDescription):
        extra: str = None

    obj = ComplexEntityDescription2A(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription2A(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass(kw_only=True)
    class ComplexEntityDescription2B(entity.EntityDescription, MyMixin2):
        extra: str = None

    obj = ComplexEntityDescription2B(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription2B(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass
    class ComplexEntityDescription2C(MyMixin2, entity.EntityDescription):
        extra: str = None

    obj = ComplexEntityDescription2C(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription2C(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass
    class ComplexEntityDescription2D(entity.EntityDescription, MyMixin2):
        extra: str = None

    obj = ComplexEntityDescription2D(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription2D(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass(frozen=True, kw_only=True)
    class ComplexEntityDescription3A(MyMixin3, entity.EntityDescription):
        extra: str = None

    obj = ComplexEntityDescription3A(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription3A(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass(frozen=True, kw_only=True)
    class ComplexEntityDescription3B(entity.EntityDescription, MyMixin3):
        extra: str = None

    obj = ComplexEntityDescription3B(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription3B(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    with pytest.raises(TypeError):

        @dataclasses.dataclass(frozen=True)
        class ComplexEntityDescription3C(MyMixin3, entity.EntityDescription):
            extra: str = None

    with pytest.raises(TypeError):

        @dataclasses.dataclass(frozen=True)
        class ComplexEntityDescription3D(entity.EntityDescription, MyMixin3):
            extra: str = None

    @dataclasses.dataclass(kw_only=True)
    class ComplexEntityDescription4A(MyMixin4, entity.EntityDescription):
        extra: str = None

    obj = ComplexEntityDescription4A(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription4A(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    @dataclasses.dataclass(kw_only=True)
    class ComplexEntityDescription4B(entity.EntityDescription, MyMixin4):
        extra: str = None

    obj = ComplexEntityDescription4B(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert obj == snapshot
    assert obj == ComplexEntityDescription4B(
        key="blah", extra="foo", mixin="mixin", name="name"
    )
    assert repr(obj) == snapshot

    with pytest.raises(TypeError):

        @dataclasses.dataclass
        class ComplexEntityDescription4C(MyMixin4, entity.EntityDescription):
            extra: str = None

    with pytest.raises(TypeError):

        @dataclasses.dataclass
        class ComplexEntityDescription4D(entity.EntityDescription, MyMixin4):
            extra: str = None

    # Try inheriting with custom init
    @dataclasses.dataclass
    class CustomInitEntityDescription(entity.EntityDescription):
        def __init__(self, extra, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.extra: str = extra

    obj = CustomInitEntityDescription(key="blah", extra="foo", name="name")
    assert obj == snapshot
    assert obj == CustomInitEntityDescription(key="blah", extra="foo", name="name")
    assert repr(obj) == snapshot


async def test_update_capabilities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity capabilities are updated automatically."""
    platform = MockEntityPlatform(hass)

    ent = MockEntity(unique_id="qwer")
    await platform.async_add_entities([ent])

    entry = entity_registry.async_get(ent.entity_id)
    assert entry.capabilities is None
    assert entry.device_class is None
    assert entry.original_unit_of_measurement is None
    assert entry.supported_features == 0

    ent._values["capability_attributes"] = {"bla": "blu"}
    ent._values["device_class"] = "some_class"
    ent._values["supported_features"] = 127
    ent._values["unit_of_measurement"] = "some_unit"
    ent.async_write_ha_state()
    entry = entity_registry.async_get(ent.entity_id)
    assert entry.capabilities == {"bla": "blu"}
    assert entry.original_device_class == "some_class"
    assert entry.original_unit_of_measurement == "some_unit"
    assert entry.supported_features == 127

    ent._values["capability_attributes"] = None
    ent._values["device_class"] = None
    ent._values["supported_features"] = None
    ent._values["unit_of_measurement"] = None
    ent.async_write_ha_state()
    entry = entity_registry.async_get(ent.entity_id)
    assert entry.capabilities is None
    assert entry.original_device_class is None
    assert entry.original_unit_of_measurement is None
    assert entry.supported_features == 0

    # Device class can be overridden by user, make sure that does not break the
    # automatic updating.
    entity_registry.async_update_entity(ent.entity_id, device_class="set_by_user")
    await hass.async_block_till_done()
    entry = entity_registry.async_get(ent.entity_id)
    assert entry.capabilities is None
    assert entry.original_device_class is None
    assert entry.supported_features == 0

    # This will not trigger a state change because the device class is shadowed
    # by the entity registry
    ent._values["device_class"] = "some_class"
    ent.async_write_ha_state()
    entry = entity_registry.async_get(ent.entity_id)
    assert entry.capabilities is None
    assert entry.original_device_class == "some_class"
    assert entry.supported_features == 0


async def test_update_capabilities_no_unique_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity capabilities are updated automatically."""
    platform = MockEntityPlatform(hass)

    ent = MockEntity()
    await platform.async_add_entities([ent])

    assert entity_registry.async_get(ent.entity_id) is None

    ent._values["capability_attributes"] = {"bla": "blu"}
    ent._values["supported_features"] = 127
    ent.async_write_ha_state()
    assert entity_registry.async_get(ent.entity_id) is None


async def test_update_capabilities_too_often(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity capabilities are updated automatically."""
    capabilities_too_often_warning = "is updating its capabilities too often"
    platform = MockEntityPlatform(hass)

    ent = MockEntity(unique_id="qwer")
    await platform.async_add_entities([ent])

    entry = entity_registry.async_get(ent.entity_id)
    assert entry.capabilities is None
    assert entry.device_class is None
    assert entry.supported_features == 0

    for supported_features in range(1, entity.CAPABILITIES_UPDATE_LIMIT + 1):
        ent._values["capability_attributes"] = {"bla": "blu"}
        ent._values["device_class"] = "some_class"
        ent._values["supported_features"] = supported_features
        ent.async_write_ha_state()
        entry = entity_registry.async_get(ent.entity_id)
        assert entry.capabilities == {"bla": "blu"}
        assert entry.original_device_class == "some_class"
        assert entry.supported_features == supported_features

    assert capabilities_too_often_warning not in caplog.text

    ent._values["capability_attributes"] = {"bla": "blu"}
    ent._values["device_class"] = "some_class"
    ent._values["supported_features"] = supported_features + 1
    ent.async_write_ha_state()
    entry = entity_registry.async_get(ent.entity_id)
    assert entry.capabilities == {"bla": "blu"}
    assert entry.original_device_class == "some_class"
    assert entry.supported_features == supported_features + 1

    assert capabilities_too_often_warning in caplog.text


async def test_update_capabilities_too_often_cooldown(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test entity capabilities are updated automatically."""
    capabilities_too_often_warning = "is updating its capabilities too often"
    platform = MockEntityPlatform(hass)

    ent = MockEntity(unique_id="qwer")
    await platform.async_add_entities([ent])

    entry = entity_registry.async_get(ent.entity_id)
    assert entry.capabilities is None
    assert entry.device_class is None
    assert entry.supported_features == 0

    for supported_features in range(1, entity.CAPABILITIES_UPDATE_LIMIT + 1):
        ent._values["capability_attributes"] = {"bla": "blu"}
        ent._values["device_class"] = "some_class"
        ent._values["supported_features"] = supported_features
        ent.async_write_ha_state()
        entry = entity_registry.async_get(ent.entity_id)
        assert entry.capabilities == {"bla": "blu"}
        assert entry.original_device_class == "some_class"
        assert entry.supported_features == supported_features

    assert capabilities_too_often_warning not in caplog.text

    freezer.tick(timedelta(minutes=60) + timedelta(seconds=1))

    ent._values["capability_attributes"] = {"bla": "blu"}
    ent._values["device_class"] = "some_class"
    ent._values["supported_features"] = supported_features + 1
    ent.async_write_ha_state()
    entry = entity_registry.async_get(ent.entity_id)
    assert entry.capabilities == {"bla": "blu"}
    assert entry.original_device_class == "some_class"
    assert entry.supported_features == supported_features + 1

    assert capabilities_too_often_warning not in caplog.text


@pytest.mark.parametrize(
    ("property", "default_value", "values"),
    [
        ("attribution", None, ["abcd", "efgh"]),
        ("attribution", None, [True, 1]),
        ("attribution", None, [1.0, 1]),
    ],
)
async def test_cached_entity_properties(
    hass: HomeAssistant, property: str, default_value: Any, values: Any
) -> None:
    """Test entity properties are cached."""
    ent1 = entity.Entity()
    ent2 = entity.Entity()
    assert getattr(ent1, property) == default_value
    assert type(getattr(ent1, property)) is type(default_value)
    assert getattr(ent2, property) == default_value
    assert type(getattr(ent2, property)) is type(default_value)

    # Test set
    setattr(ent1, f"_attr_{property}", values[0])
    assert getattr(ent1, property) == values[0]
    assert type(getattr(ent1, property)) is type(values[0])
    assert getattr(ent2, property) == default_value
    assert type(getattr(ent2, property)) is type(default_value)

    # Test update
    setattr(ent1, f"_attr_{property}", values[1])
    assert getattr(ent1, property) == values[1]
    assert type(getattr(ent1, property)) is type(values[1])
    assert getattr(ent2, property) == default_value
    assert type(getattr(ent2, property)) is type(default_value)

    # Test delete
    delattr(ent1, f"_attr_{property}")
    assert getattr(ent1, property) == default_value
    assert type(getattr(ent1, property)) is type(default_value)
    assert getattr(ent2, property) == default_value
    assert type(getattr(ent2, property)) is type(default_value)


async def test_cached_entity_property_delete_attr(hass: HomeAssistant) -> None:
    """Test deleting an _attr corresponding to a cached property."""
    property_name = "has_entity_name"

    ent = entity.Entity()
    assert not hasattr(ent, f"_attr_{property_name}")
    with pytest.raises(AttributeError):
        delattr(ent, f"_attr_{property_name}")
    assert getattr(ent, property_name) is False

    with pytest.raises(AttributeError):
        delattr(ent, f"_attr_{property_name}")
    assert not hasattr(ent, f"_attr_{property_name}")
    assert getattr(ent, property_name) is False

    setattr(ent, f"_attr_{property_name}", True)
    assert getattr(ent, property_name) is True

    delattr(ent, f"_attr_{property_name}")
    assert not hasattr(ent, f"_attr_{property_name}")
    assert getattr(ent, property_name) is False


async def test_cached_entity_property_class_attribute(hass: HomeAssistant) -> None:
    """Test entity properties on class level work in derived classes."""
    property_name = "attribution"
    values = ["abcd", "efgh"]

    class EntityWithClassAttribute1(entity.Entity):
        """A derived class which overrides an _attr_ from a parent."""

        _attr_attribution = values[0]

    class EntityWithClassAttribute2(entity.Entity, cached_properties={property}):
        """A derived class which overrides an _attr_ from a parent.

        This class also redundantly marks the overridden _attr_ as cached.
        """

        _attr_attribution = values[0]

    class EntityWithClassAttribute3(entity.Entity, cached_properties={property}):
        """A derived class which overrides an _attr_ from a parent.

        This class overrides the attribute property.
        """

        def __init__(self) -> None:
            self._attr_attribution = values[0]

        @cached_property
        def attribution(self) -> str | None:
            """Return the attribution."""
            return self._attr_attribution

    class EntityWithClassAttribute4(entity.Entity, cached_properties={property}):
        """A derived class which overrides an _attr_ from a parent.

        This class overrides the attribute property and the _attr_.
        """

        _attr_attribution = values[0]

        @cached_property
        def attribution(self) -> str | None:
            """Return the attribution."""
            return self._attr_attribution

    classes = (
        EntityWithClassAttribute1,
        EntityWithClassAttribute2,
        EntityWithClassAttribute3,
        EntityWithClassAttribute4,
    )

    entities: list[tuple[entity.Entity, entity.Entity]] = [
        (cls(), cls()) for cls in classes
    ]

    for ent in entities:
        assert getattr(ent[0], property_name) == values[0]
        assert getattr(ent[1], property_name) == values[0]

    # Test update
    for ent in entities:
        setattr(ent[0], f"_attr_{property_name}", values[1])
    for ent in entities:
        assert getattr(ent[0], property_name) == values[1]
        assert getattr(ent[1], property_name) == values[0]


async def test_cached_entity_property_override(hass: HomeAssistant) -> None:
    """Test overriding cached _attr_ raises."""

    class EntityWithClassAttribute1(entity.Entity):
        """A derived class which overrides an _attr_ from a parent."""

        _attr_attribution: str

    class EntityWithClassAttribute2(entity.Entity):
        """A derived class which overrides an _attr_ from a parent."""

        _attr_attribution = "blabla"

    class EntityWithClassAttribute3(entity.Entity):
        """A derived class which overrides an _attr_ from a parent."""

        _attr_attribution: str = "blabla"

    class EntityWithClassAttribute4(entity.Entity):
        @property
        def _attr_not_cached(self):
            return "blabla"

    class EntityWithClassAttribute5(entity.Entity):
        def _attr_not_cached(self):
            return "blabla"

    with pytest.raises(TypeError):

        class EntityWithClassAttribute6(entity.Entity):
            @property
            def _attr_attribution(self):
                return "🤡"

    with pytest.raises(TypeError):

        class EntityWithClassAttribute7(entity.Entity):
            def _attr_attribution(self):
                return "🤡"


async def test_remove_entity_registry(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test removing an entity from the registry."""
    result = []

    entry = entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    assert entry.entity_id == "test.test"

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

        def __init__(self) -> None:
            self.added_calls = []
            self.remove_calls = []

        async def async_added_to_hass(self):
            self.added_calls.append(None)
            self.async_on_remove(lambda: result.append(1))

        async def async_will_remove_from_hass(self):
            self.remove_calls.append(None)

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test").state == STATE_UNKNOWN
    assert len(ent.added_calls) == 1

    entry = entity_registry.async_remove(entry.entity_id)
    await hass.async_block_till_done()

    assert len(result) == 1
    assert len(ent.added_calls) == 1
    assert len(ent.remove_calls) == 1
    assert ent._platform_state is entity.EntityPlatformState.REMOVED

    assert hass.states.get("test.test") is None


async def test_reset_right_after_remove_entity_registry(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test resetting the platform right after removing an entity from the registry.

    A reset commonly happens during a reload.
    """
    result = []

    entry = entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    assert entry.entity_id == "test.test"

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

        def __init__(self) -> None:
            self.added_calls = []
            self.remove_calls = []

        async def async_added_to_hass(self):
            self.added_calls.append(None)
            self.async_on_remove(lambda: result.append(1))

        async def async_will_remove_from_hass(self):
            self.remove_calls.append(None)

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test").state == STATE_UNKNOWN
    assert len(ent.added_calls) == 1

    entry = entity_registry.async_remove(entry.entity_id)

    # Reset the platform immediately after removing the entity from the registry
    await platform.async_reset()
    await hass.async_block_till_done()

    assert len(result) == 1
    assert len(ent.added_calls) == 1
    assert len(ent.remove_calls) == 1

    assert hass.states.get("test.test") is None


async def test_get_hassjob_type(hass: HomeAssistant) -> None:
    """Test get_hassjob_type."""

    class AsyncEntity(entity.Entity):
        """Test entity."""

        def update(self):
            """Test update Executor."""

        async def async_update(self):
            """Test update Coroutinefunction."""

        @callback
        def update_callback(self):
            """Test update Callback."""

    ent_1 = AsyncEntity()

    assert ent_1.get_hassjob_type("update") is HassJobType.Executor
    assert ent_1.get_hassjob_type("async_update") is HassJobType.Coroutinefunction
    assert ent_1.get_hassjob_type("update_callback") is HassJobType.Callback


async def test_async_write_ha_state_thread_safety(hass: HomeAssistant) -> None:
    """Test async_write_ha_state thread safety."""
    hass.config.debug = True

    ent = entity.Entity()
    ent.entity_id = "test.any"
    ent.hass = hass
    ent.async_write_ha_state()
    assert hass.states.get(ent.entity_id)

    ent2 = entity.Entity()
    ent2.entity_id = "test.any2"
    ent2.hass = hass
    with pytest.raises(
        RuntimeError,
        match="Detected code that calls async_write_ha_state from a thread.",
    ):
        await hass.async_add_executor_job(ent2.async_write_ha_state)
    assert not hass.states.get(ent2.entity_id)


async def test_async_write_ha_state_thread_safety_always(
    hass: HomeAssistant,
) -> None:
    """Test async_write_ha_state thread safe check."""

    ent = entity.Entity()
    ent.entity_id = "test.any"
    ent.hass = hass
    ent.platform = MockEntityPlatform(hass, domain="test")
    ent._platform_state = entity.EntityPlatformState.ADDED
    ent.async_write_ha_state()
    assert hass.states.get(ent.entity_id)

    ent2 = entity.Entity()
    ent2.entity_id = "test.any2"
    ent2.hass = hass
    ent2.platform = MockEntityPlatform(hass, domain="test")
    with pytest.raises(
        RuntimeError,
        match="Detected code that calls async_write_ha_state from a thread.",
    ):
        await hass.async_add_executor_job(ent2.async_write_ha_state)
    assert not hass.states.get(ent2.entity_id)


async def test_platform_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test platform state."""

    entry = entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    assert entry.entity_id == "test.test"

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

        async def async_added_to_hass(self):
            # The attempt to write when in state ADDING should be ignored
            assert self._platform_state == entity.EntityPlatformState.ADDING
            self._attr_state = "added_to_hass"
            self.async_write_ha_state()
            assert hass.states.get("test.test") is None

        async def async_will_remove_from_hass(self):
            # The attempt to write when in state REMOVED should be ignored
            assert self._platform_state == entity.EntityPlatformState.REMOVED
            assert hass.states.get("test.test").state == "added_to_hass"
            self._attr_state = "will_remove_from_hass"
            self.async_write_ha_state()
            assert hass.states.get("test.test").state == "added_to_hass"

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test").state == "added_to_hass"
    assert ent._platform_state is entity.EntityPlatformState.ADDED

    entry = entity_registry.async_remove(entry.entity_id)
    await hass.async_block_till_done()

    assert ent._platform_state == entity.EntityPlatformState.REMOVED

    assert hass.states.get("test.test") is None


async def test_platform_state_no_platform(hass: HomeAssistant) -> None:
    """Test platform state for entities which are not added by an entity platform."""

    class MockEntity(entity.Entity):
        entity_id = "test.test"

        def async_set_state(self, state: str) -> None:
            self._attr_state = state
            self.async_write_ha_state()

    ent = MockEntity()
    ent.hass = hass
    assert hass.states.get("test.test") is None

    # The attempt to write when in state NOT_ADDED should be allowed
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    ent.async_set_state("not_added")
    assert hass.states.get("test.test").state == "not_added"

    # The attempt to write when in state ADDING should be allowed
    ent._platform_state = entity.EntityPlatformState.ADDING
    ent.async_set_state("adding")
    assert hass.states.get("test.test").state == "adding"

    # The attempt to write when in state ADDED should be allowed
    ent._platform_state = entity.EntityPlatformState.ADDED
    ent.async_set_state("added")
    assert hass.states.get("test.test").state == "added"

    # The attempt to write when in state REMOVED should be ignored
    ent._platform_state = entity.EntityPlatformState.REMOVED
    ent.async_set_state("removed")
    assert hass.states.get("test.test").state == "added"


async def test_platform_state_fail_to_add(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test platform state when raising from async_added_to_hass.

    The entity must be aborted instead of being left stuck in the ADDING state.
    """

    entry = entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    assert entry.entity_id == "test.test"

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

        async def async_added_to_hass(self):
            raise ValueError("Failed to add entity")

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test") is None
    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert ent.hass is None
    assert ent.platform is None
    # The partial registration is rolled back: the reserved state id is released
    # and no internal source data leaks.
    assert hass.states.async_available("test.test")
    assert "test.test" not in entity.entity_sources(hass)

    # Removing the registry entry of the aborted entity is a clean no-op
    entity_registry.async_remove(entry.entity_id)
    await hass.async_block_till_done()

    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert hass.states.get("test.test") is None


async def test_platform_state_cancelled_during_add(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the entity is cleaned up if adding it is cancelled.

    Cancellation, e.g. by the surrounding add timeout, raises CancelledError
    which derives from BaseException; the entity must still be aborted and its
    partial registration rolled back.
    """
    entry = entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    assert entry.entity_id == "test.test"

    adding = asyncio.Event()

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

        async def async_added_to_hass(self) -> None:
            adding.set()
            await asyncio.Event().wait()

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    task = asyncio.create_task(
        platform._async_add_entity(ent, False, entity_registry, None)
    )
    # Wait until the entity is committed and blocked inside async_added_to_hass
    await adding.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert ent.hass is None
    assert ent.platform is None
    assert "test.test" not in platform.entities
    # The partial registration is rolled back: the reserved state id is released
    # and no internal source data leaks.
    assert hass.states.async_available("test.test")
    assert "test.test" not in entity.entity_sources(hass)


async def test_platform_state_fail_to_add_rollback_raises(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the entity is aborted even if the finish-failure rollback raises.

    add_to_platform_abort must still run if async_internal_will_remove_from_hass
    raises during rollback, e.g. because a concurrent registry-driven removal
    already cleared entity_sources. The rollback failure is logged separately
    while the original add failure is surfaced.
    """
    entry = entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    assert entry.entity_id == "test.test"

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

        async def async_added_to_hass(self) -> None:
            # Simulate a concurrent removal clearing entity_sources, then fail;
            # the rollback's async_internal_will_remove_from_hass will KeyError.
            del entity.entity_sources(self.hass)[self.entity_id]
            raise ValueError("Failed to add entity")

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    await platform.async_add_entities([ent])

    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert ent.hass is None
    assert ent.platform is None
    assert "test.test" not in platform.entities
    # The reserved state id is released even though the rollback raised.
    assert hass.states.async_available("test.test")
    # The rollback failure is logged separately, and the original add failure
    # (not the synthetic rollback KeyError) is surfaced as the reason.
    assert "Error cleaning up entity test.test" in caplog.text
    assert "Failed to add entity" in caplog.text


async def test_async_prepare_to_add_to_hass_runs_before_registration(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test async_prepare_to_add_to_hass runs before registration and the state write.

    It is awaited during the add, before async_added_to_hass, before the entity is
    registered in the entity registry and before it is written to the state machine.
    """
    events: list[str] = []
    observed: dict[str, Any] = {}

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

        async def async_prepare_to_add_to_hass(self) -> None:
            await super().async_prepare_to_add_to_hass()
            events.append("before")
            observed["registry_entry"] = self.registry_entry
            observed["registered"] = entity_registry.async_get_entity_id(
                "test", "test_platform", "5678"
            )
            observed["states_before"] = len(hass.states.async_all())

        async def async_added_to_hass(self) -> None:
            await super().async_added_to_hass()
            events.append("added")

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    await platform.async_add_entities([ent])

    assert events == ["before", "added"]
    # During the hook the entity was not yet registered nor written to the state machine
    assert observed["registry_entry"] is None
    assert observed["registered"] is None
    assert len(hass.states.async_all()) == observed["states_before"] + 1
    # After the add it is registered, added and has a state
    assert entity_registry.async_get_entity_id("test", "test_platform", "5678")
    assert ent._platform_state is entity.EntityPlatformState.ADDED
    assert hass.states.get(ent.entity_id) is not None


async def test_async_prepare_to_add_to_hass_runs_for_disabled_entity(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test async_prepare_to_add_to_hass runs even for a disabled, aborted entity."""
    events: list[str] = []

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"
        _attr_entity_registry_enabled_default = False

        async def async_prepare_to_add_to_hass(self) -> None:
            await super().async_prepare_to_add_to_hass()
            events.append("before")

        async def async_added_to_hass(self) -> None:
            await super().async_added_to_hass()
            events.append("added")

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    await platform.async_add_entities([ent])

    # The entity is aborted for being disabled: async_added_to_hass never runs,
    # but async_prepare_to_add_to_hass still does.
    assert events == ["before"]
    entity_id = entity_registry.async_get_entity_id("test", "test_platform", "5678")
    assert entity_id is not None
    assert (
        entity_registry.async_get(entity_id).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert ent.hass is None
    assert hass.states.get(entity_id) is None


async def test_async_prepare_to_add_to_hass_raising_aborts_add(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a raising async_prepare_to_add_to_hass aborts the add cleanly.

    The entity must be aborted instead of being left stuck in the ADDING state,
    and it must never be registered or written to the state machine.
    """

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

        async def async_prepare_to_add_to_hass(self) -> None:
            raise ValueError("Failed before add")

        async def async_added_to_hass(self) -> None:
            raise AssertionError("async_added_to_hass must not run")

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity()
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])

    assert ent._platform_state is entity.EntityPlatformState.REMOVED
    assert ent.hass is None
    assert ent.platform is None
    assert entity_registry.async_get_entity_id("test", "test_platform", "5678") is None
    assert hass.states.async_all() == []
    assert "Failed before add" in caplog.text


async def test_platform_state_write_from_init(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test platform state when an entity attempts to write from init."""

    class MockEntity(entity.Entity):
        def __init__(self, hass: HomeAssistant) -> None:
            self.hass = hass
            # The attempt to write when in state NOT_ADDED is prevented because
            # the entity has no entity_id set
            self._attr_state = "init"
            with pytest.raises(NoEntitySpecifiedError):
                self.async_write_ha_state()
            assert len(hass.states.async_all()) == 0

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity(hass)
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])
    assert hass.states.get("test.unnamed_device").state == "init"
    assert ent._platform_state is entity.EntityPlatformState.ADDED

    assert len(hass.states.async_all()) == 1

    assert "Platform test_platform does not generate unique IDs." not in caplog.text
    assert "Entity id already exists" not in caplog.text


async def test_platform_state_write_from_init_entity_id(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test platform state when an entity attempts to write from init.

    The outcome of this test is a bit illogical, when we no longer allow
    entities without platforms, attempts to write when state is NOT_ADDED
    will be blocked.
    """

    class MockEntity(entity.Entity):
        def __init__(self, hass: HomeAssistant) -> None:
            self.entity_id = "test.test"
            self.hass = hass
            # The attempt to write when in state NOT_ADDED is not prevented because
            # the platform is not yet set
            assert self._platform_state is entity.EntityPlatformState.NOT_ADDED
            self._attr_state = "init"
            self.async_write_ha_state()
            assert hass.states.get("test.test").state == "init"

        async def async_added_to_hass(self):
            raise NotImplementedError("Should not be called")

        async def async_will_remove_from_hass(self):
            raise NotImplementedError("Should not be called")

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity(hass)
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test").state == "init"
    assert ent._platform_state is entity.EntityPlatformState.REMOVED

    assert len(hass.states.async_all()) == 1

    # The early attempt to write is interpreted as a state collision
    assert "Platform test_platform does not generate unique IDs." not in caplog.text
    assert "Entity id already exists - ignoring: test.test" in caplog.text


async def test_platform_state_write_from_init_unique_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test platform state when an entity attempts to write from init.

    The outcome of this test is a bit illogical, when we no longer allow
    entities without platforms, attempts to write when state is NOT_ADDED
    will be blocked.
    """

    entry = entity_registry.async_get_or_create(
        "test", "test_platform", "5678", suggested_object_id="test"
    )
    assert entry.entity_id == "test.test"

    class MockEntity(entity.Entity):
        _attr_unique_id = "5678"

        def __init__(self, hass: HomeAssistant) -> None:
            self.entity_id = "test.test"
            self.hass = hass
            # The attempt to write when in state NOT_ADDED is not prevented because
            # the platform is not yet set
            assert self._platform_state is entity.EntityPlatformState.NOT_ADDED
            self._attr_state = "init"
            self.async_write_ha_state()
            assert hass.states.get("test.test").state == "init"

        async def async_added_to_hass(self):
            raise NotImplementedError("Should not be called")

        async def async_will_remove_from_hass(self):
            raise NotImplementedError("Should not be called")

    platform = MockEntityPlatform(hass, domain="test")
    ent = MockEntity(hass)
    assert ent._platform_state is entity.EntityPlatformState.NOT_ADDED
    await platform.async_add_entities([ent])
    assert hass.states.get("test.test").state == "init"
    assert ent._platform_state is entity.EntityPlatformState.REMOVED

    assert len(hass.states.async_all()) == 1

    # The early attempt to write is interpreted as a unique ID collision
    assert "Platform test_platform does not generate unique IDs." in caplog.text
    assert "Entity id already exists - ignoring: test.test" not in caplog.text
