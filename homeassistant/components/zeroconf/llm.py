"""LLM tools for the Zero-configuration networking integration."""

from typing import cast, override

import probatio
from zeroconf import BadTypeInNameException, DNSPointer, current_time_millis
from zeroconf.asyncio import AsyncServiceInfo, IPVersion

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
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import DATA_DISCOVERY, DATA_INSTANCE, DOMAIN, ZEROCONF_TYPE
from .discovery import HOMEKIT_TYPES

_MAX_SERVICES = 50

_CLASS_IN = 1
_TYPE_PTR = 12


class ListServicesTool(Tool):
    """LLM Tool to list the services discovered with Zeroconf."""

    name = "zeroconf__list_services"
    title = "List Zeroconf services"
    description = (
        "List the services on the local network that Home Assistant has "
        "discovered with Zeroconf (mDNS), such as HomeKit accessories, "
        "Matter devices, ESPHome devices, printers and media players. This "
        "includes devices that no integration uses. Home Assistant only "
        "looks for the service types that an integration can use, plus "
        "HomeKit and other Home Assistant instances, so other types are not "
        "listed. Use this to check whether Home Assistant "
        "sees a device on the network and on which IP address. 'name' is "
        "the full name of the service and 'type' its service type, for "
        "example '_hap._tcp.local.'. 'port' is null and 'ip_addresses' is "
        "empty for a service that Home Assistant has not resolved yet. Set "
        "'type' to list only the services of one type, which fails for a "
        "type that Home Assistant does not look for. The services are "
        f"sorted by name. Returns at most {_MAX_SERVICES} services of "
        "'total'. When there are more, 'next_offset' is set: pass it as "
        "'offset' to get the next services."
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "type",
                description="A service type, for example '_hap._tcp.local.'",
            ): str,
            probatio.Optional(
                "offset", default=0, description="The number of services to skip"
            ): probatio.All(int, probatio.Range(min=0)),
        }
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the services from the cache, without a request to the network."""
        args = self.parameters(tool_input.tool_args)
        offset: int = args["offset"]
        zeroconf = hass.data[DATA_INSTANCE].zeroconf
        # The types of the browser: the ones integrations match, plus these
        types = list(
            dict.fromkeys(
                (
                    *hass.data[DATA_DISCOVERY].zeroconf_types,
                    ZEROCONF_TYPE,
                    *HOMEKIT_TYPES,
                )
            )
        )
        if (service_type := args.get("type")) is not None:
            if service_type not in types:
                raise HomeAssistantError(
                    f"Home Assistant does not look for the service type "
                    f"'{service_type}'."
                )
            types = [service_type]

        now = current_time_millis()
        services: list[JsonObjectType] = []
        for zc_type in types:
            for record in cast(
                list[DNSPointer],
                zeroconf.cache.async_all_by_details(zc_type, _TYPE_PTR, _CLASS_IN),
            ):
                try:
                    info = AsyncServiceInfo(record.name, record.alias)
                except BadTypeInNameException:
                    continue
                info.load_from_cache(zeroconf, now)
                services.append(
                    {
                        "name": info.name,
                        "type": info.type,
                        "port": info.port,
                        "ip_addresses": [
                            str(ip)
                            for ip in info.ip_addresses_by_version(IPVersion.All)
                        ],
                    }
                )
        services.sort(key=lambda service: str(service["name"]).casefold())
        result: JsonObjectType = {
            "services": list[JsonValueType](services[offset : offset + _MAX_SERVICES]),
            "total": len(services),
        }
        if (next_offset := offset + _MAX_SERVICES) < len(services):
            result["next_offset"] = next_offset
        return ToolResult(data=result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the Zeroconf LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[ListServicesTool()])
