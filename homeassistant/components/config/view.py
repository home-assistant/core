"""HTTP endpoints for editing YAML configuration."""

from http import HTTPStatus
from typing import Any

from aiohttp import web
import probatio

from homeassistant.components.http import HomeAssistantView, require_admin
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.config_editor import ConfigEditor, InvalidConfigKey
from homeassistant.helpers.validation_errors import validation_errors_as_dicts


class EditConfigView(HomeAssistantView):
    """Expose an integration's config editor over HTTP."""

    def __init__(
        self,
        component: str,
        editor: ConfigEditor[Any],
        *,
        structured_errors: bool = False,
    ) -> None:
        """Initialize a config view."""
        self.url = f"/api/config/{component}/config/{{config_key}}"
        self.name = f"api:config:{component}:config"
        self.editor = editor
        self.structured_errors = structured_errors

    @require_admin
    async def get(self, request: web.Request, config_key: str) -> web.Response:
        """Fetch a stored configuration item."""
        if (value := await self.editor.async_get(config_key)) is None:
            return self.json_message("Resource not found", HTTPStatus.NOT_FOUND)

        return self.json(value)

    @require_admin
    async def post(self, request: web.Request, config_key: str) -> web.Response:
        """Validate and save a configuration item."""
        try:
            data = await request.json()
        except ValueError:
            return self.json_message("Invalid JSON specified", HTTPStatus.BAD_REQUEST)

        try:
            await self.editor.async_save(config_key, data)
        except InvalidConfigKey as err:
            return self.json_message(f"Key malformed: {err}", HTTPStatus.BAD_REQUEST)
        except (probatio.Invalid, HomeAssistantError) as err:
            result: dict[str, Any] = {"message": f"Message malformed: {err}"}
            if self.structured_errors:
                result["errors"] = validation_errors_as_dicts(err)
            return self.json(result, HTTPStatus.BAD_REQUEST)

        return self.json({"result": "ok"})

    @require_admin
    async def delete(self, request: web.Request, config_key: str) -> web.Response:
        """Remove an entry."""
        if await self.editor.async_delete(config_key) is None:
            return self.json_message("Resource not found", HTTPStatus.BAD_REQUEST)

        return self.json({"result": "ok"})
