"""Component to configure Home Assistant via an API."""

import asyncio
from collections.abc import Callable, Coroutine
from http import HTTPStatus
import os
from typing import Any, cast, override

from aiohttp import web
import probatio

from homeassistant.components.http import KEY_HASS, HomeAssistantView, require_admin
from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.validation_errors import validation_errors_as_dicts
from homeassistant.util.file import write_utf8_file_atomic
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.yaml import dump, load_yaml
from homeassistant.util.yaml.loader import JSON_TYPE

from .const import ACTION_CREATE_UPDATE, ACTION_DELETE

# The views which other integrations can edit configs with, by component
DATA_EDIT_CONFIG_VIEWS: HassKey[dict[str, BaseEditConfigView[Any]]] = HassKey(
    "config_edit_config_views"
)


class BaseEditConfigView[_DataT: (dict[str, dict[str, Any]], list[dict[str, Any]])](
    HomeAssistantView
):
    """Configure a Group endpoint."""

    # Whether a validation error response lists all errors with their paths.
    # The paths must be paths in the posted config.
    structured_errors = False

    def __init__(
        self,
        component: str,
        config_type: str,
        path: str,
        key_schema: Callable[[Any], str],
        *,
        post_write_hook: Callable[[str, str], Coroutine[Any, Any, None]] | None = None,
        data_schema: Callable[[dict[str, Any]], Any] | None = None,
        data_validator: Callable[
            [HomeAssistant, str, dict[str, Any]],
            Coroutine[Any, Any, dict[str, Any] | None],
        ]
        | None = None,
    ) -> None:
        """Initialize a config view."""
        self.url = f"/api/config/{component}/{config_type}/{{config_key}}"
        self.name = f"api:config:{component}:{config_type}"
        self.path = path
        self.key_schema = key_schema
        self.data_schema = data_schema
        self.post_write_hook = post_write_hook
        self.data_validator = data_validator
        self.mutation_lock = asyncio.Lock()
        if (self.data_schema is None and self.data_validator is None) or (
            self.data_schema is not None and self.data_validator is not None
        ):
            raise ValueError(
                "Must specify exactly one of data_schema or data_validator"
            )

    def _empty_config(self) -> _DataT:
        """Empty config if file not found."""
        raise NotImplementedError

    def _get_value(
        self, hass: HomeAssistant, data: _DataT, config_key: str
    ) -> dict[str, Any] | None:
        """Get value."""
        raise NotImplementedError

    def _write_value(
        self,
        hass: HomeAssistant,
        data: _DataT,
        config_key: str,
        new_value: dict[str, Any],
    ) -> None:
        """Set value."""
        raise NotImplementedError

    def _delete_value(
        self, hass: HomeAssistant, data: _DataT, config_key: str
    ) -> dict[str, Any] | None:
        """Delete value."""
        raise NotImplementedError

    @require_admin
    async def get(self, request: web.Request, config_key: str) -> web.Response:
        """Fetch device specific config."""
        value = await self.async_get_config(request.app[KEY_HASS], config_key)

        if value is None:
            return self.json_message("Resource not found", HTTPStatus.NOT_FOUND)

        return self.json(value)

    @require_admin
    async def post(self, request: web.Request, config_key: str) -> web.Response:
        """Validate config and return results."""
        try:
            data = await request.json()
        except ValueError:
            return self.json_message("Invalid JSON specified", HTTPStatus.BAD_REQUEST)

        try:
            self.key_schema(config_key)
        except probatio.Invalid as err:
            return self.json_message(f"Key malformed: {err}", HTTPStatus.BAD_REQUEST)

        hass = request.app[KEY_HASS]

        try:
            await self._async_validate(hass, config_key, data)
        except (probatio.Invalid, HomeAssistantError) as err:
            result: dict[str, Any] = {"message": f"Message malformed: {err}"}
            if self.structured_errors:
                result["errors"] = validation_errors_as_dicts(err)
            return self.json(result, HTTPStatus.BAD_REQUEST)

        await self._async_write(hass, config_key, data)

        if self.post_write_hook is not None:
            hass.async_create_task(
                self.post_write_hook(ACTION_CREATE_UPDATE, config_key)
            )

        return self.json({"result": "ok"})

    @require_admin
    async def delete(self, request: web.Request, config_key: str) -> web.Response:
        """Remove an entry."""
        hass = request.app[KEY_HASS]
        if await self._async_delete(hass, config_key) is None:
            return self.json_message("Resource not found", HTTPStatus.BAD_REQUEST)

        if self.post_write_hook is not None:
            hass.async_create_task(self.post_write_hook(ACTION_DELETE, config_key))

        return self.json({"result": "ok"})

    async def async_get_config(
        self, hass: HomeAssistant, config_key: str
    ) -> dict[str, Any] | None:
        """Return the stored config of config_key, None if it is not stored."""
        async with self.mutation_lock:
            current = await self.read_config(hass)
            return self._get_value(hass, current, config_key)

    async def async_save_config(
        self, hass: HomeAssistant, config_key: str, data: dict[str, Any]
    ) -> None:
        """Validate and store a config, and wait for the post write hook.

        Raises probatio.Invalid or HomeAssistantError if the key or the config
        is not valid.
        """
        self.key_schema(config_key)
        await self._async_validate(hass, config_key, data)
        await self._async_write(hass, config_key, data)
        if self.post_write_hook is not None:
            await self.post_write_hook(ACTION_CREATE_UPDATE, config_key)

    async def async_delete_config(
        self, hass: HomeAssistant, config_key: str
    ) -> dict[str, Any] | None:
        """Delete a stored config, and wait for the post write hook.

        Returns the deleted config, None if it was not stored.
        """
        if (value := await self._async_delete(hass, config_key)) is None:
            return None
        if self.post_write_hook is not None:
            await self.post_write_hook(ACTION_DELETE, config_key)
        return value

    async def _async_validate(
        self, hass: HomeAssistant, config_key: str, data: dict[str, Any]
    ) -> None:
        """Validate a config."""
        # We just validate, we don't store that data because
        # we don't want to store the defaults.
        if self.data_validator:
            await self.data_validator(hass, config_key, data)
        else:
            # We either have a data_schema or a data_validator, ignore mypy
            self.data_schema(data)  # type: ignore[misc]

    async def _async_write(
        self, hass: HomeAssistant, config_key: str, data: dict[str, Any]
    ) -> None:
        """Store a config."""
        path = hass.config.path(self.path)

        async with self.mutation_lock:
            current = await self.read_config(hass)
            self._write_value(hass, current, config_key, data)

            await hass.async_add_executor_job(_write, path, current)

    async def _async_delete(
        self, hass: HomeAssistant, config_key: str
    ) -> dict[str, Any] | None:
        """Delete a stored config and return it, None if it was not stored."""
        async with self.mutation_lock:
            current = await self.read_config(hass)
            value = self._get_value(hass, current, config_key)
            path = hass.config.path(self.path)

            if value is None:
                return None

            self._delete_value(hass, current, config_key)
            await hass.async_add_executor_job(_write, path, current)

        return value

    async def read_config(self, hass: HomeAssistant) -> _DataT:
        """Read the config."""
        current = await hass.async_add_executor_job(_read, hass.config.path(self.path))
        if not current:
            current = self._empty_config()
        return cast(_DataT, current)


class EditKeyBasedConfigView(BaseEditConfigView[dict[str, dict[str, Any]]]):
    """Configure a list of entries."""

    @override
    def _empty_config(self) -> dict[str, Any]:
        """Return an empty config."""
        return {}

    @override
    def _get_value(
        self, hass: HomeAssistant, data: dict[str, dict[str, Any]], config_key: str
    ) -> dict[str, Any] | None:
        """Get value."""
        return data.get(config_key)

    @override
    def _write_value(
        self,
        hass: HomeAssistant,
        data: dict[str, dict[str, Any]],
        config_key: str,
        new_value: dict[str, Any],
    ) -> None:
        """Set value."""
        data.setdefault(config_key, {}).update(new_value)

    @override
    def _delete_value(
        self, hass: HomeAssistant, data: dict[str, dict[str, Any]], config_key: str
    ) -> dict[str, Any]:
        """Delete value."""
        return data.pop(config_key)


class EditIdBasedConfigView(BaseEditConfigView[list[dict[str, Any]]]):
    """Configure key based config entries."""

    @override
    def _empty_config(self) -> list[Any]:
        """Return an empty config."""
        return []

    @override
    def _get_value(
        self, hass: HomeAssistant, data: list[dict[str, Any]], config_key: str
    ) -> dict[str, Any] | None:
        """Get value."""
        return next((val for val in data if val.get(CONF_ID) == config_key), None)

    @override
    def _write_value(
        self,
        hass: HomeAssistant,
        data: list[dict[str, Any]],
        config_key: str,
        new_value: dict[str, Any],
    ) -> None:
        """Set value."""
        if (value := self._get_value(hass, data, config_key)) is None:
            value = {CONF_ID: config_key}
            data.append(value)

        value.update(new_value)

    @override
    def _delete_value(
        self, hass: HomeAssistant, data: list[dict[str, Any]], config_key: str
    ) -> None:
        """Delete value."""
        index = next(
            idx for idx, val in enumerate(data) if val.get(CONF_ID) == config_key
        )
        data.pop(index)


def _read(path: str) -> JSON_TYPE | None:
    """Read YAML helper."""
    if not os.path.isfile(path):
        return None

    return load_yaml(path)


def _write(path: str, data: dict | list) -> None:
    """Write YAML helper."""
    # Do it before opening file. If dump causes error it will now not
    # truncate the file.
    contents = dump(data)
    write_utf8_file_atomic(path, contents)
