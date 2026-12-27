"""Adds config flow for System Monitor."""

from collections.abc import Mapping
from typing import Any, cast, override

import probatio

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.schema_config_entry_flow import (
    SchemaCommonFlowHandler,
    SchemaConfigFlowHandler,
    SchemaFlowError,
    SchemaFlowFormStep,
    SchemaOptionsFlowHandler,
)
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.util import slugify

from . import SystemMonitorConfigEntry
from .const import CONF_PROCESS, DOMAIN
from .util import get_all_running_processes

CONF_RESOURCES = "resources"
SECTION_LEGACY = "legacy"


def remove_legacy_resources(
    handler: SchemaCommonFlowHandler, resources: list[str]
) -> None:
    """Keep only the selected resources imported from YAML."""
    hass = handler.parent_handler.hass
    entry: SystemMonitorConfigEntry = cast(
        SchemaOptionsFlowHandler, handler.parent_handler
    ).config_entry
    removed = set(handler.options.get(CONF_RESOURCES, [])) - set(resources)
    if resources:
        handler.options[CONF_RESOURCES] = resources
    else:
        handler.options.pop(CONF_RESOURCES, None)

    if not (removed_disks := [r for r in removed if r.startswith("disk_")]):
        return
    # Paths can hold underscores, so compare unique IDs instead of parsing
    kept_ids = {
        slugify(f"{sensor_type}_{mount}")
        for sensor_type in ("disk_free", "disk_use", "disk_use_percent")
        for mount in entry.runtime_data.coordinator.data.disk_mounts
    }
    # Resources that differ only in case share one entity
    kept_ids.update(slugify(resource) for resource in resources)
    entity_registry = er.async_get(hass)
    for resource in removed_disks:
        # Disks that are not mounted are only created from the resource
        if slugify(resource) not in kept_ids and (
            entity_id := entity_registry.async_get_entity_id(
                SENSOR_DOMAIN, DOMAIN, slugify(resource)
            )
        ):
            entity_registry.async_remove(entity_id)


async def validate_sensor_setup(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Validate sensor input."""
    if SECTION_LEGACY in user_input:
        entry: SystemMonitorConfigEntry = cast(
            SchemaOptionsFlowHandler, handler.parent_handler
        ).config_entry
        kept = set(user_input[SECTION_LEGACY].get(CONF_RESOURCES, []))
        removed = set(handler.options.get(CONF_RESOURCES, [])) - kept
        # The mounted disks are only known while the entry is loaded
        if entry.state is not ConfigEntryState.LOADED and any(
            resource.startswith("disk_") for resource in removed
        ):
            raise SchemaFlowError("disk_removal_not_loaded")

    # Standard behavior is to merge the result with the options.
    # In this case, we want to add a sub-item so we update the options directly.
    sensors: dict[str, list] = handler.options.setdefault(BINARY_SENSOR_DOMAIN, {})
    processes = sensors.setdefault(CONF_PROCESS, [])
    previous_processes = processes.copy()
    processes.clear()
    processes.extend(user_input[CONF_PROCESS])

    entity_registry = er.async_get(handler.parent_handler.hass)
    for process in previous_processes:
        if process not in processes and (
            entity_id := entity_registry.async_get_entity_id(
                BINARY_SENSOR_DOMAIN, DOMAIN, slugify(f"binary_process_{process}")
            )
        ):
            entity_registry.async_remove(entity_id)

    if SECTION_LEGACY in user_input:
        remove_legacy_resources(
            handler, user_input[SECTION_LEGACY].get(CONF_RESOURCES, [])
        )

    return {}


async def get_sensor_setup_schema(handler: SchemaCommonFlowHandler) -> probatio.Schema:
    """Return process sensor setup schema."""
    hass = handler.parent_handler.hass
    processes = list(await hass.async_add_executor_job(get_all_running_processes, hass))
    schema: dict[Any, Any] = {
        probatio.Required(CONF_PROCESS): SelectSelector(
            SelectSelectorConfig(
                options=processes,
                multiple=True,
                custom_value=True,
                mode=SelectSelectorMode.DROPDOWN,
                sort=True,
            )
        )
    }
    if resources := handler.options.get(CONF_RESOURCES):
        # Resources imported from YAML can only be removed
        schema[probatio.Optional(SECTION_LEGACY)] = section(
            probatio.Schema(
                {
                    probatio.Optional(CONF_RESOURCES): SelectSelector(
                        SelectSelectorConfig(
                            options=resources,
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            {"collapsed": True},
        )
    return probatio.Schema(schema)


async def get_suggested_value(handler: SchemaCommonFlowHandler) -> dict[str, Any]:
    """Return suggested values for sensor setup."""
    sensors: dict[str, list] = handler.options.get(BINARY_SENSOR_DOMAIN, {})
    processes: list[str] = sensors.get(CONF_PROCESS, [])
    suggested_values: dict[str, Any] = {CONF_PROCESS: processes}
    if resources := handler.options.get(CONF_RESOURCES):
        suggested_values[SECTION_LEGACY] = {CONF_RESOURCES: resources}
    return suggested_values


CONFIG_FLOW = {
    "user": SchemaFlowFormStep(schema=probatio.Schema({})),
}
OPTIONS_FLOW = {
    "init": SchemaFlowFormStep(
        get_sensor_setup_schema,
        suggested_values=get_suggested_value,
        validate_user_input=validate_sensor_setup,
    )
}


class SystemMonitorConfigFlowHandler(SchemaConfigFlowHandler, domain=DOMAIN):
    """Handle a config flow for System Monitor."""

    config_flow = CONFIG_FLOW
    options_flow = OPTIONS_FLOW
    options_flow_reloads = True

    VERSION = 1
    MINOR_VERSION = 3

    @callback
    @override
    def async_config_entry_title(self, options: Mapping[str, Any]) -> str:
        """Return config entry title."""
        return "System Monitor"
