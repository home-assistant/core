"""Provides device triggers for YoLink."""

from typing import Any

import probatio
from yolink.const import ATTR_DEVICE_SMART_REMOTER, ATTR_DEVICE_SWITCH

from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.homeassistant.triggers import event as event_trigger
from homeassistant.components.homeassistant.triggers.event import EventTriggerArgument
from homeassistant.const import CONF_DEVICE_ID, CONF_DOMAIN, CONF_PLATFORM, CONF_TYPE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_LONG_PRESS,
    CONF_SHORT_PRESS,
    DEV_MODEL_FLEX_FOB_YS3604,
    DEV_MODEL_FLEX_FOB_YS3614,
    DOMAIN,
    YOLINK_EVENT,
)

BUTTON_TRIGGERS = tuple(
    f"button_{button}_{press}"
    for button in range(1, 5)
    for press in (CONF_SHORT_PRESS, CONF_LONG_PRESS)
)

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {probatio.Required(CONF_TYPE): probatio.In(BUTTON_TRIGGERS)}
)

BUTTON_COUNTS: dict[str, dict[str, int]] = {
    ATTR_DEVICE_SMART_REMOTER: {
        DEV_MODEL_FLEX_FOB_YS3604: 4,
        DEV_MODEL_FLEX_FOB_YS3614: 2,
    },
    ATTR_DEVICE_SWITCH: {"YS5708": 2, "YS5709": 2},
}


async def async_get_triggers(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, Any]]:
    """List device triggers for YoLink devices."""
    device, entry = dr.async_get_device_and_config_entry_for_domain(
        hass, device_id, domain=DOMAIN, include_child_devices=False
    )
    if (
        device is None
        or entry is None
        or device.model is None
        or not device.model_id
        or (models := BUTTON_COUNTS.get(device.model)) is None
    ):
        return []

    button_count = models.get(device.model_id.partition("-")[0], 0)
    return [
        {
            CONF_DEVICE_ID: device_id,
            CONF_DOMAIN: DOMAIN,
            CONF_PLATFORM: "device",
            CONF_TYPE: trigger,
        }
        for trigger in BUTTON_TRIGGERS[: button_count * 2]
    ]


async def async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Listen for state changes based on configuration."""
    event_config = {
        EventTriggerArgument.PLATFORM: "event",
        EventTriggerArgument.EVENT_TYPE: YOLINK_EVENT,
        EventTriggerArgument.EVENT_DATA: {
            CONF_DEVICE_ID: config[CONF_DEVICE_ID],
            CONF_TYPE: config[CONF_TYPE],
        },
    }
    event_config = event_trigger.TRIGGER_SCHEMA(event_config)
    return await event_trigger.async_attach_trigger(
        hass, event_config, action, trigger_info, platform_type="device"
    )
