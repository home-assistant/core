"""LLM tools for the cloud integration."""

import asyncio
from typing import override

import probatio

from homeassistant.components.alexa import errors as alexa_errors
from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)

from .const import (
    DATA_CLOUD,
    DOMAIN,
    PREF_ALEXA_REPORT_STATE,
    PREF_ENABLE_ALEXA,
    PREF_ENABLE_CLOUD_ICE_SERVERS,
    PREF_ENABLE_GOOGLE,
    PREF_GOOGLE_REPORT_STATE,
    PREF_REMOTE_ALLOW_REMOTE_ENABLE,
    PREF_TTS_DEFAULT_VOICE,
)
from .http_api import async_update_prefs, validate_language_voice

_ALEXA_TOKEN_TIMEOUT = 10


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
        # The saved domain is used while the remote backend is not loaded
        remote_domain = remote.instance_domain or prefs.remote_domain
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
                    "url": f"https://{remote_domain}" if remote_domain else None,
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


class UpdatePreferencesTool(Tool):
    """LLM Tool to change the preferences of Home Assistant Link."""

    name = "cloud__update_preferences"
    title = "Update Home Assistant Link preferences"
    description = (
        "Change the preferences of Home Assistant Link. Only the given "
        "preferences change, and the result gives all of them. The user must be "
        "logged in to Home Assistant Link. Turning Alexa or Google Assistant on "
        "lets that voice assistant use the exposed entities: "
        "homeassistant__get_exposed_entities gives them. With report state, "
        "Home Assistant sends the state changes of the exposed entities to the "
        "voice assistant. remote_allow_remote_enable lets the user turn remote "
        "access on from their Home Assistant Link account, so anyone who can "
        "log in to that account can do it. The actions cloud.remote_connect and "
        "cloud.remote_disconnect turn remote access itself on and off. The PIN "
        "for Google Assistant cannot be set here: the user sets it on the Home "
        "Assistant Link page. Only change what the user asks for."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=True
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                PREF_ENABLE_ALEXA, description="Turn Alexa on or off."
            ): cv.boolean,
            probatio.Optional(
                PREF_ALEXA_REPORT_STATE,
                description="Send state changes to Alexa.",
            ): cv.boolean,
            probatio.Optional(
                PREF_ENABLE_GOOGLE, description="Turn Google Assistant on or off."
            ): cv.boolean,
            probatio.Optional(
                PREF_GOOGLE_REPORT_STATE,
                description="Send state changes to Google Assistant.",
            ): cv.boolean,
            probatio.Optional(
                PREF_REMOTE_ALLOW_REMOTE_ENABLE,
                description=(
                    "Allow turning remote access on from the Home Assistant Link "
                    "account."
                ),
            ): cv.boolean,
            probatio.Optional(
                PREF_ENABLE_CLOUD_ICE_SERVERS,
                description=(
                    "Use the servers of Home Assistant Link to connect to cameras "
                    "from outside the home network."
                ),
            ): cv.boolean,
            probatio.Optional(
                "tts_language",
                description=(
                    "The language of the default text-to-speech voice, like "
                    "'en-US'. Needs tts_voice."
                ),
            ): str,
            probatio.Optional(
                "tts_voice",
                description=(
                    "The default text-to-speech voice, like 'JennyNeural'. Needs "
                    "tts_language."
                ),
            ): str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Change the preferences and return them."""
        changes = self.parameters(tool_input.tool_args)
        cloud = hass.data[DATA_CLOUD]
        if not cloud.is_logged_in:
            raise HomeAssistantError(
                "The user is not logged in to Home Assistant Link."
            )
        language: str | None = changes.pop("tts_language", None)
        voice: str | None = changes.pop("tts_voice", None)
        if (language is None) != (voice is None):
            raise HomeAssistantError("Give both tts_language and tts_voice.")
        if language is not None and voice is not None:
            try:
                changes[PREF_TTS_DEFAULT_VOICE] = validate_language_voice(
                    (language, voice)
                )
            except probatio.Invalid as err:
                raise HomeAssistantError(str(err)) from err
        if not changes:
            raise HomeAssistantError("Give at least one preference to change.")

        if changes.get(PREF_ALEXA_REPORT_STATE):
            # Alexa only accepts state reports with a valid token of the skill
            alexa_config = await cloud.client.get_alexa_config()
            try:
                async with asyncio.timeout(_ALEXA_TOKEN_TIMEOUT):
                    await alexa_config.async_get_access_token()
            except TimeoutError as err:
                raise HomeAssistantError(
                    "Timeout while checking the Alexa access token."
                ) from err
            except (
                alexa_errors.NoTokenAvailable,
                alexa_errors.RequireRelink,
            ) as err:
                await alexa_config.set_authorized(False)
                raise HomeAssistantError(
                    "The user must link the Home Assistant skill again in the "
                    "Alexa app before state reporting can be turned on."
                ) from err
            await alexa_config.set_authorized(True)

        await async_update_prefs(cloud, changes)
        prefs = cloud.client.prefs
        language, voice = prefs.tts_default_voice
        return ToolResult(
            data={
                PREF_ENABLE_ALEXA: prefs.alexa_enabled,
                PREF_ALEXA_REPORT_STATE: prefs.alexa_report_state,
                PREF_ENABLE_GOOGLE: prefs.google_enabled,
                PREF_GOOGLE_REPORT_STATE: prefs.google_report_state,
                PREF_REMOTE_ALLOW_REMOTE_ENABLE: prefs.remote_allow_remote_enable,
                PREF_ENABLE_CLOUD_ICE_SERVERS: prefs.cloud_ice_servers_enabled,
                "tts_language": language,
                "tts_voice": voice,
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the cloud LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetStatusTool(), UpdatePreferencesTool()])
