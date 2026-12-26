"""Test the Z-Wave JS config flow."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
import dataclasses
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
import threading
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch
from uuid import uuid4

from aiohasupervisor import SupervisorError
from aiohasupervisor.models import AddonsOptions, Discovery, InstalledAddonComplete
import aiohttp
from probatio import InInvalid
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from zwave_js_server.exceptions import ConnectionFailed, FailedCommand
from zwave_js_server.model.node import Node
from zwave_js_server.version import VersionInfo

from homeassistant import config_entries, data_entry_flow
from homeassistant.components.usb import SerialDevice, USBDevice, async_rediscover
from homeassistant.components.zwave_js.config_flow import (
    TITLE,
    ZWAVE_JS_SERVER_INSTRUCTIONS,
    SecurityKeys,
    async_get_usb_ports,
)
from homeassistant.components.zwave_js.const import (
    ADDON_SLUG,
    CONF_ADDON_DEVICE,
    CONF_ADDON_LR_S2_ACCESS_CONTROL_KEY,
    CONF_ADDON_LR_S2_AUTHENTICATED_KEY,
    CONF_ADDON_S0_LEGACY_KEY,
    CONF_ADDON_S2_ACCESS_CONTROL_KEY,
    CONF_ADDON_S2_AUTHENTICATED_KEY,
    CONF_ADDON_S2_UNAUTHENTICATED_KEY,
    CONF_ADDON_SOCKET,
    CONF_SOCKET_PATH,
    CONF_USB_PATH,
    DOMAIN,
)
from homeassistant.components.zwave_js.helpers import SERVER_VERSION_TIMEOUT
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, discovery_flow
from homeassistant.helpers.redact import REDACTED
from homeassistant.helpers.service_info.esphome import ESPHomeServiceInfo
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.service_info.usb import UsbServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.setup import async_setup_component

from .common import TEST_SENSITIVE_NETWORK_KEY

from tests.components.usb import patch_scanned_serial_ports

ADDON_DISCOVERY_INFO = {
    "addon": "Z-Wave JS",
    "host": "host1",
    "port": 3001,
}

ESPHOME_DISCOVERY_INFO = ESPHomeServiceInfo(
    name="mock-name",
    zwave_home_id=1234,
    ip_address="192.168.1.100",
    port=6053,
)

ESPHOME_DISCOVERY_INFO_CLEAN = ESPHomeServiceInfo(
    name="mock-name",
    zwave_home_id=None,
    ip_address="192.168.1.100",
    port=6053,
)

USB_DISCOVERY_INFO = UsbServiceInfo(
    device="/dev/zwave",
    pid="AAAA",
    vid="AAAA",
    serial_number="1234",
    description="zwave radio",
    manufacturer="test",
)

NORTEK_ZIGBEE_DISCOVERY_INFO = UsbServiceInfo(
    device="/dev/zigbee",
    pid="8A2A",
    vid="10C4",
    serial_number="1234",
    description="nortek zigbee radio",
    manufacturer="nortek",
)

ZWA2_USB_DEVICE = USBDevice(
    device="/dev/ttyACM0",
    vid="303A",
    pid="4001",
    serial_number="1234",
    manufacturer="Nabu Casa",
    description="ZWA-2 - Nabu Casa ZWA-2",
)

CP2652_ZIGBEE_DISCOVERY_INFO = UsbServiceInfo(
    device="/dev/zigbee",
    pid="EA60",
    vid="10C4",
    serial_number="",
    description="cp2652",
    manufacturer="generic",
)


def _set_home_id(get_server_version: AsyncMock, home_id: int) -> None:
    """Update the mocked server version's home_id (frozen dataclass)."""
    get_server_version.return_value = dataclasses.replace(
        get_server_version.return_value, home_id=home_id
    )


@pytest.fixture
def platforms() -> list[str]:
    """Fixture to specify platforms to test."""
    return []


@pytest.fixture(name="discovery_info", autouse=True)
def discovery_info_fixture() -> list[Discovery]:
    """Fixture to set up discovery info."""
    return [
        Discovery(
            addon="core_zwave_js",
            service="zwave_js",
            uuid=uuid4(),
            config=ADDON_DISCOVERY_INFO,
        )
    ]


@pytest.fixture(name="discovery_info_side_effect", autouse=True)
def discovery_info_side_effect_fixture() -> Any | None:
    """Return the discovery info from the supervisor."""
    return None


@pytest.fixture(name="get_addon_discovery_info", autouse=True)
def get_addon_discovery_info_fixture(get_addon_discovery_info: AsyncMock) -> AsyncMock:
    """Get add-on discovery info."""
    return get_addon_discovery_info


@pytest.fixture(name="setup_entry")
def setup_entry_fixture() -> Generator[AsyncMock]:
    """Mock entry setup."""
    with patch(
        "homeassistant.components.zwave_js.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture(name="unload_entry")
def unload_entry_fixture() -> Generator[AsyncMock]:
    """Mock entry unload."""
    with patch(
        "homeassistant.components.zwave_js.async_unload_entry", return_value=None
    ) as mock_unload_entry:
        yield mock_unload_entry


@pytest.fixture(name="backup_nvm")
def backup_nvm_fixture(client: MagicMock) -> AsyncMock:
    """Mock a successful NVM backup that emits progress."""

    async def mock_backup_nvm_raw() -> bytes:
        await asyncio.sleep(0)
        client.driver.controller.emit(
            "nvm backup progress",
            {"event": "nvm backup progress", "bytesRead": 100, "total": 200},
        )
        return b"test_nvm_data"

    client.driver.controller.async_backup_nvm_raw = AsyncMock(
        side_effect=mock_backup_nvm_raw
    )
    return client.driver.controller.async_backup_nvm_raw


@pytest.fixture(name="restore_nvm")
def restore_nvm_fixture(client: MagicMock) -> AsyncMock:
    """Mock a successful NVM restore that emits progress and driver ready."""

    async def mock_restore_nvm(
        data: bytes, options: dict[str, bool] | None = None
    ) -> None:
        client.driver.controller.emit(
            "nvm convert progress",
            {"event": "nvm convert progress", "bytesRead": 100, "total": 200},
        )
        await asyncio.sleep(0)
        client.driver.controller.emit(
            "nvm restore progress",
            {"event": "nvm restore progress", "bytesWritten": 100, "total": 200},
        )
        client.driver.controller.data["homeId"] = 3245146787
        client.driver.emit(
            "driver ready", {"event": "driver ready", "source": "driver"}
        )

    client.driver.controller.async_restore_nvm = AsyncMock(side_effect=mock_restore_nvm)
    return client.driver.controller.async_restore_nvm


@pytest.fixture(name="supervisor")
def mock_supervisor_fixture() -> Generator[None]:
    """Mock Supervisor."""
    with patch(
        "homeassistant.components.zwave_js.config_flow.is_hassio", return_value=True
    ):
        yield


@pytest.fixture(name="addon_setup_time", autouse=True)
def mock_addon_setup_time() -> Generator[None]:
    """Mock add-on setup sleep time."""
    with patch(
        "homeassistant.components.zwave_js.config_flow.ADDON_SETUP_TIMEOUT", new=0
    ):
        yield


@pytest.fixture(name="serial_port")
def serial_port_fixture() -> USBDevice:
    """Return a mock serial port."""
    return USBDevice(
        device="/test",
        vid="162E",
        pid="269C",
        serial_number="1234",
        manufacturer="Virtual serial port",
        description="Some serial port",
    )


@pytest.fixture(name="mock_scan_serial_ports", autouse=True)
def mock_scan_serial_ports_fixture(serial_port: USBDevice) -> Generator[MagicMock]:
    """Mock scan serial ports."""
    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.async_scan_serial_ports"
    ) as mock_scan:
        another_port = USBDevice(
            device="/new",
            vid="162E",
            pid="223D",
            serial_number="5678",
            manufacturer="Virtual serial port",
            description="New serial port",
        )

        no_vid_port = SerialDevice(
            device="/no_vid",
            description="Port without vid",
            serial_number="9123",
            manufacturer=None,
        )

        mock_scan.return_value = [serial_port, another_port, no_vid_port]
        yield mock_scan


@pytest.fixture(name="zwa2_connected")
def zwa2_connected_fixture() -> Generator[None]:
    """Connect a ZWA-2 to the scanned USB ports."""
    with patch_scanned_serial_ports(return_value=[ZWA2_USB_DEVICE]):
        yield


async def _async_wait_for_discovery_flows(hass: HomeAssistant) -> None:
    """Wait for the discovery flows to be initialized."""
    await hass.async_block_till_done()
    # The loaded entry's listen task never finishes, so wait_background_tasks can't be used
    await asyncio.gather(
        *(
            task
            for task in asyncio.all_tasks()
            if task.get_name().startswith("discovery flow")
        )
    )


async def _async_usb_discovery(hass: HomeAssistant) -> None:
    """Set up USB discovery and run the initial scan."""
    assert await async_setup_component(hass, "usb", {})
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await _async_wait_for_discovery_flows(hass)


def _usb_flows(hass: HomeAssistant) -> list[config_entries.ConfigFlowResult]:
    """Return the Z-Wave JS USB discovery flows in progress."""
    return hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": config_entries.SOURCE_USB}
    )


@pytest.fixture(name="mock_usb_serial_by_id", autouse=True)
def mock_usb_serial_by_id_fixture() -> Generator[MagicMock]:
    """Mock usb serial by id."""
    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.get_serial_by_id"
    ) as mock_usb_serial_by_id:
        mock_usb_serial_by_id.side_effect = lambda x: x
        yield mock_usb_serial_by_id


@pytest.fixture
def mock_sdk_version(client: MagicMock) -> Generator[None]:
    """Mock the SDK version of the controller."""
    original_sdk_version = client.driver.controller.data.get("sdkVersion")
    client.driver.controller.data["sdkVersion"] = "6.60"
    yield
    if original_sdk_version is not None:
        client.driver.controller.data["sdkVersion"] = original_sdk_version


@pytest.fixture(name="set_country", autouse=True)
def set_country_fixture(hass: HomeAssistant) -> Generator[None]:
    """Set the country for the test."""
    original_country = hass.config.country
    # Set a default country to avoid asking the user to select it.
    hass.config.country = "US"
    yield
    # Reset the country after the test.
    hass.config.country = original_country


async def test_manual(hass: HomeAssistant) -> None:
    """Test we create an entry with manual step."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": "ws://localhost:3000",
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Z-Wave JS"
    assert result2["data"] == {
        "url": "ws://localhost:3000",
        "usb_path": None,
        "socket_path": None,
        "s0_legacy_key": None,
        "s2_access_control_key": None,
        "s2_authenticated_key": None,
        "s2_unauthenticated_key": None,
        "lr_s2_access_control_key": None,
        "lr_s2_authenticated_key": None,
        "use_addon": False,
        "integration_created_addon": False,
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1
    assert result2["result"].unique_id == "1234"


async def slow_server_version(*args: Any) -> Any:
    """Simulate a slow server version."""
    await asyncio.sleep(0.1)


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize(
    ("url", "server_version_side_effect", "server_version_timeout", "error"),
    [
        (
            "not-ws-url",
            None,
            SERVER_VERSION_TIMEOUT,
            "invalid_ws_url",
        ),
        (
            "ws://localhost:3000",
            slow_server_version,
            0,
            "cannot_connect",
        ),
        (
            "ws://localhost:3000",
            Exception("Boom"),
            SERVER_VERSION_TIMEOUT,
            "unknown",
        ),
    ],
)
async def test_manual_errors(
    hass: HomeAssistant, get_server_version: AsyncMock, url: str, error: str
) -> None:
    """Test all errors with a manual set up."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": url,
        },
    )

    assert result["step_id"] == "manual"
    assert result["errors"] == {"base": error}

    get_server_version.side_effect = None
    with patch(
        "homeassistant.components.zwave_js.async_setup_entry", return_value=None
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": "ws://localhost:3000",
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("url", "server_version_side_effect", "server_version_timeout", "error"),
    [
        (
            "not-ws-url",
            None,
            SERVER_VERSION_TIMEOUT,
            "invalid_ws_url",
        ),
        (
            "ws://localhost:3000",
            slow_server_version,
            0,
            "cannot_connect",
        ),
        (
            "ws://localhost:3000",
            Exception("Boom"),
            SERVER_VERSION_TIMEOUT,
            "unknown",
        ),
    ],
)
async def test_reconfigure_manual_errors(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    get_server_version: AsyncMock,
    url: str,
    error: str,
) -> None:
    """Test all errors with a manual set up in a reconfigure flow."""
    entry = integration
    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": url,
        },
    )

    assert result["step_id"] == "manual_reconfigure"
    assert result["errors"] == {"base": error}

    get_server_version.side_effect = None
    _set_home_id(get_server_version, int(entry.unique_id))
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "ws://1.1.1.1:3001"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["url"] == "ws://1.1.1.1:3001"


async def test_manual_already_configured(hass: HomeAssistant) -> None:
    """Test that only one unique instance is allowed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "integration_created_addon": True,
        },
        title=TITLE,
        unique_id="1234",
        minor_version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": "ws://1.1.1.1:3001",
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data["url"] == "ws://1.1.1.1:3001"
    assert entry.data["use_addon"] is False
    assert entry.data["integration_created_addon"] is False


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_supervisor_discovery(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
) -> None:
    """Test flow started from Supervisor discovery."""

    addon_options["device"] = "/test"
    addon_options["s0_legacy_key"] = "new123"
    addon_options["s2_access_control_key"] = "new456"
    addon_options["s2_authenticated_key"] = "new789"
    addon_options["s2_unauthenticated_key"] = "new987"
    addon_options["lr_s2_access_control_key"] = "new654"
    addon_options["lr_s2_authenticated_key"] = "new321"

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": "/test",
        "socket_path": None,
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": False,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor")
@pytest.mark.parametrize("server_version_side_effect", [TimeoutError()])
async def test_supervisor_discovery_cannot_connect(hass: HomeAssistant) -> None:
    """Test Supervisor discovery and cannot connect."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_clean_discovery_on_user_create(
    hass: HomeAssistant,
    supervisor,
    addon_running,
    addon_options,
) -> None:
    """Test discovery flow is cleaned up when a user flow is finished."""

    addon_options["device"] = "/test"
    addon_options["s0_legacy_key"] = "new123"
    addon_options["s2_access_control_key"] = "new456"
    addon_options["s2_authenticated_key"] = "new789"
    addon_options["s2_unauthenticated_key"] = "new987"
    addon_options["lr_s2_access_control_key"] = "new654"
    addon_options["lr_s2_authenticated_key"] = "new321"

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": False}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": "ws://localhost:3000",
            },
        )
        await hass.async_block_till_done()

    assert len(hass.config_entries.flow.async_progress()) == 0
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://localhost:3000",
        "usb_path": None,
        "socket_path": None,
        "s0_legacy_key": None,
        "s2_access_control_key": None,
        "s2_authenticated_key": None,
        "s2_unauthenticated_key": None,
        "lr_s2_access_control_key": None,
        "lr_s2_authenticated_key": None,
        "use_addon": False,
        "integration_created_addon": False,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_abort_discovery_with_existing_entry(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
) -> None:
    """Test discovery flow is aborted if an entry already exists."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3000"},
        title=TITLE,
        unique_id="1234",
        minor_version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # Assert that the entry data is updated with discovery info.
    assert entry.data["url"] == "ws://host1:3001"


@pytest.mark.usefixtures("supervisor", "addon_installed", "addon_info")
async def test_abort_hassio_discovery_with_existing_flow(hass: HomeAssistant) -> None:
    """Test hassio discovery flow is aborted when another discovery has happened."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result2 = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_in_progress"


@pytest.mark.usefixtures("supervisor", "addon_installed", "addon_info")
async def test_abort_hassio_discovery_for_other_addon(hass: HomeAssistant) -> None:
    """Test hassio discovery flow is aborted for a non official add-on discovery."""
    result2 = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config={
                "addon": "Other Z-Wave JS",
                "host": "host1",
                "port": 3001,
            },
            name="Other Z-Wave JS",
            slug="other_addon",
            uuid="1234",
        ),
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "not_zwave_js_addon"


@pytest.mark.usefixtures("supervisor", "addon_info")
@pytest.mark.parametrize(
    ("usb_discovery_info", "device", "discovery_name"),
    [
        (
            USB_DISCOVERY_INFO,
            USB_DISCOVERY_INFO.device,
            "zwave radio",
        ),
        (
            UsbServiceInfo(
                device="/dev/zwa2",
                pid="303A",
                vid="4001",
                serial_number="1234",
                description="ZWA-2 - Nabu Casa ZWA-2",
                manufacturer="Nabu Casa",
            ),
            "/dev/zwa2",
            "Home Assistant Connect ZWA-2",
        ),
    ],
)
async def test_usb_discovery(
    hass: HomeAssistant,
    install_addon: AsyncMock,
    mock_usb_serial_by_id: MagicMock,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
    usb_discovery_info: UsbServiceInfo,
    device: str,
    discovery_name: str,
) -> None:
    """Test usb discovery success path."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=usb_discovery_info,
    )

    assert mock_usb_serial_by_id.call_count == 1
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"
    assert result["menu_options"] == ["intent_recommended", "intent_custom"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "install_addon"

    # Make sure the flow continues when the progress task is done.
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert install_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": device,
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": device,
        "socket_path": None,
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": True,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_installed")
async def test_usb_discovery_addon_not_running(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    mock_usb_serial_by_id: MagicMock,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test usb discovery when add-on is installed but not running."""
    addon_options["device"] = "/dev/incorrect_device"

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert mock_usb_serial_by_id.call_count == 2
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    data_schema = result["data_schema"]
    assert data_schema is not None
    assert data_schema({}) == {
        "s0_legacy_key": "",
        "s2_access_control_key": "",
        "s2_authenticated_key": "",
        "s2_unauthenticated_key": "",
        "lr_s2_access_control_key": "",
        "lr_s2_authenticated_key": "",
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": USB_DISCOVERY_INFO.device,
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": USB_DISCOVERY_INFO.device,
        "socket_path": None,
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": False,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_running", "backup_nvm", "restore_nvm")
async def test_usb_discovery_migration(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    mock_usb_serial_by_id: MagicMock,
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    client: MagicMock,
    integration: MockConfigEntry,
    get_server_version: AsyncMock,
) -> None:
    """Test usb discovery migration."""
    addon_options["device"] = "/dev/ttyUSB0"
    entry = integration
    assert client.connect.call_count == 1
    assert entry.unique_id == "3245146787"
    hass.config_entries.async_update_entry(
        entry,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )

    async def mock_restart_addon(addon_slug: str) -> None:
        client.driver.controller.data["homeId"] = 1234

    restart_addon.side_effect = mock_restart_addon

    events = async_capture_events(
        hass, data_entry_flow.EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert mock_usb_serial_by_id.call_count == 2

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_usb_migration"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with (
        patch("pathlib.Path.write_bytes") as mock_file,
        patch(
            "homeassistant.components.zwave_js.config_flow.dt_util.now",
            return_value=datetime(2026, 8, 2, 12, 34, 56, tzinfo=UTC),
        ),
    ):
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1
        assert mock_file.call_count == 1
        assert len(events) == 1
        assert events[0].data["progress"] == 0.5
        events.clear()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    assert result["description_placeholders"] == {
        "file_path": hass.config.path("zwavejs_nvm_backup_2026-08-02_12-34-56.bin")
    }

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                CONF_ADDON_DEVICE: USB_DISCOVERY_INFO.device,
            }
        ),
    )

    await hass.async_block_till_done()

    assert restart_addon.call_args == call("core_zwave_js")

    _set_home_id(get_server_version, 3245146787)

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"
    assert client.connect.call_count == 2

    await hass.async_block_till_done()
    assert client.connect.call_count == 3
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert client.driver.controller.async_restore_nvm.call_count == 1
    assert len(events) == 2
    assert events[0].data["progress"] == 0.25
    assert events[1].data["progress"] == 0.75

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_successful"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data["usb_path"] == USB_DISCOVERY_INFO.device
    assert entry.data["socket_path"] is None
    assert entry.data["use_addon"] is True
    assert entry.unique_id == "3245146787"


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "climate_radio_thermostat_ct100_plus",
    "lock_schlage_be469",
)
async def test_usb_discovery_migration_new_stick(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    integration: MockConfigEntry,
    restart_addon: AsyncMock,
    set_addon_options: AsyncMock,
    addon_options: dict[str, Any],
    mock_usb_serial_by_id: MagicMock,
    get_server_version: AsyncMock,
) -> None:
    """Test migration to a factory-new adapter keeps the old node devices."""
    addon_options["device"] = "/dev/ttyUSB0"
    entry = integration
    assert entry.unique_id == "3245146787"
    hass.config_entries.async_update_entry(
        entry,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )

    device_entries = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(device_entries) == 3
    old_device_ids = {device.id for device in device_entries}

    nodes_snapshot = dict(client.driver.controller.nodes)
    own_node_id = client.driver.controller.own_node.node_id

    async def mock_restart_addon(addon_slug: str) -> None:
        # A factory-new adapter has its own home id and no nodes.
        client.driver.controller.data["homeId"] = 1234
        client.driver.controller.nodes.clear()
        client.driver.controller.nodes[own_node_id] = nodes_snapshot[own_node_id]

    restart_addon.side_effect = mock_restart_addon

    async def mock_restore_nvm(data: bytes, options: dict[str, bool] | None = None):
        client.driver.controller.emit(
            "nvm convert progress",
            {"event": "nvm convert progress", "bytesRead": 100, "total": 200},
        )
        await asyncio.sleep(0)
        client.driver.controller.emit(
            "nvm restore progress",
            {"event": "nvm restore progress", "bytesWritten": 100, "total": 200},
        )
        client.driver.controller.data["homeId"] = 3245146787
        client.driver.controller.nodes.update(nodes_snapshot)
        client.driver.emit(
            "driver ready", {"event": "driver ready", "source": "driver"}
        )

    client.driver.controller.async_restore_nvm = AsyncMock(side_effect=mock_restore_nvm)

    registry_events = async_capture_events(hass, dr.EVENT_DEVICE_REGISTRY_UPDATED)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_usb_migration"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes"):
        await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    # The server, connected to the new adapter, reports the adapter's
    # factory home id before the restore.
    _set_home_id(get_server_version, 1234)

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"
    assert entry.unique_id == "3245146787"

    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_successful"
    await hass.async_block_till_done()

    assert not [event for event in registry_events if event.data["action"] == "remove"]
    device_entries = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(device_entries) == 3
    assert {device.id for device in device_entries} == old_device_ids
    assert entry.unique_id == "3245146787"


@pytest.mark.usefixtures("supervisor", "addon_running", "backup_nvm")
async def test_usb_discovery_migration_restore_driver_ready_timeout(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    mock_usb_serial_by_id: MagicMock,
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    client: MagicMock,
    integration: MockConfigEntry,
) -> None:
    """Test driver ready timeout after nvm restore during usb discovery migration."""
    addon_options["device"] = "/dev/ttyUSB0"
    entry = integration
    assert client.connect.call_count == 1
    assert entry.unique_id == "3245146787"
    hass.config_entries.async_update_entry(
        entry,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )

    async def mock_restart_addon(addon_slug: str) -> None:
        client.driver.controller.data["homeId"] = 1234

    restart_addon.side_effect = mock_restart_addon

    async def mock_restore_nvm(data: bytes, options: dict[str, bool] | None = None):
        client.driver.controller.emit(
            "nvm convert progress",
            {"event": "nvm convert progress", "bytesRead": 100, "total": 200},
        )
        await asyncio.sleep(0)
        client.driver.controller.emit(
            "nvm restore progress",
            {"event": "nvm restore progress", "bytesWritten": 100, "total": 200},
        )
        client.driver.controller.data["homeId"] = 3245146787

    client.driver.controller.async_restore_nvm = AsyncMock(side_effect=mock_restore_nvm)

    events = async_capture_events(
        hass, data_entry_flow.EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert mock_usb_serial_by_id.call_count == 2

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_usb_migration"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes") as mock_file:
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1
        assert mock_file.call_count == 1
        assert len(events) == 1
        assert events[0].data["progress"] == 0.5
        events.clear()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": USB_DISCOVERY_INFO.device,
            }
        ),
    )

    await hass.async_block_till_done()

    assert restart_addon.call_args == call("core_zwave_js")

    with patch(
        ("homeassistant.components.zwave_js.helpers.DRIVER_READY_EVENT_TIMEOUT"),
        new=0,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "restore_nvm"
        assert client.connect.call_count == 2

        await hass.async_block_till_done()
        assert client.connect.call_count == 3
        assert entry.state is config_entries.ConfigEntryState.LOADED
        assert client.driver.controller.async_restore_nvm.call_count == 1
        assert len(events) == 2
        assert events[0].data["progress"] == 0.25
        assert events[1].data["progress"] == 0.75

        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_successful"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data["usb_path"] == USB_DISCOVERY_INFO.device
    assert entry.data["socket_path"] is None
    assert entry.data["use_addon"] is True
    assert entry.unique_id == "3245146787"


@pytest.mark.parametrize(
    ("addon_config", "expected_s0"),
    [
        pytest.param({"network_key": "legacy"}, "legacy", id="legacy_only"),
        pytest.param(
            {"network_key": "legacy", "s0_legacy_key": "s0"}, "s0", id="s0_wins"
        ),
        pytest.param({"s0_legacy_key": "s0"}, "s0", id="s0_only"),
        pytest.param({}, "", id="neither"),
    ],
)
def test_migrate_legacy_network_key(
    addon_config: dict[str, str], expected_s0: str
) -> None:
    """Test the legacy network key is migrated to the S0 legacy key."""
    original = dict(addon_config)

    migrated = SecurityKeys.migrate_network_key(addon_config)
    assert "network_key" not in migrated
    assert migrated.get("s0_legacy_key", "") == expected_s0

    keys = SecurityKeys.from_config(addon_config)
    assert keys.s0_legacy_key == expected_s0

    # Neither call mutates the caller's dict.
    assert addon_config == original


@pytest.mark.usefixtures("supervisor", "addon_info")
async def test_esphome_discovery_title_placeholders(hass: HomeAssistant) -> None:
    """Test ESPHome discovery sets the name placeholder for the flow_title."""
    await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO,
    )

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert (
        flows[0]["context"]["title_placeholders"]["name"]
        == "Network 0x000004d2 via mock-name (ESPHome)"
    )


@pytest.mark.parametrize(
    "service_info", [ESPHOME_DISCOVERY_INFO, ESPHOME_DISCOVERY_INFO_CLEAN]
)
@pytest.mark.usefixtures("supervisor", "addon_info")
async def test_esphome_discovery_intent_custom(
    hass: HomeAssistant,
    install_addon: AsyncMock,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
    service_info: ESPHomeServiceInfo,
) -> None:
    """Test ESPHome discovery success path."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=service_info,
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"
    assert result["menu_options"] == ["intent_recommended", "intent_custom"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["step_id"] == "install_addon"
    assert result["type"] is FlowResultType.SHOW_PROGRESS

    # Make sure the flow continues when the progress task is done.
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert install_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "socket": "esphome://192.168.1.100:6053",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["result"].unique_id == "1234"
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": None,
        "socket_path": "esphome://192.168.1.100:6053",
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": True,
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_running", "addon_info")
async def test_esphome_discovery_intent_recommended(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    addon_options: dict,
    restart_addon: AsyncMock,
) -> None:
    """Test ESPHome discovery success path."""
    addon_options.update(
        {
            CONF_ADDON_DEVICE: "/dev/ttyUSB0",
            CONF_ADDON_SOCKET: None,
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        }
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"
    assert result["menu_options"] == ["intent_recommended", "intent_custom"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_recommended"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "socket": "esphome://192.168.1.100:6053",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    await hass.async_block_till_done()

    assert restart_addon.call_args == call("core_zwave_js")

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["result"].unique_id == str(ESPHOME_DISCOVERY_INFO.zwave_home_id)
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": None,
        "socket_path": "esphome://192.168.1.100:6053",
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": False,
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_running", "addon_info")
async def test_esphome_discovery_already_configured(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    addon_options: dict[str, Any],
    stop_addon: AsyncMock,
) -> None:
    """Test ESPHome discovery when already configured."""
    addon_options[CONF_ADDON_SOCKET] = "esphome://existing-device:6053"
    addon_options["another_key"] = "should_not_be_touched"

    entry = MockConfigEntry(
        entry_id="mock-entry-id",
        domain=DOMAIN,
        data={
            CONF_SOCKET_PATH: "esphome://existing-device:6053",
            "use_addon": True,
            "integration_created_addon": True,
        },
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ESPHOME},
            data=ESPHOME_DISCOVERY_INFO,
        )

    mock_reload.assert_called_once_with(entry.entry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    # Addon got updated
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "socket": "esphome://192.168.1.100:6053",
                "another_key": "should_not_be_touched",
            }
        ),
    )
    assert entry.data == {
        CONF_SOCKET_PATH: "esphome://192.168.1.100:6053",
        "use_addon": True,
        "integration_created_addon": True,
    }
    assert stop_addon.call_count == 1
    assert stop_addon.call_args == call("core_zwave_js")


@pytest.mark.usefixtures("supervisor", "addon_running", "backup_nvm", "restore_nvm")
@pytest.mark.parametrize(
    "esphome_discovery_info",
    [
        pytest.param(ESPHOME_DISCOVERY_INFO, id="different_home_id"),
        pytest.param(ESPHOME_DISCOVERY_INFO_CLEAN, id="unknown_home_id"),
    ],
)
async def test_esphome_discovery_migration(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    client: MagicMock,
    integration: MockConfigEntry,
    get_server_version: AsyncMock,
    esphome_discovery_info: ESPHomeServiceInfo,
) -> None:
    """Test ESPHome discovery of a different adapter starts migration."""
    addon_options["device"] = "/dev/ttyUSB0"
    entry = integration
    assert client.connect.call_count == 1
    assert entry.unique_id == "3245146787"
    hass.config_entries.async_update_entry(
        entry,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=esphome_discovery_info,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_usb_migration"
    # The add-on config is not touched before the user confirms.
    set_addon_options.assert_not_called()

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes") as mock_file:
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1
        assert mock_file.call_count == 1

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                CONF_ADDON_SOCKET: "esphome://192.168.1.100:6053",
            }
        ),
    )

    await hass.async_block_till_done()

    assert restart_addon.call_args == call("core_zwave_js")
    # The add-on start has finished and the next configure call below
    # runs the finish step, which routes to the migration finish.
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["step_id"] == "finish_addon_setup"

    _set_home_id(get_server_version, 3245146787)

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"
    assert client.connect.call_count == 2

    await hass.async_block_till_done()
    assert client.connect.call_count == 3
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert client.driver.controller.async_restore_nvm.call_count == 1

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_successful"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data["usb_path"] is None
    assert entry.data["socket_path"] == "esphome://192.168.1.100:6053"
    assert entry.data["use_addon"] is True


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_esphome_discovery_no_home_id_configured_socket_no_migration(
    hass: HomeAssistant,
) -> None:
    """Test a no-home-ID reconnect of the configured socket isn't a migration."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SOCKET_PATH: "esphome://192.168.1.100:6053",
            "use_addon": True,
            "integration_created_addon": True,
        },
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO_CLEAN,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_esphome_discovery_placeholder_then_home_id(
    hass: HomeAssistant,
) -> None:
    """Test a home ID discovery dedups against a pending placeholder prompt."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO_CLEAN,
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    # The same adapter now reports a home ID while its prompt is open.
    home_id_info = ESPHomeServiceInfo(
        name=ESPHOME_DISCOVERY_INFO_CLEAN.name,
        zwave_home_id=1234,
        ip_address=ESPHOME_DISCOVERY_INFO_CLEAN.ip_address,
        port=ESPHOME_DISCOVERY_INFO_CLEAN.port,
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=home_id_info,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_esphome_discovery_placeholder_ignored_then_home_id(
    hass: HomeAssistant,
) -> None:
    """Test a home ID discovery honors a placeholder-based ignore."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id="esphome_mock-name",
    )
    entry.add_to_hass(hass)

    # The adapter that was ignored without a home ID now reports one.
    home_id_info = ESPHomeServiceInfo(
        name="mock-name",
        zwave_home_id=1234,
        ip_address="192.168.1.100",
        port=6053,
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=home_id_info,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("supervisor", "addon_running", "addon_info")
async def test_esphome_discovery_same_socket_no_reload(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    addon_options: dict[str, Any],
    stop_addon: AsyncMock,
) -> None:
    """Test ESPHome rediscovery with unchanged socket does not reload."""
    addon_options[CONF_ADDON_SOCKET] = "esphome://192.168.1.100:6053"

    entry = MockConfigEntry(
        entry_id="mock-entry-id",
        domain=DOMAIN,
        data={
            CONF_SOCKET_PATH: "esphome://192.168.1.100:6053",
            "use_addon": True,
            "integration_created_addon": True,
        },
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ESPHOME},
            data=ESPHOME_DISCOVERY_INFO,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    mock_reload.assert_not_called()
    set_addon_options.assert_not_called()
    stop_addon.assert_not_called()
    assert entry.data == {
        CONF_SOCKET_PATH: "esphome://192.168.1.100:6053",
        "use_addon": True,
        "integration_created_addon": True,
    }


@pytest.mark.usefixtures("supervisor", "addon_running")
@pytest.mark.parametrize(
    ("esphome_discovery_info", "ignored_unique_id"),
    [
        pytest.param(ESPHOME_DISCOVERY_INFO, "1234", id="home_id"),
        pytest.param(
            ESPHOME_DISCOVERY_INFO_CLEAN, "esphome_mock-name", id="no_home_id"
        ),
    ],
)
async def test_esphome_discovery_ignored(
    hass: HomeAssistant,
    esphome_discovery_info: ESPHomeServiceInfo,
    ignored_unique_id: str,
) -> None:
    """Test ESPHome discovery aborts when the discovery was ignored."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id=ignored_unique_id,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=esphome_discovery_info,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_esphome_discovery_without_home_id_can_be_ignored(
    hass: HomeAssistant,
) -> None:
    """Test a discovery without a home ID gets a unique id for ignoring."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO_CLEAN,
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    flows = hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": config_entries.SOURCE_ESPHOME}
    )
    assert len(flows) == 1
    assert flows[0]["context"]["unique_id"] == "esphome_mock-name"

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IGNORE},
        data={"unique_id": "esphome_mock-name", "title": "ZWA-2 proxy"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY

    # The discovery prompt is gone and rediscovery aborts.
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO_CLEAN,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("supervisor", "addon_running", "backup_nvm")
async def test_esphome_discovery_competing_migration_prompts(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    client: MagicMock,
) -> None:
    """Test starting a migration supersedes competing prompts."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="4321", data={**entry.data, "use_addon": True}
    )

    result_a = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO,
    )
    result_b = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO_CLEAN,
    )

    assert result_a["step_id"] == "confirm_usb_migration"
    assert result_b["step_id"] == "confirm_usb_migration"

    # Confirming the first migration removes the competing prompt.
    with patch("pathlib.Path.write_bytes"):
        result_a = await hass.config_entries.flow.async_configure(
            result_a["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result_a["type"] is FlowResultType.SHOW_PROGRESS
    assert result_a["step_id"] == "backup_nvm"
    assert not any(
        flow["flow_id"] == result_b["flow_id"]
        for flow in hass.config_entries.flow.async_progress()
    )

    # A migration confirmed while another is in flight is rejected.
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


@pytest.mark.usefixtures("supervisor", "addon_running", "addon_info")
async def test_esphome_discovery_already_configured_unmanaged_addon(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    addon_options: dict[str, Any],
    stop_addon: AsyncMock,
) -> None:
    """Test ESPHome discovery aborts when home ID already configured."""
    addon_options[CONF_ADDON_SOCKET] = "esphome://existing-device:6053"
    addon_options["another_key"] = "should_not_be_touched"

    entry = MockConfigEntry(
        entry_id="mock-entry-id",
        domain=DOMAIN,
        data={
            "use_addon": False,
            "integration_created_addon": False,
        },
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    # Data did not get updated. Since we don't use the addon, we don't update the data
    assert entry.data == {
        "use_addon": False,
        "integration_created_addon": False,
    }


@pytest.mark.usefixtures("supervisor", "addon_info")
async def test_esphome_discovery_usb_same_home_id(
    hass: HomeAssistant,
    install_addon: AsyncMock,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test ESPHome discovery works if USB stick with same home ID is configured."""
    entry = MockConfigEntry(
        entry_id="mock-entry-id",
        domain=DOMAIN,
        data={
            CONF_USB_PATH: "/dev/ttyUSB0",
            "use_addon": True,
            "integration_created_addon": True,
        },
        title=TITLE,
        unique_id="1234",
        minor_version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"
    assert result["menu_options"] == ["intent_recommended", "intent_custom"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["step_id"] == "install_addon"
    assert result["type"] is FlowResultType.SHOW_PROGRESS

    # Make sure the flow continues when the progress task is done.
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert install_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "socket": "esphome://192.168.1.100:6053",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_successful"
    assert entry.data == {
        "url": "ws://host1:3001",
        "usb_path": None,
        "socket_path": "esphome://192.168.1.100:6053",
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": True,
    }


@pytest.mark.usefixtures("supervisor")
async def test_esphome_discovery_not_hassio(hass: HomeAssistant) -> None:
    """Test ESPHome discovery aborts when not hassio."""
    with patch(
        "homeassistant.components.zwave_js.config_flow.is_hassio", return_value=False
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ESPHOME},
            data=ESPHOME_DISCOVERY_INFO,
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_hassio"


@pytest.mark.usefixtures(
    "supervisor", "addon_installed", "set_addon_options", "start_addon"
)
async def test_configure_addon_usb_socket_validation(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
) -> None:
    """Test USB path and socket path validation in the add-on config step."""
    addon_options["device"] = None

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result["step_id"] == "hassio_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    # Neither USB path nor socket path provided.
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"
    assert result["errors"] == {"base": "missing_usb_or_socket_path"}

    # Both USB path and socket path provided.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/test",
            "socket_path": "esphome://192.168.1.100:6053",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"
    assert result["errors"] == {"base": "usb_and_socket_path"}

    # Exactly one provided.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/test",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch("homeassistant.components.zwave_js.async_setup", return_value=True),
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ),
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("supervisor", "addon_installed")
async def test_discovery_addon_not_running(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test discovery with add-on already installed but not running."""
    addon_options["device"] = None

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result["step_id"] == "hassio_confirm"
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/test",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/test",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": "/test",
        "socket_path": None,
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": False,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_info")
async def test_discovery_addon_not_installed(
    hass: HomeAssistant,
    install_addon: AsyncMock,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test discovery with add-on not installed."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result["step_id"] == "hassio_confirm"
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["step_id"] == "install_addon"
    assert result["type"] is FlowResultType.SHOW_PROGRESS

    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert install_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/test",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/test",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": "/test",
        "socket_path": None,
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": True,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_info")
async def test_abort_usb_discovery_with_existing_flow(hass: HomeAssistant) -> None:
    """Test usb discovery flow is aborted when another discovery has happened."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"

    result2 = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )
    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_in_progress"


@pytest.mark.usefixtures("supervisor", "addon_installed")
async def test_usb_discovery_with_existing_usb_flow(hass: HomeAssistant) -> None:
    """Test usb discovery allows more than one USB flow in progress."""
    first_usb_info = UsbServiceInfo(
        device="/dev/other_device",
        pid="AAAA",
        vid="AAAA",
        serial_number="5678",
        description="zwave radio",
        manufacturer="test",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=first_usb_info,
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result2 = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )
    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "installation_type"

    usb_flows_in_progress = hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": config_entries.SOURCE_USB}
    )

    assert len(usb_flows_in_progress) == 2

    for flow in (result, result2):
        hass.config_entries.flow.async_abort(flow["flow_id"])

    assert len(hass.config_entries.flow.async_progress()) == 0


@pytest.mark.usefixtures("supervisor", "addon_installed")
async def test_discovery_not_blocked_by_zeroconf_flow(hass: HomeAssistant) -> None:
    """Test USB and add-on discovery are not blocked by a zeroconf prompt."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("127.0.0.1"),
            ip_addresses=[ip_address("127.0.0.1")],
            hostname="mock_hostname",
            name="mock_name",
            port=3000,
            type="_zwave-js-server._tcp.local.",
            properties={"homeId": "5678"},
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    # A USB flow does touch the add-on, so it still blocks add-on discovery.
    hass.config_entries.flow.async_abort(result["flow_id"])

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"

    hass.config_entries.flow.async_abort(result["flow_id"])

    # A zeroconf discovery of the same controller as the add-on discovery
    # means another server is already connected to it, so it does block
    # the add-on discovery, via the unique id in progress check.
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("127.0.0.1"),
            ip_addresses=[ip_address("127.0.0.1")],
            hostname="mock_hostname",
            name="mock_name",
            port=3000,
            type="_zwave-js-server._tcp.local.",
            properties={"homeId": "1234"},
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HASSIO},
        data=HassioServiceInfo(
            config=ADDON_DISCOVERY_INFO,
            name="Z-Wave JS",
            slug=ADDON_SLUG,
            uuid="1234",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


@pytest.mark.usefixtures("supervisor", "addon_running", "restart_addon")
async def test_usb_discovery_leaves_manual_entry_alone(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    mock_usb_serial_by_id: MagicMock,
) -> None:
    """Test USB discovery does not rewrite a manual entry with add-on data.

    A manual entry for the same controller may be created while the USB
    flow is waiting at the installation type menu, e.g. by confirming a
    zeroconf discovery of the server that already serves the controller.
    """
    addon_options["device"] = "/dev/ttyUSB0"

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://external-server:3000"},
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_recommended"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # The add-on config now points at the discovered adapter, but the
    # manual entry stays untouched.
    assert entry.data == {"url": "ws://external-server:3000"}


@pytest.mark.usefixtures("supervisor", "addon_info", "addon_store_info")
async def test_usb_discovery_ignored(
    hass: HomeAssistant,
    mock_usb_serial_by_id: MagicMock,
) -> None:
    """Test USB discovery aborts when the discovery was ignored."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id="AAAA:AAAA_1234_test_zwave radio",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("supervisor", "addon_running", "restart_addon")
async def test_concurrent_usb_setup_flows(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    mock_usb_serial_by_id: MagicMock,
) -> None:
    """Test a second setup flow can't change the add-on config concurrently."""
    second_stick = UsbServiceInfo(
        device="/dev/zwave2",
        pid="BBBB",
        vid="BBBB",
        serial_number="5678",
        description="zwave radio",
        manufacturer="test",
    )
    result_a = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )
    result_b = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=second_stick,
    )

    assert result_a["step_id"] == "installation_type"
    assert result_b["step_id"] == "installation_type"

    result_a = await hass.config_entries.flow.async_configure(
        result_a["flow_id"], {"next_step_id": "intent_recommended"}
    )

    assert result_a["type"] is FlowResultType.SHOW_PROGRESS
    assert result_a["step_id"] == "start_addon"
    set_addon_options.reset_mock()

    # The second flow may not change the add-on config while the first
    # flow is applying its own.
    result_b = await hass.config_entries.flow.async_configure(
        result_b["flow_id"], {"next_step_id": "intent_recommended"}
    )

    assert result_b["type"] is FlowResultType.ABORT
    assert result_b["reason"] == "already_in_progress"
    set_addon_options.assert_not_called()

    hass.config_entries.flow.async_abort(result_a["flow_id"])
    await hass.async_block_till_done()

    # The aborted first flow is no longer in progress, so its ownership
    # of the add-on config is gone and a new flow can change it.
    result_c = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=second_stick,
    )

    assert result_c["step_id"] == "installation_type"

    result_c = await hass.config_entries.flow.async_configure(
        result_c["flow_id"], {"next_step_id": "intent_recommended"}
    )

    assert result_c["type"] is FlowResultType.SHOW_PROGRESS
    assert result_c["step_id"] == "start_addon"
    set_addon_options.assert_called_once()

    hass.config_entries.flow.async_abort(result_c["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.usefixtures("supervisor", "addon_running", "restart_addon")
async def test_concurrent_flow_during_addon_config_write(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    mock_usb_serial_by_id: MagicMock,
) -> None:
    """Test a second flow aborts while the first is inside the start add-on step.

    A flow's published step only updates when its step handler returns,
    so while the first flow is applying the add-on config inside the
    start add-on step, its published step is still the prompt it was
    submitted from. A second flow submitted at that moment must still
    abort, and an entry created by another flow at that moment must not
    abort the first flow as a redundant prompt.
    """
    options_write_started = asyncio.Event()
    resume_options_write = asyncio.Event()

    async def blocking_set_addon_options(slug: str, options: AddonsOptions) -> None:
        options_write_started.set()
        await resume_options_write.wait()

    set_addon_options.side_effect = blocking_set_addon_options

    second_stick = UsbServiceInfo(
        device="/dev/zwave2",
        pid="BBBB",
        vid="BBBB",
        serial_number="5678",
        description="zwave radio",
        manufacturer="test",
    )
    result_a = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )
    result_b = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=second_stick,
    )

    assert result_a["step_id"] == "installation_type"
    assert result_b["step_id"] == "installation_type"

    task_a = hass.async_create_task(
        hass.config_entries.flow.async_configure(
            result_a["flow_id"], {"next_step_id": "intent_recommended"}
        )
    )
    # Release the blocked first flow also when an assertion fails,
    # so a regression fails the test instead of hanging it.
    try:
        async with asyncio.timeout(5):
            await options_write_started.wait()

        # The first flow is changing the add-on config, but its published
        # step is still the safe prompt it was submitted from.
        flows_in_progress = {
            flow["flow_id"]: flow for flow in hass.config_entries.flow.async_progress()
        }
        assert flows_in_progress[result_a["flow_id"]]["step_id"] == "installation_type"

        result_b = await hass.config_entries.flow.async_configure(
            result_b["flow_id"], {"next_step_id": "intent_recommended"}
        )

        assert result_b["type"] is FlowResultType.ABORT
        assert result_b["reason"] == "already_in_progress"

        # A manual flow that creates an entry supersedes prompt flows,
        # but must not abort the flow that owns the add-on config, even
        # though its published step still shows a safe prompt.
        result_manual = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result_manual["type"] is FlowResultType.MENU
        assert result_manual["step_id"] == "installation_type"

        result_manual = await hass.config_entries.flow.async_configure(
            result_manual["flow_id"], {"next_step_id": "intent_custom"}
        )

        assert result_manual["type"] is FlowResultType.FORM
        assert result_manual["step_id"] == "on_supervisor"

        result_manual = await hass.config_entries.flow.async_configure(
            result_manual["flow_id"], {"use_addon": False}
        )

        assert result_manual["type"] is FlowResultType.FORM
        assert result_manual["step_id"] == "manual"

        with (
            patch("homeassistant.components.zwave_js.async_setup", return_value=True),
            patch(
                "homeassistant.components.zwave_js.async_setup_entry",
                return_value=None,
            ),
        ):
            result_manual = await hass.config_entries.flow.async_configure(
                result_manual["flow_id"], {"url": "ws://localhost:3000"}
            )

        assert result_manual["type"] is FlowResultType.CREATE_ENTRY
        assert result_manual["result"].unique_id == "1234"
        assert any(
            flow["flow_id"] == result_a["flow_id"]
            for flow in hass.config_entries.flow.async_progress()
        )
    finally:
        resume_options_write.set()

    result_a = await task_a

    assert result_a["type"] is FlowResultType.SHOW_PROGRESS
    assert result_a["step_id"] == "start_addon"
    set_addon_options.assert_called_once()

    hass.config_entries.flow.async_abort(result_a["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.usefixtures("supervisor", "addon_info")
async def test_abort_usb_discovery_addon_required(hass: HomeAssistant) -> None:
    """Test usb discovery aborted when existing entry not using add-on."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3000"},
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_required"


@pytest.mark.usefixtures("supervisor")
async def test_abort_usb_discovery_adapter_of_external_server(
    hass: HomeAssistant,
) -> None:
    """Test usb discovery of the adapter a server not managed by the app uses."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3000", "usb_path": USB_DISCOVERY_INFO.device},
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("supervisor")
@pytest.mark.parametrize("discovered", ["usb-zwave-if00", "ttyACM0"])
async def test_abort_usb_discovery_adapter_other_link(
    hass: HomeAssistant, tmp_path: Path, discovered: str
) -> None:
    """Test usb discovery of a stored adapter under another link or its node."""
    (tmp_path / "ttyACM0").touch()
    for link in ("usb-zwave-if00", "usb-zwave_1234-if00"):
        (tmp_path / link).symlink_to(tmp_path / "ttyACM0")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "usb_path": str(tmp_path / "usb-zwave_1234-if00"),
        },
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=dataclasses.replace(USB_DISCOVERY_INFO, device=str(tmp_path / discovered)),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_usb_discovery_requires_supervisor(hass: HomeAssistant) -> None:
    """Test usb discovery is aborted without Supervisor when an entry exists."""
    MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3000"},
        title=TITLE,
        unique_id="1234",
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovery_requires_supervisor"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_usb_discovery_supervisor_required(
    hass: HomeAssistant,
    addon_info: AsyncMock,
    mock_usb_serial_by_id: MagicMock,
) -> None:
    """Test usb discovery is shown but aborts when there is no Supervisor."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "usb_supervisor_required"
    assert mock_usb_serial_by_id.call_count == 1
    assert addon_info.call_count == 0
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["title_placeholders"] == {"name": "zwave radio"}
    assert flows[0]["context"]["unique_id"] == "AAAA:AAAA_1234_test_zwave radio"

    # Opening the discovered flow in the frontend fetches the current step.
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "usb_supervisor_required"
    assert result["description_placeholders"] == {
        "add_integration_url": "/config/integrations/dashboard/add?domain=zwave_js",
        "server_instructions": ZWAVE_JS_SERVER_INSTRUCTIONS,
    }
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_usb_discovery_supervisor_required_removed_on_manual_entry(
    hass: HomeAssistant,
) -> None:
    """Test a waiting usb discovery is removed when the manual flow creates an entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "usb_supervisor_required"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"

    with (
        patch("homeassistant.components.zwave_js.async_setup", return_value=True),
        patch("homeassistant.components.zwave_js.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "ws://localhost:3000"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "1234"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_usb_discovery_supervisor_required_ignored(hass: HomeAssistant) -> None:
    """Test usb discovery without Supervisor aborts when the discovery was ignored."""
    MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id="AAAA:AAAA_1234_test_zwave radio",
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_usb_discovery_keeps_discovery_info(
    hass: HomeAssistant,
    mock_usb_serial_by_id: MagicMock,
) -> None:
    """Test usb discovery doesn't change the discovery info of the flow."""
    mock_usb_serial_by_id.side_effect = lambda _: "/dev/serial/by-id/zwave"
    discovery_info = dataclasses.replace(USB_DISCOVERY_INFO)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=discovery_info,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "usb_supervisor_required"
    assert discovery_info == USB_DISCOVERY_INFO
    # USB discovery finds the flow by its discovery info to abort it when
    # the adapter is removed.
    flows = hass.config_entries.flow.async_progress_by_init_data_type(
        UsbServiceInfo, lambda info: info == USB_DISCOVERY_INFO
    )
    assert [flow["flow_id"] for flow in flows] == [result["flow_id"]]


@pytest.mark.usefixtures("supervisor")
async def test_usb_discovery_serial_proxy(hass: HomeAssistant) -> None:
    """Test usb discovery of an ESPHome serial proxy port is aborted."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=dataclasses.replace(
            USB_DISCOVERY_INFO,
            device="esphome-hass://esphome/abc123?port_udev_id=usb-test_zwave-if00",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "serial_proxy_not_supported"


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_usb_discovery_same_device(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    mock_usb_serial_by_id: MagicMock,
) -> None:
    """Test usb discovery flow is aborted when the add-on device is discovered."""
    addon_options["device"] = USB_DISCOVERY_INFO.device
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=USB_DISCOVERY_INFO,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_usb_serial_by_id.call_count == 2


@pytest.mark.usefixtures("supervisor", "addon_info")
@pytest.mark.parametrize(
    "usb_discovery_info",
    [CP2652_ZIGBEE_DISCOVERY_INFO],
)
async def test_abort_usb_discovery_aborts_specific_devices(
    hass: HomeAssistant,
    usb_discovery_info: UsbServiceInfo,
) -> None:
    """Test usb discovery flow is aborted on specific devices."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=usb_discovery_info,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_zwave_device"


@pytest.mark.usefixtures("supervisor")
async def test_not_addon(hass: HomeAssistant) -> None:
    """Test opting out of add-on on Supervisor."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": False}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": "ws://localhost:3000",
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://localhost:3000",
        "usb_path": None,
        "socket_path": None,
        "s0_legacy_key": None,
        "s2_access_control_key": None,
        "s2_authenticated_key": None,
        "s2_unauthenticated_key": None,
        "lr_s2_access_control_key": None,
        "lr_s2_authenticated_key": None,
        "use_addon": False,
        "integration_created_addon": False,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_addon_already_configured(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
) -> None:
    """Test flow aborts when another entry already uses the add-on."""
    addon_options["device"] = "/test"

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "usb_path": "/other",
            "use_addon": True,
        },
        title=TITLE,
        unique_id="4321",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    # The flow must not have touched the add-on config of the existing entry.
    set_addon_options.assert_not_called()
    assert addon_options["device"] == "/test"


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_reconfigure_addon_already_configured(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    set_addon_options: AsyncMock,
) -> None:
    """Test reconfigure to add-on aborts when another entry uses the add-on."""
    addon_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "usb_path": "/other",
            "use_addon": True,
        },
        title=TITLE,
        unique_id="4321",
    )
    addon_entry.add_to_hass(hass)

    result = await integration.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_already_configured"
    # The other entry's add-on config is untouched.
    set_addon_options.assert_not_called()


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_addon_running(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
) -> None:
    """Test add-on already running on Supervisor."""
    addon_options["device"] = "/test"
    addon_options["s0_legacy_key"] = "new123"
    addon_options["s2_access_control_key"] = "new456"
    addon_options["s2_authenticated_key"] = "new789"
    addon_options["s2_unauthenticated_key"] = "new987"
    addon_options["lr_s2_access_control_key"] = "new654"
    addon_options["lr_s2_authenticated_key"] = "new321"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"use_addon": True}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": "/test",
        "socket_path": None,
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": False,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_running")
@pytest.mark.parametrize(
    (
        "discovery_info",
        "discovery_info_side_effect",
        "server_version_side_effect",
        "addon_info_side_effect",
        "abort_reason",
    ),
    [
        (
            [
                Discovery(
                    addon="core_zwave_js",
                    service="zwave_js",
                    uuid=uuid4(),
                    config=ADDON_DISCOVERY_INFO,
                )
            ],
            SupervisorError(),
            None,
            None,
            "addon_get_discovery_info_failed",
        ),
        (
            [
                Discovery(
                    addon="core_zwave_js",
                    service="zwave_js",
                    uuid=uuid4(),
                    config=ADDON_DISCOVERY_INFO,
                )
            ],
            None,
            TimeoutError,
            None,
            "cannot_connect",
        ),
        (
            [],
            None,
            None,
            None,
            "addon_get_discovery_info_failed",
        ),
        (
            [
                Discovery(
                    addon="core_zwave_js",
                    service="zwave_js",
                    uuid=uuid4(),
                    config=ADDON_DISCOVERY_INFO,
                )
            ],
            None,
            None,
            SupervisorError(),
            "addon_info_failed",
        ),
    ],
)
async def test_addon_running_failures(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    abort_reason: str,
) -> None:
    """Test all failures when add-on is running."""
    addon_options["device"] = "/test"
    addon_options["network_key"] = "abc123"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == abort_reason


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_addon_running_already_configured(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
) -> None:
    """Test that only one unique instance is allowed when add-on is running."""
    addon_options["device"] = "/test_new"
    addon_options["s0_legacy_key"] = "new123"
    addon_options["s2_access_control_key"] = "new456"
    addon_options["s2_authenticated_key"] = "new789"
    addon_options["s2_unauthenticated_key"] = "new987"
    addon_options["lr_s2_access_control_key"] = "new654"
    addon_options["lr_s2_authenticated_key"] = "new321"

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "usb_path": "/test",
            "network_key": "old123",
            "s0_legacy_key": "old123",
            "s2_access_control_key": "old456",
            "s2_authenticated_key": "old789",
            "s2_unauthenticated_key": "old987",
            "lr_s2_access_control_key": "old654",
            "lr_s2_authenticated_key": "old321",
        },
        title=TITLE,
        unique_id=1234,  # Unique ID is purposely set to int to test migration logic
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # The existing entry is not using the add-on,
    # so it must not be rewritten with add-on data.
    assert entry.data["url"] == "ws://localhost:3000"
    assert entry.data["usb_path"] == "/test"
    assert entry.data["s0_legacy_key"] == "old123"
    assert entry.data["s2_access_control_key"] == "old456"
    assert entry.data["s2_authenticated_key"] == "old789"
    assert entry.data["s2_unauthenticated_key"] == "old987"
    assert entry.data["lr_s2_access_control_key"] == "old654"
    assert entry.data["lr_s2_authenticated_key"] == "old321"


@pytest.mark.usefixtures("supervisor", "addon_installed", "addon_info")
async def test_addon_installed(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test add-on already installed but not running on Supervisor."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/test",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/test",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": "/test",
        "socket_path": None,
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": False,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_installed", "addon_info")
@pytest.mark.parametrize("start_addon_side_effect", [SupervisorError()])
async def test_addon_installed_start_failure(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test add-on start failure when add-on is installed."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/test",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/test",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_start_failed"


@pytest.mark.usefixtures("supervisor", "addon_installed", "addon_info")
@pytest.mark.parametrize(
    ("discovery_info", "server_version_side_effect"),
    [
        (
            [
                Discovery(
                    addon="core_zwave_js",
                    service="zwave_js",
                    uuid=uuid4(),
                    config=ADDON_DISCOVERY_INFO,
                )
            ],
            TimeoutError,
        ),
        (
            [],
            None,
        ),
    ],
)
async def test_addon_installed_failures(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test all failures when add-on is installed."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/test",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/test",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_start_failed"


@pytest.mark.usefixtures("supervisor", "addon_installed", "addon_info")
@pytest.mark.parametrize(
    "set_addon_options_side_effect",
    [
        SupervisorError(
            "not a valid value at 'options'. "
            f"Got {{'s0_legacy_key': '{TEST_SENSITIVE_NETWORK_KEY}'}}"
        )
    ],
)
async def test_addon_installed_set_options_failure(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test all failures when add-on is installed."""
    secret = TEST_SENSITIVE_NETWORK_KEY

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/test",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": secret,
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/test",
                "s0_legacy_key": secret,
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_set_config_failed"

    assert start_addon.call_count == 0
    assert "Failed to set the Z-Wave JS app options" in caplog.text
    assert "not a valid value at" in caplog.text
    assert REDACTED in caplog.text
    assert secret not in caplog.text


@pytest.mark.usefixtures("supervisor", "addon_installed")
async def test_addon_installed_usb_ports_failure(hass: HomeAssistant) -> None:
    """Test usb ports failure when add-on is installed."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    with patch(
        "homeassistant.components.zwave_js.config_flow.async_get_usb_ports",
        side_effect=OSError("test_error"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"use_addon": True}
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "usb_ports_failed"


@pytest.mark.usefixtures("supervisor", "addon_installed", "addon_info")
async def test_addon_installed_already_configured(
    hass: HomeAssistant,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test that only one unique instance is allowed when add-on is installed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "usb_path": "/test",
            "network_key": "old123",
            "s0_legacy_key": "old123",
            "s2_access_control_key": "old456",
            "s2_authenticated_key": "old789",
            "s2_unauthenticated_key": "old987",
            "lr_s2_access_control_key": "old654",
            "lr_s2_authenticated_key": "old321",
        },
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/new",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # The existing entry is not using the add-on,
    # so it must not be rewritten with add-on data.
    assert entry.data["url"] == "ws://localhost:3000"
    assert entry.data["usb_path"] == "/test"
    assert entry.data["s0_legacy_key"] == "old123"
    assert entry.data["s2_access_control_key"] == "old456"
    assert entry.data["s2_authenticated_key"] == "old789"
    assert entry.data["s2_unauthenticated_key"] == "old987"
    assert entry.data["lr_s2_access_control_key"] == "old654"
    assert entry.data["lr_s2_authenticated_key"] == "old321"


@pytest.mark.usefixtures("supervisor", "addon_info")
async def test_addon_not_installed(
    hass: HomeAssistant,
    install_addon: AsyncMock,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test add-on not installed."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "install_addon"

    # Make sure the flow continues when the progress task is done.
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert install_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/test",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "network_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "network_type": "existing",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_security_keys"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "s0_legacy_key": "new123",
            "s2_access_control_key": "new456",
            "s2_authenticated_key": "new789",
            "s2_unauthenticated_key": "new987",
            "lr_s2_access_control_key": "new654",
            "lr_s2_authenticated_key": "new321",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/test",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": "/test",
        "socket_path": None,
        "s0_legacy_key": "new123",
        "s2_access_control_key": "new456",
        "s2_authenticated_key": "new789",
        "s2_unauthenticated_key": "new987",
        "lr_s2_access_control_key": "new654",
        "lr_s2_authenticated_key": "new321",
        "use_addon": True,
        "integration_created_addon": True,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_not_installed")
async def test_install_addon_failure(
    hass: HomeAssistant,
    install_addon: AsyncMock,
) -> None:
    """Test add-on install failure."""
    install_addon.side_effect = SupervisorError()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS

    # Make sure the flow continues when the progress task is done.
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert install_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_install_failed"


async def test_reconfigure_manual(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
) -> None:
    """Test manual settings in reconfigure flow."""
    entry = integration
    hass.config_entries.async_update_entry(entry, unique_id="1234")

    assert client.connect.call_count == 1
    assert client.disconnect.call_count == 0

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "ws://1.1.1.1:3001"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["url"] == "ws://1.1.1.1:3001"
    assert entry.data["use_addon"] is False
    assert entry.data["integration_created_addon"] is False
    assert client.connect.call_count == 2
    assert client.disconnect.call_count == 1


async def test_reconfigure_manual_different_device(
    hass: HomeAssistant,
    integration: MockConfigEntry,
) -> None:
    """Test reconfigure flow manual step connecting to different device."""
    entry = integration
    hass.config_entries.async_update_entry(entry, unique_id="5678")

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "ws://1.1.1.1:3001"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "different_device"


@pytest.mark.usefixtures("supervisor")
async def test_reconfigure_not_addon(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
) -> None:
    """Test reconfigure flow and opting out of add-on on Supervisor."""
    entry = integration
    hass.config_entries.async_update_entry(entry, unique_id="1234")

    assert client.connect.call_count == 1
    assert client.disconnect.call_count == 0

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": False}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": "ws://localhost:3000",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["url"] == "ws://localhost:3000"
    assert entry.data["use_addon"] is False
    assert entry.data["integration_created_addon"] is False
    assert client.connect.call_count == 2
    assert client.disconnect.call_count == 1


@pytest.mark.usefixtures("supervisor")
async def test_reconfigure_not_addon_with_addon(
    hass: HomeAssistant,
    setup_entry: AsyncMock,
    unload_entry: AsyncMock,
    integration: MockConfigEntry,
    stop_addon: AsyncMock,
) -> None:
    """Test reconfigure flow opting out of add-on on Supervisor with add-on."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry,
        data={**entry.data, "url": "ws://host1:3001", "use_addon": True},
        unique_id="1234",
    )

    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert unload_entry.call_count == 0
    setup_entry.reset_mock()

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": False}
    )

    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED
    assert setup_entry.call_count == 0
    assert unload_entry.call_count == 1
    assert stop_addon.call_count == 1
    assert stop_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": "ws://localhost:3000",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["url"] == "ws://localhost:3000"
    assert entry.data["use_addon"] is False
    assert entry.data["integration_created_addon"] is False
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert setup_entry.call_count == 1
    assert unload_entry.call_count == 1

    # avoid unload entry in teardown
    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("supervisor")
async def test_reconfigure_not_addon_with_addon_stop_fail(
    hass: HomeAssistant,
    setup_entry: AsyncMock,
    unload_entry: AsyncMock,
    integration: MockConfigEntry,
    stop_addon: AsyncMock,
) -> None:
    """Test reconfigure flow opting out of add-on and add-on stop error."""
    stop_addon.side_effect = SupervisorError("Boom!")
    entry = integration
    hass.config_entries.async_update_entry(
        entry,
        data={**entry.data, "url": "ws://host1:3001", "use_addon": True},
        unique_id="1234",
    )

    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert unload_entry.call_count == 0
    setup_entry.reset_mock()

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": False}
    )
    await hass.async_block_till_done()

    assert stop_addon.call_count == 1
    assert stop_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_stop_failed"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data["use_addon"] is True
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert setup_entry.call_count == 1
    assert unload_entry.call_count == 1
    # avoid unload entry in teardown
    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("supervisor", "addon_running")
@pytest.mark.parametrize(
    (
        "entry_data",
        "old_addon_options",
        "form_data",
        "new_addon_options",
        "disconnect_calls",
    ),
    [
        (
            {},
            {
                "device": "/test",
                "network_key": "old123",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "usb_path": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            0,
        ),
        pytest.param(
            {},
            {
                "device": "/test",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "usb_path": "",
                "socket_path": "esphome://192.168.1.100:6053",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "socket": "esphome://192.168.1.100:6053",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            0,
            id="use_socket_option_removes_device",
        ),
        (
            {"use_addon": True},
            {
                "device": "/test",
                "network_key": "old123",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "usb_path": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            1,
        ),
    ],
)
async def test_reconfigure_addon_running(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    entry_data: dict[str, Any],
    old_addon_options: dict[str, Any],
    form_data: dict[str, Any],
    new_addon_options: dict[str, Any],
    disconnect_calls: int,
) -> None:
    """Test reconfigure flow and add-on already running on Supervisor."""
    addon_options.update(old_addon_options)
    entry = integration
    data = {**entry.data, **entry_data}
    hass.config_entries.async_update_entry(entry, data=data, unique_id="1234")

    assert entry.data["url"] == "ws://test.org"

    assert client.connect.call_count == 1
    assert client.disconnect.call_count == 0

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], form_data
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(config=new_addon_options),
    )
    assert client.disconnect.call_count == disconnect_calls

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    assert restart_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data["usb_path"] == new_addon_options.get("device")
    assert entry.data["socket_path"] == new_addon_options.get("socket")
    assert entry.data["s0_legacy_key"] == new_addon_options["s0_legacy_key"]
    assert (
        entry.data["s2_access_control_key"]
        == new_addon_options["s2_access_control_key"]
    )
    assert (
        entry.data["s2_authenticated_key"] == new_addon_options["s2_authenticated_key"]
    )
    assert (
        entry.data["s2_unauthenticated_key"]
        == new_addon_options["s2_unauthenticated_key"]
    )
    assert (
        entry.data["lr_s2_access_control_key"]
        == new_addon_options["lr_s2_access_control_key"]
    )
    assert (
        entry.data["lr_s2_authenticated_key"]
        == new_addon_options["lr_s2_authenticated_key"]
    )
    assert entry.data["use_addon"] is True
    assert entry.data["integration_created_addon"] is False
    assert client.connect.call_count == 2
    assert client.disconnect.call_count == 1


@pytest.mark.usefixtures("supervisor", "addon_running")
@pytest.mark.parametrize(
    ("entry_data", "old_addon_options", "form_data", "new_addon_options"),
    [
        (
            {},
            {
                "device": "/test",
                "network_key": "old123",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "usb_path": "/test",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "device": "/test",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
        ),
    ],
)
async def test_reconfigure_addon_running_no_changes(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    entry_data: dict[str, Any],
    old_addon_options: dict[str, Any],
    form_data: dict[str, Any],
    new_addon_options: dict[str, Any],
) -> None:
    """Test reconfigure flow without changes, add-on running."""
    addon_options.update(old_addon_options)
    entry = integration
    data = {**entry.data, **entry_data}
    hass.config_entries.async_update_entry(entry, data=data, unique_id="1234")

    assert entry.data["url"] == "ws://test.org"

    assert client.connect.call_count == 1
    assert client.disconnect.call_count == 0

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], form_data
    )
    await hass.async_block_till_done()

    assert set_addon_options.call_count == 0
    assert restart_addon.call_count == 0

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data["usb_path"] == new_addon_options.get("device")
    assert entry.data["socket_path"] == new_addon_options.get("socket")
    assert entry.data["s0_legacy_key"] == new_addon_options["s0_legacy_key"]
    assert (
        entry.data["s2_access_control_key"]
        == new_addon_options["s2_access_control_key"]
    )
    assert (
        entry.data["s2_authenticated_key"] == new_addon_options["s2_authenticated_key"]
    )
    assert (
        entry.data["s2_unauthenticated_key"]
        == new_addon_options["s2_unauthenticated_key"]
    )
    assert (
        entry.data["lr_s2_access_control_key"]
        == new_addon_options["lr_s2_access_control_key"]
    )
    assert (
        entry.data["lr_s2_authenticated_key"]
        == new_addon_options["lr_s2_authenticated_key"]
    )
    assert entry.data["use_addon"] is True
    assert entry.data["integration_created_addon"] is False
    assert client.connect.call_count == 2
    assert client.disconnect.call_count == 1


async def different_device_server_version(*args):
    """Return server version for a device with different home id."""
    return VersionInfo(
        driver_version="mock-driver-version",
        server_version="mock-server-version",
        home_id=5678,
        min_schema_version=0,
        max_schema_version=1,
    )


@pytest.mark.usefixtures("supervisor", "addon_running")
@pytest.mark.parametrize(
    (
        "entry_data",
        "old_addon_options",
        "form_data",
        "new_addon_options",
        "revert_addon_options",
        "disconnect_calls",
        "server_version_side_effect",
    ),
    [
        (
            {},
            {
                "device": "/test",
                "network_key": "old123",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "usb_path": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/test",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            0,
            different_device_server_version,
        ),
        (
            {},
            {
                "device": "/test",
                "network_key": "old123",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "socket_path": "esphome://mock-host:6053",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "socket": "esphome://mock-host:6053",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/test",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            0,
            different_device_server_version,
        ),
        pytest.param(
            {},
            {
                "device": "/test",
                "network_key": "old123",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
            },
            {
                "usb_path": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/test",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
            },
            0,
            different_device_server_version,
            id="old_config_without_lr_keys",
        ),
    ],
)
async def test_reconfigure_different_device(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    entry_data: dict[str, Any],
    old_addon_options: dict[str, Any],
    form_data: dict[str, Any],
    new_addon_options: dict[str, Any],
    revert_addon_options: dict[str, Any],
    disconnect_calls: int,
) -> None:
    """Test reconfigure flow and configuring a different device."""
    addon_options.update(old_addon_options)
    entry = integration
    data = {**entry.data, **entry_data}
    hass.config_entries.async_update_entry(entry, data=data, unique_id="1234")
    client.driver.controller.data["homeId"] = 1234

    assert entry.data["url"] == "ws://test.org"

    assert client.connect.call_count == 1
    assert client.disconnect.call_count == 0

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], form_data
    )

    assert set_addon_options.call_count == 1
    assert set_addon_options.call_args == call(
        "core_zwave_js", AddonsOptions(config=new_addon_options)
    )
    assert client.disconnect.call_count == disconnect_calls
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    assert restart_addon.call_count == 1
    assert restart_addon.call_args == call("core_zwave_js")

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    assert set_addon_options.call_count == 2
    assert set_addon_options.call_args == call(
        "core_zwave_js", AddonsOptions(config=revert_addon_options)
    )
    assert restart_addon.call_count == 2
    assert restart_addon.call_args == call("core_zwave_js")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "different_device"
    assert entry.data == data
    assert client.connect.call_count == 2
    assert client.disconnect.call_count == 1


@pytest.mark.usefixtures("supervisor", "addon_running")
@pytest.mark.parametrize(
    (
        "entry_data",
        "old_addon_options",
        "form_data",
        "new_addon_options",
        "disconnect_calls",
        "restart_addon_side_effect",
        "final_connect_calls",
        "final_disconnect_calls",
    ),
    [
        pytest.param(
            {},
            {
                "device": "/test",
                "network_key": "old123",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "usb_path": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            0,
            [SupervisorError(), None],
            2,
            1,
            id="revert_restart_success",
        ),
        pytest.param(
            {},
            {
                "device": "/test",
                "network_key": "old123",
                "s0_legacy_key": "old123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "usb_path": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            0,
            [
                SupervisorError(),
                SupervisorError(),
            ],
            1,
            0,
            id="revert_restart_failed",
        ),
    ],
)
async def test_reconfigure_addon_restart_failed(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    entry_data: dict[str, Any],
    old_addon_options: dict[str, Any],
    form_data: dict[str, Any],
    new_addon_options: dict[str, Any],
    disconnect_calls: int,
    final_connect_calls: int,
    final_disconnect_calls: int,
) -> None:
    """Test reconfigure flow and add-on restart failure."""
    addon_options.update(old_addon_options)
    entry = integration
    data = {**entry.data, **entry_data}
    hass.config_entries.async_update_entry(entry, data=data, unique_id="1234")
    client.driver.controller.data["homeId"] = 1234

    assert entry.data["url"] == "ws://test.org"

    assert client.connect.call_count == 1
    assert client.disconnect.call_count == 0

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], form_data
    )

    assert set_addon_options.call_count == 1
    assert set_addon_options.call_args == call(
        "core_zwave_js", AddonsOptions(config=new_addon_options)
    )
    assert client.disconnect.call_count == disconnect_calls
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    assert restart_addon.call_count == 1
    assert restart_addon.call_args == call("core_zwave_js")

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    # The legacy network key should not be reset.
    old_addon_options.pop("network_key")
    assert set_addon_options.call_count == 2
    assert set_addon_options.call_args == call(
        "core_zwave_js", AddonsOptions(config=old_addon_options)
    )
    assert restart_addon.call_count == 2
    assert restart_addon.call_args == call("core_zwave_js")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_start_failed"
    assert entry.data == data
    assert client.connect.call_count == final_connect_calls
    assert client.disconnect.call_count == final_disconnect_calls


@pytest.mark.usefixtures("supervisor", "addon_running", "restart_addon")
@pytest.mark.parametrize("server_version_side_effect", [aiohttp.ClientError("Boom")])
async def test_reconfigure_addon_running_server_info_failure(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
) -> None:
    """Test reconfigure flow and add-on already running with server info failure."""
    old_addon_options = {
        "device": "/test",
        "network_key": "abc123",
        "s0_legacy_key": "abc123",
        "s2_access_control_key": "old456",
        "s2_authenticated_key": "old789",
        "s2_unauthenticated_key": "old987",
        "lr_s2_access_control_key": "old654",
        "lr_s2_authenticated_key": "old321",
    }
    new_addon_options = {
        "usb_path": "/test",
        "s0_legacy_key": "abc123",
        "s2_access_control_key": "old456",
        "s2_authenticated_key": "old789",
        "s2_unauthenticated_key": "old987",
        "lr_s2_access_control_key": "old654",
        "lr_s2_authenticated_key": "old321",
    }
    addon_options.update(old_addon_options)
    entry = integration
    hass.config_entries.async_update_entry(entry, unique_id="1234")

    assert entry.data["url"] == "ws://test.org"

    assert client.connect.call_count == 1
    assert client.disconnect.call_count == 0

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], new_addon_options
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert entry.data["url"] == "ws://test.org"
    assert set_addon_options.call_count == 0
    assert client.connect.call_count == 2
    assert client.disconnect.call_count == 1


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_reconfigure_preserves_omitted_security_keys(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
) -> None:
    """Test a partial reconfigure keeps security keys not in the submission."""
    addon_options.update({"device": "/test", "s0_legacy_key": "keep-me"})
    entry = integration
    hass.config_entries.async_update_entry(entry, unique_id="1234")
    client.driver.controller.data["homeId"] = 1234

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_reconfigure"

    # The submission omits the security key fields and only changes the device.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"usb_path": "/new"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    # The existing S0 key is preserved, not wiped to an empty string.
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/new",
                "s0_legacy_key": "keep-me",
                "s2_access_control_key": "",
                "s2_authenticated_key": "",
                "s2_unauthenticated_key": "",
                "lr_s2_access_control_key": "",
                "lr_s2_authenticated_key": "",
            }
        ),
    )

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["s0_legacy_key"] == "keep-me"


@pytest.mark.usefixtures("supervisor")
@pytest.mark.parametrize(
    (
        "entry_data",
        "old_addon_options",
        "form_data",
        "new_addon_options",
        "disconnect_calls",
    ),
    [
        (
            {},
            {
                "device": "/test",
                "network_key": "abc123",
                "s0_legacy_key": "abc123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "usb_path": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            0,
        ),
        (
            {"use_addon": True},
            {
                "device": "/test",
                "network_key": "abc123",
                "s0_legacy_key": "abc123",
                "s2_access_control_key": "old456",
                "s2_authenticated_key": "old789",
                "s2_unauthenticated_key": "old987",
                "lr_s2_access_control_key": "old654",
                "lr_s2_authenticated_key": "old321",
            },
            {
                "usb_path": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            {
                "device": "/new",
                "s0_legacy_key": "new123",
                "s2_access_control_key": "new456",
                "s2_authenticated_key": "new789",
                "s2_unauthenticated_key": "new987",
                "lr_s2_access_control_key": "new654",
                "lr_s2_authenticated_key": "new321",
            },
            1,
        ),
    ],
)
async def test_reconfigure_addon_not_installed(
    hass: HomeAssistant,
    client: MagicMock,
    install_addon: AsyncMock,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
    entry_data: dict[str, Any],
    old_addon_options: dict[str, Any],
    form_data: dict[str, Any],
    new_addon_options: dict[str, Any],
    disconnect_calls: int,
) -> None:
    """Test reconfigure flow and add-on not installed on Supervisor."""
    addon_options.update(old_addon_options)
    entry = integration
    data = {**entry.data, **entry_data}
    hass.config_entries.async_update_entry(entry, data=data, unique_id="1234")

    assert entry.data["url"] == "ws://test.org"

    assert client.connect.call_count == 1
    assert client.disconnect.call_count == 0

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "install_addon"

    # Make sure the flow continues when the progress task is done.
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert install_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], form_data
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js", AddonsOptions(config=new_addon_options)
    )
    assert client.disconnect.call_count == disconnect_calls

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    assert start_addon.call_count == 1
    assert start_addon.call_args == call("core_zwave_js")

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data["usb_path"] == new_addon_options.get("device")
    assert entry.data["s0_legacy_key"] == new_addon_options["s0_legacy_key"]
    assert entry.data["use_addon"] is True
    assert entry.data["integration_created_addon"] is True
    assert client.connect.call_count == 2
    assert client.disconnect.call_count == 1


@pytest.mark.parametrize(
    "properties",
    [
        pytest.param({}, id="missing"),
        pytest.param({"homeId": "not-a-number"}, id="malformed"),
        pytest.param({"homeId": None}, id="valueless"),
    ],
)
async def test_zeroconf_invalid_discovery_info(
    hass: HomeAssistant, properties: dict[str, str | None]
) -> None:
    """Test zeroconf discovery with invalid home ID properties."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("127.0.0.1"),
            ip_addresses=[ip_address("127.0.0.1")],
            hostname="mock_hostname",
            name="mock_name",
            port=3000,
            type="_zwave-js-server._tcp.local.",
            properties=properties,
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_discovery_info"


async def test_zeroconf_confirm_already_configured(hass: HomeAssistant) -> None:
    """Test zeroconf confirm aborts if the entry appeared while pending."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("127.0.0.1"),
            ip_addresses=[ip_address("127.0.0.1")],
            hostname="mock_hostname",
            name="mock_name",
            port=3000,
            type="_zwave-js-server._tcp.local.",
            properties={"homeId": "1234"},
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"

    # An entry with the same home ID is configured while the discovery
    # is pending, e.g. via the add-on discovery.
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "integration_created_addon": True,
        },
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # The existing add-on based entry is left untouched.
    assert entry.data == {
        "url": "ws://localhost:3000",
        "use_addon": True,
        "integration_created_addon": True,
    }


async def test_zeroconf(hass: HomeAssistant) -> None:
    """Test zeroconf discovery."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("127.0.0.1"),
            ip_addresses=[ip_address("127.0.0.1")],
            hostname="mock_hostname",
            name="mock_name",
            port=3000,
            type="_zwave-js-server._tcp.local.",
            properties={"homeId": "1234"},
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"

    # Verify discovery notification shows home ID with network location
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    flow = flows[0]
    assert (
        flow["context"]["title_placeholders"]["name"]
        == "Network 0x000004d2 at 127.0.0.1:3000"
    )

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://127.0.0.1:3000",
        "usb_path": None,
        "socket_path": None,
        "s0_legacy_key": None,
        "s2_access_control_key": None,
        "s2_authenticated_key": None,
        "s2_unauthenticated_key": None,
        "lr_s2_access_control_key": None,
        "lr_s2_authenticated_key": None,
        "use_addon": False,
        "integration_created_addon": False,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


async def test_reconfigure_migrate_no_addon(
    hass: HomeAssistant,
    integration: MockConfigEntry,
) -> None:
    """Test migration flow fails when not using add-on."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": False}
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_required"


@pytest.mark.usefixtures("mock_sdk_version")
async def test_reconfigure_migrate_low_sdk_version(
    hass: HomeAssistant,
    integration: MockConfigEntry,
) -> None:
    """Test migration flow fails with too low controller SDK version."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_low_sdk_version"


@pytest.mark.usefixtures("supervisor", "addon_running")
@pytest.mark.parametrize(
    ("form_data", "new_addon_options"),
    [
        ({CONF_USB_PATH: "/test"}, {CONF_ADDON_DEVICE: "/test"}),
        (
            {CONF_SOCKET_PATH: "esphome://1.2.3.4:1234"},
            {CONF_ADDON_SOCKET: "esphome://1.2.3.4:1234"},
        ),
    ],
)
@pytest.mark.usefixtures("backup_nvm", "restore_nvm")
async def test_reconfigure_migrate_with_addon(
    hass: HomeAssistant,
    client: MagicMock,
    device_registry: dr.DeviceRegistry,
    multisensor_6: Node,
    integration: MockConfigEntry,
    restart_addon: AsyncMock,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    get_server_version: AsyncMock,
    form_data: dict[str, Any],
    new_addon_options: dict,
) -> None:
    """Test migration flow with add-on."""
    entry = integration
    assert client.connect.call_count == 1
    assert client.driver.controller.home_id == 3245146787
    assert entry.unique_id == "3245146787"
    hass.config_entries.async_update_entry(
        entry,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )
    addon_options["device"] = "/dev/ttyUSB0"

    controller_node = client.driver.controller.own_node
    controller_device_id = (
        f"{client.driver.controller.home_id}-{controller_node.node_id}"
    )
    controller_device_id_ext = (
        f"{controller_device_id}-{controller_node.manufacturer_id}:"
        f"{controller_node.product_type}:{controller_node.product_id}"
    )

    assert len(device_registry.devices) == 2
    # Verify there's a device entry for the controller.
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, controller_device_id), entry.entry_id
    )
    assert device
    assert device == device_registry.async_get_device_by_identifier(
        (DOMAIN, controller_device_id_ext), entry.entry_id
    )
    assert device.manufacturer == "AEON Labs"
    assert device.model == "ZW090"
    assert device.name == "Z‐Stick Gen5 USB Controller"
    # Verify there's a device entry for the multisensor.
    sensor_device_id = f"{client.driver.controller.home_id}-{multisensor_6.node_id}"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, sensor_device_id), entry.entry_id
    )
    assert device
    assert device.manufacturer == "AEON Labs"
    assert device.model == "ZW100"
    assert device.name == "Multisensor 6"
    # Customize the sensor device name.
    device_registry.async_update_device(
        device.id, name_by_user="Custom Sensor Device Name"
    )

    events = async_capture_events(
        hass, data_entry_flow.EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes") as mock_file:
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1
        assert mock_file.call_count == 1
        assert len(events) == 1
        assert events[0].data["progress"] == 0.5
        events.clear()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "choose_serial_port"

    _set_home_id(get_server_version, 5678)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], form_data
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    assert set_addon_options.call_args == call(
        "core_zwave_js", AddonsOptions(config=new_addon_options)
    )

    # Simulate the new connected controller hardware labels.
    # This will cause a new device entry to be created
    # when the config entry is loaded before restoring NVM.
    controller_node = client.driver.controller.own_node
    controller_node.data["manufacturerId"] = 999
    controller_node.data["productId"] = 999
    controller_node.device_config.data["description"] = "New Device Name"
    controller_node.device_config.data["label"] = "New Device Model"
    controller_node.device_config.data["manufacturer"] = "New Device Manufacturer"
    client.driver.controller.data["homeId"] = 5678

    await hass.async_block_till_done()

    assert restart_addon.call_args == call("core_zwave_js")

    # Ensure add-on running would migrate the old settings back into the config entry
    with patch("homeassistant.components.zwave_js.async_ensure_addon_running"):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

        assert entry.unique_id == "3245146787"

        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "restore_nvm"
        assert client.connect.call_count == 2

        await hass.async_block_till_done()
    assert client.connect.call_count == 3
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert client.driver.controller.async_restore_nvm.call_count == 1
    assert len(events) == 2
    assert events[0].data["progress"] == 0.25
    assert events[1].data["progress"] == 0.75

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_successful"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data[CONF_USB_PATH] == new_addon_options.get(CONF_ADDON_DEVICE)
    assert entry.data[CONF_SOCKET_PATH] == new_addon_options.get(CONF_ADDON_SOCKET)
    assert entry.data["use_addon"] is True
    assert entry.unique_id == "3245146787"

    assert len(device_registry.devices) == 2
    controller_device_id_ext = (
        f"{controller_device_id}-{controller_node.manufacturer_id}:"
        f"{controller_node.product_type}:{controller_node.product_id}"
    )
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, controller_device_id_ext), entry.entry_id
    )
    assert device
    assert device.manufacturer == "New Device Manufacturer"
    assert device.model == "New Device Model"
    assert device.name == "New Device Name"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, sensor_device_id), entry.entry_id
    )
    assert device
    assert device.manufacturer == "AEON Labs"
    assert device.model == "ZW100"
    assert device.name == "Multisensor 6"
    assert device.name_by_user == "Custom Sensor Device Name"
    assert client.driver.controller.home_id == 3245146787


@pytest.mark.usefixtures("supervisor", "addon_running", "backup_nvm")
async def test_reconfigure_migrate_restore_driver_ready_timeout(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    restart_addon: AsyncMock,
    set_addon_options: AsyncMock,
) -> None:
    """Test migration flow with driver ready timeout after nvm restore."""
    entry = integration
    assert client.connect.call_count == 1
    assert client.driver.controller.home_id == 3245146787
    assert entry.unique_id == "3245146787"
    hass.config_entries.async_update_entry(
        entry,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )

    async def mock_restart_addon(addon_slug: str) -> None:
        client.driver.controller.data["homeId"] = 1234

    restart_addon.side_effect = mock_restart_addon

    async def mock_restore_nvm(data: bytes, options: dict[str, bool] | None = None):
        client.driver.controller.emit(
            "nvm convert progress",
            {"event": "nvm convert progress", "bytesRead": 100, "total": 200},
        )
        await asyncio.sleep(0)
        client.driver.controller.emit(
            "nvm restore progress",
            {"event": "nvm restore progress", "bytesWritten": 100, "total": 200},
        )
        client.driver.controller.data["homeId"] = 3245146787

    client.driver.controller.async_restore_nvm = AsyncMock(side_effect=mock_restore_nvm)

    events = async_capture_events(
        hass, data_entry_flow.EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes") as mock_file:
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1
        assert mock_file.call_count == 1
        assert len(events) == 1
        assert events[0].data["progress"] == 0.5
        events.clear()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "choose_serial_port"
    data_schema = result["data_schema"]
    assert data_schema is not None
    assert data_schema.schema[CONF_USB_PATH]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_USB_PATH: "/test",
        },
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    assert set_addon_options.call_args == call(
        "core_zwave_js", AddonsOptions(config={"device": "/test"})
    )

    await hass.async_block_till_done()

    assert restart_addon.call_args == call("core_zwave_js")

    with patch(
        ("homeassistant.components.zwave_js.helpers.DRIVER_READY_EVENT_TIMEOUT"),
        new=0,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "restore_nvm"
        assert client.connect.call_count == 2

        await hass.async_block_till_done()
        assert client.connect.call_count == 3
        assert entry.state is config_entries.ConfigEntryState.LOADED
        assert client.driver.controller.async_restore_nvm.call_count == 1
        assert len(events) == 2
        assert events[0].data["progress"] == 0.25
        assert events[1].data["progress"] == 0.75

        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_successful"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data["usb_path"] == "/test"
    assert entry.data["socket_path"] is None
    assert entry.data["use_addon"] is True
    assert entry.unique_id == "3245146787"


async def test_reconfigure_migrate_backup_failure(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    client: MagicMock,
) -> None:
    """Test backup failure."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    client.driver.controller.async_backup_nvm_raw = AsyncMock(
        side_effect=FailedCommand("test_error", "unknown_error")
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "backup_failed"


@pytest.mark.usefixtures("backup_nvm")
async def test_reconfigure_migrate_backup_file_failure(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    client: MagicMock,
) -> None:
    """Test backup file failure."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes", side_effect=OSError("test_error")):
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "backup_failed"


@pytest.mark.usefixtures("supervisor", "addon_running", "backup_nvm")
async def test_reconfigure_migrate_start_addon_failure(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    restart_addon: AsyncMock,
    set_addon_options: AsyncMock,
) -> None:
    """Test add-on start failure during migration."""
    restart_addon.side_effect = SupervisorError("Boom!")
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes") as mock_file:
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1
        assert mock_file.call_count == 1

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "choose_serial_port"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_USB_PATH: "/test",
        },
    )

    assert set_addon_options.call_count == 1
    assert set_addon_options.call_args == call(
        "core_zwave_js", AddonsOptions(config={"device": "/test"})
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_start_failed"


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "restart_addon", "backup_nvm", "restore_nvm"
)
async def test_reconfigure_migrate_connect_failure(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    set_addon_options: AsyncMock,
) -> None:
    """Test the restore step can be retried after a connect failure."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "use_addon": True}
    )

    connect_side_effect = client.connect.side_effect
    client.connect.side_effect = ConnectionFailed("test_error")

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes"):
        await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "choose_serial_port"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_USB_PATH: "/test",
        },
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "restore_failed"
    assert client.driver.controller.async_restore_nvm.call_count == 0

    client.connect.side_effect = connect_side_effect

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"

    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_successful"
    assert entry.unique_id == "3245146787"


@pytest.mark.usefixtures("supervisor", "addon_running", "restart_addon", "backup_nvm")
async def test_reconfigure_migrate_restore_failure(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    set_addon_options: AsyncMock,
) -> None:
    """Test restore failure."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    client.driver.controller.async_restore_nvm = AsyncMock(
        side_effect=FailedCommand("test_error", "unknown_error")
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes") as mock_file:
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1
        assert mock_file.call_count == 1

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "choose_serial_port"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_USB_PATH: "/test",
        },
    )

    assert set_addon_options.call_count == 1
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"

    await hass.async_block_till_done()

    assert client.driver.controller.async_restore_nvm.call_count == 1

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "restore_failed"
    description_placeholders = result["description_placeholders"]
    assert description_placeholders is not None
    assert description_placeholders["file_path"]
    assert description_placeholders["file_url"]
    assert description_placeholders["file_name"]

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"

    await hass.async_block_till_done()

    assert client.driver.controller.async_restore_nvm.call_count == 2

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "restore_failed"

    hass.config_entries.flow.async_abort(result["flow_id"])

    assert len(hass.config_entries.flow.async_progress()) == 0


async def test_get_driver_failure_intent_migrate(
    hass: HomeAssistant,
    integration: MockConfigEntry,
) -> None:
    """Test get driver failure in intent migrate step."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    await hass.config_entries.async_unload(entry.entry_id)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "config_entry_not_loaded"


@pytest.mark.usefixtures("backup_nvm")
async def test_choose_serial_port_usb_ports_failure(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    client: MagicMock,
) -> None:
    """Test choose serial port usb ports failure."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes") as mock_file:
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1
        assert mock_file.call_count == 1

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    with (
        patch(
            "homeassistant.components.zwave_js.config_flow.async_get_usb_ports",
            side_effect=OSError("test_error"),
        ),
        patch("homeassistant.components.zwave_js.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "usb_ports_failed"

        # The aborted flow reloads the config entry it unloaded.
        await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.LOADED


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_migrate_flow_abandoned_reloads_entry(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    client: MagicMock,
) -> None:
    """Test an abandoned migration flow reloads the unloaded entry."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    async def mock_backup_nvm_raw():
        await asyncio.sleep(0)
        return b"test_nvm_data"

    client.driver.controller.async_backup_nvm_raw = AsyncMock(
        side_effect=mock_backup_nvm_raw
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes"):
        await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    # The user closes the migration dialog instead of continuing.
    with patch(
        "homeassistant.components.zwave_js.async_setup_entry", return_value=None
    ):
        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.LOADED


@pytest.mark.usefixtures("supervisor", "addon_running")
async def test_create_entry_spares_migration_flow(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    client: MagicMock,
) -> None:
    """Test entry creation does not abort a migration flow in progress."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="4321", data={**entry.data, "use_addon": True}
    )

    async def mock_backup_nvm_raw():
        await asyncio.sleep(0)
        return b"test_nvm_data"

    client.driver.controller.async_backup_nvm_raw = AsyncMock(
        side_effect=mock_backup_nvm_raw
    )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes"):
        await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    migration_flow_id = result["flow_id"]

    # A manual flow for a different server creates an entry meanwhile.
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_custom"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": False}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"

    with (
        patch("homeassistant.components.zwave_js.async_setup", return_value=True),
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "ws://localhost:3000"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "1234"

    # The migration flow is still in progress.
    assert any(
        flow["flow_id"] == migration_flow_id
        for flow in hass.config_entries.flow.async_progress()
    )
    hass.config_entries.flow.async_abort(migration_flow_id)
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("supervisor", "addon_running", "restart_addon")
async def test_reconfigure_abandoned_restores_addon_config(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
) -> None:
    """Test an abandoned flow restores the add-on config it changed."""
    addon_options.update(
        {"device": "/test", "network_key": "legacy", "s0_legacy_key": "old123"}
    )
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/new",
            "s0_legacy_key": "old123",
        },
    )

    assert set_addon_options.call_count == 1
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    # The user closes the dialog instead of waiting for the restart.
    with patch(
        "homeassistant.components.zwave_js.async_setup_entry", return_value=None
    ):
        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()

    # The add-on config the flow changed is restored, without the legacy
    # network key, before the reload recovers the entry.
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(config={"device": "/test", "s0_legacy_key": "old123"}),
    )
    assert entry.state is config_entries.ConfigEntryState.LOADED


@pytest.mark.usefixtures("supervisor", "addon_running", "restart_addon")
async def test_reconfigure_abandoned_after_entry_removed_restores_addon_config(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a flow abandoned after its entry is removed still restores the add-on config."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/new",
            "s0_legacy_key": "old123",
        },
    )

    assert set_addon_options.call_count == 1
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.config_entries.async_remove(entry.entry_id)

    # The flow is starting the app, so removing the entry doesn't abort it
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(config={"device": "/test", "s0_legacy_key": "old123"}),
    )
    assert "UnknownEntry" not in caplog.text


@pytest.mark.usefixtures("supervisor", "addon_running", "restart_addon")
async def test_reconfigure_abandoned_restore_failure_keeps_unloaded(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
) -> None:
    """Test the entry stays unloaded if restoring the add-on config fails."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    entry = integration
    hass.config_entries.async_update_entry(
        entry, unique_id="1234", data={**entry.data, "use_addon": True}
    )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": "/new",
            "s0_legacy_key": "old123",
        },
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    # Restoring the original add-on options fails on the cleanup path.
    set_addon_options.side_effect = SupervisorError("Boom")

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()

    # The entry is left unloaded instead of adopting the unconfirmed options.
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("supervisor", "addon_running", "restart_addon", "backup_nvm")
async def test_migrate_flow_abandoned_after_commit_keeps_new_config(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    set_addon_options: AsyncMock,
    get_server_version: AsyncMock,
) -> None:
    """Test abandoning after the migration commit doesn't revert the add-on."""
    entry = integration
    hass.config_entries.async_update_entry(
        entry,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/old",
        },
    )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    with patch("pathlib.Path.write_bytes"):
        await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "choose_serial_port"

    _set_home_id(get_server_version, 5678)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USB_PATH: "/new"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    set_addon_options.reset_mock()

    # The migration commits the entry to the new adapter and starts the
    # restore, then the user closes the dialog.
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"
    assert entry.data[CONF_USB_PATH] == "/new"

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()

    # The entry stays on the new adapter and the add-on config is not
    # reverted to the old one.
    assert entry.data[CONF_USB_PATH] == "/new"
    for mock_call in set_addon_options.call_args_list:
        assert mock_call.args[1].config.get(CONF_ADDON_DEVICE) != "/old"


@pytest.mark.usefixtures("supervisor", "addon_installed")
async def test_configure_addon_usb_ports_failure(
    hass: HomeAssistant,
    integration: MockConfigEntry,
) -> None:
    """Test configure addon usb ports failure."""
    entry = integration
    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "on_supervisor_reconfigure"

    with patch(
        "homeassistant.components.zwave_js.config_flow.async_get_usb_ports",
        side_effect=OSError("test_error"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"use_addon": True}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "usb_ports_failed"


async def test_get_usb_ports_filtering(hass: HomeAssistant) -> None:
    """Test get_usb_ports filters out 'n/a' when others exist."""
    mock_ports = [
        USBDevice(
            device="/dev/ttyUSB0",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="n/a",
        ),
        USBDevice(
            device="/dev/ttyUSB1",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="Device A",
        ),
        USBDevice(
            device="/dev/ttyUSB2",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="N/A",
        ),
        USBDevice(
            device="/dev/ttyUSB3",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="Device B",
        ),
    ]

    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.async_scan_serial_ports",
        return_value=mock_ports,
    ):
        result = await async_get_usb_ports(hass)

        descriptions = list(result.values())

        # Verify that only non-"n/a" descriptions are returned
        assert descriptions == [
            "Device A - /dev/ttyUSB1, s/n: n/a - 1234:5678",
            "Device B - /dev/ttyUSB3, s/n: n/a - 1234:5678",
        ]


async def test_get_usb_ports_all_na(hass: HomeAssistant) -> None:
    """Test get_usb_ports returns all when only 'n/a' descriptions."""
    mock_ports = [
        USBDevice(
            device="/dev/ttyUSB0",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="n/a",
        ),
        USBDevice(
            device="/dev/ttyUSB1",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="N/A",
        ),
        USBDevice(
            device="/dev/ttyUSB2",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="n/a",
        ),
    ]

    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.async_scan_serial_ports",
        return_value=mock_ports,
    ):
        result = await async_get_usb_ports(hass)

        descriptions = list(result.values())

        # Verify that all ports are returned since they all have "n/a" descriptions
        assert len(descriptions) == 3
        # Verify that all descriptions contain "n/a" (case-insensitive)
        assert all("n/a" in desc.lower() for desc in descriptions)
        # Verify that all expected device paths are present
        device_paths = [desc.split(" - ")[1].split(",")[0] for desc in descriptions]
        assert "/dev/ttyUSB0" in device_paths
        assert "/dev/ttyUSB1" in device_paths
        assert "/dev/ttyUSB2" in device_paths


async def test_get_usb_ports_skips_serial_proxy(hass: HomeAssistant) -> None:
    """Test get_usb_ports leaves out ESPHome serial proxy ports."""
    mock_ports = [
        USBDevice(
            device="/dev/ttyUSB0",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="Device A",
        ),
        SerialDevice(
            device="esphome-hass://esphome/abc123?port_name=uart",
            serial_number=None,
            manufacturer=None,
            description="uart",
        ),
        USBDevice(
            device="esphome-hass://esphome/abc123?port_udev_id=usb-test_zwave-if00",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="Device B",
        ),
    ]

    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.async_scan_serial_ports",
        return_value=mock_ports,
    ):
        result = await async_get_usb_ports(hass)

    assert list(result) == ["/dev/ttyUSB0"]


async def test_get_usb_ports_mixed_case_filtering(hass: HomeAssistant) -> None:
    """Test get_usb_ports filters 'n/a' case-insensitively."""
    mock_ports = [
        USBDevice(
            device="/dev/ttyUSB0",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="n/a",
        ),
        USBDevice(
            device="/dev/ttyUSB1",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="Device A",
        ),
        USBDevice(
            device="/dev/ttyUSB2",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="N/A",
        ),
        USBDevice(
            device="/dev/ttyUSB3",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="n/A",
        ),
        USBDevice(
            device="/dev/ttyUSB4",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="Device B",
        ),
    ]

    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.async_scan_serial_ports",
        return_value=mock_ports,
    ):
        result = await async_get_usb_ports(hass)

        descriptions = list(result.values())

        # Verify only non-"n/a" descriptions are returned
        # (case-insensitive filtering)
        assert descriptions == [
            "Device A - /dev/ttyUSB1, s/n: n/a - 1234:5678",
            "Device B - /dev/ttyUSB4, s/n: n/a - 1234:5678",
        ]


async def test_get_usb_ports_empty_list(hass: HomeAssistant) -> None:
    """Test that get_usb_ports handles empty port list."""
    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.async_scan_serial_ports",
        return_value=[],
    ):
        result = await async_get_usb_ports(hass)

        # Verify that empty dict is returned
        assert result == {}


async def test_get_usb_ports_single_na_port(hass: HomeAssistant) -> None:
    """Test get_usb_ports returns single 'n/a' port when alone."""
    mock_ports = [
        USBDevice(
            device="/dev/ttyUSB0",
            vid="1234",
            pid="5678",
            serial_number=None,
            manufacturer=None,
            description="n/a",
        ),
    ]

    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.async_scan_serial_ports",
        return_value=mock_ports,
    ):
        result = await async_get_usb_ports(hass)

        descriptions = list(result.values())

        # Verify that the single "n/a" port is returned
        assert descriptions == [
            "n/a - /dev/ttyUSB0, s/n: n/a - 1234:5678",
        ]


async def test_get_usb_ports_single_valid_port(hass: HomeAssistant) -> None:
    """Test that get_usb_ports returns single valid port."""
    mock_ports = [
        SerialDevice(
            device="/dev/ttyUSB0",
            serial_number=None,
            manufacturer=None,
            description="Device A",
        ),
    ]

    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.async_scan_serial_ports",
        return_value=mock_ports,
    ):
        result = await async_get_usb_ports(hass)

        descriptions = list(result.values())

        # Verify that the single valid port is returned
        assert descriptions == [
            "Device A - /dev/ttyUSB0, s/n: n/a",
        ]


async def test_get_usb_ports_ignored_devices(hass: HomeAssistant) -> None:
    """Test that get_usb_ports filters out ignored non-Z-Wave devices."""
    mock_ports = [
        # ZBT-2, should be filtered
        USBDevice(
            device="/dev/ttyUSB0",
            vid="10C4",
            pid="EA60",
            serial_number=None,
            manufacturer="Nabu Casa",
            description="ZBT-2",
        ),
        # SkyConnect, should be filtered
        USBDevice(
            device="/dev/ttyUSB1",
            vid="10C4",
            pid="EA60",
            serial_number=None,
            manufacturer="Nabu Casa",
            description="SkyConnect v1.0",
        ),
        # ZBT-1, should be filtered
        USBDevice(
            device="/dev/ttyUSB2",
            vid="10C4",
            pid="EA60",
            serial_number=None,
            manufacturer="Nabu Casa",
            description="Home Assistant Connect ZBT-1",
        ),
        # ZWA-2, should be shown
        USBDevice(
            device="/dev/ttyUSB3",
            vid="10C4",
            pid="EA60",
            serial_number=None,
            manufacturer="Nabu Casa",
            description="ZWA-2",
        ),
        # unknown device with manufacturer/description, should be shown
        USBDevice(
            device="/dev/ttyUSB4",
            vid="10C4",
            pid="EA60",
            serial_number=None,
            manufacturer="Another Manufacturer",
            description="Z-Wave USB Adapter",
        ),
        # unknown device with no manufacturer/description, should be shown
        USBDevice(
            device="/dev/ttyUSB5",
            vid="10C4",
            pid="EA60",
            serial_number=None,
            manufacturer=None,
            description=None,
        ),
    ]

    with patch(
        "homeassistant.components.zwave_js.config_flow.usb.async_scan_serial_ports",
        return_value=mock_ports,
    ):
        result = await async_get_usb_ports(hass)
        descriptions = list(result.values())

        assert descriptions == [
            "ZWA-2 - /dev/ttyUSB3, s/n: n/a - Nabu Casa - 10C4:EA60",
            "Z-Wave USB Adapter - /dev/ttyUSB4, s/n: n/a"
            " - Another Manufacturer - 10C4:EA60",
            "/dev/ttyUSB5, s/n: n/a - 10C4:EA60",
        ]


@pytest.mark.usefixtures("supervisor", "addon_info")
async def test_intent_recommended_user(
    hass: HomeAssistant,
    install_addon: AsyncMock,
    start_addon: AsyncMock,
    set_addon_options: AsyncMock,
) -> None:
    """Test the intent_recommended step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_recommended"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "install_addon"

    # Make sure the flow continues when the progress task is done.
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert install_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"
    data_schema = result["data_schema"]
    assert data_schema is not None
    assert len(data_schema.schema) == 2
    assert data_schema.schema.get(CONF_USB_PATH) is not None
    assert data_schema.schema.get(CONF_SOCKET_PATH) is not None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_USB_PATH: "/test",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                CONF_ADDON_DEVICE: "/test",
                CONF_ADDON_S0_LEGACY_KEY: "",
                CONF_ADDON_S2_ACCESS_CONTROL_KEY: "",
                CONF_ADDON_S2_AUTHENTICATED_KEY: "",
                CONF_ADDON_S2_UNAUTHENTICATED_KEY: "",
                CONF_ADDON_LR_S2_ACCESS_CONTROL_KEY: "",
                CONF_ADDON_LR_S2_AUTHENTICATED_KEY: "",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": "/test",
        "socket_path": None,
        "s0_legacy_key": "",
        "s2_access_control_key": "",
        "s2_authenticated_key": "",
        "s2_unauthenticated_key": "",
        "lr_s2_access_control_key": "",
        "lr_s2_authenticated_key": "",
        "use_addon": True,
        "integration_created_addon": True,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_installed")
async def test_intent_recommended_preserves_existing_keys(
    hass: HomeAssistant,
    addon_options: dict[str, Any],
    start_addon: AsyncMock,
    set_addon_options: AsyncMock,
) -> None:
    """Test recommended installation keeps existing add-on security keys."""
    addon_options.update(
        {
            CONF_ADDON_S0_LEGACY_KEY: "old123",
            CONF_ADDON_S2_ACCESS_CONTROL_KEY: "old456",
            CONF_ADDON_S2_AUTHENTICATED_KEY: "old789",
            CONF_ADDON_S2_UNAUTHENTICATED_KEY: "old987",
            CONF_ADDON_LR_S2_ACCESS_CONTROL_KEY: "old654",
            CONF_ADDON_LR_S2_AUTHENTICATED_KEY: "old321",
        }
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_recommended"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_addon_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_USB_PATH: "/test",
        },
    )

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                CONF_ADDON_DEVICE: "/test",
                CONF_ADDON_S0_LEGACY_KEY: "old123",
                CONF_ADDON_S2_ACCESS_CONTROL_KEY: "old456",
                CONF_ADDON_S2_AUTHENTICATED_KEY: "old789",
                CONF_ADDON_S2_UNAUTHENTICATED_KEY: "old987",
                CONF_ADDON_LR_S2_ACCESS_CONTROL_KEY: "old654",
                CONF_ADDON_LR_S2_AUTHENTICATED_KEY: "old321",
            }
        ),
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    with (
        patch("homeassistant.components.zwave_js.async_setup", return_value=True),
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ),
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": "/test",
        "socket_path": None,
        "s0_legacy_key": "old123",
        "s2_access_control_key": "old456",
        "s2_authenticated_key": "old789",
        "s2_unauthenticated_key": "old987",
        "lr_s2_access_control_key": "old654",
        "lr_s2_authenticated_key": "old321",
        "use_addon": True,
        "integration_created_addon": False,
    }
    assert result["result"].unique_id == "1234"


@pytest.mark.usefixtures("supervisor", "addon_info")
@pytest.mark.parametrize(
    ("usb_discovery_info", "device", "discovery_name"),
    [
        (
            USB_DISCOVERY_INFO,
            USB_DISCOVERY_INFO.device,
            "zwave radio",
        ),
        (
            UsbServiceInfo(
                device="/dev/zwa2",
                pid="303A",
                vid="4001",
                serial_number="1234",
                description="ZWA-2 - Nabu Casa ZWA-2",
                manufacturer="Nabu Casa",
            ),
            "/dev/zwa2",
            "Home Assistant Connect ZWA-2",
        ),
    ],
)
async def test_recommended_usb_discovery(
    hass: HomeAssistant,
    install_addon: AsyncMock,
    mock_usb_serial_by_id: MagicMock,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
    usb_discovery_info: UsbServiceInfo,
    device: str,
    discovery_name: str,
) -> None:
    """Test usb discovery success path."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USB},
        data=usb_discovery_info,
    )

    assert mock_usb_serial_by_id.call_count == 1
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"
    assert result["menu_options"] == ["intent_recommended", "intent_custom"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_recommended"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "install_addon"

    # Make sure the flow continues when the progress task is done.
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert install_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": device,
                "s0_legacy_key": "",
                "s2_access_control_key": "",
                "s2_authenticated_key": "",
                "s2_unauthenticated_key": "",
                "lr_s2_access_control_key": "",
                "lr_s2_authenticated_key": "",
            }
        ),
    )

    with (
        patch(
            "homeassistant.components.zwave_js.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.zwave_js.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert start_addon.call_args == call("core_zwave_js")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {
        "url": "ws://host1:3001",
        "usb_path": device,
        "socket_path": None,
        "s0_legacy_key": "",
        "s2_access_control_key": "",
        "s2_authenticated_key": "",
        "s2_unauthenticated_key": "",
        "lr_s2_access_control_key": "",
        "lr_s2_authenticated_key": "",
        "use_addon": True,
        "integration_created_addon": True,
    }
    assert result["result"].unique_id == "1234"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("supervisor", "addon_installed", "addon_info", "unload_entry")
async def test_addon_rf_region_new_network(
    hass: HomeAssistant,
    setup_entry: AsyncMock,
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test RF region selection for new network when country is None."""
    device = "/test"
    hass.config.country = None

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_recommended"}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": device,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "rf_region"

    # Check that all expected RF regions are available

    data_schema = result["data_schema"]
    assert data_schema is not None
    schema = data_schema.schema
    rf_region_field = schema["rf_region"]
    selector_options = rf_region_field.config["options"]

    expected_regions = [
        "Australia/New Zealand",
        "China",
        "Europe",
        "Hong Kong",
        "India",
        "Israel",
        "Japan",
        "Korea",
        "Russia",
        "USA",
    ]

    assert selector_options == expected_regions

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"rf_region": "Europe"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    # Verify RF region was set in addon config
    assert set_addon_options.call_count == 1
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": device,
                "s0_legacy_key": "",
                "s2_access_control_key": "",
                "s2_authenticated_key": "",
                "s2_unauthenticated_key": "",
                "lr_s2_access_control_key": "",
                "lr_s2_authenticated_key": "",
                "rf_region": "Europe",
            }
        ),
    )

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "1234"
    assert start_addon.call_count == 1
    assert start_addon.call_args == call("core_zwave_js")
    assert setup_entry.call_count == 1

    # avoid unload entry in teardown
    entry = result["result"]
    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("supervisor", "addon_running", "backup_nvm", "restore_nvm")
async def test_addon_rf_region_migrate_network(
    hass: HomeAssistant,
    client: MagicMock,
    integration: MockConfigEntry,
    restart_addon: AsyncMock,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    get_server_version: AsyncMock,
) -> None:
    """Test migration flow with add-on."""
    hass.config.country = None
    entry = integration
    assert client.connect.call_count == 1
    assert client.driver.controller.home_id == 3245146787
    assert entry.unique_id == "3245146787"
    hass.config_entries.async_update_entry(
        entry,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )
    addon_options["device"] = "/dev/ttyUSB0"

    events = async_capture_events(
        hass, data_entry_flow.EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE
    )

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_migrate"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes") as mock_file:
        await hass.async_block_till_done()
        assert client.driver.controller.async_backup_nvm_raw.call_count == 1
        assert mock_file.call_count == 1
        assert len(events) == 1
        assert events[0].data["progress"] == 0.5
        events.clear()

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "choose_serial_port"
    data_schema = result["data_schema"]
    assert data_schema is not None
    assert data_schema.schema[CONF_USB_PATH]
    # Ensure the old usb path is not in the list of options
    with pytest.raises(InInvalid):
        data_schema.schema[CONF_USB_PATH](addon_options["device"])

    _set_home_id(get_server_version, 5678)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_USB_PATH: "/test",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "rf_region"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"rf_region": "Europe"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": "/test",
                "rf_region": "Europe",
            }
        ),
    )

    await hass.async_block_till_done()

    assert restart_addon.call_args == call("core_zwave_js")

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert entry.unique_id == "3245146787"

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"
    assert client.connect.call_count == 2

    await hass.async_block_till_done()
    assert client.connect.call_count == 3
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert client.driver.controller.async_restore_nvm.call_count == 1
    assert len(events) == 2
    assert events[0].data["progress"] == 0.25
    assert events[1].data["progress"] == 0.75

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_successful"
    assert entry.data["url"] == "ws://host1:3001"
    assert entry.data["usb_path"] == "/test"
    assert entry.data["socket_path"] is None
    assert entry.data["use_addon"] is True
    assert entry.unique_id == "3245146787"
    assert client.driver.controller.home_id == 3245146787


@pytest.mark.usefixtures("supervisor", "addon_installed", "unload_entry")
@pytest.mark.parametrize(("country", "rf_region"), [("US", "Automatic"), (None, "USA")])
async def test_addon_skip_rf_region(
    hass: HomeAssistant,
    setup_entry: AsyncMock,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
    country: str | None,
    rf_region: str,
) -> None:
    """Test RF region selection is skipped if not needed."""
    device = "/test"
    addon_options["rf_region"] = rf_region
    hass.config.country = country

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "installation_type"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_recommended"}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "usb_path": device,
        },
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    # Verify RF region was set in addon config
    assert set_addon_options.call_count == 1
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(
            config={
                "device": device,
                "s0_legacy_key": "",
                "s2_access_control_key": "",
                "s2_authenticated_key": "",
                "s2_unauthenticated_key": "",
                "lr_s2_access_control_key": "",
                "lr_s2_authenticated_key": "",
                "rf_region": rf_region,
            }
        ),
    )

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "1234"
    assert start_addon.call_count == 1
    assert start_addon.call_args == call("core_zwave_js")
    assert setup_entry.call_count == 1

    # avoid unload entry in teardown
    entry = result["result"]
    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures(
    "supervisor", "addon_not_installed", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_after_removing_entry_without_app(
    hass: HomeAssistant,
) -> None:
    """Test a connected adapter is discovered when an entry without the app is removed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3000"},
        title=TITLE,
        unique_id="1234",
        state=config_entries.ConfigEntryState.SETUP_RETRY,
    )
    entry.add_to_hass(hass)

    await _async_usb_discovery(hass)

    # The discovery aborts because the entry doesn't use the app
    assert _usb_flows(hass) == []

    await hass.config_entries.async_remove(entry.entry_id)
    await _async_wait_for_discovery_flows(hass)

    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "installation_type"
    assert flows[0]["context"]["title_placeholders"] == {
        "name": "Home Assistant Connect ZWA-2"
    }


@pytest.mark.usefixtures(
    "supervisor", "addon_installed", "force_usb_polling_watcher", "zwa2_connected"
)
@pytest.mark.parametrize(
    (
        "integration_created_addon",
        "stop_addon_calls",
        "stop_addon_side_effect",
        "create_backup_side_effect",
        "uninstall_addon_side_effect",
    ),
    [
        pytest.param(False, 0, None, None, None, id="app_not_created"),
        pytest.param(True, 1, None, None, None, id="app_removed"),
        pytest.param(True, 1, SupervisorError(), None, None, id="stop_app_failure"),
        pytest.param(True, 1, RuntimeError(), None, None, id="stop_app_crash"),
        pytest.param(True, 1, None, SupervisorError(), None, id="backup_failure"),
        pytest.param(
            True, 1, None, None, SupervisorError(), id="uninstall_app_failure"
        ),
    ],
)
async def test_usb_rediscovery_after_removing_entry_with_app(
    hass: HomeAssistant,
    stop_addon: AsyncMock,
    create_backup: AsyncMock,
    uninstall_addon: AsyncMock,
    integration_created_addon: bool,
    stop_addon_calls: int,
    stop_addon_side_effect: Exception | None,
    create_backup_side_effect: Exception | None,
    uninstall_addon_side_effect: Exception | None,
) -> None:
    """Test a migration prompt is replaced when its entry is removed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
            "integration_created_addon": integration_created_addon,
        },
        title=TITLE,
        unique_id="3245146787",
    )
    entry.add_to_hass(hass)

    await _async_usb_discovery(hass)

    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "confirm_usb_migration"
    stale_flow_id = flows[0]["flow_id"]

    stop_addon.side_effect = stop_addon_side_effect
    create_backup.side_effect = create_backup_side_effect
    uninstall_addon.side_effect = uninstall_addon_side_effect

    await hass.config_entries.async_remove(entry.entry_id)
    await _async_wait_for_discovery_flows(hass)

    assert stop_addon.call_count == stop_addon_calls
    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["flow_id"] != stale_flow_id
    assert flows[0]["step_id"] == "installation_type"


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
async def test_usb_rediscovery_binds_prompt_to_remaining_entry(
    hass: HomeAssistant,
    integration: MockConfigEntry,
) -> None:
    """Test a migration prompt is bound to the remaining entry after a removal."""
    removed_entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3001", "use_addon": True},
        title=TITLE,
        unique_id="1111",
    )
    removed_entry.add_to_hass(hass)

    await _async_usb_discovery(hass)

    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "confirm_usb_migration"
    stale_flow_id = flows[0]["flow_id"]

    hass.config_entries.async_update_entry(
        integration,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )

    await hass.config_entries.async_remove(removed_entry.entry_id)
    await _async_wait_for_discovery_flows(hass)

    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["flow_id"] != stale_flow_id
    assert flows[0]["step_id"] == "confirm_usb_migration"

    # The new prompt can be submitted against the remaining, loaded entry
    result = await hass.config_entries.flow.async_configure(flows[0]["flow_id"], {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes"):
        await hass.async_block_till_done()


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_remaining_entry_without_app(
    hass: HomeAssistant,
) -> None:
    """Test no migration prompt remains when the remaining entry doesn't use the app."""
    removed_entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3001", "use_addon": True},
        title=TITLE,
        unique_id="1111",
    )
    removed_entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3000"},
        title=TITLE,
        unique_id="2222",
    ).add_to_hass(hass)

    await _async_usb_discovery(hass)

    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "confirm_usb_migration"

    await hass.config_entries.async_remove(removed_entry.entry_id)
    await _async_wait_for_discovery_flows(hass)

    # The rediscovery aborts because the remaining entry doesn't use the app
    assert _usb_flows(hass) == []


async def _async_migrate_until_unplug(
    hass: HomeAssistant, entry: MockConfigEntry
) -> str:
    """Start a USB migration of the entry and return it at the unplug form."""
    hass.config_entries.async_update_entry(
        entry,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )
    await _async_usb_discovery(hass)

    flows = _usb_flows(hass)
    assert len(flows) == 1
    flow_id = flows[0]["flow_id"]
    result = await hass.config_entries.flow.async_configure(flow_id, {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "backup_nvm"

    with patch("pathlib.Path.write_bytes"):
        await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "instruct_unplug"
    return flow_id


def _assert_rediscovered(hass: HomeAssistant, removed_flow_id: str) -> None:
    """Assert the adapter is offered again by a new USB discovery flow."""
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["flow_id"] != removed_flow_id
    assert flows[0]["context"]["source"] == config_entries.SOURCE_USB
    assert flows[0]["step_id"] == "installation_type"


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
async def test_usb_rediscovery_aborts_idle_migration(
    hass: HomeAssistant,
    integration: MockConfigEntry,
) -> None:
    """Test a started USB migration waiting for the user is aborted with its entry."""
    flow_id = await _async_migrate_until_unplug(hass, integration)

    await hass.config_entries.async_remove(integration.entry_id)
    await _async_wait_for_discovery_flows(hass)

    _assert_rediscovered(hass, flow_id)


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_aborts_initializing_migration(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_info: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a USB migration prompt still in its first step is aborted with its entry."""
    hass.config_entries.async_update_entry(
        integration, data={**integration.data, "use_addon": True}
    )
    info = addon_info.return_value

    async def slow_lookup(addon: str) -> InstalledAddonComplete:
        await asyncio.sleep(0)
        return info

    async def remove_entry_during_lookup(addon: str) -> InstalledAddonComplete:
        # The rediscovered flow's lookup ends after the aborted flow's step
        addon_info.side_effect = slow_lookup
        await hass.config_entries.async_remove(integration.entry_id)
        return info

    addon_info.side_effect = remove_entry_during_lookup
    await _async_usb_discovery(hass)
    await _async_wait_for_discovery_flows(hass)

    # Only the flow of the rediscovery remains
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "installation_type"
    assert "Error" not in caplog.text


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
async def test_usb_rediscovery_after_migration_writing_app_config_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a migration writing the app config aborts after the write when its entry is removed."""
    addon_options["device"] = "/dev/ttyUSB0"
    flow_id = await _async_migrate_until_unplug(hass, integration)
    written_devices: list[str] = []
    mock_set_addon_options = set_addon_options.side_effect

    async def write_options(addon_slug: str, options: AddonsOptions) -> None:
        # The Supervisor API call takes a moment
        await asyncio.sleep(0)
        written_devices.append(options.config["device"])
        await mock_set_addon_options(addon_slug, options)

    async def remove_entry_during_write(
        addon_slug: str, options: AddonsOptions
    ) -> None:
        set_addon_options.side_effect = write_options
        await hass.config_entries.async_remove(integration.entry_id)
        # The write lands after the removal
        await write_options(addon_slug, options)

    set_addon_options.side_effect = remove_entry_during_write
    result = await hass.config_entries.flow.async_configure(flow_id, {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    # The abort restores the app config only after the write
    assert written_devices == [ZWA2_USB_DEVICE.device, "/dev/ttyUSB0"]
    # The rediscovery waits for the restore, or the adapter would look configured
    _assert_rediscovered(hass, flow_id)
    assert "UnknownEntry" not in caplog.text


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
async def test_migration_overlapping_app_config_writes(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    set_addon_options: AsyncMock,
) -> None:
    """Test overlapping app config writes of a migration don't clear its busy state early."""
    flow_id = await _async_migrate_until_unplug(hass, integration)
    mock_set_addon_options = set_addon_options.side_effect
    writes_done = [asyncio.Event(), asyncio.Event()]
    writes_started = 0

    async def blocked_write(addon_slug: str, options: AddonsOptions) -> None:
        nonlocal writes_started
        write_done = writes_done[writes_started]
        writes_started += 1
        await write_done.wait()
        await mock_set_addon_options(addon_slug, options)

    set_addon_options.side_effect = blocked_write
    # A double submit of the unplug form runs the step twice.
    # The first one isn't tracked, so the test can wait for the app start.
    first_submit = asyncio.create_task(
        hass.config_entries.flow.async_configure(flow_id, {})
    )
    await asyncio.sleep(0)
    second_submit = hass.async_create_task(
        hass.config_entries.flow.async_configure(flow_id, {})
    )
    await asyncio.sleep(0)

    assert writes_started == 2

    # The second write ends first, then the app start runs while the first write ends
    writes_done[1].set()
    await second_submit
    set_addon_options.side_effect = mock_set_addon_options
    await hass.async_block_till_done()

    # The app start finished the progress step during the first write
    assert hass.config_entries.flow.async_get(flow_id)["step_id"] == (
        "finish_addon_setup"
    )

    await hass.config_entries.async_remove(integration.entry_id)

    # The first write still runs, so the removal keeps the flow
    assert hass.config_entries.flow.async_get(flow_id)

    writes_done[0].set()
    result = await first_submit

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    _assert_rediscovered(hass, flow_id)


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
@pytest.mark.parametrize(
    "rf_region",
    [
        pytest.param("Europe", id="region_set"),
        pytest.param("Automatic", id="region_missing"),
    ],
)
async def test_usb_rediscovery_after_migration_looking_up_rf_region_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_info: AsyncMock,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    rf_region: str,
) -> None:
    """Test a migration aborted during the RF region lookup doesn't write the app config."""
    hass.config.country = None
    addon_options.update({"device": "/dev/ttyUSB0", "rf_region": rf_region})
    flow_id = await _async_migrate_until_unplug(hass, integration)
    info = addon_info.return_value

    async def remove_entry_during_lookup(addon: str) -> InstalledAddonComplete:
        addon_info.side_effect = None
        await hass.config_entries.async_remove(integration.entry_id)
        return info

    addon_info.side_effect = remove_entry_during_lookup
    result = await hass.config_entries.flow.async_configure(flow_id, {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    assert set_addon_options.call_count == 0
    assert addon_options["device"] == "/dev/ttyUSB0"
    _assert_rediscovered(hass, flow_id)


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
@pytest.mark.parametrize(
    "restart_error",
    [
        pytest.param(None, id="app_started"),
        # The entry removal may stop the app the flow is starting
        pytest.param(SupervisorError(), id="app_start_failed"),
    ],
)
async def test_usb_rediscovery_after_migration_starting_app_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    restart_addon: AsyncMock,
    restart_error: Exception | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a migration starting the app aborts after the start when its entry is removed."""
    flow_id = await _async_migrate_until_unplug(hass, integration)

    async def remove_entry_during_restart(addon_slug: str) -> None:
        # Aborting the flow restores the app config and restarts the app again
        restart_addon.side_effect = restart_error
        await hass.config_entries.async_remove(integration.entry_id)
        await restart_addon(addon_slug)

    restart_addon.side_effect = remove_entry_during_restart
    result = await hass.config_entries.flow.async_configure(flow_id, {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    # Aborting the flow would cancel the app start
    assert hass.config_entries.flow.async_get(flow_id)["flow_id"] == flow_id

    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    _assert_rediscovered(hass, flow_id)
    assert "UnknownEntry" not in caplog.text


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
async def test_usb_rediscovery_after_migration_restoring_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restore_nvm: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a migration restoring the network aborts after the restore when its entry is removed."""
    addon_options["device"] = "/dev/ttyUSB0"
    flow_id = await _async_migrate_until_unplug(hass, integration)
    result = await hass.config_entries.flow.async_configure(flow_id, {})

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    mock_restore_nvm = restore_nvm.side_effect

    async def remove_entry_during_restore(
        data: bytes, options: dict[str, bool] | None = None
    ) -> None:
        await hass.config_entries.async_remove(integration.entry_id)
        await mock_restore_nvm(data, options)

    restore_nvm.side_effect = remove_entry_during_restore
    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"

    await hass.async_block_till_done()

    assert restore_nvm.call_count == 1
    # Aborting the flow would cancel the restore
    assert hass.config_entries.flow.async_get(flow_id)["flow_id"] == flow_id

    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    # The migration committed the app to the new adapter before the restore,
    # so the rediscovery treats the adapter as configured
    assert set_addon_options.call_count == 1
    assert addon_options["device"] == ZWA2_USB_DEVICE.device
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    assert "UnknownEntry" not in caplog.text


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "set_addon_options",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
async def test_remove_entry_during_failing_restore_keeps_restore_failed_form(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    restore_nvm: AsyncMock,
) -> None:
    """Test a restore failing after its entry is removed keeps the form linking the backup."""
    addon_options["device"] = "/dev/ttyUSB0"
    flow_id = await _async_migrate_until_unplug(hass, integration)
    await hass.config_entries.flow.async_configure(flow_id, {})
    await hass.async_block_till_done()

    async def remove_entry_and_fail(
        data: bytes, options: dict[str, bool] | None = None
    ) -> None:
        await hass.config_entries.async_remove(integration.entry_id)
        raise FailedCommand("test_error", "unknown_error")

    restore_nvm.side_effect = remove_entry_and_fail
    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "restore_nvm"

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "restore_failed"
    assert result["description_placeholders"]["file_url"].startswith("data:")


async def _async_migrate_until_restore_failed(
    hass: HomeAssistant, entry: MockConfigEntry, restore_nvm: AsyncMock
) -> str:
    """Run a USB migration of the entry until its network restore fails."""
    flow_id = await _async_migrate_until_unplug(hass, entry)
    await hass.config_entries.flow.async_configure(flow_id, {})
    await hass.async_block_till_done()
    restore_nvm.side_effect = FailedCommand("test_error", "unknown_error")
    await hass.config_entries.flow.async_configure(flow_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "restore_failed"
    return flow_id


async def _async_close_flow(hass: HomeAssistant, flow_id: str) -> None:
    """Close the flow, like the user closing its dialog."""
    hass.config_entries.flow.async_abort(flow_id)


async def _async_retry_restore(hass: HomeAssistant, flow_id: str) -> None:
    """Submit the restore failed form to retry the restore."""
    result = await hass.config_entries.flow.async_configure(flow_id, {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "set_addon_options",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
@pytest.mark.parametrize(
    "end_flow",
    [
        pytest.param(_async_close_flow, id="closed"),
        pytest.param(_async_retry_restore, id="retried"),
    ],
)
async def test_remove_entry_keeps_migration_restore_failed_form(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    restore_nvm: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    end_flow: Callable[[HomeAssistant, str], Awaitable[None]],
) -> None:
    """Test removing the entry keeps the form linking the backup of a failed restore."""
    addon_options["device"] = "/dev/ttyUSB0"
    flow_id = await _async_migrate_until_restore_failed(hass, integration, restore_nvm)

    await hass.config_entries.async_remove(integration.entry_id)
    await _async_wait_for_discovery_flows(hass)

    assert hass.config_entries.flow.async_get(flow_id)["step_id"] == "restore_failed"

    await end_flow(hass, flow_id)
    await _async_wait_for_discovery_flows(hass)

    # The migration committed the app to the new adapter before the restore,
    # so the rediscovery treats the adapter as configured
    assert addon_options["device"] == ZWA2_USB_DEVICE.device
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    assert "UnknownEntry" not in caplog.text


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "backup_nvm",
    "create_backup",
    "set_addon_options",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
async def test_usb_rediscovery_after_app_removal_when_kept_flow_closed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    restore_nvm: AsyncMock,
    stop_addon: AsyncMock,
    uninstall_addon: AsyncMock,
) -> None:
    """Test a kept flow closed during the app removal leaves the rediscovery to the removal."""
    addon_options["device"] = "/dev/ttyUSB0"
    flow_id = await _async_migrate_until_restore_failed(hass, integration, restore_nvm)
    hass.config_entries.async_update_entry(
        integration, data={**integration.data, "integration_created_addon": True}
    )
    discoveries_after_close: list[int] = []

    async def uninstall(addon_slug: str) -> None:
        addon_options.clear()

    uninstall_addon.side_effect = uninstall
    with patch(
        "homeassistant.components.usb.discovery_flow.async_create_flow",
        wraps=discovery_flow.async_create_flow,
    ) as create_discovery_flow:

        async def close_flow_during_stop(addon_slug: str) -> None:
            hass.config_entries.flow.async_abort(flow_id)
            discoveries_after_close.append(create_discovery_flow.call_count)

        stop_addon.side_effect = close_flow_during_stop
        await hass.config_entries.async_remove(integration.entry_id)
        await _async_wait_for_discovery_flows(hass)

    # No discovery reads the options of the app being removed
    assert discoveries_after_close == [0]
    # The app is uninstalled, so the adapter is offered again
    _assert_rediscovered(hass, flow_id)


async def _async_start_addon_reconfigure(
    hass: HomeAssistant, entry: MockConfigEntry
) -> str:
    """Start a reconfigure flow and return it at the add-on config form."""
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": True}
    )

    assert result["step_id"] == "configure_addon_reconfigure"
    return result["flow_id"]


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_after_reconfigure_writing_app_config_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a reconfigure writing the app config aborts after the write when its entry is removed."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={**integration.data, "use_addon": True},
    )
    await _async_usb_discovery(hass)
    flow_id = await _async_start_addon_reconfigure(hass, integration)

    mock_set_addon_options = set_addon_options.side_effect

    async def remove_entry_during_write(
        addon_slug: str, options: AddonsOptions
    ) -> None:
        await hass.config_entries.async_remove(integration.entry_id)
        # The write lands after the removal
        await mock_set_addon_options(addon_slug, options)

    set_addon_options.side_effect = remove_entry_during_write
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"usb_path": "/new", "s0_legacy_key": "old123"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    # The flow hadn't unloaded the entry yet, so the app config isn't restored,
    # like for a flow abandoned at this point
    assert addon_options["device"] == "/new"
    _assert_rediscovered(hass, flow_id)
    assert "UnknownEntry" not in caplog.text


@pytest.mark.parametrize(
    "validation_error",
    [
        pytest.param(None, id="valid"),
        pytest.param(TimeoutError(), id="invalid"),
    ],
)
async def test_manual_reconfigure_aborted_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    get_server_version: AsyncMock,
    validation_error: Exception | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a manual reconfigure validated after its entry is removed aborts."""
    hass.config_entries.async_update_entry(integration, unique_id="1234")
    result = await integration.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )

    assert result["step_id"] == "manual_reconfigure"

    validate = AsyncMock(
        side_effect=validation_error, return_value=get_server_version.return_value
    )

    async def remove_entry_during_validation(*args: Any) -> VersionInfo:
        await hass.config_entries.async_remove(integration.entry_id)
        return await validate()

    get_server_version.side_effect = remove_entry_during_validation
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "ws://1.1.1.1:3001"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"
    assert "UnknownEntry" not in caplog.text


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_after_reconfigure_choosing_app_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_info: AsyncMock,
    install_addon: AsyncMock,
) -> None:
    """Test a reconfigure aborted while it looks up the app doesn't install or configure it."""
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={**integration.data, "use_addon": True},
    )
    await _async_usb_discovery(hass)
    result = await integration.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )
    flow_id = result["flow_id"]
    info = addon_info.return_value

    async def remove_entry_during_lookup(addon: str) -> InstalledAddonComplete:
        addon_info.side_effect = None
        await hass.config_entries.async_remove(integration.entry_id)
        return info

    addon_info.side_effect = remove_entry_during_lookup
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"use_addon": True}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    assert install_addon.call_count == 0
    _assert_rediscovered(hass, flow_id)


@pytest.mark.usefixtures(
    "supervisor",
    "addon_running",
    "create_backup",
    "force_usb_polling_watcher",
    "zwa2_connected",
)
async def test_usb_rediscovery_after_last_of_concurrent_entry_removals(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    stop_addon: AsyncMock,
    uninstall_addon: AsyncMock,
) -> None:
    """Test only the last of concurrent entry removals rediscovers the adapters."""
    addon_options["device"] = ZWA2_USB_DEVICE.device
    hass.config_entries.async_update_entry(
        integration,
        data={
            **integration.data,
            "use_addon": True,
            "integration_created_addon": True,
        },
    )
    other_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "ws://localhost:3001"}, unique_id="1111"
    )
    other_entry.add_to_hass(hass)
    await _async_usb_discovery(hass)
    discoveries_after_other_removal: list[int] = []

    async def uninstall(addon_slug: str) -> None:
        addon_options.clear()

    uninstall_addon.side_effect = uninstall
    with patch(
        "homeassistant.components.usb.discovery_flow.async_create_flow",
        wraps=discovery_flow.async_create_flow,
    ) as create_discovery_flow:

        async def remove_other_entry_during_stop(addon_slug: str) -> None:
            await hass.config_entries.async_remove(other_entry.entry_id)
            discoveries_after_other_removal.append(create_discovery_flow.call_count)

        stop_addon.side_effect = remove_other_entry_during_stop
        await hass.config_entries.async_remove(integration.entry_id)
        await _async_wait_for_discovery_flows(hass)

    # No discovery reads the options of the app being removed
    assert discoveries_after_other_removal == [0]
    # The app is uninstalled, so the adapter is offered again
    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "installation_type"


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_after_reconfigure_looking_up_app_info_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_info: AsyncMock,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
) -> None:
    """Test a reconfigure aborted during its app info lookup doesn't write the app config."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={**integration.data, "use_addon": True},
    )
    await _async_usb_discovery(hass)
    flow_id = await _async_start_addon_reconfigure(hass, integration)
    info = addon_info.return_value

    async def remove_entry_during_lookup(addon: str) -> InstalledAddonComplete:
        addon_info.side_effect = None
        await hass.config_entries.async_remove(integration.entry_id)
        return info

    addon_info.side_effect = remove_entry_during_lookup
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"usb_path": "/new", "s0_legacy_key": "old123"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    assert set_addon_options.call_count == 0
    assert addon_options["device"] == "/test"
    _assert_rediscovered(hass, flow_id)


@pytest.mark.usefixtures(
    "supervisor", "addon_installed", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_after_reconfigure_looking_up_rf_region_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_info: AsyncMock,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    start_addon: AsyncMock,
) -> None:
    """Test a reconfigure aborted before the app start doesn't start the app."""
    hass.config.country = None
    addon_options.update(
        {"device": "/test", "s0_legacy_key": "old123", "rf_region": "Europe"}
    )
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={**integration.data, "use_addon": True},
    )
    await _async_usb_discovery(hass)
    flow_id = await _async_start_addon_reconfigure(hass, integration)
    info = addon_info.return_value
    mock_set_addon_options = set_addon_options.side_effect

    async def remove_entry_during_rf_region_lookup(
        addon: str,
    ) -> InstalledAddonComplete:
        addon_info.side_effect = None
        await hass.config_entries.async_remove(integration.entry_id)
        return info

    async def write_options(addon_slug: str, options: AddonsOptions) -> None:
        set_addon_options.side_effect = mock_set_addon_options
        await mock_set_addon_options(addon_slug, options)
        # The start step looks up the RF region after the app config write
        addon_info.side_effect = remove_entry_during_rf_region_lookup

    set_addon_options.side_effect = write_options
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"usb_path": "/new", "s0_legacy_key": "old123"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    assert start_addon.call_count == 0
    # The abort restores the app config the flow wrote
    assert addon_options["device"] == "/test"
    _assert_rediscovered(hass, flow_id)


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_waits_for_app_config_restore_of_aborted_flow(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    mock_scan_serial_ports: MagicMock,
) -> None:
    """Test the rediscovery waits for an aborted flow to restore the app config."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={**integration.data, "use_addon": True},
    )
    mock_scan_serial_ports.return_value = [ZWA2_USB_DEVICE]
    await _async_usb_discovery(hass)
    flow_id = await _async_start_addon_reconfigure(hass, integration)
    mock_set_addon_options = set_addon_options.side_effect

    async def slow_write(addon_slug: str, options: AddonsOptions) -> None:
        # The Supervisor API call takes a moment
        await asyncio.sleep(0)
        await mock_set_addon_options(addon_slug, options)

    set_addon_options.side_effect = slow_write
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"usb_path": ZWA2_USB_DEVICE.device, "s0_legacy_key": "old123"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    # The app started, so the flow waits for the user and isn't busy
    await hass.async_block_till_done()

    assert addon_options["device"] == ZWA2_USB_DEVICE.device

    await hass.config_entries.async_remove(integration.entry_id)
    await hass.async_block_till_done()
    await _async_wait_for_discovery_flows(hass)

    # The adapter isn't taken as configured by the unconfirmed app config
    assert addon_options["device"] == "/test"
    _assert_rediscovered(hass, flow_id)


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_waits_for_app_config_restore_of_abandoned_flow(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    mock_scan_serial_ports: MagicMock,
) -> None:
    """Test the rediscovery waits for the restore of a flow abandoned before the removal."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={**integration.data, "use_addon": True},
    )
    mock_scan_serial_ports.return_value = [ZWA2_USB_DEVICE]
    await _async_usb_discovery(hass)
    flow_id = await _async_start_addon_reconfigure(hass, integration)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"usb_path": ZWA2_USB_DEVICE.device, "s0_legacy_key": "old123"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    assert addon_options["device"] == ZWA2_USB_DEVICE.device

    mock_set_addon_options = set_addon_options.side_effect
    restore_done = asyncio.Event()

    async def blocked_restore(addon_slug: str, options: AddonsOptions) -> None:
        await restore_done.wait()
        await mock_set_addon_options(addon_slug, options)

    set_addon_options.side_effect = blocked_restore
    # The user closes the flow, which starts the restore while the entry exists
    hass.config_entries.flow.async_abort(flow_id)
    remove_task = hass.async_create_task(
        hass.config_entries.async_remove(integration.entry_id)
    )
    await asyncio.sleep(0)

    # The removal waits for the restore before it rediscovers
    assert not remove_task.done()

    restore_done.set()
    await remove_task
    await hass.async_block_till_done()
    await _async_wait_for_discovery_flows(hass)

    assert addon_options["device"] == "/test"
    _assert_rediscovered(hass, flow_id)


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_remove_entry_waits_for_app_config_restore_of_kept_flow_closed_during_wait(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    mock_scan_serial_ports: MagicMock,
) -> None:
    """Test the removal waits for a restore that a flow closed during the removal started."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={**integration.data, "use_addon": True},
    )
    mock_scan_serial_ports.return_value = [ZWA2_USB_DEVICE]
    await _async_usb_discovery(hass)
    abandoned_flow_id = await _async_start_addon_reconfigure(hass, integration)
    await hass.config_entries.flow.async_configure(
        abandoned_flow_id,
        {"usb_path": ZWA2_USB_DEVICE.device, "s0_legacy_key": "old123"},
    )
    await hass.async_block_till_done()
    mock_set_addon_options = set_addon_options.side_effect
    restores_done = [asyncio.Event(), asyncio.Event()]
    restores_started = 0

    async def blocked_restore(addon_slug: str, options: AddonsOptions) -> None:
        nonlocal restores_started
        restore_done = restores_done[restores_started]
        restores_started += 1
        await restore_done.wait()
        await mock_set_addon_options(addon_slug, options)

    set_addon_options.side_effect = blocked_restore
    # The user closes the flow, which starts the first restore
    hass.config_entries.flow.async_abort(abandoned_flow_id)
    set_addon_options.side_effect = mock_set_addon_options
    restart_done = asyncio.Event()

    async def blocked_restart(addon_slug: str) -> None:
        # The flow stays busy until the user closes it
        await restart_done.wait()

    restart_addon.side_effect = blocked_restart
    kept_flow_id = await _async_start_addon_reconfigure(hass, integration)
    result = await hass.config_entries.flow.async_configure(
        kept_flow_id, {"usb_path": ZWA2_USB_DEVICE.device, "s0_legacy_key": "new123"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    remove_task = hass.async_create_task(
        hass.config_entries.async_remove(integration.entry_id)
    )
    await asyncio.sleep(0)

    # The removal keeps the flow restarting the app and waits for the first restore
    assert hass.config_entries.flow.async_get(kept_flow_id)

    set_addon_options.side_effect = blocked_restore
    restart_addon.side_effect = None
    # The user closes the kept flow, which starts the second restore
    hass.config_entries.flow.async_abort(kept_flow_id)

    assert restores_started == 2

    restores_done[0].set()
    # Let the first restore finish and the removal resume from its wait
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    # The removal waits for the second restore too
    assert not remove_task.done()

    restores_done[1].set()
    await remove_task
    await hass.async_block_till_done()
    await _async_wait_for_discovery_flows(hass)

    # The second restore reverts the app config to the first flow's
    assert addon_options["device"] == ZWA2_USB_DEVICE.device
    assert addon_options["s0_legacy_key"] == "old123"
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


@pytest.mark.usefixtures("supervisor", "addon_running", "create_backup")
async def test_remove_entry_waits_for_app_config_revert(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    stop_addon: AsyncMock,
    uninstall_addon: AsyncMock,
) -> None:
    """Test the removal stops and uninstalls the app after a flow reverted its config."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={
            **integration.data,
            "use_addon": True,
            "integration_created_addon": True,
        },
    )
    flow_id = await _async_start_addon_reconfigure(hass, integration)
    mock_set_addon_options = set_addon_options.side_effect
    revert_done = asyncio.Event()
    restarts_before_stop: list[int] = []

    async def blocked_revert(addon_slug: str, options: AddonsOptions) -> None:
        await revert_done.wait()
        await mock_set_addon_options(addon_slug, options)

    async def fail_restart(addon_slug: str) -> None:
        # The revert writes the app config next
        restart_addon.side_effect = None
        set_addon_options.side_effect = blocked_revert
        raise SupervisorError

    async def stop(addon_slug: str) -> None:
        restarts_before_stop.append(restart_addon.call_count)

    restart_addon.side_effect = fail_restart
    stop_addon.side_effect = stop
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"usb_path": "/new", "s0_legacy_key": "old123"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    revert_task = hass.async_create_task(
        hass.config_entries.flow.async_configure(flow_id)
    )
    await asyncio.sleep(0)

    assert set_addon_options.call_count == 2

    remove_task = hass.async_create_task(
        hass.config_entries.async_remove(integration.entry_id)
    )
    await asyncio.sleep(0)

    # The removal waits for the revert before it stops the app
    assert stop_addon.call_count == 0

    revert_done.set()
    result = await revert_task
    await remove_task

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_start_failed"
    assert addon_options["device"] == "/test"
    # The revert restarted the app before the removal stopped it
    assert restarts_before_stop == [2]
    assert uninstall_addon.call_count == 1


@pytest.mark.usefixtures("supervisor", "addon_running", "stop_addon", "create_backup")
async def test_remove_entry_skips_app_config_restore_when_app_uninstalled(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    uninstall_addon: AsyncMock,
) -> None:
    """Test an aborted flow doesn't restore the config of an app the removal uninstalls."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={
            **integration.data,
            "use_addon": True,
            "integration_created_addon": True,
        },
    )
    flow_id = await _async_start_addon_reconfigure(hass, integration)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"usb_path": "/new", "s0_legacy_key": "old123"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    assert set_addon_options.call_count == 1
    assert restart_addon.call_count == 1

    await hass.config_entries.async_remove(integration.entry_id)
    await hass.async_block_till_done()

    # Restoring and restarting the app would race its stop, backup and uninstall
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    assert set_addon_options.call_count == 1
    assert restart_addon.call_count == 1
    assert uninstall_addon.call_count == 1


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_after_reconfigure_reverting_app_config_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    mock_scan_serial_ports: MagicMock,
    restart_addon: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a reconfigure reverting the app config rediscovers after the revert when its entry is removed."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={**integration.data, "use_addon": True},
    )
    mock_scan_serial_ports.return_value = [ZWA2_USB_DEVICE]
    await _async_usb_discovery(hass)
    flow_id = await _async_start_addon_reconfigure(hass, integration)
    mock_set_addon_options = set_addon_options.side_effect
    revert_done = asyncio.Event()

    async def blocked_revert(addon_slug: str, options: AddonsOptions) -> None:
        await revert_done.wait()
        await mock_set_addon_options(addon_slug, options)

    async def fail_restart(addon_slug: str) -> None:
        # The revert writes the app config next
        restart_addon.side_effect = None
        set_addon_options.side_effect = blocked_revert
        raise SupervisorError

    restart_addon.side_effect = fail_restart
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"usb_path": ZWA2_USB_DEVICE.device, "s0_legacy_key": "old123"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()
    revert_task = hass.async_create_task(
        hass.config_entries.flow.async_configure(flow_id)
    )
    await asyncio.sleep(0)

    assert set_addon_options.call_count == 2

    remove_task = hass.async_create_task(
        hass.config_entries.async_remove(integration.entry_id)
    )
    await asyncio.sleep(0)

    # The removal keeps the flow reverting the app config and waits for the revert
    assert not remove_task.done()

    revert_done.set()
    result = await revert_task
    await remove_task

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_start_failed"

    await _async_wait_for_discovery_flows(hass)

    assert addon_options["device"] == "/test"
    _assert_rediscovered(hass, flow_id)
    assert "UnknownEntry" not in caplog.text


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_after_reconfigure_starting_app_when_entry_removed(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    addon_options: dict[str, Any],
    set_addon_options: AsyncMock,
    restart_addon: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a reconfigure starting the app aborts after the start when its entry is removed."""
    addon_options.update({"device": "/test", "s0_legacy_key": "old123"})
    hass.config_entries.async_update_entry(
        integration,
        unique_id="1234",
        data={**integration.data, "use_addon": True},
    )
    await _async_usb_discovery(hass)
    flow_id = await _async_start_addon_reconfigure(hass, integration)

    async def remove_entry_during_restart(addon_slug: str) -> None:
        # Restoring the app config restarts the app again
        restart_addon.side_effect = None
        await hass.config_entries.async_remove(integration.entry_id)

    restart_addon.side_effect = remove_entry_during_restart
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"usb_path": "/new", "s0_legacy_key": "old123"}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "start_addon"

    await hass.async_block_till_done()

    assert restart_addon.call_count == 1
    # Aborting the flow would cancel the app start
    assert hass.config_entries.flow.async_get(flow_id)["flow_id"] == flow_id

    result = await hass.config_entries.flow.async_configure(flow_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"

    await _async_wait_for_discovery_flows(hass)

    # The app config the flow changed is restored
    assert set_addon_options.call_args == call(
        "core_zwave_js",
        AddonsOptions(config={"device": "/test", "s0_legacy_key": "old123"}),
    )
    _assert_rediscovered(hass, flow_id)
    assert "UnknownEntry" not in caplog.text


async def _async_start_esphome_flow(
    hass: HomeAssistant, entry: MockConfigEntry
) -> config_entries.ConfigFlowResult:
    """Start an ESPHome discovery flow that offers to migrate the entry."""
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ESPHOME},
        data=ESPHOME_DISCOVERY_INFO,
    )


async def _async_start_reconfigure_flow(
    hass: HomeAssistant, entry: MockConfigEntry
) -> config_entries.ConfigFlowResult:
    """Start a reconfigure flow for the entry."""
    return await entry.start_reconfigure_flow(hass)


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
@pytest.mark.parametrize(
    ("start_flow", "step_id"),
    [
        pytest.param(
            _async_start_esphome_flow, "confirm_usb_migration", id="esphome_prompt"
        ),
        pytest.param(_async_start_reconfigure_flow, "reconfigure", id="reconfigure"),
    ],
)
async def test_usb_rediscovery_aborts_flows_of_removed_entry(
    hass: HomeAssistant,
    start_flow: Callable[
        [HomeAssistant, MockConfigEntry], Awaitable[config_entries.ConfigFlowResult]
    ],
    step_id: str,
) -> None:
    """Test the flows bound to a removed entry are aborted before rediscovery."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3000", "use_addon": True},
        title=TITLE,
        unique_id="3245146787",
        minor_version=2,
    )
    entry.add_to_hass(hass)

    await _async_usb_discovery(hass)

    usb_flows = _usb_flows(hass)
    assert len(usb_flows) == 1
    assert usb_flows[0]["step_id"] == "confirm_usb_migration"
    result = await start_flow(hass, entry)

    assert result["step_id"] == step_id

    await hass.config_entries.async_remove(entry.entry_id)
    await _async_wait_for_discovery_flows(hass)

    # The other flow would block the USB rediscovery if it was left in progress
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["flow_id"] not in (usb_flows[0]["flow_id"], result["flow_id"])
    assert flows[0]["context"]["source"] == config_entries.SOURCE_USB
    assert flows[0]["step_id"] == "installation_type"


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_rediscovery_keeps_prompt_of_remaining_entry(
    hass: HomeAssistant,
) -> None:
    """Test a migration prompt bound to a remaining entry is kept."""
    MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3000", "use_addon": True},
        title=TITLE,
        unique_id="1111",
    ).add_to_hass(hass)
    removed_entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3001"},
        title=TITLE,
        unique_id="2222",
    )
    removed_entry.add_to_hass(hass)

    await _async_usb_discovery(hass)

    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "confirm_usb_migration"
    flow_id = flows[0]["flow_id"]

    await hass.config_entries.async_remove(removed_entry.entry_id)
    await _async_wait_for_discovery_flows(hass)

    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["flow_id"] == flow_id
    assert flows[0]["step_id"] == "confirm_usb_migration"


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
@pytest.mark.parametrize("stored_adapter", [False, True])
async def test_usb_rediscovery_after_entry_removed_during_stored_adapter_check(
    hass: HomeAssistant, stored_adapter: bool
) -> None:
    """Test the adapter is offered when its non-app entry is removed during the check."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://localhost:3000"},
        title=TITLE,
        unique_id="1234",
    )
    entry.add_to_hass(hass)
    check_started = threading.Event()
    release_check = threading.Event()

    def is_stored_adapter(device: str, usb_paths: list[str]) -> bool:
        check_started.set()
        assert release_check.wait(10)
        return stored_adapter

    # A function, not a mock, so the check runs in the executor
    with patch(
        "homeassistant.components.zwave_js.config_flow._is_stored_adapter",
        is_stored_adapter,
    ):
        assert await async_setup_component(hass, "usb", {})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        assert await hass.async_add_executor_job(check_started.wait, 10)
        await hass.config_entries.async_remove(entry.entry_id)
        # The flow in the check blocks the rediscovery of the removal
        assert (
            len(
                hass.config_entries.flow.async_progress_by_handler(
                    DOMAIN, include_uninitialized=True
                )
            )
            == 1
        )
        release_check.set()
        await _async_wait_for_discovery_flows(hass)

    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "installation_type"


@pytest.mark.usefixtures("supervisor", "addon_running", "stop_addon")
async def test_remove_entry_aborts_reconfigure_flow_that_unloaded_it(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test removing an entry unloaded by its reconfigure flow aborts the flow cleanly."""
    hass.config_entries.async_update_entry(
        integration,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "usb_path": "/dev/ttyUSB0",
        },
    )
    result = await integration.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "intent_reconfigure"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"use_addon": False}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_reconfigure"
    assert integration.state is config_entries.ConfigEntryState.NOT_LOADED

    await hass.config_entries.async_remove(integration.entry_id)
    await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    assert "Error removing zwave_js flow" not in caplog.text


@pytest.mark.usefixtures(
    "supervisor", "addon_running", "force_usb_polling_watcher", "zwa2_connected"
)
async def test_usb_discovery_during_entry_removal(
    hass: HomeAssistant, stop_addon: AsyncMock
) -> None:
    """Test a USB discovery during an entry removal is left to the removal."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "integration_created_addon": True,
        },
        title=TITLE,
        unique_id="1234",
        minor_version=2,
    )
    entry.add_to_hass(hass)
    await _async_usb_discovery(hass)
    flows_while_stopping: list[config_entries.ConfigFlowResult] = []

    async def mock_stop_addon(addon_slug: str) -> None:
        # A discovery while the app of the removed entry is being removed
        async_rediscover(hass, DOMAIN)
        await asyncio.gather(
            *(
                task
                for task in asyncio.all_tasks()
                if task.get_name().startswith("discovery flow")
            )
        )
        flows_while_stopping.extend(
            hass.config_entries.flow.async_progress_by_handler(
                DOMAIN, include_uninitialized=True
            )
        )

    stop_addon.side_effect = mock_stop_addon

    await hass.config_entries.async_remove(entry.entry_id)
    await _async_wait_for_discovery_flows(hass)

    assert stop_addon.call_count == 1
    assert flows_while_stopping == []
    flows = _usb_flows(hass)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "installation_type"


@pytest.mark.usefixtures("supervisor", "addon_installed")
async def test_remove_entry_aborts_flows_before_removing_app(
    hass: HomeAssistant,
    stop_addon: AsyncMock,
) -> None:
    """Test the removed entry's flows are aborted before the app is removed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "ws://localhost:3000",
            "use_addon": True,
            "integration_created_addon": True,
        },
        title=TITLE,
        unique_id="1234",
        minor_version=2,
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)

    assert result["step_id"] == "reconfigure"

    flows_while_stopping: list[config_entries.ConfigFlowResult] = []

    async def mock_stop_addon(addon_slug: str) -> None:
        flows_while_stopping.extend(
            hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        )

    stop_addon.side_effect = mock_stop_addon

    await hass.config_entries.async_remove(entry.entry_id)

    assert stop_addon.call_count == 1
    assert flows_while_stopping == []
