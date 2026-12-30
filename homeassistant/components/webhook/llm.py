"""LLM tools for the webhook integration."""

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
from homeassistant.util.json import JsonValueType

from . import _HANDLERS, DOMAIN


class ListWebhooksTool(Tool):
    """LLM Tool to list the registered webhooks."""

    name = "webhook__list_webhooks"
    title = "List webhooks"
    description = (
        "List the webhooks of Home Assistant, sorted by integration and name. A "
        "webhook is an address that a device or service can call without a "
        "Home Assistant login. The caller needs the secret ID in the address, "
        "and an integration can ask for more, such as a signature. Use this "
        "to check what can reach Home Assistant without a login. 'domain' is "
        "the integration that made the webhook, which is 'automation' for a "
        "webhook trigger. A webhook with local_only only accepts calls from "
        "the local network, and the others also accept calls from the "
        "internet when Home Assistant can be reached from there. The secret "
        "IDs are not returned, and 'name' is null for a webhook that has its "
        "secret ID in its name."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the webhooks without their IDs."""
        # Some integrations use the secret ID as the name
        webhooks = sorted(
            (
                (
                    webhook.domain,
                    None if webhook_id in webhook.name else webhook.name,
                    webhook,
                )
                for webhook_id, webhook in hass.data.get(_HANDLERS, {}).items()
            ),
            key=lambda item: (item[0], item[1] or ""),
        )
        return ToolResult(
            data={
                "webhooks": list[JsonValueType](
                    {
                        "domain": domain,
                        "name": name,
                        "local_only": webhook.local_only,
                        "allowed_methods": list[JsonValueType](
                            sorted(webhook.allowed_methods)
                        ),
                    }
                    for domain, name, webhook in webhooks
                )
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the webhook LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[ListWebhooksTool()])
