"""Provides device actions for ZHA devices."""

from typing import Any

import probatio
from zha.zigbee.device import ZigbeeDevice
from zhaquirks.inovelli.types import AllLEDEffectType, SingleLEDEffectType
from zigpy.zcl.clusters.security import IasWd

from homeassistant.const import CONF_DEVICE_ID, CONF_DOMAIN, CONF_TYPE
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType, TemplateVarsType

from .const import DOMAIN, ZHAService
from .helpers import async_get_zha_device_proxy, convert_zha_error_to_ha_error

# mypy: disallow-any-generics

INOVELLI_CLUSTER_ID = 0xFC31

ACTION_SQUAWK = "squawk"
ACTION_WARN = "warn"
ATTR_IEEE = "ieee"
INOVELLI_ALL_LED_EFFECT = "issue_all_led_effect"
INOVELLI_INDIVIDUAL_LED_EFFECT = "issue_individual_led_effect"

DEFAULT_ACTION_SCHEMA = cv.DEVICE_ACTION_BASE_SCHEMA.extend(
    {
        probatio.Required(CONF_DOMAIN): DOMAIN,
        probatio.Required(CONF_TYPE): probatio.In({ACTION_SQUAWK, ACTION_WARN}),
    }
)

INOVELLI_ALL_LED_EFFECT_SCHEMA = cv.DEVICE_ACTION_BASE_SCHEMA.extend(
    {
        probatio.Required(CONF_TYPE): INOVELLI_ALL_LED_EFFECT,
        probatio.Required(CONF_DOMAIN): DOMAIN,
        probatio.Required("effect_type"): probatio.In(
            AllLEDEffectType.__members__.keys()
        ),
        probatio.Required("color"): probatio.All(
            probatio.Coerce(int), probatio.Range(0, 255)
        ),
        probatio.Required("level"): probatio.All(
            probatio.Coerce(int), probatio.Range(0, 100)
        ),
        probatio.Required("duration"): probatio.All(
            probatio.Coerce(int), probatio.Range(1, 255)
        ),
    }
)

INOVELLI_INDIVIDUAL_LED_EFFECT_SCHEMA = INOVELLI_ALL_LED_EFFECT_SCHEMA.extend(
    {
        probatio.Required(CONF_TYPE): INOVELLI_INDIVIDUAL_LED_EFFECT,
        probatio.Required("effect_type"): probatio.In(
            SingleLEDEffectType.__members__.keys()
        ),
        probatio.Required("led_number"): probatio.All(
            probatio.Coerce(int), probatio.Range(0, 6)
        ),
    }
)

ACTION_SCHEMA = probatio.TaggedUnion(
    CONF_TYPE,
    {
        ACTION_SQUAWK: DEFAULT_ACTION_SCHEMA,
        ACTION_WARN: DEFAULT_ACTION_SCHEMA,
        INOVELLI_ALL_LED_EFFECT: INOVELLI_ALL_LED_EFFECT_SCHEMA,
        INOVELLI_INDIVIDUAL_LED_EFFECT: INOVELLI_INDIVIDUAL_LED_EFFECT_SCHEMA,
    },
)

# Maps a cluster_id the device must expose to the available actions.
DEVICE_ACTIONS_BY_CLUSTER_ID: dict[int, list[dict[str, str]]] = {
    IasWd.cluster_id: [
        {CONF_TYPE: ACTION_SQUAWK, CONF_DOMAIN: DOMAIN},
        {CONF_TYPE: ACTION_WARN, CONF_DOMAIN: DOMAIN},
    ],
    INOVELLI_CLUSTER_ID: [
        {CONF_TYPE: INOVELLI_ALL_LED_EFFECT, CONF_DOMAIN: DOMAIN},
        {CONF_TYPE: INOVELLI_INDIVIDUAL_LED_EFFECT, CONF_DOMAIN: DOMAIN},
    ],
}

DEVICE_ACTION_SCHEMAS = {
    INOVELLI_ALL_LED_EFFECT: probatio.Schema(
        {
            probatio.Required("effect_type"): probatio.In(
                AllLEDEffectType.__members__.keys()
            ),
            probatio.Required("color"): probatio.All(
                probatio.Coerce(int), probatio.Range(0, 255)
            ),
            probatio.Required("level"): probatio.All(
                probatio.Coerce(int), probatio.Range(0, 100)
            ),
            probatio.Required("duration"): probatio.All(
                probatio.Coerce(int), probatio.Range(1, 255)
            ),
        }
    ),
    INOVELLI_INDIVIDUAL_LED_EFFECT: probatio.Schema(
        {
            probatio.Required("led_number"): probatio.All(
                probatio.Coerce(int), probatio.Range(0, 6)
            ),
            probatio.Required("effect_type"): probatio.In(
                SingleLEDEffectType.__members__.keys()
            ),
            probatio.Required("color"): probatio.All(
                probatio.Coerce(int), probatio.Range(0, 255)
            ),
            probatio.Required("level"): probatio.All(
                probatio.Coerce(int), probatio.Range(0, 100)
            ),
            probatio.Required("duration"): probatio.All(
                probatio.Coerce(int), probatio.Range(1, 255)
            ),
        }
    ),
}

SERVICE_NAMES = {
    ACTION_SQUAWK: ZHAService.WARNING_DEVICE_SQUAWK,
    ACTION_WARN: ZHAService.WARNING_DEVICE_WARN,
}


async def async_call_action_from_config(
    hass: HomeAssistant,
    config: ConfigType,
    variables: TemplateVarsType,
    context: Context | None,
) -> None:
    """Perform an action based on configuration."""
    action_type = config[CONF_TYPE]
    handler = ACTION_HANDLERS[action_type]
    await handler(hass, config, context)


async def async_validate_action_config(
    hass: HomeAssistant, config: ConfigType
) -> ConfigType:
    """Validate config."""
    return ACTION_SCHEMA(config)


async def async_get_actions(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, str]]:
    """List device actions."""
    # Actions belong to the ZHA device, not to its child devices
    if (
        dr.async_get(hass).async_get(
            device_id, include_main_devices=False, include_composite_devices=False
        )
        is not None
    ):
        return []

    try:
        zha_device = async_get_zha_device_proxy(hass, device_id).device
    except KeyError, AttributeError, ValueError:
        # A `ValueError` is raised while ZHA is not loaded
        return []
    # Green Power devices have no clusters
    if not isinstance(zha_device, ZigbeeDevice):
        return []
    cluster_ids = {
        cluster_id
        for ep_id, endpoint in zha_device.device.endpoints.items()
        if ep_id != 0
        for cluster_id in endpoint.in_clusters
    }
    actions: list[dict[str, str]] = []
    for required_cluster_id, cluster_actions in DEVICE_ACTIONS_BY_CLUSTER_ID.items():
        if required_cluster_id in cluster_ids:
            actions.extend(
                {**action, CONF_DEVICE_ID: device_id} for action in cluster_actions
            )
    return actions


async def async_get_action_capabilities(
    hass: HomeAssistant, config: ConfigType
) -> dict[str, probatio.Schema]:
    """List action capabilities."""
    if (fields := DEVICE_ACTION_SCHEMAS.get(config[CONF_TYPE])) is None:
        return {}
    return {"extra_fields": fields}


async def _execute_siren_service(
    hass: HomeAssistant,
    config: dict[str, Any],
    context: Context | None,
) -> None:
    try:
        zha_device = async_get_zha_device_proxy(hass, config[CONF_DEVICE_ID]).device
    except KeyError, AttributeError:
        return
    except ValueError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="no_gateway",
        ) from err
    await hass.services.async_call(
        DOMAIN,
        SERVICE_NAMES[config[CONF_TYPE]],
        {ATTR_IEEE: str(zha_device.ieee)},
        blocking=True,
        context=context,
    )


def _find_inovelli_cluster(hass: HomeAssistant, config: dict[str, Any]) -> Any:
    try:
        zha_device = async_get_zha_device_proxy(hass, config[CONF_DEVICE_ID]).device
    except (KeyError, AttributeError) as err:
        raise HomeAssistantError(
            f"ZHA device {config[CONF_DEVICE_ID]} not found"
        ) from err
    except ValueError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="no_gateway",
        ) from err
    try:
        return zha_device.device.find_cluster(cluster_id=INOVELLI_CLUSTER_ID)
    except ValueError as err:
        raise HomeAssistantError(
            f"Device does not expose Inovelli cluster 0x{INOVELLI_CLUSTER_ID:04x}"
        ) from err


async def _execute_inovelli_all_led_effect(
    hass: HomeAssistant,
    config: dict[str, Any],
    context: Context | None,
) -> None:
    cluster = _find_inovelli_cluster(hass, config)

    async with convert_zha_error_to_ha_error():
        await cluster.led_effect(
            # The action isn't validated when ZHA wasn't loaded yet, so the
            # effect type is converted here instead of in the schema
            led_effect=AllLEDEffectType[config["effect_type"]],
            led_color=config["color"],
            led_level=config["level"],
            led_duration=config["duration"],
        )


async def _execute_inovelli_individual_led_effect(
    hass: HomeAssistant,
    config: dict[str, Any],
    context: Context | None,
) -> None:
    cluster = _find_inovelli_cluster(hass, config)

    async with convert_zha_error_to_ha_error():
        await cluster.individual_led_effect(
            led_effect=SingleLEDEffectType[config["effect_type"]],
            led_color=config["color"],
            led_level=config["level"],
            led_duration=config["duration"],
            led_number=config["led_number"],
        )


ACTION_HANDLERS = {
    ACTION_SQUAWK: _execute_siren_service,
    ACTION_WARN: _execute_siren_service,
    INOVELLI_ALL_LED_EFFECT: _execute_inovelli_all_led_effect,
    INOVELLI_INDIVIDUAL_LED_EFFECT: _execute_inovelli_individual_led_effect,
}
