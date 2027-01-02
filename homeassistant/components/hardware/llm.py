"""LLM tools for the hardware integration."""

from typing import override

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType

from .const import DATA_HARDWARE, DOMAIN

_CPU_INTERVAL = 1


class GetSystemStatusTool(Tool):
    """LLM Tool to get the load of the system Home Assistant runs on."""

    name = "hardware__get_system_status"
    title = "Get system status"
    description = (
        "Get the processor, memory and disk use of the system that Home "
        "Assistant runs on. Use this to check whether the system is busy, "
        "short of memory or short of disk space. The processor and memory "
        "values are for the whole system as Home Assistant Core sees it, "
        "not for Home Assistant Core alone. 'cpu_percent' is the processor "
        "use over one second, as a percentage of all processor cores. "
        "'memory_free_mb' is the memory that programs can still get. The "
        "disk values are for the file system that holds the Home Assistant "
        "configuration, and do not include other disks."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the system status."""
        psutil = hass.data[DATA_HARDWARE].system_status.ha_psutil.psutil

        def get_status() -> JsonObjectType:
            # An interval makes the call independent of earlier calls, such as
            # the ones of the system status subscription
            cpu_percent = psutil.cpu_percent(interval=_CPU_INTERVAL)
            memory = psutil.virtual_memory()
            try:
                disk = psutil.disk_usage(hass.config.config_dir)
            except OSError as err:
                raise HomeAssistantError(
                    "The disk that holds the configuration could not be read."
                ) from err
            return {
                "cpu_percent": round(cpu_percent),
                "memory_total_mb": round(memory.total / 1024**2, 1),
                "memory_used_mb": round((memory.total - memory.available) / 1024**2, 1),
                "memory_free_mb": round(memory.available / 1024**2, 1),
                "memory_used_percent": memory.percent,
                "disk_total_gb": round(disk.total / 1024**3, 1),
                "disk_used_gb": round(disk.used / 1024**3, 1),
                "disk_free_gb": round(disk.free / 1024**3, 1),
                "disk_used_percent": disk.percent,
            }

        return ToolResult(
            data={"result": await hass.async_add_executor_job(get_status)}
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the hardware LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetSystemStatusTool()])
