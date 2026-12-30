"""LLM API of the Bluetooth integration."""

import time
from typing import override

from habluetooth import BluetoothReachabilityIntent
from home_assistant_bluetooth import BluetoothServiceInfoBleak
import probatio

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.llm import (
    LLMContext,
    StaticAPI,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    async_register_api,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType, JsonValueType

from .api import _get_manager
from .const import DOMAIN
from .manager import HomeAssistantBluetoothManager

API_PROMPT = "Tools to inspect the Bluetooth scanners and the devices they receive."

_MAX_DEVICES = 50

_READ_ONLY = ToolAnnotations(
    read_only=True, destructive=False, idempotent=True, open_world=False
)


def _device_summary(
    manager: HomeAssistantBluetoothManager, service_info: BluetoothServiceInfoBleak
) -> JsonObjectType:
    """Return what the list shows of a device."""
    return {
        "address": service_info.address,
        "name": service_info.name,
        "rssi": service_info.rssi,
        "scanner": service_info.source,
        "connectable": service_info.connectable,
        # A restored advertisement has the start time, not the time it was heard
        "last_seen": None
        if manager.async_advertisement_restored(service_info)
        else dt_util.utc_from_timestamp(
            service_info.time + time.time() - time.monotonic()
        ).isoformat(timespec="seconds"),
        "manufacturer": service_info.manufacturer,
        "manufacturer_ids": list[JsonValueType](service_info.manufacturer_data),
        "service_uuids": list[JsonValueType](service_info.service_uuids),
    }


class ListScannersTool(Tool):
    """LLM Tool to list the Bluetooth scanners."""

    name = "bluetooth__list_scanners"
    title = "List Bluetooth scanners"
    description = (
        "List the Bluetooth scanners of Home Assistant: the local adapters "
        "and the Bluetooth proxies. Use this to check that an adapter or a "
        "proxy works. 'source' is the address of the scanner. 'scanning' is "
        "false when the scanner does not listen. 'connectable' is false for "
        "a scanner that only listens and cannot connect to a device. "
        "'devices' is the number of devices it hears, and "
        "'seconds_since_last_detection' the time since it last heard one: a "
        "high value means the scanner hears nothing. 'connection_slots' has "
        "the total and the free slots for connections to devices, or null "
        "when the scanner does not report them: with no free slot, no new "
        "device can connect through it. Use bluetooth__list_devices for the "
        "devices."
    )
    annotations = _READ_ONLY
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the scanners with their state."""
        manager = _get_manager(hass)
        scanners: list[JsonObjectType] = []
        for scanner in manager.async_current_scanners():
            allocations = manager.async_current_allocations(scanner.source)
            scanners.append(
                {
                    "source": scanner.source,
                    "name": scanner.name,
                    "adapter": scanner.adapter,
                    "type": scanner.details.scanner_type.value,
                    "connectable": scanner.connectable,
                    "scanning": scanner.scanning,
                    "current_mode": mode.value
                    if (mode := scanner.current_mode)
                    else None,
                    "requested_mode": mode.value
                    if (mode := scanner.requested_mode)
                    else None,
                    "devices": len(list(scanner.discovered_addresses)),
                    "seconds_since_last_detection": round(
                        scanner.time_since_last_detection()
                    ),
                    # No slots means that the scanner did not report them
                    "connection_slots": {
                        "total": allocations[0].slots,
                        "free": allocations[0].free,
                    }
                    if allocations and allocations[0].slots
                    else None,
                }
            )
        scanners.sort(
            key=lambda scanner: (str(scanner["name"]), str(scanner["source"]))
        )
        return ToolResult(data={"scanners": list[JsonValueType](scanners)})


class ListDevicesTool(Tool):
    """LLM Tool to list the Bluetooth devices in range."""

    name = "bluetooth__list_devices"
    title = "List Bluetooth devices"
    description = (
        "List the Bluetooth devices that the scanners of Home Assistant "
        "hear, with the strongest signal first. This includes devices that "
        "no integration uses, such as devices of neighbors. Use this to "
        "check whether a device is in range. 'scanner' is the source address "
        "of the scanner that Home Assistant uses for the device, which is "
        "not always the one that hears it best, and 'rssi' is the signal "
        "strength in dBm at that scanner, where a value closer to 0 is "
        "stronger. 'last_seen' is the time in UTC of the last advertisement "
        "from that scanner that Home Assistant used, so another scanner can "
        "have heard the device later. It is null when Home Assistant has "
        "not heard the device since it started. Set 'scanner' to list only "
        "the devices that Home Assistant uses that scanner for. Returns at "
        f"most {_MAX_DEVICES} devices of 'total'. When there are more, "
        "'next_offset' is set: pass it as 'offset' to get the next devices. "
        "Use bluetooth__get_device for every scanner that hears one device."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "scanner",
                description="The source address of a scanner, "
                "from bluetooth__list_scanners",
            ): str,
            probatio.Optional(
                "offset", default=0, description="The number of devices to skip"
            ): probatio.All(int, probatio.Range(min=0)),
        }
    )
    annotations = _READ_ONLY
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the devices in range."""
        args = self.parameters(tool_input.tool_args)
        scanner = args.get("scanner")
        offset: int = args["offset"]
        manager = _get_manager(hass)
        service_infos = sorted(
            (
                service_info
                for service_info in manager.async_discovered_service_info(False)
                if scanner is None or service_info.source == scanner
            ),
            key=lambda service_info: (-service_info.rssi, service_info.address),
        )
        result: JsonObjectType = {
            "devices": list[JsonValueType](
                _device_summary(manager, service_info)
                for service_info in service_infos[offset : offset + _MAX_DEVICES]
            ),
            "total": len(service_infos),
        }
        if (next_offset := offset + _MAX_DEVICES) < len(service_infos):
            result["next_offset"] = next_offset
        return ToolResult(data=result)


class GetDeviceTool(Tool):
    """LLM Tool to read how one Bluetooth device is reached."""

    name = "bluetooth__get_device"
    title = "Get Bluetooth device"
    description = (
        "Read how Home Assistant reaches one Bluetooth device, by its "
        "'address' from bluetooth__list_devices: the data of the list, plus "
        "every scanner that hears the device with its signal strength, and "
        "an explanation of whether Home Assistant can connect to it. Use "
        "this when a Bluetooth device is unavailable or slow, to see which "
        "adapter or proxy is closest and whether a connectable scanner with "
        "a free connection slot hears it. 'advertising_interval' is the "
        "time between two advertisements in seconds that Home Assistant "
        "learned, or null."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "address", description="The Bluetooth address of the device"
            ): str,
        }
    )
    annotations = _READ_ONLY
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the scanners that hear the device and its reachability."""
        args = self.parameters(tool_input.tool_args)
        address = args["address"].upper()
        manager = _get_manager(hass)
        if (service_info := manager.async_last_service_info(address, False)) is None:
            raise HomeAssistantError(f"No scanner hears Bluetooth device '{address}'.")

        scanners: list[JsonValueType] = [
            {
                "source": device.scanner.source,
                "name": device.scanner.name,
                "connectable": device.scanner.connectable,
                "rssi": device.advertisement.rssi,
            }
            for device in sorted(
                manager.async_scanner_devices_by_address(address, False),
                key=lambda device: (-device.advertisement.rssi, device.scanner.source),
            )
        ]
        return ToolResult(
            data={
                **_device_summary(manager, service_info),
                "advertising_interval": manager.async_get_learned_advertising_interval(
                    address
                ),
                "scanners": scanners,
                "reachability": manager.async_address_reachability_diagnostics(
                    address, BluetoothReachabilityIntent.CONNECTION
                ),
            }
        )


@callback
def async_register_llm_api(hass: HomeAssistant) -> None:
    """Register the Bluetooth LLM API."""
    async_register_api(
        hass,
        StaticAPI(
            hass=hass,
            id=DOMAIN,
            name="Bluetooth",
            requires_admin=True,
            api_prompt=API_PROMPT,
            tools=[ListScannersTool(), ListDevicesTool(), GetDeviceTool()],
        ),
    )
