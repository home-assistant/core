"""Fixtures for iZone integration tests."""

from collections.abc import AsyncGenerator, Callable, Generator, Iterable
from contextlib import contextmanager
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import ClientSession
from pizone import (
    Controller,
    ControllerEndpoint,
    DiscoveredEndpoints,
    DiscoveryService,
    EndpointVerifyError,
    UnpairedBridgeError,
    VerifyFailure,
    Zone,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.izone import discovery as izone_discovery
from homeassistant.components.izone.const import DOMAIN
from homeassistant.const import CONF_EXCLUDE, CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult, FlowResultType
from homeassistant.setup import async_setup_component
from homeassistant.util.network import is_ip_address

# The UID every bridge reports until an installer pairs it.
PLACEHOLDER_UID = "000000000"


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Create a mock config entry for iZone with a stored host."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="iZone 000000001",
        data={CONF_HOST: "192.0.2.1"},
        entry_id="test_entry_id",
        unique_id="000000001",
        version=2,
        minor_version=2,
    )


def create_mock_controller(
    device_uid: str = "000000001",
    device_ip: str = "192.0.2.1",
    sys_type: str = "iZone310",
    zones_total: int = 4,
    zone_ctrl: int = 1,
    ras_mode: str = "master",
    free_air_enabled: bool = False,
    free_air: bool = False,
    is_on: bool = True,
) -> Mock:
    """Create a mock Controller with configurable parameters."""
    controller = Mock(spec=Controller)
    controller.device_uid = device_uid
    controller.device_ip = device_ip
    controller.sys_type = sys_type
    controller.zones_total = zones_total
    controller.zone_ctrl = zone_ctrl
    controller.ras_mode = ras_mode
    controller.free_air_enabled = free_air_enabled
    controller.free_air = free_air
    controller.is_on = is_on
    controller.connected = True
    controller.bridge_connected = True
    controller.is_v2 = False
    controller.is_ipower = False
    # pizone reports FREE_AIR as the mode whenever free air is on.
    controller.mode = Controller.Mode.FREE_AIR if free_air else Controller.Mode.COOL
    controller.temp_setpoint = 24.0
    controller.control_setpoint_owner = None
    controller.control_setpoint = None
    controller.airflow_lock = False
    controller.airflow_min_lock = False
    controller.temp_return = 22.0
    controller.temp_supply = 16.0
    controller.temp_min = 15.0
    controller.temp_max = 30.0
    controller.fan = Controller.Fan.MED
    controller.fan_modes = [
        Controller.Fan.LOW,
        Controller.Fan.MED,
        Controller.Fan.HIGH,
        Controller.Fan.AUTO,
    ]
    controller.zones = []
    controller._system_settings = {
        "AirStreamDeviceUId": device_uid,
        "DeviceType": "ASH",
        "SysOn": "on" if is_on else "off",
        "SysMode": "cool",
        "SysFan": "med",
        "SleepTimer": 0,
        "Supply": "16.0",
        "Setpoint": "24.0",
        "Temp": "22.0",
        "RAS": ras_mode,
        "Tag1": "1 Example Street",
        "Tag2": "Exampleville",
        "CtrlZone": zone_ctrl,
        "EcoLock": "true",
        "EcoMax": "30.0",
        "EcoMin": "15.0",
        "NoOfConst": 0,
        "NoOfZones": zones_total,
        "SysType": sys_type,
        "FreeAir": "disabled"
        if not free_air_enabled
        else ("on" if free_air else "off"),
        "FanAuto": "3-speed",
    }
    controller.refresh_all = AsyncMock()
    controller.close = AsyncMock()
    controller.set_temp_setpoint = AsyncMock()
    controller.set_fan = AsyncMock()
    controller.set_on = AsyncMock()
    controller.set_mode = AsyncMock()
    controller.set_free_air = AsyncMock()

    def dump_state() -> dict:
        return {
            "device_uid": controller.device_uid,
            "device_ip": controller.device_ip,
            "connected": controller.connected,
            "bridge_connected": controller.bridge_connected,
            "is_v2": controller.is_v2,
            "is_ipower": controller.is_ipower,
            "fan_modes": [
                fan.value if hasattr(fan, "value") else fan
                for fan in controller.fan_modes
            ],
            "system_settings": dict(controller._system_settings),
            "zones": [zone.dump_state() for zone in controller.zones],
            "power": None,
        }

    controller.dump_state = dump_state
    return controller


def create_mock_endpoint(
    uid: str = "000000001",
    host: str = "192.0.2.1",
) -> ControllerEndpoint:
    """Create a ControllerEndpoint for config-flow discovery patches."""
    return ControllerEndpoint(uid=uid, host=host)


def endpoint_from_controller(controller: Mock) -> ControllerEndpoint:
    """Map a mock controller's uid/ip into a ControllerEndpoint."""
    return ControllerEndpoint(uid=controller.device_uid, host=controller.device_ip)


def create_mock_zone(
    index: int = 0,
    name: str = "Zone",
    temp_current: float | None = 22.5,
    temp_setpoint: float = 24.0,
    zone_type: Zone.Type = Zone.Type.AUTO,
    damper_position: int | None = 50,
    sensor_type: Zone.SensorType | None = Zone.SensorType.WIRELESS,
    rf_signal: Zone.RfSignal | None = Zone.RfSignal.FULL,
    battery_level: Zone.BatteryLevel | None = Zone.BatteryLevel.FULL,
    damper_fault: bool | None = False,
    sensor_fault: bool | None = False,
) -> Mock:
    """Create a mock Zone with configurable parameters."""
    zone = Mock(spec=Zone)
    zone.index = index
    zone.name = name
    zone.type = zone_type
    zone.mode = Zone.Mode.AUTO
    zone.temp_current = temp_current
    zone.temp_setpoint = temp_setpoint
    zone.airflow_min = 0
    zone.airflow_max = 100
    zone.damper_position = damper_position
    zone.sensor_type = sensor_type
    zone.rf_signal = rf_signal
    zone.battery_level = battery_level
    zone.damper_fault = damper_fault
    zone.sensor_fault = sensor_fault
    zone._zone_data = {
        "AirStreamDeviceUId": "000000001",
        "Id": 0,
        "Index": index,
        "Name": name,
        "Type": zone_type.value,
        "Mode": "auto",
        "SetPoint": temp_setpoint,
        "Temp": temp_current if temp_current is not None else 0,
        "MaxAir": 100,
        "MinAir": 0,
        "Const": 255,
        "ConstA": "false",
        "DmpFlt": "false",
        "Master": "false",
        "iSense": "false",
    }
    zone.set_airflow_min = AsyncMock()
    zone.set_airflow_max = AsyncMock()
    zone.set_temp_setpoint = AsyncMock()
    zone.set_mode = AsyncMock()

    def dump_state() -> dict:
        return dict(zone._zone_data)

    zone.dump_state = dump_state
    return zone


@contextmanager
def patch_discovered_controllers(
    controllers: Mock | dict[str, Mock] | Iterable[Mock],
) -> Generator[tuple[AsyncMock, AsyncMock, AsyncMock]]:
    """Patch discovery helpers using mock controllers' uid/ip.

    User Search notes each controller onto the Discovered shelf.
    """
    if isinstance(controllers, dict):
        ctrl_list = list(controllers.values())
    elif isinstance(controllers, Mock):
        ctrl_list = [controllers]
    else:
        ctrl_list = list(controllers)
    endpoints = {
        controller.device_uid: endpoint_from_controller(controller)
        for controller in ctrl_list
    }

    async def _discover_all(
        hass: HomeAssistant,
    ) -> dict[str, ControllerEndpoint]:
        return dict(endpoints)

    async def _search(hass: HomeAssistant) -> None:
        for endpoint in endpoints.values():
            izone_discovery.async_note_integration_discovery(hass, endpoint)

    async def _discover_one(hass: HomeAssistant, uid: str) -> ControllerEndpoint | None:
        return endpoints.get(uid)

    async def _discover_by_host(hass: HomeAssistant, host: str) -> ControllerEndpoint:
        if (
            endpoint := next((ep for ep in endpoints.values() if ep.host == host), None)
        ) is None:
            raise EndpointVerifyError(host, VerifyFailure.NO_REPLY)
        return endpoint

    mock_discover_all = AsyncMock(side_effect=_discover_all)
    mock_search = AsyncMock(side_effect=_search)
    mock_discover_one = AsyncMock(side_effect=_discover_one)
    mock_discover_by_host = AsyncMock(side_effect=_discover_by_host)
    with (
        patch(
            "homeassistant.components.izone.discovery.async_discover_all_endpoints",
            new=mock_discover_all,
        ),
        patch(
            "homeassistant.components.izone.discovery.async_search",
            new=mock_search,
        ),
        patch(
            "homeassistant.components.izone.discovery.async_discover_endpoint",
            new=mock_discover_one,
        ),
        patch(
            "homeassistant.components.izone.discovery.async_discover_by_host",
            new=mock_discover_by_host,
        ),
    ):
        yield mock_discover_all, mock_discover_one, mock_search


class MockDiscovery:
    """Mocked pizone discovery, with the controllers it can find on the LAN.

    Offers a controller when pizone does: once it passes the HTTP check, when its
    address changes, and on every ``discover_all``. A plain scan doesn't offer a
    controller again.
    """

    def __init__(self) -> None:
        """Start with an empty LAN and no discovery service."""
        self.controllers: dict[str, str] = {}
        """IP address of each controller by UID; all of them answer a broadcast."""
        self.names: dict[str, str] = {}
        """IP address by host name."""
        self.failures: dict[str, VerifyFailure] = {}
        """Why an IP address fails the HTTP check."""

        self._known: dict[str, str] = {}
        self._on_endpoint_discovered: Callable[[ControllerEndpoint], None]
        self.service = Mock(spec=DiscoveryService)
        self.service.scan.side_effect = self.scan
        self.service.discover_all.side_effect = self.discover_all
        self.service.discover_by_uid.side_effect = self._discover_by_uid
        self.service.discover_by_host.side_effect = self.discover_by_host
        self.create_discovery = AsyncMock(side_effect=self._create_discovery)

    async def _create_discovery(
        self,
        *,
        on_endpoint_discovered: Callable[[ControllerEndpoint], None],
        session: ClientSession,
    ) -> Mock:
        self._known.clear()
        self._on_endpoint_discovered = on_endpoint_discovered
        return self.service

    def _verified(self, uid: str, host: str) -> ControllerEndpoint:
        """Record a controller that passed the HTTP check, offering it if new."""
        endpoint = ControllerEndpoint(uid, host)
        if self._known.get(uid) != host:
            self._known[uid] = host
            self._on_endpoint_discovered(endpoint)
        return endpoint

    async def scan(self) -> None:
        """Receive a broadcast reply from every controller."""
        for uid, host in self.controllers.items():
            if uid != PLACEHOLDER_UID and host not in self.failures:
                self._verified(uid, host)

    async def discover_all(self) -> DiscoveredEndpoints:
        """Scan, then offer the controllers that were already known again."""
        already_known = self._known.copy()
        await self.scan()
        endpoints = [ControllerEndpoint(*item) for item in self._known.items()]
        for endpoint in endpoints:
            if already_known.get(endpoint.uid) == endpoint.host:
                self._on_endpoint_discovered(endpoint)
        return DiscoveredEndpoints(endpoints)

    async def _discover_by_uid(self, uid: str) -> ControllerEndpoint | None:
        if uid not in self._known:
            await self.scan()
        if uid in self._known:
            return ControllerEndpoint(uid, self._known[uid])
        if (host := self.controllers.get(uid)) is None:
            return None
        raise EndpointVerifyError(host, self.failures[host], uid=uid)

    async def discover_by_host(self, host: str) -> ControllerEndpoint:
        """Check one address or name, recording the controller that answers."""
        address = host if is_ip_address(host) else self.names.get(host)
        if address is None:
            raise EndpointVerifyError(host, VerifyFailure.UNRESOLVED)
        if address in self.failures:
            raise EndpointVerifyError(host, self.failures[address])
        for uid, controller_host in self.controllers.items():
            if controller_host == address:
                if uid == PLACEHOLDER_UID:
                    raise UnpairedBridgeError("unpaired")
                return self._verified(uid, address)
        raise EndpointVerifyError(host, VerifyFailure.NO_REPLY)


@pytest.fixture
def mock_discovery() -> Generator[MockDiscovery]:
    """Mock pizone discovery; tests set which controllers it can find."""
    discovery = MockDiscovery()
    with patch(
        "homeassistant.components.izone.discovery.pizone.create_discovery",
        new=discovery.create_discovery,
    ):
        yield discovery


async def async_start_user_discover(
    hass: HomeAssistant, result: FlowResult
) -> FlowResult:
    """Select Search from the user menu and return the progress step."""
    if result["type"] is FlowResultType.MENU:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "discover"}
        )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "discover"
    return result


async def async_finish_user_discover(
    hass: HomeAssistant, result: FlowResult
) -> FlowResult:
    """Advance a user Search flow past the menu and SHOW_PROGRESS discover."""
    result = await async_start_user_discover(hass, result)
    await hass.async_block_till_done(wait_background_tasks=True)
    return await hass.config_entries.flow.async_configure(result["flow_id"])


async def async_choose_manual_host(
    hass: HomeAssistant, result: FlowResult
) -> FlowResult:
    """Select Enter host from the user menu."""
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "manual_host"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    return result


async def async_follow_user_handoff(
    hass: HomeAssistant, result: FlowResult
) -> FlowResult:
    """Follow Search handoff into the shelf confirm form."""
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "continue_setup"
    next_flow = result["next_flow"]
    assert next_flow is not None
    _flow_type, flow_id = next_flow
    result = await hass.config_entries.flow.async_configure(flow_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    return result


async def async_load_yaml_exclude(hass: HomeAssistant, *uids: str) -> None:
    """Load deprecated YAML exclude config through the integration setup path."""
    with (
        patch(
            "homeassistant.components.izone.async_setup_entry",
            return_value=None,
        ),
        patch(
            "homeassistant.components.izone.discovery.async_ensure_discovery",
            new=AsyncMock(return_value=Mock(spec=DiscoveryService)),
        ),
    ):
        assert await async_setup_component(
            hass, DOMAIN, {DOMAIN: {CONF_EXCLUDE: list(uids)}}
        )
        await hass.async_block_till_done()


@pytest.fixture
def mock_entry_setup() -> Generator[None]:
    """Skip full entry setup/unload for config-flow create-entry tests."""
    with (
        patch(
            "homeassistant.components.izone.async_setup_entry",
            return_value=None,
        ),
        patch(
            "homeassistant.components.izone.async_unload_entry",
            return_value=None,
        ),
    ):
        yield


@pytest.fixture
def mock_zones() -> list[Mock]:
    """Create a list of mock zones."""
    return [create_mock_zone(index=0, name="Living Room")]


@pytest.fixture
def mock_controller(mock_zones: list[Mock]) -> Mock:
    """Create a mock controller with zones attached."""
    controller = create_mock_controller(
        device_uid="000000001",
        device_ip="192.0.2.1",
        ras_mode="master",
        zone_ctrl=1,
        zones_total=1,
    )
    controller.zones = mock_zones
    return controller


@pytest.fixture
def mock_discovery_service(mock_controller: Mock) -> Mock:
    """Return a mock pizone DiscoveryService wired for entry setup."""
    service = Mock(spec=DiscoveryService)
    service.scan = AsyncMock()
    service.close = AsyncMock()
    service.discover_all = AsyncMock(
        return_value=[endpoint_from_controller(mock_controller)]
    )
    service.discover_by_uid = AsyncMock(
        return_value=endpoint_from_controller(mock_controller)
    )
    service.create_controller = AsyncMock(return_value=mock_controller)

    def dump_state() -> dict:
        return {
            "closed": False,
            "udp_bound": True,
            "claimed": [
                {
                    "uid": mock_controller.device_uid,
                    "host": mock_controller.device_ip,
                }
            ],
            "known": [],
            "recent_udp": [
                {
                    "source_ip": mock_controller.device_ip,
                    "source_port": 12107,
                    "received_at": "2026-07-25T14:37:00.257385+00:00",
                    "message": (
                        f"ASPort_12107,Mac_{mock_controller.device_uid},"
                        f"IP_{mock_controller.device_ip},iZoneV2"
                    ),
                    "uid": mock_controller.device_uid,
                    "host": mock_controller.device_ip,
                    "tags": ["iZoneV2"],
                }
            ],
        }

    service.dump_state = dump_state
    return service


@pytest.fixture
def mock_create_discovery(
    mock_discovery_service: Mock,
) -> Generator[AsyncMock]:
    """Patch pizone.create_discovery to return the mock discovery service."""
    with patch(
        "homeassistant.components.izone.discovery.pizone.create_discovery",
        new=AsyncMock(return_value=mock_discovery_service),
    ) as mock_create:
        yield mock_create


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms to load in integration tests."""
    return [Platform.CLIMATE]


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    platforms: list[Platform],
) -> AsyncGenerator[MockConfigEntry]:
    """Set up the iZone integration with a mocked discovery/controller stack."""
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.izone.PLATFORMS", platforms):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        yield mock_config_entry
