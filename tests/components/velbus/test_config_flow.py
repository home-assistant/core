"""Tests for the Velbus config flow."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from pytest_homeassistant.common import MockConfigEntry
from velbusaio.exceptions import VelbusAuthenticationFailed, VelbusConnectionFailed

from homeassistant.components.usb import SerialDevice, USBDevice
from homeassistant.components.velbus.config_flow import (
    VelbusConfigFlow,
    _is_serial_port,
    _port_identity,
    _port_paths_match,
    format_manager_dsn,
)
from homeassistant.components.velbus.const import CONF_TLS, CONF_VLP_FILE, DOMAIN
from homeassistant.config_entries import SOURCE_USB, SOURCE_USER, ConfigFlow
from homeassistant.const import (
    CONF_ACCESS_TOKEN,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SOURCE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.usb import UsbServiceInfo

from . import init_integration
from .const import PORT_SERIAL

VELBUS_USB_VID = "0B1B"
VELBUS_USB_PID = "10CF"

DISCOVERY_INFO = UsbServiceInfo(
    device=PORT_SERIAL,
    pid=VELBUS_USB_PID,
    vid=VELBUS_USB_VID,
    serial_number="1234",
    description="Velbus VMB1USB",
    manufacturer="Velleman",
)


@pytest.fixture
def mock_process_uploaded_file(
    tmp_path: Path, mock_vlp_file: str
) -> Generator[MagicMock]:
    """Mock upload vlp file."""
    file_id_vlp = str(uuid4())

    @contextmanager
    def _mock_process_uploaded_file(
        hass: HomeAssistant, uploaded_file_id: str
    ) -> Iterator[Path | None]:
        with open(tmp_path / uploaded_file_id, "wb") as vlpfile:
            vlpfile.write(mock_vlp_file)
        yield tmp_path / uploaded_file_id

    with (
        patch(
            "homeassistant.components.velbus.config_flow.process_uploaded_file",
            side_effect=_mock_process_uploaded_file,
        ) as mock_upload,
        patch(
            "shutil.move",
        ),
    ):
        mock_upload.file_id = {
            CONF_VLP_FILE: file_id_vlp,
        }
        yield mock_upload


@pytest.fixture(autouse=True)
def override_async_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with (
        patch(
            "homeassistant.components.velbus.async_setup_entry", return_value=None
        ) as mock,
    ):
        yield mock


@pytest.fixture(name="controller_connection_failed")
def mock_controller_connection_failed():
    """Mock the velbus controller with an assert."""
    with patch("velbusaio.controller.Velbus", side_effect=VelbusConnectionFailed()):
        yield


@pytest.mark.parametrize(
    ("host", "port", "expected_dsn"),
    [
        ("127.0.0.1", 4201, "manager://127.0.0.1:4201"),
        ("2001:db8::1", 4201, "manager://[2001:db8::1]:4201"),
        ("[2001:db8::1]", 4201, "manager://[2001:db8::1]:4201"),
        ("manager", 4201, "manager://manager:4201"),
        ("velbus.local", 4201, "manager://velbus.local:4201"),
    ],
)
def test_format_manager_dsn(host: str, port: int, expected_dsn: str) -> None:
    """Test manager DSN formatting including IPv6 bracketing."""
    assert format_manager_dsn(host, port) == expected_dsn


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        (PORT_SERIAL, True),
        ("COM3", True),
        ("com12", True),
        ("computer.local:27015", False),
        ("127.0.1.0.1:3788", False),
        ("manager://127.0.0.1:4201", False),
        ("tls://secret@192.168.0.1:27015", False),
        ("/secret@192.168.0.1:27015", False),
        ("esphome-hass://esphome/abc123", True),
        ("rfc2217://192.168.0.1:23", False),
    ],
)
def test_is_serial_port(port: str, expected: bool) -> None:
    """Test serial port classification for reconfiguration routing."""
    assert _is_serial_port(port) is expected


def test_port_paths_match_resolved_device_alias() -> None:
    """Serial scans may advertise a by-id path with a resolved tty path."""
    port = SerialDevice(
        device="/dev/serial/by-id/usb-Velbus_VMB1USB-1234",
        resolved_device="/dev/ttyACME200",
        serial_number="5678",
        manufacturer="Velleman",
        description="Velbus VMB1USB",
    )
    assert _port_paths_match("/dev/serial/by-id/usb-Velbus_VMB1USB-1234", port)
    assert _port_paths_match("/dev/ttyACME200", port)
    assert not _port_paths_match("/dev/ttyACME999", port)


def test_port_identity_merges_aliases() -> None:
    """Port identity must treat by-id and resolved tty paths as the same device."""
    ports = [
        SerialDevice(
            device="/dev/serial/by-id/usb-Velbus_VMB1USB-1234",
            resolved_device="/dev/ttyACME101",
            serial_number="1234",
            manufacturer="Velleman",
            description="Velbus VMB1USB",
        )
    ]
    assert _port_identity(ports, "/dev/ttyACME101") == "/dev/ttyACME101"
    assert (
        _port_identity(ports, "/dev/serial/by-id/usb-Velbus_VMB1USB-1234")
        == "/dev/ttyACME101"
    )


def test_port_identity_unknown_scan_path() -> None:
    """Unknown paths fall back to the configured device string."""
    assert _port_identity([], "/dev/ttyUNKNOWN") == "/dev/ttyUNKNOWN"


@pytest.mark.usefixtures("controller")
async def test_esphome_usb_reconfigure_flow(hass: HomeAssistant) -> None:
    """ESPHome proxy DSNs are treated as serial ports during reconfiguration."""
    esphome_dsn = "esphome-hass://esphome/abc123"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus USB",
        data={CONF_PORT: esphome_dsn, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result.get("step_id") == "usbselect"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PORT: esphome_dsn},
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"


@pytest.mark.usefixtures("controller")
async def test_usbselect_ignores_non_string_conf_port_on_other_entry(
    hass: HomeAssistant,
) -> None:
    """Duplicate-port checks skip entries whose stored port is not a string."""
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PORT: 1234, CONF_VLP_FILE: None},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "usbselect"},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PORT: PORT_SERIAL},
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"


@pytest.mark.usefixtures("controller")
async def test_flow_usb_ignores_non_string_conf_port_on_other_entry(
    hass: HomeAssistant,
) -> None:
    """USB discovery duplicate-port checks skip entries with invalid port data."""
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PORT: None, CONF_VLP_FILE: None},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USB},
        data=DISCOVERY_INFO,
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "discovery_confirm"


@pytest.mark.usefixtures("controller")
async def test_user_manager_success(hass: HomeAssistant) -> None:
    """Test user Velbus Manager config."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "manager"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result.get("step_id") == "manager"
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_HOST: "127.0.0.1",
            CONF_PORT: 4201,
            CONF_ACCESS_TOKEN: "token",
        },
    )
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None
    assert result.get("title") == "Velbus Manager"
    data = result.get("data")
    assert data
    assert data[CONF_PORT] == "manager://127.0.0.1:4201"
    assert data[CONF_ACCESS_TOKEN] == "token"
    assert data[CONF_VLP_FILE] is None


@pytest.mark.usefixtures("controller")
async def test_user_manager_invalid_access_token(hass: HomeAssistant) -> None:
    """Test invalid access token during Manager setup."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "manager"},
    )
    with patch(
        "velbusaio.controller.Velbus",
        side_effect=VelbusAuthenticationFailed(),
    ):
        result = await hass.config_entries.flow.async_configure(
            result.get("flow_id"),
            {
                CONF_HOST: "127.0.0.1",
                CONF_PORT: 4201,
                CONF_ACCESS_TOKEN: "bad-token",
            },
        )
    assert result.get("errors") == {CONF_ACCESS_TOKEN: "invalid_access_token"}

    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_HOST: "127.0.0.1",
            CONF_PORT: 4201,
            CONF_ACCESS_TOKEN: "good-token",
        },
    )
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None


@pytest.mark.usefixtures("controller_connection_failed")
async def test_user_manager_connect_failure(hass: HomeAssistant) -> None:
    """Test Velbus Manager connection failure."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "manager"},
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {CONF_HOST: "127.0.0.1", CONF_PORT: 4201},
    )
    assert result.get("errors") == {CONF_HOST: "cannot_connect"}

    with patch("velbusaio.controller.Velbus", return_value=AsyncMock()):
        result = await hass.config_entries.flow.async_configure(
            result.get("flow_id"),
            {CONF_HOST: "127.0.0.1", CONF_PORT: 4201},
        )
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None


@pytest.mark.usefixtures("controller")
async def test_user_manager_aborts_on_duplicate(hass: HomeAssistant) -> None:
    """Test manager setup aborts when an entry for the DSN already exists."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Velbus Manager",
        data={CONF_PORT: "manager://127.0.0.1:4201", CONF_ACCESS_TOKEN: "existing"},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "manager"},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "127.0.0.1", CONF_PORT: 4201, CONF_ACCESS_TOKEN: "token"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_manager_duplicate_check_runs_after_connect(hass: HomeAssistant) -> None:
    """Test the duplicate DSN check runs only after connection validation."""
    events: list[str] = []

    async def _track_test(self, *, error_field: str = CONF_HOST) -> str | None:
        events.append("connect")
        return None

    def _track_abort(self, match: dict[str, Any]) -> None:
        events.append("duplicate")
        return ConfigFlow._async_abort_entries_match(self, match)

    with (
        patch("velbusaio.controller.Velbus", return_value=AsyncMock()),
        patch.object(VelbusConfigFlow, "_test_connection", _track_test),
        patch.object(VelbusConfigFlow, "_async_abort_entries_match", _track_abort),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"next_step_id": "manager"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "127.0.0.1", CONF_PORT: 4201},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None
    assert events == ["connect", "duplicate"]


@pytest.mark.usefixtures("controller")
async def test_manager_reconfigure_ipv6(hass: HomeAssistant) -> None:
    """Reconfiguring a manager entry keeps IPv6 hosts bracketed in the DSN."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={CONF_PORT: "manager://[2001:db8::1]:4201"},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result.get("step_id") == "manager"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "2001:db8::1", CONF_PORT: 4201},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_PORT] == "manager://[2001:db8::1]:4201"


@pytest.mark.usefixtures("controller")
async def test_manager_reconfigure_aborts_on_duplicate(
    hass: HomeAssistant,
) -> None:
    """Reconfiguring a manager entry to an existing DSN aborts."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Velbus Manager A",
        data={CONF_PORT: "manager://127.0.0.1:4201"},
    ).add_to_hass(hass)
    entry_b = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager B",
        data={CONF_PORT: "manager://192.168.0.2:4201"},
    )
    entry_b.add_to_hass(hass)

    result = await entry_b.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "127.0.0.1", CONF_PORT: 4201},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("controller")
async def test_reauth_manager(hass: HomeAssistant) -> None:
    """Update a Velbus Manager access token through the reauth flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={
            CONF_PORT: "manager://127.0.0.1:4201",
            CONF_ACCESS_TOKEN: "old-token",
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result.get("step_id") == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_ACCESS_TOKEN: "new-token"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_ACCESS_TOKEN] == "new-token"


@pytest.mark.usefixtures("controller")
@pytest.mark.parametrize(
    "user_input",
    [
        pytest.param({CONF_ACCESS_TOKEN: ""}, id="empty_token"),
        pytest.param({}, id="omitted_token"),
    ],
)
async def test_reauth_manager_clears_access_token(
    hass: HomeAssistant,
    user_input: dict[str, str],
) -> None:
    """Reauth can remove a stored Manager token while keeping connection data."""
    manager_dsn = "manager://127.0.0.1:4201"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={
            CONF_PORT: manager_dsn,
            CONF_ACCESS_TOKEN: "old-token",
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert CONF_ACCESS_TOKEN not in entry.data
    assert entry.data[CONF_PORT] == manager_dsn


@pytest.mark.usefixtures("controller_connection_failed")
async def test_reauth_manager_cannot_connect(hass: HomeAssistant) -> None:
    """Test reauth reports connection errors on the base field."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={
            CONF_PORT: "manager://127.0.0.1:4201",
            CONF_ACCESS_TOKEN: "old-token",
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_ACCESS_TOKEN: "new-token"},
    )
    assert result.get("errors") == {"base": "cannot_connect"}
    suggested_values = {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
    }
    assert suggested_values[CONF_ACCESS_TOKEN] == "new-token"

    with patch("velbusaio.controller.Velbus", return_value=AsyncMock()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_ACCESS_TOKEN: "new-token"},
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_ACCESS_TOKEN] == "new-token"


@pytest.mark.usefixtures("controller")
async def test_reauth_manager_invalid_token_then_success(
    hass: HomeAssistant,
) -> None:
    """Test reauth handles invalid tokens before accepting a valid one."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={
            CONF_PORT: "manager://127.0.0.1:4201",
            CONF_ACCESS_TOKEN: "old-token",
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)

    with patch(
        "velbusaio.controller.Velbus",
        side_effect=VelbusAuthenticationFailed(),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_ACCESS_TOKEN: "bad-token"},
        )
    assert result.get("errors") == {CONF_ACCESS_TOKEN: "invalid_access_token"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_ACCESS_TOKEN: "good-token"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_ACCESS_TOKEN] == "good-token"


@pytest.mark.usefixtures("controller")
async def test_manager_reconfigure_flow(hass: HomeAssistant) -> None:
    """Test reconfigure routes manager entries to the manager step."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={CONF_PORT: "manager://127.0.0.1:4201"},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result.get("step_id") == "manager"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "127.0.0.1", CONF_PORT: 4201},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("controller")
async def test_manager_reconfigure_suggests_stored_access_token(
    hass: HomeAssistant,
) -> None:
    """Test manager reconfigure pre-fills a stored access token."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={
            CONF_PORT: "manager://127.0.0.1:4201",
            CONF_ACCESS_TOKEN: "saved-token",
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result.get("step_id") == "manager"
    suggested_values = {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
    }
    assert suggested_values[CONF_ACCESS_TOKEN] == "saved-token"


@pytest.mark.usefixtures("controller_connection_failed")
async def test_manager_reconfigure_keeps_pending_token_on_retry(
    hass: HomeAssistant,
) -> None:
    """Test failed reconfigure keeps a replacement token for the next attempt."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={
            CONF_PORT: "manager://127.0.0.1:4201",
            CONF_ACCESS_TOKEN: "old-token",
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "127.0.0.1",
            CONF_PORT: 4201,
            CONF_ACCESS_TOKEN: "new-token",
        },
    )
    assert result.get("errors") == {CONF_HOST: "cannot_connect"}

    created: list[MagicMock] = []

    def _capture_velbus(*args: Any, **kwargs: Any) -> MagicMock:
        controller = MagicMock()
        controller.connect = AsyncMock()
        controller.stop = AsyncMock()
        controller.__init_kwargs__ = kwargs
        created.append(controller)
        return controller

    with patch(
        "homeassistant.components.velbus.config_flow.velbusaio.controller.Velbus",
        side_effect=_capture_velbus,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "127.0.0.1", CONF_PORT: 4201},
        )

    assert len(created) == 1
    assert created[0].__init_kwargs__["access_token"] == "new-token"
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_ACCESS_TOKEN] == "new-token"


@pytest.mark.usefixtures("controller")
async def test_manager_reconfigure_replaces_access_token(
    hass: HomeAssistant,
) -> None:
    """Test manager reconfigure can replace a stored access token."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={
            CONF_PORT: "manager://127.0.0.1:4201",
            CONF_ACCESS_TOKEN: "old-token",
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "127.0.0.1",
            CONF_PORT: 4201,
            CONF_ACCESS_TOKEN: "new-token",
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_ACCESS_TOKEN] == "new-token"


@pytest.mark.usefixtures("controller")
async def test_manager_reconfigure_clears_access_token(
    hass: HomeAssistant,
) -> None:
    """Test manager reconfigure can remove a stored access token."""
    manager_dsn = "manager://127.0.0.1:4201"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={
            CONF_PORT: manager_dsn,
            CONF_ACCESS_TOKEN: "old-token",
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "127.0.0.1",
            CONF_PORT: 4201,
            CONF_ACCESS_TOKEN: "",
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert CONF_ACCESS_TOKEN not in entry.data
    assert entry.data[CONF_PORT] == manager_dsn


async def test_manager_reconfigure_keeps_token_when_unchanged(
    hass: HomeAssistant,
) -> None:
    """Test manager reconfigure keeps the token when it is not resubmitted."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus Manager",
        data={
            CONF_PORT: "manager://127.0.0.1:4201",
            CONF_ACCESS_TOKEN: "keep-me",
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)

    created: list[MagicMock] = []

    def _capture_velbus(*args: Any, **kwargs: Any) -> MagicMock:
        controller = MagicMock()
        controller.connect = AsyncMock()
        controller.stop = AsyncMock()
        controller.__init_kwargs__ = kwargs
        created.append(controller)
        return controller

    with patch(
        "homeassistant.components.velbus.config_flow.velbusaio.controller.Velbus",
        side_effect=_capture_velbus,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "192.168.0.10", CONF_PORT: 4201},
        )
    assert len(created) == 1
    assert created[0].__init_kwargs__["access_token"] == "keep-me"
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_ACCESS_TOKEN] == "keep-me"
    assert entry.data[CONF_PORT] == "manager://192.168.0.10:4201"


@pytest.mark.usefixtures("controller")
@pytest.mark.parametrize(
    ("inputParams", "expected"),
    [
        (
            {
                CONF_TLS: True,
                CONF_PASSWORD: "password",
            },
            "tls://password@velbus:6000",
        ),
        (
            {
                CONF_TLS: True,
                CONF_PASSWORD: "",
            },
            "tls://velbus:6000",
        ),
        ({CONF_TLS: True}, "tls://velbus:6000"),
        ({CONF_TLS: False}, "velbus:6000"),
    ],
)
async def test_user_network_succes(
    hass: HomeAssistant, inputParams: str, expected: str
) -> None:
    """Test user network config."""
    # inttial menu show
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result
    assert result.get("flow_id")
    assert result.get("type") is FlowResultType.MENU
    assert result.get("step_id") == "user"
    assert result.get("menu_options") == ["network", "manager", "usbselect"]
    # select the network option
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "network"},
    )
    assert result["type"] is FlowResultType.FORM
    # fill in the network form
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_HOST: "velbus",
            CONF_PORT: 6000,
            **inputParams,
        },
    )
    assert result
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {},
    )
    assert result
    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    data = result.get("data")
    assert data
    assert data[CONF_PORT] == expected


@pytest.mark.usefixtures("controller_connection_failed")
async def test_user_network_connect_failure(
    hass: HomeAssistant,
) -> None:
    """Test user network config."""
    # inttial menu show
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result
    assert result.get("flow_id")
    assert result.get("type") is FlowResultType.MENU
    assert result.get("step_id") == "user"
    assert result.get("menu_options") == ["network", "manager", "usbselect"]
    # select the network option
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "network"},
    )
    assert result["type"] is FlowResultType.FORM
    # fill in the network form
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_HOST: "velbus",
            CONF_PORT: 6000,
            CONF_TLS: True,
            CONF_PASSWORD: "password",
        },
    )
    assert result
    assert result.get("type") is FlowResultType.FORM
    assert result.get("errors") == {"host": "cannot_connect"}

    with patch("velbusaio.controller.Velbus", return_value=AsyncMock()):
        result = await hass.config_entries.flow.async_configure(
            result.get("flow_id"),
            {
                CONF_HOST: "velbus",
                CONF_PORT: 6000,
                CONF_TLS: True,
                CONF_PASSWORD: "password",
            },
        )
    assert result.get("step_id") == "vlp"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result.get("type") is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("controller_connection_failed")
async def test_user_usb_connect_failure(hass: HomeAssistant) -> None:
    """Test user usb step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "usbselect"},
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PORT: PORT_SERIAL,
        },
    )
    assert result
    assert result.get("type") is FlowResultType.FORM
    assert result.get("errors") == {"port": "cannot_connect"}

    with patch("velbusaio.controller.Velbus", return_value=AsyncMock()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_PORT: PORT_SERIAL,
            },
        )
    assert result.get("step_id") == "vlp"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result.get("type") is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("controller")
async def test_user_usb_success(hass: HomeAssistant) -> None:
    """Test user usb step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "usbselect"},
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PORT: PORT_SERIAL,
        },
    )
    assert result
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {},
    )
    assert result
    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    assert result.get("title") == "Velbus USB"
    data = result.get("data")
    assert data
    assert data[CONF_PORT] == PORT_SERIAL


@pytest.mark.usefixtures("controller")
async def test_vlp_step_no_modules(
    hass: HomeAssistant,
    mock_process_uploaded_file: MagicMock,
) -> None:
    """Test VLP step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "network"},
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_TLS: False,
            CONF_HOST: "192.168.88.9",
            CONF_PORT: 27015,
            CONF_PASSWORD: "",
        },
    )
    assert result
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"

    with (
        patch(
            "homeassistant.components.velbus.async_setup_entry",
            return_value=None,
        ),
        patch(
            "velbusaio.vlp_reader.VlpFile.read",
            AsyncMock(return_value=True),
        ),
        patch(
            "velbusaio.vlp_reader.VlpFile.get",
            return_value=[],
        ),
    ):
        file_id = mock_process_uploaded_file.file_id
        result = await hass.config_entries.flow.async_configure(
            result.get("flow_id"),
            {CONF_VLP_FILE: file_id[CONF_VLP_FILE]},
        )
        await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.FORM
    assert result.get("errors") == {CONF_VLP_FILE: "no_modules"}

    with (
        patch("velbusaio.vlp_reader.VlpFile.read", AsyncMock(return_value=True)),
        patch("velbusaio.vlp_reader.VlpFile.get", return_value=[1, 2, 3, 4]),
    ):
        result = await hass.config_entries.flow.async_configure(
            result.get("flow_id"),
            {CONF_VLP_FILE: file_id[CONF_VLP_FILE]},
        )
        await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("controller")
async def test_vlp_step_success(
    hass: HomeAssistant,
    mock_process_uploaded_file: MagicMock,
) -> None:
    """Test VLP step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "network"},
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_TLS: False,
            CONF_HOST: "192.168.88.9",
            CONF_PORT: 27015,
            CONF_PASSWORD: "",
        },
    )
    assert result
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"

    with (
        patch(
            "homeassistant.components.velbus.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch(
            "velbusaio.vlp_reader.VlpFile.read",
            AsyncMock(return_value=True),
        ),
        patch(
            "velbusaio.vlp_reader.VlpFile.get",
            return_value=[1, 2, 3, 4],
        ),
    ):
        file_id = mock_process_uploaded_file.file_id
        result = await hass.config_entries.flow.async_configure(
            result.get("flow_id"),
            {CONF_VLP_FILE: file_id[CONF_VLP_FILE]},
        )
        await hass.async_block_till_done()

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("controller")
async def test_reconfigure_step(
    hass: HomeAssistant,
    mock_process_uploaded_file: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Testcase for the reconfigure step."""
    await init_integration(hass, config_entry)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "network"

    # Submit the network step with the same host/port
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_TLS: False,
            CONF_HOST: "127.0.1.0.1",
            CONF_PORT: 3788,
            CONF_PASSWORD: "",
        },
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"

    with (
        patch(
            "velbusaio.vlp_reader.VlpFile.read",
            AsyncMock(return_value=True),
        ),
        patch(
            "velbusaio.vlp_reader.VlpFile.get",
            return_value=[1, 2, 3, 4],
        ),
    ):
        file_id = mock_process_uploaded_file.file_id
        result = await hass.config_entries.flow.async_configure(
            result.get("flow_id"),
            {CONF_VLP_FILE: file_id[CONF_VLP_FILE]},
        )
        await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("controller")
async def test_reconfigure_step_change_host_port(
    hass: HomeAssistant,
    mock_process_uploaded_file: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Testcase for the reconfigure step changing host and port."""
    await init_integration(hass, config_entry)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "network"

    # Submit the network step with a new host/port
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_TLS: False,
            CONF_HOST: "192.168.0.3",
            CONF_PORT: 3788,
            CONF_PASSWORD: "",
        },
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"

    with (
        patch(
            "velbusaio.vlp_reader.VlpFile.read",
            AsyncMock(return_value=True),
        ),
        patch(
            "velbusaio.vlp_reader.VlpFile.get",
            return_value=[1, 2, 3, 4],
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result.get("flow_id"),
            {},
        )
        await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_PORT] == "192.168.0.3:3788"


@pytest.mark.usefixtures("controller")
async def test_reconfigure_step_password_preserved(
    hass: HomeAssistant,
    mock_process_uploaded_file: MagicMock,
) -> None:
    """Test that an existing password is pre-filled and preserved during reconfigure."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PORT: "tls://secret@192.168.0.1:27015"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await entry.start_reconfigure_flow(hass)
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "network"
    # Verify the password is pre-filled in the suggested values
    assert result["data_schema"](
        {
            CONF_TLS: True,
            CONF_HOST: "192.168.0.1",
            CONF_PORT: 27015,
            CONF_PASSWORD: "secret",
        }
    )

    # Submit without changing the password
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_TLS: True,
            CONF_HOST: "192.168.0.1",
            CONF_PORT: 27015,
            CONF_PASSWORD: "secret",
        },
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"

    with (
        patch("velbusaio.vlp_reader.VlpFile.read", AsyncMock(return_value=True)),
        patch("velbusaio.vlp_reader.VlpFile.get", return_value=[1, 2, 3, 4]),
    ):
        result = await hass.config_entries.flow.async_configure(
            result.get("flow_id"),
            {},
        )
        await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_PORT] == "tls://secret@192.168.0.1:27015"


@pytest.mark.usefixtures("controller")
async def test_network_abort_if_already_setup(hass: HomeAssistant) -> None:
    """Test we abort if Velbus is already setup."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PORT: "127.0.0.1:3788"},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "network"},
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {
            CONF_TLS: False,
            CONF_HOST: "127.0.0.1",
            CONF_PORT: 3788,
            CONF_PASSWORD: "",
        },
    )
    assert result
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"


@pytest.mark.usefixtures("controller")
async def test_usb_reconfigure_flow(hass: HomeAssistant) -> None:
    """Reconfiguring a USB entry routes through usbselect and can change the serial port."""
    new_port = "/dev/ttyACME200"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result.get("step_id") == "usbselect"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PORT: new_port},
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_PORT] == new_port


@pytest.mark.usefixtures("controller")
async def test_usb_reconfigure_wrong_device(hass: HomeAssistant) -> None:
    """Reconfiguring a USB-discovered entry to another adapter is rejected."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)
    other_port = "/dev/ttyACME200"

    with patch(
        "homeassistant.components.velbus.config_flow.usb.async_scan_serial_ports",
        return_value=[
            USBDevice(
                device="/dev/serial/by-id/usb-Velbus-other",
                resolved_device=other_port,
                serial_number="5678",
                vid=VELBUS_USB_VID,
                pid=VELBUS_USB_PID,
                manufacturer="Velleman",
                description="Velbus VMB1USB",
            )
        ],
    ):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PORT: other_port},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert entry.data[CONF_PORT] == PORT_SERIAL


@pytest.mark.usefixtures("controller_connection_failed")
async def test_usb_reconfigure_cannot_connect_then_success(
    hass: HomeAssistant,
) -> None:
    """USB reconfigure can recover from a connection failure on retry."""
    new_port = "/dev/ttyACME200"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result.get("step_id") == "usbselect"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PORT: new_port},
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("errors") == {CONF_PORT: "cannot_connect"}

    with patch("velbusaio.controller.Velbus", return_value=AsyncMock()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PORT: new_port},
        )
    assert result.get("step_id") == "vlp"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_PORT] == new_port


@pytest.mark.usefixtures("controller")
async def test_usb_reconfigure_ignores_esphome_proxy_serial_metadata(
    hass: HomeAssistant,
) -> None:
    """ESPHome proxy scan metadata must not trigger the wrong_device check."""
    new_port = "/dev/ttyACME200"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.velbus.config_flow.usb.async_scan_serial_ports",
        return_value=[
            SerialDevice(
                device=new_port,
                resolved_device=None,
                serial_number="AA:BB:CC:DD:EE:FF-esphome",
                manufacturer="ESPHome",
                description="ESPHome Serial Proxy",
            )
        ],
    ):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PORT: new_port},
        )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"


@pytest.mark.usefixtures("controller")
async def test_usb_reconfigure_skips_wrong_device_when_serial_unknown(
    hass: HomeAssistant,
) -> None:
    """Reconfigure proceeds when the USB scan cannot resolve a serial number."""
    new_port = "/dev/ttyACME200"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.velbus.config_flow.usb.async_scan_serial_ports",
        return_value=[],
    ):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PORT: new_port},
        )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"


@pytest.mark.usefixtures("controller")
async def test_usb_reconfigure_skips_wrong_device_when_port_lacks_serial(
    hass: HomeAssistant,
) -> None:
    """Reconfigure proceeds when a matching port omits a USB serial number."""
    new_port = "/dev/ttyACME200"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.velbus.config_flow.usb.async_scan_serial_ports",
        return_value=[
            SerialDevice(
                device=new_port,
                resolved_device=None,
                serial_number=None,
                manufacturer="Velleman",
                description="Velbus VMB1USB",
            )
        ],
    ):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PORT: new_port},
        )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"


@pytest.mark.usefixtures("controller")
async def test_network_reconfigure_routes_password_prefixed_dsn(
    hass: HomeAssistant,
) -> None:
    """Non-TLS entries with a leading-slash password use the network reconfigure form."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        data={CONF_PORT: "/secret@192.168.0.1:27015"},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result.get("step_id") == "network"


@pytest.mark.usefixtures("controller")
async def test_usb_reconfigure_serial_from_by_id_device_path(
    hass: HomeAssistant,
) -> None:
    """Serial lookup matches the scan's advertised by-id path."""
    by_id_path = "/dev/serial/by-id/usb-Velbus_VMB1USB-1234"
    other_port = "/dev/ttyACME200"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.velbus.config_flow.usb.async_scan_serial_ports",
        return_value=[
            USBDevice(
                device=by_id_path,
                resolved_device=other_port,
                serial_number="5678",
                vid=VELBUS_USB_VID,
                pid=VELBUS_USB_PID,
                manufacturer="Velleman",
                description="Velbus VMB1USB",
            )
        ],
    ):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PORT: by_id_path},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"


@pytest.mark.usefixtures("controller")
async def test_flow_usb_rediscovery_aborts_when_port_used_by_other_entry(
    hass: HomeAssistant,
) -> None:
    """USB rediscovery does not steal a serial port configured for another entry."""
    other_port = "/dev/ttyACME101"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        title="Velbus USB manual",
        data={CONF_PORT: other_port, CONF_VLP_FILE: None},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USB},
        data=replace(DISCOVERY_INFO, device=other_port),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_PORT] == PORT_SERIAL


@pytest.mark.usefixtures("controller")
async def test_flow_usb_rediscovery_aborts_when_resolved_port_alias_in_use(
    hass: HomeAssistant,
) -> None:
    """USB rediscovery detects a port collision when paths differ by alias only."""
    other_port = "/dev/ttyACME101"
    discovery_path = "/dev/serial/by-id/usb-Velbus_VMB1USB-1234"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        title="Velbus USB manual",
        data={CONF_PORT: other_port, CONF_VLP_FILE: None},
    ).add_to_hass(hass)

    with patch(
        "homeassistant.components.velbus.config_flow.usb.async_scan_serial_ports",
        return_value=[
            SerialDevice(
                device=discovery_path,
                resolved_device=other_port,
                serial_number="1234",
                manufacturer="Velleman",
                description="Velbus VMB1USB",
            )
        ],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={CONF_SOURCE: SOURCE_USB},
            data=replace(DISCOVERY_INFO, device=discovery_path),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_PORT] == PORT_SERIAL


@pytest.mark.usefixtures("controller")
async def test_usb_reconfigure_wrong_device_via_resolved_by_path(
    hass: HomeAssistant,
) -> None:
    """Serial lookup resolves by-path aliases to the scanned adapter identity."""
    by_path = "/dev/serial/by-path/usb-Velbus_VMB1USB-5678"
    other_tty = "/dev/ttyACME200"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.velbus.config_flow.os.path.realpath",
            return_value=other_tty,
        ),
        patch(
            "homeassistant.components.velbus.config_flow.usb.async_scan_serial_ports",
            return_value=[
                USBDevice(
                    device="/dev/serial/by-id/usb-Velbus-other",
                    resolved_device=other_tty,
                    serial_number="5678",
                    vid=VELBUS_USB_VID,
                    pid=VELBUS_USB_PID,
                    manufacturer="Velleman",
                    description="Velbus VMB1USB",
                )
            ],
        ),
    ):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PORT: by_path},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"


@pytest.mark.usefixtures("controller")
async def test_usb_reconfigure_accepts_resolved_device_alias(
    hass: HomeAssistant,
) -> None:
    """Reconfiguring can select the resolved tty path for a known by-id adapter."""
    by_id_path = "/dev/serial/by-id/usb-Velbus_VMB1USB-1234"
    tty_path = "/dev/ttyACME200"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.velbus.config_flow.usb.async_scan_serial_ports",
        return_value=[
            SerialDevice(
                device=by_id_path,
                resolved_device=tty_path,
                serial_number="1234",
                manufacturer="Velleman",
                description="Velbus VMB1USB",
            )
        ],
    ):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PORT: tty_path},
        )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "vlp"


@pytest.mark.usefixtures("controller")
async def test_flow_usb_rediscovery_updates_port(hass: HomeAssistant) -> None:
    """USB rediscovery with a changed device path updates the existing entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=2,
        unique_id="1234",
        title="Velbus USB",
        data={CONF_PORT: PORT_SERIAL, CONF_VLP_FILE: None},
    )
    entry.add_to_hass(hass)
    discovery = replace(DISCOVERY_INFO, device="/dev/ttyACME101")

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USB},
        data=discovery,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_PORT] == "/dev/ttyACME101"


@pytest.mark.usefixtures("controller")
async def test_flow_usb(hass: HomeAssistant) -> None:
    """Test usb discovery flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USB},
        data=DISCOVERY_INFO,
    )
    assert result
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "discovery_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )
    assert result
    assert result["result"].unique_id == "1234"
    assert result.get("type") is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("controller")
async def test_usbselect_aborts_when_by_path_aliases_existing_tty(
    hass: HomeAssistant,
) -> None:
    """Duplicate detection resolves by-path symlinks before comparing identities."""
    by_path = "/dev/serial/by-path/usb-Velbus_VMB1USB-1234"
    tty = "/dev/ttyACME101"
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PORT: by_path, CONF_VLP_FILE: None},
    ).add_to_hass(hass)

    def _realpath(path: str) -> str:
        if path == by_path:
            return tty
        return path

    with (
        patch(
            "homeassistant.components.velbus.config_flow.os.path.realpath",
            side_effect=_realpath,
        ),
        patch(
            "homeassistant.components.velbus.config_flow.usb.async_scan_serial_ports",
            return_value=[
                SerialDevice(
                    device="/dev/serial/by-id/usb-Velbus_VMB1USB-1234",
                    resolved_device=tty,
                    serial_number="1234",
                    manufacturer="Velleman",
                    description="Velbus VMB1USB",
                )
            ],
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"next_step_id": "usbselect"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PORT: tty},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("controller")
async def test_flow_usb_if_already_setup(hass: HomeAssistant) -> None:
    """Test we abort if Velbus USB discovbery aborts in case it is already setup."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PORT: PORT_SERIAL},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result.get("flow_id"),
        {"next_step_id": "usbselect"},
    )
    assert result
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PORT: PORT_SERIAL,
        },
    )
    assert result
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"


@pytest.mark.usefixtures("controller_connection_failed")
async def test_flow_usb_failed(hass: HomeAssistant) -> None:
    """Test usb discovery flow with a failed velbus test."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USB},
        data=DISCOVERY_INFO,
    )
    assert result
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "cannot_connect"
