"""Configuration for the scene integration."""

import importlib
from typing import Any

import probatio

from homeassistant.config import SCENE_CONFIG_PATH
from homeassistant.const import CONF_PLATFORM
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.config_editor import ACTION_DELETE, IdBasedConfigEditor
from homeassistant.helpers.singleton import singleton

from .const import DATA_COMPONENT, DOMAIN, STATES, SceneService


def _hass_domain_validator(config: dict[str, Any]) -> dict[str, Any]:
    """Validate platform in config for homeassistant domain."""
    if CONF_PLATFORM not in config:
        config = {CONF_PLATFORM: HOMEASSISTANT_DOMAIN, STATES: config}

    return config


def _platform_validator(config: dict[str, Any]) -> dict[str, Any]:
    """Validate the scene platform configuration."""
    platform_name = config[CONF_PLATFORM]
    try:
        platform = importlib.import_module(
            f"homeassistant.components.{platform_name}.scene"
        )
    except ImportError:
        raise probatio.Invalid("Invalid platform specified") from None

    if not hasattr(platform, "PLATFORM_SCHEMA"):
        return config

    return platform.PLATFORM_SCHEMA(config)  # type: ignore[no-any-return]


PLATFORM_SCHEMA = probatio.Schema(
    probatio.All(
        _hass_domain_validator,
        probatio.Schema(
            {probatio.Required(CONF_PLATFORM): str}, extra=probatio.ALLOW_EXTRA
        ),
        _platform_validator,
    ),
    extra=probatio.ALLOW_EXTRA,
)

# The platform schema wraps anything without a platform key in a platform
# config, so it also accepts a platform config and a list of scenes.
_SCENE_SCHEMA = probatio.All(
    probatio.Schema(
        {probatio.Forbidden(CONF_PLATFORM): object}, extra=probatio.ALLOW_EXTRA
    ),
    PLATFORM_SCHEMA,
)


async def _async_validate_config_item(
    hass: HomeAssistant, config_key: str, config: dict[str, Any]
) -> None:
    """Validate a single scene before saving it."""
    _SCENE_SCHEMA(config)


@singleton("scene_config_editor")
@callback
def async_get_config_editor(hass: HomeAssistant) -> IdBasedConfigEditor:
    """Return the editor for scenes.yaml."""

    async def hook(action: str, config_key: str) -> None:
        """Reload or remove scenes."""
        if action != ACTION_DELETE:
            await hass.services.async_call(DOMAIN, SceneService.RELOAD, blocking=True)
            return

        ent_reg = er.async_get(hass)

        entity_id = ent_reg.async_get_entity_id(
            DOMAIN, HOMEASSISTANT_DOMAIN, config_key
        )

        if entity_id is None:
            return

        # The integration can be not set up while the registry has the entity
        entity = (
            component.get_entity(entity_id)
            if (component := hass.data.get(DATA_COMPONENT))
            else None
        )
        ent_reg.async_remove(entity_id)
        if entity is not None:
            # The registry only starts the removal of the entity
            await entity.async_remove()

    return IdBasedConfigEditor(
        hass,
        SCENE_CONFIG_PATH,
        key_schema=cv.string,
        async_validate=_async_validate_config_item,
        post_write_hook=hook,
        key_order=("name", "entities"),
    )
