"""Common fixtures for the BLE Battery Management System integration tests."""

from collections.abc import Awaitable, Buffer, Callable, Iterable
import logging
from typing import Final, TypedDict, override
from uuid import UUID

from aiobmsble import BMSConfig, BMSInfo, BMSSample
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import MatcherPattern
from aiobmsble.utils import load_bms_plugins
from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.backends.service import BleakGATTServiceCollection
from bleak.exc import BleakError
from bleak.uuids import normalize_uuid_str
from home_assistant_bluetooth import SOURCE_LOCAL, BluetoothServiceInfoBleak
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    generate_ble_device,
)

from homeassistant.components.bms_ble.const import DOMAIN

LOGGER: logging.Logger = logging.getLogger(__name__)


@pytest.fixture(params=[False, True])
def bool_fixture(request: pytest.FixtureRequest) -> bool:
    """Return False, True for tests."""
    return request.param


@pytest.fixture(
    params=[
        bms.__name__.rsplit(".", 1)[-1]
        for bms in sorted(
            load_bms_plugins(), key=lambda plugin: getattr(plugin, "__name__", "")
        )
    ]
)
def bms_fixture(request: pytest.FixtureRequest) -> str:
    """Return all possible BMS variants."""
    return request.param


@pytest.fixture
def patch_default_bleak_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch BleakClient to a mock as BT is not available.

    required because BTdiscovery cannot be used to generate a BleakClient in async_setup()
    """
    monkeypatch.setattr("aiobmsble.basebms.BleakClient", MockBleakClient)


@pytest.fixture
def patch_entity_enabled_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch Entity.entity_registry_enabled_default to always return True."""

    monkeypatch.setattr(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        lambda _: True,
    )


@pytest.fixture
def bt_discovery() -> BluetoothServiceInfoBleak:
    """Return a valid Bluetooth object for testing."""

    class _DiscoveryData(TypedDict):
        name: str
        address: str
        service_uuids: list[str]
        rssi: int
        tx_power: int

    data: Final[_DiscoveryData] = {
        "name": "SmartBat-B12345",
        "address": "cc:cc:cc:cc:cc:cc",
        "service_uuids": ["0000fff0-0000-1000-8000-00805f9b34fb"],
        "rssi": -61,
        "tx_power": -76,
    }

    return BluetoothServiceInfoBleak(
        name=data["name"],
        address=data["address"],
        device=generate_ble_device(
            address=data["address"],
            name=data["name"],
        ),
        rssi=data["rssi"],
        service_uuids=data["service_uuids"],
        manufacturer_data={},
        service_data={},
        advertisement=generate_advertisement_data(
            local_name=data["name"],
            service_uuids=data["service_uuids"],
            rssi=data["rssi"],
            tx_power=data["tx_power"],
        ),
        source=SOURCE_LOCAL,
        connectable=True,
        time=0,
        tx_power=data["tx_power"],
    )


# use inject_bluetooth_service_info
@pytest.fixture
def bt_discovery_notsupported() -> BluetoothServiceInfoBleak:
    """Return a Bluetooth object that describes a not supported device."""
    return BluetoothServiceInfoBleak(
        name="random",  # not supported name
        address="cc:cc:cc:cc:cc:cc",
        device=generate_ble_device(
            address="cc:cc:cc:cc:cc:cc",
            name="random",
        ),
        rssi=-61,
        service_uuids=[
            "b42e1c08-ade7-11e4-89d3-123b93f75cba",
        ],
        manufacturer_data={},
        service_data={},
        advertisement=generate_advertisement_data(local_name="random"),
        source="local",
        connectable=True,
        time=0,
        tx_power=-76,
    )


def mock_config(
    bms: str = "dummy_bms",
    unique_id: str | None = "cc:cc:cc:cc:cc:cc",
) -> MockConfigEntry:
    """Return a Mock of the HA entity config (latest version)."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=0,
        unique_id=unique_id,
        data={"type": f"aiobmsble.bms.{bms}"},
        title=f"config_test_{bms}",
    )


class MockBMS(BaseBMS):
    """Mock Battery Management System."""

    INFO: BMSInfo = {"manufacturer": "Mock Manufacturer", "model": "MockBMS"}

    def __init__(
        self, exc: Exception | None = None, ret_value: BMSSample | None = None
    ) -> None:
        """Initialize BMS."""
        super().__init__(
            generate_ble_device(address="", details={"path": None}),
            BMSConfig(keep_alive=True),
        )
        LOGGER.debug("%s init(), Test except: %s", MockBMS.bms_descr(), str(exc))
        self._exception: Exception | None = exc
        self._ret_value: BMSSample = (
            ret_value
            if ret_value is not None
            else {
                "voltage": 13,
                "current": 1.7,
                "cycle_charge": 19,
                "cycles": 23,
            }
        )  # set fixed values for dummy battery

    @staticmethod
    def matcher_dict_list() -> list[MatcherPattern]:
        """Provide BluetoothMatcher definition."""
        return [{"local_name": "mock", "connectable": True}]

    @staticmethod
    def uuid_services() -> tuple[str, ...]:
        """Return list of services required by BMS."""
        return (normalize_uuid_str("cafe"),)

    @staticmethod
    def uuid_rx() -> str:
        """Return characteristic that provides notification/read property."""
        return "feed"

    @staticmethod
    def uuid_tx() -> str:
        """Return characteristic that provides write property."""
        return "cafe"

    def _notification_handler(
        self, sender: BleakGATTCharacteristic, data: bytearray
    ) -> None:
        """Retrieve BMS data update."""

    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._connect()

        if self._exception:
            raise self._exception

        return self._ret_value


class MockBleakClient(BleakClient):
    """Mock bleak client."""

    def __init__(
        self,
        address_or_ble_device: BLEDevice,
        disconnected_callback: Callable[[BleakClient], None] | None,
        services: Iterable[str] | None = None,
        **kwargs,
    ) -> None:
        """Mock init."""
        LOGGER.debug("MockBleakClient init")
        super().__init__(
            address_or_ble_device.address
        )  # call with address to avoid backend resolving
        self._connected: bool = False
        self._notify_callback: (
            Callable[[BleakGATTCharacteristic, bytearray], Awaitable[None] | None]
            | None
        ) = None
        self._disconnect_callback: Callable[[BleakClient], None] | None = (
            disconnected_callback
        )
        self._ble_device: BLEDevice = address_or_ble_device
        self._services: Iterable[str] | None = services

    @property
    @override
    def address(self) -> str:
        """Return device address."""
        return self._ble_device.address

    @property
    @override
    def is_connected(self) -> bool:
        """Mock connected."""
        return self._connected

    @property
    @override
    def services(self) -> BleakGATTServiceCollection:
        """Mock GATT services."""
        return BleakGATTServiceCollection()

    @override
    async def connect(self, *_args, **_kwargs) -> None:
        """Mock connect."""
        assert not self._connected, "connect called, but client already connected."
        LOGGER.debug("MockBleakClient connecting %s", self._ble_device.address)
        self._connected = True

    @override
    async def start_notify(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        callback: Callable[
            [BleakGATTCharacteristic, bytearray], Awaitable[None] | None
        ],
        **kwargs,
    ) -> None:
        """Mock start_notify."""
        LOGGER.debug("MockBleakClient start_notify for %s", char_specifier)
        assert self._connected, "start_notify called, but client not connected."
        self._notify_callback = callback

    @override
    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Mock write GATT characteristics."""
        LOGGER.debug(
            "MockBleakClient write_gatt_char %s, data: %s", char_specifier, data
        )
        assert self._connected, "write_gatt_char called, but client not connected."

    @override
    async def read_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        **kwargs,
    ) -> bytearray:
        """Mock read GATT characteristics."""
        LOGGER.debug("MockBleakClient read_gatt_char %s", char_specifier)
        assert self._connected, "read_gatt_char called, but client not connected."
        return bytearray()

    @override
    async def disconnect(self) -> None:
        """Mock disconnect."""

        LOGGER.debug("MockBleakClient disconnecting %s", self._ble_device.address)
        self._connected = False
        if self._disconnect_callback is not None:
            self._disconnect_callback(self)


async def mock_update_min(_self) -> BMSSample:
    """Minimal version of a BMS update to mock initial coordinator update."""
    return {"voltage": 12.3, "battery_charging": False}


async def mock_update_full(self) -> BMSSample:
    """Include optional sensors for BMS update to mock initial coordinator update."""
    return await mock_update_min(self) | {
        "problem": False,
        "balancer": 0x0,
        "battery_charging": True,
        "battery_health": 73,
        "chrg_mosfet": False,
        "dischrg_mosfet": False,
        "heater": False,
    }


async def mock_exception(_self) -> BMSSample:
    """Failing version of a BMS update to mock initial coordinator update."""
    raise BleakError


async def mock_devinfo_min(_self) -> BMSInfo:
    """Minimal version of a BMS device info to mock initial coordinator update."""
    return {"manufacturer": "Mock manufacturer"}
