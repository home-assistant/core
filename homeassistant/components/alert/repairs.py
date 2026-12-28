"""Repairs for the Alert integration."""

from pathlib import Path
from typing import Any, cast

import probatio

from homeassistant.components.automation import (
    DOMAIN as AUTOMATION_DOMAIN,
    AutomationService,
    async_get_config_editor,
)
from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config import async_hass_config_yaml
from homeassistant.const import CONF_ID, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.validation_errors import ValidationErrors
from homeassistant.util.yaml import SECRET_YAML, parse_yaml

from .const import DATA_COMPONENT, DOCS_URL, DOMAIN, LOGGER
from .migration import (
    async_create_remove_issue,
    async_get_automation,
    get_automation_id,
)


def _uses_secret(config: Any) -> bool:
    """Return if a value in the YAML configuration comes from a secrets file."""
    if Path(getattr(config, "__config_file__", "")).name == SECRET_YAML:
        return True
    if isinstance(config, dict):
        config = list(config.values())
    return isinstance(config, list) and any(_uses_secret(item) for item in config)


class ReplaceAlertRepairFlow(RepairsFlow):
    """Create the automation that replaces an alert."""

    def __init__(self, issue_data: dict[str, str]) -> None:
        """Initialize the flow."""
        self._placeholders = dict(issue_data)
        self._object_id = self._placeholders.pop("object_id")
        self._notifiers = self._placeholders.pop("notifiers").split(",")
        self._entity_id = f"{DOMAIN}.{self._object_id}"
        self._placeholders["entity_id"] = self._entity_id

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of the flow."""
        # The validated configuration doesn't tell which values are secrets
        try:
            config = await async_hass_config_yaml(self.hass)
        except HomeAssistantError:
            LOGGER.exception("Error reading the configuration of %s", self._entity_id)
            return self._async_abort_not_loaded()
        if _uses_secret((config.get(DOMAIN) or {}).get(self._object_id)):
            return self.async_abort(
                reason="uses_secrets",
                description_placeholders={
                    "entity_id": self._entity_id,
                    "docs_url": DOCS_URL,
                },
            )

        if "helper_entity_id" in self._placeholders:
            return await self.async_step_confirm_acknowledge()
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Confirm the automation for an alert that can't be acknowledged."""
        return await self._async_handle_confirm("confirm", user_input)

    async def async_step_confirm_acknowledge(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Confirm the automation for an alert that can be acknowledged."""
        return await self._async_handle_confirm("confirm_acknowledge", user_input)

    async def _async_handle_confirm(
        self, step_id: str, user_input: dict[str, str] | None
    ) -> RepairsFlowResult:
        """Replace the alert once the user confirms."""
        if (missing_actions := self._missing_actions()) and async_get_automation(
            self.hass, self._object_id
        ) is None:
            return self.async_abort(
                reason="missing_actions",
                description_placeholders=self._placeholders
                | {"actions": ", ".join(missing_actions)},
            )

        if user_input is None:
            return self.async_show_form(
                step_id=step_id,
                data_schema=probatio.Schema({}),
                description_placeholders=self._placeholders,
            )

        try:
            automation_entity_id = await self._async_load_automation()
        except probatio.Invalid, ValidationErrors:
            return self.async_abort(
                reason="invalid_automation",
                description_placeholders=self._placeholders,
            )
        except HomeAssistantError:
            LOGGER.exception("Error saving the automation for %s", self._entity_id)
            return self._async_abort_not_loaded()
        if automation_entity_id is None:
            return self._async_abort_not_loaded()

        await self._async_stop_alert(automation_entity_id)
        async_create_remove_issue(
            self.hass, self._object_id, self._placeholders["name"]
        )
        return self.async_create_entry(data={})

    @callback
    def _async_abort_not_loaded(self) -> RepairsFlowResult:
        """Abort because the automation can't be loaded."""
        return self.async_abort(
            reason="not_loaded",
            description_placeholders=self._placeholders
            | {"automation_id": get_automation_id(self._object_id)},
        )

    def _missing_actions(self) -> list[str]:
        """Return the notification actions of the alert that don't exist."""
        return [
            f"`{NOTIFY_DOMAIN}.{notifier}`"
            for notifier in self._notifiers
            if not self.hass.services.has_service(NOTIFY_DOMAIN, notifier)
        ]

    async def _async_load_automation(self) -> str | None:
        """Create the automation if needed, and return its entity ID if available."""
        if entity_id := async_get_automation(self.hass, self._object_id):
            return entity_id
        if not self.hass.services.has_service(
            AUTOMATION_DOMAIN, AutomationService.RELOAD
        ):
            return None

        automation_id = get_automation_id(self._object_id)
        editor = async_get_config_editor(self.hass)
        # The user may have changed an automation that was created before
        if is_new := await editor.async_get(automation_id) is None:
            await editor.async_save(
                automation_id,
                cast(dict, parse_yaml(self._placeholders["automation"])),
            )

        # The editor reloads in the background, this waits for the result
        try:
            await self.hass.services.async_call(
                AUTOMATION_DOMAIN,
                AutomationService.RELOAD,
                {CONF_ID: automation_id},
                blocking=True,
            )
        except HomeAssistantError:
            LOGGER.exception("Error loading the automation for %s", self._entity_id)

        entity_id = async_get_automation(self.hass, self._object_id)
        if entity_id is None and is_new:
            await editor.async_delete(automation_id)
        return entity_id

    async def _async_stop_alert(self, automation_entity_id: str) -> None:
        """Remove the alert, and let the automation take over an active one."""
        # An automation can restore that it was turned off
        await self.hass.services.async_call(
            AUTOMATION_DOMAIN,
            AutomationService.TURN_ON,
            {TargetKey.ENTITY_ID: automation_entity_id},
            blocking=True,
        )
        if (
            alert := self.hass.data[DATA_COMPONENT].get_entity(self._entity_id)
        ) is None:
            return
        is_active = alert.state == STATE_ON
        await alert.async_remove()
        if is_active:
            await self.hass.services.async_call(
                AUTOMATION_DOMAIN,
                AutomationService.TRIGGER,
                {TargetKey.ENTITY_ID: automation_entity_id, "skip_condition": False},
            )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create a flow to fix an issue."""
    return ReplaceAlertRepairFlow(cast(dict[str, str], data))
