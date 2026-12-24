"""Edit YAML configuration files shared by the UI and integrations."""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from hashlib import sha256
import logging
import os
from typing import Any, cast, override
import uuid

import probatio

from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.file import write_utf8_file_atomic
from homeassistant.util.json import json_loads_object
from homeassistant.util.yaml import dump, load_yaml
from homeassistant.util.yaml.loader import JSON_TYPE

from .json import json_bytes
from .typing import Undefined

_LOGGER = logging.getLogger(__name__)

ACTION_CREATE_UPDATE = "create_update"
ACTION_DELETE = "delete"

type Config = dict[str, Any]


def config_hash(key: str, config: Config) -> str:
    """Preserve nested order because variables can refer to earlier variables."""
    try:
        encoded = json_bytes({key: dict(sorted(config.items()))})
    except TypeError as err:
        raise HomeAssistantError("Cannot encode the configuration as JSON.") from err
    if json_loads_object(encoded) != {key: config}:
        raise HomeAssistantError("Converting this configuration to JSON loses data.")
    return sha256(encoded).hexdigest()[:12]


class ConfigReloadError(HomeAssistantError):
    """An item was saved, but its integration could not reload it."""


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
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)

    @abstractmethod
    def _empty_config(self) -> _DataT:
        """Return an empty config for a missing file."""

    @abstractmethod
    def _get_value(self, data: _DataT, key: str, *, for_edit: bool) -> Config | None:
        """Find a config item."""

    @abstractmethod
    def _write_value(self, data: _DataT, key: str, value: Config) -> None:
        """Insert or replace a config item."""

    @abstractmethod
    def _delete_value(self, data: _DataT, key: str) -> Config | None:
        """Remove a config item and return its previous value."""

    async def _async_read(self, *, for_edit: bool) -> _DataT:
        """Read the current contents under the mutation lock."""
        current = await self.hass.async_add_executor_job(
            _read, self.hass.config.path(self.path)
        )
        if current is None or (not for_edit and not current):
            return self._empty_config()
        return cast(_DataT, current)

    async def async_get(self, key: str, *, for_edit: bool = False) -> Config | None:
        """Return a stored item, optionally checking the collection for edits."""
        async with self._lock:
            current = await self._async_read(for_edit=for_edit)
            return self._get_value(current, key, for_edit=for_edit)

    def _check_revision(
        self, current: _DataT, key: str, expected_hash: str | None
    ) -> None:
        stored = self._get_value(current, key, for_edit=True)
        if expected_hash is None:
            if stored is not None or (isinstance(current, dict) and key in current):
                raise HomeAssistantError(f"'{key}' already exists.")
        elif not isinstance(stored, dict) or config_hash(key, stored) != expected_hash:
            raise HomeAssistantError(
                "The configuration changed or was deleted. Read it again before editing."
            )

    async def async_save(
        self,
        key: str,
        value: Config,
        *,
        expected_hash: str | Undefined | None = Undefined,
    ) -> None:
        """Validate and save an item without storing schema defaults.

        Omit expected_hash for an unconditional save. Pass None to create
        only, or the hash of the stored item to replace that revision.
        """
        try:
            self.key_schema(key)
        except probatio.Invalid as err:
            raise InvalidConfigKey(str(err)) from err

        await self.async_validate(self.hass, key, value)
        if expected_hash is not Undefined:
            await self._async_guarded_edit(key, value, expected_hash)
            return
        async with self._lock:
            current = await self._async_read(for_edit=False)
            self._write_value(current, key, value)
            await self.hass.async_add_executor_job(
                _write, self.hass.config.path(self.path), current
            )

        self.hass.async_create_task(self.post_write_hook(ACTION_CREATE_UPDATE, key))

    async def async_delete(
        self, key: str, *, expected_hash: str | Undefined = Undefined
    ) -> Config | None:
        """Delete the specified revision, or any revision if omitted."""
        if expected_hash is not Undefined:
            return await self._async_guarded_edit(key, None, expected_hash)
        async with self._lock:
            current = await self._async_read(for_edit=False)
            if (value := self._delete_value(current, key)) is None:
                return None
            await self.hass.async_add_executor_job(
                _write, self.hass.config.path(self.path), current
            )

        self.hass.async_create_task(self.post_write_hook(ACTION_DELETE, key))
        return value

    async def _async_guarded_edit(
        self, key: str, value: Config | None, expected_hash: str | None
    ) -> Config | None:
        """Allow cancellation until the write starts, then finish under the lock."""
        await self._lock.acquire()
        try:
            current = await self._async_read(for_edit=True)
            self._check_revision(current, key, expected_hash)
            deleted = None
            if value is None:
                deleted = self._delete_value(current, key)
            else:
                self._write_value(current, key, value)
            task = self.hass.async_create_task(
                self._async_commit(current, key, delete=value is None)
            )
        except BaseException:
            self._lock.release()
            raise

        # The task owns the lock so a cancelled conversation cannot release it
        # while the executor is still writing or the integration is reloading.
        await asyncio.shield(task)
        return deleted

    async def _async_commit(self, current: _DataT, key: str, *, delete: bool) -> None:
        """Apply a conditional edit and release the lock."""
        write = None
        try:
            # Track the commit task only. Shutdown can cancel a tracked executor
            # future directly while its worker is still replacing the file.
            write = self.hass.loop.run_in_executor(
                None, _write, self.hass.config.path(self.path), current
            )
            await asyncio.shield(write)
            if delete:
                self.hass.async_create_task(self.post_write_hook(ACTION_DELETE, key))
                return
            try:
                await self.post_write_hook(ACTION_CREATE_UPDATE, key)
            except Exception as err:
                _LOGGER.exception("Failed to reload %s after saving %s", self.path, key)
                raise ConfigReloadError(
                    f"Saved to {self.path}, but the reload failed. Check the logs."
                ) from err
        finally:
            if write is not None and not write.done():
                write.add_done_callback(lambda _: self._lock.release())
            else:
                self._lock.release()


@dataclass(slots=True)
class KeyBasedConfigEditor(ConfigEditor[dict[str, Config]]):
    """Edit a mapping of keys to configuration items."""

    @override
    def _empty_config(self) -> dict[str, Config]:
        return {}

    @override
    def _get_value(
        self, data: dict[str, Config], key: str, *, for_edit: bool
    ) -> Config | None:
        if not isinstance(data, dict):
            raise HomeAssistantError(f"Expected a mapping in {self.path}.")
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
    def _get_value(
        self, data: list[Config], key: str, *, for_edit: bool
    ) -> Config | None:
        if not isinstance(data, list):
            raise HomeAssistantError(f"Expected a list in {self.path}.")
        match = None
        for item in data:
            if not isinstance(item, dict):
                raise HomeAssistantError(f"Expected a mapping in {self.path}.")
            if item.get(CONF_ID) != key:
                continue
            if not for_edit:
                return item
            # A save replaces every matching ID, but a version covers only one item.
            if match is not None:
                raise HomeAssistantError(f"Duplicate ID '{key}' in {self.path}.")
            match = item
        return match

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
