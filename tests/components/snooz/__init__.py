"""Tests for the Snooz component."""

from dataclasses import dataclass
from unittest.mock import patch

from pysnooz import SnoozDeviceState, parse_snooz_advertisement, turn_off
from pysnooz.testing import MockSnoozDevice
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    generate_ble_device,
    inject_bluetooth_service_info,
)

from homeassistant.components.snooz.const import CONF_FIRMWARE_VERSION, DOMAIN
from homeassistant.const import CONF_ADDRESS, CONF_MODEL, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.bluetooth import BluetoothServiceInfo

TEST_ADDRESS = "00:00:00:00:AB:CD"
TEST_SNOOZ_LOCAL_NAME = "Snooz-ABCD"
TEST_SNOOZ_DISPLAY_NAME = "Snooz ABCD"
TEST_PAIRING_TOKEN = "deadbeefdeadbeef"
# what the SNOOZ_SERVICE_INFO_* advertisements parse to, as stored in the entry
TEST_MODEL = 1  # SnoozDeviceModel.ORIGINAL
TEST_FIRMWARE_VERSION = 2  # SnoozFirmwareVersion.V2

NOT_SNOOZ_SERVICE_INFO = BluetoothServiceInfo(
    name="Definitely not snooz",
    address=TEST_ADDRESS,
    rssi=-63,
    manufacturer_data={3234: b"\x00\x01"},
    service_data={},
    service_uuids=[],
    source="local",
)

TEST_BREEZ_ADDRESS = "00:00:00:00:0B:FA"
TEST_BREEZ_DISPLAY_NAME = "Breez 0BFA"

# A Breez advertises its name and manufacturer data but no service UUIDs
BREEZ_SERVICE_INFO = BluetoothServiceInfo(
    name="Breez-0BFA",
    address=TEST_BREEZ_ADDRESS,
    rssi=-63,
    manufacturer_data={65552: bytes([0x14]) + bytes([0] * 8)},
    service_data={},
    service_uuids=[],
    source="local",
)

TEST_PRO_ADDRESS = "00:00:00:00:EF:22"

# A Pro advertises the Snooz name with newer firmware than an original
PRO_SERVICE_INFO = BluetoothServiceInfo(
    name="Snooz-EF22",
    address=TEST_PRO_ADDRESS,
    rssi=-63,
    manufacturer_data={65552: bytes([0x14]) + bytes([0] * 8)},
    service_data={},
    service_uuids=[],
    source="local",
)

SNOOZ_SERVICE_INFO_PAIRING = BluetoothServiceInfo(
    name=TEST_SNOOZ_LOCAL_NAME,
    address=TEST_ADDRESS,
    rssi=-63,
    manufacturer_data={65552: bytes([5]) + bytes.fromhex(TEST_PAIRING_TOKEN)},
    service_uuids=[
        "80c37f00-cc16-11e4-8830-0800200c9a66",
        "90759319-1668-44da-9ef3-492d593bd1e5",
    ],
    service_data={},
    source="local",
)

SNOOZ_SERVICE_INFO_NOT_PAIRING = BluetoothServiceInfo(
    name=TEST_SNOOZ_LOCAL_NAME,
    address=TEST_ADDRESS,
    rssi=-63,
    manufacturer_data={65552: bytes([4]) + bytes([0] * 8)},
    service_uuids=[
        "80c37f00-cc16-11e4-8830-0800200c9a66",
        "90759319-1668-44da-9ef3-492d593bd1e5",
    ],
    service_data={},
    source="local",
)

# Some Bluetooth stacks report the name stored in the device name characteristic
# ("Snooz") instead of the advertised name ("Snooz-XXXX") after connecting
SNOOZ_SERVICE_INFO_CHARACTERISTIC_NAME = BluetoothServiceInfo(
    name="Snooz",
    address=TEST_ADDRESS,
    rssi=-63,
    manufacturer_data={65552: bytes([4]) + bytes([0] * 8)},
    service_uuids=[
        "80c37f00-cc16-11e4-8830-0800200c9a66",
        "90759319-1668-44da-9ef3-492d593bd1e5",
    ],
    service_data={},
    source="local",
)


@dataclass
class SnoozFixture:
    """Snooz test fixture."""

    entry: MockConfigEntry
    device: MockSnoozDevice


async def create_mock_snooz(
    connected: bool = True,
    initial_state: SnoozDeviceState = SnoozDeviceState(on=False, volume=0),
    service_info: BluetoothServiceInfo = SNOOZ_SERVICE_INFO_PAIRING,
) -> MockSnoozDevice:
    """Create a mock device from the advertisement of the model to mock."""

    ble_device = generate_ble_device(TEST_ADDRESS, TEST_SNOOZ_LOCAL_NAME)
    advertisement = parse_snooz_advertisement(service_info)
    assert advertisement is not None
    device = MockSnoozDevice(ble_device, advertisement, initial_state=initial_state)

    # execute a command to initiate the connection
    if connected is True:
        await device.async_execute_command(turn_off())

    return device


async def create_mock_snooz_config_entry(
    hass: HomeAssistant, device: MockSnoozDevice
) -> MockConfigEntry:
    """Create a mock config entry."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TEST_ADDRESS,
        minor_version=2,
        data={
            CONF_ADDRESS: TEST_ADDRESS,
            CONF_TOKEN: TEST_PAIRING_TOKEN,
            CONF_MODEL: device.model.value,
            CONF_FIRMWARE_VERSION: device.firmware_version.value,
        },
    )
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(hass, SNOOZ_SERVICE_INFO_NOT_PAIRING)

    with patch(
        "homeassistant.components.snooz.SnoozDevice", return_value=device
    ) as mock_snooz_device:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert mock_snooz_device.call_args.args[1].password == TEST_PAIRING_TOKEN

    return entry
