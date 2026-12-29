"""LLM tools for the HTTP integration."""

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
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType, JsonValueType

from .ban import IP_BANS_FILE, KEY_BAN_MANAGER
from .const import DOMAIN

_MAX_BANS = 100


class ListIpBansTool(Tool):
    """LLM Tool to list the banned IP addresses."""

    name = "http__list_ip_bans"
    title = "List IP bans"
    description = (
        "List the IP addresses that Home Assistant bans, newest first. Home "
        "Assistant refuses all requests from a banned address. Home Assistant "
        "adds a ban after too many failed login attempts, when the user set a "
        "limit for them, and the user can add a ban by hand. 'ip_ban_enabled' "
        "tells if Home Assistant refuses banned addresses at all. Returns at "
        f"most {_MAX_BANS} bans, and 'truncated' is "
        "true when there are more. A ban does not end by itself: to remove one, "
        f"the user must delete the address from {IP_BANS_FILE} in the "
        "configuration folder and restart Home Assistant. A ban can be the sign "
        "of an attack, so only help to remove one when the user asks for it and "
        "knows the address."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the banned IP addresses."""
        if (ban_manager := hass.http.app.get(KEY_BAN_MANAGER)) is None:
            return ToolResult(data={"ip_ban_enabled": False, "bans": []})

        # The time of a ban from the file can be without a time zone
        bans = sorted(
            (
                (ban.ip_address, dt_util.as_utc(ban.banned_at))
                for ban in ban_manager.ip_bans_lookup.values()
            ),
            key=lambda ban: ban[1],
            reverse=True,
        )
        result: JsonObjectType = {
            "ip_ban_enabled": True,
            "bans": list[JsonValueType](
                {"ip_address": str(ip_address), "banned_at": banned_at.isoformat()}
                for ip_address, banned_at in bans[:_MAX_BANS]
            ),
        }
        if len(bans) > _MAX_BANS:
            result["truncated"] = True
        return ToolResult(data=result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the HTTP LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[ListIpBansTool()])
