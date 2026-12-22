"""Tests for the storage helper."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import json
import os
from pathlib import Path
import stat
import threading
from typing import Any, NamedTuple
from unittest.mock import Mock, patch

from freezegun.api import FrozenDateTimeFactory
import py
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_fire_time_changed_exact,
    async_test_home_assistant,
    mock_storage,
)

from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_START,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    CoreState,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, UnsupportedStorageVersionError
from homeassistant.helpers import issue_registry as ir, storage
from homeassistant.helpers.json import json_bytes, prepare_save_json
from homeassistant.util import dt as dt_util
from homeassistant.util.color import RGBColor
from homeassistant.util.file import WriteError
from homeassistant.util.json import JsonValueType, SerializationError

MOCK_VERSION = 1
MOCK_VERSION_2 = 2
MOCK_MINOR_VERSION_1 = 1
MOCK_MINOR_VERSION_2 = 2
MOCK_KEY = "storage-test"
MOCK_KEY2 = "storage-test-2"
MOCK_DATA = {"hello": "world"}
MOCK_DATA2 = {"goodbye": "cruel world"}


@pytest.fixture
def store(hass: HomeAssistant) -> storage.Store:
    """Fixture of a store that prevents writing on Home Assistant stop."""
    return storage.Store(hass, MOCK_VERSION, MOCK_KEY)


@pytest.fixture
def store_v_1_1(hass: HomeAssistant) -> storage.Store:
    """Fixture of a store that prevents writing on Home Assistant stop."""
    return storage.Store(
        hass, MOCK_VERSION, MOCK_KEY, minor_version=MOCK_MINOR_VERSION_1
    )


@pytest.fixture
def store_v_1_2(hass: HomeAssistant) -> storage.Store:
    """Fixture of a store that prevents writing on Home Assistant stop."""
    return storage.Store(
        hass, MOCK_VERSION, MOCK_KEY, minor_version=MOCK_MINOR_VERSION_2
    )


@pytest.fixture
def store_v_2_1(hass: HomeAssistant) -> storage.Store:
    """Fixture of a store that prevents writing on Home Assistant stop."""
    return storage.Store(
        hass, MOCK_VERSION_2, MOCK_KEY, minor_version=MOCK_MINOR_VERSION_1
    )


@pytest.fixture
def read_only_store(hass: HomeAssistant) -> storage.Store:
    """Fixture of a read only store."""
    return storage.Store(hass, MOCK_VERSION, MOCK_KEY, read_only=True)


async def test_loading(hass: HomeAssistant, store: storage.Store) -> None:
    """Test we can save and load data."""
    await store.async_save(MOCK_DATA)
    data = await store.async_load()
    assert data == MOCK_DATA


async def test_rejected_envelope_is_not_migrated_or_written(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Leave a rejected file untouched and let the subclass handle recovery."""

    class RejectingStore(storage.Store):
        def _valid_envelope(self, data: JsonValueType) -> bool:
            return False

    envelope = {"version": MOCK_VERSION_2, "data": MOCK_DATA}
    hass_storage[MOCK_KEY] = envelope.copy()
    store = RejectingStore(hass, MOCK_VERSION, MOCK_KEY)

    assert await store.async_load() is None
    assert hass_storage[MOCK_KEY] == envelope


async def test_remove_pending_save(store: storage.Store) -> None:
    """Removal discards delayed data instead of returning it on the next load."""
    await store.async_save(MOCK_DATA)
    store.async_delay_save(lambda: MOCK_DATA2, 60)

    await store.async_remove()

    assert await store.async_load() is None


async def test_remove_during_write(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """An active write cannot recreate removed storage."""
    write_started = asyncio.Event()
    finish_write = asyncio.Event()
    async_write = store._io.async_write

    async def blocked_write(mode: str, data: str | bytes) -> None:
        write_started.set()
        await finish_write.wait()
        await async_write(mode, data)

    with patch.object(store._io, "async_write", side_effect=blocked_write):
        write_task = hass.async_create_task(store.async_save(MOCK_DATA))
        await write_started.wait()
        remove_task = hass.async_create_task(store.async_remove())
        await asyncio.sleep(0)
        finish_write.set()
        await asyncio.gather(write_task, remove_task)

    assert MOCK_KEY not in hass_storage
    assert await store.async_load() is None

    await store.async_save(MOCK_DATA2)
    assert await store.async_load() == MOCK_DATA2


async def test_custom_encoder(hass: HomeAssistant) -> None:
    """Test we can save and load data."""

    class JSONEncoder(json.JSONEncoder):
        """Mock JSON encoder."""

        def default(self, o):
            """Mock JSON encode method."""
            return "9"

    store = storage.Store(hass, MOCK_VERSION, MOCK_KEY, encoder=JSONEncoder)
    with pytest.raises(TypeError):
        await store.async_save(Mock())
    await store.async_save(object())
    data = await store.async_load()
    assert data == "9"


async def test_loading_non_existing(hass: HomeAssistant, store: storage.Store) -> None:
    """Test we can save and load data."""
    with patch("homeassistant.util.json.open", side_effect=FileNotFoundError):
        data = await store.async_load()
    assert data is None


async def test_loading_parallel(
    hass: HomeAssistant,
    store: storage.Store,
    hass_storage: dict[str, Any],
) -> None:
    """Concurrent readers share one in-flight I/O operation."""
    hass_storage[store.key] = {"version": MOCK_VERSION, "data": MOCK_DATA}
    started = asyncio.Event()
    resume = asyncio.Event()
    original_load = store._io.async_load

    async def blocked_load() -> JsonValueType:
        started.set()
        await resume.wait()
        return await original_load()

    with patch.object(store._io, "async_load", side_effect=blocked_load) as load:
        first = hass.async_create_task(store.async_load())
        await started.wait()
        second = hass.async_create_task(store.async_load())
        load.assert_awaited_once()
        resume.set()
        assert await asyncio.gather(first, second) == [MOCK_DATA, MOCK_DATA]
        load.assert_awaited_once()


async def test_loading_parallel_waiter_cancelled(
    hass: HomeAssistant, store: storage.Store
) -> None:
    """Verify cancelling a waiting caller does not break the in-progress load."""
    load_started = asyncio.Event()
    finish_load = asyncio.Event()

    async def _async_load() -> dict[str, str]:
        load_started.set()
        await finish_load.wait()
        return MOCK_DATA

    with patch.object(store, "_async_load", _async_load):
        load_task1 = asyncio.create_task(store.async_load())
        load_task2 = asyncio.create_task(store.async_load())
        await load_started.wait()
        load_task2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await load_task2
        finish_load.set()
        assert await load_task1 == MOCK_DATA


async def test_saving_with_delay(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test saving data after a delay."""
    store.async_delay_save(lambda: MOCK_DATA, 1)
    assert store.key not in hass_storage

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": MOCK_DATA,
    }


async def test_saving_unserializable_data_raises(
    store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test saving data that cannot be serialized raises."""
    with pytest.raises(SerializationError):
        await store.async_save({"bad": object()})
    assert store.key not in hass_storage


async def test_saving_unserializable_data_with_delay_raises(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test a delayed save of data that cannot be serialized is not swallowed."""
    loop = asyncio.get_running_loop()
    original_handler = loop.get_exception_handler()
    exceptions: list[BaseException] = []
    loop.set_exception_handler(
        lambda _loop, context: exceptions.append(context["exception"])
    )
    try:
        store.async_delay_save(lambda: {"bad": object()}, 1)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
        await hass.async_block_till_done()
    finally:
        loop.set_exception_handler(original_handler)

    assert len(exceptions) == 1
    assert isinstance(exceptions[0], SerializationError)
    assert store.key not in hass_storage


async def test_saving_write_error_raises(
    store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test a write error while saving raises."""
    with (
        patch.object(store._io, "async_write", side_effect=WriteError("disk full")),
        pytest.raises(WriteError),
    ):
        await store.async_save(MOCK_DATA)
    assert store.key not in hass_storage


async def test_saving_write_error_with_delay_logs(
    hass: HomeAssistant,
    store: storage.Store,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a write error in a delayed save is logged."""
    store.async_delay_save(lambda: MOCK_DATA, 1)
    with patch.object(store._io, "async_write", side_effect=WriteError("disk full")):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
        await hass.async_block_till_done()

    assert "Error writing config for storage-test: disk full" in caplog.text
    assert store.key not in hass_storage


async def test_concurrent_saves_get_their_own_write_error(
    hass: HomeAssistant, store: storage.Store
) -> None:
    """Test each concurrent save writes its own data and gets its own error."""
    release_first_write = asyncio.Event()
    written: list[str | bytes] = []

    async def async_write(mode: str, json_data: str | bytes) -> None:
        written.append(json_data)
        if len(written) == 1:
            await release_first_write.wait()
            return
        raise WriteError("disk full")

    with patch.object(store._io, "async_write", side_effect=async_write):
        first = hass.async_create_task(store.async_save({"save": 1}))
        await asyncio.sleep(0)
        second = hass.async_create_task(store.async_save({"save": 2}))
        third = hass.async_create_task(store.async_save({"save": 3}))
        await asyncio.sleep(0)
        release_first_write.set()
        results = await asyncio.gather(first, second, third, return_exceptions=True)

    assert [json.loads(data)["data"] for data in written] == [
        {"save": 1},
        {"save": 2},
        {"save": 3},
    ]
    assert results[0] is None
    assert isinstance(results[1], WriteError)
    assert isinstance(results[2], WriteError)


async def test_save_does_not_replace_newer_delayed_data(
    hass: HomeAssistant, store: storage.Store
) -> None:
    """Test a save that waits for the lock does not write over newer data."""
    release_first_write = asyncio.Event()
    written: list[str | bytes] = []

    async def async_write(mode: str, json_data: str | bytes) -> None:
        written.append(json_data)
        if len(written) == 1:
            await release_first_write.wait()

    with patch.object(store._io, "async_write", side_effect=async_write):
        first = hass.async_create_task(store.async_save({"save": "first"}))
        await asyncio.sleep(0)
        # The delayed write starts and waits for the lock before the next save.
        store.async_delay_save(lambda: {"save": "old delayed"}, 0)
        for _ in range(3):
            await asyncio.sleep(0)
        second = hass.async_create_task(store.async_save({"save": "second"}))
        await asyncio.sleep(0)
        store.async_delay_save(lambda: {"save": "newest"}, 0)
        release_first_write.set()
        await asyncio.gather(first, second)

    assert [json.loads(data)["data"] for data in written] == [
        {"save": "first"},
        {"save": "newest"},
    ]


async def test_saving_with_delay_threading(tmp_path: Path) -> None:
    """Test thread handling when saving with a delay."""
    calls = []

    async def assert_storage_data(store_key: str, expected_data: str) -> None:
        """Assert storage data."""

        def read_storage_data(store_key: str) -> str:
            """Read storage data."""
            return Path(tmp_path / f".storage/{store_key}").read_text(encoding="utf-8")

        store_data = await asyncio.to_thread(read_storage_data, store_key)
        assert store_data == expected_data

    async with async_test_home_assistant(config_dir=tmp_path) as hass:

        def data_producer_thread_safe() -> Any:
            """Produce data to store."""
            assert threading.get_ident() != hass.loop_thread_id
            calls.append("thread_safe")
            return MOCK_DATA

        @callback
        def data_producer_callback() -> Any:
            """Produce data to store."""
            assert threading.get_ident() == hass.loop_thread_id
            calls.append("callback")
            return MOCK_DATA2

        def mock_prepare_thread_safe(*args, **kwargs):
            """Mock prepare thread safe."""
            assert threading.get_ident() != hass.loop_thread_id
            return prepare_save_json(*args, **kwargs)

        def mock_prepare_not_thread_safe(*args, **kwargs):
            """Mock prepare not thread safe."""
            assert threading.get_ident() == hass.loop_thread_id
            return prepare_save_json(*args, **kwargs)

        with patch(
            "homeassistant.helpers.storage.json_helper.prepare_save_json",
            wraps=mock_prepare_thread_safe,
        ) as mock_prepare:
            store = storage.Store(
                hass, MOCK_VERSION, MOCK_KEY, serialize_in_event_loop=False
            )
            store.async_delay_save(data_producer_thread_safe, 1)

            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
            await hass.async_block_till_done()

            mock_prepare.assert_called_once()

        with patch(
            "homeassistant.helpers.storage.json_helper.prepare_save_json",
            wraps=mock_prepare_not_thread_safe,
        ) as mock_prepare:
            store = storage.Store(hass, MOCK_VERSION, MOCK_KEY2)
            store.async_delay_save(data_producer_callback, 1)

            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
            await hass.async_block_till_done()

            mock_prepare.assert_called_once()

        assert calls == ["thread_safe", "callback"]
        expected_data = (
            "{\n"
            '  "version": 1,\n'
            '  "minor_version": 1,\n'
            '  "key": "storage-test",\n'
            '  "data": {\n'
            '    "hello": "world"\n'
            "  }\n"
            "}"
        )
        await assert_storage_data(MOCK_KEY, expected_data)
        expected_data = (
            "{\n"
            '  "version": 1,\n'
            '  "minor_version": 1,\n'
            '  "key": "storage-test-2",\n'
            '  "data": {\n'
            '    "goodbye": "cruel world"\n'
            "  }\n"
            "}"
        )
        await assert_storage_data(MOCK_KEY2, expected_data)

        await hass.async_stop(force=True)


async def test_saving_with_threading(tmp_path: Path) -> None:
    """Test thread handling when saving."""

    async def assert_storage_data(store_key: str, expected_data: str) -> None:
        """Assert storage data."""

        def read_storage_data(store_key: str) -> str:
            """Read storage data."""
            return Path(tmp_path / f".storage/{store_key}").read_text(encoding="utf-8")

        store_data = await asyncio.to_thread(read_storage_data, store_key)
        assert store_data == expected_data

    async with async_test_home_assistant(config_dir=tmp_path) as hass:

        def mock_prepare_thread_safe(*args, **kwargs):
            """Mock prepare thread safe."""
            assert threading.get_ident() != hass.loop_thread_id
            return prepare_save_json(*args, **kwargs)

        def mock_prepare_not_thread_safe(*args, **kwargs):
            """Mock prepare not thread safe."""
            assert threading.get_ident() == hass.loop_thread_id
            return prepare_save_json(*args, **kwargs)

        with patch(
            "homeassistant.helpers.storage.json_helper.prepare_save_json",
            wraps=mock_prepare_thread_safe,
        ) as mock_prepare:
            store = storage.Store(
                hass, MOCK_VERSION, MOCK_KEY, serialize_in_event_loop=False
            )
            await store.async_save(MOCK_DATA)
            mock_prepare.assert_called_once()

        with patch(
            "homeassistant.helpers.storage.json_helper.prepare_save_json",
            wraps=mock_prepare_not_thread_safe,
        ) as mock_prepare:
            store = storage.Store(hass, MOCK_VERSION, MOCK_KEY2)
            await store.async_save(MOCK_DATA2)
            mock_prepare.assert_called_once()

        expected_data = (
            "{\n"
            '  "version": 1,\n'
            '  "minor_version": 1,\n'
            '  "key": "storage-test",\n'
            '  "data": {\n'
            '    "hello": "world"\n'
            "  }\n"
            "}"
        )
        await assert_storage_data(MOCK_KEY, expected_data)
        expected_data = (
            "{\n"
            '  "version": 1,\n'
            '  "minor_version": 1,\n'
            '  "key": "storage-test-2",\n'
            '  "data": {\n'
            '    "goodbye": "cruel world"\n'
            "  }\n"
            "}"
        )
        await assert_storage_data(MOCK_KEY2, expected_data)

        await hass.async_stop(force=True)


async def test_saving_with_delay_churn_reduction(
    hass: HomeAssistant,
    store: storage.Store,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test saving data after a delay with timer churn reduction."""
    store.async_delay_save(lambda: MOCK_DATA, 1)
    assert store.key not in hass_storage

    freezer.tick(0.2)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert store.key not in hass_storage

    freezer.tick(1)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": MOCK_DATA,
    }

    del hass_storage[store.key]
    # Simulate what some of the registries do when they add 100 entities
    for _ in range(100):
        store.async_delay_save(lambda: MOCK_DATA, 1)

    freezer.tick(0.2)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert store.key not in hass_storage
    store.async_delay_save(lambda: MOCK_DATA, 1)

    freezer.tick(1)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert store.key in hass_storage

    del hass_storage[store.key]

    store.async_delay_save(lambda: MOCK_DATA, 1)
    freezer.tick(0.5)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert store.key not in hass_storage

    store.async_delay_save(lambda: MOCK_DATA, 1)
    freezer.tick(0.8)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert store.key not in hass_storage

    store.async_delay_save(lambda: MOCK_DATA, 1)
    freezer.tick(0.8)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert store.key not in hass_storage

    freezer.tick(0.2)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert store.key in hass_storage

    # Make sure if we do another delayed save
    # and one with a shorter delay, the shorter delay wins
    del hass_storage[store.key]
    store.async_delay_save(lambda: MOCK_DATA, 2)
    freezer.tick(0.2)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert store.key not in hass_storage

    store.async_delay_save(lambda: MOCK_DATA, 1)
    freezer.tick(1.0)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()
    assert store.key in hass_storage


async def test_saving_on_final_write(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test delayed saves trigger when we quit Home Assistant."""
    store = storage.Store(hass, MOCK_VERSION, MOCK_KEY)
    store.async_delay_save(lambda: MOCK_DATA, 5)
    assert store.key not in hass_storage

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    hass.set_state(CoreState.stopping)
    await hass.async_block_till_done()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()
    assert store.key not in hass_storage

    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": MOCK_DATA,
    }


async def test_not_delayed_saving_while_stopping(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test delayed saves don't write after the stop event has fired."""
    store = storage.Store(hass, MOCK_VERSION, MOCK_KEY)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    hass.set_state(CoreState.stopping)

    store.async_delay_save(lambda: MOCK_DATA, 1)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()
    assert store.key not in hass_storage


async def test_not_delayed_saving_after_stopping(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test delayed saves don't write after stop if issued before stopping."""
    store = storage.Store(hass, MOCK_VERSION, MOCK_KEY)
    store.async_delay_save(lambda: MOCK_DATA, 10)
    assert store.key not in hass_storage

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    hass.set_state(CoreState.stopping)
    await hass.async_block_till_done()
    assert store.key not in hass_storage

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15))
    await hass.async_block_till_done()
    assert store.key not in hass_storage


async def test_not_saving_while_stopping(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test saves don't write when stopping Home Assistant."""
    store = storage.Store(hass, MOCK_VERSION, MOCK_KEY)
    hass.set_state(CoreState.stopping)
    await store.async_save(MOCK_DATA)
    assert store.key not in hass_storage


async def test_save_immediately_while_stopping(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test an immediate save persists before the final write event."""
    hass.set_state(CoreState.stopping)

    await store.async_save_immediately(MOCK_DATA)

    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": MOCK_DATA,
    }


async def test_save_immediately_failure_preserves_delayed_save(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test that a pending delayed save still writes after an immediate failure."""
    store.async_delay_save(lambda: MOCK_DATA, 1)

    with (
        patch.object(store._io, "async_write", side_effect=WriteError("disk full")),
        pytest.raises(WriteError, match="disk full"),
    ):
        await store.async_save_immediately(MOCK_DATA2)

    assert store.key not in hass_storage
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()
    assert hass_storage[store.key]["data"] == MOCK_DATA


async def test_save_immediately_supersedes_delayed_save(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test that a successful immediate save supersedes a pending delayed save."""
    store.async_delay_save(lambda: MOCK_DATA, 1)

    await store.async_save_immediately(MOCK_DATA2)

    assert await store.async_load() == MOCK_DATA2
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()
    assert hass_storage[store.key]["data"] == MOCK_DATA2


async def test_save_immediately_preserves_newer_delayed_save(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test that a delayed save queued during I/O still writes."""
    store.async_delay_save(lambda: {"save": "old"}, 60)
    async_write = store._io.async_write

    async def write_with_new_delayed_save(mode: str, data: str | bytes) -> None:
        store.async_delay_save(lambda: MOCK_DATA2, 1)
        await async_write(mode, data)

    with patch.object(
        store._io, "async_write", side_effect=write_with_new_delayed_save
    ):
        await store.async_save_immediately(MOCK_DATA)

    assert hass_storage[store.key]["data"] == MOCK_DATA
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()
    assert hass_storage[store.key]["data"] == MOCK_DATA2


@pytest.mark.parametrize(
    "flush",
    [
        pytest.param(
            lambda hass: async_fire_time_changed(
                hass, dt_util.utcnow() + timedelta(seconds=2)
            ),
            id="timer",
        ),
        pytest.param(
            lambda hass: hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE),
            id="final_write",
        ),
    ],
)
async def test_save_immediately_waiting_for_lock_preserves_newer_delayed_save(
    hass: HomeAssistant,
    store: storage.Store,
    hass_storage: dict[str, Any],
    flush: Callable[[HomeAssistant], None],
) -> None:
    """Test a delayed save queued while an immediate save waits for the lock."""
    first_write_started = asyncio.Event()
    release_first_write = asyncio.Event()
    written: list[str | bytes] = []
    async_write = store._io.async_write

    async def gated_write(mode: str, data: str | bytes) -> None:
        written.append(data)
        if len(written) == 1:
            first_write_started.set()
            await release_first_write.wait()
        await async_write(mode, data)

    with patch.object(store._io, "async_write", side_effect=gated_write):
        first = hass.async_create_task(
            store.async_save({"save": "first"}), eager_start=True
        )
        await first_write_started.wait()
        immediate = hass.async_create_task(
            store.async_save_immediately(MOCK_DATA), eager_start=True
        )
        assert not immediate.done()
        store.async_delay_save(lambda: MOCK_DATA2, 1)
        release_first_write.set()
        await asyncio.gather(first, immediate)

        assert [json.loads(data)["data"] for data in written] == [
            {"save": "first"},
            MOCK_DATA,
        ]
        assert hass_storage[store.key]["data"] == MOCK_DATA

        flush(hass)
        await hass.async_block_till_done()

    assert hass_storage[store.key]["data"] == MOCK_DATA2


async def test_loading_while_delay(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test we load new data even if not written yet."""
    await store.async_save({"delay": "no"})
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": {"delay": "no"},
    }

    store.async_delay_save(lambda: {"delay": "yes"}, 1)
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": {"delay": "no"},
    }

    data = await store.async_load()
    assert data == {"delay": "yes"}


async def test_writing_while_writing_delay(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test a write while a write with delay is active."""
    store.async_delay_save(lambda: {"delay": "yes"}, 1)
    assert store.key not in hass_storage
    await store.async_save({"delay": "no"})
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": {"delay": "no"},
    }

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": {"delay": "no"},
    }

    data = await store.async_load()
    assert data == {"delay": "no"}


async def test_multiple_delay_save_calls(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test a write while a write with changing delays."""
    store.async_delay_save(lambda: {"delay": "yes"}, 1)
    store.async_delay_save(lambda: {"delay": "yes"}, 2)
    store.async_delay_save(lambda: {"delay": "yes"}, 3)

    assert store.key not in hass_storage
    await store.async_save({"delay": "no"})
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": {"delay": "no"},
    }

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": {"delay": "no"},
    }

    data = await store.async_load()
    assert data == {"delay": "no"}


async def test_delay_save_shorter_delay_after_longer(
    hass: HomeAssistant,
    store: storage.Store,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a shorter delay after a longer one writes at the shorter delay."""
    store.async_delay_save(lambda: MOCK_DATA, 1)
    store.async_delay_save(lambda: MOCK_DATA, 5)
    store.async_delay_save(lambda: MOCK_DATA, 0.2)
    assert store.key not in hass_storage

    freezer.tick(0.5)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()

    assert hass_storage[store.key]["data"] == MOCK_DATA


async def test_delay_save_after_cancelled_longer_delay(
    hass: HomeAssistant,
    store: storage.Store,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a delay after a cancelled longer delay writes at the new delay."""
    store.async_delay_save(lambda: {"delay": "long"}, 5)
    store.async_delay_save(lambda: {"delay": "long"}, 10)
    await store.async_save({"delay": "saved"})

    store.async_delay_save(lambda: {"delay": "short"}, 0.2)

    freezer.tick(0.5)
    async_fire_time_changed_exact(hass)
    await hass.async_block_till_done()

    assert hass_storage[store.key]["data"] == {"delay": "short"}


async def test_delay_save_zero(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test async_delay_save accepts 0."""
    store.async_delay_save(lambda: {"delay": "0"}, 0)
    # sleep is to run one event loop to get the task scheduled
    await asyncio.sleep(0)
    await hass.async_block_till_done()
    assert store.key in hass_storage
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": {"delay": "0"},
    }


async def test_multiple_save_calls(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test multiple write tasks."""

    assert store.key not in hass_storage

    tasks = [store.async_save({"savecount": savecount}) for savecount in range(6)]
    await asyncio.gather(*tasks)
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": {"savecount": 5},
    }

    data = await store.async_load()
    assert data == {"savecount": 5}


async def test_migrator_no_existing_config(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test migrator with no existing config."""
    with (
        patch("os.path.isfile", return_value=False),
        patch.object(store, "async_load", return_value={"cur": "config"}),
    ):
        data = await storage.async_migrator(hass, "old-path", store)

    assert data == {"cur": "config"}
    assert store.key not in hass_storage


async def test_migrator_existing_config(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test migrating existing config."""
    with patch("os.path.isfile", return_value=True), patch("os.remove") as mock_remove:
        data = await storage.async_migrator(
            hass, "old-path", store, old_conf_load_func=lambda _: {"old": "config"}
        )

    assert len(mock_remove.mock_calls) == 1
    assert data == {"old": "config"}
    assert hass_storage[store.key] == {
        "key": MOCK_KEY,
        "version": MOCK_VERSION,
        "minor_version": 1,
        "data": data,
    }


async def test_migrator_transforming_config(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test migrating config to new format."""

    async def old_conf_migrate_func(old_config):
        """Migrate old config to new format."""
        return {"new": old_config["old"]}

    with patch("os.path.isfile", return_value=True), patch("os.remove") as mock_remove:
        data = await storage.async_migrator(
            hass,
            "old-path",
            store,
            old_conf_migrate_func=old_conf_migrate_func,
            old_conf_load_func=lambda _: {"old": "config"},
        )

    assert len(mock_remove.mock_calls) == 1
    assert data == {"new": "config"}
    assert hass_storage[store.key] == {
        "key": MOCK_KEY,
        "version": MOCK_VERSION,
        "minor_version": 1,
        "data": data,
    }


async def test_minor_version_default(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test minor version default."""

    await store.async_save(MOCK_DATA)
    assert hass_storage[store.key]["minor_version"] == 1


async def test_minor_version(
    hass: HomeAssistant, store_v_1_2: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test minor version."""

    await store_v_1_2.async_save(MOCK_DATA)
    assert hass_storage[store_v_1_2.key]["minor_version"] == MOCK_MINOR_VERSION_2


async def test_loading_newer_major_version_raises(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    store: storage.Store,
    store_v_2_1: storage.Store,
) -> None:
    """Test loading storage with a newer major version raises and preserves data."""
    await store_v_2_1.async_save(MOCK_DATA)
    with pytest.raises(UnsupportedStorageVersionError) as exc_info:
        await store.async_load()
    assert exc_info.value.storage_key == MOCK_KEY
    assert exc_info.value.found_version == MOCK_VERSION_2
    assert exc_info.value.max_supported_version == MOCK_VERSION
    # Verify on-disk data is not modified
    assert hass_storage[MOCK_KEY]["version"] == MOCK_VERSION_2
    assert hass_storage[MOCK_KEY]["minor_version"] == MOCK_MINOR_VERSION_1
    assert hass_storage[MOCK_KEY]["data"] == MOCK_DATA


async def test_migrate_minor_not_implemented(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    store_v_1_1: storage.Store,
    store_v_1_2: storage.Store,
) -> None:
    """Test migrating between minor versions does not fail if not implemented."""

    assert store_v_1_1.key == store_v_1_2.key

    await store_v_1_1.async_save(MOCK_DATA)
    assert hass_storage[store_v_1_1.key] == {
        "key": MOCK_KEY,
        "version": MOCK_VERSION,
        "minor_version": MOCK_MINOR_VERSION_1,
        "data": MOCK_DATA,
    }
    data = await store_v_1_2.async_load()
    assert hass_storage[store_v_1_1.key]["data"] == data

    await store_v_1_2.async_save(MOCK_DATA)
    assert hass_storage[store_v_1_2.key] == {
        "key": MOCK_KEY,
        "version": MOCK_VERSION,
        "minor_version": MOCK_MINOR_VERSION_2,
        "data": MOCK_DATA,
    }


async def test_migration(
    hass: HomeAssistant, hass_storage: dict[str, Any], store_v_1_2: storage.Store
) -> None:
    """Test migration."""
    calls = 0

    class CustomStore(storage.Store):
        async def _async_migrate_func(
            self, old_major_version, old_minor_version, old_data: dict
        ):
            nonlocal calls
            calls += 1
            assert old_major_version == store_v_1_2.version
            assert old_minor_version == store_v_1_2.minor_version
            return old_data

    await store_v_1_2.async_save(MOCK_DATA)
    assert hass_storage[store_v_1_2.key] == {
        "key": MOCK_KEY,
        "version": MOCK_VERSION,
        "minor_version": MOCK_MINOR_VERSION_2,
        "data": MOCK_DATA,
    }
    assert calls == 0

    custom_store = CustomStore(hass, 2, store_v_1_2.key, minor_version=1)
    data = await custom_store.async_load()
    assert calls == 1
    assert hass_storage[store_v_1_2.key]["data"] == data

    # Assert the migrated data has been saved
    assert hass_storage[custom_store.key] == {
        "key": MOCK_KEY,
        "version": 2,
        "minor_version": 1,
        "data": MOCK_DATA,
    }


async def test_legacy_migration(
    hass: HomeAssistant, hass_storage: dict[str, Any], store_v_1_2: storage.Store
) -> None:
    """Test legacy migration method signature."""
    calls = 0

    class LegacyStore(storage.Store):
        async def _async_migrate_func(self, old_version, old_data: dict):
            nonlocal calls
            calls += 1
            assert old_version == store_v_1_2.version
            return old_data

    await store_v_1_2.async_save(MOCK_DATA)
    assert hass_storage[store_v_1_2.key] == {
        "key": MOCK_KEY,
        "version": MOCK_VERSION,
        "minor_version": MOCK_MINOR_VERSION_2,
        "data": MOCK_DATA,
    }
    assert calls == 0

    legacy_store = LegacyStore(hass, 2, store_v_1_2.key, minor_version=1)
    data = await legacy_store.async_load()
    assert calls == 1
    assert hass_storage[store_v_1_2.key]["data"] == data

    # Assert the migrated data has been saved
    assert hass_storage[legacy_store.key] == {
        "key": MOCK_KEY,
        "version": 2,
        "minor_version": 1,
        "data": MOCK_DATA,
    }


async def test_changing_delayed_written_data(
    hass: HomeAssistant, store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test changing data that is written with delay."""
    data_to_store = {"hello": "world"}
    store.async_delay_save(lambda: data_to_store, 1)
    assert store.key not in hass_storage

    loaded_data = await store.async_load()
    assert loaded_data == data_to_store
    assert loaded_data is not data_to_store

    loaded_data["hello"] = "earth"

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert hass_storage[store.key] == {
        "version": MOCK_VERSION,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": {"hello": "world"},
    }


async def test_saving_load_round_trip(tmpdir: py.path.local) -> None:
    """Test saving and loading round trip."""
    loop = asyncio.get_running_loop()
    config_dir = await loop.run_in_executor(None, tmpdir.mkdir, "temp_storage")
    async with async_test_home_assistant(config_dir=config_dir.strpath) as hass:

        class NamedTupleSubclass(NamedTuple):
            """A NamedTuple subclass."""

            name: str

        nts = NamedTupleSubclass("a")

        data = {
            "named_tuple_subclass": nts,
            "rgb_color": RGBColor(255, 255, 0),
            "set": {1, 2, 3},
            "list": [1, 2, 3],
            "tuple": (1, 2, 3),
            "dict_with_int": {1: 1, 2: 2},
            "dict_with_named_tuple": {1: nts, 2: nts},
        }

        store = storage.Store(
            hass, MOCK_VERSION_2, MOCK_KEY, minor_version=MOCK_MINOR_VERSION_1
        )
        await store.async_save(data)
        load = await store.async_load()
        assert load == {
            "dict_with_int": {"1": 1, "2": 2},
            "dict_with_named_tuple": {"1": ["a"], "2": ["a"]},
            "list": [1, 2, 3],
            "named_tuple_subclass": ["a"],
            "rgb_color": [255, 255, 0],
            "set": [1, 2, 3],
            "tuple": [1, 2, 3],
        }

        await hass.async_stop(force=True)


class CustomQuarantineStore(storage.Store):
    """Store with a custom quarantine suffix."""

    async def _async_move_corrupt(self, postfix: str) -> str:
        """Quarantine corrupt data under a custom filename."""
        return await super()._async_move_corrupt(f".quarantined{postfix}")


@pytest.mark.parametrize(
    ("store_type", "quarantine_prefix"),
    [
        pytest.param(storage.Store, "core.anything.corrupt.", id="default"),
        pytest.param(
            CustomQuarantineStore, "core.anything.quarantined.corrupt.", id="override"
        ),
    ],
)
async def test_loading_corrupt_core_file(
    tmpdir: py.path.local,
    caplog: pytest.LogCaptureFixture,
    store_type: type[storage.Store],
    quarantine_prefix: str,
) -> None:
    """Test we handle unrecoverable corruption in a core file."""
    loop = asyncio.get_running_loop()
    tmp_storage = await loop.run_in_executor(None, tmpdir.mkdir, "temp_storage")

    async with async_test_home_assistant(config_dir=tmp_storage.strpath) as hass:
        storage_key = "core.anything"
        store = store_type(
            hass, MOCK_VERSION_2, storage_key, minor_version=MOCK_MINOR_VERSION_1
        )
        await store.async_save({"hello": "world"})
        storage_path = os.path.join(tmp_storage, ".storage")
        store_file = os.path.join(storage_path, store.key)

        data = await store.async_load()
        assert data == {"hello": "world"}

        def _corrupt_store():
            with open(store_file, "w", encoding="utf8") as f:
                f.write("corrupt")

        await hass.async_add_executor_job(_corrupt_store)

        data = await store.async_load()
        assert data is None
        assert "Unrecoverable error decoding storage" in caplog.text

        issue_registry = ir.async_get(hass)
        found_issue = None
        issue_entry = None
        for (domain, issue), entry in issue_registry.issues.items():
            if domain == HOMEASSISTANT_DOMAIN and issue.startswith(
                f"storage_corruption_{storage_key}_"
            ):
                found_issue = issue
                issue_entry = entry
                break

        assert found_issue is not None
        assert issue_entry is not None
        assert issue_entry.is_fixable is True
        assert issue_entry.translation_placeholders["storage_key"] == storage_key
        assert issue_entry.issue_domain == HOMEASSISTANT_DOMAIN
        assert (
            "unexpected character, expected a JSON value: line 1 column 1 (char 0)"
            in issue_entry.translation_placeholders["error"]
        )

        files = await hass.async_add_executor_job(
            os.listdir, os.path.join(tmp_storage, ".storage")
        )
        (quarantined_file,) = files
        assert quarantined_file.startswith(quarantine_prefix)
        quarantine_path = os.path.join(storage_path, quarantined_file)
        assert f"The corrupt file has been saved as {quarantine_path}" in caplog.text

        await hass.async_stop(force=True)


async def test_loading_corrupt_file_known_domain(
    tmpdir: py.path.local, caplog: pytest.LogCaptureFixture
) -> None:
    """Test we handle unrecoverable corruption for a known domain."""

    loop = asyncio.get_running_loop()
    tmp_storage = await loop.run_in_executor(None, tmpdir.mkdir, "temp_storage")

    async with async_test_home_assistant(config_dir=tmp_storage.strpath) as hass:
        hass.config.components.add("testdomain")
        storage_key = "testdomain.testkey"

        store = storage.Store(
            hass, MOCK_VERSION_2, storage_key, minor_version=MOCK_MINOR_VERSION_1
        )
        await store.async_save({"hello": "world"})
        storage_path = os.path.join(tmp_storage, ".storage")
        store_file = os.path.join(storage_path, store.key)

        data = await store.async_load()
        assert data == {"hello": "world"}

        def _corrupt_store():
            with open(store_file, "w", encoding="utf8") as f:
                f.write('{"valid":"json"}..with..corrupt')

        await hass.async_add_executor_job(_corrupt_store)

        data = await store.async_load()
        assert data is None
        assert "Unrecoverable error decoding storage" in caplog.text

        issue_registry = ir.async_get(hass)
        found_issue = None
        issue_entry = None
        for (domain, issue), entry in issue_registry.issues.items():
            if domain == HOMEASSISTANT_DOMAIN and issue.startswith(
                f"storage_corruption_{storage_key}_"
            ):
                found_issue = issue
                issue_entry = entry
                break

        assert found_issue is not None
        assert issue_entry is not None
        assert issue_entry.is_fixable is True
        assert issue_entry.translation_placeholders["storage_key"] == storage_key
        assert issue_entry.issue_domain == "testdomain"
        assert (
            "unexpected content after document: line 1 column 17 (char 16)"
            in issue_entry.translation_placeholders["error"]
        )

        files = await hass.async_add_executor_job(
            os.listdir, os.path.join(tmp_storage, ".storage")
        )
        assert ".corrupt" in files[0]

        await hass.async_stop(force=True)


async def test_os_error_is_fatal(tmpdir: py.path.local) -> None:
    """Test OSError during load is fatal."""
    loop = asyncio.get_running_loop()
    tmp_storage = await loop.run_in_executor(None, tmpdir.mkdir, "temp_storage")
    async with async_test_home_assistant(config_dir=tmp_storage.strpath) as hass:
        store = storage.Store(
            hass, MOCK_VERSION_2, MOCK_KEY, minor_version=MOCK_MINOR_VERSION_1
        )
        await store.async_save({"hello": "world"})

        with (
            pytest.raises(OSError),
            patch(
                "homeassistant.helpers.storage.json_util.load_json", side_effect=OSError
            ),
        ):
            await store.async_load()

        # Verify second load is also failing
        with (
            pytest.raises(OSError),
            patch(
                "homeassistant.helpers.storage.json_util.load_json", side_effect=OSError
            ),
        ):
            await store.async_load()

        await hass.async_stop(force=True)


async def test_json_load_failure(tmpdir: py.path.local) -> None:
    """Test json load raising HomeAssistantError."""
    loop = asyncio.get_running_loop()
    tmp_storage = await loop.run_in_executor(None, tmpdir.mkdir, "temp_storage")
    async with async_test_home_assistant(config_dir=tmp_storage.strpath) as hass:
        store = storage.Store(
            hass, MOCK_VERSION_2, MOCK_KEY, minor_version=MOCK_MINOR_VERSION_1
        )
        await store.async_save({"hello": "world"})
        base_os_error = OSError()
        base_os_error.errno = 30
        home_assistant_error = HomeAssistantError()
        home_assistant_error.__cause__ = base_os_error

        with (
            pytest.raises(HomeAssistantError),
            patch(
                "homeassistant.helpers.storage.json_util.load_json",
                side_effect=home_assistant_error,
            ),
        ):
            await store.async_load()

        await hass.async_stop(force=True)


async def test_read_only_store(
    hass: HomeAssistant, read_only_store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test store opened in read only mode does not save."""
    read_only_store.async_delay_save(lambda: MOCK_DATA, 1)
    assert read_only_store.key not in hass_storage

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert read_only_store.key not in hass_storage

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    hass.set_state(CoreState.stopping)
    await hass.async_block_till_done()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()
    assert read_only_store.key not in hass_storage

    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    assert read_only_store.key not in hass_storage


async def test_save_immediately_read_only(
    read_only_store: storage.Store, hass_storage: dict[str, Any]
) -> None:
    """Test an immediate save explicitly rejects a read-only store."""
    with pytest.raises(WriteError, match="read-only"):
        await read_only_store.async_save_immediately(MOCK_DATA)

    assert read_only_store.key not in hass_storage


async def test_store_manager_caching(
    tmpdir: py.path.local, caplog: pytest.LogCaptureFixture
) -> None:
    """Test store manager caching."""
    loop = asyncio.get_running_loop()

    def _setup_mock_storage():
        config_dir = tmpdir.mkdir("temp_config")
        tmp_storage = config_dir.mkdir(".storage")
        tmp_storage.join("integration1").write_binary(
            json_bytes({"data": {"integration1": "integration1"}, "version": 1})
        )
        tmp_storage.join("integration2").write_binary(
            json_bytes({"data": {"integration2": "integration2"}, "version": 1})
        )
        tmp_storage.join("broken").write_binary(b"invalid")
        return config_dir

    config_dir = await loop.run_in_executor(None, _setup_mock_storage)

    async with async_test_home_assistant(config_dir=config_dir.strpath) as hass:
        store_manager = storage.get_internal_store_manager(hass)
        assert (
            store_manager.async_fetch("integration1") is None
        )  # has data but not cached
        assert (
            store_manager.async_fetch("integration2") is None
        )  # has data but not cached
        assert (
            store_manager.async_fetch("integration3") is None
        )  # no file not but cached

        await store_manager.async_initialize()
        assert (
            store_manager.async_fetch("integration1") is None
        )  # has data but not cached
        assert (
            store_manager.async_fetch("integration2") is None
        )  # has data but not cached
        assert (
            store_manager.async_fetch("integration3") is not None
        )  # no file and initialized

        result = store_manager.async_fetch("integration3")
        assert result is not None
        exists, data = result
        assert exists is False
        assert data is None

        await store_manager.async_preload(["integration3", "integration2", "broken"])
        assert "Error loading broken" in caplog.text

        assert (
            store_manager.async_fetch("integration1") is None
        )  # has data but not cached
        result = store_manager.async_fetch("integration2")
        assert result is not None
        exists, data = result
        assert exists is True
        assert data == {"data": {"integration2": "integration2"}, "version": 1}

        assert (
            store_manager.async_fetch("integration3") is not None
        )  # no file and initialized
        result = store_manager.async_fetch("integration3")
        assert result is not None
        exists, data = result
        assert exists is False
        assert data is None

        integration1 = storage.Store(hass, 1, "integration1")
        await integration1.async_save({"integration1": "updated"})
        # Save should invalidate the cache
        assert store_manager.async_fetch("integration1") is None  # invalidated

        integration2 = storage.Store(hass, 1, "integration2")
        integration2.async_delay_save(lambda: {"integration2": "updated"})
        # Delay save should invalidate the cache after it saves
        assert "integration2" not in store_manager._invalidated

        # Block twice to flush out the delayed save
        await hass.async_block_till_done()
        await hass.async_block_till_done()
        assert store_manager.async_fetch("integration2") is None  # invalidated

        store_manager.async_invalidate("integration3")
        assert store_manager.async_fetch("integration1") is None  # invalidated by save
        assert (
            store_manager.async_fetch("integration2") is None
        )  # invalidated by delay save
        assert store_manager.async_fetch("integration3") is None  # invalidated

        await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=config_dir.strpath) as hass:
        store_manager = storage.get_internal_store_manager(hass)
        assert store_manager.async_fetch("integration1") is None
        assert store_manager.async_fetch("integration2") is None
        assert store_manager.async_fetch("integration3") is None
        await store_manager.async_initialize()
        await store_manager.async_preload(["integration1", "integration2"])
        result = store_manager.async_fetch("integration1")
        assert result is not None
        exists, data = result
        assert exists is True
        assert data["data"] == {"integration1": "updated"}

        integration1 = storage.Store(hass, 1, "integration1")
        assert await integration1.async_load() == {"integration1": "updated"}

        # Load should pop the cache
        assert store_manager.async_fetch("integration1") is None

        integration2 = storage.Store(hass, 1, "integration2")
        assert await integration2.async_load() == {"integration2": "updated"}

        # Load should pop the cache
        assert store_manager.async_fetch("integration2") is None

        integration3 = storage.Store(hass, 1, "integration3")
        assert await integration3.async_load() is None

        await integration3.async_save({"integration3": "updated"})
        assert await integration3.async_load() == {"integration3": "updated"}

        await hass.async_stop(force=True)

    # Now make sure everything still works when we do not
    # manually load the storage manager
    async with async_test_home_assistant(config_dir=config_dir.strpath) as hass:
        integration1 = storage.Store(hass, 1, "integration1")
        assert await integration1.async_load() == {"integration1": "updated"}
        await integration1.async_save({"integration1": "updated2"})
        assert await integration1.async_load() == {"integration1": "updated2"}

        integration2 = storage.Store(hass, 1, "integration2")
        assert await integration2.async_load() == {"integration2": "updated"}
        await integration2.async_save({"integration2": "updated2"})
        assert await integration2.async_load() == {"integration2": "updated2"}

        await hass.async_stop(force=True)

    # Now remove the stores
    async with async_test_home_assistant(config_dir=config_dir.strpath) as hass:
        store_manager = storage.get_internal_store_manager(hass)
        await store_manager.async_initialize()
        await store_manager.async_preload(["integration1", "integration2"])

        integration1 = storage.Store(hass, 1, "integration1")
        assert integration1._io._manager is store_manager
        assert await integration1.async_load() == {"integration1": "updated2"}

        integration2 = storage.Store(hass, 1, "integration2")
        assert integration2._io._manager is store_manager
        assert await integration2.async_load() == {"integration2": "updated2"}

        await integration1.async_remove()
        await integration2.async_remove()

        assert store_manager.async_fetch("integration1") is None
        assert store_manager.async_fetch("integration2") is None

        assert await integration1.async_load() is None
        assert await integration2.async_load() is None

        await hass.async_stop(force=True)

    # Now make sure the stores are removed and another run works
    async with async_test_home_assistant(config_dir=config_dir.strpath) as hass:
        store_manager = storage.get_internal_store_manager(hass)
        await store_manager.async_initialize()
        await store_manager.async_preload(["integration1"])
        result = store_manager.async_fetch("integration1")
        assert result is not None
        exists, data = result
        assert exists is False
        assert data is None
        await hass.async_stop(force=True)


async def test_store_manager_sub_dirs(tmpdir: py.path.local) -> None:
    """Test store manager ignores subdirs."""
    loop = asyncio.get_running_loop()

    def _setup_mock_storage():
        config_dir = tmpdir.mkdir("temp_config")
        sub_dir_storage = config_dir.mkdir(".storage").mkdir("subdir")

        sub_dir_storage.join("integration1").write_binary(
            json_bytes({"data": {"integration1": "integration1"}, "version": 1})
        )
        return config_dir

    config_dir = await loop.run_in_executor(None, _setup_mock_storage)

    async with async_test_home_assistant(config_dir=config_dir.strpath) as hass:
        store_manager = storage.get_internal_store_manager(hass)
        await store_manager.async_initialize()
        assert store_manager.async_fetch("subdir/integration1") is None
        assert store_manager.async_fetch("subdir/integrationx") is None
        integration1 = storage.Store(hass, 1, "subdir/integration1")
        assert await integration1.async_load() == {"integration1": "integration1"}
        await hass.async_stop(force=True)


async def test_store_manager_cleanup_after_started(
    tmpdir: py.path.local, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the cache is cleaned up after startup."""
    loop = asyncio.get_running_loop()

    def _setup_mock_storage():
        config_dir = tmpdir.mkdir("temp_config")
        tmp_storage = config_dir.mkdir(".storage")
        tmp_storage.join("integration1").write_binary(
            json_bytes({"data": {"integration1": "integration1"}, "version": 1})
        )
        tmp_storage.join("integration2").write_binary(
            json_bytes({"data": {"integration2": "integration2"}, "version": 1})
        )
        return config_dir

    config_dir = await loop.run_in_executor(None, _setup_mock_storage)

    async with async_test_home_assistant(config_dir=config_dir.strpath) as hass:
        hass.set_state(CoreState.not_running)
        store_manager = storage.get_internal_store_manager(hass)
        await store_manager.async_initialize()
        await store_manager.async_preload(["integration1", "integration2"])
        assert "integration1" in store_manager._data_preload
        assert "integration2" in store_manager._data_preload
        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()
        assert "integration1" in store_manager._data_preload
        assert "integration2" in store_manager._data_preload
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        assert "integration1" in store_manager._data_preload
        assert "integration2" in store_manager._data_preload
        freezer.tick(storage.MANAGER_CLEANUP_DELAY)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        # The cache should be removed after the cleanup delay
        # since it means nothing ever loaded it and we want to
        # recover the memory
        assert "integration1" not in store_manager._data_preload
        assert "integration2" not in store_manager._data_preload
        assert store_manager.async_fetch("integration1") is None
        assert store_manager.async_fetch("integration2") is None
        await hass.async_stop(force=True)


async def test_store_manager_cleanup_after_stop(
    tmpdir: py.path.local, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the cache is cleaned up after stop event.

    This should only happen if we stop within the cleanup delay.
    """
    loop = asyncio.get_running_loop()

    def _setup_mock_storage():
        config_dir = tmpdir.mkdir("temp_config")
        tmp_storage = config_dir.mkdir(".storage")
        tmp_storage.join("integration1").write_binary(
            json_bytes({"data": {"integration1": "integration1"}, "version": 1})
        )
        tmp_storage.join("integration2").write_binary(
            json_bytes({"data": {"integration2": "integration2"}, "version": 1})
        )
        return config_dir

    config_dir = await loop.run_in_executor(None, _setup_mock_storage)

    async with async_test_home_assistant(config_dir=config_dir.strpath) as hass:
        hass.set_state(CoreState.not_running)
        store_manager = storage.get_internal_store_manager(hass)
        await store_manager.async_initialize()
        await store_manager.async_preload(["integration1", "integration2"])
        assert "integration1" in store_manager._data_preload
        assert "integration2" in store_manager._data_preload
        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()
        assert "integration1" in store_manager._data_preload
        assert "integration2" in store_manager._data_preload
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        assert "integration1" in store_manager._data_preload
        assert "integration2" in store_manager._data_preload
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        assert "integration1" not in store_manager._data_preload
        assert "integration2" not in store_manager._data_preload
        assert store_manager.async_fetch("integration1") is None
        assert store_manager.async_fetch("integration2") is None
        await hass.async_stop(force=True)


async def test_storage_concurrent_load(hass: HomeAssistant) -> None:
    """Test that we can load the store concurrently."""

    store = storage.Store(hass, MOCK_VERSION, MOCK_KEY)

    async def _load_store():
        await asyncio.sleep(0)
        return "data"

    with patch.object(store, "_async_load", side_effect=_load_store):
        # Test that we can load the store concurrently
        loads = await asyncio.gather(
            store.async_load(), store.async_load(), store.async_load()
        )
        for load in loads:
            assert load == "data"


async def test_load_empty_returns_none_and_read_only(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test store with load_empty returns None, becomes read-only."""
    # Use a future version to also verify no version error is raised
    hass_storage[MOCK_KEY] = {
        "version": 99,
        "minor_version": 1,
        "key": MOCK_KEY,
        "data": MOCK_DATA,
    }

    store = storage.Store(hass, MOCK_VERSION, MOCK_KEY)
    store.set_load_empty()

    data = await store.async_load()
    assert data is None
    assert store._read_only is True

    await store.async_save({"new": "data"})
    assert hass_storage[MOCK_KEY]["data"] == MOCK_DATA
    assert hass_storage[MOCK_KEY]["version"] == 99


@pytest.mark.parametrize("serialize_in_event_loop", [True, False])
async def test_store_io_bound_to_instance(
    tmp_path: Path, serialize_in_event_loop: bool
) -> None:
    """Delayed writes and removal keep using the I/O selected at construction."""
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        with mock_storage() as memory:
            store = storage.Store(
                hass, 1, MOCK_KEY, serialize_in_event_loop=serialize_in_event_loop
            )
        with mock_storage() as other_memory:
            store.async_delay_save(lambda: {"value": "latest"}, 60)
            hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
            await hass.async_block_till_done()
            assert await store.async_load() == {"value": "latest"}
            assert memory[MOCK_KEY] == {
                "version": 1,
                "minor_version": 1,
                "key": MOCK_KEY,
                "data": {"value": "latest"},
            }
            store.async_delay_save(lambda: {"value": "removed"}, 60)
            await store.async_remove()
            hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
            await hass.async_block_till_done()
            assert memory == {}
            assert other_memory == {}
        await hass.async_stop(force=True)


async def test_mock_storage_ignores_file_cache(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """The memory store bypasses the filesystem cache and executor."""
    manager = storage.get_internal_store_manager(hass)
    manager._files = {MOCK_KEY}
    manager._data_preload[MOCK_KEY] = {"version": 1, "data": {"source": "disk"}}
    hass_storage[MOCK_KEY] = {"version": 1, "data": {"source": "memory"}}
    store = storage.Store(hass, 1, MOCK_KEY)
    assert await store.async_load() == {"source": "memory"}
    hass_storage[MOCK_KEY]["data"]["source"] = "updated"
    assert await store.async_load() == {"source": "updated"}
    assert manager._data_preload[MOCK_KEY]["data"] == {"source": "disk"}
    del hass_storage[MOCK_KEY]
    assert await store.async_load() is None

    with patch.object(
        hass,
        "async_add_executor_job",
        side_effect=AssertionError("Memory I/O should not use the executor"),
    ):
        await store.async_save({"source": "saved"})
        assert await store.async_load() == {"source": "saved"}
        await store.async_remove()
        assert await store.async_load() is None


@pytest.mark.parametrize("serialize_in_event_loop", [True, False])
async def test_mock_storage_rejects_mocks(
    hass: HomeAssistant, serialize_in_event_loop: bool
) -> None:
    """A mock guard runs even when a custom encoder would accept the mock."""

    class PermissiveEncoder(json.JSONEncoder):
        def default(self, o: Any) -> str:
            return "encoded"

    store = storage.Store(
        hass,
        1,
        MOCK_KEY,
        encoder=PermissiveEncoder,
        serialize_in_event_loop=serialize_in_event_loop,
    )
    with pytest.raises(TypeError):
        await store.async_save({"mock": Mock()})


@pytest.mark.parametrize("missing_key", ["version", "data"])
async def test_mock_storage_rejects_invalid_envelopes(
    hass: HomeAssistant, hass_storage: dict[str, Any], missing_key: str
) -> None:
    """The fixture retains validation of manually supplied envelopes."""
    hass_storage[MOCK_KEY] = {"version": 1, "data": {}}
    del hass_storage[MOCK_KEY][missing_key]
    store = storage.Store(hass, 1, MOCK_KEY)
    with pytest.raises(ValueError, match='Mock data needs "version" and "data"'):
        await store.async_load()


@pytest.mark.parametrize("atomic_writes", [False, True])
async def test_file_store_io_private_permissions(
    tmp_path: Path, atomic_writes: bool
) -> None:
    """File I/O preserves private permissions with both write implementations."""
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        store = storage.Store(
            hass, 1, MOCK_KEY, private=True, atomic_writes=atomic_writes
        )
        await store.async_save({"secret": "value"})
        mode = await hass.async_add_executor_job(
            lambda: stat.S_IMODE(os.stat(store.path).st_mode)
        )
        assert mode == 0o600
        assert await store.async_load() == {"secret": "value"}
        await store.async_remove()
        assert not await hass.async_add_executor_job(os.path.exists, store.path)
        await hass.async_stop(force=True)
