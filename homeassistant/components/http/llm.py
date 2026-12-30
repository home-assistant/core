"""LLM tools for the HTTP integration."""

from typing import cast, override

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
from .config import async_get_and_load_store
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


class GetConfigTool(Tool):
    """LLM Tool to read the configuration of the HTTP server."""

    name = "http__get_config"
    title = "Get HTTP configuration"
    description = (
        "Get the configuration of the web server of Home Assistant, to check how "
        "Home Assistant can be reached and how it is protected. 'server' gives "
        "the port that the running server listens on and whether it uses HTTPS "
        "now: in recovery mode these can differ from the configuration. "
        "'active_config_type' tells which configuration the server runs with: "
        "'stable', 'pending', or 'default' when the server could not start "
        "with the others, and 'default_legacy_port' is the default "
        "configuration on port 8123. 'pending' is a changed configuration on "
        "trial: unless the user confirms it, Home Assistant goes back to "
        "'stable' at 'revert_at'. A pending configuration with an 'error' "
        "failed and is not used. HTTPS needs ssl_certificate. With "
        "ssl_peer_certificate, clients that connect directly with HTTPS must "
        "show a certificate. With ssl_peer_certificate_remote too, clients that "
        "connect through Home Assistant Link must also show one, even when the "
        "server does not use HTTPS. With use_x_forwarded_for, Home Assistant "
        "is behind a reverse proxy and takes the address of a client from the "
        "proxies in trusted_proxies. login_attempts_threshold is the number of "
        "failed logins after which an address is banned: addresses are never "
        "banned for failed logins when it is below 1 or when ip_ban_enabled is "
        "false. http__list_ip_bans lists the banned addresses. The user changes "
        "this configuration in the settings of Home Assistant."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the HTTP configuration."""
        store = await async_get_and_load_store(hass)
        revert_at = store.revert_deadline
        return ToolResult(
            data={
                "server": {
                    "port": hass.http.server_port,
                    "ssl": hass.http.context is not None,
                },
                "active_config_type": store.active_config_type,
                "stable": cast(JsonObjectType, store.stable),
                "pending": cast(JsonObjectType | None, store.pending),
                "revert_at": revert_at.isoformat() if revert_at else None,
                "default": cast(JsonObjectType, store.default),
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the HTTP LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[ListIpBansTool(), GetConfigTool()])
