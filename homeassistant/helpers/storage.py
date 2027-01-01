"""Helper to help store data."""

import asyncio
from collections.abc import Callable, Coroutine, Iterable, Mapping, Sequence
from contextlib import suppress
from copy import deepcopy
import inspect
from json import JSONDecodeError, JSONEncoder
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from propcache.api import cached_property

from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    DOMAIN as HOMEASSISTANT_DOMAIN,
    CoreState,
    Event,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, UnsupportedStorageVersionError
from homeassistant.util import dt as dt_util, json as json_util
from homeassistant.util.async_ import wait_shared_future
from homeassistant.util.file import WriteError, write_utf8_file, write_utf8_file_atomic
from homeassistant.util.hass_dict import HassKey

from . import json as json_helper

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

# mypy: allow-untyped-calls, allow-untyped-defs, no-warn-return-any
# mypy: no-check-untyped-defs
MAX_LOAD_CONCURRENTLY = 6

STORAGE_DIR = ".storage"
_LOGGER = logging.getLogger(__name__)

STORAGE_SEMAPHORE: HassKey[asyncio.Semaphore] = HassKey("storage_semaphore")
STORAGE_MANAGER: HassKey[_StoreManager] = HassKey("storage_manager")

MANAGER_CLEANUP_DELAY = 60


async def async_migrator[_T: Mapping[str, Any] | Sequence[Any]](
    hass: HomeAssistant,
    old_path: str,
    store: Store[_T],
    *,
    old_conf_load_func: Callable | None = None,
    old_conf_migrate_func: Callable | None = None,
) -> _T | None:
    """Migrate old data to a store and then load data.

    async def old_conf_migrate_func(old_data)
    """
    # If we already have store data we have already migrated in the past.
    if (store_data := await store.async_load()) is not None:
        return store_data

    def load_old_config():
        """Load old config."""
        if not os.path.isfile(old_path):
            return None

        if old_conf_load_func is not None:
            return old_conf_load_func(old_path)

        return json_util.load_json(old_path)

    config = await hass.async_add_executor_job(load_old_config)

    if config is None:
        return None

    if old_conf_migrate_func is not None:
        config = await old_conf_migrate_func(config)

    await store.async_save(config)
    await hass.async_add_executor_job(os.remove, old_path)
    return config


def get_internal_store_manager(hass: HomeAssistant) -> _StoreManager:
    """Get the store manager.

    This function is not part of the API and should only be
    used in the Home Assistant core internals. It is not
    guaranteed to be stable.
    """
    if STORAGE_MANAGER not in hass.data:
        manager = _StoreManager(hass)
        hass.data[STORAGE_MANAGER] = manager
    return hass.data[STORAGE_MANAGER]


class _StoreManager:
    """Class to help storing data.

    The store manager is used to cache and manage storage files.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize storage manager class."""
        self._hass = hass
        self._invalidated: set[str] = set()
        self._files: set[str] | None = None
        self._data_preload: dict[str, json_util.JsonValueType] = {}
        self._storage_path: Path = Path(hass.config.config_dir).joinpath(STORAGE_DIR)
        self._cancel_cleanup: asyncio.TimerHandle | None = None

    async def async_initialize(self) -> None:
        """Initialize the storage manager."""
        hass = self._hass
        await hass.async_add_executor_job(self._initialize_files)
        hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STARTED,
            self._async_schedule_cleanup,
        )

    @callback
    def async_invalidate(self, key: str) -> None:
        """Invalidate cache.

        Store calls this when its going to save data
        to ensure that the cache is not used after that.
        """
        if "/" not in key:
            self._invalidated.add(key)
            self._data_preload.pop(key, None)

    @callback
    def async_fetch(
        self, key: str
    ) -> tuple[bool, json_util.JsonValueType | None] | None:
        """Fetch data from cache."""
        #
        # If the key is invalidated, we don't need to check the cache
        # If async_initialize has not been called yet, we don't know
        # if the file exists or not so its a cache miss
        #
        # It is very important that we check if self._files is None
        # because we do not want to incorrectly return a cache miss
        # because async_initialize has not been called yet as it would
        # cause the Store to return None when it should not.
        #
        # The "/" in key check is to prevent the cache from being used
        # for subdirs in case we have a key like "hacs/XXX"
        #
        if "/" in key or key in self._invalidated or self._files is None:
            _LOGGER.debug("%s: Cache miss", key)
            return None

        # If async_initialize has been called and the key is not in self._files
        # then the file does not exist
        if key not in self._files:
            _LOGGER.debug("%s: Cache hit, does not exist", key)
            return (False, None)

        # If the key is in the preload cache, return it
        if data := self._data_preload.pop(key, None):
            _LOGGER.debug("%s: Cache hit data", key)
            return (True, data)

        _LOGGER.debug("%s: Cache miss, not preloaded", key)
        return None

    @callback
    def _async_schedule_cleanup(self, _event: Event) -> None:
        """Schedule the cleanup of old files."""
        self._cancel_cleanup = self._hass.loop.call_later(
            MANAGER_CLEANUP_DELAY, self._async_cleanup
        )
        # Handle the case where we stop in the first 60s
        self._hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP,
            self._async_cancel_and_cleanup,
        )

    @callback
    def _async_cancel_and_cleanup(self, _event: Event) -> None:
        """Cancel the cleanup of old files."""
        self._async_cleanup()
        if self._cancel_cleanup:
            self._cancel_cleanup.cancel()
            self._cancel_cleanup = None

    @callback
    def _async_cleanup(self) -> None:
        """Cleanup unused cache.

        If nothing consumes the cache 60s after startup or when we
        stop Home Assistant, we'll clear the cache.
        """
        self._data_preload.clear()

    async def async_preload(self, keys: Iterable[str]) -> None:
        """Cache the keys."""
        # If async_initialize has not been called yet, we can't preload
        if self._files is not None and (existing := self._files.intersection(keys)):
            await self._hass.async_add_executor_job(self._preload, existing)

    def _preload(self, keys: Iterable[str]) -> None:
        """Cache the keys."""
        storage_path = self._storage_path
        data_preload = self._data_preload
        for key in keys:
            storage_file: Path = storage_path.joinpath(key)
            try:
                if storage_file.is_file():
                    data_preload[key] = json_util.load_json(storage_file)
            except Exception as ex:  # noqa: BLE001
                _LOGGER.debug("Error loading %s: %s", key, ex)

    def _initialize_files(self) -> None:
        """Initialize the cache."""
        if self._storage_path.exists():
            self._files = set(os.listdir(self._storage_path))


class _FileStoreIO:
    """File operations and preload cache for one Store."""

    def __init__(
        self,
        hass: HomeAssistant,
        key: str,
        path: str,
        private: bool,
        atomic_writes: bool,
    ) -> None:
        self._hass = hass
        self._key = key
        self._manager = get_internal_store_manager(hass)
        self.path = path
        self._private = private
        self._atomic_writes = atomic_writes

    async def async_load(self) -> json_util.JsonValueType:
        """Read from the file cache or disk."""
        if cache := self._manager.async_fetch(self._key):
            exists, data = cache
            return data if exists else {}
        return await self._hass.async_add_executor_job(self._load)

    async def async_write(self, mode: str, json_data: str | bytes) -> None:
        """Persist a prepared storage envelope in the executor."""
        await self._hass.async_add_executor_job(self._write, mode, json_data)

    async def async_move_corrupt(self, postfix: str) -> str:
        """Preserve a corrupt file in the executor."""
        return await self._hass.async_add_executor_job(self._move_corrupt, postfix)

    async def async_remove(self) -> None:
        """Remove the stored envelope in the executor."""
        await self._hass.async_add_executor_job(self._remove)

    @callback
    def async_invalidate_cache(self) -> None:
        """Invalidate file data before a write or removal."""
        self._manager.async_invalidate(self._key)

    def _load(self) -> json_util.JsonValueType:
        """Read the serialized storage envelope."""
        return json_util.load_json(self.path)

    def _write(self, mode: str, json_data: str | bytes) -> None:
        """Persist a prepared storage envelope."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        write_method = (
            write_utf8_file_atomic if self._atomic_writes else write_utf8_file
        )
        write_method(self.path, json_data, self._private, mode=mode)

    def _move_corrupt(self, postfix: str) -> str:
        """Preserve a corrupt file for recovery."""
        corrupt_path = f"{self.path}{postfix}"
        os.rename(self.path, corrupt_path)
        return corrupt_path

    def _remove(self) -> None:
        """Remove the stored envelope, if present."""
        with suppress(FileNotFoundError):
            os.unlink(self.path)


class Store[_T: Mapping[str, Any] | Sequence[Any]]:
    """Class to help storing data."""

    def __init__(
        self,
        hass: HomeAssistant,
        version: int,
        key: str,
        private: bool = False,
        *,
        atomic_writes: bool = False,
        encoder: type[JSONEncoder] | None = None,
        max_readable_version: int | None = None,
        minor_version: int = 1,
        owner: str | ConfigEntry | None = None,
        read_only: bool = False,
        serialize_in_event_loop: bool = True,
    ) -> None:
        """Initialize storage class.

        Args:
            max_readable_version: Maximum major version that can be read. Defaults
            to version. Set higher than version to support forward compatibility,
            allowing reading data written by newer versions (e.g., after downgrade).

            serialize_in_event_loop: Whether to serialize data in the event loop.
            Set to True (default) if data passed to async_save and data produced by
            data_func passed to async_delay_save needs to be serialized in the event
            loop because it is not thread safe.

            Set to False if the data passed to async_save and data produced by
            data_func passed to async_delay_save can safely be accessed from a
            separate thread, i.e. the data is thread safe and not mutated by other
            code while serialization is in progress.

            Users should support serializing in a separate thread for stores which
            are expected to store large amounts of data to avoid blocking the event
            loop during serialization.

            owner: The integration domain or config entry that owns the stored
            data. It is written to the file on every save. When the config entry
            unloads, data that async_delay_save has not written yet is written.
        """
        self.version = version
        self.minor_version = minor_version
        self.key = key
        self.hass = hass
        self._owner: dict[str, str] | None = None
        self._owner_entry: ConfigEntry | None = None
        self._flush_on_unload = False
        if isinstance(owner, str):
            self._owner = {"domain": owner}
        elif owner is not None:
            self._owner = {"domain": owner.domain, "entry_id": owner.entry_id}
            self._owner_entry = owner
        self._io = _FileStoreIO(hass, key, self.path, private, atomic_writes)
        self._data: dict[str, Any] | None = None
        self._delay_handle: asyncio.TimerHandle | None = None
        self._unsub_final_write_listener: CALLBACK_TYPE | None = None
        self._write_lock = asyncio.Lock()
        self._load_future: asyncio.Future[_T | None] | None = None
        self._encoder = encoder
        self._read_only = read_only
        self._load_empty = False
        self._max_readable_version = (
            max_readable_version if max_readable_version is not None else version
        )
        self._next_write_time = 0.0
        self._serialize_in_event_loop = serialize_in_event_loop

    @cached_property
    def path(self):
        """Return the config path."""
        return self.hass.config.path(STORAGE_DIR, self.key)

    def make_read_only(self) -> None:
        """Make the store read-only.

        This method is irreversible.
        """
        self._read_only = True

    def set_load_empty(self) -> None:
        """Set the store to load empty data and become read-only.

        When set, the store will skip loading data from disk and return None,
        while also becoming read-only to preserve on-disk data untouched.
        """
        self._load_empty = True

    async def async_load(self) -> _T | None:
        """Load data.

        If the expected version and minor version do not match the given
        versions, the migrate function will be invoked with
        migrate_func(version, minor_version, config).

        Will ensure that when a call comes in while another one is in progress,
        the second call will wait and return the result of the first call.
        """
        if self._load_future:
            return await wait_shared_future(self._load_future)

        self._load_future = self.hass.loop.create_future()
        try:
            result = await self._async_load()
        except BaseException as ex:
            self._load_future.set_exception(ex)
            # Ensure the future is marked as retrieved
            # since if there is no concurrent call it
            # will otherwise never be retrieved.
            self._load_future.exception()
            raise
        else:
            self._load_future.set_result(result)
        finally:
            self._load_future = None

        return result

    async def _async_load(self) -> _T | None:
        """Load the data and ensure the task is removed."""
        if STORAGE_SEMAPHORE not in self.hass.data:
            self.hass.data[STORAGE_SEMAPHORE] = asyncio.Semaphore(MAX_LOAD_CONCURRENTLY)
        async with self.hass.data[STORAGE_SEMAPHORE]:
            return await self._async_load_data()

    async def _async_load_data(self):
        """Load the data."""
        # When load_empty is set, skip loading storage files and use empty
        # data while preserving the on-disk files untouched.
        if self._load_empty:
            self.make_read_only()
            return None

        # Check if we have a pending write
        if self._data is not None:
            data = self._data

            # If we didn't generate data yet, do it now.
            if "data_func" in data:
                data["data"] = data.pop("data_func")()

            # We make a copy because code might assume it's safe to mutate loaded data
            # and we don't want that to mess with what we're trying to store.
            data = deepcopy(data)
        else:
            try:
                data = await self._io.async_load()
            except HomeAssistantError as err:
                if isinstance(err.__cause__, JSONDecodeError):
                    # If we have a JSONDecodeError, it means the file is corrupt.
                    # We can't recover from this, so we'll log
                    # an error, rename the file and
                    # return None so that we can start with a clean slate which will
                    # allow startup to continue so they can restore from a backup.
                    isotime = dt_util.utcnow().isoformat()
                    corrupt_postfix = f".corrupt.{isotime}"
                    corrupt_path = await self._io.async_move_corrupt(corrupt_postfix)
                    storage_key = self.key
                    _LOGGER.error(
                        "Unrecoverable error decoding storage %s at %s; "
                        "This may indicate an unclean shutdown, invalid syntax "
                        "from manual edits, or disk corruption; "
                        "The corrupt file has been saved as %s; "
                        "It is recommended to restore from backup: %s",
                        storage_key,
                        self.path,
                        corrupt_path,
                        err,
                    )
                    from .issue_registry import IssueSeverity, async_create_issue  # noqa: PLC0415

                    issue_domain = HOMEASSISTANT_DOMAIN
                    if (
                        domain := (storage_key.partition(".")[0])
                    ) and domain in self.hass.config.components:
                        issue_domain = domain

                    async_create_issue(
                        self.hass,
                        HOMEASSISTANT_DOMAIN,
                        f"storage_corruption_{storage_key}_{isotime}",
                        is_fixable=True,
                        issue_domain=issue_domain,
                        translation_key="storage_corruption",
                        is_persistent=True,
                        severity=IssueSeverity.CRITICAL,
                        translation_placeholders={
                            "storage_key": storage_key,
                            "original_path": self.path,
                            "corrupt_path": corrupt_path,
                            "error": str(err),
                        },
                    )
                    return None
                raise

            if data == {}:
                return None

        # Add minor_version if not set
        if "minor_version" not in data:
            data["minor_version"] = 1

        if (
            data["version"] == self.version
            and data["minor_version"] == self.minor_version
        ):
            stored = data["data"]
        else:
            if data["version"] > self._max_readable_version:
                raise UnsupportedStorageVersionError(
                    self.key, data["version"], self._max_readable_version
                )
            _LOGGER.info(
                "Migrating %s storage from %s.%s to %s.%s",
                self.key,
                data["version"],
                data["minor_version"],
                self.version,
                self.minor_version,
            )
            if len(inspect.signature(self._async_migrate_func).parameters) == 2:
                stored = await self._async_migrate_func(data["version"], data["data"])
            else:
                try:
                    stored = await self._async_migrate_func(
                        data["version"], data["minor_version"], data["data"]
                    )
                except NotImplementedError:
                    if data["version"] != self.version:
                        raise
                    stored = data["data"]
            await self.async_save(stored)

        return stored

    async def async_save(self, data: _T) -> None:
        """Save data.

        Raises SerializationError if the data cannot be serialized and
        WriteError if the data cannot be written.
        """
        self._data = save_data = {
            "version": self.version,
            "minor_version": self.minor_version,
            "key": self.key,
            "data": data,
        }

        if self.hass.state is CoreState.stopping:
            self._async_ensure_final_write_listener()
            return

        await self._async_handle_write_data(save_data)

    @callback
    def async_delay_save(
        self,
        data_func: Callable[[], _T],
        delay: float = 0,
    ) -> None:
        """Save data with an optional delay.

        data_func: A function that returns the data to save. If serialize_in_event_loop
        is True, it will be called from and the returned data will be serialized in the
        in the event loop. If serialize_in_event_loop is False, it will be called from
        and the returned data will be serialized by a separate thread.
        """
        self._data = {
            "version": self.version,
            "minor_version": self.minor_version,
            "key": self.key,
            "data_func": data_func,
        }
        self._async_ensure_flush_on_unload()

        next_when = self.hass.loop.time() + delay
        if self._delay_handle and self._delay_handle.when() < next_when:
            self._next_write_time = next_when
            return

        self._async_cleanup_delay_listener()
        self._async_ensure_final_write_listener()

        if self.hass.state is CoreState.stopping:
            return

        # We use call_later directly here to avoid a circular import
        self._async_reschedule_delayed_write(next_when)

    @callback
    def _async_reschedule_delayed_write(self, when: float) -> None:
        """Reschedule a delayed write."""
        self._delay_handle = self.hass.loop.call_at(
            when, self._async_schedule_callback_delayed_write
        )

    @callback
    def _async_schedule_callback_delayed_write(self) -> None:
        """Schedule the delayed write in a task."""
        if self.hass.loop.time() < self._next_write_time:
            # Timer fired too early because there were multiple
            # calls to async_delay_save before the first one
            # wrote. Reschedule the timer to the next write time.
            self._async_reschedule_delayed_write(self._next_write_time)
            return
        self.hass.async_create_task_internal(
            self._async_callback_delayed_write(), eager_start=True
        )

    @callback
    def _async_ensure_flush_on_unload(self) -> None:
        """Ensure that we write if the config entry unloads before delay has passed."""
        if self._owner_entry is not None and not self._flush_on_unload:
            self._flush_on_unload = True
            self._owner_entry.async_on_unload(self._async_flush_on_unload)

    @callback
    def _async_flush_on_unload(self) -> Coroutine[Any, Any, None] | None:
        """Finish a pending or running write before the config entry is unloaded."""
        # A config entry calls each unload callback once, so register again next time
        self._flush_on_unload = False
        if self._data is None and not self._write_lock.locked():
            return None
        return self._async_callback_delayed_write()

    @callback
    def _async_ensure_final_write_listener(self) -> None:
        """Ensure that we write if we quit before delay has passed."""
        if self._unsub_final_write_listener is None:
            self._unsub_final_write_listener = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_FINAL_WRITE,
                self._async_callback_final_write,
            )

    @callback
    def _async_cleanup_final_write_listener(self) -> None:
        """Clean up a stop listener."""
        if self._unsub_final_write_listener is not None:
            self._unsub_final_write_listener()
            self._unsub_final_write_listener = None

    @callback
    def _async_cleanup_delay_listener(self) -> None:
        """Clean up a delay listener."""
        if self._delay_handle is not None:
            self._delay_handle.cancel()
            self._delay_handle = None
        # The write time belongs to the timer that was just cleaned up.
        self._next_write_time = 0.0

    async def _async_callback_delayed_write(self) -> None:
        """Handle a delayed write callback."""
        # catch the case where a call is scheduled and then we stop Home Assistant
        if self.hass.state is CoreState.stopping:
            self._async_ensure_final_write_listener()
            return
        await self._async_handle_write_data_log_errors()

    async def _async_callback_final_write(self, _event: Event) -> None:
        """Handle a write because Home Assistant is in final write state."""
        self._unsub_final_write_listener = None
        await self._async_handle_write_data_log_errors()

    async def _async_handle_write_data_log_errors(self) -> None:
        """Write the data and log a write error, because no caller waits for it."""
        try:
            await self._async_handle_write_data()
        except WriteError as err:
            _LOGGER.error("Error writing config for %s: %s", self.key, err)

    async def _async_handle_write_data(
        self, save_data: dict[str, Any] | None = None
    ) -> None:
        """Handle writing the config.

        A direct save passes its own data and writes it, so the caller gets
        the result of its own write.
        """
        async with self._write_lock:
            self._io.async_invalidate_cache()

            if save_data is None or self._data is save_data:
                self._async_cleanup_delay_listener()
                self._async_cleanup_final_write_listener()
                if self._data is None:
                    # Another write already consumed the data
                    return
                save_data = self._data
                self._data = None
            elif self._data is None:
                # Another write already took this data or newer data
                return

            if self._read_only:
                return

            await self._async_write_data(save_data)

    async def _async_write_data(self, data: dict) -> None:
        if self._serialize_in_event_loop:
            mode, json_data = self._prepare_data(data)
        else:
            mode, json_data = await self.hass.async_add_executor_job(
                self._prepare_data, data
            )
        _LOGGER.debug("Writing data for %s to %s", self.key, self.path)
        await self._io.async_write(mode, json_data)

    def _prepare_data(self, data: dict) -> tuple[str, str | bytes]:
        """Serialize data for the I/O implementation."""
        if "data_func" in data:
            data["data"] = data.pop("data_func")()
        if self._owner is not None:
            data["owner"] = self._owner
        return json_helper.prepare_save_json(data, encoder=self._encoder)

    async def _async_migrate_func(self, old_major_version, old_minor_version, old_data):
        """Migrate to the new version."""
        raise NotImplementedError

    async def async_remove(self) -> None:
        """Remove all data."""
        self._data = None
        self._async_cleanup_delay_listener()
        self._async_cleanup_final_write_listener()

        async with self._write_lock:
            self._io.async_invalidate_cache()
            await self._io.async_remove()
