"""LLM tools for the LoRaWAN integration."""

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

from .const import DOMAIN
from .websocket_api import _snapshot


class ListDevicesTool(Tool):
    """LLM Tool to list the LoRaWAN devices."""

    name = "lorawan__list_devices"
    title = "List LoRaWAN devices"
    description = (
        "List the devices that the LoRaWAN network servers report to Home "
        "Assistant, sorted by name, with the latest radio data of each "
        "device. Use this to find why a LoRaWAN device has no data or is not "
        "in Home Assistant. 'connections' are the network servers that Home "
        "Assistant is connected to, and 'connection' of a device is the "
        "'entry_id' of its network server. 'support' is 'supported' for a "
        "device that is in Home Assistant: 'device_id' is then its device. "
        "'integration_not_configured' says that an integration for the "
        "brand exists but is not set up. 'unsupported_model' says that no "
        "Home Assistant device is linked: it does not prove that the model "
        "is unsupported. 'missing_identity' says that the network server "
        "gives no brand or model. 'last_uplink' is the "
        "time of the last message from the device, and 'receptions' are the "
        "gateways that received it, with the signal strength 'rssi' in dBm "
        "and the signal-to-noise ratio 'snr' in dB. 'last_join' is the last "
        "time the device joined the network. 'battery_level' in percent and "
        "'downlink_margin' in dB are from the last status report at "
        "'last_status'. The times and radio data are empty until the device "
        "sends again after Home Assistant connected to the network server."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the devices of all LoRaWAN connections."""
        snapshot = _snapshot(hass)
        devices = sorted(
            snapshot["devices"],
            key=lambda device: (device["name"].casefold(), device["dev_eui"]),
        )
        return ToolResult(
            data={
                "connections": snapshot["connections"],
                "devices": list[JsonValueType](
                    {**device, "connection": device["connection"]["entry_id"]}
                    for device in devices
                ),
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the LoRaWAN LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[ListDevicesTool()])
