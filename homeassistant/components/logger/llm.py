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
from homeassistant.loader import IntegrationNotFound, async_get_integration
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


def _level_name(logger: str) -> str:
    """Return the effective level of a logger in lower case."""
    return logging.getLevelName(get_logger(logger).getEffectiveLevel()).lower()


def _format_setting(
    setting: LoggerSetting | None, setting_type: LogSettingsType
) -> JsonObjectType | None:
    """Format a stored setting of a type for LLM consumption."""
    if setting is None or setting.type != setting_type:
        return None
    return {"level": setting.level.lower(), "persistence": setting.persistence}


class GetLogLevelsTool(Tool):
    """LLM Tool to get the log levels."""

    name = "logger__get_log_levels"
    title = "Get log levels"
    description = (
        "Get the default log level, and the effective log level of integrations "
        "and Python modules. Without arguments, returns the integrations and "
        "modules that have a log level set in the UI or with "
        "logger__set_log_level. 'setting' is that stored level, and is null "
        "when the level comes from configuration.yaml or the default."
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
            probatio.Optional(
                "modules",
                description="Python module or logger names to get, e.g. 'aiohue'.",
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
        if "integrations" in args or "modules" in args:
            integrations = args.get("integrations", [])
            modules = args.get("modules", [])
        else:
            integrations = sorted(
                name
                for name, setting in settings.items()
                if setting.type == LogSettingsType.INTEGRATION
            )
            modules = sorted(
                name
                for name, setting in settings.items()
                if setting.type == LogSettingsType.MODULE
            )

        return ToolResult(
            data={
                "default": _level_name(""),
                "integrations": [
                    {
                        "domain": domain,
                        "level": _level_name(f"homeassistant.components.{domain}"),
                        "setting": _format_setting(
                            settings.get(domain), LogSettingsType.INTEGRATION
                        ),
                    }
                    for domain in integrations
                ],
                "modules": [
                    {
                        "module": module,
                        "level": _level_name(module),
                        "setting": _format_setting(
                            settings.get(module), LogSettingsType.MODULE
                        ),
                    }
                    for module in modules
                ],
            }
        )


class SetLogLevelTool(Tool):
    """LLM Tool to set the log level of an integration or a module."""

    name = "logger__set_log_level"
    title = "Set log level"
    description = (
        "Set the log level of an integration, including the libraries it uses, "
        "or of a Python module. Use 'debug' to get detailed logs while you find "
        "the cause of a problem, then read them with system_log__get_logs. "
        "Set the level back to 'notset' when you are done, which removes the "
        "setting. Debug logs can be large and slow down the system."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Exclusive(
                "integration",
                "target",
                description="Integration domain, e.g. 'zwave_js'.",
            ): str,
            probatio.Exclusive(
                "module",
                "target",
                description="Python module or logger name, e.g. 'aiohue'.",
            ): str,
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
        if "integration" in args:
            name = args["integration"]
            setting_type = LogSettingsType.INTEGRATION
            logger = f"homeassistant.components.{name}"
            try:
                await async_get_integration(hass, name)
            except IntegrationNotFound:
                return ToolResult(
                    data={"error": f"Integration {name} not found"}, error=True
                )
        elif "module" in args:
            name = logger = args["module"]
            setting_type = LogSettingsType.MODULE
        else:
            return ToolResult(
                data={"error": "Give an integration or a module"}, error=True
            )

        await hass.data[DATA_LOGGER].settings.async_update(
            hass,
            name,
            LoggerSetting(
                level=args["level"].upper(),
                persistence=args["persistence"],
                type=setting_type,
            ),
        )
        return ToolResult(data={"level": _level_name(logger)})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the logger LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None
    return LLMTools(tools=[GetLogLevelsTool(), SetLogLevelTool()])
