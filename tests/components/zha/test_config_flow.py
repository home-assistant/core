"""Tests for ZHA config flow."""

import asyncio
from collections.abc import Callable, Coroutine, Generator
from datetime import timedelta
from ipaddress import ip_address
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, create_autospec, patch
import uuid

import pytest
from pytest_homeassistant.common import MockConfigEntry
from zha.application.const import RadioType
from zigpy.application import ControllerApplication
from zigpy.backups import BackupManager
import zigpy.config
from zigpy.config import CONF_DEVICE, CONF_DEVICE_PATH, SCHEMA_DEVICE
import zigpy.device
from zigpy.exceptions import (
    CannotWriteNetworkSettings,
    DestructiveWriteNetworkSettings,
    NetworkNotFormed,
)
import zigpy.types

from homeassistant import config_entries
from homeassistant.components.usb import SerialDevice, USBDevice
from homeassistant.components.zha import config_flow, radio_manager
from homeassistant.components.zha.const import (
    CONF_BAUDRATE,
    CONF_FLOW_CONTROL,
    CONF_RADIO_TYPE,
    DOMAIN,
    EZSP_OVERWRITE_EUI64,
)
from homeassistant.components.zha.radio_manager import ProbeResult, ZhaRadioManager
from homeassistant.config_entries import (
    SOURCE_SSDP,
    SOURCE_USB,
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigEntriesFlowManager,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_SOURCE, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_MANUFACTURER_URL,
    ATTR_UPNP_SERIAL,
    SsdpServiceInfo,
)
from homeassistant.helpers.service_info.usb import UsbServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.setup import async_setup_component

from tests.components.usb import patch_scanned_serial_ports
from tests.components.usb.conftest import force_usb_polling_watcher  # noqa: F401

type RadioPicker = Callable[[RadioType], Coroutine[Any, Any, ConfigFlowResult]]
PROBE_FUNCTION_PATH = "zigbee.application.ControllerApplication.probe"


@pytest.fixture(autouse=True)
def disable_platform_only():
    """Disable platforms to speed up tests."""
    with patch("homeassistant.components.zha.PLATFORMS", []):
        yield


@pytest.fixture(autouse=True)
def mock_multipan_platform():
    """Mock the multipan platform."""
    with (
        patch(
            "homeassistant.components.zha.silabs_multiprotocol.async_get_channel",
            return_value=None,
        ),
        patch(
            "homeassistant.components.zha.silabs_multiprotocol.async_using_multipan",
            return_value=False,
        ),
    ):
        yield


@pytest.fixture(autouse=True)
def mock_bellows_probe() -> Generator[None]:
    """Prevent the real bellows probe, whose loop thread can outlive the test."""
    with patch(f"bellows.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=False)):
        yield


@pytest.fixture(autouse=True)
def mock_app() -> Generator[AsyncMock]:
    """Mock zigpy app interface."""
    mock_app = create_autospec(ControllerApplication, instance=True)
    mock_app.backups = create_autospec(BackupManager, instance=True)
    mock_app.backups.backups = []

    mock_app.state = MagicMock()
    mock_app.state.network_info.extended_pan_id = zigpy.types.EUI64.convert(
        "AABBCCDDEE000000"
    )
    mock_app.state.network_info.metadata = {
        "ezsp": {
            "can_burn_userdata_custom_eui64": True,
            "can_rewrite_custom_eui64": False,
        }
    }
    mock_app.add_listener = MagicMock()
    mock_app.groups = MagicMock()
    mock_app.devices = MagicMock()

    with patch(
        "zigpy.application.ControllerApplication.new", AsyncMock(return_value=mock_app)
    ):
        yield mock_app


@pytest.fixture
def make_backup():
    """Zigpy network backup factory that creates unique backups with each call."""
    num_calls = 0

    def inner(*, backup_time_offset=0):
        nonlocal num_calls

        backup = zigpy.backups.NetworkBackup()
        backup.backup_time += timedelta(seconds=backup_time_offset)
        backup.node_info.ieee = zigpy.types.EUI64.convert(f"AABBCCDDEE{num_calls:06X}")
        num_calls += 1

        return backup

    return inner


@pytest.fixture
def backup(make_backup):
    """Zigpy network backup with non-default settings."""
    return make_backup()


@pytest.fixture(autouse=True)
def mock_supervisor_client(
    supervisor_client: AsyncMock, addon_store_info: AsyncMock
) -> None:
    """Mock supervisor client."""


def mock_detect_radio_type(
    radio_type: RadioType = RadioType.ezsp,
    ret: ProbeResult = ProbeResult.RADIO_TYPE_DETECTED,
):
    """Mock `detect_radio_type` that just sets the appropriate attributes."""

    async def detect(self):
        self.radio_type = radio_type
        self.device_settings = SCHEMA_DEVICE({CONF_DEVICE_PATH: self.device_path})

        return ret

    return detect


def com_port(device="/dev/ttyUSB1234") -> SerialDevice:
    """Mock of a serial port."""
    return SerialDevice(
        device=device,
        serial_number="1234",
        manufacturer="Virtual serial port",
        description="Some serial port",
    )


def usb_port(device="/dev/ttyUSB1234") -> USBDevice:
    """Mock of a USB serial port."""
    return USBDevice(
        device=device,
        vid="10C4",
        pid="EA60",
        serial_number="1234",
        manufacturer="Virtual serial port",
        description="Some serial port",
    )


async def consume_progress_flow(
    hass: HomeAssistant,
    flow_id: str,
    valid_step_ids: tuple[str, ...],
    flow_manager: ConfigEntriesFlowManager | None = None,
) -> ConfigFlowResult:
    """Consume a progress flow until it is done."""
    if flow_manager is None:
        flow_manager = hass.config_entries.flow

    while True:
        result = await flow_manager.async_configure(flow_id)
        flow_id = result["flow_id"]

        if result["type"] is not FlowResultType.SHOW_PROGRESS:
            break

        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] in valid_step_ids

        await asyncio.sleep(0.1)

    # Ensure all background tasks complete
    await hass.async_block_till_done()
    return result


class DelayedAsyncMock(AsyncMock):
    """AsyncMock that waits a moment before returning, useful for progress steps."""

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Overridden `__call__` with an added delay."""
        await asyncio.sleep(0)
        return await super().__call__(*args, **kwargs)


@pytest.mark.parametrize(
    ("entry_name", "unique_id", "radio_type", "service_info"),
    [
        (
            # TubesZB, old ESPHome devices (ZNP)
            "tubeszb-cc2652-poe",
            "epid=aa:bb:cc:dd:ee:00:00:00",
            RadioType.znp,
            ZeroconfServiceInfo(
                ip_address=ip_address("192.168.1.200"),
                ip_addresses=[ip_address("192.168.1.200")],
                hostname="tubeszb-cc2652-poe.local.",
                name="tubeszb-cc2652-poe._esphomelib._tcp.local.",
                port=6053,  # the ESPHome API port is remapped to 6638
                type="_esphomelib._tcp.local.",
                properties={
                    "project_version": "3.0",
                    "project_name": "tubezb.cc2652-poe",
                    "network": "ethernet",
                    "board": "esp32-poe",
                    "platform": "ESP32",
                    "mac": "8c4b14c33c24",
                    "version": "2023.12.8",
                },
            ),
        ),
        (
            # TubesZB, old ESPHome device (EFR32)
            "tubeszb-efr32-poe",
            "epid=aa:bb:cc:dd:ee:00:00:00",
            RadioType.ezsp,
            ZeroconfServiceInfo(
                ip_address=ip_address("192.168.1.200"),
                ip_addresses=[ip_address("192.168.1.200")],
                hostname="tubeszb-efr32-poe.local.",
                name="tubeszb-efr32-poe._esphomelib._tcp.local.",
                port=6053,  # the ESPHome API port is remapped to 6638
                type="_esphomelib._tcp.local.",
                properties={
                    "project_version": "3.0",
                    "project_name": "tubezb.efr32-poe",
                    "network": "ethernet",
                    "board": "esp32-poe",
                    "platform": "ESP32",
                    "mac": "8c4b14c33c24",
                    "version": "2023.12.8",
                },
            ),
        ),
        (
            # TubesZB, newer devices
            "TubeZB",
            "epid=aa:bb:cc:dd:ee:00:00:00",
            RadioType.znp,
            ZeroconfServiceInfo(
                ip_address=ip_address("192.168.1.200"),
                ip_addresses=[ip_address("192.168.1.200")],
                hostname="tubeszb-cc2652-poe.local.",
                name="tubeszb-cc2652-poe._tubeszb._tcp.local.",
                port=6638,
                properties={
                    "name": "TubeZB",
                    "radio_type": "znp",
                    "version": "1.0",
                    "baud_rate": "115200",
                    "data_flow_control": "software",
                },
                type="_tubeszb._tcp.local.",
            ),
        ),
        (
            # Expected format for all new devices
            "Some Zigbee Gateway (12345)",
            "epid=aa:bb:cc:dd:ee:00:00:00",
            RadioType.znp,
            ZeroconfServiceInfo(
                ip_address=ip_address("192.168.1.200"),
                ip_addresses=[ip_address("192.168.1.200")],
                hostname="some-zigbee-gateway-12345.local.",
                name="Some Zigbee Gateway (12345)._zigbee-coordinator._tcp.local.",
                port=6638,
                properties={"radio_type": "znp", "serial_number": "aabbccddeeff"},
                type="_zigbee-coordinator._tcp.local.",
            ),
        ),
    ],
)
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch(f"bellows.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_zeroconf_discovery(
    entry_name: str,
    unique_id: str,
    radio_type: RadioType,
    service_info: ZeroconfServiceInfo,
    hass: HomeAssistant,
) -> None:
    """Test zeroconf flow -- radio detected."""
    result_init = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=service_info
    )
    assert result_init["step_id"] == "confirm"

    # Confirm port settings
    result_confirm = await hass.config_entries.flow.async_configure(
        result_init["flow_id"], user_input={}
    )

    assert result_confirm["type"] is FlowResultType.MENU
    assert result_confirm["step_id"] == "choose_setup_strategy"

    result_setup = await hass.config_entries.flow.async_configure(
        result_confirm["flow_id"],
        user_input={"next_step_id": config_flow.SETUP_STRATEGY_RECOMMENDED},
    )

    result_form = await consume_progress_flow(
        hass,
        flow_id=result_setup["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    await hass.async_block_till_done()

    assert result_form["type"] is FlowResultType.CREATE_ENTRY
    assert result_form["title"] == ""
    assert result_form["context"]["unique_id"] == unique_id
    assert result_form["data"] == {
        CONF_DEVICE: {
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: None,
            CONF_DEVICE_PATH: "socket://192.168.1.200:6638",
        },
        CONF_RADIO_TYPE: radio_type.name,
    }


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@patch(f"zigpy_zigate.{PROBE_FUNCTION_PATH}")
async def test_legacy_zeroconf_discovery_zigate(
    setup_entry_mock, hass: HomeAssistant
) -> None:
    """Test zeroconf flow -- zigate radio detected."""
    service_info = ZeroconfServiceInfo(
        ip_address=ip_address("192.168.1.200"),
        ip_addresses=[ip_address("192.168.1.200")],
        hostname="_zigate-zigbee-gateway.local.",
        name="some name._zigate-zigbee-gateway._tcp.local.",
        port=1234,
        properties={},
        type="mock_type",
    )
    result_init = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=service_info
    )
    assert result_init["step_id"] == "confirm"

    # Confirm the radio is deprecated
    result_confirm_deprecated = await hass.config_entries.flow.async_configure(
        result_init["flow_id"], user_input={}
    )
    assert result_confirm_deprecated["step_id"] == "verify_radio"
    assert "ZiGate" in result_confirm_deprecated["description_placeholders"]["name"]

    # Confirm port settings
    result_confirm = await hass.config_entries.flow.async_configure(
        result_confirm_deprecated["flow_id"], user_input={}
    )

    assert result_confirm["type"] is FlowResultType.MENU
    assert result_confirm["step_id"] == "choose_setup_strategy"

    result_setup = await hass.config_entries.flow.async_configure(
        result_confirm["flow_id"],
        user_input={"next_step_id": config_flow.SETUP_STRATEGY_RECOMMENDED},
    )

    result_form = await consume_progress_flow(
        hass,
        flow_id=result_setup["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    await hass.async_block_till_done()

    assert result_form["type"] is FlowResultType.CREATE_ENTRY
    assert result_form["title"] == ""
    assert result_form["data"] == {
        CONF_DEVICE: {
            CONF_DEVICE_PATH: "socket://192.168.1.200:1234",
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: None,
        },
        CONF_RADIO_TYPE: "zigate",
    }
    assert result_form["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


async def test_zeroconf_discovery_bad_payload(hass: HomeAssistant) -> None:
    """Test zeroconf flow with a bad payload."""
    service_info = ZeroconfServiceInfo(
        ip_address=ip_address("192.168.1.200"),
        ip_addresses=[ip_address("192.168.1.200")],
        hostname="some.hostname",
        name="any",
        port=1234,
        properties={"radio_type": "some bogus radio"},
        type="_zigbee-coordinator._tcp.local.",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=service_info
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_zeroconf_data"


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_legacy_zeroconf_discovery_ip_change_ignored(hass: HomeAssistant) -> None:
    """Test zeroconf flow that was ignored gets updated."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        unique_id="tubeszb-cc2652-poe",
        source=config_entries.SOURCE_IGNORE,
    )
    entry.add_to_hass(hass)

    service_info = ZeroconfServiceInfo(
        ip_address=ip_address("192.168.1.200"),
        ip_addresses=[ip_address("192.168.1.200")],
        hostname="tubeszb-cc2652-poe.local.",
        name="tubeszb-cc2652-poe._tubeszb._tcp.local.",
        port=6638,
        properties={
            "name": "TubeZB",
            "radio_type": "znp",
            "version": "1.0",
            "baud_rate": "115200",
            "data_flow_control": "software",
        },
        type="_tubeszb._tcp.local.",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=service_info
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_DEVICE] == {
        CONF_DEVICE_PATH: "socket://192.168.1.200:6638",
    }


async def test_legacy_zeroconf_discovery_confirm_final_abort_if_entries(
    hass: HomeAssistant,
) -> None:
    """Test discovery aborts if ZHA set up after confirmation shown."""
    service_info = ZeroconfServiceInfo(
        ip_address=ip_address("192.168.1.200"),
        ip_addresses=[ip_address("192.168.1.200")],
        hostname="tube._tube_zb_gw._tcp.local.",
        name="tube",
        port=6053,
        properties={"name": "tube_123456"},
        type="mock_type",
    )
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=service_info
    )
    assert flow["step_id"] == "confirm"

    # ZHA was somehow set up while we were in the config flow
    with patch(
        "homeassistant.config_entries.ConfigFlow._async_current_entries",
        return_value=[MagicMock()],
    ):
        # Confirm discovery
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], user_input={}
        )

    # Now prompts to migrate instead of aborting
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "choose_setup_strategy"


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_discovery_via_usb(hass: HomeAssistant) -> None:
    """Test usb flow -- radio detected."""
    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    result1 = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )
    await hass.async_block_till_done()

    assert result1["type"] is FlowResultType.FORM
    assert result1["step_id"] == "confirm"

    result2 = await hass.config_entries.flow.async_configure(
        result1["flow_id"], user_input={}
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "choose_setup_strategy"

    with patch("homeassistant.components.zha.async_setup_entry", return_value=None):
        result_setup = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            user_input={"next_step_id": config_flow.SETUP_STRATEGY_RECOMMENDED},
        )

        result3 = await consume_progress_flow(
            hass,
            flow_id=result_setup["flow_id"],
            valid_step_ids=("form_new_network",),
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] == ""
    assert result3["data"] == {
        "device": {
            "baudrate": 115200,
            "flow_control": None,
            "path": "/dev/ttyZIGBEE",
        },
        CONF_RADIO_TYPE: "znp",
    }
    assert result3["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


@patch(
    "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
    AsyncMock(return_value=ProbeResult.PROBING_FAILED),
)
async def test_discovery_via_usb_no_radio(hass: HomeAssistant) -> None:
    """Test usb flow -- no radio detected."""
    discovery_info = UsbServiceInfo(
        device="/dev/null",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"

    with patch("homeassistant.components.zha.async_setup_entry", return_value=None):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "usb_probe_failed"


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_discovery_via_usb_already_setup(hass: HomeAssistant) -> None:
    """Test usb flow -- already setup."""

    MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: {CONF_DEVICE_PATH: "/dev/ttyUSB1"}}
    ).add_to_hass(hass)

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    init_result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )
    await hass.async_block_till_done()

    confirm_result = await hass.config_entries.flow.async_configure(
        init_result["flow_id"],
        user_input={},
    )

    # When we have an existing config entry, we migrate
    assert confirm_result["type"] is FlowResultType.MENU
    assert confirm_result["step_id"] == "choose_migration_strategy"


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_migration_strategy_recommended(hass: HomeAssistant, backup) -> None:
    """Test automatic migration."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )

    with patch(
        "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
        return_value=[backup],
    ):
        result_init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
        )

        result_confirm = await hass.config_entries.flow.async_configure(
            result_init["flow_id"], user_input={}
        )

        assert result_confirm["step_id"] == "choose_migration_strategy"

    with (
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
        ) as mock_restore_backup,
        patch(
            "homeassistant.config_entries.ConfigEntries.async_unload",
            return_value=True,
        ) as mock_async_unload,
    ):
        result_migrate = await hass.config_entries.flow.async_configure(
            result_confirm["flow_id"],
            user_input={"next_step_id": config_flow.MIGRATION_STRATEGY_RECOMMENDED},
        )

        result_recommended = await consume_progress_flow(
            hass,
            flow_id=result_migrate["flow_id"],
            valid_step_ids=("maybe_reset_old_radio", "restore_backup"),
        )

    assert mock_async_unload.mock_calls == [call(entry.entry_id)]
    assert result_recommended["type"] is FlowResultType.ABORT
    assert result_recommended["reason"] == "reconfigure_successful"
    mock_restore_backup.assert_called_once()


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_migration_strategy_recommended_cannot_write(
    hass: HomeAssistant, backup
) -> None:
    """Test recommended migration with a write failure."""
    MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_DEVICE: {CONF_DEVICE_PATH: "/dev/ttyUSB1"},
            CONF_RADIO_TYPE: "ezsp",
        },
    ).add_to_hass(hass)

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    result_init = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )

    with patch(
        "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
        return_value=[backup],
    ):
        result_confirm = await hass.config_entries.flow.async_configure(
            result_init["flow_id"], user_input={}
        )

    assert result_confirm["step_id"] == "choose_migration_strategy"

    with patch(
        "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
        new_callable=DelayedAsyncMock,
        side_effect=CannotWriteNetworkSettings("test error"),
    ) as mock_restore_backup:
        result_migrate = await hass.config_entries.flow.async_configure(
            result_confirm["flow_id"],
            user_input={"next_step_id": config_flow.MIGRATION_STRATEGY_RECOMMENDED},
        )

        result_recommended = await consume_progress_flow(
            hass,
            flow_id=result_migrate["flow_id"],
            valid_step_ids=("maybe_reset_old_radio", "restore_backup"),
        )

    assert mock_restore_backup.call_count == 1
    assert result_recommended["type"] is FlowResultType.ABORT
    assert result_recommended["reason"] == "cannot_restore_backup"
    assert "test error" in result_recommended["description_placeholders"]["error"]


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_multiple_zha_entries_aborts(hass: HomeAssistant) -> None:
    """Test flow aborts if there are multiple ZHA config entries."""
    MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: {CONF_DEVICE_PATH: "/dev/ttyUSB1"}}
    ).add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: {CONF_DEVICE_PATH: "/dev/ttyUSB2"}}
    ).add_to_hass(hass)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    result_init = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )

    result_confirm = await hass.config_entries.flow.async_configure(
        result_init["flow_id"], user_input={}
    )

    assert result_confirm["step_id"] == "choose_migration_strategy"

    result_recommended = await hass.config_entries.flow.async_configure(
        result_confirm["flow_id"],
        user_input={"next_step_id": config_flow.MIGRATION_STRATEGY_ADVANCED},
    )

    result_reuse = await hass.config_entries.flow.async_configure(
        result_recommended["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_REUSE_SETTINGS},
    )

    assert result_reuse["type"] is FlowResultType.ABORT
    assert result_reuse["reason"] == "single_instance_allowed"


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_discovery_via_usb_duplicate_unique_id(hass: HomeAssistant) -> None:
    """Test USB discovery with duplicate unique_id config entry."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="AAAA:AAAA_1234_test_zigbee radio",
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB1",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            }
        },
    )
    entry.add_to_hass(hass)

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_discovery_via_usb_deconz_already_discovered(hass: HomeAssistant) -> None:
    """Test usb flow -- deconz discovered."""
    result = await hass.config_entries.flow.async_init(
        "deconz",
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="mock_st",
            ssdp_location="http://1.2.3.4:80/",
            upnp={
                ATTR_UPNP_MANUFACTURER_URL: "http://www.dresden-elektronik.de",
                ATTR_UPNP_SERIAL: "0000000000000000",
            },
        ),
        context={"source": SOURCE_SSDP},
    )
    await hass.async_block_till_done()
    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_zha_device"


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_discovery_via_usb_deconz_already_setup(hass: HomeAssistant) -> None:
    """Test usb flow -- deconz setup."""
    MockConfigEntry(domain="deconz", data={}).add_to_hass(hass)
    await hass.async_block_till_done()
    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_zha_device"


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_discovery_via_usb_deconz_ignored(hass: HomeAssistant) -> None:
    """Test usb flow -- deconz ignored."""
    MockConfigEntry(
        domain="deconz", source=config_entries.SOURCE_IGNORE, data={}
    ).add_to_hass(hass)
    await hass.async_block_till_done()
    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_discovery_via_usb_zha_ignored_updates(hass: HomeAssistant) -> None:
    """Test usb flow that was ignored gets updated."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        source=config_entries.SOURCE_IGNORE,
        data={},
        unique_id="AAAA:AAAA_1234_test_zigbee radio",
    )
    entry.add_to_hass(hass)
    await hass.async_block_till_done()
    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_DEVICE] == {
        CONF_DEVICE_PATH: "/dev/ttyZIGBEE",
    }


async def test_discovery_via_usb_same_device_already_setup(hass: HomeAssistant) -> None:
    """Test discovery aborting if ZHA is already setup."""
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: {CONF_DEVICE_PATH: "/dev/serial/by-id/usb-device123"}},
    ).add_to_hass(hass)

    # Discovery info with the same device but different path format
    discovery_info = UsbServiceInfo(
        device="/dev/ttyUSB0",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )

    with patch(
        "homeassistant.components.zha.config_flow.usb.get_serial_by_id",
        return_value="/dev/serial/by-id/usb-device123",
    ) as mock_get_serial_by_id:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
        )
        await hass.async_block_till_done()

    # Verify get_serial_by_id was called to normalize the path
    assert mock_get_serial_by_id.mock_calls == [call("/dev/ttyUSB0")]

    # Should abort since it's the same device
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


MOVED_RADIO_BY_ID = "/dev/serial/by-id/usb-ITEAD_SONOFF_Zigbee_3.0_USB_Dongle_Plus_V2_20231214135603-if00"
MOVED_RADIO_PROXY = (
    "esphome-hass://esphome/01M0EP649N48N88Z52ZG2B21VT?port_udev_id="
    "usb-ITEAD_SONOFF_Zigbee_3.0_USB_Dongle_Plus_V2_20231214135603-if00"
)


MOVED_RADIO_DISCOVERY = UsbServiceInfo(
    device=MOVED_RADIO_PROXY,
    vid="1A86",
    pid="55D4",
    serial_number="20231214135603",
    manufacturer="ITEAD",
    description="SONOFF Zigbee 3.0 USB Dongle Plus V2",
)


async def _async_scan_usb(hass: HomeAssistant, ports: list[USBDevice]) -> None:
    """Set up USB and let it scan the given ports, without starting discovery."""
    with (
        patch("homeassistant.components.usb.async_get_usb", return_value=[]),
        patch_scanned_serial_ports(return_value=ports),
    ):
        assert await async_setup_component(hass, "usb", {"usb": {}})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("state", "reloads"),
    [
        pytest.param(ConfigEntryState.LOADED, 1, id="loaded"),
        pytest.param(ConfigEntryState.SETUP_RETRY, 1, id="setup_retry"),
        pytest.param(ConfigEntryState.SETUP_ERROR, 1, id="setup_error"),
        pytest.param(ConfigEntryState.NOT_LOADED, 0, id="not_loaded"),
    ],
)
@pytest.mark.usefixtures("force_usb_polling_watcher")
async def test_discovery_via_usb_follows_moved_radio(
    hass: HomeAssistant, state: ConfigEntryState, reloads: int
) -> None:
    """A configured radio discovered at another path is followed there."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_DEVICE: {CONF_DEVICE_PATH: MOVED_RADIO_BY_ID, CONF_BAUDRATE: 115200}
        },
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, state)

    await _async_scan_usb(
        hass,
        [
            USBDevice(
                device=MOVED_RADIO_PROXY,
                vid="1A86",
                pid="55D4",
                serial_number="20231214135603",
                manufacturer="ITEAD",
                description="SONOFF Zigbee 3.0 USB Dongle Plus V2",
            ),
        ],
    )

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USB}, data=MOVED_RADIO_DISCOVERY
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"
    assert entry.data == {
        CONF_DEVICE: {CONF_DEVICE_PATH: MOVED_RADIO_PROXY, CONF_BAUDRATE: 115200}
    }
    assert mock_reload.mock_calls == [call(entry.entry_id)] * reloads


@pytest.mark.usefixtures("force_usb_polling_watcher")
async def test_discovery_via_usb_does_not_follow_present_radio(
    hass: HomeAssistant,
) -> None:
    """A second radio that cannot be told apart from the configured one is new."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: {CONF_DEVICE_PATH: MOVED_RADIO_BY_ID}},
    )
    entry.add_to_hass(hass)

    await _async_scan_usb(
        hass,
        [
            USBDevice(
                device=MOVED_RADIO_BY_ID,
                vid="1A86",
                pid="55D4",
                serial_number="20231214135603",
                manufacturer="ITEAD",
                description="SONOFF Zigbee 3.0 USB Dongle Plus V2",
            ),
            USBDevice(
                device=MOVED_RADIO_PROXY,
                vid="1A86",
                pid="55D4",
                serial_number="20231214135603",
                manufacturer="ITEAD",
                description="SONOFF Zigbee 3.0 USB Dongle Plus V2",
            ),
        ],
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=MOVED_RADIO_DISCOVERY
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert entry.data == {CONF_DEVICE: {CONF_DEVICE_PATH: MOVED_RADIO_BY_ID}}


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_legacy_zeroconf_discovery_already_setup(hass: HomeAssistant) -> None:
    """Test zeroconf flow -- radio detected."""
    service_info = ZeroconfServiceInfo(
        ip_address=ip_address("192.168.1.200"),
        ip_addresses=[ip_address("192.168.1.200")],
        hostname="_tube_zb_gw._tcp.local.",
        name="mock_name",
        port=6053,
        properties={"name": "tube_123456"},
        type="mock_type",
    )

    MockConfigEntry(
        domain=DOMAIN, data={CONF_DEVICE: {CONF_DEVICE_PATH: "/dev/ttyUSB1"}}
    ).add_to_hass(hass)

    init_result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=service_info
    )
    await hass.async_block_till_done()

    confirm_result = await hass.config_entries.flow.async_configure(
        init_result["flow_id"],
        user_input={},
    )

    # When we have an existing config entry, we migrate
    assert confirm_result["type"] is FlowResultType.MENU
    assert confirm_result["step_id"] == "choose_migration_strategy"


async def test_zeroconf_discovery_via_socket_already_setup_with_ip_match(
    hass: HomeAssistant,
) -> None:
    """Test zeroconf aborts when ZHA uses socket with matching IP."""
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: {CONF_DEVICE_PATH: "socket://192.168.1.101:6638"}},
    ).add_to_hass(hass)

    service_info = ZeroconfServiceInfo(
        ip_address=ip_address("192.168.1.100"),
        ip_addresses=[
            ip_address("192.168.1.100"),
            ip_address("192.168.1.101"),  # Matches config entry
        ],
        hostname="tube-zigbee-gw.local.",
        name="mock_name",
        port=6638,
        properties={"name": "tube_123456"},
        type="mock_type",
    )

    # Discovery should abort due to single instance check
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=service_info
    )
    await hass.async_block_till_done()

    # Should abort since one of the advertised IPs matches existing socket path
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_zeroconf_not_onboarded(hass: HomeAssistant) -> None:
    """Test zeroconf discovery needing confirmation when not onboarded."""
    service_info = ZeroconfServiceInfo(
        ip_address=ip_address("192.168.1.100"),
        ip_addresses=[ip_address("192.168.1.100")],
        hostname="tube-zigbee-gw.local.",
        name="mock_name",
        port=6638,
        properties={"name": "tube_123456"},
        type="mock_type",
    )
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=False
    ):
        result_create = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=service_info,
        )
        await hass.async_block_till_done()

    # not automatically confirmed
    assert result_create["type"] is FlowResultType.FORM
    assert result_create["step_id"] == "confirm"


@patch(
    "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
    mock_detect_radio_type(radio_type=RadioType.deconz),
)
async def test_user_flow(hass: HomeAssistant) -> None:
    """Test user flow -- radio detected."""

    port = usb_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USER},
        data={
            zigpy.config.CONF_DEVICE_PATH: port.device,
        },
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "choose_setup_strategy"

    with patch("homeassistant.components.zha.async_setup_entry", return_value=None):
        result_setup = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={"next_step_id": config_flow.SETUP_STRATEGY_RECOMMENDED},
        )

        result2 = await consume_progress_flow(
            hass,
            flow_id=result_setup["flow_id"],
            valid_step_ids=("form_new_network",),
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == ""
    assert result2["data"] == {
        "device": {
            "path": port.device,
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: None,
        },
        CONF_RADIO_TYPE: "deconz",
    }
    assert result2["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


@patch(
    "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
    AsyncMock(return_value=ProbeResult.PROBING_FAILED),
)
async def test_user_flow_not_detected(hass: HomeAssistant) -> None:
    """Test user flow, radio not detected."""

    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USER},
        data={
            zigpy.config.CONF_DEVICE_PATH: port.device,
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: None,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_pick_radio_type"


async def test_user_flow_show_form(hass: HomeAssistant) -> None:
    """Test user step form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "choose_serial_port"


@pytest.mark.parametrize("radio_type", RadioType.list())
async def test_pick_radio_flow(hass: HomeAssistant, radio_type) -> None:
    """Test radio picker."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: "manual_pick_radio_type"},
        data={CONF_RADIO_TYPE: radio_type},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_port_config"


async def _detect_radio_and_create_entry(hass: HomeAssistant) -> ConfigFlowResult:
    """Pick a serial port, let the radio type be detected and create the entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USER},
        data={zigpy.config.CONF_DEVICE_PATH: "/dev/null"},
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "choose_setup_strategy"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.SETUP_STRATEGY_RECOMMENDED},
    )
    return await consume_progress_flow(
        hass,
        flow_id=result["flow_id"],
        valid_step_ids=("form_new_network",),
    )


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@patch(f"bellows.{PROBE_FUNCTION_PATH}", return_value=False)
@patch(f"zigpy_deconz.{PROBE_FUNCTION_PATH}", return_value=False)
@patch(f"zigpy_zigate.{PROBE_FUNCTION_PATH}", return_value=False)
@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", return_value=True)
async def test_detect_radio_type_success(
    znp_probe, zigate_probe, deconz_probe, bellows_probe, hass: HomeAssistant
) -> None:
    """Test detect radios successfully."""
    result = await _detect_radio_and_create_entry(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_RADIO_TYPE] == "znp"
    assert result["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"
    assert result["data"][CONF_DEVICE][CONF_DEVICE_PATH] == "/dev/null"

    assert bellows_probe.await_count == 1
    assert znp_probe.await_count == 1
    assert deconz_probe.await_count == 0
    assert zigate_probe.await_count == 0


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@patch(
    f"bellows.{PROBE_FUNCTION_PATH}",
    return_value={
        zigpy.config.CONF_DEVICE_BAUDRATE: 460800,
        zigpy.config.CONF_DEVICE_PATH: "/dev/null",
    },
)
@patch(f"zigpy_deconz.{PROBE_FUNCTION_PATH}", return_value=False)
@patch(f"zigpy_zigate.{PROBE_FUNCTION_PATH}", return_value=False)
@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", return_value=False)
async def test_detect_radio_type_success_with_settings(
    znp_probe, zigate_probe, deconz_probe, bellows_probe, hass: HomeAssistant
) -> None:
    """Test detect radios successfully but probing returns new settings."""
    result = await _detect_radio_and_create_entry(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_RADIO_TYPE] == "ezsp"
    assert result["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"
    assert result["data"][CONF_DEVICE][zigpy.config.CONF_DEVICE_BAUDRATE] == 460800
    assert result["data"][CONF_DEVICE][CONF_DEVICE_PATH] == "/dev/null"

    assert bellows_probe.await_count == 1
    assert znp_probe.await_count == 0
    assert deconz_probe.await_count == 0
    assert zigate_probe.await_count == 0


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@patch(f"bellows.{PROBE_FUNCTION_PATH}", return_value=False)
async def test_user_port_config_fail(
    probe_mock: AsyncMock, hass: HomeAssistant
) -> None:
    """Test port config flow."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: "manual_pick_radio_type"},
        data={CONF_RADIO_TYPE: RadioType.ezsp.description},
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_DEVICE_PATH: "/dev/ttyUSB33",
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: "none",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_port_config"
    assert result["errors"]["base"] == "cannot_connect"
    assert probe_mock.await_count == 1

    probe_mock.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_DEVICE_PATH: "/dev/ttyUSB33",
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: "none",
        },
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "choose_setup_strategy"

    result_setup = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.SETUP_STRATEGY_RECOMMENDED},
    )

    result2 = await consume_progress_flow(
        hass,
        flow_id=result_setup["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    assert result2["type"] is FlowResultType.CREATE_ENTRY


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@patch(f"bellows.{PROBE_FUNCTION_PATH}", return_value=True)
async def test_user_port_config(probe_mock, hass: HomeAssistant) -> None:
    """Test port config."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: "manual_pick_radio_type"},
        data={CONF_RADIO_TYPE: RadioType.ezsp.description},
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={zigpy.config.CONF_DEVICE_PATH: "/dev/ttyUSB33"},
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "choose_setup_strategy"

    result_setup = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.SETUP_STRATEGY_RECOMMENDED},
    )

    result2 = await consume_progress_flow(
        hass,
        flow_id=result_setup["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    await hass.async_block_till_done()

    assert (
        result2["data"][zigpy.config.CONF_DEVICE][zigpy.config.CONF_DEVICE_PATH]
        == "/dev/ttyUSB33"
    )
    assert result2["data"][CONF_RADIO_TYPE] == "ezsp"
    assert probe_mock.await_count == 1


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_hardware_not_onboarded(mock_app: AsyncMock, hass: HomeAssistant) -> None:
    """Test hardware flow."""
    # The adapter does not hold a network until one is formed
    mock_app.load_network_info.side_effect = NetworkNotFormed()

    async def form_network() -> None:
        mock_app.load_network_info.side_effect = None

    mock_app.form_network.side_effect = form_network

    data = {
        "name": "Yellow",
        "radio_type": "efr32",
        "port": {
            "path": "/dev/ttyAMA1",
            "baudrate": 115200,
            "flow_control": "hardware",
        },
    }
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=False
    ):
        result_init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_HARDWARE}, data=data
        )

        result_create = await consume_progress_flow(
            hass,
            flow_id=result_init["flow_id"],
            valid_step_ids=("form_new_network",),
        )
        await hass.async_block_till_done()

    mock_app.form_network.assert_awaited_once()
    assert result_create["title"] == ""
    assert result_create["data"] == {
        CONF_DEVICE: {
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: "hardware",
            CONF_DEVICE_PATH: "/dev/ttyAMA1",
        },
        CONF_RADIO_TYPE: "ezsp",
    }


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_hardware_no_flow_strategy(hass: HomeAssistant) -> None:
    """Test hardware flow."""
    data = {
        "name": "Yellow",
        "radio_type": "efr32",
        "port": {
            "path": "/dev/ttyAMA1",
            "baudrate": 115200,
            "flow_control": "hardware",
        },
    }
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=True
    ):
        result1 = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_HARDWARE}, data=data
        )

    # Confirm discovery
    assert result1["type"] is FlowResultType.FORM
    assert result1["step_id"] == "confirm"

    result2 = await hass.config_entries.flow.async_configure(
        result1["flow_id"],
        user_input={},
    )

    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "choose_setup_strategy"

    result_setup = await hass.config_entries.flow.async_configure(
        result2["flow_id"],
        user_input={"next_step_id": config_flow.SETUP_STRATEGY_RECOMMENDED},
    )

    result_create = await consume_progress_flow(
        hass,
        flow_id=result_setup["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    await hass.async_block_till_done()

    assert result_create["title"] == ""
    assert result_create["data"] == {
        CONF_DEVICE: {
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: "hardware",
            CONF_DEVICE_PATH: "/dev/ttyAMA1",
        },
        CONF_RADIO_TYPE: "ezsp",
    }


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_hardware_flow_strategy_advanced(hass: HomeAssistant) -> None:
    """Test advanced flow strategy for hardware flow."""
    data = {
        "name": "Yellow",
        "radio_type": "efr32",
        "port": {
            "path": "/dev/ttyAMA1",
            "baudrate": 115200,
            "flow_control": "hardware",
        },
        "flow_strategy": "advanced",
    }
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=True
    ):
        result_hardware = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_HARDWARE}, data=data
        )

    assert result_hardware["type"] is FlowResultType.FORM
    assert result_hardware["step_id"] == "confirm"

    confirm_result = await hass.config_entries.flow.async_configure(
        result_hardware["flow_id"],
        user_input={},
    )

    assert confirm_result["type"] is FlowResultType.MENU
    assert confirm_result["step_id"] == "choose_formation_strategy"

    result_form = await hass.config_entries.flow.async_configure(
        confirm_result["flow_id"],
        user_input={"next_step_id": "form_new_network"},
    )

    result_create = await consume_progress_flow(
        hass,
        flow_id=result_form["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    await hass.async_block_till_done()

    assert result_create["type"] is FlowResultType.CREATE_ENTRY
    assert result_create["title"] == ""
    assert result_create["data"] == {
        CONF_DEVICE: {
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: "hardware",
            CONF_DEVICE_PATH: "/dev/ttyAMA1",
        },
        CONF_RADIO_TYPE: "ezsp",
    }
    assert result_create["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_hardware_flow_strategy_recommended(hass: HomeAssistant) -> None:
    """Test recommended flow strategy for hardware flow."""
    data = {
        "name": "Yellow",
        "radio_type": "efr32",
        "port": {
            "path": "/dev/ttyAMA1",
            "baudrate": 115200,
            "flow_control": "hardware",
        },
        "flow_strategy": "recommended",
    }
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=True
    ):
        result_hardware = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_HARDWARE}, data=data
        )

    assert result_hardware["type"] is FlowResultType.FORM
    assert result_hardware["step_id"] == "confirm"

    result_confirm = await hass.config_entries.flow.async_configure(
        result_hardware["flow_id"],
        user_input={},
    )

    result_create = await consume_progress_flow(
        hass,
        flow_id=result_confirm["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    await hass.async_block_till_done()

    assert result_create["type"] is FlowResultType.CREATE_ENTRY
    assert result_create["title"] == ""
    assert result_create["data"] == {
        CONF_DEVICE: {
            CONF_BAUDRATE: 115200,
            CONF_FLOW_CONTROL: "hardware",
            CONF_DEVICE_PATH: "/dev/ttyAMA1",
        },
        CONF_RADIO_TYPE: "ezsp",
    }
    assert result_create["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_hardware_migration_flow_strategy_advanced(
    hass: HomeAssistant,
    backup: zigpy.backups.NetworkBackup,
) -> None:
    """Test advanced flow strategy for hardware migration flow."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    data = {
        "name": "Yellow",
        "radio_type": "efr32",
        "port": {
            "path": "/dev/ttyAMA1",
            "baudrate": 115200,
            "flow_control": "hardware",
        },
        "flow_strategy": "advanced",
    }
    with (
        patch(
            "homeassistant.components.onboarding.async_is_onboarded", return_value=True
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[backup],
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
        ) as mock_restore_backup,
        patch(
            "homeassistant.config_entries.ConfigEntries.async_unload",
            return_value=True,
        ) as mock_async_unload,
    ):
        result_hardware = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_HARDWARE}, data=data
        )

        assert result_hardware["type"] is FlowResultType.FORM
        assert result_hardware["step_id"] == "confirm"

        result_confirm = await hass.config_entries.flow.async_configure(
            result_hardware["flow_id"], user_input={}
        )

        assert result_confirm["type"] is FlowResultType.MENU
        assert result_confirm["step_id"] == "choose_formation_strategy"

        result_form = await hass.config_entries.flow.async_configure(
            result_confirm["flow_id"],
            user_input={"next_step_id": "form_new_network"},
        )

        result_formation_strategy = await consume_progress_flow(
            hass,
            flow_id=result_form["flow_id"],
            valid_step_ids=("form_new_network",),
        )
        await hass.async_block_till_done()

    assert result_formation_strategy["type"] is FlowResultType.ABORT
    assert result_formation_strategy["reason"] == "reconfigure_successful"
    assert mock_async_unload.call_count == 0
    assert mock_restore_backup.call_count == 0


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_hardware_migration_flow_strategy_recommended(
    hass: HomeAssistant,
    backup: zigpy.backups.NetworkBackup,
) -> None:
    """Test recommended flow strategy for hardware migration flow."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    data = {
        "name": "Yellow",
        "radio_type": "efr32",
        "port": {
            "path": "/dev/ttyAMA1",
            "baudrate": 115200,
            "flow_control": "hardware",
        },
        "flow_strategy": "recommended",
    }
    with (
        patch(
            "homeassistant.components.onboarding.async_is_onboarded", return_value=True
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[backup],
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
        ) as mock_restore_backup,
        patch(
            "homeassistant.config_entries.ConfigEntries.async_unload",
            return_value=True,
        ) as mock_async_unload,
    ):
        result_hardware = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_HARDWARE}, data=data
        )

        assert result_hardware["type"] is FlowResultType.FORM
        assert result_hardware["step_id"] == "confirm"

        result_migrate = await hass.config_entries.flow.async_configure(
            result_hardware["flow_id"], user_input={}
        )

        result_confirm = await consume_progress_flow(
            hass,
            flow_id=result_migrate["flow_id"],
            valid_step_ids=("maybe_reset_old_radio", "restore_backup"),
        )

    assert result_confirm["type"] is FlowResultType.ABORT
    assert result_confirm["reason"] == "reconfigure_successful"
    assert mock_async_unload.mock_calls == [call(entry.entry_id)]
    assert mock_restore_backup.call_count == 1


@pytest.mark.parametrize(
    "data", [None, {}, {"radio_type": "best_radio"}, {"radio_type": "efr32"}]
)
async def test_hardware_invalid_data(hass: HomeAssistant, data) -> None:
    """Test onboarding flow -- invalid data."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_HARDWARE}, data=data
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_hardware_data"


def test_allow_overwrite_ezsp_ieee() -> None:
    """Test modifying the backup to allow bellows to override the IEEE address."""
    backup = zigpy.backups.NetworkBackup()
    new_backup = radio_manager._allow_overwrite_ezsp_ieee(backup)

    assert backup != new_backup
    assert new_backup.network_info.stack_specific["ezsp"][EZSP_OVERWRITE_EUI64] is True


def test_prevent_overwrite_ezsp_ieee() -> None:
    """Test modifying the backup to prevent bellows from overriding the IEEE address."""
    backup = zigpy.backups.NetworkBackup()
    backup.network_info.stack_specific["ezsp"] = {EZSP_OVERWRITE_EUI64: True}
    new_backup = radio_manager._prevent_overwrite_ezsp_ieee(backup)

    assert backup != new_backup
    assert not new_backup.network_info.stack_specific.get("ezsp", {}).get(
        EZSP_OVERWRITE_EUI64
    )


@pytest.fixture
def advanced_pick_radio(hass: HomeAssistant) -> Generator[RadioPicker]:
    """Fixture for the first step of the config flow (where a radio is picked)."""

    async def wrapper(radio_type: RadioType) -> ConfigFlowResult:
        port = com_port()

        with patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
            mock_detect_radio_type(radio_type=radio_type),
        ):
            result = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={CONF_SOURCE: SOURCE_USER},
                data={
                    zigpy.config.CONF_DEVICE_PATH: port.device,
                },
            )

        assert result["type"] is FlowResultType.MENU
        assert result["step_id"] == "choose_setup_strategy"

        advanced_strategy_result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={"next_step_id": config_flow.SETUP_STRATEGY_ADVANCED},
        )

        assert advanced_strategy_result["type"] is FlowResultType.MENU
        assert advanced_strategy_result["step_id"] == "choose_formation_strategy"

        return advanced_strategy_result

    with patch("homeassistant.components.zha.async_setup_entry", return_value=None):
        yield wrapper


async def test_strategy_no_network_settings(
    advanced_pick_radio: RadioPicker, mock_app: AsyncMock, hass: HomeAssistant
) -> None:
    """Test formation strategy when no network settings are present."""
    mock_app.load_network_info = DelayedAsyncMock(side_effect=NetworkNotFormed())

    result = await advanced_pick_radio(RadioType.ezsp)
    assert (
        config_flow.FORMATION_REUSE_SETTINGS
        not in result["data_schema"].schema["next_step_id"].container
    )


async def test_formation_strategy_form_new_network(
    advanced_pick_radio: RadioPicker, mock_app: AsyncMock, hass: HomeAssistant
) -> None:
    """Test forming a new network."""
    result = await advanced_pick_radio(RadioType.ezsp)

    result_form = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_FORM_NEW_NETWORK},
    )

    result2 = await consume_progress_flow(
        hass,
        flow_id=result_form["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    await hass.async_block_till_done()

    # A new network will be formed
    mock_app.form_network.assert_called_once()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


async def test_formation_strategy_form_initial_network(
    advanced_pick_radio: RadioPicker, mock_app: AsyncMock, hass: HomeAssistant
) -> None:
    """Test forming a new network, with no previous settings on the radio."""
    # Initially, no network is formed
    mock_app.load_network_info = DelayedAsyncMock(side_effect=NetworkNotFormed())

    # After form_network is called, load_network_info should return the network settings
    async def form_network_side_effect(*args, **kwargs):
        mock_app.load_network_info = AsyncMock(return_value=mock_app.state.network_info)

    mock_app.form_network.side_effect = form_network_side_effect

    result = await advanced_pick_radio(RadioType.ezsp)
    result_form = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_FORM_INITIAL_NETWORK},
    )

    result2 = await consume_progress_flow(
        hass,
        flow_id=result_form["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    await hass.async_block_till_done()

    # A new network will be formed
    mock_app.form_network.assert_called_once()

    assert result2["type"] is FlowResultType.CREATE_ENTRY


async def test_formation_strategy_form_initial_network_failure(
    advanced_pick_radio: RadioPicker, mock_app: AsyncMock, hass: HomeAssistant
) -> None:
    """Test forming a new network that fails with an exception."""
    # Mock form_network to raise an exception
    mock_app.form_network.side_effect = DelayedAsyncMock(
        side_effect=Exception("Network formation failed")
    )

    result = await advanced_pick_radio(RadioType.ezsp)
    result_form = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_FORM_NEW_NETWORK},
    )

    result2 = await consume_progress_flow(
        hass,
        flow_id=result_form["flow_id"],
        valid_step_ids=("form_new_network",),
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "cannot_form_network"
    assert "Network formation failed" in result2["description_placeholders"]["error"]

    # Verify form_network was called
    mock_app.form_network.assert_called_once()


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_onboarding_auto_formation_new_hardware(
    mock_app: AsyncMock, hass: HomeAssistant
) -> None:
    """Test auto network formation with new hardware during onboarding."""
    # Initially, no network is formed
    mock_app.load_network_info = DelayedAsyncMock(side_effect=NetworkNotFormed())
    mock_app.get_device = MagicMock(
        return_value=MagicMock(spec=zigpy.device.ZigbeeDevice)
    )

    # After form_network is called, load_network_info should return the network settings
    async def form_network_side_effect(*args, **kwargs):
        mock_app.load_network_info = AsyncMock(return_value=mock_app.state.network_info)

    mock_app.form_network.side_effect = form_network_side_effect

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )

    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=False
    ):
        result_init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
        )

        result = await consume_progress_flow(
            hass,
            flow_id=result_init["flow_id"],
            valid_step_ids=("form_new_network",),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == ""
    assert result["data"] == {
        "device": {
            "baudrate": 115200,
            "flow_control": None,
            "path": "/dev/ttyZIGBEE",
        },
        CONF_RADIO_TYPE: "znp",
    }


@pytest.mark.parametrize(
    ("source", "data"),
    [
        pytest.param(
            SOURCE_USB,
            UsbServiceInfo(
                device="/dev/ttyZIGBEE",
                pid="AAAA",
                vid="AAAA",
                serial_number="1234",
                description="zigbee radio",
                manufacturer="test",
            ),
            id="usb",
        ),
        pytest.param(
            config_entries.SOURCE_HARDWARE,
            {
                "name": "Yellow",
                "radio_type": "efr32",
                "port": {
                    "path": "/dev/ttyAMA1",
                    "baudrate": 115200,
                    "flow_control": "hardware",
                },
            },
            id="hardware",
        ),
    ],
)
@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_onboarding_does_not_form_over_existing_network(
    source: str,
    data: UsbServiceInfo | dict[str, Any],
    mock_app: AsyncMock,
    hass: HomeAssistant,
) -> None:
    """Test onboarding never replaces a network the adapter already holds."""
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=False
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )
        await hass.async_block_till_done()

    # The network was only read, not changed
    mock_app.load_network_info.assert_awaited()
    mock_app.form_network.assert_not_called()
    mock_app.write_network_info.assert_not_called()
    mock_app.reset_network_info.assert_not_called()

    # The user has to pick what happens to the network
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "choose_formation_strategy"
    assert result["menu_options"] == [
        config_flow.FORMATION_REUSE_SETTINGS,
        config_flow.FORMATION_UPLOAD_MANUAL_BACKUP,
        config_flow.FORMATION_FORM_NEW_NETWORK,
    ]


@pytest.mark.parametrize(
    ("method", "error"),
    [
        pytest.param("connect", OSError("Port is busy"), id="connect"),
        pytest.param("load_network_info", TimeoutError(), id="load_network_info"),
    ],
)
async def test_onboarding_aborts_if_adapter_cannot_be_read(
    method: str, error: Exception, mock_app: AsyncMock, hass: HomeAssistant
) -> None:
    """Test onboarding does not form a network if the adapter cannot be read."""
    getattr(mock_app, method).side_effect = error

    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=False
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HARDWARE},
            data={
                "name": "Yellow",
                "radio_type": "efr32",
                "port": {
                    "path": "/dev/ttyAMA1",
                    "baudrate": 115200,
                    "flow_control": "hardware",
                },
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_read_network_settings"
    mock_app.form_network.assert_not_called()


async def test_onboarding_menu_reopened_if_adapter_cannot_be_read(
    mock_app: AsyncMock, hass: HomeAssistant
) -> None:
    """Test opening the waiting menu aborts if the adapter can no longer be read."""
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=False
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HARDWARE},
            data={
                "name": "Yellow",
                "radio_type": "efr32",
                "port": {
                    "path": "/dev/ttyAMA1",
                    "baudrate": 115200,
                    "flow_control": "hardware",
                },
            },
        )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "choose_formation_strategy"

    # Other software uses the adapter by the time the user opens the discovered flow
    mock_app.connect.side_effect = OSError("Port is busy")
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_read_network_settings"
    mock_app.form_network.assert_not_called()


async def test_formation_strategy_reuse_settings(
    advanced_pick_radio: RadioPicker, mock_app: AsyncMock, hass: HomeAssistant
) -> None:
    """Test reusing existing network settings."""
    result = await advanced_pick_radio(RadioType.ezsp)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_REUSE_SETTINGS},
    )
    await hass.async_block_till_done()

    # Nothing will be written when settings are reused
    mock_app.write_network_info.assert_not_called()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


@patch("homeassistant.components.zha.radio_manager._allow_overwrite_ezsp_ieee")
async def test_formation_strategy_restore_manual_backup_non_ezsp(
    allow_overwrite_ieee_mock,
    advanced_pick_radio: RadioPicker,
    mock_app: AsyncMock,
    backup: zigpy.backups.NetworkBackup,
    hass: HomeAssistant,
) -> None:
    """Test restoring a manual backup on non-EZSP coordinators."""
    result = await advanced_pick_radio(RadioType.znp)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_UPLOAD_MANUAL_BACKUP},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "upload_manual_backup"

    uploaded_file_id = str(uuid.uuid4())
    with patch(
        "homeassistant.components.zha.config_flow.process_uploaded_file"
    ) as process_mock:
        process_mock.return_value.__enter__.return_value.read_text.return_value = (
            json.dumps(backup.as_dict())
        )
        result_upload = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            user_input={config_flow.UPLOADED_BACKUP_FILE: uploaded_file_id},
        )

        result3 = await consume_progress_flow(
            hass,
            flow_id=result_upload["flow_id"],
            valid_step_ids=("restore_backup",),
        )

    process_mock.assert_called_once_with(hass, uploaded_file_id)
    mock_app.backups.restore_backup.assert_called_once()
    assert mock_app.backups.restore_backup.mock_calls[0].args[0] == backup
    allow_overwrite_ieee_mock.assert_not_called()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["data"][CONF_RADIO_TYPE] == "znp"
    assert result3["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


@patch("homeassistant.components.zha.radio_manager._allow_overwrite_ezsp_ieee")
async def test_formation_strategy_restore_manual_backup_overwrite_ieee_ezsp(
    allow_overwrite_ieee_mock,
    advanced_pick_radio: RadioPicker,
    backup,
    hass: HomeAssistant,
) -> None:
    """Test restoring a manual backup on EZSP coordinators (overwrite IEEE)."""
    result = await advanced_pick_radio(RadioType.ezsp)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_UPLOAD_MANUAL_BACKUP},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "upload_manual_backup"

    with (
        patch(
            "homeassistant.components.zha.config_flow.ZhaConfigFlowHandler._parse_uploaded_backup",
            return_value=backup,
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
            new_callable=DelayedAsyncMock,
            side_effect=[
                DestructiveWriteNetworkSettings("Radio IEEE change is permanent"),
                None,
            ],
        ) as mock_restore_backup,
    ):
        result_upload = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            user_input={config_flow.UPLOADED_BACKUP_FILE: str(uuid.uuid4())},
        )

        result3 = await consume_progress_flow(
            hass,
            flow_id=result_upload["flow_id"],
            valid_step_ids=("restore_backup",),
        )

        assert mock_restore_backup.call_count == 1
        assert not mock_restore_backup.mock_calls[0].kwargs.get("overwrite_ieee")
        mock_restore_backup.reset_mock()

        # The radio requires user confirmation for restore
        assert result3["type"] is FlowResultType.FORM
        assert result3["step_id"] == "confirm_ezsp_ieee_overwrite"

        result_confirm = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            user_input={config_flow.OVERWRITE_COORDINATOR_IEEE: True},
        )

        result_final = await consume_progress_flow(
            hass,
            flow_id=result_confirm["flow_id"],
            valid_step_ids=("restore_backup",),
        )

    assert result_final["type"] is FlowResultType.CREATE_ENTRY
    assert result_final["data"][CONF_RADIO_TYPE] == "ezsp"

    assert mock_restore_backup.call_count == 1
    assert mock_restore_backup.mock_calls[0].kwargs["overwrite_ieee"] is True


@patch("homeassistant.components.zha.radio_manager._allow_overwrite_ezsp_ieee")
async def test_formation_strategy_restore_manual_backup_ezsp(
    allow_overwrite_ieee_mock,
    advanced_pick_radio: RadioPicker,
    hass: HomeAssistant,
) -> None:
    """Test restoring a manual backup on EZSP coordinators (don't overwrite IEEE)."""
    result = await advanced_pick_radio(RadioType.ezsp)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_UPLOAD_MANUAL_BACKUP},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "upload_manual_backup"

    with (
        patch(
            "homeassistant.components.zha.config_flow.ZhaConfigFlowHandler._parse_uploaded_backup",
            return_value=backup,
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
            new_callable=DelayedAsyncMock,
            side_effect=[
                DestructiveWriteNetworkSettings("Radio IEEE change is permanent"),
                None,
            ],
        ) as mock_restore_backup,
    ):
        result_upload = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            user_input={config_flow.UPLOADED_BACKUP_FILE: str(uuid.uuid4())},
        )

        result3 = await consume_progress_flow(
            hass,
            flow_id=result_upload["flow_id"],
            valid_step_ids=("restore_backup",),
        )

        assert mock_restore_backup.call_count == 1
        assert not mock_restore_backup.mock_calls[0].kwargs.get("overwrite_ieee")
        mock_restore_backup.reset_mock()

        # The radio requires user confirmation for restore
        assert result3["type"] is FlowResultType.FORM
        assert result3["step_id"] == "confirm_ezsp_ieee_overwrite"

        result4 = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            # We do not accept
            user_input={config_flow.OVERWRITE_COORDINATOR_IEEE: False},
        )

    assert result4["type"] is FlowResultType.ABORT
    assert result4["reason"] == "cannot_restore_backup_no_ieee_confirm"
    assert mock_restore_backup.call_count == 0


def _backup_dict_with_short_nwk() -> dict[str, Any]:
    """Return a backup dict whose coordinator NWK address is too short."""
    backup = zigpy.backups.NetworkBackup().as_dict()
    backup["node_info"]["nwk"] = "zz"
    return backup


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param("not json", id="not_json"),
        pytest.param('{"network_info": {}}', id="missing_keys"),
        pytest.param('{"network_info": {}, "version": null}', id="mistyped_version"),
        pytest.param('{"metadata": null}', id="open_coordinator_null_metadata"),
        pytest.param(json.dumps(_backup_dict_with_short_nwk()), id="short_nwk"),
    ],
)
async def test_formation_strategy_restore_manual_backup_invalid_upload(
    advanced_pick_radio: RadioPicker,
    mock_app: AsyncMock,
    hass: HomeAssistant,
    contents: str,
    backup: zigpy.backups.NetworkBackup,
) -> None:
    """Test restoring a manual backup but an invalid file is uploaded."""
    result = await advanced_pick_radio(RadioType.ezsp)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_UPLOAD_MANUAL_BACKUP},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "upload_manual_backup"

    with patch(
        "homeassistant.components.zha.config_flow.process_uploaded_file"
    ) as process_mock:
        process_mock.return_value.__enter__.return_value.read_text.return_value = (
            contents
        )
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            user_input={config_flow.UPLOADED_BACKUP_FILE: str(uuid.uuid4())},
        )

    mock_app.backups.restore_backup.assert_not_called()

    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "upload_manual_backup"
    assert result3["errors"]["base"] == "invalid_backup_json"

    # A valid backup uploaded next is restored
    with patch(
        "homeassistant.components.zha.config_flow.process_uploaded_file"
    ) as process_mock:
        process_mock.return_value.__enter__.return_value.read_text.return_value = (
            json.dumps(backup.as_dict())
        )
        result_upload = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            user_input={config_flow.UPLOADED_BACKUP_FILE: str(uuid.uuid4())},
        )

        result4 = await consume_progress_flow(
            hass,
            flow_id=result_upload["flow_id"],
            valid_step_ids=("restore_backup",),
        )

    assert result4["type"] is FlowResultType.CREATE_ENTRY
    mock_app.backups.restore_backup.assert_called_once()


def test_format_backup_choice() -> None:
    """Test formatting zigpy NetworkBackup objects."""
    backup = zigpy.backups.NetworkBackup()
    backup.network_info.pan_id = zigpy.types.PanId(0x1234)
    backup.network_info.extended_pan_id = zigpy.types.EUI64.convert(
        "aa:bb:cc:dd:ee:ff:00:11"
    )

    with_ids = config_flow._format_backup_choice(backup, pan_ids=True)
    without_ids = config_flow._format_backup_choice(backup, pan_ids=False)

    assert with_ids.startswith(without_ids)
    assert "1234:aabbccddeeff0011" in with_ids
    assert "1234:aabbccddeeff0011" not in without_ids


@patch(
    "homeassistant.components.zha.config_flow._format_backup_choice",
    lambda s, **kwargs: "choice:" + repr(s),
)
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_formation_strategy_restore_automatic_backup_ezsp(
    advanced_pick_radio: RadioPicker,
    mock_app: AsyncMock,
    make_backup,
    hass: HomeAssistant,
) -> None:
    """Test restoring an automatic backup (EZSP radio)."""
    mock_app.backups.backups = [
        make_backup(),
        make_backup(),
        make_backup(),
    ]
    backup = mock_app.backups.backups[1]  # pick the second one
    backup.is_compatible_with = MagicMock(return_value=False)

    result = await advanced_pick_radio(RadioType.ezsp)
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": (config_flow.FORMATION_CHOOSE_AUTOMATIC_BACKUP)},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "choose_automatic_backup"

    result_backup = await hass.config_entries.flow.async_configure(
        result2["flow_id"],
        user_input={
            config_flow.CHOOSE_AUTOMATIC_BACKUP: "choice:" + repr(backup),
        },
    )

    result3 = await consume_progress_flow(
        hass,
        flow_id=result_backup["flow_id"],
        valid_step_ids=("restore_backup",),
    )

    mock_app.backups.restore_backup.assert_called_once()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["data"][CONF_RADIO_TYPE] == "ezsp"
    assert result3["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


@patch(
    "homeassistant.components.zha.config_flow._format_backup_choice",
    lambda s, **kwargs: "choice:" + repr(s),
)
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@pytest.mark.parametrize("is_advanced", [True, False])
async def test_formation_strategy_restore_automatic_backup_non_ezsp(
    is_advanced,
    advanced_pick_radio: RadioPicker,
    mock_app: AsyncMock,
    make_backup,
    hass: HomeAssistant,
) -> None:
    """Test restoring an automatic backup (non-EZSP radio)."""
    mock_app.backups.backups = [
        make_backup(backup_time_offset=5),
        make_backup(backup_time_offset=-3),
        make_backup(backup_time_offset=2),
    ]
    backup = mock_app.backups.backups[1]  # pick the second one
    backup.is_compatible_with = MagicMock(return_value=False)

    result = await advanced_pick_radio(RadioType.znp)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": (config_flow.FORMATION_CHOOSE_AUTOMATIC_BACKUP)},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "choose_automatic_backup"

    # We don't prompt for overwriting the IEEE address, since only EZSP needs this
    assert config_flow.OVERWRITE_COORDINATOR_IEEE not in result2["data_schema"].schema

    # The backup choices are ordered by date
    assert result2["data_schema"].schema["choose_automatic_backup"].container == [
        f"choice:{mock_app.backups.backups[0]!r}",
        f"choice:{mock_app.backups.backups[2]!r}",
        f"choice:{mock_app.backups.backups[1]!r}",
    ]

    result_backup = await hass.config_entries.flow.async_configure(
        result2["flow_id"],
        user_input={
            config_flow.CHOOSE_AUTOMATIC_BACKUP: f"choice:{backup!r}",
        },
    )

    result3 = await consume_progress_flow(
        hass,
        flow_id=result_backup["flow_id"],
        valid_step_ids=("restore_backup",),
    )

    mock_app.backups.restore_backup.assert_called_once_with(backup)

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["data"][CONF_RADIO_TYPE] == "znp"
    assert result3["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"


@patch("homeassistant.components.zha.async_setup_entry", return_value=None)
async def test_options_flow_creates_backup(
    async_setup_entry, hass: HomeAssistant, mock_app
) -> None:
    """Test options flow creates a backup."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    zha_gateway = MagicMock()
    zha_gateway.application_controller = mock_app

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    with patch(
        "homeassistant.components.zha.config_flow.get_zha_gateway",
        return_value=zha_gateway,
    ):
        flow = await hass.config_entries.options.async_init(entry.entry_id)

        assert flow["step_id"] == "init"

        with patch(
            "homeassistant.config_entries.ConfigEntries.async_unload", return_value=True
        ) as mock_async_unload:
            result = await hass.config_entries.options.async_configure(
                flow["flow_id"], user_input={}
            )

    mock_app.backups.create_backup.assert_called_once_with(load_devices=True)
    mock_async_unload.assert_called_once_with(entry.entry_id)

    assert result["step_id"] == "prompt_migrate_or_reconfigure"


@pytest.mark.parametrize(
    "async_unload_effect", [True, config_entries.OperationNotAllowed()]
)
@pytest.mark.parametrize(
    ("input_flow_control", "conf_flow_control"),
    [
        ("hardware", "hardware"),
        ("software", "software"),
        ("none", None),
    ],
)
@patch("homeassistant.components.zha.async_setup_entry", return_value=None)
async def test_options_flow_defaults(
    async_setup_entry,
    async_unload_effect,
    input_flow_control,
    conf_flow_control,
    hass: HomeAssistant,
) -> None:
    """Test options flow defaults match radio defaults."""

    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 12345,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    flow = await hass.config_entries.options.async_init(entry.entry_id)

    async_setup_entry.reset_mock()

    # ZHA gets unloaded
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload",
        new_callable=DelayedAsyncMock,
        side_effect=[async_unload_effect],
    ) as mock_async_unload:
        result1 = await hass.config_entries.options.async_configure(
            flow["flow_id"], user_input={}
        )

    mock_async_unload.assert_called_once_with(entry.entry_id)

    # Unload it ourselves
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)

    # Reconfigure ZHA
    assert result1["step_id"] == "prompt_migrate_or_reconfigure"
    result2 = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        user_input={"next_step_id": config_flow.OptionsMigrationIntent.RECONFIGURE},
    )

    # Current path is the default
    assert result2["step_id"] == "choose_serial_port"
    assert "/dev/ttyUSB0" in result2["data_schema"]({})[CONF_DEVICE_PATH]

    # Autoprobing fails, we have to manually choose the radio type
    result3 = await hass.config_entries.options.async_configure(
        flow["flow_id"], user_input={}
    )

    # Current radio type is the default
    assert result3["step_id"] == "manual_pick_radio_type"
    assert result3["data_schema"]({})[CONF_RADIO_TYPE] == RadioType.znp.description

    # Continue on to port settings
    result4 = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        user_input={
            CONF_RADIO_TYPE: RadioType.znp.description,
        },
    )

    # The defaults match our current settings
    assert result4["step_id"] == "manual_port_config"
    assert entry.data[CONF_DEVICE] == {
        "path": "/dev/ttyUSB0",
        "baudrate": 12345,
        "flow_control": None,
    }
    assert result4["data_schema"]({}) == {
        "path": "/dev/ttyUSB0",
        "baudrate": 12345,
        "flow_control": "none",
    }

    with patch(
        f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True)
    ) as mock_probe:
        # Change the serial port path
        result5 = await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={
                # Change everything
                CONF_DEVICE_PATH: "/dev/new_serial_port",
                CONF_BAUDRATE: 54321,
                CONF_FLOW_CONTROL: input_flow_control,
            },
        )
        # verify we passed the correct flow control to the probe function
        assert mock_probe.mock_calls == [
            call(
                {
                    "path": "/dev/new_serial_port",
                    "baudrate": 54321,
                    "flow_control": conf_flow_control,
                }
            )
        ]

    # The radio has been detected, we can move on to creating the config entry
    assert result5["step_id"] == "choose_migration_strategy"

    async_setup_entry.assert_not_called()

    result6 = await hass.config_entries.options.async_configure(
        result5["flow_id"],
        user_input={"next_step_id": config_flow.MIGRATION_STRATEGY_ADVANCED},
    )
    await hass.async_block_till_done()

    result7 = await hass.config_entries.options.async_configure(
        result6["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_REUSE_SETTINGS},
    )
    await hass.async_block_till_done()

    assert result7["type"] is FlowResultType.ABORT
    assert result7["reason"] == "reconfigure_successful"

    # The updated entry contains correct settings
    assert entry.data == {
        CONF_DEVICE: {
            CONF_DEVICE_PATH: "/dev/new_serial_port",
            CONF_BAUDRATE: 54321,
            CONF_FLOW_CONTROL: conf_flow_control,
        },
        CONF_RADIO_TYPE: "znp",
    }

    # ZHA was started again
    assert async_setup_entry.call_count == 1


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_options_flow_defaults_socket(hass: HomeAssistant) -> None:
    """Test options flow defaults work even for serial ports that can't be listed."""

    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "socket://localhost:5678",
                CONF_BAUDRATE: 12345,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    flow = await hass.config_entries.options.async_init(entry.entry_id)

    # ZHA gets unloaded
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload", return_value=True
    ):
        result1 = await hass.config_entries.options.async_configure(
            flow["flow_id"], user_input={}
        )

    assert result1["step_id"] == "prompt_migrate_or_reconfigure"
    result2 = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        user_input={"next_step_id": config_flow.OptionsMigrationIntent.RECONFIGURE},
    )

    # The existing device path is the default
    assert result2["step_id"] == "choose_serial_port"
    assert result2["data_schema"]({})[CONF_DEVICE_PATH] == "socket://localhost:5678"

    with patch(
        "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
        AsyncMock(return_value=ProbeResult.PROBING_FAILED),
    ):
        result3 = await hass.config_entries.options.async_configure(
            flow["flow_id"], user_input={}
        )

    # Current radio type is the default
    assert result3["step_id"] == "manual_pick_radio_type"
    assert result3["data_schema"]({})[CONF_RADIO_TYPE] == RadioType.znp.description

    # Continue on to port settings
    result4 = await hass.config_entries.options.async_configure(
        flow["flow_id"], user_input={}
    )

    # The defaults match our current settings
    assert result4["step_id"] == "manual_port_config"
    assert entry.data[CONF_DEVICE] == {
        "path": "socket://localhost:5678",
        "baudrate": 12345,
        "flow_control": None,
    }
    assert result4["data_schema"]({}) == {
        "path": "socket://localhost:5678",
        "baudrate": 12345,
        "flow_control": "none",
    }

    with patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True)):
        result5 = await hass.config_entries.options.async_configure(
            flow["flow_id"], user_input={}
        )

    assert result5["step_id"] == "choose_migration_strategy"


@patch("homeassistant.components.zha.async_setup_entry", return_value=None)
async def test_options_flow_restarts_running_zha_if_cancelled(
    async_setup_entry, hass: HomeAssistant
) -> None:
    """Test options flow restarts a previously-running ZHA if it's cancelled."""

    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "socket://localhost:5678",
                CONF_BAUDRATE: 12345,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    flow = await hass.config_entries.options.async_init(entry.entry_id)

    # ZHA gets unloaded
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload", return_value=True
    ):
        result1 = await hass.config_entries.options.async_configure(
            flow["flow_id"], user_input={}
        )

    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)

    assert result1["step_id"] == "prompt_migrate_or_reconfigure"
    result2 = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        user_input={"next_step_id": config_flow.OptionsMigrationIntent.RECONFIGURE},
    )

    # Radio path must be manually entered
    assert result2["step_id"] == "choose_serial_port"

    async_setup_entry.reset_mock()

    # Abort the flow
    hass.config_entries.options.async_abort(result2["flow_id"])
    await hass.async_block_till_done()

    # ZHA was set up once more
    async_setup_entry.assert_called_once_with(hass, entry)


async def test_options_flow_retries_failed_zha_if_cancelled(
    hass: HomeAssistant,
) -> None:
    """Test cancelling the options flow sets up ZHA again after a setup error."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.zha.async_setup_entry",
        AsyncMock(side_effect=RuntimeError("setup failed")),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["step_id"] == "init"

    with patch(
        "homeassistant.components.zha.async_setup_entry",
        AsyncMock(return_value=None),
    ) as mock_setup_entry:
        # Close the flow without changing anything
        hass.config_entries.options.async_abort(flow["flow_id"])
        await hass.async_block_till_done()

    mock_setup_entry.assert_called_once_with(hass, entry)
    assert entry.state is ConfigEntryState.LOADED


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_options_flow_migration_reset_old_adapter(
    hass: HomeAssistant, backup
) -> None:
    """Test options flow for migrating resets the old radio, not the new one."""

    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB_old",
                CONF_BAUDRATE: 12345,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    flow = await hass.config_entries.options.async_init(entry.entry_id)

    # ZHA gets unloaded
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload", return_value=True
    ):
        result_init = await hass.config_entries.options.async_configure(
            flow["flow_id"], user_input={}
        )

    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)

    assert result_init["step_id"] == "prompt_migrate_or_reconfigure"

    with (
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
            return_value=ProbeResult.RADIO_TYPE_DETECTED,
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[backup],
        ),
    ):
        result_migrate = await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={"next_step_id": config_flow.OptionsMigrationIntent.MIGRATE},
        )

        # Now we choose the new radio
        assert result_migrate["step_id"] == "choose_serial_port"

        result_port = await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={CONF_DEVICE_PATH: "/dev/ttyUSB_new"},
        )

    assert result_port["step_id"] == "choose_migration_strategy"

    # A temporary radio manager is created to reset the old adapter
    mock_radio_manager = AsyncMock()

    with patch(
        "homeassistant.components.zha.config_flow.ZhaRadioManager",
        spec=ZhaRadioManager,
        side_effect=[mock_radio_manager],
    ):
        result_migrate_start = await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={
                "next_step_id": config_flow.MIGRATION_STRATEGY_RECOMMENDED,
            },
        )

        result_strategy = await consume_progress_flow(
            hass,
            flow_id=result_migrate_start["flow_id"],
            valid_step_ids=("maybe_reset_old_radio", "restore_backup"),
            flow_manager=hass.config_entries.options,
        )

    # The old adapter is reset, not the new one
    assert mock_radio_manager.device_path == "/dev/ttyUSB_old"
    assert mock_radio_manager.async_reset_adapter.call_count == 1

    assert result_strategy["type"] is FlowResultType.ABORT
    assert result_strategy["reason"] == "reconfigure_successful"

    # The entry is updated
    assert entry.data["device"]["path"] == "/dev/ttyUSB_new"


@patch(
    "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
    mock_detect_radio_type(radio_type=RadioType.ezsp),
)
@patch("homeassistant.components.zha.async_setup_entry", return_value=True)
async def test_options_flow_adapter_cannot_be_read(
    async_setup_entry: AsyncMock, mock_app: AsyncMock, hass: HomeAssistant
) -> None:
    """Test the options flow aborts and sets ZHA up again if the read fails."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "ezsp",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    flow = await hass.config_entries.options.async_init(entry.entry_id)

    # ZHA gets unloaded
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload", return_value=True
    ):
        await hass.config_entries.options.async_configure(
            flow["flow_id"], user_input={}
        )
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    async_setup_entry.reset_mock()

    await hass.config_entries.options.async_configure(
        flow["flow_id"],
        user_input={"next_step_id": config_flow.OptionsMigrationIntent.RECONFIGURE},
    )
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], user_input={CONF_DEVICE_PATH: "/dev/ttyUSB0"}
    )
    assert result["step_id"] == "choose_migration_strategy"
    async_setup_entry.assert_not_called()

    mock_app.load_network_info.side_effect = TimeoutError()
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        user_input={"next_step_id": config_flow.MIGRATION_STRATEGY_ADVANCED},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_read_network_settings"
    async_setup_entry.assert_called_once()


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_options_flow_reconfigure_no_reset(hass: HomeAssistant, backup) -> None:
    """Test options flow for reconfiguring does not require the old adapter."""

    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        domain=DOMAIN,
        title="My custom Zigbee name",
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB_old",
                CONF_BAUDRATE: 12345,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    flow = await hass.config_entries.options.async_init(entry.entry_id)

    # ZHA gets unloaded
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload", return_value=True
    ):
        result_init = await hass.config_entries.options.async_configure(
            flow["flow_id"], user_input={}
        )

    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)

    assert result_init["step_id"] == "prompt_migrate_or_reconfigure"

    with (
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
            return_value=ProbeResult.RADIO_TYPE_DETECTED,
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[backup],
        ),
    ):
        result_reconfigure = await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={"next_step_id": config_flow.OptionsMigrationIntent.RECONFIGURE},
        )

        # Now we choose the new radio
        assert result_reconfigure["step_id"] == "choose_serial_port"

        result_port = await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={CONF_DEVICE_PATH: "/dev/ttyUSB_new"},
        )

    assert result_port["step_id"] == "choose_migration_strategy"

    with patch(
        "homeassistant.components.zha.config_flow.ZhaRadioManager"
    ) as mock_radio_manager:
        result_migrate_start = await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={
                "next_step_id": config_flow.MIGRATION_STRATEGY_RECOMMENDED,
            },
        )

        result_strategy = await consume_progress_flow(
            hass,
            flow_id=result_migrate_start["flow_id"],
            valid_step_ids=("maybe_reset_old_radio", "restore_backup"),
            flow_manager=hass.config_entries.options,
        )

    # A temp radio manager is never created
    assert mock_radio_manager.call_count == 0

    assert result_strategy["type"] is FlowResultType.ABORT
    assert result_strategy["reason"] == "reconfigure_successful"

    # The entry is updated
    assert entry.data["device"]["path"] == "/dev/ttyUSB_new"
    # The user-customized title is preserved across reconfigure
    assert entry.title == "My custom Zigbee name"


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_options_flow_reconfigure_setup_error_not_retried(
    hass: HomeAssistant, backup
) -> None:
    """Test a failed setup at the end of the options flow is not retried."""

    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB_old",
                CONF_BAUDRATE: 12345,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result_init = await hass.config_entries.options.async_configure(
        flow["flow_id"], user_input={}
    )
    assert result_init["step_id"] == "prompt_migrate_or_reconfigure"

    with (
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
            return_value=ProbeResult.RADIO_TYPE_DETECTED,
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[backup],
        ),
    ):
        await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={"next_step_id": config_flow.OptionsMigrationIntent.RECONFIGURE},
        )
        result_port = await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={CONF_DEVICE_PATH: "/dev/ttyUSB_new"},
        )

    assert result_port["step_id"] == "choose_migration_strategy"

    with (
        patch("homeassistant.components.zha.config_flow.ZhaRadioManager"),
        patch(
            "homeassistant.components.zha.async_setup_entry",
            AsyncMock(side_effect=ConfigEntryError("setup failed")),
        ) as mock_setup_entry,
    ):
        result_migrate_start = await hass.config_entries.options.async_configure(
            flow["flow_id"],
            user_input={
                "next_step_id": config_flow.MIGRATION_STRATEGY_RECOMMENDED,
            },
        )
        result_strategy = await consume_progress_flow(
            hass,
            flow_id=result_migrate_start["flow_id"],
            valid_step_ids=("maybe_reset_old_radio", "restore_backup"),
            flow_manager=hass.config_entries.options,
        )
        await hass.async_block_till_done()

    assert result_strategy["type"] is FlowResultType.ABORT
    assert result_strategy["reason"] == "reconfigure_successful"

    # The flow set ZHA up once and closing it does not try again
    mock_setup_entry.assert_called_once_with(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_probe_wrong_firmware_installed(hass: HomeAssistant) -> None:
    """Test auto-probing failing because the wrong firmware is installed."""

    with patch(
        "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
        return_value=ProbeResult.WRONG_FIRMWARE_INSTALLED,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={CONF_SOURCE: "choose_serial_port"},
            data={
                CONF_DEVICE_PATH: (
                    "/dev/ttyUSB1234 - Some serial port,"
                    " s/n: 1234 - Virtual serial port"
                )
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_firmware_installed"


async def test_discovery_wrong_firmware_installed(hass: HomeAssistant) -> None:
    """Test auto-probing failing because the wrong firmware is installed."""

    with (
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.detect_radio_type",
            return_value=ProbeResult.WRONG_FIRMWARE_INSTALLED,
        ),
        patch(
            "homeassistant.components.onboarding.async_is_onboarded", return_value=False
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={CONF_SOURCE: "confirm"},
            data={},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_firmware_installed"


@pytest.mark.parametrize(
    ("old_type", "new_type"),
    [
        ("ezsp", "ezsp"),
        ("ti_cc", "znp"),  # only one that should change
        ("znp", "znp"),
        ("deconz", "deconz"),
    ],
)
async def test_migration_ti_cc_to_znp(
    old_type: str, new_type: str, hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test zigpy-cc to zigpy-znp config migration."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_RADIO_TYPE: old_type}, version=2
    )

    with patch("homeassistant.components.zha.async_setup_entry", return_value=None):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.version > 2
    assert config_entry.data[CONF_RADIO_TYPE] == new_type


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_migration_resets_old_radio(hass: HomeAssistant, backup) -> None:
    """Test that the old radio is reset during migration."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "ezsp",
        },
    )
    entry.add_to_hass(hass)

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )

    mock_temp_radio_mgr = AsyncMock()
    mock_temp_radio_mgr.async_reset_adapter = AsyncMock()

    with (
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[backup],
        ),
        patch(
            "homeassistant.components.zha.config_flow.ZhaRadioManager",
            side_effect=[ZhaRadioManager(), mock_temp_radio_mgr],
        ),
    ):
        result_init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
        )

        result_confirm = await hass.config_entries.flow.async_configure(
            result_init["flow_id"], user_input={}
        )

        assert result_confirm["step_id"] == "choose_migration_strategy"

        result_migrate = await hass.config_entries.flow.async_configure(
            result_confirm["flow_id"],
            user_input={"next_step_id": config_flow.MIGRATION_STRATEGY_RECOMMENDED},
        )

        result_recommended = await consume_progress_flow(
            hass,
            flow_id=result_migrate["flow_id"],
            valid_step_ids=("maybe_reset_old_radio", "restore_backup"),
        )

    assert result_recommended["type"] is FlowResultType.ABORT
    assert result_recommended["reason"] == "reconfigure_successful"

    # We reset the old radio
    assert mock_temp_radio_mgr.async_reset_adapter.call_count == 1

    # It should be configured with the old radio's settings
    assert mock_temp_radio_mgr.radio_type == RadioType.ezsp
    assert mock_temp_radio_mgr.device_path == "/dev/ttyUSB0"
    assert mock_temp_radio_mgr.device_settings == {
        CONF_DEVICE_PATH: "/dev/ttyUSB0",
        CONF_BAUDRATE: 115200,
        CONF_FLOW_CONTROL: None,
    }


@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
@patch(f"bellows.{PROBE_FUNCTION_PATH}", return_value=True)
async def test_config_flow_serial_resolution_oserror(
    probe_mock, hass: HomeAssistant
) -> None:
    """Test that OSError during serial port resolution is handled."""

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )

    with (
        patch(
            "homeassistant.components.zha.config_flow.usb.get_serial_by_id",
            side_effect=OSError("Test error"),
        ),
    ):
        result_init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
        )

    assert result_init["type"] is FlowResultType.ABORT
    assert result_init["reason"] == "cannot_resolve_path"
    assert result_init["description_placeholders"] == {"path": "/dev/ttyZIGBEE"}


@patch("homeassistant.components.zha.radio_manager._allow_overwrite_ezsp_ieee")
async def test_formation_strategy_restore_manual_backup_overwrite_ieee_ezsp_write_fail(
    allow_overwrite_ieee_mock,
    advanced_pick_radio: RadioPicker,
    backup,
    hass: HomeAssistant,
) -> None:
    """Test restoring manual backup on EZSP with a write failure."""
    advanced_strategy_result = await advanced_pick_radio(RadioType.ezsp)

    upload_backup_result = await hass.config_entries.flow.async_configure(
        advanced_strategy_result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_UPLOAD_MANUAL_BACKUP},
    )
    await hass.async_block_till_done()

    assert upload_backup_result["type"] is FlowResultType.FORM
    assert upload_backup_result["step_id"] == "upload_manual_backup"

    with (
        patch(
            "homeassistant.components.zha.config_flow.ZhaConfigFlowHandler._parse_uploaded_backup",
            return_value=backup,
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
            new_callable=DelayedAsyncMock,
            side_effect=[
                DestructiveWriteNetworkSettings("Radio IEEE change is permanent"),
                CannotWriteNetworkSettings("Failed to write settings"),
            ],
        ) as mock_restore_backup,
    ):
        result_upload = await hass.config_entries.flow.async_configure(
            upload_backup_result["flow_id"],
            user_input={config_flow.UPLOADED_BACKUP_FILE: str(uuid.uuid4())},
        )

        confirm_restore_result = await consume_progress_flow(
            hass,
            flow_id=result_upload["flow_id"],
            valid_step_ids=("restore_backup",),
        )

        assert mock_restore_backup.call_count == 1
        assert not mock_restore_backup.mock_calls[0].kwargs.get("overwrite_ieee")
        mock_restore_backup.reset_mock()

        # The radio requires user confirmation for restore
        assert confirm_restore_result["type"] is FlowResultType.FORM
        assert confirm_restore_result["step_id"] == "confirm_ezsp_ieee_overwrite"

        confirm_result = await hass.config_entries.flow.async_configure(
            confirm_restore_result["flow_id"],
            user_input={config_flow.OVERWRITE_COORDINATOR_IEEE: True},
        )

        final_result = await consume_progress_flow(
            hass,
            flow_id=confirm_result["flow_id"],
            valid_step_ids=("restore_backup",),
        )

    assert final_result["type"] is FlowResultType.ABORT
    assert final_result["reason"] == "cannot_restore_backup"
    assert (
        "Failed to write settings" in final_result["description_placeholders"]["error"]
    )

    assert mock_restore_backup.call_count == 1
    assert mock_restore_backup.mock_calls[0].kwargs["overwrite_ieee"] is True


@patch(f"bellows.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
async def test_migrate_setup_options_with_ignored_discovery(
    hass: HomeAssistant,
) -> None:
    """Test that ignored discovery info is migrated to options."""

    # Ignored ZHA
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="AAAA:AAAA_1234_test_zigbee radio",
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB1",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            }
        },
        source=config_entries.SOURCE_IGNORE,
    )
    entry.add_to_hass(hass)

    # Set up one discovery entry
    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="BBBB",
        vid="BBBB",
        serial_number="5678",
        description="zigbee radio",
        manufacturer="test manufacturer",
    )
    discovery_result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
    )
    await hass.async_block_till_done()

    # Progress the discovery
    confirm_result = await hass.config_entries.flow.async_configure(
        discovery_result["flow_id"], user_input={}
    )
    await hass.async_block_till_done()

    # We only show "setup" options, not "migrate"
    assert confirm_result["step_id"] == "choose_setup_strategy"
    assert confirm_result["menu_options"] == [
        "setup_strategy_recommended",
        "setup_strategy_advanced",
    ]


@patch("homeassistant.components.zha.radio_manager._allow_overwrite_ezsp_ieee")
async def test_plug_in_new_radio_retry(
    allow_overwrite_ieee_mock,
    advanced_pick_radio: RadioPicker,
    backup,
    hass: HomeAssistant,
) -> None:
    """Test plug_in_new_radio step when restore fails due to unplugged adapter."""
    result = await advanced_pick_radio(RadioType.ezsp)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"next_step_id": config_flow.FORMATION_UPLOAD_MANUAL_BACKUP},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "upload_manual_backup"

    with (
        patch(
            "homeassistant.components.zha.config_flow.ZhaConfigFlowHandler._parse_uploaded_backup",
            return_value=backup,
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
            new_callable=DelayedAsyncMock,
            side_effect=[
                HomeAssistantError(
                    "Failed to connect to Zigbee adapter:"
                    " [Errno 2] No such file or directory"
                ),
                DestructiveWriteNetworkSettings("Radio IEEE change is permanent"),
                HomeAssistantError(
                    "Failed to connect to Zigbee adapter:"
                    " [Errno 2] No such file or directory"
                ),
                None,
            ],
        ) as mock_restore_backup,
    ):
        upload_result = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            user_input={config_flow.UPLOADED_BACKUP_FILE: str(uuid.uuid4())},
        )

        result3 = await consume_progress_flow(
            hass,
            flow_id=upload_result["flow_id"],
            valid_step_ids=("restore_backup",),
        )

        # Prompt user to plug new adapter back in when restore fails
        assert result3["type"] is FlowResultType.FORM
        assert result3["step_id"] == "plug_in_new_radio"
        assert result3["description_placeholders"] == {"device_path": "/dev/ttyUSB1234"}

        # Submit retry attempt with plugged in adapter
        retry_result = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            user_input={},
        )

        result4 = await consume_progress_flow(
            hass,
            flow_id=retry_result["flow_id"],
            valid_step_ids=("restore_backup",),
        )

        # This adapter requires user confirmation for restore
        assert result4["type"] is FlowResultType.FORM
        assert result4["step_id"] == "confirm_ezsp_ieee_overwrite"

        # Confirm destructive rewrite, but adapter is unplugged again
        confirm_result = await hass.config_entries.flow.async_configure(
            result4["flow_id"],
            user_input={config_flow.OVERWRITE_COORDINATOR_IEEE: True},
        )

        result5 = await consume_progress_flow(
            hass,
            flow_id=confirm_result["flow_id"],
            valid_step_ids=("restore_backup",),
        )

        # Prompt user to plug new adapter back in again
        assert result5["type"] is FlowResultType.FORM
        assert result5["step_id"] == "plug_in_new_radio"
        assert result5["description_placeholders"] == {"device_path": "/dev/ttyUSB1234"}

        # User confirms they plugged in the adapter
        final_retry_result = await hass.config_entries.flow.async_configure(
            result5["flow_id"],
            user_input={},
        )

        result6 = await consume_progress_flow(
            hass,
            flow_id=final_retry_result["flow_id"],
            valid_step_ids=("restore_backup",),
        )

    # Entry created successfully
    assert result6["type"] is FlowResultType.CREATE_ENTRY
    assert result6["data"][CONF_RADIO_TYPE] == "ezsp"

    # Verify restore was attempted four times:
    # first fail + retry for destructive dialog + failed destructive + successful retry
    assert mock_restore_backup.call_count == 4


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_plug_in_old_radio_retry(hass: HomeAssistant, backup) -> None:
    """Test plug_in_old_radio step when reset fails due to unplugged adapter."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "ezsp",
        },
    )
    entry.add_to_hass(hass)

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )

    mock_temp_radio_mgr = AsyncMock()
    mock_temp_radio_mgr.async_reset_adapter = DelayedAsyncMock(
        side_effect=HomeAssistantError(
            "Failed to connect to Zigbee adapter: [Errno 2] No such file or directory"
        )
    )

    with (
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[backup],
        ),
        patch(
            "homeassistant.components.zha.config_flow.ZhaRadioManager",
            side_effect=[ZhaRadioManager(), mock_temp_radio_mgr, mock_temp_radio_mgr],
        ),
    ):
        result_init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
        )

        result_confirm = await hass.config_entries.flow.async_configure(
            result_init["flow_id"], user_input={}
        )

        assert result_confirm["step_id"] == "choose_migration_strategy"

        recommended_result = await hass.config_entries.flow.async_configure(
            result_confirm["flow_id"],
            user_input={"next_step_id": config_flow.MIGRATION_STRATEGY_RECOMMENDED},
        )

        result_recommended = await consume_progress_flow(
            hass,
            flow_id=recommended_result["flow_id"],
            valid_step_ids=("maybe_reset_old_radio",),
        )

        # Prompt user to plug old adapter back in when reset fails
        assert result_recommended["type"] is FlowResultType.MENU
        assert result_recommended["step_id"] == "plug_in_old_radio"
        assert (
            result_recommended["description_placeholders"]["device_path"]
            == "/dev/ttyUSB0"
        )
        assert result_recommended["menu_options"] == [
            "retry_old_radio",
            "skip_reset_old_radio",
        ]

        # Retry with unplugged adapter
        retry_result = await hass.config_entries.flow.async_configure(
            result_recommended["flow_id"],
            user_input={"next_step_id": "retry_old_radio"},
        )

        result_retry = await consume_progress_flow(
            hass,
            flow_id=retry_result["flow_id"],
            valid_step_ids=("maybe_reset_old_radio",),
        )

    # Prompt user again to plug old adapter back in
    assert result_retry["type"] is FlowResultType.MENU
    assert result_retry["step_id"] == "plug_in_old_radio"

    # Skip resetting the old adapter
    result_skip_progress = await hass.config_entries.flow.async_configure(
        result_retry["flow_id"],
        user_input={"next_step_id": "skip_reset_old_radio"},
    )

    result_skip = await consume_progress_flow(
        hass,
        flow_id=result_skip_progress["flow_id"],
        valid_step_ids=("maybe_reset_old_radio", "restore_backup"),
    )

    # Entry created successfully after skipping reset
    assert result_skip["type"] is FlowResultType.ABORT
    assert result_skip["reason"] == "reconfigure_successful"

    # Verify reset was attempted twice: initial + retry
    assert mock_temp_radio_mgr.async_reset_adapter.call_count == 2


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.async_setup_entry", AsyncMock(return_value=None))
async def test_plug_in_old_radio_config_entry_removed(
    hass: HomeAssistant, backup
) -> None:
    """Test plug_in_old_radio step when old config entry is removed during reset."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB0",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "ezsp",
        },
    )
    entry.add_to_hass(hass)

    discovery_info = UsbServiceInfo(
        device="/dev/ttyZIGBEE",
        pid="AAAA",
        vid="AAAA",
        serial_number="1234",
        description="zigbee radio",
        manufacturer="test",
    )

    # Create a side effect that removes the config entry during a reset attempt
    async def remove_entry_during_reset():
        # Simulate the config entry being removed while reset is in progress
        await hass.config_entries.async_remove(entry.entry_id)
        # And user unplugs the old adapter during our reset attempt
        raise HomeAssistantError(
            "Failed to connect to Zigbee adapter: [Errno 2] No such file or directory"
        )

    mock_temp_radio_mgr = AsyncMock()
    mock_temp_radio_mgr.async_reset_adapter = AsyncMock(
        side_effect=remove_entry_during_reset
    )

    with (
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[backup],
        ),
        patch(
            "homeassistant.components.zha.config_flow.ZhaRadioManager",
            side_effect=[
                ZhaRadioManager(),  # for initial new radio setup
                mock_temp_radio_mgr,  # for failing reset of old radio
            ],
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
        ) as mock_restore_backup,
    ):
        result_init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USB}, data=discovery_info
        )

        result_confirm = await hass.config_entries.flow.async_configure(
            result_init["flow_id"], user_input={}
        )

        assert result_confirm["step_id"] == "choose_migration_strategy"

        # Starting the recommended strategy kicks off a reset of the old adapter,
        # which simulates a user removing the config entry during the reset attempt.
        # This leads to the flow creating a new config entry without further user input.
        result_recommended = await hass.config_entries.flow.async_configure(
            result_confirm["flow_id"],
            user_input={"next_step_id": config_flow.MIGRATION_STRATEGY_RECOMMENDED},
        )

    # Since config entry was removed, flow skipped to maybe_confirm_ezsp_restore
    # and restored backup, creating a new entry in the end
    assert result_recommended["type"] is FlowResultType.CREATE_ENTRY
    assert result_recommended["title"] == ""
    assert result_recommended["data"] == {
        "device": {
            "baudrate": 115200,
            "flow_control": None,
            "path": "/dev/ttyZIGBEE",
        },
        CONF_RADIO_TYPE: "znp",
    }
    assert result_recommended["result"].unique_id == "epid=aa:bb:cc:dd:ee:00:00:00"

    # Verify reset was attempted once on old radio
    assert mock_temp_radio_mgr.async_reset_adapter.call_count == 1
    # Verify restore was called on new radio after old entry was removed
    assert mock_restore_backup.call_count == 1


@patch(f"zigpy_znp.{PROBE_FUNCTION_PATH}", AsyncMock(return_value=True))
@patch("homeassistant.components.zha.radio_manager.CONNECT_DELAY_S", 0)
@patch("homeassistant.components.zha.async_unload_entry", AsyncMock(return_value=None))
async def test_options_flow_started_during_setup(hass: HomeAssistant, backup) -> None:
    """Test new settings are used if ZHA was still being set up when the flow began."""
    entry = MockConfigEntry(
        version=config_flow.ZhaConfigFlowHandler.VERSION,
        minor_version=config_flow.ZhaConfigFlowHandler.MINOR_VERSION,
        domain=DOMAIN,
        data={
            CONF_DEVICE: {
                CONF_DEVICE_PATH: "/dev/ttyUSB_old",
                CONF_BAUDRATE: 115200,
                CONF_FLOW_CONTROL: None,
            },
            CONF_RADIO_TYPE: "znp",
        },
    )
    entry.add_to_hass(hass)

    setup_paths: list[str] = []
    setup_started = asyncio.Event()
    finish_setup = asyncio.Event()

    async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
        setup_paths.append(entry.data[CONF_DEVICE][CONF_DEVICE_PATH])
        setup_started.set()
        await finish_setup.wait()

    options = hass.config_entries.options

    with (
        patch("homeassistant.components.zha.async_setup_entry", setup_entry),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[backup],
        ),
    ):
        setup_task = hass.async_create_task(
            hass.config_entries.async_setup(entry.entry_id)
        )
        await setup_started.wait()
        assert entry.state is ConfigEntryState.SETUP_IN_PROGRESS

        result = await options.async_init(entry.entry_id)
        result = await options.async_configure(result["flow_id"], user_input={})
        assert result["step_id"] == "prompt_migrate_or_reconfigure"

        # ZHA finishes starting with the old settings while the flow is open
        finish_setup.set()
        await setup_task
        assert entry.state is ConfigEntryState.LOADED

        result = await options.async_configure(
            result["flow_id"],
            user_input={"next_step_id": config_flow.OptionsMigrationIntent.RECONFIGURE},
        )
        result = await options.async_configure(
            result["flow_id"], user_input={CONF_DEVICE_PATH: "/dev/ttyUSB_new"}
        )
        assert result["step_id"] == "choose_migration_strategy"

        result = await options.async_configure(
            result["flow_id"],
            user_input={"next_step_id": config_flow.MIGRATION_STRATEGY_RECOMMENDED},
        )
        result = await consume_progress_flow(
            hass,
            flow_id=result["flow_id"],
            valid_step_ids=("restore_backup",),
            flow_manager=options,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.state is ConfigEntryState.LOADED
    assert setup_paths == ["/dev/ttyUSB_old", "/dev/ttyUSB_new"]
