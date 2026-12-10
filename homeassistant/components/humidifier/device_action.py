"""Provides device actions for Humidifier."""

from typing import Any

import probatio

from homeassistant.components.device_automation import (
    async_get_entity_registry_entry_or_raise,
    async_validate_entity_schema,
    toggle_entity,
)
from homeassistant.const import (
    ATTR_MODE,
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_ENTITY_ID,
    CONF_TYPE,
    TargetKey,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.entity import get_capability, get_supported_features
from homeassistant.helpers.typing import ConfigType, TemplateVarsType, VolDictType

from .const import (
    DOMAIN,
    HumidifierEntityCapabilityAttribute,
    HumidifierEntityFeature,
    HumidifierService,
    HumidifierServiceArgument,
)

# mypy: disallow-any-generics

CONF_HUMIDITY = "humidity"

SET_HUMIDITY_SCHEMA = cv.DEVICE_ACTION_BASE_SCHEMA.extend(
    {
        probatio.Required(CONF_TYPE): "set_humidity",
        probatio.Required(CONF_ENTITY_ID): cv.entity_id_or_uuid,
        probatio.Required(CONF_HUMIDITY): probatio.Coerce(int),
    }
)

SET_MODE_SCHEMA = cv.DEVICE_ACTION_BASE_SCHEMA.extend(
    {
        probatio.Required(CONF_TYPE): "set_mode",
        probatio.Required(CONF_ENTITY_ID): cv.entity_id_or_uuid,
        probatio.Required(ATTR_MODE): cv.string,
    }
)

ONOFF_SCHEMA = toggle_entity.ACTION_SCHEMA.extend(
    {probatio.Required(CONF_DOMAIN): DOMAIN}
)

_ACTION_SCHEMA = probatio.TaggedUnion(
    CONF_TYPE,
    {
        "set_humidity": SET_HUMIDITY_SCHEMA,
        "set_mode": SET_MODE_SCHEMA,
        "toggle": ONOFF_SCHEMA,
        "turn_off": ONOFF_SCHEMA,
        "turn_on": ONOFF_SCHEMA,
    },
)


async def async_validate_action_config(
    hass: HomeAssistant, config: ConfigType
) -> ConfigType:
    """Validate config."""
    return async_validate_entity_schema(hass, config, _ACTION_SCHEMA)


async def async_get_actions(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, str]]:
    """List device actions for Humidifier devices."""
    registry = er.async_get(hass)
    actions = await toggle_entity.async_get_actions(hass, device_id, DOMAIN)

    # Get all the integrations entities for this device
    for entry in er.async_entries_for_device(registry, device_id):
        if entry.domain != DOMAIN:
            continue

        supported_features = get_supported_features(hass, entry.entity_id)

        base_action = {
            CONF_DEVICE_ID: device_id,
            CONF_DOMAIN: DOMAIN,
            CONF_ENTITY_ID: entry.id,
        }
        actions.append({**base_action, CONF_TYPE: "set_humidity"})

        if supported_features & HumidifierEntityFeature.MODES:
            actions.append({**base_action, CONF_TYPE: "set_mode"})

    return actions


async def async_call_action_from_config(
    hass: HomeAssistant,
    config: ConfigType,
    variables: TemplateVarsType,
    context: Context | None,
) -> None:
    """Execute a device action."""
    service_data: dict[str, Any] = {TargetKey.ENTITY_ID: config[CONF_ENTITY_ID]}

    if config[CONF_TYPE] == "set_humidity":
        service = HumidifierService.SET_HUMIDITY
        service_data[HumidifierServiceArgument.HUMIDITY] = config[CONF_HUMIDITY]
    elif config[CONF_TYPE] == "set_mode":
        service = HumidifierService.SET_MODE
        service_data[HumidifierServiceArgument.MODE] = config[ATTR_MODE]
    else:
        await toggle_entity.async_call_action_from_config(
            hass, config, variables, context, DOMAIN
        )
        return

    await hass.services.async_call(
        DOMAIN, service, service_data, blocking=True, context=context
    )


async def async_get_action_capabilities(
    hass: HomeAssistant, config: ConfigType
) -> dict[str, probatio.Schema]:
    """List action capabilities."""
    action_type = config[CONF_TYPE]

    fields: VolDictType = {}

    if action_type == "set_humidity":
        fields[probatio.Required(CONF_HUMIDITY)] = probatio.Coerce(int)
    elif action_type == "set_mode":
        try:
            entry = async_get_entity_registry_entry_or_raise(
                hass, config[CONF_ENTITY_ID]
            )
            available_modes = (
                get_capability(
                    hass,
                    entry.entity_id,
                    HumidifierEntityCapabilityAttribute.AVAILABLE_MODES,
                )
                or []
            )
        except HomeAssistantError:
            available_modes = []
        fields[probatio.Required(ATTR_MODE)] = probatio.In(available_modes)
    else:
        return {}

    return {"extra_fields": probatio.Schema(fields)}
