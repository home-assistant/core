"""LLM tools for the USB Discovery integration."""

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
from homeassistant.helpers.service_info.usb import UsbServiceInfo
from homeassistant.util.json import JsonValueType

from . import async_get_usb_matchers_for_device, async_scan_serial_ports
from .const import DOMAIN
from .consumers import UNSCANNABLE_PORT_SCHEMES, async_get_serial_port_consumers
from .models import SerialDevice, USBDevice


@callback
def _async_get_discovery_domains(
    hass: HomeAssistant, device: str
) -> list[JsonValueType]:
    """Return the domains of the USB discovery flows in progress for a port."""
    return [
        flow["handler"]
        for flow in hass.config_entries.flow.async_progress_by_init_data_type(
            UsbServiceInfo, lambda service_info: service_info.device == device
        )
    ]


class ListSerialPortsTool(Tool):
    """LLM Tool to list the serial ports and what uses them."""

    name = "usb__list_serial_ports"
    title = "List serial ports"
    description = (
        "List the serial ports of the system that Home Assistant runs on, "
        "such as USB radios for Zigbee, Z-Wave and Thread, and serial ports "
        "that an integration provides over the network. Use this to check "
        "whether a stick is connected and which integration or app uses "
        "it. 'device' is the path or URL of the port. 'vid' and 'pid' are "
        "the USB vendor and product ID, and are missing for a port that is "
        "not a USB device. 'matching_integrations' has the integrations "
        "that can be set up for the USB device. 'used_by' has the "
        "integrations ('kind' is 'config_entry') and apps ('kind' is 'app') "
        "that are configured with the port. 'active' is true when that "
        "integration or app may hold the port, which is not proof that it "
        "opened the port. 'active' is false when it does not run. "
        "'discovery_flows' has the domains of the integrations that wait to "
        "be set up for the port. 'present' is false for a port that is "
        "configured but not connected. A socket://, tcp://, rfc2217:// or "
        "esphome:// port always has 'present' true: Home Assistant cannot "
        "check it."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the serial ports with the integrations and apps that use them."""
        try:
            scanned = await async_scan_serial_ports(hass)
        except OSError as err:
            raise HomeAssistantError("The serial ports could not be scanned.") from err

        consumers = await async_get_serial_port_consumers(hass, scanned)
        scanned_devices = {port.device for port in scanned}
        # A configured port that the scan did not find has no data of its own
        ports = [
            *scanned,
            *(
                SerialDevice(
                    device=device,
                    serial_number=None,
                    manufacturer=None,
                    description=None,
                )
                for device in consumers
                if device not in scanned_devices
            ),
        ]
        result: list[JsonValueType] = [
            {
                "device": port.device,
                "manufacturer": port.manufacturer,
                "description": port.description,
                "serial_number": port.serial_number,
                **(
                    {"vid": port.vid, "pid": port.pid}
                    if isinstance(port, USBDevice)
                    else {}
                ),
                # A URL that cannot be scanned counts as present while it is used
                "present": port.device in scanned_devices
                or port.device.startswith(UNSCANNABLE_PORT_SCHEMES),
                "matching_integrations": list(
                    dict.fromkeys(
                        matcher["domain"]
                        for matcher in async_get_usb_matchers_for_device(hass, port)
                    )
                )
                if isinstance(port, USBDevice)
                else [],
                "used_by": [
                    {
                        "kind": consumer.kind,
                        "title": consumer.title,
                        "active": consumer.active,
                        "domain": consumer.domain,
                        "config_entry_id": consumer.config_entry_id,
                    }
                    for consumer in consumers.get(port.device, [])
                ],
                "discovery_flows": _async_get_discovery_domains(hass, port.device),
            }
            for port in ports
        ]
        return ToolResult(data={"serial_ports": result})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the USB LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[ListSerialPortsTool()])
