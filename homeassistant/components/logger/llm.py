"""LLM tools for the logger integration."""

import logging
from typing import override

import probatio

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
from homeassistant.loader import (
    Integration,
    IntegrationNotFound,
    async_get_integration,
    async_get_integrations,
)
from homeassistant.util.json import JsonObjectType

from .const import DOMAIN
from .helpers import (
    DATA_LOGGER,
    LoggerSetting,
    LogPersistance,
    LogSettingsType,
    get_logger,
)

_LEVELS = ["debug", "info", "warning", "error", "critical"]
# The websocket API also stores the aliases WARN and FATAL
_LEVEL_ALIASES = {"warn": "warning", "fatal": "critical"}


def _level_name(logger: str) -> str:
    """Return the effective level of a logger in lower case."""
    return logging.getLevelName(get_logger(logger).getEffectiveLevel()).lower()


def _integration_setting(
    settings: dict[str, LoggerSetting], domain: str
) -> LoggerSetting | None:
    """Return the stored setting of an integration."""
    # A module setting can have the same name as an integration
    if (setting := settings.get(domain)) is None or (
        setting.type != LogSettingsType.INTEGRATION
    ):
        return None
    return setting


def _format_setting(setting: LoggerSetting | None) -> JsonObjectType | None:
    """Format a stored setting for LLM consumption."""
    if setting is None:
        return None
    level = setting.level.lower()
    return {
        "level": _LEVEL_ALIASES.get(level, level),
        "persistence": setting.persistence,
    }


class GetLogLevelsTool(Tool):
    """LLM Tool to get the log levels."""

    name = "logger__get_log_levels"
    title = "Get log levels"
    description = (
        "Get the default log level, and the effective log level of integrations. "
        "Without arguments, returns the integrations that have a log level set "
        "in the UI or with logger__set_log_level. 'setting' is that stored "
        "level, and is null when the level comes from configuration.yaml or the "
        "default."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "integrations",
                description="Integration domains to get, e.g. 'zwave_js'.",
            ): [str],
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Get the log levels."""
        args = self.parameters(tool_input.tool_args)
        settings = hass.data[DATA_LOGGER].settings.async_get_settings()
        if "integrations" in args:
            # The loader waits forever on a repeated domain that is not loaded yet
            integrations = list(dict.fromkeys(args["integrations"]))
        else:
            integrations = sorted(
                name
                for name, setting in settings.items()
                if setting.type == LogSettingsType.INTEGRATION
            )
        loaded = await async_get_integrations(hass, integrations)
        integration_loggers = {
            domain: (
                integration.pkg_path
                if isinstance(integration := loaded[domain], Integration)
                else f"homeassistant.components.{domain}"
            )
            for domain in integrations
        }

        return ToolResult(
            data={
                "default": _level_name(""),
                "integrations": [
                    {
                        "domain": domain,
                        "level": _level_name(integration_loggers[domain]),
                        "setting": _format_setting(
                            _integration_setting(settings, domain)
                        ),
                    }
                    for domain in integrations
                ],
            }
        )


class SetLogLevelTool(Tool):
    """LLM Tool to set the log level of an integration."""

    name = "logger__set_log_level"
    title = "Set log level"
    description = (
        "Set the log level of an integration, including the libraries it uses. "
        "Use 'debug' to get detailed logs while you find "
        "the cause of a problem, then read them with hassio__get_logs or "
        "system_log__get_logs, whichever is available. Before you change a "
        "level, get the current level and persistence with "
        "logger__get_log_levels. When you are done, restore that setting, or "
        "set 'notset' if there was no setting, which removes it and goes back to "
        "the level from configuration.yaml or the default. Debug logs "
        "can be large and slow down the system."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "integration",
                description="Integration domain, e.g. 'zwave_js'.",
            ): probatio.All(str, probatio.Length(min=1)),
            probatio.Required(
                "level",
                description="Log level. 'notset' removes the setting.",
            ): probatio.All(str, probatio.Lower, probatio.In([*_LEVELS, "notset"])),
            probatio.Optional(
                "persistence",
                description=(
                    "How long the level is kept: 'none' until Home Assistant "
                    "restarts, 'once' also for the next start, 'permanent' "
                    "always (default: none)."
                ),
                default=LogPersistance.NONE.value,
            ): probatio.All(str, probatio.Coerce(LogPersistance)),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Set the log level."""
        args = self.parameters(tool_input.tool_args)
        name = args["integration"]
        try:
            integration = await async_get_integration(hass, name)
        except IntegrationNotFound, ValueError:
            return ToolResult(
                data={"error": f"Integration {name} not found"}, error=True
            )
        settings = hass.data[DATA_LOGGER].settings
        stored = settings.async_get_settings()
        # A second notset would also turn off the level from configuration.yaml
        if args["level"] == "notset" and _integration_setting(stored, name) is None:
            return ToolResult(data={"level": _level_name(integration.pkg_path)})
        # The settings are stored by name, so this would replace the module setting
        if name in stored and _integration_setting(stored, name) is None:
            return ToolResult(
                data={
                    "error": (
                        f"A log level is stored for the {name} module, which has the "
                        "same name. Setting the integration would replace it."
                    )
                },
                error=True,
            )

        await settings.async_update(
            hass,
            name,
            LoggerSetting(
                level=args["level"].upper(),
                persistence=args["persistence"],
                type=LogSettingsType.INTEGRATION,
            ),
        )
        return ToolResult(data={"level": _level_name(integration.pkg_path)})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the logger LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None
    return LLMTools(tools=[GetLogLevelsTool(), SetLogLevelTool()])
