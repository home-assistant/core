"""Shared fixtures for EARN-E P1 Meter tests."""

from collections.abc import Callable, Generator
from ipaddress import ip_address
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from earn_e_p1 import EarnEP1Device, PacketType
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.earn_e_p1.const import CONF_SERIAL, DOMAIN
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

MOCK_HOST = "192.168.1.100"
MOCK_HOST_2 = "192.168.1.101"
MOCK_NEW_HOST = "192.168.1.200"
# The dongle uses its Wi-Fi MAC address as serial; DHCP reports it lowercase.
MOCK_SERIAL = "A0F262123456"
MOCK_SERIAL_2 = "A0F262125678"
MOCK_MAC = "a0f262123456"
MOCK_FORMATTED_MAC = "a0:f2:62:12:34:56"
# Devices announce themselves as "Energiemonitor-<4 hex>"; DHCP lowercases it.
MOCK_HOSTNAME = "energiemonitor-d674"

MOCK_DEVICE_DATA: dict[str, Any] = {
    "power_delivered": 2.5,
    "power_returned": 0.0,
    "voltage_l1": 230.1,
    "voltage_l2": 229.8,
    "voltage_l3": 231.5,
    "current_l1": 10.87,
    "current_l2": 8.2,
    "current_l3": 4.35,
    "energy_delivered_tariff1": 12345.678,
    "energy_delivered_tariff2": 6789.012,
    "energy_returned_tariff1": 100.0,
    "energy_returned_tariff2": 50.0,
    "gas_delivered": 1234.567,
    "wifiRSSI": -65,
}

DHCP_DISCOVERY = DhcpServiceInfo(
    ip=MOCK_HOST,
    hostname=MOCK_HOSTNAME,
    macaddress=MOCK_MAC,
)

ZEROCONF_DISCOVERY = ZeroconfServiceInfo(
    ip_address=ip_address(MOCK_HOST),
    ip_addresses=[ip_address(MOCK_HOST)],
    hostname="p1dongle-d674.local.",
    name="P1Dongle-D674._p1dongle._udp.local.",
    port=None,
    type="_p1dongle._udp.local.",
    properties={
        "serial": MOCK_SERIAL,
        "product": "P1Dongle",
        "manufacturer": "EARN-E",
    },
)


def trigger_callback(
    mock_listener: MagicMock,
    device_data: dict[str, Any] | None = None,
    seen_packet_types: set[PacketType] | None = None,
    model: str | None = "P1 Meter",
    sw_version: str | None = "1.0.0",
) -> None:
    """Trigger the registered listener callback with device data."""
    if device_data is None:
        device_data = MOCK_DEVICE_DATA
    if seen_packet_types is None:
        seen_packet_types = set(PacketType)
    callback = mock_listener.register.call_args[0][1]
    device = EarnEP1Device(host=MOCK_HOST, serial=MOCK_SERIAL)
    device.model = model
    device.sw_version = sw_version
    device.data = device_data
    device.seen_packet_types = seen_packet_types
    callback(device, device_data)


@pytest.fixture(autouse=True)
def mock_listener() -> Generator[MagicMock]:
    """Mock EarnEP1Listener to avoid real UDP sockets."""
    with patch(
        "homeassistant.components.earn_e_p1.EarnEP1Listener", autospec=True
    ) as mock_cls:
        instance = mock_cls.return_value
        instance.start = AsyncMock()
        instance.stop = AsyncMock()
        instance.register = MagicMock()
        instance.unregister = MagicMock()
        instance.discover = AsyncMock(return_value=[])
        instance.validate = AsyncMock(return_value=None)
        yield instance


@pytest.fixture
def send_packet(mock_listener: MagicMock) -> Callable[[dict[str, Any]], None]:
    """Send packets that add up in one device per registration, like the library."""
    devices: dict[Callable[[EarnEP1Device, dict[str, Any]], None], EarnEP1Device] = {}

    def register(
        host: str, callback: Callable[[EarnEP1Device, dict[str, Any]], None]
    ) -> None:
        devices[callback] = EarnEP1Device(host=host)

    def send(packet: dict[str, Any]) -> None:
        for callback, device in list(devices.items()):
            if "power_delivered" in packet:
                device.seen_packet_types.add(PacketType.REALTIME)
            if "energy_delivered_tariff1" in packet:
                device.seen_packet_types.add(PacketType.TELEGRAM)
            if device.serial is None:
                device.serial = packet.get("serial")
            device.model = packet.get("model", device.model)
            device.sw_version = packet.get("swVersion", device.sw_version)
            device.data.update(packet)
            callback(device, packet)

    mock_listener.register.side_effect = register
    return send


@pytest.fixture
def mock_config_entry(
    hass: HomeAssistant, request: pytest.FixtureRequest
) -> MockConfigEntry:
    """Create a mock config entry, optionally extended with indirect data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"EARN-E P1 ({MOCK_HOST})",
        data={CONF_HOST: MOCK_HOST, CONF_SERIAL: MOCK_SERIAL}
        | getattr(request, "param", {}),
        unique_id=MOCK_SERIAL,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def mock_config_entry_2(hass: HomeAssistant) -> MockConfigEntry:
    """Create a mock config entry for a second meter."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"EARN-E P1 ({MOCK_HOST_2})",
        data={CONF_HOST: MOCK_HOST_2, CONF_SERIAL: MOCK_SERIAL_2},
        unique_id=MOCK_SERIAL_2,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Patch async_setup_entry to avoid real setup in config flow tests."""
    with patch(
        "homeassistant.components.earn_e_p1.async_setup_entry", return_value=None
    ) as mock:
        yield mock
