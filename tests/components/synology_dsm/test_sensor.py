"""Tests for Synology DSM USB."""

from datetime import timedelta
from itertools import chain
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.synology_dsm.const import (
    CONF_MONITOR_EXTERNAL_USB,
    DOMAIN,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .common import (
    mock_dsm_external_usb_devices_usb0,
    mock_dsm_external_usb_devices_usb1,
    mock_dsm_external_usb_devices_usb2,
    mock_dsm_hardware,
    mock_dsm_information,
    mock_dsm_storage_get_disk,
    mock_dsm_storage_get_volume,
)
from .consts import HOST, MACS, PASSWORD, PORT, SERIAL, USE_SSL, USERNAME


@pytest.fixture
def mock_dsm_with_usb():
    """Mock a successful service with USB support."""
    with patch("homeassistant.components.synology_dsm.common.SynologyDSM") as dsm:
        dsm.login = AsyncMock(return_value=True)
        dsm.update = AsyncMock(return_value=True)

        dsm.surveillance_station.update = AsyncMock(return_value=True)
        dsm.upgrade = Mock(
            available_version=None,
            available_version_details=None,
            update=AsyncMock(return_value=True),
        )
        dsm.network = Mock(
            update=AsyncMock(return_value=True), macs=MACS, hostname=HOST
        )
        dsm.hardware = mock_dsm_hardware()
        dsm.information = mock_dsm_information()
        dsm.storage = Mock(
            get_disk=mock_dsm_storage_get_disk,
            disks_ids=["sata1", "sata2", "sata3"],
            disk_temp=Mock(return_value=42),
            get_volume=mock_dsm_storage_get_volume,
            volume_disk_temp_avg=Mock(return_value=42),
            volume_size_used=Mock(return_value=12000138625024),
            volume_percentage_used=Mock(return_value=38),
            volumes_ids=["volume_1"],
            update=AsyncMock(return_value=True),
        )
        dsm.file = Mock(get_shared_folders=AsyncMock(return_value=None))
        dsm.external_usb = Mock(
            update=AsyncMock(return_value=True),
            get_devices=mock_dsm_external_usb_devices_usb1(),
        )
        dsm.logout = AsyncMock(return_value=True)
        dsm.mock_entry = MockConfigEntry()
        yield dsm


@pytest.fixture
def mock_dsm_with_usb_no_devices(mock_dsm_with_usb: MagicMock) -> MagicMock:
    """Mock a successful service with USB support but no USB device connected."""
    mock_dsm_with_usb.external_usb.get_devices = mock_dsm_external_usb_devices_usb0()
    return mock_dsm_with_usb


@pytest.fixture
def mock_dsm_without_usb():
    """Mock a successful service without USB devices."""
    with patch("homeassistant.components.synology_dsm.common.SynologyDSM") as dsm:
        dsm.login = AsyncMock(return_value=True)
        dsm.update = AsyncMock(return_value=True)

        dsm.surveillance_station.update = AsyncMock(return_value=True)
        dsm.upgrade.update = AsyncMock(return_value=True)
        dsm.network = Mock(
            update=AsyncMock(return_value=True), macs=MACS, hostname=HOST
        )
        dsm.hardware = mock_dsm_hardware()
        dsm.information = mock_dsm_information()
        dsm.file = Mock(get_shared_folders=AsyncMock(return_value=None))
        dsm.logout = AsyncMock(return_value=True)
        yield dsm


@pytest.fixture
def entry_options() -> dict[str, Any]:
    """Return the options of the config entry."""
    return {}


@pytest.fixture
async def setup_dsm_with_usb(
    hass: HomeAssistant,
    mock_dsm_with_usb: MagicMock,
    entry_options: dict[str, Any],
):
    """Mock setup of synology dsm config entry with USB."""
    with patch(
        "homeassistant.components.synology_dsm.common.SynologyDSM",
        return_value=mock_dsm_with_usb,
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_SSL: USE_SSL,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
                CONF_MAC: MACS[0],
            },
            options=entry_options,
            unique_id=SERIAL,
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        mock_dsm_with_usb.mock_entry = entry

        yield mock_dsm_with_usb


@pytest.fixture
async def setup_dsm_without_usb(
    hass: HomeAssistant,
    mock_dsm_without_usb: MagicMock,
):
    """Mock setup of synology dsm config entry without USB."""
    with patch(
        "homeassistant.components.synology_dsm.common.SynologyDSM",
        return_value=mock_dsm_without_usb,
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_SSL: USE_SSL,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
                CONF_MAC: MACS[0],
            },
            unique_id=SERIAL,
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        yield mock_dsm_without_usb


async def test_external_usb(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_dsm_with_usb: MagicMock,
) -> None:
    """Test Synology DSM USB sensors."""
    # test disabled device size sensor
    entity_id = "sensor.nas_meontheinternet_com_usb_disk_1_device_size"
    entity_entry = entity_registry.async_get(entity_id)

    assert entity_entry
    assert entity_entry.disabled
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    # test partition size sensor
    sensor = hass.states.get(
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_size"
    )
    assert sensor is not None
    assert sensor.state == "14901.998046875"
    assert (
        sensor.attributes["friendly_name"]
        == "nas.meontheinternet.com (USB Disk 1 Partition 1) Partition size"
    )
    assert sensor.attributes["device_class"] == "data_size"
    assert sensor.attributes["state_class"] == "measurement"
    assert sensor.attributes["unit_of_measurement"] == "GiB"
    assert sensor.attributes["attribution"] == "Data provided by Synology"

    # test partition used space sensor
    sensor = hass.states.get(
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used_space"
    )
    assert sensor is not None
    assert sensor.state == "5803.1650390625"
    assert (
        sensor.attributes["friendly_name"]
        == "nas.meontheinternet.com (USB Disk 1 Partition 1) Partition used space"
    )
    assert sensor.attributes["device_class"] == "data_size"
    assert sensor.attributes["state_class"] == "measurement"
    assert sensor.attributes["unit_of_measurement"] == "GiB"
    assert sensor.attributes["attribution"] == "Data provided by Synology"

    # test partition used sensor
    sensor = hass.states.get(
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used"
    )
    assert sensor is not None
    assert sensor.state == "38.9"
    assert (
        sensor.attributes["friendly_name"]
        == "nas.meontheinternet.com (USB Disk 1 Partition 1) Partition used"
    )
    assert sensor.attributes["state_class"] == "measurement"
    assert sensor.attributes["unit_of_measurement"] == "%"
    assert sensor.attributes["attribution"] == "Data provided by Synology"


async def test_external_usb_new_device(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    setup_dsm_with_usb: MagicMock,
) -> None:
    """Test Synology DSM USB adding new device."""

    expected_sensors_disk_1 = {
        "sensor.nas_meontheinternet_com_usb_disk_1_status": ("normal", {}),
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_size": (
            "14901.998046875",
            {},
        ),
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used_space": (
            "5803.1650390625",
            {},
        ),
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used": (
            "38.9",
            {},
        ),
    }
    expected_sensors_disk_2 = {
        "sensor.nas_meontheinternet_com_usb_disk_2_status": ("normal", {}),
        "sensor.nas_meontheinternet_com_usb_disk_2_partition_1_partition_size": (
            "14901.998046875",
            {
                "device_class": "data_size",
                "state_class": "measurement",
                "unit_of_measurement": "GiB",
                "attribution": "Data provided by Synology",
            },
        ),
        "sensor.nas_meontheinternet_com_usb_disk_2_partition_1_partition_used_space": (
            "5803.1650390625",
            {
                "device_class": "data_size",
                "state_class": "measurement",
                "unit_of_measurement": "GiB",
                "attribution": "Data provided by Synology",
            },
        ),
        "sensor.nas_meontheinternet_com_usb_disk_2_partition_1_partition_used": (
            "38.9",
            {
                "state_class": "measurement",
                "unit_of_measurement": "%",
                "attribution": "Data provided by Synology",
            },
        ),
    }

    # Initial check of existing sensors
    for sensor_id, (expected_state, expected_attrs) in expected_sensors_disk_1.items():
        sensor = hass.states.get(sensor_id)
        assert sensor is not None
        assert sensor.state == expected_state
        for attr_key, attr_value in expected_attrs.items():
            assert sensor.attributes[attr_key] == attr_value
    for sensor_id in expected_sensors_disk_2:
        assert hass.states.get(sensor_id) is None

    # Mock the get_devices method to simulate a USB disk being added
    setup_dsm_with_usb.external_usb.get_devices = mock_dsm_external_usb_devices_usb2()
    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    for sensor_id, (expected_state, expected_attrs) in chain(
        expected_sensors_disk_1.items(), expected_sensors_disk_2.items()
    ):
        sensor = hass.states.get(sensor_id)
        assert sensor is not None
        assert sensor.state == expected_state
        for attr_key, attr_value in expected_attrs.items():
            assert sensor.attributes[attr_key] == attr_value


@pytest.mark.usefixtures("mock_dsm_with_usb_no_devices")
async def test_external_usb_first_device(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_dsm_with_usb: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Synology DSM USB adding a device when none was connected at setup."""
    entity_id = "sensor.nas_meontheinternet_com_usb_disk_1_status"
    entry = setup_dsm_with_usb.mock_entry

    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None

    # Simulate a USB disk being added, which is only seen by the next update
    def _update(with_information: bool) -> None:
        setup_dsm_with_usb.external_usb.get_devices = (
            mock_dsm_external_usb_devices_usb1()
        )

    setup_dsm_with_usb.update.side_effect = _update
    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == "normal"

    # The API is no longer updated once all entities of the device are disabled
    for usb_entity_id in (
        "sensor.nas_meontheinternet_com_usb_disk_1_status",
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_size",
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used_space",
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used",
    ):
        entity_registry.async_update_entity(
            usb_entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entry.runtime_data.api.external_usb is None


async def test_external_usb_availability(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    setup_dsm_with_usb: MagicMock,
) -> None:
    """Test Synology DSM USB availability."""

    expected_sensors_disk_1_available = {
        "sensor.nas_meontheinternet_com_usb_disk_1_status": ("normal", {}),
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_size": (
            "14901.998046875",
            {},
        ),
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used_space": (
            "5803.1650390625",
            {},
        ),
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used": (
            "38.9",
            {},
        ),
    }
    expected_sensors_disk_1_unavailable = {
        "sensor.nas_meontheinternet_com_usb_disk_1_status": ("unavailable", {}),
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_size": (
            "unavailable",
            {},
        ),
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used_space": (
            "unavailable",
            {},
        ),
        "sensor.nas_meontheinternet_com_usb_disk_1_partition_1_partition_used": (
            "unavailable",
            {},
        ),
    }

    # Initial check of existing sensors
    for sensor_id, (
        expected_state,
        expected_attrs,
    ) in expected_sensors_disk_1_available.items():
        sensor = hass.states.get(sensor_id)
        assert sensor is not None
        assert sensor.state == expected_state
        for attr_key, attr_value in expected_attrs.items():
            assert sensor.attributes[attr_key] == attr_value

    # Mock the get_devices method to simulate no USB devices being connected
    setup_dsm_with_usb.external_usb.get_devices = mock_dsm_external_usb_devices_usb0()
    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    for sensor_id, (
        expected_state,
        expected_attrs,
    ) in expected_sensors_disk_1_unavailable.items():
        sensor = hass.states.get(sensor_id)
        assert sensor is not None
        assert sensor.state == expected_state
        for attr_key, attr_value in expected_attrs.items():
            assert sensor.attributes[attr_key] == attr_value


@pytest.mark.parametrize(
    "entry_options",
    [{CONF_MONITOR_EXTERNAL_USB: False}],
)
async def test_external_usb_monitoring_disabled(
    hass: HomeAssistant,
    setup_dsm_with_usb: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Synology DSM never queries external USB drives when disabled."""
    entry = setup_dsm_with_usb.mock_entry

    assert entry.runtime_data.api.external_usb is None
    assert hass.states.get("sensor.nas_meontheinternet_com_usb_disk_1_status") is None

    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entry.runtime_data.api.external_usb is None
    assert hass.states.get("sensor.nas_meontheinternet_com_usb_disk_1_status") is None


async def test_no_external_usb(
    hass: HomeAssistant,
    setup_dsm_without_usb: MagicMock,
) -> None:
    """Test Synology DSM without USB."""
    sensor = hass.states.get("sensor.nas_meontheinternet_com_usb_disk_1_device_size")
    assert sensor is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.freeze_time("2024-01-01T12:00:00+00:00")
async def test_uptime_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    setup_dsm_with_usb: MagicMock,
) -> None:
    """Test Synology DSM uptime sensor."""
    entity_id = "sensor.nas_meontheinternet_com_uptime"
    uptime = "2023-12-31T01:42:24+00:00"

    assert (state := hass.states.get(entity_id))
    assert state.state == uptime
    assert state.attributes["device_class"] == SensorDeviceClass.UPTIME

    # Simulate uptime increase by 50s
    base_uptime = setup_dsm_with_usb.information.uptime
    setup_dsm_with_usb.information.uptime = base_uptime + 50

    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == uptime


async def test_hub_device_info_mac_connections(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_dsm_with_usb: MagicMock,
) -> None:
    """Test that the hub DeviceInfo includes MAC address connections."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SERIAL), setup_dsm_with_usb.mock_entry.entry_id
    )
    assert device is not None
    assert device.connections == {
        ("mac", "00:11:32:xx:xx:59"),
        ("mac", "00:11:32:xx:xx:5a"),
    }


async def test_storage_device_via_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_dsm_with_usb: MagicMock,
) -> None:
    """Test that storage/USB child devices link to the hub via via_device_id."""
    entry_id = setup_dsm_with_usb.mock_entry.entry_id
    hub_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SERIAL), entry_id
    )
    assert hub_device is not None

    volume_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{SERIAL}_volume_1"), entry_id
    )
    assert volume_device is not None
    assert volume_device.via_device_id == hub_device.id

    usb_partition_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{SERIAL}_USB Disk 1 Partition 1"), entry_id
    )
    assert usb_partition_device is not None
    assert usb_partition_device.via_device_id == hub_device.id
