"""Main-side store backend for the ``sandbox/store_*`` routing handlers."""

import logging
import os
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import json as json_helper
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.loader import async_get_integrations
from homeassistant.util import json as json_util
from homeassistant.util.file import write_utf8_file_atomic

from .classifier import classify

_LOGGER = logging.getLogger(__name__)

_STORE_KEY_FORBIDDEN = ("\\", "\x00")

# Files of Core itself, which no integration manifest describes.
_CORE_KEY_PREFIXES = frozenset({"auth", "auth_module", "auth_provider", "core"})

# Bound storage use per group; frame-size limits alone do not bound disk use.
STORE_MAX_KEY_LENGTH = 128
STORE_MAX_VALUE_BYTES = 4 * 1024 * 1024
STORE_MAX_TOTAL_BYTES = 32 * 1024 * 1024
STORE_MAX_KEYS = 256


def validate_key(key: str) -> str:
    """Validate a store ``key`` from the wire."""
    if not key:
        raise HomeAssistantError("store request: missing 'key'")
    if len(key) > STORE_MAX_KEY_LENGTH:
        raise HomeAssistantError(
            f"store request: key too long ({len(key)} > {STORE_MAX_KEY_LENGTH})"
        )
    if any(ch in key for ch in _STORE_KEY_FORBIDDEN):
        raise HomeAssistantError(f"store request: invalid key {key!r}")
    # A slash puts the file in a subfolder, which must stay inside the group's folder.
    if any(part in {"", "."} or part.startswith("..") for part in key.split("/")):
        raise HomeAssistantError(f"store request: invalid key {key!r}")
    return key


class SandboxStoreServer:
    """Per-group store backend on main."""

    def __init__(self, hass: HomeAssistant, group: str) -> None:
        """Pin the storage directory to ``<config>/.storage/sandbox/<group>``."""
        self.hass = hass
        self.group = group
        self._dir = Path(hass.config.path(STORAGE_DIR, "sandbox", group))

    def _path_for(self, key: str) -> Path:
        # ``validate_key`` has already rejected ``..`` / absolute paths / NUL.
        return self._dir / key

    async def async_load(self, key: str) -> dict[str, Any] | None:
        """Return the wrapped Store payload or ``None`` if missing."""
        path = self._path_for(key)
        if not await self._async_is_host_key(key):
            await self.hass.async_add_executor_job(self._copy_from_host_sync, key, path)
        try:
            data = await self.hass.async_add_executor_job(
                json_util.load_json, str(path), None
            )
        except HomeAssistantError as err:
            _LOGGER.warning(
                "Sandbox %s store_load(%s) failed: %s", self.group, key, err
            )
            return None
        if data is None or data == {}:
            return None
        if not isinstance(data, dict):
            _LOGGER.warning(
                "Sandbox %s store_load(%s): non-dict on disk (%s)",
                self.group,
                key,
                type(data).__name__,
            )
            return None
        return data

    async def _async_is_host_key(self, key: str) -> bool:
        """Return if the key belongs to Core or an integration that stays on main."""
        prefix = key.partition("/")[0].partition(".")[0]
        if prefix in _CORE_KEY_PREFIXES:
            return True
        integration = (await async_get_integrations(self.hass, [prefix]))[prefix]
        return not isinstance(integration, Exception) and classify(integration).is_main

    def _copy_from_host_sync(self, key: str, path: Path) -> None:
        """Bring in the data from before the integration moved to the sandbox.

        Raises if that fails, so the integration does not start without its data.
        """
        if path.exists():
            return
        if data := json_util.load_json_object(
            self.hass.config.path(STORAGE_DIR, key), {}
        ):
            self._write_sync(path, data)

    async def async_save(self, key: str, data: dict[str, Any]) -> None:
        """Write the wrapped Store payload atomically, within quota."""
        path = self._path_for(key)
        await self.hass.async_add_executor_job(self._write_sync, path, data)

    def _write_sync(self, path: Path, data: dict[str, Any]) -> None:
        mode, json_data = json_helper.prepare_save_json(data, encoder=None)
        value_bytes = len(
            json_data if isinstance(json_data, bytes) else json_data.encode("utf-8")
        )
        if value_bytes > STORE_MAX_VALUE_BYTES:
            raise HomeAssistantError(
                f"store: value too large ({value_bytes} > "
                f"{STORE_MAX_VALUE_BYTES} bytes) for group {self.group!r}"
            )
        os.makedirs(path.parent, exist_ok=True)
        self._enforce_group_quota(path, value_bytes)
        # The worker does not say which stores are private, so treat all as private.
        write_utf8_file_atomic(str(path), json_data, True, mode=mode)

    def _enforce_group_quota(self, path: Path, value_bytes: int) -> None:
        """Reject a write that would exceed the per-group disk quota."""
        total = value_bytes
        keys = 1
        for file in self._dir.rglob("*"):
            if file == path or not file.is_file():
                continue
            keys += 1
            total += file.stat().st_size
        if keys > STORE_MAX_KEYS:
            raise HomeAssistantError(
                f"store: too many keys ({keys} > {STORE_MAX_KEYS}) for "
                f"group {self.group!r}"
            )
        if total > STORE_MAX_TOTAL_BYTES:
            raise HomeAssistantError(
                f"store: group {self.group!r} over quota ({total} > "
                f"{STORE_MAX_TOTAL_BYTES} bytes)"
            )

    async def async_remove(self, key: str) -> None:
        """Drop the group's data for ``key``, but never the host's own file."""
        await self.hass.async_add_executor_job(
            self._remove_sync, key, self._path_for(key)
        )

    def _remove_sync(self, key: str, path: Path) -> None:
        if os.path.isfile(self.hass.config.path(STORAGE_DIR, key)):
            # An empty file loads as missing and stops the original from coming back.
            os.makedirs(path.parent, exist_ok=True)
            write_utf8_file_atomic(str(path), "{}", True)
        else:
            path.unlink(missing_ok=True)


__all__ = [
    "STORE_MAX_KEYS",
    "STORE_MAX_KEY_LENGTH",
    "STORE_MAX_TOTAL_BYTES",
    "STORE_MAX_VALUE_BYTES",
    "SandboxStoreServer",
    "validate_key",
]
