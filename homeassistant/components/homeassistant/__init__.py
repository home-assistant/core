"""Integration providing core pieces of infrastructure."""

import asyncio
from collections.abc import Callable, Coroutine
from functools import partial
import logging
import struct
from typing import Any

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, RESTART_EXIT_CODE, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import discovery, issue_registry as ir
from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.issue_registry import IssueSeverity
from homeassistant.helpers.signal import KEY_HA_STOP
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.system_info import async_get_system_info
from homeassistant.helpers.typing import ConfigType

# The scene integration will do a late import of scene
# so we want to make sure its loaded with the component
# so its already in memory when its imported so the import
# does not do blocking I/O in the event loop.
from . import scene as scene_pre_import  # noqa: F401
from .const import (
    _DEPRECATED_SERVICE_HOMEASSISTANT_RESTART as _DEPRECATED_SERVICE_HOMEASSISTANT_RESTART,
    _DEPRECATED_SERVICE_HOMEASSISTANT_STOP as _DEPRECATED_SERVICE_HOMEASSISTANT_STOP,
    DATA_EXPOSED_ENTITIES,
    DATA_STOP_HANDLER,
    DOMAIN,
    HomeAssistantService,
    HomeAssistantServiceArgument,
)
from .exposed_entities import ExposedEntities, async_should_expose
from .services import async_setup_services

_DEPRECATED_SERVICE_CHECK_CONFIG = DeprecatedConstantEnum(
    HomeAssistantService.CHECK_CONFIG, "2028.2.0"
)
_DEPRECATED_SERVICE_RELOAD_ALL = DeprecatedConstantEnum(
    HomeAssistantService.RELOAD_ALL, "2028.2.0"
)
_DEPRECATED_SERVICE_RELOAD_CONFIG_ENTRY = DeprecatedConstantEnum(
    HomeAssistantService.RELOAD_CONFIG_ENTRY, "2028.2.0"
)
_DEPRECATED_SERVICE_RELOAD_CORE_CONFIG = DeprecatedConstantEnum(
    HomeAssistantService.RELOAD_CORE_CONFIG, "2028.2.0"
)
_DEPRECATED_SERVICE_RELOAD_CUSTOM_TEMPLATES = DeprecatedConstantEnum(
    HomeAssistantService.RELOAD_CUSTOM_TEMPLATES, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_LOCATION = DeprecatedConstantEnum(
    HomeAssistantService.SET_LOCATION, "2028.2.0"
)
_DEPRECATED_SERVICE_UPDATE_ENTITY = DeprecatedConstantEnum(
    HomeAssistantService.UPDATE_ENTITY, "2028.2.0"
)

DEPRECATION_URL = (
    "https://www.home-assistant.io/blog/2025/05/22/"
    "deprecating-core-and-supervised-installation-methods-and-32-bit-systems/"
)

_LOGGER = logging.getLogger(__name__)

# Storage of the removed almond integration, which created an admin system user
LEGACY_ALMOND_STORAGE_KEY = "almond"
LEGACY_ALMOND_STORAGE_VERSION = 1

__all__ = [
    "DOMAIN",
    "SERVICE_CHECK_CONFIG",
    "SERVICE_HOMEASSISTANT_RESTART",
    "SERVICE_HOMEASSISTANT_STOP",
    "SERVICE_RELOAD_ALL",
    "SERVICE_RELOAD_CONFIG_ENTRY",
    "SERVICE_RELOAD_CORE_CONFIG",
    "SERVICE_RELOAD_CUSTOM_TEMPLATES",
    "SERVICE_SET_LOCATION",
    "SERVICE_UPDATE_ENTITY",
    "HomeAssistantService",
    "HomeAssistantServiceArgument",
    "async_set_stop_handler",
    "async_should_expose",
]


def _is_32_bit() -> bool:
    size = struct.calcsize("P")
    return size * 8 == 32


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up general services related to Home Assistant."""

    async_setup_services(hass)

    exposed_entities = ExposedEntities(hass)
    await exposed_entities.async_initialize()
    hass.data[DATA_EXPOSED_ENTITIES] = exposed_entities
    async_set_stop_handler(hass)

    async def _async_check_installation(event: Event) -> None:
        """Handle installation-specific setup after startup."""
        info = await async_get_system_info(hass)

        installation_type = info["installation_type"].removeprefix("Home Assistant ")
        if installation_type in {"Core", "Container"}:
            deprecated_method = installation_type == "Core"
            bit32 = _is_32_bit()
            if installation_type == "Container" and not bit32:
                await discovery.async_load_platform(
                    hass, Platform.UPDATE, DOMAIN, {}, config
                )
            arch = info["arch"]
            if bit32 and installation_type == "Container":
                arch = info.get("container_arch", arch)
                ir.async_create_issue(
                    hass,
                    DOMAIN,
                    "deprecated_container",
                    learn_more_url=DEPRECATION_URL,
                    is_fixable=False,
                    severity=IssueSeverity.WARNING,
                    translation_key="deprecated_container",
                    translation_placeholders={"arch": arch},
                )
            deprecated_architecture = bit32 and installation_type != "Container"
            if deprecated_method or deprecated_architecture:
                issue_id = "deprecated"
                if deprecated_method:
                    issue_id += "_method"
                if deprecated_architecture:
                    issue_id += "_architecture"
                ir.async_create_issue(
                    hass,
                    DOMAIN,
                    issue_id,
                    learn_more_url=DEPRECATION_URL,
                    is_fixable=False,
                    severity=IssueSeverity.WARNING,
                    translation_key=issue_id,
                    translation_placeholders={
                        "installation_type": installation_type,
                        "arch": arch,
                    },
                )
        if not info["docker"] and not info["virtualenv"]:
            ir.async_create_issue(
                hass,
                DOMAIN,
                "unsupported_local_deps",
                breaks_in_ha_version="2026.11.0",
                learn_more_url=DEPRECATION_URL,
                is_fixable=False,
                severity=IssueSeverity.WARNING,
                translation_key="unsupported_local_deps",
            )

    # Determine the installation method after Home Assistant has started
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _async_check_installation)

    async_at_started(hass, _async_remove_legacy_almond_user_and_data)

    return True


async def _async_remove_legacy_almond_user_and_data(hass: HomeAssistant) -> None:
    """Remove the system user left behind by the removed almond integration."""
    store = Store[dict[str, Any]](
        hass, LEGACY_ALMOND_STORAGE_VERSION, LEGACY_ALMOND_STORAGE_KEY, owner=DOMAIN
    )
    if (data := await store.async_load()) is None:
        return

    if (user_id := data.get("almond_user")) and (
        user := await hass.auth.async_get_user(user_id)
    ):
        _LOGGER.debug("Removing system user %s of legacy almond integration", user.id)
        await hass.auth.async_remove_user(user)

    await store.async_remove()


async def _async_stop(hass: HomeAssistant, restart: bool) -> None:
    """Stop home assistant."""
    exit_code = RESTART_EXIT_CODE if restart else 0
    # Track trask in hass.data. No need to cleanup, we're stopping.
    hass.data[KEY_HA_STOP] = asyncio.create_task(hass.async_stop(exit_code))


@callback
def async_set_stop_handler(
    hass: HomeAssistant,
    stop_handler: Callable[[HomeAssistant, bool], Coroutine[Any, Any, None]]
    | None = None,
) -> None:
    """Set function which is called by the stop and restart services.

    If stop handler is omitted it will restore the default stop handler.
    """
    hass.data[DATA_STOP_HANDLER] = _async_stop if stop_handler is None else stop_handler


__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
