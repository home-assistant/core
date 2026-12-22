"""Allow users to set and activate scenes."""

from functools import partial
import importlib
import logging
from typing import Any, Final

import probatio

from homeassistant.config import SCENE_CONFIG_PATH
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PLATFORM
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.config_editor import ACTION_DELETE, IdBasedConfigEditor
from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.typing import ConfigType

from .const import (
    DATA_COMPONENT,
    DOMAIN,
    SceneEntityStateAttribute,
    SceneService,
    SceneServiceArgument,
)
from .entity import BaseScene, Scene
from .services import async_setup_services

STATES: Final = "states"

_DEPRECATED_ATTR_TRANSITION = DeprecatedConstantEnum(
    SceneServiceArgument.TRANSITION, "2028.2.0"
)
_DEPRECATED_SERVICE_TURN_ON = DeprecatedConstantEnum(SceneService.TURN_ON, "2028.2.0")


def _hass_domain_validator(config: dict[str, Any]) -> dict[str, Any]:
    """Validate platform in config for homeassistant domain."""
    if CONF_PLATFORM not in config:
        config = {CONF_PLATFORM: HOMEASSISTANT_DOMAIN, STATES: config}

    return config


def _platform_validator(config: dict[str, Any]) -> dict[str, Any]:
    """Validate it is a valid  platform."""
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


__all__ = [
    "ATTR_TRANSITION",
    "DOMAIN",
    "PLATFORM_SCHEMA",
    "SERVICE_TURN_ON",
    "STATES",
    "BaseScene",
    "Scene",
    "SceneEntityStateAttribute",
    "SceneService",
    "SceneServiceArgument",
    "async_get_config_editor",
]

# mypy: disallow-any-generics


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the scenes."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[BaseScene](
        logging.getLogger(__name__), DOMAIN, hass
    )

    await component.async_setup(config)
    # Ensure Home Assistant platform always loaded.
    hass.async_create_task(
        component.async_setup_platform(
            HOMEASSISTANT_DOMAIN, {"platform": HOMEASSISTANT_DOMAIN, STATES: []}
        ),
        eager_start=True,
    )
    async_setup_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a config entry."""
    if not await hass.data[DATA_COMPONENT].async_setup_entry(entry):
        raise ConfigEntryError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="platform_setup_failed",
            translation_placeholders={"platform": entry.domain, "domain": DOMAIN},
        )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.data[DATA_COMPONENT].async_unload_entry(entry)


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
            await hass.services.async_call(DOMAIN, SceneService.RELOAD)
            return

        ent_reg = er.async_get(hass)

        entity_id = ent_reg.async_get_entity_id(
            DOMAIN, HOMEASSISTANT_DOMAIN, config_key
        )

        if entity_id is None:
            return

        ent_reg.async_remove(entity_id)

    return IdBasedConfigEditor(
        hass,
        SCENE_CONFIG_PATH,
        key_schema=cv.string,
        async_validate=_async_validate_config_item,
        post_write_hook=hook,
        key_order=("name", "entities"),
    )


__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
