"""LLM tools for the persistent notification integration."""

from typing import override

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import DOMAIN
from .helpers import _async_get_or_create_notifications


class GetNotificationsTool(Tool):
    """LLM Tool to get the persistent notifications."""

    name = "persistent_notification__get_notifications"
    title = "Get notifications"
    description = (
        "Get the notifications that are shown in the Home Assistant UI and are not "
        "dismissed, newest first. Use the persistent_notification.dismiss action "
        "with the notification_id to dismiss one."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the notifications."""
        notifications: list[JsonValueType] = []
        for notification in sorted(
            _async_get_or_create_notifications(hass).values(),
            key=lambda notification: notification["created_at"],
            reverse=True,
        ):
            item: JsonObjectType = {
                "notification_id": notification["notification_id"],
                "created_at": notification["created_at"].isoformat(),
                "message": notification["message"],
            }
            if notification["title"] is not None:
                item["title"] = notification["title"]
            notifications.append(item)
        return ToolResult(data={"notifications": notifications})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the persistent notification LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetNotificationsTool()])
