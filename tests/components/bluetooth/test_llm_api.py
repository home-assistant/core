"""Tests for the Bluetooth LLM API."""

from datetime import datetime, timedelta
import time
from typing import Any
from unittest.mock import patch

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from habluetooth import BaseHaScanner
import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.components.bluetooth import (
    HCI0_SOURCE_ADDRESS,
    HCI1_SOURCE_ADDRESS,
    generate_advertisement_data,
    generate_ble_device,
    inject_advertisement_with_time_and_source_connectable,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import DOMAIN
from homeassistant.components.bluetooth.manager import HomeAssistantBluetoothManager
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

LIST_SCANNERS_TOOL = "bluetooth__list_scanners"
LIST_DEVICES_TOOL = "bluetooth__list_devices"
GET_DEVICE_TOOL = "bluetooth__get_device"

ADDRESS_NEAR = "44:44:33:11:23:AB"
ADDRESS_FAR = "44:44:33:11:23:45"
PROXY_SOURCE_ADDRESS = "AA:BB:CC:DD:EE:99"


class MockScanner(BaseHaScanner):
    """A scanner that hears the devices it is given."""

    def __init__(self, source: str, adapter: str, connectable: bool) -> None:
        """Initialize the scanner."""
        super().__init__(source, adapter)
        self.connectable = connectable
        self.heard: dict[str, tuple[BLEDevice, AdvertisementData]] = {}

    @property
    def discovered_devices(self) -> list[BLEDevice]:
        """Return the discovered devices."""
        return [device for device, _ in self.heard.values()]

    @property
    def discovered_devices_and_advertisement_data(
        self,
    ) -> dict[str, tuple[BLEDevice, AdvertisementData]]:
        """Return the discovered devices and their advertisement data."""
        return self.heard

    @property
    def discovered_addresses(self) -> list[str]:
        """Return the discovered addresses."""
        return list(self.heard)

    def get_discovered_device_advertisement_data(
        self, address: str
    ) -> tuple[BLEDevice, AdvertisementData] | None:
        """Return the advertisement data of a discovered device."""
        return self.heard.get(address)


@pytest.fixture
def scanners(hass: HomeAssistant, enable_bluetooth: None) -> None:
    """Set up an adapter and a proxy that hear two devices."""
    adapter = MockScanner(HCI1_SOURCE_ADDRESS, "hci1", True)
    proxy = MockScanner(PROXY_SOURCE_ADDRESS, "proxy", False)
    bluetooth.async_register_scanner(hass, adapter, connection_slots=3)
    bluetooth.async_register_scanner(hass, proxy)

    for scanner, address, name, rssi in (
        (adapter, ADDRESS_NEAR, "Thermometer", -60),
        (proxy, ADDRESS_NEAR, "Thermometer", -85),
        (proxy, ADDRESS_FAR, "Plant sensor", -90),
    ):
        device = generate_ble_device(address, name)
        advertisement = generate_advertisement_data(
            local_name=name,
            rssi=rssi,
            manufacturer_data={1177: b"\x01\x02"},
            service_uuids=["0000fe95-0000-1000-8000-00805f9b34fb"],
        )
        scanner.heard[address] = (device, advertisement)
        inject_advertisement_with_time_and_source_connectable(
            hass,
            device,
            advertisement,
            time.monotonic(),
            scanner.source,
            scanner.connectable,
        )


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
    """Call a tool of the Bluetooth API."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    result = await llm_api.async_call_tool(
        llm.ToolInput(tool_name=name, tool_args=args or {})
    )
    return result.data


@pytest.mark.usefixtures("scanners")
async def test_api(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_read_only_user: MockUser
) -> None:
    """Test the API has the tools, and only for admin users."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    assert llm_api.api.name == "Bluetooth"
    tools = llm_api.tools
    assert [tool.name for tool in tools] == [
        LIST_SCANNERS_TOOL,
        LIST_DEVICES_TOOL,
        GET_DEVICE_TOOL,
    ]
    assert all(
        tool.annotations
        == llm.ToolAnnotations(
            read_only=True, destructive=False, idempotent=True, open_world=False
        )
        for tool in tools
    )

    with pytest.raises(Unauthorized):
        await _async_get_api(hass, hass_read_only_user)


@pytest.mark.usefixtures("scanners")
async def test_not_in_home_assistant_api(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the tools are not in the Home Assistant API."""
    assert await async_setup_component(hass, "llm", {})
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    assert all(tool.integration != DOMAIN for tool in llm_api.tools)


@pytest.mark.usefixtures("scanners")
async def test_list_scanners(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test the scanners are listed with their devices and slots."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_SCANNERS_TOOL)

    scanners = {scanner["source"]: scanner for scanner in result["scanners"]}
    assert all(
        isinstance(scanner.pop("seconds_since_last_detection"), int)
        for scanner in scanners.values()
    )
    assert scanners[HCI1_SOURCE_ADDRESS] == snapshot(name="adapter")
    assert scanners[PROXY_SOURCE_ADDRESS] == snapshot(name="proxy")
    assert scanners[HCI1_SOURCE_ADDRESS]["connection_slots"] == {"total": 3, "free": 3}
    assert scanners[PROXY_SOURCE_ADDRESS]["connection_slots"] is None


@pytest.mark.usefixtures("scanners")
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param(
            {},
            [
                (ADDRESS_NEAR, -60, HCI1_SOURCE_ADDRESS),
                (ADDRESS_FAR, -90, PROXY_SOURCE_ADDRESS),
            ],
            id="all",
        ),
        pytest.param(
            {"scanner": PROXY_SOURCE_ADDRESS},
            [(ADDRESS_FAR, -90, PROXY_SOURCE_ADDRESS)],
            id="one_scanner",
        ),
        pytest.param(
            {"scanner": HCI0_SOURCE_ADDRESS}, [], id="scanner_without_devices"
        ),
    ],
)
async def test_list_devices(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    args: dict[str, Any],
    expected: list[tuple[str, int, str]],
) -> None:
    """Test the devices are listed with the strongest signal first."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_DEVICES_TOOL, args)

    assert [
        (device["address"], device["rssi"], device["scanner"])
        for device in result["devices"]
    ] == expected
    assert result["total"] == len(expected)
    assert "next_offset" not in result


@pytest.mark.usefixtures("scanners")
async def test_list_devices_fields(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test what the list holds of a device, without the advertisement data."""
    result = await _async_call_tool(hass, hass_admin_user, LIST_DEVICES_TOOL)

    device = result["devices"][0]
    last_seen = datetime.fromisoformat(device.pop("last_seen"))
    assert abs(dt_util.utcnow() - last_seen) < timedelta(seconds=10)
    assert device == snapshot
    assert "0102" not in str(result)


@pytest.mark.usefixtures("scanners")
@pytest.mark.parametrize(
    ("offset", "addresses", "next_offset"),
    [
        pytest.param(0, [ADDRESS_NEAR], {"next_offset": 1}, id="first_page"),
        pytest.param(1, [ADDRESS_FAR], {}, id="last_page"),
        pytest.param(2, [], {}, id="past_the_end"),
    ],
)
async def test_list_devices_paging(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    offset: int,
    addresses: list[str],
    next_offset: dict[str, int],
) -> None:
    """Test the devices come in pages."""
    with patch("homeassistant.components.bluetooth.llm_api._MAX_DEVICES", 1):
        result = await _async_call_tool(
            hass, hass_admin_user, LIST_DEVICES_TOOL, {"offset": offset}
        )

    assert [device["address"] for device in result.pop("devices")] == addresses
    assert result == {"total": 2, **next_offset}


@pytest.mark.usefixtures("scanners")
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        pytest.param(LIST_DEVICES_TOOL, {}, id="list"),
        pytest.param(GET_DEVICE_TOOL, {"address": ADDRESS_NEAR}, id="get"),
    ],
)
async def test_last_seen_restored(
    hass: HomeAssistant, hass_admin_user: MockUser, tool: str, args: dict[str, Any]
) -> None:
    """Test a device that was not heard since the start has no last seen time."""
    with patch.object(
        HomeAssistantBluetoothManager, "async_advertisement_restored", return_value=True
    ):
        result = await _async_call_tool(hass, hass_admin_user, tool, args)

    assert result.get("devices", [result])[0]["last_seen"] is None


@pytest.mark.usefixtures("scanners")
@pytest.mark.parametrize(
    "address",
    [
        pytest.param(ADDRESS_NEAR, id="upper_case"),
        pytest.param(ADDRESS_NEAR.lower(), id="lower_case"),
    ],
)
async def test_get_device(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    snapshot: SnapshotAssertion,
    address: str,
) -> None:
    """Test every scanner that hears a device is returned, the best one first."""
    result = await _async_call_tool(
        hass, hass_admin_user, GET_DEVICE_TOOL, {"address": address}
    )

    assert result.pop("reachability")
    assert result.pop("last_seen")
    assert result == snapshot(name="near")
    assert [(scanner["source"], scanner["rssi"]) for scanner in result["scanners"]] == [
        (HCI1_SOURCE_ADDRESS, -60),
        (PROXY_SOURCE_ADDRESS, -85),
    ]


@pytest.mark.usefixtures("scanners")
async def test_get_device_not_in_range(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a device that no scanner hears."""
    with pytest.raises(HomeAssistantError, match="No scanner hears"):
        await _async_call_tool(
            hass, hass_admin_user, GET_DEVICE_TOOL, {"address": "00:00:00:00:00:99"}
        )
