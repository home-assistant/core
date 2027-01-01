"""Edit YAML configuration files shared by the UI and integrations."""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from hashlib import sha256
import logging
import os
from typing import Any, cast, override
import uuid
from weakref import WeakValueDictionary

import probatio

from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.file import write_utf8_file_atomic
from homeassistant.util.yaml import dump, load_yaml
from homeassistant.util.yaml.loader import JSON_TYPE

_LOGGER = logging.getLogger(__name__)

ACTION_CREATE_UPDATE = "create_update"
ACTION_DELETE = "delete"

type Config = dict[str, Any]


def config_hash(config: Config) -> str:
    """Return a short hash that changes when the stored config changes."""
    # JSON would turn the keys 1 and "1" into the same key.
    return sha256(repr(config).encode()).hexdigest()[:12]


class InvalidConfigKey(probatio.Invalid):
    """The key of a configuration item is invalid."""


@dataclass(slots=True)
class ConfigEditor[_DataT: (dict[str, Config], list[Config])](ABC):
    """Edit one YAML file, serializing changes across callers."""

    hass: HomeAssistant
    path: str
    key_schema: Callable[[Any], str]
    async_validate: Callable[[HomeAssistant, str, Config], Coroutine[Any, Any, Any]]
    post_write_hook: Callable[[str, str], Coroutine[Any, Any, None]]
    # Set when the hook applies only the item of its key in write order
    # by itself, so it does not wait for the hooks of other keys.
    hook_per_key: bool = field(default=False, kw_only=True)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    # A lock is kept while a hook runs or waits for it
    _hook_locks: WeakValueDictionary[str | None, asyncio.Lock] = field(
        default_factory=WeakValueDictionary, init=False
    )

    @abstractmethod
    def _empty_config(self) -> _DataT:
        """Return an empty config for a missing file."""

    @abstractmethod
    def _get_value(self, data: _DataT, key: str) -> Config | None:
        """Find a config item."""

    @abstractmethod
    def _write_value(self, data: _DataT, key: str, value: Config) -> None:
        """Insert or replace a config item."""

    @abstractmethod
    def _delete_value(self, data: _DataT, key: str) -> Config | None:
        """Remove a config item and return its previous value."""

    async def _async_read(self) -> _DataT:
        """Read the current contents under the mutation lock."""
        current = await self.hass.async_add_executor_job(
            _read, self.hass.config.path(self.path)
        )
        if not current:
            return self._empty_config()
        return cast(_DataT, current)

    async def _async_write(self, data: _DataT, action: str, key: str) -> None:
        """Write the contents under the mutation lock."""
        write = self.hass.async_add_executor_job(
            _write, self.hass.config.path(self.path), data
        )
        try:
            # The executor cannot stop the write, and a cancelled wait
            # does not cancel it
            await asyncio.wait([write])
        except asyncio.CancelledError:
            # Keep the lock until the file is written, and apply it
            while not write.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.wait([write])
            if write.exception() is None:
                self.hass.async_create_task(self._async_post_write(action, key))
            raise
        write.result()

    async def _async_post_write(self, action: str, key: str) -> None:
        """Apply a write after the writes before it are applied.

        The hook of an older write could otherwise finish last and apply
        the contents it read before a newer write.
        """
        lock_key = key if self.hook_per_key else None
        if (lock := self._hook_locks.get(lock_key)) is None:
            lock = self._hook_locks[lock_key] = asyncio.Lock()
        async with lock:
            try:
                await self.post_write_hook(action, key)
            except HomeAssistantError as err:
                # Nobody has to wait for the hook, so the error would be lost
                _LOGGER.error(
                    "The change of %s in %s is saved but could not be applied: %s",
                    key,
                    self.path,
                    err,
                )

    async def async_get(self, key: str) -> Config | None:
        """Return the stored config, or None if the item does not exist."""
        async with self._lock:
            return self._get_value(await self._async_read(), key)

    def _check_hash(self, data: _DataT, key: str, expected_hash: str | None) -> None:
        """Raise if the stored item is not the one the caller read."""
        if expected_hash is None:
            return
        stored = self._get_value(data, key)
        if stored is None or config_hash(stored) != expected_hash:
            raise HomeAssistantError(
                "The configuration changed or was deleted. Read it again before editing."
            )

    async def async_save(
        self, key: str, value: Config, *, expected_hash: str | None = None
    ) -> asyncio.Task[None]:
        """Validate and save an item without storing schema defaults.

        Return the task that applies the saved config.

        With expected_hash, only replace the item if its stored config has that hash.
        """
        try:
            self.key_schema(key)
        except probatio.Invalid as err:
            raise InvalidConfigKey(str(err)) from err

        await self.async_validate(self.hass, key, value)
        async with self._lock:
            current = await self._async_read()
            self._check_hash(current, key, expected_hash)
            self._write_value(current, key, value)
            await self._async_write(current, ACTION_CREATE_UPDATE, key)

        return self.hass.async_create_task(
            self._async_post_write(ACTION_CREATE_UPDATE, key)
        )

    async def async_delete(
        self, key: str, *, expected_hash: str | None = None
    ) -> Config | None:
        """Delete an item and return its stored config if it existed.

        With expected_hash, only delete the item if its stored config has that hash.
        """
        async with self._lock:
            current = await self._async_read()
            self._check_hash(current, key, expected_hash)
            if (value := self._delete_value(current, key)) is None:
                return None
            await self._async_write(current, ACTION_DELETE, key)

        self.hass.async_create_task(self._async_post_write(ACTION_DELETE, key))
        return value


@dataclass(slots=True)
class KeyBasedConfigEditor(ConfigEditor[dict[str, Config]]):
    """Edit a mapping of keys to configuration items."""

    @override
    def _empty_config(self) -> dict[str, Config]:
        return {}

    @override
    def _get_value(self, data: dict[str, Config], key: str) -> Config | None:
        return data.get(key)

    @override
    def _write_value(self, data: dict[str, Config], key: str, value: Config) -> None:
        data[key] = value

    @override
    def _delete_value(self, data: dict[str, Config], key: str) -> Config | None:
        return data.pop(key, None)


@dataclass(slots=True)
class IdBasedConfigEditor(ConfigEditor[list[Config]]):
    """Edit a list of configuration items identified by ID."""

    key_order: tuple[str, ...]

    @override
    def _empty_config(self) -> list[Config]:
        return []

    @override
    def _get_value(self, data: list[Config], key: str) -> Config | None:
        return next((item for item in data if item.get(CONF_ID) == key), None)

    @override
    def _write_value(self, data: list[Config], key: str, value: Config) -> None:
        updated_value: Config = {CONF_ID: key}
        for field_name in self.key_order:
            if field_name in value:
                updated_value[field_name] = value[field_name]
        updated_value.update(value)

        updated = False
        for index, item in enumerate(data):
            # Manually added items can lack an ID.
            if CONF_ID not in item:
                item[CONF_ID] = uuid.uuid4().hex
            elif item[CONF_ID] == key:
                data[index] = updated_value
                updated = True

        if not updated:
            data.append(updated_value)

    @override
    def _delete_value(self, data: list[Config], key: str) -> Config | None:
        for index, item in enumerate(data):
            if item.get(CONF_ID) == key:
                return data.pop(index)
        return None


def _read(path: str) -> JSON_TYPE | None:
    """Read YAML if the file exists."""
    if not os.path.isfile(path):
        return None

    return load_yaml(path)


def _write(path: str, data: dict[str, Config] | list[Config]) -> None:
    """Replace the file atomically after serialization succeeds."""
    write_utf8_file_atomic(path, dump(data))
