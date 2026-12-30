"""Global fixtures for Roborock integration."""

import asyncio
from collections.abc import Callable, Generator
from copy import deepcopy
from dataclasses import asdict
import logging
import pathlib
import tempfile
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from roborock import (
    CleaningMode,
    CleanRoutes,
    HomeDataRoom,
    MultiMapsListMapInfo,
    RoborockCategory,
    VacuumModes,
    WaterModes,
)
from roborock.data import (
    CombinedMapInfo,
    DnDTimer,
    DyadError,
    HomeDataDevice,
    HomeDataProduct,
    NamedRoomMapping,
    NetworkInfo,
    RoborockBase,
    RoborockDockDustCollectionModeCode,
    RoborockDyadStateCode,
    ValleyElectricityTimer,
    WorkStatusMapping,
    ZeoError,
    ZeoState,
)
from roborock.data.b01_q7.b01_q7_containers import Q7MapListEntry
from roborock.data.v1.v1_containers import StatusV2
from roborock.device_features import RoborockDockFeatures
from roborock.devices.device import RoborockDevice
from roborock.devices.device_manager import DeviceManager
from roborock.devices.traits.b01 import Q7PropertiesApi
from roborock.devices.traits.b01.q10.status import StatusTrait as Q10StatusTrait
from roborock.devices.traits.common import DpsDataConverter
from roborock.devices.traits.v1 import PropertiesApi
from roborock.devices.traits.v1.clean_summary import CleanSummaryTrait
from roborock.devices.traits.v1.command import CommandTrait
from roborock.devices.traits.v1.common import V1TraitMixin
from roborock.devices.traits.v1.consumeable import ConsumableTrait
from roborock.devices.traits.v1.device_features import DeviceFeaturesTrait
from roborock.devices.traits.v1.do_not_disturb import DoNotDisturbTrait
from roborock.devices.traits.v1.dust_collection_mode import DustCollectionModeTrait
from roborock.devices.traits.v1.home import HomeTrait
from roborock.devices.traits.v1.map_content import MapContent, MapContentTrait
from roborock.devices.traits.v1.maps import MapsTrait
from roborock.devices.traits.v1.network_info import NetworkInfoTrait
from roborock.devices.traits.v1.routines import RoutinesTrait
from roborock.devices.traits.v1.smart_wash_params import SmartWashParamsTrait
from roborock.devices.traits.v1.status import StatusTrait
from roborock.devices.traits.v1.valley_electricity_timer import (
    ValleyElectricityTimerTrait,
)
from roborock.devices.traits.v1.volume import SoundVolumeTrait
from roborock.devices.traits.v1.wash_towel_mode import WashTowelModeTrait
from roborock.map.b01_q10_map_parser import Q10Room
from roborock.roborock_message import (
    RoborockDataProtocol,
    RoborockDyadDataProtocol,
    RoborockZeoProtocol,
)
from vacuum_map_parser_base.map_data import MapData

from homeassistant.components.roborock.const import (
    CONF_BASE_URL,
    CONF_USER_DATA,
    DOMAIN,
)
from homeassistant.const import CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant

from .mock_data import (
    BASE_URL,
    CLEAN_RECORD,
    CLEAN_SUMMARY,
    CONSUMABLE,
    DND_TIMER,
    HOME_DATA,
    MAP_DATA,
    MULTI_MAP_LIST,
    NETWORK_INFO_BY_DEVICE,
    Q7_B01_PROPS,
    Q10_STATUS,
    ROBOROCK_RRUID,
    ROOM_MAPPING,
    SCENES,
    STATUS,
    USER_DATA,
    USER_EMAIL,
    VALLEY_ELECTRICITY_TIMER,
)

_LOGGER = logging.getLogger(__name__)


DYAD_VALUES: dict[RoborockDyadDataProtocol, Any] = {
    RoborockDyadDataProtocol.STATUS: RoborockDyadStateCode.drying.name,
    RoborockDyadDataProtocol.POWER: 100,
    RoborockDyadDataProtocol.MESH_LEFT: 111,
    RoborockDyadDataProtocol.BRUSH_LEFT: 222,
    RoborockDyadDataProtocol.ERROR: DyadError.none.name,
    RoborockDyadDataProtocol.TOTAL_RUN_TIME: 213,
}


def create_dyad_trait() -> Mock:
    """Create dyad trait for A01 devices."""
    dyad_trait = AsyncMock()
    dyad_trait.add_update_listener = Mock(return_value=Mock())
    dyad_trait.values = dict(DYAD_VALUES)
    dyad_trait._values = dict(DYAD_VALUES)
    dyad_trait.as_dict = Mock(
        return_value={protocol.name: value for protocol, value in DYAD_VALUES.items()}
    )
    dyad_trait.last_message_time = None
    return dyad_trait


def create_zeo_trait() -> Mock:
    """Create zeo trait for A01 devices."""
    zeo_trait = AsyncMock()
    zeo_values = {
        RoborockZeoProtocol.STATE: ZeoState.drying.name,
        RoborockZeoProtocol.COUNTDOWN: 0,
        RoborockZeoProtocol.WASHING_LEFT: 253,
        RoborockZeoProtocol.ERROR: ZeoError.none.name,
        RoborockZeoProtocol.TIMES_AFTER_CLEAN: 5,
        RoborockZeoProtocol.DETERGENT_EMPTY: 0,
        RoborockZeoProtocol.SOFTENER_EMPTY: 0,
        RoborockZeoProtocol.DETERGENT_TYPE: 2,
        RoborockZeoProtocol.SOFTENER_TYPE: 2,
        RoborockZeoProtocol.MODE: 0,
        RoborockZeoProtocol.PROGRAM: 1,
        RoborockZeoProtocol.TEMP: 1,
        RoborockZeoProtocol.RINSE_TIMES: 1,
        RoborockZeoProtocol.SPIN_LEVEL: 5,
        RoborockZeoProtocol.DRYING_MODE: 3,
        RoborockZeoProtocol.SOUND_SET: False,
    }
    zeo_trait.query_values.return_value = zeo_values
    zeo_trait.values = dict(zeo_values)
    zeo_trait._values = dict(zeo_values)
    zeo_trait.as_dict = Mock(
        return_value={protocol.name: value for protocol, value in zeo_values.items()}
    )
    return zeo_trait


def create_b01_q7_trait() -> Mock:
    """Create B01 Q7 trait for B01 devices."""
    b01_trait = AsyncMock()
    b01_trait._props_data = deepcopy(Q7_B01_PROPS)

    async def query_values_side_effect(protocols):
        return b01_trait._props_data

    b01_trait.query_values = AsyncMock(side_effect=query_values_side_effect)

    # Add API methods that update the state when called
    async def start_clean_side_effect():
        b01_trait._props_data.status = WorkStatusMapping.SWEEP_MOPING

    async def pause_clean_side_effect():
        b01_trait._props_data.status = WorkStatusMapping.PAUSED

    async def stop_clean_side_effect():
        b01_trait._props_data.status = WorkStatusMapping.WAITING_FOR_ORDERS

    async def return_to_dock_side_effect():
        b01_trait._props_data.status = WorkStatusMapping.DOCKING

    b01_trait.start_clean = AsyncMock(side_effect=start_clean_side_effect)
    b01_trait.pause_clean = AsyncMock(side_effect=pause_clean_side_effect)
    b01_trait.stop_clean = AsyncMock(side_effect=stop_clean_side_effect)
    b01_trait.return_to_dock = AsyncMock(side_effect=return_to_dock_side_effect)
    b01_trait.find_me = AsyncMock()
    b01_trait.set_fan_speed = AsyncMock()
    b01_trait.set_mode = AsyncMock()
    b01_trait.set_clean_path_preference = AsyncMock()
    b01_trait.set_water_level = AsyncMock()
    b01_trait.send = AsyncMock()
    b01_trait.map_content.image_content = b"\x89PNG-q7"
    attach_update_listeners(b01_trait.map_content)
    return b01_trait


def seed_q7_map(
    api: Q7PropertiesApi,
    entries: list[tuple[int | None, bool | None]],
    room_names: dict[int, str] | None = None,
    image_content: bytes | None = None,
) -> None:
    """Seed Q7 map traits, deriving the current map like the library does.

    Mirrors Q7MapList.current_map_id: prefers the entry marked current,
    otherwise falls back to the first entry.
    """
    api.map.map_list = [Q7MapListEntry(id=map_id, cur=cur) for map_id, cur in entries]
    current_map_id = next(
        (map_id for map_id, cur in entries if cur),
        entries[0][0] if entries else None,
    )
    api.map.current_map_id = current_map_id if isinstance(current_map_id, int) else None
    if room_names is not None:
        map_data = MapData()
        map_data.additional_parameters = {"room_names": room_names}
        api.map_content.map_data = map_data
    if image_content is not None:
        api.map_content.image_content = image_content


def attach_update_listeners(trait: Mock) -> Callable[[], None]:
    """Give a mock Q10 trait working add_update_listener support.

    Returns a callback that notifies all currently registered listeners,
    mimicking a push update from the device.
    """
    listeners: list[Callable[[], None]] = []

    def add_update_listener(cb: Callable[[], None]) -> Callable[[], None]:
        listeners.append(cb)
        return lambda: listeners.remove(cb)

    trait.add_update_listener = Mock(side_effect=add_update_listener)

    def notify() -> None:
        for cb in listeners:
            cb()

    return notify


def make_q10_switch_trait(
    on_change: Callable[[bool], None] | None = None,
) -> AsyncMock:
    """Create a mock Q10 switch-like trait (is_on / enable / disable)."""
    trait = AsyncMock()
    trait.is_on = True
    notify = attach_update_listeners(trait)

    def _set(value: bool) -> None:
        trait.is_on = value
        if on_change is not None:
            on_change(value)
        notify()

    trait.enable = AsyncMock(side_effect=lambda: _set(True))
    trait.disable = AsyncMock(side_effect=lambda: _set(False))
    return trait


def create_b01_q10_trait() -> Mock:
    """Create B01 Q10 trait for Q10 devices.

    Uses a real StatusTrait instance so that add_update_listener and
    update_from_dps work without manual mocking.
    """
    q10_trait = AsyncMock()

    # Use the real StatusTrait so listeners and update_from_dps work natively
    status = Q10StatusTrait()
    status_data = deepcopy(Q10_STATUS)
    for attr_name, value in vars(status_data).items():
        if not attr_name.startswith("_"):
            setattr(status, attr_name, value)
    status.not_disturb = True
    q10_trait.status = status

    q10_trait.vacuum = AsyncMock()
    q10_trait.command = AsyncMock()
    q10_trait.refresh = AsyncMock()
    q10_trait.do_not_disturb = make_q10_switch_trait(
        on_change=lambda value: setattr(q10_trait.status, "not_disturb", value)
    )
    q10_trait.child_lock = make_q10_switch_trait()
    q10_trait.dust_collection = make_q10_switch_trait()
    # The button light trait is write-only (enable/disable, no is_on)
    q10_trait.button_light = Mock(spec=["enable", "disable"])
    q10_trait.button_light.enable = AsyncMock()
    q10_trait.button_light.disable = AsyncMock()

    q10_trait.volume = AsyncMock()
    q10_trait.volume.volume = 50
    volume_notify = attach_update_listeners(q10_trait.volume)

    async def _set_volume(volume: int) -> None:
        q10_trait.volume.volume = volume
        volume_notify()

    q10_trait.volume.set_volume = AsyncMock(side_effect=_set_volume)
    q10_trait.map = Mock()
    q10_trait.map.current_room = None
    q10_trait.map.image_content = b"\x89PNG-q10"
    q10_trait.map.rooms = [
        Q10Room(id=9, raw_name="rr_bedroom", pixel_value=36, pixel_count=100),
        Q10Room(id=10, raw_name="rr_living_room", pixel_value=40, pixel_count=200),
    ]
    q10_trait.map.as_dict = Mock(
        return_value={"rooms": [room.as_dict() for room in q10_trait.map.rooms]}
    )
    # Mirror Q10PropertiesApi.as_dict, which only serializes RoborockBase traits.
    q10_trait.as_dict = Mock(
        return_value={"status": status.as_dict(), "map": q10_trait.map.as_dict()}
    )
    return q10_trait


@pytest.fixture(name="bypass_api_client_fixture")
def bypass_api_client_fixture() -> None:
    """Skip calls to the API client."""
    base_url_future = asyncio.Future()
    base_url_future.set_result(BASE_URL)

    with (
        patch(
            "homeassistant.components.roborock.config_flow.RoborockApiClient.base_url",
            new_callable=PropertyMock,
            return_value=base_url_future,
        ),
    ):
        yield


class FakeDevice(RoborockDevice):
    """A fake device that returns a list of devices."""

    is_connected: bool = True
    is_local_connected: bool = True

    def __init__(
        self,
        device_info: HomeDataDevice,
        product: HomeDataProduct,
    ) -> None:
        """Initialize the FakeDevice."""
        super().__init__(device_info, product, Mock(), Mock())

    async def close(self) -> None:
        """Close the device."""


def set_trait_attributes(
    trait: AsyncMock,
    dataclass_template: RoborockBase,
    init_none: bool = False,
) -> None:
    """Set attributes on a mock roborock trait."""
    template_copy = deepcopy(dataclass_template)
    for attr_name in dir(template_copy):
        if attr_name.startswith("_"):
            continue
        attr_value = getattr(template_copy, attr_name) if not init_none else None
        setattr(trait, attr_name, attr_value)


def make_mock_trait(
    trait_spec: type[V1TraitMixin] | None = None,
    dataclass_template: RoborockBase | None = None,
) -> AsyncMock:
    """Create a mock roborock trait."""
    trait = AsyncMock(spec=trait_spec or V1TraitMixin)
    if dataclass_template is not None:
        # Copy all attributes and property methods (e.g. computed properties)
        # on the first call to refresh(). The object starts uninitialized.
        set_trait_attributes(trait, dataclass_template, init_none=True)

    async def refresh() -> None:
        if dataclass_template is not None:
            set_trait_attributes(trait, dataclass_template)

    trait.refresh = AsyncMock(side_effect=refresh)
    return trait


def make_mock_status_trait() -> AsyncMock:
    """Create a mock status trait that also accepts pushed DPS updates."""
    trait = make_mock_trait(trait_spec=StatusTrait, dataclass_template=STATUS)
    notify = attach_update_listeners(trait)
    converter = DpsDataConverter.from_dataclass(StatusV2)

    def update_from_dps(decoded_dps: dict[RoborockDataProtocol, Any]) -> None:
        if converter.update_from_dps(trait, decoded_dps):
            notify()

    trait.update_from_dps = Mock(side_effect=update_from_dps)
    return trait


def make_mock_switch(
    trait_spec: type[V1TraitMixin] | None = None,
    dataclass_template: RoborockBase | None = None,
) -> AsyncMock:
    """Create a mock roborock switch trait."""
    trait = make_mock_trait(
        trait_spec=trait_spec,
        dataclass_template=dataclass_template,
    )
    trait.is_on = True
    trait.enable = AsyncMock()
    trait.enable.side_effect = lambda: setattr(trait, "is_on", True)
    trait.disable = AsyncMock()
    trait.disable.side_effect = lambda: setattr(trait, "is_on", False)
    return trait


def make_dnd_timer(dataclass_template: RoborockBase) -> DoNotDisturbTrait:
    """Create a DoNotDisturbTrait for testing."""
    dnd_trait = DoNotDisturbTrait(**asdict(dataclass_template))

    async def set_dnd_timer(timer: DnDTimer) -> None:
        dnd_trait.start_hour = timer.start_hour
        dnd_trait.start_minute = timer.start_minute
        dnd_trait.end_hour = timer.end_hour
        dnd_trait.end_minute = timer.end_minute
        dnd_trait.enabled = timer.enabled

    dnd_trait.set_dnd_timer = AsyncMock(side_effect=set_dnd_timer)
    dnd_trait.enable = AsyncMock(side_effect=lambda: setattr(dnd_trait, "enabled", 1))
    dnd_trait.disable = AsyncMock(side_effect=lambda: setattr(dnd_trait, "enabled", 0))
    dnd_trait.refresh = AsyncMock()
    return dnd_trait


def make_valley_electric_timer(
    dataclass_template: RoborockBase,
) -> ValleyElectricityTimerTrait:
    """Create a ValleyElectricityTimerTrait for testing."""
    valley_electric_timer_trait = ValleyElectricityTimerTrait(
        **asdict(dataclass_template)
    )

    async def set_timer(timer: ValleyElectricityTimer) -> None:
        valley_electric_timer_trait.start_hour = timer.start_hour
        valley_electric_timer_trait.start_minute = timer.start_minute
        valley_electric_timer_trait.end_hour = timer.end_hour
        valley_electric_timer_trait.end_minute = timer.end_minute
        valley_electric_timer_trait.enabled = timer.enabled

    valley_electric_timer_trait.set_timer = AsyncMock(side_effect=set_timer)
    valley_electric_timer_trait.enable = AsyncMock(
        side_effect=lambda: setattr(valley_electric_timer_trait, "enabled", 1)
    )
    valley_electric_timer_trait.disable = AsyncMock(
        side_effect=lambda: setattr(valley_electric_timer_trait, "enabled", 0)
    )
    valley_electric_timer_trait.refresh = AsyncMock()
    return valley_electric_timer_trait


def make_home_trait(
    map_info: list[MultiMapsListMapInfo],
    current_map: int | None,
    room_mapping: dict[int, int],
    rooms: list[HomeDataRoom],
) -> AsyncMock:
    """Create a mock roborock home trait."""
    home_trait = make_mock_trait(trait_spec=HomeTrait)
    home_map_info = {
        map_data.map_flag: CombinedMapInfo(
            name=map_data.name,
            map_flag=map_data.map_flag,
            rooms=[
                NamedRoomMapping(
                    segment_id=room_mapping[room.id],
                    iot_id=room.id,
                    raw_name=room.name,
                )
                for room in rooms
            ],
        )
        for map_data in map_info
    }
    home_map_content = {
        map_data.map_flag: MapContent(
            image_content=b"\x89PNG-001", map_data=deepcopy(MAP_DATA)
        )
        for map_data in map_info
    }
    home_trait.home_map_info = home_map_info
    home_trait.current_map_data = home_map_info[current_map]
    home_trait.home_map_content = home_map_content
    notify = attach_update_listeners(home_trait)
    home_trait.refresh.side_effect = notify
    return home_trait


def make_device_features() -> Mock:
    """Create fake device features."""
    device_features = MagicMock(spec=DeviceFeaturesTrait)
    device_features.is_supported_drying = True
    device_features.is_support_water_mode = True
    device_features.is_support_clean_estimate = True
    device_features.is_clean_route_setting_supported = True
    device_features.is_field_supported.return_value = True
    device_features.dock_features = RoborockDockFeatures.from_dock_type(
        STATUS.dock_type
    )
    return device_features


def create_v1_properties(network_info: NetworkInfo) -> AsyncMock:
    """Create v1 properties for each fake device."""
    v1_properties = AsyncMock(spec=PropertiesApi)
    v1_properties.status = make_mock_status_trait()
    v1_properties.device_features = make_device_features()
    _fan_speed_mapping = {m.code: m.value for m in VacuumModes}
    _water_mode_mapping = {m.code: m.display_name for m in WaterModes}
    _mop_route_mapping = {m.code: m.display_name for m in CleanRoutes}
    v1_properties.status.fan_speed_options = list(VacuumModes)
    v1_properties.status.fan_speed_mapping = _fan_speed_mapping
    v1_properties.status.fan_speed_name = _fan_speed_mapping.get(STATUS.fan_power)
    v1_properties.status.water_mode_options = list(WaterModes)
    v1_properties.status.water_mode_mapping = _water_mode_mapping
    v1_properties.status.water_mode_name = _water_mode_mapping.get(
        STATUS.water_box_mode
    )
    v1_properties.status.mop_route_options = list(CleanRoutes)
    v1_properties.status.mop_route_mapping = _mop_route_mapping
    v1_properties.status.mop_route_name = _mop_route_mapping.get(STATUS.mop_mode)
    v1_properties.status.cleaning_mode_options = list(CleaningMode)
    v1_properties.status.current_cleaning_mode_name = CleaningMode.VAC_AND_MOP.value
    v1_properties.dnd = make_dnd_timer(dataclass_template=DND_TIMER)
    v1_properties.clean_summary = make_mock_trait(
        trait_spec=CleanSummaryTrait,
        dataclass_template=CLEAN_SUMMARY,
    )
    v1_properties.clean_summary.last_clean_record = deepcopy(CLEAN_RECORD)
    v1_properties.consumables = make_mock_trait(
        trait_spec=ConsumableTrait, dataclass_template=CONSUMABLE
    )
    v1_properties.consumables.reset_consumable = AsyncMock()
    v1_properties.sound_volume = make_mock_trait(trait_spec=SoundVolumeTrait)
    v1_properties.sound_volume.volume = 50
    v1_properties.sound_volume.set_volume = AsyncMock()
    v1_properties.sound_volume.set_volume.side_effect = lambda vol: setattr(
        v1_properties.sound_volume, "volume", vol
    )
    v1_properties.command = AsyncMock(spec=CommandTrait)
    v1_properties.command.send = AsyncMock()
    v1_properties.maps = make_mock_trait(trait_spec=MapsTrait)
    v1_properties.maps.current_map = MULTI_MAP_LIST.map_info[1].map_flag
    v1_properties.maps.set_current_map = AsyncMock()
    v1_properties.map_content = make_mock_trait(trait_spec=MapContentTrait)
    v1_properties.map_content.image_content = b"\x89PNG-001"
    v1_properties.map_content.map_data = deepcopy(MAP_DATA)
    v1_properties.child_lock = make_mock_switch()
    v1_properties.led_status = make_mock_switch()
    v1_properties.flow_led_status = make_mock_switch()
    v1_properties.valley_electricity_timer = make_valley_electric_timer(
        dataclass_template=VALLEY_ELECTRICITY_TIMER,
    )
    v1_properties.dust_collection_mode = make_mock_trait(
        trait_spec=DustCollectionModeTrait
    )
    v1_properties.dust_collection_mode.dust_collection_mode_options = [
        RoborockDockDustCollectionModeCode.smart,
        RoborockDockDustCollectionModeCode.light,
        RoborockDockDustCollectionModeCode.balanced,
        RoborockDockDustCollectionModeCode.max,
    ]
    v1_properties.wash_towel_mode = make_mock_trait(trait_spec=WashTowelModeTrait)
    v1_properties.smart_wash_params = make_mock_trait(trait_spec=SmartWashParamsTrait)
    v1_properties.home = make_home_trait(
        map_info=MULTI_MAP_LIST.map_info,
        current_map=STATUS.current_map,
        room_mapping=ROOM_MAPPING,
        rooms=HOME_DATA.rooms,
    )
    v1_properties.network_info = make_mock_trait(
        trait_spec=NetworkInfoTrait,
        dataclass_template=network_info,
    )
    v1_properties.routines = make_mock_trait(trait_spec=RoutinesTrait)
    v1_properties.routines.get_routines = AsyncMock(return_value=SCENES)
    v1_properties.routines.execute_routine = AsyncMock()
    # Mock diagnostics for a subset of properties
    v1_properties.as_dict.return_value = {
        "status": STATUS.as_dict(),
        "dnd": DND_TIMER.as_dict(),
    }
    return v1_properties


@pytest.fixture(name="fake_devices", autouse=True)
def fake_devices_fixture() -> list[FakeDevice]:
    """Fixture to mock the device manager."""
    devices = []
    for device_data, device_product_data in HOME_DATA.device_products.values():
        fake_device = FakeDevice(
            device_info=deepcopy(device_data),
            product=deepcopy(device_product_data),
        )
        fake_device.is_connected = True
        fake_device.is_local_connected = True
        if device_data.pv == "1.0":
            fake_device.v1_properties = create_v1_properties(
                NETWORK_INFO_BY_DEVICE[device_data.duid]
            )
        elif device_data.pv == "A01":
            if device_product_data.category is RoborockCategory.WET_DRY_VAC:
                fake_device.dyad = create_dyad_trait()
            elif device_product_data.category is RoborockCategory.WASHING_MACHINE:
                fake_device.zeo = create_zeo_trait()
            else:
                raise ValueError("Unknown A01 category in test HOME_DATA")
        elif device_data.pv == "B01":
            if device_product_data.model == "roborock.vacuum.ss07":
                fake_device.b01_q10_properties = create_b01_q10_trait()
            else:
                fake_device.b01_q7_properties = create_b01_q7_trait()
        else:
            raise ValueError("Unknown pv in test HOME_DATA")
        devices.append(fake_device)
    return devices


# These fixtures are brittle since they rely on HOME_DATA.device_products ordering,
# but we can improve this setup in the future by flipping around how
# fake_devices is built.


@pytest.fixture(name="fake_vacuum")
def fake_vacuum_fixture(fake_devices: list[FakeDevice]) -> FakeDevice:
    """Get the fake vacuum device."""
    return fake_devices[0]


@pytest.fixture
def fake_q7_vacuum(fake_devices: list[FakeDevice]) -> FakeDevice:
    """Get the fake Q7 vacuum device."""
    # The Q7 is the fourth device in the list (index 3) based on HOME_DATA
    return fake_devices[3]


@pytest.fixture
def fake_q10_vacuum(fake_devices: list[FakeDevice]) -> FakeDevice:
    """Get the fake Q10 vacuum device."""
    return fake_devices[4]


@pytest.fixture(name="send_message_exception")
def send_message_exception_fixture() -> Exception | None:
    """Fixture to return a side effect for the send_message method."""
    return None


@pytest.fixture(name="vacuum_command", autouse=True)
def fake_vacuum_command_fixture(
    fake_vacuum: FakeDevice,
    send_message_exception: Exception | None,
) -> AsyncMock:
    """Get the fake vacuum device command trait for asserting that commands happened."""
    assert fake_vacuum.v1_properties is not None
    command_trait = fake_vacuum.v1_properties.command
    if send_message_exception is not None:
        command_trait.send.side_effect = send_message_exception
    return command_trait


@pytest.fixture(name="device_manager")
def device_manager_fixture(
    fake_devices: list[FakeDevice],
) -> AsyncMock:
    """Fixture to create a fake device manager."""
    device_manager = AsyncMock(spec=DeviceManager)
    device_manager.get_devices = AsyncMock(return_value=fake_devices)
    return device_manager


class MockDeviceManagerContext:
    """Context for mock device manager."""

    ready_callback: Callable[[RoborockDevice], None] | None = None
    initial_devices: list[RoborockDevice] | None = None


@pytest.fixture(name="device_manager_context")
def device_manager_context_fixture(
    fake_devices: list[FakeDevice],
) -> MockDeviceManagerContext:
    """Fixture to provide device manager context."""
    context = MockDeviceManagerContext()
    context.initial_devices = fake_devices
    return context


@pytest.fixture(name="fake_create_device_manager", autouse=True)
def fake_create_device_manager_fixture(
    device_manager: AsyncMock,
    device_manager_context: MockDeviceManagerContext,
) -> Generator[None]:
    """Fixture to create a fake device manager."""

    async def _fake_create_device_manager(*args: Any, **kwargs: Any) -> AsyncMock:
        ready_callback = kwargs.get("ready_callback")
        assert ready_callback
        device_manager_context.ready_callback = ready_callback
        for device in device_manager_context.initial_devices:
            ready_callback(device)
        return device_manager

    with patch(
        "homeassistant.components.roborock.create_device_manager",
        side_effect=_fake_create_device_manager,
    ):
        yield


@pytest.fixture(name="config_entry_data")
def config_entry_data_fixture() -> dict[str, Any]:
    """Fixture that returns the unique id for the config entry."""
    return {
        CONF_USERNAME: USER_EMAIL,
        CONF_USER_DATA: USER_DATA.as_dict(),
        CONF_BASE_URL: BASE_URL,
    }


@pytest.fixture
def mock_roborock_entry(
    hass: HomeAssistant, config_entry_data: dict[str, Any]
) -> MockConfigEntry:
    """Create a Roborock Entry that has not been setup."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        title=USER_EMAIL,
        data=config_entry_data,
        unique_id=ROBOROCK_RRUID,
        version=1,
        minor_version=2,
    )
    mock_entry.add_to_hass(hass)
    return mock_entry


@pytest.fixture(name="platforms")
def mock_platforms() -> list[Platform]:
    """Fixture to specify platforms to test."""
    return []


@pytest.fixture(autouse=True)
async def mock_patforms_fixture(
    hass: HomeAssistant,
    platforms: list[Platform],
) -> Generator[None]:
    """Set up the Roborock platform."""
    with patch("homeassistant.components.roborock.PLATFORMS", platforms):
        yield


@pytest.fixture
async def setup_entry(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
) -> Generator[MockConfigEntry]:
    """Set up the Roborock platform."""
    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()
    return mock_roborock_entry


@pytest.fixture(autouse=True, name="storage_path")
async def storage_path_fixture(
    hass: HomeAssistant,
) -> Generator[pathlib.Path]:
    """Test cleanup, remove any map storage persisted during the test."""
    with tempfile.TemporaryDirectory() as tmp_path:

        def get_storage_path(_: HomeAssistant, entry_id: str) -> pathlib.Path:
            return pathlib.Path(tmp_path) / entry_id

        with patch(
            "homeassistant.components.roborock.roborock_storage._storage_path_prefix",
            new=get_storage_path,
        ):
            yield pathlib.Path(tmp_path)
