"""Provide the functionality to group entities."""

from functools import partial
import logging
from typing import Any

import probatio

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ENTITIES, CONF_ICON, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.group import (
    expand_entity_ids as _expand_entity_ids,
    get_entity_ids as _get_entity_ids,
    get_group_entities,
)
from homeassistant.helpers.typing import ConfigType

#
# Below we ensure the config_flow is imported so it does not need the import
# executor later.
#
# Since group is pre-imported, the loader will not get a chance to pre-import
# the config flow as there is no run time import of the group component in the
# executor.
#
from . import config_flow as config_flow_pre_import  # noqa: F401
from .const import (
    _DEPRECATED_SERVICE_REMOVE as _DEPRECATED_SERVICE_REMOVE,
    _DEPRECATED_SERVICE_SET as _DEPRECATED_SERVICE_SET,
    CONF_ALL,
    CONF_HIDE_MEMBERS,
    CONF_IGNORE_NON_NUMERIC,
    DATA_COMPONENT,
    DOMAIN,
    REG_KEY,
    GroupEntityStateAttribute,
    GroupService,
    GroupServiceArgument,
)
from .entity import Group
from .registry import async_setup as async_setup_registry
from .services import async_process_config, async_setup_services

_DEPRECATED_SERVICE_RELOAD = DeprecatedConstantEnum(GroupService.RELOAD, "2028.2.0")

_LOGGER = logging.getLogger(__name__)

__all__ = [
    "DOMAIN",
    "SERVICE_RELOAD",
    "SERVICE_REMOVE",
    "SERVICE_SET",
    "Group",
    "GroupEntityStateAttribute",
    "GroupService",
    "GroupServiceArgument",
    "expand_entity_ids",
    "get_entity_ids",
    "groups_with_entity",
]


def _conf_preprocess(value: Any) -> dict[str, Any]:
    """Preprocess alternative configuration formats."""
    if not isinstance(value, dict):
        return {CONF_ENTITIES: value}

    return value


GROUP_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Optional(CONF_ENTITIES): probatio.Any(cv.entity_ids, None),
            CONF_NAME: cv.string,
            CONF_ICON: cv.icon,
            CONF_ALL: cv.boolean,
        }
    )
)

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {cv.match_all: probatio.All(_conf_preprocess, GROUP_SCHEMA)}
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


def is_on(hass: HomeAssistant, entity_id: str) -> bool:
    """Test if the group state is in its ON-state."""
    if REG_KEY not in hass.data:
        # Integration not setup yet, it cannot be on
        return False

    if (state := hass.states.get(entity_id)) is not None:
        return state.state in hass.data[REG_KEY].on_off_mapping

    return False


# expand_entity_ids and get_entity_ids are for backwards compatibility only
expand_entity_ids = _expand_entity_ids
get_entity_ids = _get_entity_ids


def groups_with_entity(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Get all groups that contain this entity.

    Async friendly.
    """
    groups: list[str] = []

    if DOMAIN in hass.data:
        groups.extend(
            group.entity_id
            for group in hass.data[DATA_COMPONENT].entities
            if entity_id in group.tracking
        )

    groups.extend(
        group_entity_id
        for group_entity_id, entity in get_group_entities(hass).items()
        if entity.group is not None
        and entity_id in entity.group.member_entity_ids
        and group_entity_id not in groups
    )

    # Config entry groups whose platform does not (yet) register in
    # the group entities registry of the group helper.
    entity_registry = er.async_get(hass)
    for entry in hass.config_entries.async_entries(DOMAIN):
        members = [
            er.async_resolve_entity_id(entity_registry, member) or member
            for member in entry.options[CONF_ENTITIES]
        ]
        if entity_id not in members:
            continue
        groups.extend(
            registry_entry.entity_id
            for registry_entry in er.async_entries_for_config_entry(
                entity_registry, entry.entry_id
            )
            if registry_entry.entity_id not in groups
        )

    return groups


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a config entry."""
    await hass.config_entries.async_forward_entry_setups(
        entry, (entry.options["group_type"],)
    )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, (entry.options["group_type"],)
    )


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Migrate an old config entry."""
    if entry.version == 1 and entry.minor_version < 2:
        options = dict(entry.options)
        # Sensor groups without the option used to ignore non-numeric members
        if options["group_type"] == "sensor":
            options.setdefault(CONF_IGNORE_NON_NUMERIC, True)
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove a config entry."""
    # Unhide the group members
    registry = er.async_get(hass)

    if not entry.options[CONF_HIDE_MEMBERS]:
        return

    for member in entry.options[CONF_ENTITIES]:
        if not (entity_id := er.async_resolve_entity_id(registry, member)):
            continue
        if (entity_entry := registry.async_get(entity_id)) is None:
            continue
        if entity_entry.hidden_by != er.RegistryEntryHider.INTEGRATION:
            continue

        registry.async_update_entity(entity_id, hidden_by=None)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up all groups found defined in the configuration."""
    await async_setup_registry(hass)

    await async_process_config(hass, config)

    async_setup_services(hass)

    return True


__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
