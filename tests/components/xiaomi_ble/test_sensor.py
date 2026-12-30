"""Test Xiaomi BLE sensors."""

from collections.abc import Generator
from datetime import timedelta
import time
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.components.bluetooth import (
    inject_bluetooth_service_info_bleak,
    patch_all_discovered_devices,
    patch_bluetooth_time,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.bluetooth import (
    FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS,
)
from homeassistant.components.sensor import SensorEntityCapabilityAttribute
from homeassistant.components.xiaomi_ble.const import CONF_SLEEPY_DEVICE, DOMAIN
from homeassistant.const import (
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import (
    HHCCJCY10_SERVICE_INFO,
    MISCALE_S400_PACKET2_SERVICE_INFO,
    MISCALE_S400_SERVICE_INFO,
    MISCALE_V1_SERVICE_INFO,
    MISCALE_V2_SERVICE_INFO,
    MMC_T201_1_SERVICE_INFO,
    make_advertisement,
)


@pytest.fixture
def mock_platforms() -> Generator[None]:
    """Only set up the sensor platform."""
    with patch("homeassistant.components.xiaomi_ble.PLATFORMS", [Platform.SENSOR]):
        yield


async def test_sensors(hass: HomeAssistant) -> None:
    """Test setting up creates the sensors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="00:81:F9:DD:6F:C1",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(hass, MMC_T201_1_SERVICE_INFO)
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 2

    temp_sensor = hass.states.get("sensor.baby_thermometer_6fc1_temperature")
    temp_sensor_attribtes = temp_sensor.attributes
    assert temp_sensor.state == "36.431621704"
    assert (
        temp_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Baby Thermometer 6FC1 Temperature"
    )
    assert temp_sensor_attribtes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°C"
    assert (
        temp_sensor_attribtes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == "measurement"
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_xiaomi_formaldeyhde(hass: HomeAssistant) -> None:
    """Make sure that formldehyde sensors are correctly mapped."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="C4:7C:8D:6A:3E:7A",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0

    # WARNING: This test data is synthetic, rather than captured from a real device
    # obj type is 0x1010, payload len is 0x2 and payload is 0xf400
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A", b"q \x5d\x01iz>j\x8d|\xc4\r\x10\x10\x02\xf4\x00"
        ),
    )

    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 1

    sensor = hass.states.get("sensor.smart_flower_pot_3e7a_formaldehyde")
    sensor_attr = sensor.attributes
    assert sensor.state == "2.44"
    assert (
        sensor_attr[EntityStateAttribute.FRIENDLY_NAME]
        == "Smart Flower Pot 3E7A Formaldehyde"
    )
    assert sensor_attr[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "mg/m³"
    assert sensor_attr[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_xiaomi_consumable(hass: HomeAssistant) -> None:
    """Make sure that consumable sensors are correctly mapped."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="C4:7C:8D:6A:3E:7A",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0

    # WARNING: This test data is synthetic, rather than captured from a real device
    # obj type is 0x1310, payload len is 0x2 and payload is 0x6000
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A", b"q \x5d\x01iz>j\x8d|\xc4\r\x13\x10\x02\x60\x00"
        ),
    )

    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 1

    sensor = hass.states.get("sensor.smart_flower_pot_3e7a_consumable")
    sensor_attr = sensor.attributes
    assert sensor.state == "96"
    assert (
        sensor_attr[EntityStateAttribute.FRIENDLY_NAME]
        == "Smart Flower Pot 3E7A Consumable"
    )
    assert sensor_attr[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "%"
    assert sensor_attr[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_xiaomi_score(hass: HomeAssistant) -> None:
    """Make sure that score sensors are correctly mapped."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="ED:DE:34:3F:48:0C",
        data={"bindkey": "1330b99cded13258acc391627e9771f7"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "ED:DE:34:3F:48:0C",
            b"\x48\x58\x06\x08\xc9H\x0e\xf1\x12\x81\x07\x973\xfc\x14\x00\x00VD\xdbA",
        ),
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 2

    sensor = hass.states.get("sensor.smart_toothbrush_480c_score")

    sensor_attr = sensor.attributes
    assert sensor.state == "83"
    assert (
        sensor_attr[EntityStateAttribute.FRIENDLY_NAME] == "Smart Toothbrush 480C Score"
    )
    assert sensor_attr[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_xiaomi_co2(hass: HomeAssistant) -> None:
    """Make sure that CO₂ sensors are correctly mapped."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="A4:C1:38:12:34:56",
        data={"bindkey": "00112233445566778899aabbccddeeff"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    # Synthetic MHO-H413 advertisement from xiaomi-ble PR #414.
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "A4:C1:38:12:34:56", bytes.fromhex("4859df6b1dd05f180cf9000000db1511b4")
        ),
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 1

    sensor = hass.states.get("sensor.co2_monitor_lite_3456_carbon_dioxide")

    sensor_attr = sensor.attributes
    assert sensor.state == "951"
    assert sensor_attr[EntityStateAttribute.DEVICE_CLASS] == "carbon_dioxide"
    assert sensor_attr[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "ppm"
    assert sensor_attr[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_platforms")
async def test_xiaomi_battery_voltage(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Make sure that battery voltage sensors are correctly mapped."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="C4:7C:8D:6A:3E:7A",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # WARNING: This test data is synthetic, rather than captured from a real device
    # obj type is 0x0a10, payload len is 0x2 and payload is 0x6400
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A", b"q \x5d\x01iz>j\x8d|\xc4\r\x0a\x10\x02\x64\x00"
        ),
    )

    await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_platforms")
async def test_xiaomi_hhccjcy01(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test HHCCJCY01 multiple advertisements.

    This device has multiple advertisements before all sensors are visible.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="C4:7C:8D:6A:3E:7A",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A", b"q \x98\x00fz>j\x8d|\xc4\r\x07\x10\x03\x00\x00\x00"
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A", b"q \x98\x00hz>j\x8d|\xc4\r\t\x10\x02W\x02"
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A", b"q \x98\x00Gz>j\x8d|\xc4\r\x08\x10\x01@"
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A", b"q \x98\x00iz>j\x8d|\xc4\r\x04\x10\x02\xf4\x00"
        ),
    )
    await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_xiaomi_hhccjcy01_not_connectable(hass: HomeAssistant) -> None:
    """Test HHCCJCY01 when sensors are not connectable.

    This device has multiple advertisements before all sensors are
    visible but not connectable.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="C4:7C:8D:6A:3E:7A",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A",
            b"q \x98\x00fz>j\x8d|\xc4\r\x07\x10\x03\x00\x00\x00",
            connectable=False,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A",
            b"q \x98\x00hz>j\x8d|\xc4\r\t\x10\x02W\x02",
            connectable=False,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A",
            b"q \x98\x00Gz>j\x8d|\xc4\r\x08\x10\x01@",
            connectable=False,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A",
            b"q \x98\x00iz>j\x8d|\xc4\r\x04\x10\x02\xf4\x00",
            connectable=False,
        ),
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 4

    illum_sensor = hass.states.get("sensor.plant_sensor_3e7a_illuminance")
    illum_sensor_attr = illum_sensor.attributes
    assert illum_sensor.state == "0"
    assert (
        illum_sensor_attr[EntityStateAttribute.FRIENDLY_NAME]
        == "Plant Sensor 3E7A Illuminance"
    )
    assert illum_sensor_attr[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "lx"
    assert (
        illum_sensor_attr[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"
    )

    cond_sensor = hass.states.get("sensor.plant_sensor_3e7a_conductivity")
    cond_sensor_attribtes = cond_sensor.attributes
    assert cond_sensor.state == "599"
    assert (
        cond_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Plant Sensor 3E7A Conductivity"
    )
    assert cond_sensor_attribtes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "μS/cm"
    assert (
        cond_sensor_attribtes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == "measurement"
    )

    moist_sensor = hass.states.get("sensor.plant_sensor_3e7a_moisture")
    moist_sensor_attribtes = moist_sensor.attributes
    assert moist_sensor.state == "64"
    assert (
        moist_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Plant Sensor 3E7A Moisture"
    )
    assert moist_sensor_attribtes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "%"
    assert (
        moist_sensor_attribtes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == "measurement"
    )

    temp_sensor = hass.states.get("sensor.plant_sensor_3e7a_temperature")
    temp_sensor_attribtes = temp_sensor.attributes
    assert temp_sensor.state == "24.4"
    assert (
        temp_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Plant Sensor 3E7A Temperature"
    )
    assert temp_sensor_attribtes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°C"
    assert (
        temp_sensor_attribtes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == "measurement"
    )

    # No battery sensor since its not connectable

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_xiaomi_hhccjcy01_only_some_sources_connectable(
    hass: HomeAssistant,
) -> None:
    """Test HHCCJCY01 partial sources.

    This device has multiple advertisements before all sensors are visible
    and some sources are connectable.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="C4:7C:8D:6A:3E:7A",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A",
            b"q \x98\x00fz>j\x8d|\xc4\r\x07\x10\x03\x00\x00\x00",
            connectable=True,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A",
            b"q \x98\x00hz>j\x8d|\xc4\r\t\x10\x02W\x02",
            connectable=False,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A",
            b"q \x98\x00Gz>j\x8d|\xc4\r\x08\x10\x01@",
            connectable=False,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "C4:7C:8D:6A:3E:7A",
            b"q \x98\x00iz>j\x8d|\xc4\r\x04\x10\x02\xf4\x00",
            connectable=False,
        ),
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 5

    illum_sensor = hass.states.get("sensor.plant_sensor_3e7a_illuminance")
    illum_sensor_attr = illum_sensor.attributes
    assert illum_sensor.state == "0"
    assert (
        illum_sensor_attr[EntityStateAttribute.FRIENDLY_NAME]
        == "Plant Sensor 3E7A Illuminance"
    )
    assert illum_sensor_attr[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "lx"
    assert (
        illum_sensor_attr[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"
    )

    cond_sensor = hass.states.get("sensor.plant_sensor_3e7a_conductivity")
    cond_sensor_attribtes = cond_sensor.attributes
    assert cond_sensor.state == "599"
    assert (
        cond_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Plant Sensor 3E7A Conductivity"
    )
    assert cond_sensor_attribtes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "μS/cm"
    assert (
        cond_sensor_attribtes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == "measurement"
    )

    moist_sensor = hass.states.get("sensor.plant_sensor_3e7a_moisture")
    moist_sensor_attribtes = moist_sensor.attributes
    assert moist_sensor.state == "64"
    assert (
        moist_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Plant Sensor 3E7A Moisture"
    )
    assert moist_sensor_attribtes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "%"
    assert (
        moist_sensor_attribtes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == "measurement"
    )

    temp_sensor = hass.states.get("sensor.plant_sensor_3e7a_temperature")
    temp_sensor_attribtes = temp_sensor.attributes
    assert temp_sensor.state == "24.4"
    assert (
        temp_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Plant Sensor 3E7A Temperature"
    )
    assert temp_sensor_attribtes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°C"
    assert (
        temp_sensor_attribtes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == "measurement"
    )

    batt_sensor = hass.states.get("sensor.plant_sensor_3e7a_battery")
    batt_sensor_attribtes = batt_sensor.attributes
    assert batt_sensor.state == "5"
    assert (
        batt_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Plant Sensor 3E7A Battery"
    )
    assert batt_sensor_attribtes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "%"
    assert (
        batt_sensor_attribtes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == "measurement"
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_xiaomi_xmosb01xs(hass: HomeAssistant) -> None:
    """Test XMOSB01XS multiple advertisements.

    This device has multiple advertisements before all sensors are visible.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="DC:8E:95:23:07:B7",
        data={"bindkey": "272b1c920ef435417c49228b8ab9a563"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "DC:8E:95:23:07:B7",
            (
                b"\x58\x59\x83\x46\x91\xb7\x07\x23\x95\x8e\xdc\xc7\x17\x61\xc1"
                b"\x24\x03\x00\x25\x44\xb0\x65"
            ),
            connectable=False,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "DC:8E:95:23:07:B7",
            b"\x10\x59\x83\x46\x90\xb7\x07\x23\x95\x8e\xdc",
            connectable=False,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "DC:8E:95:23:07:B7",
            b"\x48\x59\x83\x46\x9d\x34\x45\xec\xab\xda\x93\xf9\x24\x03\x00\x9e\x01\x6d\x3d",
            connectable=False,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "DC:8E:95:23:07:B7",
            (
                b"\x58\x59\x83\x46\xa9\xb7\x07\x23\x95\x8e\xdc\xc6\x59\xa2\xdc\xc5"
                b"\x24\x03\x00\xa0\x4d\x0d\x45"
            ),
            connectable=False,
        ),
    )
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "DC:8E:95:23:07:B7",
            (
                b"\x58\x59\x83\x46\xa4\xb7\x07\x23\x95\x8e\xdc\x77\x2a\xe2\x5c\x11"
                b"\x24\x03\x00\xab\x87\x7b\xd7"
            ),
            connectable=False,
        ),
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 4

    occupancy_sensor = hass.states.get("binary_sensor.occupancy_sensor_07b7_occupancy")
    occupancy_sensor_attribtes = occupancy_sensor.attributes
    assert occupancy_sensor.state == STATE_ON
    assert (
        occupancy_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Occupancy Sensor 07B7 Occupancy"
    )

    illum_sensor = hass.states.get("sensor.occupancy_sensor_07b7_illuminance")
    illum_sensor_attr = illum_sensor.attributes
    assert illum_sensor.state == "111.0"
    assert (
        illum_sensor_attr[EntityStateAttribute.FRIENDLY_NAME]
        == "Occupancy Sensor 07B7 Illuminance"
    )
    assert illum_sensor_attr[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "lx"
    assert (
        illum_sensor_attr[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"
    )

    illum_sensor = hass.states.get("sensor.occupancy_sensor_07b7_duration_detected")
    illum_sensor_attr = illum_sensor.attributes
    assert illum_sensor.state == "2"
    assert (
        illum_sensor_attr[EntityStateAttribute.FRIENDLY_NAME]
        == "Occupancy Sensor 07B7 Duration detected"
    )
    assert illum_sensor_attr[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "min"
    assert (
        illum_sensor_attr[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"
    )

    illum_sensor = hass.states.get("sensor.occupancy_sensor_07b7_duration_cleared")
    illum_sensor_attr = illum_sensor.attributes
    assert illum_sensor.state == "2"
    assert (
        illum_sensor_attr[EntityStateAttribute.FRIENDLY_NAME]
        == "Occupancy Sensor 07B7 Duration cleared"
    )
    assert illum_sensor_attr[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "min"
    assert (
        illum_sensor_attr[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.data[CONF_SLEEPY_DEVICE] is True


async def test_xiaomi_cgdk2_bind_key(hass: HomeAssistant) -> None:
    """Test CGDK2 bind key.

    This device has encryption so we need to retrieve its bind key
    from the config entry.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="58:2D:34:12:20:89",
        data={"bindkey": "a3bfe9853dd85a620debe3620caaa351"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "58:2D:34:12:20:89",
            b"XXo\x06\x07\x89 \x124-X_\x17m\xd5O\x02\x00\x00/\xa4S\xfa",
        ),
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 1

    temp_sensor = hass.states.get("sensor.temperature_humidity_sensor_2089_temperature")
    temp_sensor_attribtes = temp_sensor.attributes
    assert temp_sensor.state == "22.6"
    assert (
        temp_sensor_attribtes[EntityStateAttribute.FRIENDLY_NAME]
        == "Temperature/Humidity Sensor 2089 Temperature"
    )
    assert temp_sensor_attribtes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°C"
    assert (
        temp_sensor_attribtes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == "measurement"
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_platforms")
async def test_hhccjcy10_uuid(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test HHCCJCY10 UUID.

    This device uses a different UUID compared to the other Xiaomi sensors.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="DC:23:4D:E5:5B:FC",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    inject_bluetooth_service_info_bleak(hass, HHCCJCY10_SERVICE_INFO)

    await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_platforms")
async def test_miscale_v1_uuid(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test MiScale V1 UUID.

    This device uses a different UUID compared to the other Xiaomi sensors.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="50:FB:19:1B:B5:DC",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    inject_bluetooth_service_info_bleak(hass, MISCALE_V1_SERVICE_INFO)

    await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_platforms")
async def test_miscale_v2_uuid(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test MiScale V2 UUID.

    This device uses a different UUID compared to the other Xiaomi sensors.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="50:FB:19:1B:B5:DC",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    inject_bluetooth_service_info_bleak(hass, MISCALE_V2_SERVICE_INFO)

    await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_platforms")
async def test_miscale_s400_packet1(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test MiScale S400 first packet: mass + impedance_low + heart_rate + profile_id + stabilized."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="8C:D0:B2:F6:BE:EF",
        data={"bindkey": "0728974d657a4b60964c1b1677f35f7c"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(hass, MISCALE_S400_SERVICE_INFO)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_platforms")
async def test_miscale_s400_packet2(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test MiScale S400 second packet: impedance_high + profile_id + stabilized."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="8C:D0:B2:F6:BE:EF",
        data={"bindkey": "0728974d657a4b60964c1b1677f35f7c"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(hass, MISCALE_S400_PACKET2_SERVICE_INFO)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_unavailable(hass: HomeAssistant) -> None:
    """Test normal device goes to unavailable after 60 minutes."""
    start_monotonic = time.monotonic()

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="58:2D:34:12:20:89",
        data={"bindkey": "a3bfe9853dd85a620debe3620caaa351"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(
        hass,
        make_advertisement(
            "58:2D:34:12:20:89",
            b"XXo\x06\x07\x89 \x124-X_\x17m\xd5O\x02\x00\x00/\xa4S\xfa",
        ),
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 1

    temp_sensor = hass.states.get("sensor.temperature_humidity_sensor_2089_temperature")
    assert temp_sensor.state == "22.6"

    # Fastforward time without BLE advertisements
    monotonic_now = start_monotonic + FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1

    with (
        patch_bluetooth_time(
            monotonic_now,
        ),
        patch_all_discovered_devices([]),
    ):
        async_fire_time_changed(
            hass,
            dt_util.utcnow()
            + timedelta(seconds=FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1),
        )
        await hass.async_block_till_done()

    temp_sensor = hass.states.get("sensor.temperature_humidity_sensor_2089_temperature")

    # Sleepy devices should keep their state over time
    assert temp_sensor.state == STATE_UNAVAILABLE

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_sleepy_device(hass: HomeAssistant) -> None:
    """Test sleepy devices stay available."""
    start_monotonic = time.monotonic()

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="50:FB:19:1B:B5:DC",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(hass, MISCALE_V1_SERVICE_INFO)

    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 3

    mass_non_stabilized_sensor = hass.states.get(
        "sensor.mi_smart_scale_b5dc_weight_non_stabilized"
    )
    assert mass_non_stabilized_sensor.state == "86.55"

    # Fastforward time without BLE advertisements
    monotonic_now = start_monotonic + FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1

    with (
        patch_bluetooth_time(
            monotonic_now,
        ),
        patch_all_discovered_devices([]),
    ):
        async_fire_time_changed(
            hass,
            dt_util.utcnow()
            + timedelta(seconds=FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1),
        )
        await hass.async_block_till_done()

    mass_non_stabilized_sensor = hass.states.get(
        "sensor.mi_smart_scale_b5dc_weight_non_stabilized"
    )

    # Sleepy devices should keep their state over time
    assert mass_non_stabilized_sensor.state == "86.55"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_sleepy_device_restore_state(hass: HomeAssistant) -> None:
    """Test sleepy devices stay available."""
    start_monotonic = time.monotonic()

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="50:FB:19:1B:B5:DC",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(hass, MISCALE_V1_SERVICE_INFO)

    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 3

    mass_non_stabilized_sensor = hass.states.get(
        "sensor.mi_smart_scale_b5dc_weight_non_stabilized"
    )
    assert mass_non_stabilized_sensor.state == "86.55"

    # Fastforward time without BLE advertisements
    monotonic_now = start_monotonic + FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1

    with (
        patch_bluetooth_time(
            monotonic_now,
        ),
        patch_all_discovered_devices([]),
    ):
        async_fire_time_changed(
            hass,
            dt_util.utcnow()
            + timedelta(seconds=FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1),
        )
        await hass.async_block_till_done()

    mass_non_stabilized_sensor = hass.states.get(
        "sensor.mi_smart_scale_b5dc_weight_non_stabilized"
    )

    # Sleepy devices should keep their state over time
    assert mass_non_stabilized_sensor.state == "86.55"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    mass_non_stabilized_sensor = hass.states.get(
        "sensor.mi_smart_scale_b5dc_weight_non_stabilized"
    )

    # Sleepy devices should keep their state over time and restore it
    assert mass_non_stabilized_sensor.state == "86.55"

    assert entry.data[CONF_SLEEPY_DEVICE] is True
