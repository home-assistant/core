"""Tests for the Zero-configuration networking LLM tools."""

import socket
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockUser
from zeroconf import DNSAddress, DNSPointer, DNSService, const

from homeassistant.components.zeroconf import DOMAIN, async_get_async_instance
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.generated import zeroconf as zc_gen
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

LIST_SERVICES_TOOL = "zeroconf__list_services"

BRIDGE = {
    "name": "Bridge._fakeservice._tcp.local.",
    "type": "_fakeservice._tcp.local.",
    "port": 1234,
    "ip_addresses": ["192.168.1.20"],
}
# No service record is known for the lamp
LAMP = {
    "name": "lamp._fakeservice._tcp.local.",
    "type": "_fakeservice._tcp.local.",
    "port": None,
    "ip_addresses": [],
}
INSTANCE = {
    "name": "Home._home-assistant._tcp.local.",
    "type": "_home-assistant._tcp.local.",
    "port": 8123,
    "ip_addresses": ["192.168.1.40"],
}
PRINTER = {
    "name": "printer._otherservice._tcp.local.",
    "type": "_otherservice._tcp.local.",
    "port": 631,
    "ip_addresses": ["192.168.1.30"],
}


def _pointer(service_type: str, name: str) -> DNSPointer:
    return DNSPointer(
        service_type, const._TYPE_PTR, const._CLASS_IN, const._DNS_OTHER_TTL, name
    )


def _service(name: str, port: int, host: str, address: str) -> list[Any]:
    return [
        DNSService(
            name,
            const._TYPE_SRV,
            const._CLASS_IN,
            const._DNS_OTHER_TTL,
            0,
            0,
            port,
            host,
        ),
        DNSAddress(
            host,
            const._TYPE_A,
            const._CLASS_IN,
            const._DNS_HOST_TTL,
            socket.inet_aton(address),
        ),
    ]


@pytest.fixture
async def services(hass: HomeAssistant, socket_enabled: None) -> None:
    """Set up the integration with services of two types that it looks for."""
    instance = await async_get_async_instance(hass)
    instance.zeroconf.cache.async_add_records(
        [
            _pointer("_fakeservice._tcp.local.", "lamp._fakeservice._tcp.local."),
            _pointer("_fakeservice._tcp.local.", "Bridge._fakeservice._tcp.local."),
            *_service(
                "Bridge._fakeservice._tcp.local.", 1234, "bridge.local.", "192.168.1.20"
            ),
            _pointer("_otherservice._tcp.local.", "printer._otherservice._tcp.local."),
            *_service(
                "printer._otherservice._tcp.local.",
                631,
                "printer.local.",
                "192.168.1.30",
            ),
            # No integration matches this type, but Home Assistant looks for it
            _pointer("_home-assistant._tcp.local.", "Home._home-assistant._tcp.local."),
            *_service(
                "Home._home-assistant._tcp.local.", 8123, "home.local.", "192.168.1.40"
            ),
            # Home Assistant does not look for this type
            _pointer("_unused._tcp.local.", "thing._unused._tcp.local."),
            # The name of a service must end with its type
            _pointer("_fakeservice._tcp.local.", "wrong._wrongservice._tcp.local."),
        ]
    )
    with patch.dict(
        zc_gen.ZEROCONF,
        {"_fakeservice._tcp.local.": [], "_otherservice._tcp.local.": []},
        clear=True,
    ):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()


async def _async_get_api(
    hass: HomeAssistant, hass_admin_user: MockUser, api_id: str
) -> llm.APIInstance:
    """Return an LLM API."""
    assert await async_setup_component(hass, "llm", {})
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def _async_call_tool(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    name: str,
    args: dict[str, Any] | None = None,
) -> Any:
    """Call a tool of the Home Assistant API."""
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    result = await llm_api.async_call_tool(
        llm.ToolInput(tool_name=name, tool_args=args or {})
    )
    return result.data


@pytest.mark.usefixtures("services")
async def test_tool_exposure(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_ASSIST)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert [tool.name for tool in tools] == [LIST_SERVICES_TOOL]
    assert tools[0].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )


@pytest.mark.usefixtures("services")
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param({}, [BRIDGE, INSTANCE, LAMP, PRINTER], id="all"),
        pytest.param(
            {"type": "_home-assistant._tcp.local."}, [INSTANCE], id="other_instances"
        ),
        pytest.param({"type": "_otherservice._tcp.local."}, [PRINTER], id="one_type"),
    ],
)
async def test_list_services(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    args: dict[str, Any],
    expected: list[dict[str, Any]],
) -> None:
    """Test the services of the types that are looked for are listed by name."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_SERVICES_TOOL, args)

    assert result == {"services": expected, "total": len(expected)}


@pytest.mark.usefixtures("services")
async def test_list_services_unknown_type(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a type that Home Assistant does not look for is refused."""
    with pytest.raises(
        HomeAssistantError,
        match="Home Assistant does not look for the service type '_unused._tcp.local.'",
    ):
        await _async_call_tool(
            hass, hass_admin_user, LIST_SERVICES_TOOL, {"type": "_unused._tcp.local."}
        )


@pytest.mark.usefixtures("services")
@pytest.mark.parametrize(
    ("offset", "names", "next_offset"),
    [
        pytest.param(
            0, [BRIDGE["name"], INSTANCE["name"]], {"next_offset": 2}, id="first"
        ),
        pytest.param(2, [LAMP["name"], PRINTER["name"]], {}, id="last"),
        pytest.param(4, [], {}, id="past_the_end"),
    ],
)
async def test_list_services_paging(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    offset: int,
    names: list[str],
    next_offset: dict[str, int],
) -> None:
    """Test a long list is returned in parts."""
    with patch("homeassistant.components.zeroconf.llm._MAX_SERVICES", 2):
        result = await _async_call_tool(
            hass, hass_admin_user, LIST_SERVICES_TOOL, {"offset": offset}
        )

    assert [service["name"] for service in result.pop("services")] == names
    assert result == {"total": 4, **next_offset}
