"""Support for repeating alerts when conditions are met.

DEVELOPMENT OF THE ALERT INTEGRATION IS FROZEN.
"""

import probatio

from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_NAME,
    CONF_REPEAT,
    CONF_STATE,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.typing import ConfigType

from .const import (
    BREAKS_IN_HA_VERSION,
    CONF_ALERT_MESSAGE,
    CONF_CAN_ACK,
    CONF_DATA,
    CONF_DONE_MESSAGE,
    CONF_NOTIFIERS,
    CONF_SKIP_FIRST,
    CONF_TITLE,
    DATA_COMPONENT,
    DEFAULT_CAN_ACK,
    DEFAULT_SKIP_FIRST,
    DOMAIN,
    LOGGER,
    AlertService,
)
from .entity import AlertEntity
from .migration import (
    async_create_automation_issue,
    async_create_remove_issue,
    async_get_automation,
)
from .services import async_setup_services

ALERT_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME): cv.string,
        probatio.Required(CONF_ENTITY_ID): cv.entity_id,
        probatio.Optional(CONF_STATE, default=STATE_ON): cv.string,
        probatio.Required(CONF_REPEAT): probatio.All(
            probatio.EnsureList(),
            [probatio.Coerce(float)],
            # Minimum delay is 1 second = 0.016 minutes
            [probatio.Range(min=0.016)],
        ),
        probatio.Optional(CONF_CAN_ACK, default=DEFAULT_CAN_ACK): cv.boolean,
        probatio.Optional(CONF_SKIP_FIRST, default=DEFAULT_SKIP_FIRST): cv.boolean,
        probatio.Optional(CONF_ALERT_MESSAGE): cv.template,
        probatio.Optional(CONF_DONE_MESSAGE): cv.template,
        probatio.Optional(CONF_TITLE): cv.template,
        probatio.Optional(CONF_DATA): dict,
        probatio.Optional(CONF_NOTIFIERS, default=list): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
    }
)

CONFIG_SCHEMA = probatio.Schema(
    {DOMAIN: cv.schema_with_slug_keys(ALERT_SCHEMA)}, extra=probatio.ALLOW_EXTRA
)

__all__ = [
    "DOMAIN",
    "AlertService",
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Alert component.

    DEVELOPMENT OF THE ALERT INTEGRATION IS FROZEN.
    """
    ir.async_create_issue(
        hass,
        DOMAIN,
        "deprecated_integration",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_integration",
        translation_placeholders={
            "docs_url": "https://www.home-assistant.io/integrations/alert/#replacing-an-alert-with-an-automation"
        },
    )

    component = hass.data[DATA_COMPONENT] = EntityComponent[AlertEntity](
        LOGGER, DOMAIN, hass
    )

    entities: list[AlertEntity] = []

    for object_id, cfg in config[DOMAIN].items():
        if not cfg:
            cfg = {}

        name = cfg[CONF_NAME]
        watched_entity_id = cfg[CONF_ENTITY_ID]
        alert_state = cfg[CONF_STATE]
        repeat = cfg[CONF_REPEAT]
        skip_first = cfg[CONF_SKIP_FIRST]
        message_template = cfg.get(CONF_ALERT_MESSAGE)
        done_message_template = cfg.get(CONF_DONE_MESSAGE)
        notifiers = cfg[CONF_NOTIFIERS]
        can_ack = cfg[CONF_CAN_ACK]
        title_template = cfg.get(CONF_TITLE)
        data = cfg.get(CONF_DATA)

        if async_get_automation(hass, object_id) is not None:
            async_create_remove_issue(hass, object_id, name)
            continue

        if notifiers:
            async_create_automation_issue(hass, object_id, cfg)

        entities.append(
            AlertEntity(
                hass,
                object_id,
                name,
                watched_entity_id,
                alert_state,
                repeat,
                skip_first,
                message_template,
                done_message_template,
                notifiers,
                can_ack,
                title_template,
                data,
            )
        )

    if not config[DOMAIN]:
        return False

    async_setup_services(hass)

    await component.async_add_entities(entities)

    return True
