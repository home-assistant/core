"""LLM tools for the diagnostics integration."""

from datetime import timedelta
from typing import override

import probatio

from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    resolve_short_entry_id,
)
from homeassistant.helpers.network import NoURLAvailableError, get_url

from . import _DIAGNOSTICS_DATA, DownloadDiagnosticsView
from .const import DOMAIN, DiagnosticsType

_DOWNLOAD_MINUTES = 10


class GetConfigEntryDiagnosticsTool(Tool):
    """LLM tool to get a diagnostics download link."""

    name = "diagnostics__get_config_entry_diagnostics"
    title = "Get a diagnostics download link"
    description = (
        "Get a signed link for the user to download the diagnostics of a config "
        "entry. Use config__get_config_entries to find the entry_id. Give the "
        "link directly to the user. Anyone with the link can download the file "
        f"for {_DOWNLOAD_MINUTES} minutes."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "entry_id", description="The config entry ID (e.g. 'hue:8K2M')."
            ): str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Sign the download for the administrator in the LLM context."""
        if (
            not llm_context.context
            or not llm_context.context.user_id
            or not (user := await hass.auth.async_get_user(llm_context.context.user_id))
            or not user.is_admin
        ):
            raise Unauthorized(context=llm_context.context)

        args = self.parameters(tool_input.tool_args)
        entry = resolve_short_entry_id(hass, args["entry_id"])
        info = hass.data[_DIAGNOSTICS_DATA].platforms.get(entry.domain)
        if info is None or info.config_entry_diagnostics is None:
            raise HomeAssistantError(
                f"The integration '{entry.domain}' has no config entry diagnostics."
            )

        try:
            base_url = get_url(hass, prefer_external=True)
        except NoURLAvailableError as err:
            raise HomeAssistantError(
                "No Home Assistant URL is available for the download."
            ) from err

        # Signed downloads require a refresh token ID belonging to the admin.
        if not (refresh_token_id := next(iter(user.refresh_tokens), None)):
            raise HomeAssistantError(
                "Downloading diagnostics requires an active administrator session."
            )

        path = DownloadDiagnosticsView.url.format(
            d_type=DiagnosticsType.CONFIG_ENTRY, d_id=entry.entry_id
        )
        signed_path = async_sign_path(
            hass,
            path,
            timedelta(minutes=_DOWNLOAD_MINUTES),
            refresh_token_id=refresh_token_id,
        )
        return ToolResult(data={"download_url": base_url + signed_path})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the diagnostics LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetConfigEntryDiagnosticsTool()])
