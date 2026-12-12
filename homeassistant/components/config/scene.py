"""Provide configuration end points for Scenes."""

from typing import Any, override
import uuid

import probatio

from homeassistant.components.scene import (
    DOMAIN as SCENE_DOMAIN,
    PLATFORM_SCHEMA as SCENE_PLATFORM_SCHEMA,
    SceneService,
)
from homeassistant.config import SCENE_CONFIG_PATH
from homeassistant.const import CONF_ID, CONF_PLATFORM
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .const import ACTION_DELETE
from .view import DATA_EDIT_CONFIG_VIEWS, EditIdBasedConfigView

# The platform schema wraps anything without a platform key in a platform
# config, so it also accepts a platform config and a list of scenes.
SCENE_SCHEMA = probatio.All(
    probatio.Schema(
        {probatio.Forbidden(CONF_PLATFORM): object}, extra=probatio.ALLOW_EXTRA
    ),
    SCENE_PLATFORM_SCHEMA,
)


@callback
def async_setup(hass: HomeAssistant) -> bool:
    """Set up the Scene config API."""

    async def hook(action: str, config_key: str) -> None:
        """post_write_hook for Config View that reloads scenes."""
        if action != ACTION_DELETE:
            await hass.services.async_call(
                SCENE_DOMAIN, SceneService.RELOAD, blocking=True
            )
            return

        ent_reg = er.async_get(hass)

        entity_id = ent_reg.async_get_entity_id(
            SCENE_DOMAIN, HOMEASSISTANT_DOMAIN, config_key
        )

        if entity_id is None:
            return

        ent_reg.async_remove(entity_id)

    view = EditSceneConfigView(
        SCENE_DOMAIN,
        "config",
        SCENE_CONFIG_PATH,
        cv.string,
        data_schema=SCENE_SCHEMA,
        post_write_hook=hook,
    )
    hass.http.register_view(view)
    hass.data.setdefault(DATA_EDIT_CONFIG_VIEWS, {})[SCENE_DOMAIN] = view
    return True


class EditSceneConfigView(EditIdBasedConfigView):
    """Edit scene config."""

    @override
    def _write_value(
        self,
        hass: HomeAssistant,
        data: list[dict[str, Any]],
        config_key: str,
        new_value: dict[str, Any],
    ) -> None:
        """Set value."""
        updated_value = {CONF_ID: config_key}
        # Iterate through some keys that we want to have ordered in the output
        for key in ("name", "entities"):
            if key in new_value:
                updated_value[key] = new_value[key]

        # We cover all current fields above, but just in case we start
        # supporting more fields in the future.
        updated_value.update(new_value)

        updated = False
        for index, cur_value in enumerate(data):
            # When people copy paste their scenes to the config file,
            # they sometimes forget to add IDs. Fix it here.
            if CONF_ID not in cur_value:
                cur_value[CONF_ID] = uuid.uuid4().hex

            elif cur_value[CONF_ID] == config_key:
                data[index] = updated_value
                updated = True

        if not updated:
            data.append(updated_value)
