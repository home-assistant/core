"""Provide configuration end points for scripts."""

from typing import Any, override

from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN, ScriptService
from homeassistant.components.script.config import async_validate_config_item  # pylint: disable=home-assistant-component-root-import
from homeassistant.config import SCRIPT_CONFIG_PATH
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .const import ACTION_DELETE
from .view import DATA_EDIT_CONFIG_VIEWS, EditKeyBasedConfigView


@callback
def async_setup(hass: HomeAssistant) -> bool:
    """Set up the script config API."""

    async def hook(action: str, config_key: str) -> None:
        """post_write_hook for Config View that reloads scripts."""
        if action != ACTION_DELETE:
            await hass.services.async_call(
                SCRIPT_DOMAIN, ScriptService.RELOAD, blocking=True
            )
            return

        ent_reg = er.async_get(hass)

        entity_id = ent_reg.async_get_entity_id(
            SCRIPT_DOMAIN, SCRIPT_DOMAIN, config_key
        )

        if entity_id is None:
            return

        ent_reg.async_remove(entity_id)

    view = EditScriptConfigView(
        SCRIPT_DOMAIN,
        "config",
        SCRIPT_CONFIG_PATH,
        cv.slug,
        post_write_hook=hook,
        data_validator=async_validate_config_item,
    )
    hass.http.register_view(view)
    hass.data.setdefault(DATA_EDIT_CONFIG_VIEWS, {})[SCRIPT_DOMAIN] = view
    return True


class EditScriptConfigView(EditKeyBasedConfigView):
    """Edit script config."""

    structured_errors = True

    @override
    def _write_value(
        self,
        hass: HomeAssistant,
        data: dict[str, dict[str, Any]],
        config_key: str,
        new_value: dict[str, Any],
    ) -> None:
        """Set value."""
        data[config_key] = new_value
