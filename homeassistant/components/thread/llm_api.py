"""LLM API of the Thread integration."""

import asyncio
import dataclasses
from typing import override

from homeassistant.components import zeroconf
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.llm import (
    LLMContext,
    StaticAPI,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    async_register_api,
)
from homeassistant.util.json import JsonValueType

from .border_router import async_get_border_routers
from .const import DOMAIN
from .dataset_store import async_get_store
from .discovery import async_read_zeroconf_cache
from .websocket_api import _async_border_router_info

API_PROMPT = "Tools to inspect the Thread networks and their border routers."

_READ_ONLY = ToolAnnotations(
    read_only=True, destructive=False, idempotent=True, open_world=False
)


class ListNetworksTool(Tool):
    """LLM Tool to list the Thread networks that Home Assistant knows."""

    name = "thread__list_networks"
    title = "List Thread networks"
    description = (
        "List the Thread networks that Home Assistant has the credentials "
        "of, without the credentials. Each network has its name, channel, "
        "PAN ID and extended PAN ID, and 'source' says where Home Assistant "
        "got the credentials from. The 'preferred' network is the one that "
        "new Thread devices are added to. 'preferred_extended_address' is "
        "the extended address of the border router that Home Assistant "
        "prefers for that network. Use thread__list_border_routers to see "
        "the border routers of each network, matched by 'extended_pan_id'."
    )
    annotations = _READ_ONLY
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the stored networks without their datasets."""
        store = await async_get_store(hass)
        preferred_dataset = store.preferred_dataset
        networks: list[JsonValueType] = [
            {
                "dataset_id": dataset.id,
                "network_name": dataset.network_name,
                "channel": dataset.channel,
                "pan_id": dataset.pan_id,
                "extended_pan_id": dataset.extended_pan_id,
                "preferred": dataset.id == preferred_dataset,
                "preferred_border_agent_id": dataset.preferred_border_agent_id,
                "preferred_extended_address": dataset.preferred_extended_address,
                "source": dataset.source,
                "created": dataset.created.isoformat(),
            }
            for dataset in store.datasets.values()
        ]
        return ToolResult(data={"networks": networks})


class ListBorderRoutersTool(Tool):
    """LLM Tool to list the Thread border routers."""

    name = "thread__list_border_routers"
    title = "List Thread border routers"
    description = (
        "List the Thread border routers. A border router connects a Thread "
        "network to the home network. 'discovered' has the border routers, "
        "from any vendor, whose complete announcement on the home network "
        "Home Assistant has received, each with its vendor, model, IP "
        "addresses, Thread version, and the name and extended PAN ID of its "
        "Thread network. 'unconfigured' is true for a Home Assistant border "
        "router that has no Thread network yet. 'managed' has the border "
        "routers that Home Assistant controls, with the channel of their "
        "network and the integration that controls them as 'source'. Match "
        "the two lists by 'extended_address'. 'managed_unreadable' counts "
        "the managed border routers that Home Assistant could not read. "
        "Border routers with different 'extended_pan_id' values are on "
        "different Thread networks, and devices on one network cannot use "
        "the border routers of another. A border router can be missing from "
        "'discovered' and still work."
    )
    annotations = _READ_ONLY
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the discovered and the managed border routers."""
        aiozc = await zeroconf.async_get_async_instance(hass)
        discovered = [
            dataclasses.asdict(router) for router in async_read_zeroconf_cache(aiozc)
        ]
        discovered.sort(key=lambda router: router["instance_name"])

        # Read concurrently, an unreachable router only answers after its timeout
        infos = await asyncio.gather(
            *(
                _async_border_router_info(domain, border_router)
                for domain, border_router in async_get_border_routers(hass)
            )
        )
        managed = [info for info in infos if info is not None]
        return ToolResult(
            data={
                "discovered": list[JsonValueType](discovered),
                "managed": list[JsonValueType](managed),
                "managed_unreadable": len(infos) - len(managed),
            }
        )


@callback
def async_register_llm_api(hass: HomeAssistant) -> None:
    """Register the Thread LLM API."""
    async_register_api(
        hass,
        StaticAPI(
            hass=hass,
            id=DOMAIN,
            name="Thread",
            requires_admin=True,
            api_prompt=API_PROMPT,
            tools=[ListNetworksTool(), ListBorderRoutersTool()],
        ),
    )
