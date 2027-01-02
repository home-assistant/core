"""Tests for the ZHA LLM API."""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion
from zha.zigbee.device import (
    ClusterBindEvent,
    ClusterConfigureReportingEvent,
    DeviceConfiguredEvent,
)
from zigpy.const import SIG_EP_INPUT, SIG_EP_OUTPUT, SIG_EP_PROFILE, SIG_EP_TYPE
from zigpy.device import ZigbeeDevice
from zigpy.exceptions import ZigbeeException
import zigpy.profiles.zha
from zigpy.types.named import EUI64, NWK, ExtendedPanId
from zigpy.zcl.clusters import general
import zigpy.zdo.types as zdo_types

from homeassistant.components.zha.const import DOMAIN
from homeassistant.components.zha.helpers import get_zha_gateway, get_zha_gateway_proxy
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import device_registry as dr, llm
from homeassistant.setup import async_setup_component

GET_NETWORK_TOOL = "zha__get_network"
LIST_DEVICES_TOOL = "zha__list_devices"
GET_DEVICE_TOOL = "zha__get_device"
RECONFIGURE_DEVICE_TOOL = "zha__reconfigure_device"

IEEE_SWITCH = "01:2d:6f:00:0a:90:69:e8"
IEEE_PLUG = "01:2d:6f:00:0a:90:69:e9"
NWK_SWITCH = 0x1234
NWK_PLUG = 0xB79C
NODE_DESCRIPTOR_END_DEVICE = b"\x02@\x807\x10\x7fd\x00\x00*d\x00\x00"
NODE_DESCRIPTOR_ROUTER = b"\x01@\x8e7\x10\x7fd\x00\x00*d\x00\x00"


@pytest.fixture(autouse=True)
def required_platform_only() -> Any:
    """Only set up the switch platform to speed up tests."""
    with patch("homeassistant.components.zha.PLATFORMS", (Platform.SWITCH,)):
        yield


def _plug_device_id(hass: HomeAssistant, device_registry: dr.DeviceRegistry) -> str:
    """Return the device registry ID of the plug."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, IEEE_PLUG), get_zha_gateway_proxy(hass).config_entry.entry_id
    )
    assert device is not None
    return device.id


@pytest.fixture
async def zha_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
) -> None:
    """Set up ZHA with an available plug and an unavailable switch."""
    await setup_zha()
    gateway = get_zha_gateway(hass)
    for ieee, nwk, model, node_descriptor in (
        (IEEE_SWITCH, NWK_SWITCH, "Wall switch", NODE_DESCRIPTOR_END_DEVICE),
        (IEEE_PLUG, NWK_PLUG, "Plug", NODE_DESCRIPTOR_ROUTER),
    ):
        zigpy_device = zigpy_device_mock(
            {
                1: {
                    SIG_EP_INPUT: [general.OnOff.cluster_id, general.Basic.cluster_id],
                    SIG_EP_OUTPUT: [],
                    SIG_EP_TYPE: zigpy.profiles.zha.DeviceType.ON_OFF_SWITCH,
                    SIG_EP_PROFILE: zigpy.profiles.zha.PROFILE_ID,
                }
            },
            ieee=ieee,
            nwk=nwk,
            manufacturer="Example",
            model=model,
            node_descriptor=node_descriptor,
        )
        gateway.application_controller.devices[zigpy_device.ieee] = zigpy_device
        gateway.get_or_create_device(zigpy_device)
        await gateway.async_device_initialized(zigpy_device)
        await hass.async_block_till_done(wait_background_tasks=True)

    proxies = get_zha_gateway_proxy(hass).device_proxies
    proxies[EUI64.convert(IEEE_SWITCH)].device.available = False
    proxies[EUI64.convert(IEEE_SWITCH)].device.device.last_seen = None
    proxies[EUI64.convert(IEEE_PLUG)].device.device.last_seen = 1700000000
    device_registry.async_update_device(
        _plug_device_id(hass, device_registry), name_by_user="Coffee machine"
    )
    gateway.application_controller.topology.neighbors[EUI64.convert(IEEE_PLUG)] = [
        zdo_types.Neighbor(
            extended_pan_id=ExtendedPanId.convert("2f:73:58:bd:fe:78:91:11"),
            ieee=EUI64.convert(IEEE_SWITCH),
            nwk=NWK(NWK_SWITCH),
            device_type=zdo_types.Neighbor.DeviceType.EndDevice,
            rx_on_when_idle=zdo_types.Neighbor.RxOnWhenIdle.Off,
            relationship=zdo_types.Neighbor.Relationship.Child,
            reserved1=0,
            permit_joining=zdo_types.Neighbor.PermitJoins.Unknown,
            reserved2=0,
            depth=1,
            lqi=180,
        )
    ]
    gateway.application_controller.topology.routes[EUI64.convert(IEEE_PLUG)] = [
        zdo_types.Route(
            DstNWK=NWK(NWK_SWITCH),
            RouteStatus=zdo_types.RouteStatus.Active,
            MemoryConstrained=0,
            ManyToOne=0,
            RouteRecordRequired=0,
            Reserved=0,
            NextHop=NWK(NWK_SWITCH),
        )
    ]


async def _async_get_api(
    hass: HomeAssistant, user: MockUser, api_id: str = DOMAIN
) -> llm.APIInstance:
    """Return an LLM API."""
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=user.id),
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
    """Call a tool of the Zigbee API."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    result = await llm_api.async_call_tool(
        llm.ToolInput(tool_name=name, tool_args=args or {})
    )
    return result.data


@pytest.mark.usefixtures("zha_devices")
async def test_api(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_read_only_user: MockUser
) -> None:
    """Test the API has the tools, and only for admin users."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    assert llm_api.api.name == "Zigbee"
    tools = llm_api.tools
    read_only = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    assert {tool.name: tool.annotations for tool in tools} == {
        GET_NETWORK_TOOL: read_only,
        LIST_DEVICES_TOOL: read_only,
        GET_DEVICE_TOOL: read_only,
        RECONFIGURE_DEVICE_TOOL: llm.ToolAnnotations(
            read_only=False, destructive=True, idempotent=True, open_world=True
        ),
    }

    with pytest.raises(Unauthorized):
        await _async_get_api(hass, hass_read_only_user)


@pytest.mark.usefixtures("zha_devices")
async def test_not_in_home_assistant_api(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the tools are not in the Home Assistant API."""
    assert await async_setup_component(hass, "llm", {})
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    assert all(tool.integration != DOMAIN for tool in llm_api.tools)


@pytest.mark.usefixtures("zha_devices")
async def test_get_network(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test the network state has the counts and no network key."""
    result = await _async_call_tool(hass, hass_admin_user, GET_NETWORK_TOOL)

    assert result == snapshot
    assert result["devices"] == {
        "total": 2,
        "available": 1,
        "unavailable": 1,
        "by_type": {"EndDevice": 1, "Router": 1},
    }
    assert "key" not in str(result)


@pytest.mark.usefixtures("zha_devices")
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param(
            {},
            [
                ("Coffee machine", True, False),
                ("Coordinator Manufacturer Coordinator Model", True, True),
                ("Example Wall switch", False, False),
            ],
            id="all",
        ),
        pytest.param(
            {"unavailable_only": False},
            [
                ("Coffee machine", True, False),
                ("Coordinator Manufacturer Coordinator Model", True, True),
                ("Example Wall switch", False, False),
            ],
            id="not_unavailable_only",
        ),
        pytest.param(
            {"unavailable_only": True},
            [("Example Wall switch", False, False)],
            id="unavailable_only",
        ),
    ],
)
async def test_list_devices(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    args: dict[str, Any],
    expected: list[tuple[str, bool, bool]],
) -> None:
    """Test the devices are listed by name with their availability."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_DEVICES_TOOL, args)

    assert [
        (device["name"], device["available"], device["coordinator"])
        for device in result["devices"]
    ] == expected


@pytest.mark.usefixtures("zha_devices")
@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        pytest.param(
            0,
            {
                "names": [
                    "Coffee machine",
                    "Coordinator Manufacturer Coordinator Model",
                ],
                "total": 3,
                "next_offset": 2,
            },
            id="first_page",
        ),
        pytest.param(
            2,
            {"names": ["Example Wall switch"], "total": 3, "next_offset": None},
            id="last_page",
        ),
    ],
)
async def test_list_devices_paging(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    offset: int,
    expected: dict[str, Any],
) -> None:
    """Test a long list is returned in pages."""
    with patch("homeassistant.components.zha.llm_api._MAX_DEVICES", 2):
        result = await _async_call_tool(
            hass, hass_admin_user, LIST_DEVICES_TOOL, {"offset": offset}
        )

    assert {
        "names": [device["name"] for device in result["devices"]],
        "total": result["total"],
        "next_offset": result.get("next_offset"),
    } == expected


@pytest.mark.usefixtures("zha_devices")
async def test_list_devices_fields(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test what the list holds of a device."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_DEVICES_TOOL)

    plug = result["devices"][0]
    assert plug.pop("device_id") == _plug_device_id(hass, device_registry)
    assert plug.pop("last_seen") is not None
    assert plug == snapshot


@pytest.mark.usefixtures("zha_devices")
@pytest.mark.parametrize(
    "key", ["ieee", "ieee_upper_case", "device_id", "child_device_id"]
)
async def test_get_device(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
    key: str,
) -> None:
    """Test the details of a device by its address and by its device ID."""
    device_id = _plug_device_id(hass, device_registry)
    child_device = device_registry.async_get_or_create_child(
        config_entry_id=get_zha_gateway_proxy(hass).config_entry.entry_id,
        identifiers={(DOMAIN, f"{IEEE_PLUG}-1")},
        parent_device_id=device_id,
    )
    args = {
        "ieee": {"ieee": IEEE_PLUG},
        "ieee_upper_case": {"ieee": IEEE_PLUG.upper()},
        "device_id": {"device_id": device_id},
        "child_device_id": {"device_id": child_device.id},
    }

    result = await _async_call_tool(hass, hass_admin_user, GET_DEVICE_TOOL, args[key])

    assert result.pop("device_id") == device_id
    assert result.pop("last_seen") is not None
    assert result == snapshot(name="plug")


@pytest.mark.usefixtures("zha_devices")
async def test_last_seen(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the last seen time is in UTC, and null for a device never seen."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_DEVICES_TOOL)
    last_seen = {device["ieee"]: device["last_seen"] for device in result["devices"]}

    assert last_seen[IEEE_PLUG] == "2023-11-14T22:13:20+00:00"
    assert last_seen[IEEE_SWITCH] is None

    plug = await _async_call_tool(
        hass, hass_admin_user, GET_DEVICE_TOOL, {"ieee": IEEE_PLUG}
    )
    assert plug["last_seen"] == "2023-11-14T22:13:20+00:00"


@pytest.mark.usefixtures("zha_devices")
async def test_routes_match_devices(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a route names a device by the short address that the list returns."""
    devices = await _async_call_tool(hass, hass_admin_user, LIST_DEVICES_TOOL)
    names = {device["nwk"]: device["name"] for device in devices["devices"]}

    plug = await _async_call_tool(
        hass, hass_admin_user, GET_DEVICE_TOOL, {"ieee": IEEE_PLUG}
    )

    assert names[plug["nwk"]] == "Coffee machine"
    assert [
        (names[route["dest_nwk"]], names[route["next_hop"]]) for route in plug["routes"]
    ] == [("Example Wall switch", "Example Wall switch")]


@pytest.mark.usefixtures("zha_devices")
@pytest.mark.parametrize("tool", [GET_DEVICE_TOOL, RECONFIGURE_DEVICE_TOOL])
@pytest.mark.parametrize(
    ("args", "error"),
    [
        pytest.param({}, "exactly one", id="no_argument"),
        pytest.param(
            {"ieee": IEEE_PLUG, "device_id": "abc"}, "exactly one", id="both_arguments"
        ),
        pytest.param(
            {"ieee": "00:00:00:00:00:00:00:01"}, "not found", id="unknown_ieee"
        ),
        pytest.param({"device_id": "unknown"}, "not found", id="unknown_device_id"),
        pytest.param({"ieee": "plug"}, "not a valid Zigbee address", id="invalid_ieee"),
    ],
)
async def test_device_argument_errors(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    tool: str,
    args: dict[str, Any],
    error: str,
) -> None:
    """Test a device that does not exist and arguments that do not fit."""
    with (
        patch.object(get_zha_gateway(hass), "async_reinterview_device") as reinterview,
        pytest.raises(HomeAssistantError, match=error),
    ):
        await _async_call_tool(hass, hass_admin_user, tool, args)

    assert not reinterview.mock_calls


def _reinterview_answered(hass: HomeAssistant, address: str = IEEE_PLUG) -> None:
    """Send what a device that answers the interview makes Home Assistant report."""
    ieee = EUI64.convert(address)
    proxy = get_zha_gateway_proxy(hass).device_proxies[ieee]
    proxy.handle_zha_cluster_configure_reporting(
        ClusterConfigureReportingEvent(
            device_ieee=ieee,
            endpoint_id=1,
            cluster_id=6,
            cluster_name="On/Off",
            attributes={
                "on_off": {
                    "id": "on_off",
                    "name": "on_off",
                    "min": 0,
                    "max": 900,
                    "change": 1,
                    "status": "SUCCESS",
                }
            },
        )
    )
    proxy.handle_zha_cluster_bind(
        ClusterBindEvent(
            device_ieee=ieee,
            endpoint_id=1,
            cluster_id=6,
            cluster_name="On/Off",
            success=True,
        )
    )
    proxy.handle_zha_device_configured(DeviceConfiguredEvent(device_ieee=ieee))


@pytest.mark.usefixtures("zha_devices")
@pytest.mark.parametrize("key", ["ieee", "device_id"])
async def test_reconfigure_device(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
    key: str,
) -> None:
    """Test a device that answers the interview and is configured again."""
    gateway = get_zha_gateway(hass)
    ieee = EUI64.convert(IEEE_PLUG)
    ids = {"ieee": IEEE_PLUG, "device_id": _plug_device_id(hass, device_registry)}

    async def reinterview(_: EUI64) -> None:
        # zigpy replaces the device when the interview succeeds, and Home
        # Assistant configures the new device after the interview returns
        gateway.application_controller.devices[ieee] = Mock()
        hass.loop.call_later(0.01, _reinterview_answered, hass)

    with patch.object(
        gateway, "async_reinterview_device", side_effect=reinterview
    ) as reinterview_mock:
        result = await _async_call_tool(
            hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {key: ids[key]}
        )

    assert reinterview_mock.mock_calls == [((ieee,),)]
    assert result == snapshot(name="reconfigured")


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_devices_in_parallel(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test each call only returns the progress of its own device."""
    gateway = get_zha_gateway(hass)
    plug_ieee = EUI64.convert(IEEE_PLUG)

    with patch.object(gateway, "async_reinterview_device") as reinterview_mock:
        plug_call, switch_call = (
            hass.async_create_task(
                _async_call_tool(
                    hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {"ieee": ieee}
                )
            )
            for ieee in (IEEE_PLUG, IEEE_SWITCH)
        )
        async with asyncio.timeout(1):
            while reinterview_mock.call_count < 2:
                await asyncio.sleep(0)

        _reinterview_answered(hass, IEEE_SWITCH)
        switch = await switch_call
        assert not plug_call.done()

        get_zha_gateway_proxy(hass).device_proxies[
            plug_ieee
        ].handle_zha_device_configured(DeviceConfiguredEvent(device_ieee=plug_ieee))
        plug = await plug_call

    assert plug["completed"] is True
    assert plug["bindings"] == []
    assert plug["reporting"] == []
    assert switch["completed"] is True
    assert len(switch["bindings"]) == 1
    assert len(switch["reporting"]) == 1


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_device_no_answer(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a device that does not answer the interview."""
    gateway = get_zha_gateway(hass)
    proxy = get_zha_gateway_proxy(hass).device_proxies[EUI64.convert(IEEE_PLUG)]

    async def reinterview(ieee: EUI64) -> None:
        proxy.handle_zha_device_configured(DeviceConfiguredEvent(device_ieee=ieee))

    with patch.object(gateway, "async_reinterview_device", side_effect=reinterview):
        result = await _async_call_tool(
            hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}
        )

    assert result == {
        "ieee": IEEE_PLUG,
        "completed": True,
        "reinterviewed": False,
        "bindings": [],
        "reporting": [],
    }


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_device_timeout(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a device that is not done in time is not interrupted."""
    gateway = get_zha_gateway(hass)
    release = asyncio.Event()
    finished = False

    async def reinterview(ieee: EUI64) -> None:
        nonlocal finished
        # zigpy registers a temporary device while the device is interviewed
        gateway.application_controller.devices[ieee] = Mock()
        await release.wait()
        _reinterview_answered(hass)
        finished = True

    with (
        patch.object(gateway, "async_reinterview_device", side_effect=reinterview),
        patch("homeassistant.components.zha.llm_api._RECONFIGURE_TIMEOUT", 0),
    ):
        result = await _async_call_tool(
            hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}
        )
        assert not finished

        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert finished
    # The result does not change when the reconfiguration goes on
    assert result == {
        "ieee": IEEE_PLUG,
        "completed": False,
        "reinterviewed": False,
        "bindings": [],
        "reporting": [],
    }


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_device_end_not_reported(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the background wait ends when the end of the configuration is missed."""
    with (
        patch.object(get_zha_gateway(hass), "async_reinterview_device"),
        patch("homeassistant.components.zha.llm_api._RECONFIGURE_TIMEOUT", 0),
        patch("homeassistant.components.zha.llm_api._CONFIGURED_TIMEOUT", 0.01),
    ):
        result = await _async_call_tool(
            hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}
        )
        async with asyncio.timeout(1):
            await hass.async_block_till_done(wait_background_tasks=True)

    assert result["completed"] is False


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_device_fails_after_timeout(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failure after the timeout is logged with the device."""
    release = asyncio.Event()

    async def reinterview(_: EUI64) -> None:
        await release.wait()
        raise ZigbeeException("no answer")

    with (
        patch.object(
            get_zha_gateway(hass), "async_reinterview_device", side_effect=reinterview
        ),
        patch("homeassistant.components.zha.llm_api._RECONFIGURE_TIMEOUT", 0),
    ):
        result = await _async_call_tool(
            hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}
        )
        assert result["completed"] is False

        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        f"Zigbee device '{IEEE_PLUG}' could not be reconfigured: no answer"
        in caplog.text
    )


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_device_fails_after_cancelled_call(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failure after the tool call was cancelled is logged."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def reinterview(_: EUI64) -> None:
        started.set()
        await release.wait()
        raise ZigbeeException("no answer")

    with patch.object(
        get_zha_gateway(hass), "async_reinterview_device", side_effect=reinterview
    ):
        call = hass.async_create_task(
            _async_call_tool(
                hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}
            )
        )
        await started.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        f"Zigbee device '{IEEE_PLUG}' could not be reconfigured: no answer"
        in caplog.text
    )


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_device_unload_after_timeout(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test an unload stops a reconfiguration that is still running."""
    gateway_proxy = get_zha_gateway_proxy(hass)
    cancelled = False

    async def reinterview(_: EUI64) -> None:
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled = True
            raise

    with (
        patch.object(
            gateway_proxy.gateway, "async_reinterview_device", side_effect=reinterview
        ),
        patch("homeassistant.components.zha.llm_api._RECONFIGURE_TIMEOUT", 0),
    ):
        result = await _async_call_tool(
            hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}
        )
        assert result["completed"] is False

        await hass.config_entries.async_unload(gateway_proxy.config_entry.entry_id)
        await hass.async_block_till_done()

    assert cancelled


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_device_unload_while_waiting(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test an unload while the tool waits for the device."""
    gateway_proxy = get_zha_gateway_proxy(hass)
    started = asyncio.Event()

    async def reinterview(_: EUI64) -> None:
        started.set()
        await asyncio.Event().wait()

    with patch.object(
        gateway_proxy.gateway, "async_reinterview_device", side_effect=reinterview
    ):
        call = hass.async_create_task(
            _async_call_tool(
                hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}
            )
        )
        await started.wait()
        await hass.config_entries.async_unload(gateway_proxy.config_entry.entry_id)

        with pytest.raises(HomeAssistantError, match="was unloaded"):
            await call


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_device_error(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test an error of the interview."""
    with (
        patch.object(
            get_zha_gateway(hass),
            "async_reinterview_device",
            side_effect=TimeoutError("no response"),
        ),
        pytest.raises(
            HomeAssistantError, match="could not be reconfigured: no response"
        ),
    ):
        await _async_call_tool(
            hass, hass_admin_user, RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}
        )


@pytest.mark.usefixtures("zha_devices")
async def test_reconfigure_coordinator(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the coordinator is refused."""
    gateway = get_zha_gateway(hass)

    with (
        patch.object(gateway, "async_reinterview_device") as reinterview,
        pytest.raises(HomeAssistantError, match="coordinator cannot"),
    ):
        await _async_call_tool(
            hass,
            hass_admin_user,
            RECONFIGURE_DEVICE_TOOL,
            {"ieee": str(gateway.state.node_info.ieee)},
        )

    assert not reinterview.mock_calls


@pytest.mark.usefixtures("zha_devices")
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (GET_NETWORK_TOOL, {}),
        (LIST_DEVICES_TOOL, {}),
        (GET_DEVICE_TOOL, {"ieee": IEEE_PLUG}),
        (RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}),
    ],
)
async def test_setup_failed(
    hass: HomeAssistant, hass_admin_user: MockUser, tool: str, args: dict[str, str]
) -> None:
    """Test the tools when the gateway is left from a failed setup."""
    config_entry = get_zha_gateway_proxy(hass).config_entry
    config_entry.mock_state(hass, ConfigEntryState.SETUP_ERROR)

    with pytest.raises(HomeAssistantError, match="not loaded"):
        await _async_call_tool(hass, hass_admin_user, tool, args)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (GET_NETWORK_TOOL, {}),
        (LIST_DEVICES_TOOL, {}),
        (GET_DEVICE_TOOL, {"ieee": IEEE_PLUG}),
        (RECONFIGURE_DEVICE_TOOL, {"ieee": IEEE_PLUG}),
    ],
)
async def test_network_not_loaded(
    hass: HomeAssistant, hass_admin_user: MockUser, tool: str, args: dict[str, str]
) -> None:
    """Test the tools without a loaded Zigbee network."""
    assert await async_setup_component(hass, DOMAIN, {})

    with pytest.raises(HomeAssistantError, match="not loaded"):
        await _async_call_tool(hass, hass_admin_user, tool, args)
