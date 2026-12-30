"""Tests for ZHA integration init."""

from collections.abc import Callable
from datetime import timedelta
import typing
from unittest.mock import AsyncMock, patch
import zoneinfo

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from zha.application.gateway import Gateway
from zigpy.application import ControllerApplication
from zigpy.backups import NetworkBackup
from zigpy.config import CONF_DEVICE, CONF_DEVICE_PATH
from zigpy.device import ZigbeeDevice
from zigpy.exceptions import NetworkSettingsInconsistent, TransientConnectionError

from homeassistant.components.homeassistant_hardware import (
    DOMAIN as HOMEASSISTANT_HARDWARE_DOMAIN,
)
from homeassistant.components.homeassistant_hardware.helpers import (
    async_is_firmware_update_in_progress,
    async_register_firmware_update_in_progress,
)
from homeassistant.components.homeassistant_hardware.util import ApplicationType
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.usb import USBDevice
from homeassistant.components.zha.config_flow import ZhaConfigFlowHandler
from homeassistant.components.zha.const import (
    CONF_BAUDRATE,
    CONF_FLOW_CONTROL,
    CONF_RADIO_TYPE,
    CONF_USB_PATH,
    DOMAIN,
)
from homeassistant.components.zha.helpers import (
    create_zha_config,
    get_zha_data,
    get_zha_gateway,
)
from homeassistant.components.zha.repairs.network_settings_inconsistent import (
    ISSUE_INCONSISTENT_NETWORK_SETTINGS,
)
from homeassistant.components.zha.repairs.wrong_silabs_firmware import (
    ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    MAJOR_VERSION,
    MINOR_VERSION,
    Platform,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .test_light import LIGHT_ON_OFF

from tests.components.usb import async_request_scan, patch_scanned_serial_ports
from tests.components.usb.conftest import force_usb_polling_watcher  # noqa: F401

DATA_RADIO_TYPE = "ezsp"
DATA_PORT_PATH = "/dev/serial/by-id/FTDI_USB__-__Serial_Cable_12345678-if00-port0"


@pytest.fixture(autouse=True)
def disable_platform_only():
    """Disable platforms to speed up tests."""
    with patch("homeassistant.components.zha.PLATFORMS", []):
        yield


@pytest.fixture
def config_entry_v1(hass: HomeAssistant):
    """Config entry version 1 fixture."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_RADIO_TYPE: DATA_RADIO_TYPE, CONF_USB_PATH: DATA_PORT_PATH},
        version=1,
    )


@pytest.mark.parametrize("config", [{}, {DOMAIN: {}}])
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_migration_from_v1_no_baudrate(
    hass: HomeAssistant, config_entry_v1, config
) -> None:
    """Test migration of config entry from v1."""
    config_entry_v1.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, config)

    assert config_entry_v1.data[CONF_RADIO_TYPE] == DATA_RADIO_TYPE
    assert CONF_DEVICE in config_entry_v1.data
    assert config_entry_v1.data[CONF_DEVICE][CONF_DEVICE_PATH] == DATA_PORT_PATH
    assert CONF_USB_PATH not in config_entry_v1.data
    assert config_entry_v1.version == 5


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_migration_from_v1_with_baudrate(
    hass: HomeAssistant, config_entry_v1
) -> None:
    """Test migration of config entry from v1 with baudrate in config."""
    config_entry_v1.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_BAUDRATE: 115200}})

    assert config_entry_v1.data[CONF_RADIO_TYPE] == DATA_RADIO_TYPE
    assert CONF_DEVICE in config_entry_v1.data
    assert config_entry_v1.data[CONF_DEVICE][CONF_DEVICE_PATH] == DATA_PORT_PATH
    assert CONF_USB_PATH not in config_entry_v1.data
    assert CONF_BAUDRATE in config_entry_v1.data[CONF_DEVICE]
    assert config_entry_v1.data[CONF_DEVICE][CONF_BAUDRATE] == 115200
    assert config_entry_v1.version == 5


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_migration_from_v1_wrong_baudrate(
    hass: HomeAssistant, config_entry_v1
) -> None:
    """Test migration of config entry from v1 with wrong baudrate."""
    config_entry_v1.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_BAUDRATE: 115222}})

    assert config_entry_v1.data[CONF_RADIO_TYPE] == DATA_RADIO_TYPE
    assert CONF_DEVICE in config_entry_v1.data
    assert config_entry_v1.data[CONF_DEVICE][CONF_DEVICE_PATH] == DATA_PORT_PATH
    assert CONF_USB_PATH not in config_entry_v1.data
    assert config_entry_v1.version == 5


@pytest.mark.skipif(
    MAJOR_VERSION != 0 or (MAJOR_VERSION == 0 and MINOR_VERSION >= 112),
    reason="Not applicaable for this version",
)
@pytest.mark.parametrize(
    "zha_config",
    [
        {},
        {CONF_USB_PATH: "str"},
        {CONF_RADIO_TYPE: "ezsp"},
        {CONF_RADIO_TYPE: "ezsp", CONF_USB_PATH: "str"},
    ],
)
async def test_config_depreciation(hass: HomeAssistant, zha_config) -> None:
    """Test config option depreciation."""

    with patch(
        "homeassistant.components.zha.async_setup", return_value=True
    ) as setup_mock:
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: zha_config})
        assert setup_mock.call_count == 1


@pytest.mark.parametrize(
    ("old_path", "new_path"),
    [
        ("/dev/ttyUSB0", "/dev/ttyUSB0"),
        ("socket://1.2.3.4:5678", "socket://1.2.3.4:5678"),
        ("socket://1.2.3.4", "socket://1.2.3.4:6638"),
        ("tcp://hostname", "tcp://hostname:6638"),
        ("tcp://hostname:1234", "tcp://hostname:1234"),
        ("socket://[::1]", "socket://[::1]:6638"),
    ],
)
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_migration_v5_explicit_socket_port(
    old_path: str,
    new_path: str,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test that socket:// and tcp:// paths get an explicit default port."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            CONF_DEVICE: {
                **config_entry.data[CONF_DEVICE],
                CONF_DEVICE_PATH: old_path,
            },
        },
        version=5,
        minor_version=1,
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.version == 5
    assert config_entry.minor_version == 2
    assert config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH] == new_path


@pytest.mark.parametrize(
    ("version_delta", "minor_delta", "expected_state"),
    [
        pytest.param(0, 1, ConfigEntryState.LOADED, id="minor_allowed"),
        pytest.param(1, 0, ConfigEntryState.MIGRATION_ERROR, id="major_blocked"),
    ],
)
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_migration_version_downgrade_guard(
    version_delta: int,
    minor_delta: int,
    expected_state: ConfigEntryState,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test the config version downgrade guard."""
    future_version = ZhaConfigFlowHandler.VERSION + version_delta
    future_minor_version = ZhaConfigFlowHandler.MINOR_VERSION + minor_delta
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        version=future_version,
        minor_version=future_minor_version,
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is expected_state
    assert config_entry.version == future_version
    assert config_entry.minor_version == future_minor_version


@pytest.mark.parametrize(
    (
        "radio_type",
        "old_baudrate",
        "old_flow_control",
        "new_baudrate",
        "new_flow_control",
    ),
    [
        ("znp", None, None, 115200, None),
        ("znp", None, "software", 115200, "software"),
        ("znp", 57600, "software", 57600, "software"),
        ("deconz", None, None, 38400, None),
        ("deconz", 115200, None, 115200, None),
    ],
)
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_migration_baudrate_and_flow_control(
    radio_type: str,
    old_baudrate: int,
    old_flow_control: typing.Literal["hardware", "software"] | None,
    new_baudrate: int,
    new_flow_control: typing.Literal["hardware", "software"] | None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test baudrate and flow control migration."""

    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            CONF_RADIO_TYPE: radio_type,
            CONF_DEVICE: {
                CONF_BAUDRATE: old_baudrate,
                CONF_FLOW_CONTROL: old_flow_control,
                CONF_DEVICE_PATH: "/dev/null",
            },
        },
        version=3,
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.version > 3
    assert config_entry.data[CONF_DEVICE][CONF_BAUDRATE] == new_baudrate
    assert config_entry.data[CONF_DEVICE][CONF_FLOW_CONTROL] == new_flow_control


@patch(
    "homeassistant.components.zha.PLATFORMS",
    [Platform.LIGHT, Platform.BUTTON, Platform.SENSOR, Platform.SELECT],
)
async def test_zha_retry_unique_ids(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    zigpy_device_mock: Callable[..., ZigbeeDevice],
    mock_zigpy_connect: ControllerApplication,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that ZHA retrying creates unique entity IDs."""

    config_entry.add_to_hass(hass)

    # Ensure we have some device to try to load
    app = mock_zigpy_connect
    light = zigpy_device_mock(LIGHT_ON_OFF)
    app.devices[light.ieee] = light

    # Re-try setup but have it fail once, so entities have two chances to be created
    with patch.object(
        app,
        "startup",
        side_effect=[TransientConnectionError(), None],
    ) as mock_connect:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        # Wait for the config entry setup to retry
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1))
        await hass.async_block_till_done(wait_background_tasks=True)

        assert len(mock_connect.mock_calls) == 2

    await hass.config_entries.async_unload(config_entry.entry_id)

    assert "does not generate unique IDs" not in caplog.text


@patch("homeassistant.components.zha.PLATFORMS", [Platform.LIGHT])
async def test_failed_setup_leaves_no_entities_behind(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    zigpy_device_mock: Callable[..., ZigbeeDevice],
    mock_zigpy_connect: ControllerApplication,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a setup failing after entity discovery leaves no entities behind."""

    config_entry.add_to_hass(hass)

    app = mock_zigpy_connect
    light = zigpy_device_mock(LIGHT_ON_OFF)
    app.devices[light.ieee] = light

    initialize_devices = Gateway.async_initialize_devices_and_entities

    async def fail_first_time(gateway: Gateway) -> None:
        if mock_initialize.call_count == 1:
            raise RuntimeError("Device failed to initialize")
        await initialize_devices(gateway)

    with patch.object(
        Gateway,
        "async_initialize_devices_and_entities",
        autospec=True,
        side_effect=fail_first_time,
    ) as mock_initialize:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert config_entry.state is ConfigEntryState.SETUP_ERROR

        await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert config_entry.state is ConfigEntryState.LOADED

    assert "does not generate unique IDs" not in caplog.text

    # The light is the one of the running gateway, not of the failed setup
    gateway_proxy = get_zha_data(hass).gateway_proxy
    assert gateway_proxy is not None
    entity_ids = hass.states.async_entity_ids(LIGHT_DOMAIN)
    assert len(entity_ids) == 1
    entity_id = entity_ids[0]
    entity = hass.data[LIGHT_DOMAIN].get_entity(entity_id)
    assert entity.entity_data.device_proxy.gateway_proxy is gateway_proxy

    assert await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_shutdown_on_ha_stop(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test that the ZHA gateway is stopped when HA is shut down."""
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    zha_data = get_zha_data(hass)

    with patch.object(
        zha_data.gateway_proxy, "shutdown", wraps=zha_data.gateway_proxy.shutdown
    ) as mock_shutdown:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        hass.set_state(CoreState.stopping)
        await hass.async_block_till_done()

    assert len(mock_shutdown.mock_calls) == 1


@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_timezone_update(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test that the ZHA gateway timezone is updated when HA timezone changes."""
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    gateway = get_zha_gateway(hass)

    assert hass.config.time_zone == "US/Pacific"
    assert gateway.config.local_timezone == zoneinfo.ZoneInfo("US/Pacific")
    assert gateway.application_controller.local_timezone == zoneinfo.ZoneInfo(
        "US/Pacific"
    )

    await hass.config.async_update(time_zone="America/New_York")

    assert hass.config.time_zone == "America/New_York"
    assert gateway.config.local_timezone == zoneinfo.ZoneInfo("America/New_York")
    assert gateway.application_controller.local_timezone == zoneinfo.ZoneInfo(
        "America/New_York"
    )


@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_setup_no_firmware_update_in_progress(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test that ZHA setup proceeds normally when no firmware update is in progress."""
    await async_setup_component(hass, HOMEASSISTANT_HARDWARE_DOMAIN, {})

    config_entry.add_to_hass(hass)
    device_path = config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH]

    assert not async_is_firmware_update_in_progress(hass, device_path)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED


async def test_setup_firmware_update_in_progress(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test that ZHA setup is blocked when firmware update is in progress."""
    await async_setup_component(hass, HOMEASSISTANT_HARDWARE_DOMAIN, {})

    config_entry.add_to_hass(hass)
    device_path = config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH]

    async_register_firmware_update_in_progress(hass, device_path, "skyconnect")

    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_firmware_update_in_progress_prevents_silabs_warning(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_zigpy_connect: ControllerApplication,
) -> None:
    """Test firmware update prevents silabs warning on setup failure."""
    await async_setup_component(hass, HOMEASSISTANT_HARDWARE_DOMAIN, {})

    config_entry.add_to_hass(hass)
    device_path = config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH]

    async_register_firmware_update_in_progress(hass, device_path, "skyconnect")

    # Make ZHA setup fail
    with (
        patch.object(
            mock_zigpy_connect,
            "startup",
            side_effect=Exception("Setup failed"),
        ),
        patch(
            "homeassistant.components.zha.repairs.wrong_silabs_firmware.warn_on_wrong_silabs_firmware"
        ) as mock_check_firmware,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)

    # ZHA will try to reload again
    assert config_entry.state is ConfigEntryState.SETUP_RETRY

    # But it did not try to check if the wrong firmware is installed
    assert mock_check_firmware.call_count == 0


@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_device_path_migration_to_unique_path(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that device path is migrated to unique path when available."""
    config_entry.add_to_hass(hass)

    # Update config entry to use a non-unique path
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            CONF_DEVICE: {
                **config_entry.data[CONF_DEVICE],
                CONF_DEVICE_PATH: "/dev/ttyACM1",
            },
        },
    )

    # Mock usb_device_from_path to return a device with a unique path
    mock_usb_device = USBDevice(
        device="/dev/serial/by-id/coordinator-symlink",
        vid="1234",
        pid="5678",
        serial_number="80B54EF10CA0",
        manufacturer="Test",
        description="Test Device",
    )

    with patch(
        "homeassistant.components.zha.usb_device_from_path",
        return_value=mock_usb_device,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    # Verify the config entry was updated with the unique path
    assert "Migrating ZHA device path from" in caplog.text
    assert (
        config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH]
        == "/dev/serial/by-id/coordinator-symlink"
    )
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_device_path_migration_is_saved(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_storage: dict[str, typing.Any],
) -> None:
    """Test that the migrated device path is saved to the config entry store."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        # Unique ID and minor version are already current, so setup makes no other update
        unique_id="epid=00:00:00:00:00:00:00:01",
        minor_version=2,
        data={
            **config_entry.data,
            CONF_DEVICE: {
                **config_entry.data[CONF_DEVICE],
                CONF_DEVICE_PATH: "/dev/ttyACM1",
            },
        },
    )

    # Write the pending save, so only a save scheduled by the setup can store the path
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()

    def stored_path() -> str:
        (entry,) = (
            entry
            for entry in hass_storage["core.config_entries"]["data"]["entries"]
            if entry["entry_id"] == config_entry.entry_id
        )
        return entry["data"][CONF_DEVICE][CONF_DEVICE_PATH]

    assert stored_path() == "/dev/ttyACM1"
    old_data = config_entry.data

    mock_usb_device = USBDevice(
        device="/dev/serial/by-id/coordinator-symlink",
        vid="1234",
        pid="5678",
        serial_number="80B54EF10CA0",
        manufacturer="Test",
        description="Test Device",
    )

    with patch(
        "homeassistant.components.zha.usb_device_from_path",
        return_value=mock_usb_device,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    # Write what is pending, as Home Assistant does when it stops
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert stored_path() == "/dev/serial/by-id/coordinator-symlink"
    # The previous data was replaced, not modified in place
    assert old_data[CONF_DEVICE][CONF_DEVICE_PATH] == "/dev/ttyACM1"


@pytest.mark.usefixtures("force_usb_polling_watcher", "mock_zigpy_connect")
async def test_device_path_follows_moved_radio(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A radio found at a new path at setup is followed there."""
    config_entry.add_to_hass(hass)

    old_path = (
        "/dev/serial/by-id/"
        "usb-ITEAD_SONOFF_Zigbee_3.0_USB_Dongle_Plus_V2_20231214135603-if00"
    )
    new_path = (
        "esphome-hass://esphome/01M0EP649N48N88Z52ZG2B21VT?port_udev_id="
        "usb-ITEAD_SONOFF_Zigbee_3.0_USB_Dongle_Plus_V2_20231214135603-if00"
    )
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            CONF_DEVICE: {**config_entry.data[CONF_DEVICE], CONF_DEVICE_PATH: old_path},
        },
    )

    with (
        patch("homeassistant.components.usb.async_get_usb", return_value=[]),
        patch_scanned_serial_ports(
            return_value=[
                USBDevice(
                    device=new_path,
                    vid="1A86",
                    pid="55D4",
                    serial_number="20231214135603",
                    manufacturer="ITEAD",
                    description="SONOFF Zigbee 3.0 USB Dongle Plus V2",
                )
            ]
        ),
    ):
        assert await async_setup_component(hass, "usb", {"usb": {}})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert f"Following ZHA device path from {old_path} to {new_path}" in caplog.text
    assert config_entry.data[CONF_DEVICE] == {
        CONF_DEVICE_PATH: new_path,
        CONF_BAUDRATE: 115200,
        CONF_FLOW_CONTROL: "hardware",
    }
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("radio_device", "radio_resolved_device"),
    [
        pytest.param("/dev/ttyUSB0", None, id="configured_path"),
        pytest.param(
            "/dev/serial/by-id/usb-Nabu_Casa_ZBT-2_80B54EF10CA0-if00",
            "/dev/ttyUSB0",
            id="resolved_path",
        ),
    ],
)
@pytest.mark.usefixtures("force_usb_polling_watcher")
async def test_setup_retried_when_radio_connected_again(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_zigpy_connect: ControllerApplication,
    radio_device: str,
    radio_resolved_device: str | None,
) -> None:
    """Setup is retried when the radio is connected again, without the retry wait."""
    config_entry.add_to_hass(hass)
    assert config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH] == "/dev/ttyUSB0"

    radio = USBDevice(
        device=radio_device,
        resolved_device=radio_resolved_device,
        vid="303A",
        pid="831A",
        serial_number="80B54EF10CA0",
        manufacturer="Nabu Casa",
        description="ZBT-2",
    )
    other = USBDevice(
        device="/dev/ttyUSB7",
        vid="1A86",
        pid="55D3",
        serial_number="1234",
        manufacturer="WCH",
        description="USB Single Serial",
    )

    with (
        patch("homeassistant.components.usb.async_get_usb", return_value=[]),
        patch_scanned_serial_ports(return_value=[]),
    ):
        assert await async_setup_component(hass, "usb", {"usb": {}})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    radio_connected = False

    async def startup(*args: typing.Any, **kwargs: typing.Any) -> None:
        if not radio_connected:
            raise TransientConnectionError

    with patch.object(
        mock_zigpy_connect, "startup", side_effect=startup
    ) as mock_startup:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert config_entry.state is ConfigEntryState.SETUP_RETRY

        # Another port does not trigger a retry
        with patch_scanned_serial_ports(return_value=[other]):
            await async_request_scan(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

        assert len(mock_startup.mock_calls) == 1

        # Let the USB scan debouncer cool off
        with patch_scanned_serial_ports(return_value=[other]):
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
            await hass.async_block_till_done(wait_background_tasks=True)

        assert config_entry.state is ConfigEntryState.SETUP_RETRY
        radio_connected = True

        with patch_scanned_serial_ports(return_value=[other, radio]):
            await async_request_scan(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

        assert config_entry.state is ConfigEntryState.LOADED

        # A running radio is left alone when ports change
        startup_calls = len(mock_startup.mock_calls)

        for old_ports, new_ports in (
            ([other, radio], [other]),
            ([other], [other, radio]),
        ):
            # Let the USB scan debouncer cool off
            with patch_scanned_serial_ports(return_value=old_ports):
                async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
                await hass.async_block_till_done(wait_background_tasks=True)

            with patch_scanned_serial_ports(return_value=new_ports):
                await async_request_scan(hass)
                await hass.async_block_till_done(wait_background_tasks=True)

        assert config_entry.state is ConfigEntryState.LOADED
        assert len(mock_startup.mock_calls) == startup_calls


@pytest.mark.usefixtures("force_usb_polling_watcher")
async def test_setup_retried_when_radio_connected_at_new_path(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_zigpy_connect: ControllerApplication,
) -> None:
    """Setup is retried when the radio is connected again at another path."""
    config_entry.add_to_hass(hass)

    old_path = (
        "/dev/serial/by-id/"
        "usb-ITEAD_SONOFF_Zigbee_3.0_USB_Dongle_Plus_V2_20231214135603-if00"
    )
    new_path = (
        "esphome-hass://esphome/01M0EP649N48N88Z52ZG2B21VT?port_udev_id="
        "usb-ITEAD_SONOFF_Zigbee_3.0_USB_Dongle_Plus_V2_20231214135603-if00"
    )
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            CONF_DEVICE: {**config_entry.data[CONF_DEVICE], CONF_DEVICE_PATH: old_path},
        },
    )

    with (
        patch("homeassistant.components.usb.async_get_usb", return_value=[]),
        patch_scanned_serial_ports(return_value=[]),
    ):
        assert await async_setup_component(hass, "usb", {"usb": {}})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    radio_connected = False

    async def startup(*args: typing.Any, **kwargs: typing.Any) -> None:
        if not radio_connected:
            raise TransientConnectionError

    with patch.object(mock_zigpy_connect, "startup", side_effect=startup):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert config_entry.state is ConfigEntryState.SETUP_RETRY

        radio_connected = True

        with patch_scanned_serial_ports(
            return_value=[
                USBDevice(
                    device=new_path,
                    vid="1A86",
                    pid="55D4",
                    serial_number="20231214135603",
                    manufacturer="ITEAD",
                    description="SONOFF Zigbee 3.0 USB Dongle Plus V2",
                )
            ]
        ):
            await async_request_scan(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

        assert config_entry.state is ConfigEntryState.LOADED
        assert config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH] == new_path


@pytest.mark.parametrize(
    ("startup_errors", "issue_id", "state_after_reconnect", "issue_remains"),
    [
        pytest.param(
            [RuntimeError()],
            ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
            ConfigEntryState.LOADED,
            False,
            id="wrong_firmware",
        ),
        # The wrong firmware was replaced, the user has to act on another repair now
        pytest.param(
            [
                RuntimeError(),
                NetworkSettingsInconsistent(
                    message="Network settings are inconsistent",
                    new_state=NetworkBackup(),
                    old_state=NetworkBackup(),
                ),
            ],
            ISSUE_INCONSISTENT_NETWORK_SETTINGS,
            ConfigEntryState.SETUP_ERROR,
            True,
            id="inconsistent_network_settings",
        ),
    ],
)
@pytest.mark.usefixtures("force_usb_polling_watcher")
async def test_setup_after_error_when_radio_connected_again(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_zigpy_connect: ControllerApplication,
    issue_registry: ir.IssueRegistry,
    startup_errors: list[Exception],
    issue_id: str,
    state_after_reconnect: ConfigEntryState,
    issue_remains: bool,
) -> None:
    """Test unplugging the radio, as the wrong firmware repair asks to, sets ZHA up."""
    config_entry.add_to_hass(hass)

    radio = USBDevice(
        device="/dev/ttyUSB0",
        vid="10C4",
        pid="EA60",
        serial_number="3c0ed67c628beb11b1cd64a0f320645d",
        manufacturer="Nabu Casa",
        description="Home Assistant Connect ZBT-1",
    )

    with (
        patch("homeassistant.components.usb.async_get_usb", return_value=[]),
        patch_scanned_serial_ports(return_value=[radio]),
    ):
        assert await async_setup_component(hass, "usb", {"usb": {}})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    with (
        patch.object(mock_zigpy_connect, "startup", side_effect=startup_errors),
        patch(
            "homeassistant.components.zha.repairs.wrong_silabs_firmware.probe_silabs_firmware_type",
            return_value=ApplicationType.GECKO_BOOTLOADER,
        ),
    ):
        for _ in startup_errors:
            await hass.config_entries.async_reload(config_entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=True)
            assert config_entry.state is ConfigEntryState.SETUP_ERROR

    assert (DOMAIN, issue_id) in issue_registry.issues

    for ports, expected_state in (
        ([], ConfigEntryState.SETUP_ERROR),
        ([radio], state_after_reconnect),
    ):
        with patch_scanned_serial_ports(return_value=ports):
            await async_request_scan(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

            assert config_entry.state is expected_state

            # Let the USB scan debouncer cool off
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
            await hass.async_block_till_done(wait_background_tasks=True)

    assert ((DOMAIN, issue_id) in issue_registry.issues) is issue_remains


@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_device_path_not_changed_when_already_unique(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that device path is not changed when already using unique path."""
    config_entry.add_to_hass(hass)

    # Config entry already uses unique path
    unique_path = "/dev/serial/by-id/coordinator-symlink"
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            CONF_DEVICE: {
                **config_entry.data[CONF_DEVICE],
                CONF_DEVICE_PATH: unique_path,
            },
        },
    )

    # Mock usb_device_from_path to return the same unique path
    mock_usb_device = USBDevice(
        device=unique_path,
        vid="1234",
        pid="5678",
        serial_number="80B54EF10CA0",
        manufacturer="Test",
        description="Test Device",
    )

    with (
        patch(
            "homeassistant.components.zha.usb_device_from_path",
            return_value=mock_usb_device,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    # The path remains the same and the config entry was not updated unnecessarily
    assert "Migrating ZHA device path from" not in caplog.text
    assert config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH] == unique_path
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("serial_number", "by_id_link"),
    [
        (
            "0001",
            "/dev/serial/by-id/usb-Silicon_Labs_CP2102_USB_to_UART_Bridge_Controller_0001-if00-port0",
        ),
        (None, "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"),
    ],
    ids=["non_unique_serial", "no_serial"],
)
@pytest.mark.parametrize(
    ("configured_path", "link_points_here"),
    [
        (
            "/dev/serial/by-path/platform-fd500000.pcie-pci-0000:01:00.0-usb-0:1.3:1.0-port0",
            True,
        ),
        (
            "/dev/serial/by-path/platform-fd500000.pcie-pci-0000:01:00.0-usb-0:1.3:1.0-port0",
            False,
        ),
        ("/dev/zigbee", True),
        ("/dev/zigbee", False),
        ("/dev/ttyUSB0", True),
    ],
    ids=[
        "by_path_link_here",
        "by_path_link_elsewhere",
        "custom_link_here",
        "custom_link_elsewhere",
        "device_node_link_here",
    ],
)
@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_device_path_not_migrated_without_unique_serial_number(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    serial_number: str | None,
    by_id_link: str,
    configured_path: str,
    link_points_here: bool,
) -> None:
    """Test the path of an adapter without a unique serial number is kept."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            CONF_DEVICE: {
                **config_entry.data[CONF_DEVICE],
                CONF_DEVICE_PATH: configured_path,
            },
        },
    )

    # Identical adapters share one by-id link, which may point to either of them
    mock_usb_device = USBDevice(
        device=by_id_link if link_points_here else "/dev/ttyUSB0",
        resolved_device="/dev/ttyUSB0",
        vid="10C4",
        pid="EA60",
        serial_number=serial_number,
        manufacturer="Silicon Labs",
        description="CP2102 USB to UART Bridge Controller",
    )

    with patch(
        "homeassistant.components.zha.usb_device_from_path",
        return_value=mock_usb_device,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert "Migrating ZHA device path from" not in caplog.text
    assert config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH] == configured_path
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_gateway_created_with_migrated_device_path(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the ZHA gateway is created with the migrated unique device path."""
    config_entry.add_to_hass(hass)

    # Update config entry to use a non-unique path
    original_path = "/dev/ttyACM1"
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            CONF_DEVICE: {
                **config_entry.data[CONF_DEVICE],
                CONF_DEVICE_PATH: original_path,
            },
        },
    )

    unique_path = (
        "/dev/serial/by-id/usb-Nabu_Casa_SkyConnect_v1.0_80B54EF10CA0-if00-port0"
    )
    mock_usb_device = USBDevice(
        device=unique_path,
        vid="10C4",
        pid="EA60",
        serial_number="80B54EF10CA0",
        manufacturer="Nabu Casa",
        description="SkyConnect v1.0",
    )

    with (
        patch(
            "homeassistant.components.zha.usb_device_from_path",
            return_value=mock_usb_device,
        ),
        patch(
            "homeassistant.components.zha.create_zha_config",
            wraps=create_zha_config,
        ) as mock_create_config,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    # Verify migration happened
    assert (
        f"Migrating ZHA device path from {original_path} to {unique_path}"
    ) in caplog.text
    assert config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH] == unique_path

    # And that ZHA was started with the correct path
    assert mock_create_config.call_count == 1
    zha_data = mock_create_config.call_args.args[1]

    assert zha_data.config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH] == unique_path
