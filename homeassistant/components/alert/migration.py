"""Replace alerts with automations."""

from copy import deepcopy
from typing import Any

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.input_boolean import DOMAIN as INPUT_BOOLEAN_DOMAIN
from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_ID,
    CONF_NAME,
    CONF_REPEAT,
    CONF_STATE,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.template import Template
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify, yaml as yaml_util

from .const import (
    BREAKS_IN_HA_VERSION,
    CONF_ALERT_MESSAGE,
    CONF_CAN_ACK,
    CONF_DATA,
    CONF_DONE_MESSAGE,
    CONF_NOTIFIERS,
    CONF_SKIP_FIRST,
    CONF_TITLE,
    DOMAIN,
)


def get_automation_id(object_id: str) -> str:
    """Return the ID of the automation that replaces the alert."""
    return f"{DOMAIN}_{object_id}"


def get_automation_url(object_id: str) -> str:
    """Return the URL to edit the automation that replaces the alert."""
    return f"/config/automation/edit/{get_automation_id(object_id)}"


@callback
def async_get_automation(hass: HomeAssistant, object_id: str) -> str | None:
    """Return the entity ID of the automation that replaces the alert, if available."""
    automation_id = get_automation_id(object_id)
    return next(
        (
            state.entity_id
            for state in hass.states.async_all(AUTOMATION_DOMAIN)
            if state.attributes.get(CONF_ID) == automation_id
            and state.state != STATE_UNAVAILABLE
        ),
        None,
    )


def create_suggestion(object_id: str, config: ConfigType) -> dict[str, str]:
    """Return the automation that replaces the alert, and what the user needs for it."""
    data = {"name": config[CONF_NAME]}
    helper_entity_id: str | None = None
    if config[CONF_CAN_ACK]:
        helper_name = f"{object_id.replace('_', ' ').capitalize()} acknowledged"
        helper_entity_id = f"{INPUT_BOOLEAN_DOMAIN}.{slugify(helper_name)}"
        data["helper_name"] = helper_name
        data["helper_entity_id"] = helper_entity_id

    automation = _create_automation(config, helper_entity_id)
    return data | {"automation": yaml_util.dump(automation).rstrip()}


@callback
def async_create_automation_issue(
    hass: HomeAssistant, object_id: str, name: str
) -> None:
    """Create a repair issue to replace the alert with an automation."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"suggested_automation_{object_id}",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        # The configuration may contain secrets, the repair flow checks for them
        data={"object_id": object_id},
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="suggested_automation",
        translation_placeholders={"name": name},
    )


@callback
def async_create_remove_issue(hass: HomeAssistant, object_id: str, name: str) -> None:
    """Create a repair issue to remove a replaced alert from the configuration."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"remove_alert_{object_id}",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="remove_alert",
        translation_placeholders={
            "name": name,
            "entity_id": f"{DOMAIN}.{object_id}",
            "automation_url": get_automation_url(object_id),
        },
    )


def _create_automation(
    config: ConfigType, helper_entity_id: str | None
) -> dict[str, Any]:
    """Create an automation that behaves like the alert."""
    entity_id: str = config[CONF_ENTITY_ID]
    state: str = config[CONF_STATE]
    repeat = [
        int(minutes) if minutes.is_integer() else minutes
        for minutes in config[CONF_REPEAT]
    ]

    # Parts that are used more than once are created each time, because the same
    # object is dumped as a YAML alias
    def in_alert_state() -> dict[str, Any]:
        return {"condition": "state", "entity_id": entity_id, "state": state}

    def wait_for_alert_end(minutes: float | str) -> dict[str, Any]:
        return {
            "wait_template": f"{{{{ not is_state('{entity_id}', {str(state)!r}) }}}}",
            "timeout": {"minutes": minutes},
        }

    def send(message: str) -> list[dict[str, Any]]:
        data: dict[str, Any] = {"message": message}
        if (title := config.get(CONF_TITLE)) is not None:
            data["title"] = title.template
        if alert_data := config.get(CONF_DATA):
            data["data"] = alert_data
        notify_actions = [
            {
                "action": f"{NOTIFY_DOMAIN}.{notifier}",
                "data": deepcopy(data),
                "continue_on_error": True,
            }
            for notifier in config[CONF_NOTIFIERS]
        ]
        # A slow notification action must not delay the others
        return (
            [{"parallel": notify_actions}]
            if len(notify_actions) > 1
            else notify_actions
        )

    message: Template | None = config.get(CONF_ALERT_MESSAGE)
    notify_actions = send(message.template if message else config[CONF_NAME])
    actions: list[dict[str, Any]] = []

    if helper_entity_id is not None:
        # The action of input_boolean only exists when that integration is set up
        actions.append(
            {
                "action": f"{HOMEASSISTANT_DOMAIN}.turn_off",
                "target": {"entity_id": helper_entity_id},
            }
        )
        # A template keeps the notifications coming when the helper doesn't exist
        notify_actions = [
            {
                "if": [
                    {
                        "condition": "template",
                        "value_template": f"{{{{ not is_state('{helper_entity_id}', '{STATE_ON}') }}}}",
                    }
                ],
                "then": notify_actions,
            }
        ]

    if config[CONF_SKIP_FIRST]:
        actions += [wait_for_alert_end(repeat[0]), in_alert_state()]
        repeat = repeat[1:] or repeat

    delay: float | str = repeat[0]
    if len(repeat) > 1:
        delay = f"{{{{ {repeat}[[repeat.index, {len(repeat)}] | min - 1] }}}}"
    actions.append(
        {
            "repeat": {
                "while": [in_alert_state()],
                "sequence": [*notify_actions, wait_for_alert_end(delay)],
            }
        }
    )

    if (done_message := config.get(CONF_DONE_MESSAGE)) is not None:
        actions += send(done_message.template)

    return {
        "alias": config[CONF_NAME],
        "triggers": [
            {"trigger": "state", "entity_id": entity_id, "to": state},
            {"trigger": "homeassistant", "event": "start"},
        ],
        "conditions": [in_alert_state()],
        "actions": actions,
        "mode": "restart",
    }
