"""Define fixtures for Bosch Alarm tests."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

from bosch_alarm_mode2.const import PANEL_FAMILY, PanelFeature, PanelModel
from bosch_alarm_mode2.firmware import FirmwareCatalog
from bosch_alarm_mode2.panel import Area, Door, NetworkModule, Output, Panel, Point
from bosch_alarm_mode2.utils import Observable
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture

from homeassistant.components.bosch_alarm.const import (
    CONF_INSTALLER_CODE,
    CONF_USER_CODE,
    DOMAIN,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_PASSWORD,
    CONF_PORT,
)
from homeassistant.helpers.device_registry import format_mac


@pytest.fixture(
    params=[
        "solution_3000",
        "amax_3000",
        "b5512",
    ]
)
def model(request: pytest.FixtureRequest) -> Generator[str]:
    """Return every device."""
    return request.param


@pytest.fixture
def extra_config_entry_data(
    model: str, panel_model: PanelModel, config_flow_data: dict[str, Any]
) -> dict[str, Any]:
    """Return extra config entry data."""
    return {CONF_MODEL: panel_model.name} | config_flow_data


@pytest.fixture(params=[None])
def mac_address(request: pytest.FixtureRequest) -> str | None:
    """Return entity mac address."""
    return request.param


@pytest.fixture
def config_flow_data(model: str) -> dict[str, Any]:
    """Return extra config entry data."""
    if model == "solution_3000":
        return {CONF_USER_CODE: "1234"}
    if model == "amax_3000":
        return {CONF_INSTALLER_CODE: "1234", CONF_PASSWORD: "1234567890"}
    if model == "b5512":
        return {CONF_PASSWORD: "1234567890"}
    pytest.fail("Invalid model")


@pytest.fixture
def panel_model(model: str) -> PanelModel | None:
    """Return extra config entry data."""
    return {
        "solution_3000": PanelModel("Solution 3000", PANEL_FAMILY.SOLUTION),
        "amax_3000": PanelModel("AMAX 3000", PANEL_FAMILY.AMAX),
        "b5512": PanelModel("B5512 (US1B)", PANEL_FAMILY.B_SERIES),
    }.get(model)


@pytest.fixture
def supported_features(model: str) -> PanelFeature:
    """Return the features supported by the panel."""
    if model == "b5512":
        return PanelFeature.PART_ARM_INSTANT | PanelFeature.POINT_BYPASS
    return PanelFeature.PANIC_ALARM | PanelFeature.POINT_BYPASS


@pytest.fixture
def serial_number(model: str) -> str | None:
    """Return extra config entry data."""
    if model == "b5512":
        return "1234567890"
    return None


@pytest.fixture
def firmware_version(model: str) -> str:
    """Return the firmware version reported by the panel."""
    if model == "b5512":
        return "v3.14.12"
    return "1.0.0"


@pytest.fixture
def network_modules(model: str) -> list[NetworkModule]:
    """Return the network modules fitted to the panel."""
    if model == "solution_3000":
        return [NetworkModule(1, 0x3BC45B194AFB, "v2.0.0", "v3.13.218")]
    if model == "amax_3000":
        return [NetworkModule(1, 0x2D1A5B194C02, "v2.0.0", "v3.15.232")]
    return []


@pytest.fixture(autouse=True)
def mock_fetch_catalog() -> Generator[AsyncMock]:
    """Mock fetching the firmware catalog."""
    with patch(
        "homeassistant.components.bosch_alarm.coordinator.FirmwareCatalog.fetch",
        return_value=FirmwareCatalog(
            load_json_object_fixture("firmware_catalog.json", DOMAIN)
        ),
    ) as mock_fetch:
        yield mock_fetch


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.bosch_alarm.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def points() -> Generator[dict[int, Point]]:
    """Define a mocked door."""
    names = [
        "Window",
        "Door",
        "Motion Detector",
        "CO Detector",
        "Smoke Detector",
        "Glassbreak Sensor",
        "Bedroom",
    ]
    points = {}
    for i, name in enumerate(names):
        mock = AsyncMock(spec=Point)
        mock.name = name
        mock.status_observer = AsyncMock(spec=Observable)
        mock.is_open.return_value = False
        mock.is_normal.return_value = True
        mock.is_bypassed.return_value = False
        # Only the first point can be bypassed by the configured user.
        mock.is_bypassable.return_value = i == 0
        points[i] = mock
    return points


@pytest.fixture
def output() -> Generator[Output]:
    """Define a mocked output."""
    mock = AsyncMock(spec=Output)
    mock.name = "Output A"
    mock.status_observer = AsyncMock(spec=Observable)
    mock.is_active.return_value = False
    return mock


@pytest.fixture
def door() -> Generator[Door]:
    """Define a mocked door."""
    mock = AsyncMock(spec=Door)
    mock.name = "Main Door"
    mock.status_observer = AsyncMock(spec=Observable)
    mock.is_open.return_value = False
    mock.is_cycling.return_value = False
    mock.is_secured.return_value = False
    mock.is_locked.return_value = True
    return mock


@pytest.fixture
def area() -> Generator[Area]:
    """Define a mocked area."""
    mock = AsyncMock(spec=Area)
    mock.name = "Area1"
    mock.status_observer = AsyncMock(spec=Observable)
    mock.alarm_observer = AsyncMock(spec=Observable)
    mock.ready_observer = AsyncMock(spec=Observable)
    mock.alarms = []
    mock.alarms_ids = []
    mock.faults = 0
    mock.all_ready = True
    mock.part_ready = True
    mock.is_triggered.return_value = False
    mock.is_disarmed.return_value = True
    mock.is_armed.return_value = False
    mock.is_arming.return_value = False
    mock.is_pending.return_value = False
    mock.is_part_armed.return_value = False
    mock.is_all_armed.return_value = False
    return mock


@pytest.fixture
def mock_panel(
    area: AsyncMock,
    door: AsyncMock,
    output: AsyncMock,
    points: dict[int, AsyncMock],
    panel_model: str,
    serial_number: str | None,
    supported_features: PanelFeature,
    firmware_version: str,
    network_modules: list[NetworkModule],
) -> Generator[AsyncMock]:
    """Define a fixture to set up Bosch Alarm."""
    with (
        patch(
            "homeassistant.components.bosch_alarm.Panel", autospec=True
        ) as mock_panel,
        patch("homeassistant.components.bosch_alarm.config_flow.Panel", new=mock_panel),
    ):
        # Autospec turns the load selector constants into mocks.
        mock_panel.configure_mock(
            **{
                name: value
                for name, value in vars(Panel).items()
                if name.startswith("LOAD_")
            }
        )
        client = mock_panel.return_value
        client.areas = {1: area}
        client.doors = {1: door}
        client.outputs = {1: output}
        client.points = points
        client.model = panel_model
        client.supported_features = supported_features
        client.faults = []
        client.events = []
        client.panel_faults_ids = []
        client.firmware_version = firmware_version
        client.network_modules = network_modules
        client.protocol_version = "1.0.0"
        client.serial_number = serial_number
        client.connection_status_observer = AsyncMock(spec=Observable)
        client.faults_observer = AsyncMock(spec=Observable)
        client.history_observer = AsyncMock(spec=Observable)
        yield client


@pytest.fixture
def mock_config_entry(
    extra_config_entry_data: dict[str, Any],
    serial_number: str | None,
    mac_address: str | None,
) -> MockConfigEntry:
    """Mock config entry for bosch alarm."""
    data = {
        CONF_HOST: "0.0.0.0",
        CONF_PORT: 7700,
        CONF_MODEL: "bosch_alarm_test_data.model",
    }
    if mac_address:
        data[CONF_MAC] = format_mac(mac_address)
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=serial_number,
        entry_id="01JQ917ACKQ33HHM7YCFXYZX51",
        data=data | extra_config_entry_data,
    )
