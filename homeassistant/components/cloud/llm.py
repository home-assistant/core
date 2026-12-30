"""LLM tools for the cloud integration."""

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

from .const import DATA_CLOUD, DOMAIN


class GetStatusTool(Tool):
    """LLM Tool to read the status of Home Assistant Link."""

    name = "cloud__get_status"
    title = "Get Home Assistant Link status"
    description = (
        "Get the status of Home Assistant Link (formerly Home Assistant Cloud): "
        "whether the user is logged in, the subscription, the connection, remote "
        "access, and the Alexa and Google Assistant connections. Use this to "
        "check how Home Assistant can be reached from outside, or why remote "
        "access or a voice assistant does not work. 'connection' is the state of "
        "the connection to Home Assistant Link, which remote access and the voice "
        "assistants need. No tool can sign up or log in: the user does that on "
        "the Home Assistant Link page in the settings of Home Assistant. "
        "Remote access works when 'remote.connected' is true: 'enabled' tells "
        "if it is turned on, 'url' is its address, and 'certificate_status' the "
        "state of its certificate. The actions cloud.remote_connect and "
        "cloud.remote_disconnect turn remote access on and off, with "
        "homeassistant__call_action. With 'allow_remote_enable', the user can "
        "turn remote access on from their Home Assistant Link account. "
        "'registered' tells if the user linked the Alexa or Google account. "
        "homeassistant__get_exposed_entities gives the entities that the voice "
        "assistants can use. 'cloudhooks' is the number of webhooks that can be "
        "called from the internet through Home Assistant Link."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the status without the account details."""
        cloud = hass.data[DATA_CLOUD]
        if not cloud.is_logged_in:
            return ToolResult(data={"logged_in": False})

        client = cloud.client
        prefs = client.prefs
        remote = cloud.remote
        alexa_config = await client.get_alexa_config()
        google_config = await client.get_google_config()
        disconnect = cloud.iot.last_disconnect_reason
        certificate = remote.certificate
        return ToolResult(
            data={
                "logged_in": True,
                "active_subscription": not cloud.subscription_expired,
                "subscription_expiration": cloud.expiration_date.isoformat(),
                "connection": cloud.iot.state,
                "last_disconnect_reason": disconnect.reason if disconnect else None,
                "remote": {
                    "enabled": prefs.remote_enabled,
                    "connected": remote.is_connected,
                    "url": f"https://{remote.instance_domain}"
                    if remote.instance_domain
                    else None,
                    "allow_remote_enable": prefs.remote_allow_remote_enable,
                    "certificate_status": remote.certificate_status,
                    "certificate_expire_date": certificate.expire_date.isoformat()
                    if certificate
                    else None,
                },
                "alexa": {
                    "enabled": prefs.alexa_enabled,
                    "registered": alexa_config.authorized,
                    "report_state": prefs.alexa_report_state,
                },
                "google_assistant": {
                    "enabled": prefs.google_enabled,
                    "registered": google_config.has_registered_user_agent,
                    "report_state": prefs.google_report_state,
                    "local_connected": google_config.is_local_connected,
                    "secure_devices_pin_set": prefs.google_secure_devices_pin
                    is not None,
                },
                "cloudhooks": len(prefs.cloudhooks),
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the cloud LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetStatusTool()])
