"""bosch_shc session fixtures."""

from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, PropertyMock, create_autospec, patch

from boschshcpy import (
    AlarmService,
    BatteryLevelService,
    BypassService,
    CameraAmbientLightService,
    CameraFrontLightService,
    CameraLightService,
    CameraNotificationService,
    CommunicationQualityService,
    HeatingCircuitService,
    PowerSwitchService,
    PrivacyModeService,
    RoomClimateControlService,
    RoutingService,
    SHCBatteryDevice,
    SHCCamera360,
    SHCCameraEyes,
    SHCCameraOutdoorGen2,
    SHCClimateControl,
    SHCHeatingCircuit,
    SHCInformation,
    SHCIntrusionSystem,
    SHCLight,
    SHCLightControl,
    SHCLightSwitch,
    SHCLightSwitchBSM,
    SHCMicromoduleBlinds,
    SHCMicromoduleDimmer,
    SHCMicromoduleRelay,
    SHCMicromoduleShutterControl,
    SHCMotionDetector,
    SHCMotionDetector2,
    SHCOutdoorSiren,
    SHCPresenceSimulationSystem,
    SHCRoomThermostat2,
    SHCShutterContact,
    SHCShutterContact2,
    SHCShutterContact2Plus,
    SHCShutterControl,
    SHCSmartPlug,
    SHCSmartPlugCompact,
    SHCSmokeDetector,
    SHCThermostat,
    SHCThermostatGen2,
    SHCTwinguard,
    SHCUniversalSwitch,
    SHCWaterAlarmSystem,
    ShutterContactService,
    ShutterControlService,
    SilentModeService,
    ThermostatService,
)
from boschshcpy.services_impl import (
    DimmerConfigurationService,
    DisplayDirection,
    DisplayedTemperatureConfiguration,
    OutdoorSirenPowerSupplyService,
    OutdoorSirenService,
    PirSensorConfigurationService,
    PollControlService,
    PowerSwitchConfigurationService,
    PresenceSimulationConfigurationService,
    SmokeSensitivityService,
    SwitchConfiguration,
    TerminalConfiguration,
    ValveTappetService,
    VibrationSensorService,
    WallThermostatConfiguration,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bosch_shc.const import (
    CONF_HOSTNAME,
    CONF_SSL_CERTIFICATE,
    CONF_SSL_KEY,
    DOMAIN,
)
from homeassistant.const import CONF_HOST, CONF_TOKEN
from homeassistant.core import HomeAssistant


@pytest.fixture(autouse=True)
def bosch_shc_mock_async_zeroconf(mock_async_zeroconf: MagicMock) -> None:
    """Auto mock zeroconf."""


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock bosch_shc config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "1.1.1.1",
            CONF_SSL_CERTIFICATE: "cert",
            CONF_SSL_KEY: "key",
            CONF_TOKEN: "token:hostname",
            CONF_HOSTNAME: "hostname",
        },
        unique_id="test-mac",
        version=2,
    )


# Keep in sync with binary_sensor.py's device_helper buckets — a bucket
# missing here breaks the mock_session fixture.
_EMPTY_DEVICE_BUCKETS: dict[str, Any] = {
    bucket: []
    for bucket in (
        "camera_360",
        "camera_eyes",
        "camera_outdoor_gen2",
        "climate_controls",
        "heating_circuits",
        "hue_lights",
        "ledvance_lights",
        "light_switches_bsm",
        "micromodule_blinds",
        "micromodule_dimmers",
        "micromodule_impulse_relays",
        "micromodule_light_controls",
        "micromodule_light_attached",
        "micromodule_relays",
        "micromodule_shutter_controls",
        "motion_detectors",
        "motion_detectors2",
        "outdoor_sirens",
        "roomthermostats",
        "shutter_contacts",
        "shutter_contacts2",
        "shutter_controls",
        "smart_plugs",
        "smart_plugs_compact",
        "smoke_detectors",
        "thermostats",
        "twinguards",
        "universal_switches",
        "wallthermostats",
        "water_leakage_detectors",
    )
} | {
    # Not a list bucket — presence_simulation_system is a single optional
    # device on device_helper, not a device_helper.<x> list of devices.
    "presence_simulation_system": None,
    "smoke_detection_system": None,
}


@pytest.fixture
def device_buckets(request: pytest.FixtureRequest) -> dict[str, Any]:
    """device_helper buckets for the mock session.

    Empty by default; a test overrides specific buckets via
    ``@pytest.mark.parametrize("device_buckets", [{...}], indirect=True)``.
    """
    overrides: dict[str, Any] = getattr(request, "param", {})
    return {**_EMPTY_DEVICE_BUCKETS, **overrides}


@pytest.fixture
def mock_session(device_buckets: dict[str, Any]) -> Generator[MagicMock]:
    """Mock SHCSession, patched in for the duration of the test."""
    session = MagicMock()
    session.information.unique_id = "test-mac"
    session.information.updateState = SHCInformation.UpdateState.NO_UPDATE_AVAILABLE
    session.information.available_version = None
    session.information.version = "2.0"
    session.device_helper = SimpleNamespace(**device_buckets)
    session.intrusion_system = intrusion_system_device()
    session.water_alarm_system = None
    with patch("homeassistant.components.bosch_shc.SHCSession", return_value=session):
        yield session


async def setup_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Set up the bosch_shc integration for testing."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


def battery_only_device(
    device_id: str = "hdm:HomeMaticIP:motion1",
    name: str = "Motion",
    device_services: list[Any] | None = None,
    batterylevel: BatteryLevelService.State = BatteryLevelService.State.OK,
    supports_batterylevel: bool = True,
) -> SHCBatteryDevice:
    """Build a minimal device double for the motion_detectors bucket.

    motion_detectors only ever backs a single BatterySensor entity (unlike
    shutter_contacts, which backs both a ShutterContactSensor and a
    BatterySensor for the same device) — the single-entity shape keeps these
    entity.py tests free of a second entity's subscribe/unsubscribe calls.
    """
    device = create_autospec(SHCBatteryDevice, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.batterylevel = batterylevel
    device.supports_batterylevel = supports_batterylevel
    device.device_services = device_services or []
    device.manufacturer = "Bosch"
    device.device_model = "MD"
    device.status = "AVAILABLE"
    device.deleted = False
    return device


def camera_eyes_device(
    device_id: str = "hdm:Cameras:eyes-1",
    name: str = "Camera Eyes",
    cameralight: CameraLightService.State = CameraLightService.State.OFF,
    cameranotification: CameraNotificationService.State = CameraNotificationService.State.DISABLED,
) -> SHCCameraEyes:
    """Build a minimal device double for the camera_eyes bucket."""
    device = create_autospec(SHCCameraEyes, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "CAMERA_EYES"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.cameralight = cameralight
    device.cameranotification = cameranotification
    return device


def camera_360_device(
    device_id: str = "hdm:Cameras:360-1",
    name: str = "Camera 360",
    privacymode: PrivacyModeService.State = PrivacyModeService.State.ENABLED,
    cameranotification: CameraNotificationService.State = CameraNotificationService.State.DISABLED,
) -> SHCCamera360:
    """Build a minimal device double for the camera_360 bucket."""
    device = create_autospec(SHCCamera360, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "CAMERA_360"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.privacymode = privacymode
    device.cameranotification = cameranotification
    return device


def camera_outdoor_gen2_device(
    device_id: str = "hdm:Cameras:outdoorgen2-1",
    name: str = "Outdoor Camera",
    privacymode: PrivacyModeService.State = PrivacyModeService.State.ENABLED,
    cameraambientlight: CameraAmbientLightService.State = CameraAmbientLightService.State.OFF,
    camerafrontlight: CameraFrontLightService.State = CameraFrontLightService.State.OFF,
) -> SHCCameraOutdoorGen2:
    """Build a minimal device double for the camera_outdoor_gen2 bucket."""
    device = create_autospec(SHCCameraOutdoorGen2, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "CAMERA_OUTDOOR_GEN2"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.privacymode = privacymode
    device.cameraambientlight = cameraambientlight
    device.camerafrontlight = camerafrontlight
    return device


def outdoor_siren_device(
    device_id: str = "hdm:ZigBee:outdoorsiren1",
    name: str = "Outdoor Siren",
    sound_level: OutdoorSirenService.SoundLevel = OutdoorSirenService.SoundLevel.MEDIUM,
    power_supply: OutdoorSirenPowerSupplyService | None = None,
    acoustic_alarm_on: bool = False,
    visual_alarm_on: bool = False,
    tamper_activated: bool = False,
    alarm_duration: float = 3.0,
    flash_duration: float = 15.0,
    alarm_delay: float = 0.0,
    flash_delay: float = 0.0,
) -> SHCOutdoorSiren:
    """Build a minimal device double for the outdoor_sirens bucket."""
    device = create_autospec(SHCOutdoorSiren, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "OUTDOOR_SIREN"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    siren_service = create_autospec(OutdoorSirenService, instance=True)
    siren_service.sound_level = sound_level
    siren_service.acoustic_alarm_on = acoustic_alarm_on
    siren_service.visual_alarm_on = visual_alarm_on
    siren_service.tamper_activated = tamper_activated
    siren_service.alarm_duration = alarm_duration
    siren_service.flash_duration = flash_duration
    siren_service.alarm_delay = alarm_delay
    siren_service.flash_delay = flash_delay
    device.siren = siren_service
    device.supports_power_supply = power_supply is not None
    device.power_supply = power_supply
    return device


def shutter_control_device(
    device_id: str = "hdm:ZigBee:shutter1",
    name: str = "Shutter",
    device_model: str = "BBL",
    level: float = 1.0,
    operation_state: ShutterControlService.State = ShutterControlService.State.STOPPED,
    calibrated: bool = True,
    reference_moving_time_top_to_bottom_ms: int | None = None,
    reference_moving_time_bottom_to_top_ms: int | None = None,
) -> SHCShutterControl:
    """Build a minimal device double for the shutter_controls/micromodule_shutter_controls buckets."""
    device = create_autospec(SHCShutterControl, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = device_model
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.level = level
    device.operation_state = operation_state
    device.calibrated = calibrated
    device.reference_moving_time_top_to_bottom_ms = (
        reference_moving_time_top_to_bottom_ms
    )
    device.reference_moving_time_bottom_to_top_ms = (
        reference_moving_time_bottom_to_top_ms
    )
    return device


def micromodule_shutter_control_device(
    device_id: str = "hdm:ZigBee:micromoduleshutter1",
    name: str = "Micromodule shutter",
    communication_quality: CommunicationQualityService.State = (
        CommunicationQualityService.State.GOOD
    ),
    reference_moving_time_top_to_bottom_ms: int | None = None,
    reference_moving_time_bottom_to_top_ms: int | None = None,
) -> SHCMicromoduleShutterControl:
    """Build a minimal device double for the micromodule_shutter_controls bucket."""
    device = create_autospec(SHCMicromoduleShutterControl, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "MICROMODULE_SHUTTER"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.communicationquality = communication_quality
    device.reference_moving_time_top_to_bottom_ms = (
        reference_moving_time_top_to_bottom_ms
    )
    device.reference_moving_time_bottom_to_top_ms = (
        reference_moving_time_bottom_to_top_ms
    )
    return device


def micromodule_blinds_device(
    device_id: str = "hdm:ZigBee:blinds1",
    name: str = "Blinds",
    level: float = 1.0,
    current_angle: float = 0.0,
    operation_state: ShutterControlService.State = ShutterControlService.State.STOPPED,
    calibrated: bool = True,
    communication_quality: CommunicationQualityService.State = (
        CommunicationQualityService.State.GOOD
    ),
    reference_moving_time_top_to_bottom_ms: int | None = None,
    reference_moving_time_bottom_to_top_ms: int | None = None,
) -> SHCMicromoduleBlinds:
    """Build a minimal device double for the micromodule_blinds bucket."""
    device = create_autospec(SHCMicromoduleBlinds, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "MICROMODULE_BLINDS"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.level = level
    device.current_angle = current_angle
    device.operation_state = operation_state
    device.calibrated = calibrated
    device.communicationquality = communication_quality
    device.reference_moving_time_top_to_bottom_ms = (
        reference_moving_time_top_to_bottom_ms
    )
    device.reference_moving_time_bottom_to_top_ms = (
        reference_moving_time_bottom_to_top_ms
    )
    return device


def smart_plug_device(
    device_id: str = "hdm:ZigBee:plug1",
    name: str = "Smart Plug",
    routing: RoutingService.State = RoutingService.State.DISABLED,
    supports_energy_saving_mode: bool = False,
    energy_saving_mode_enabled: bool = False,
    power_threshold: float | None = None,
    enter_duration_seconds: int | None = None,
    state_after_power_outage: PowerSwitchConfigurationService.StateAfterPowerOutage
    | None = None,
    led_brightness: int | None = None,
    energy_yield: float | None = None,
    supports_power_switch_warning: bool = False,
    warning_suppressed: bool = False,
) -> SHCSmartPlug:
    """Build a minimal device double for the smart_plugs bucket."""
    device = create_autospec(SHCSmartPlug, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.supports_energy_yield = energy_yield is not None
    device.energy_yield = energy_yield
    device.powerconsumption = 0.0
    device.energyconsumption = 1000.0
    device.manufacturer = "Bosch"
    device.device_model = "PSM"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.profile = None
    device.supported_profiles = []
    device.switchstate = PowerSwitchService.State.OFF
    device.routing = routing
    device.supports_energy_saving_mode = supports_energy_saving_mode
    device.energy_saving_mode_enabled = energy_saving_mode_enabled
    device.power_threshold = power_threshold
    device.enter_duration_seconds = enter_duration_seconds
    device.supports_led_brightness = led_brightness is not None
    device.led_brightness = led_brightness
    device.led_brightness_min = 0
    device.led_brightness_max = 100
    device.led_brightness_step = 1
    device.supports_power_switch_warning = supports_power_switch_warning
    device.warning_suppressed = warning_suppressed
    device.state_after_power_outage = state_after_power_outage
    return device


def smart_plug_compact_device(
    device_id: str = "hdm:ZigBee:plugcompact1",
    name: str = "Smart Plug Compact",
    supports_energy_saving_mode: bool = False,
    energy_saving_mode_enabled: bool = False,
    power_threshold: float | None = None,
    enter_duration_seconds: int | None = None,
    state_after_power_outage: PowerSwitchConfigurationService.StateAfterPowerOutage
    | None = None,
    led_brightness: int | None = None,
    communication_quality: CommunicationQualityService.State = (
        CommunicationQualityService.State.GOOD
    ),
    energy_yield: float | None = None,
    supports_power_switch_warning: bool = False,
    warning_suppressed: bool = False,
) -> SHCSmartPlugCompact:
    """Build a minimal device double for the smart_plugs_compact bucket."""
    device = create_autospec(SHCSmartPlugCompact, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.supports_energy_yield = energy_yield is not None
    device.energy_yield = energy_yield
    device.powerconsumption = 0.0
    device.energyconsumption = 1000.0
    device.manufacturer = "Bosch"
    device.device_model = "PLUG_COMPACT"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.profile = None
    device.supported_profiles = []
    device.switchstate = PowerSwitchService.State.OFF
    device.supports_energy_saving_mode = supports_energy_saving_mode
    device.energy_saving_mode_enabled = energy_saving_mode_enabled
    device.power_threshold = power_threshold
    device.enter_duration_seconds = enter_duration_seconds
    device.supports_led_brightness = led_brightness is not None
    device.led_brightness = led_brightness
    device.led_brightness_min = 0
    device.led_brightness_max = 100
    device.led_brightness_step = 1
    device.supports_power_switch_warning = supports_power_switch_warning
    device.warning_suppressed = warning_suppressed
    device.state_after_power_outage = state_after_power_outage
    device.communicationquality = communication_quality
    return device


def climate_control_device(
    device_id: str = "hdm:HomeMaticIP:rcc1",
    summer_mode: bool = False,
    supports_cooling: bool = False,
    cooling_mode: bool = False,
    operation_mode: RoomClimateControlService.OperationMode = RoomClimateControlService.OperationMode.AUTOMATIC,
    supports_boost_mode: bool = True,
    boost_mode: bool = False,
    supports_eco: bool = True,
    low: bool = False,
    has_demand: bool = False,
    ventilation_mode: bool = False,
    setpoint_temperature_offset_active: bool = False,
    next_setpoint_temperature: float | None = None,
    next_setpoint_temperature_change: str | None = None,
    next_operation_mode: RoomClimateControlService.OperationMode | None = None,
) -> SHCClimateControl:
    """Build a minimal device double for the climate_controls bucket."""
    device = create_autospec(SHCClimateControl, instance=True, spec_set=True)
    device.name = "Room Climate"
    device.id = device_id
    device.room_id = "room1"
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "RoomClimateControl"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.temperature = 20.5
    device.setpoint_temperature = 21.0
    device.summer_mode = summer_mode
    device.supports_cooling = supports_cooling
    device.cooling_mode = cooling_mode
    device.operation_mode = operation_mode
    device.supports_boost_mode = supports_boost_mode
    device.boost_mode = boost_mode
    device.supports_eco = supports_eco
    device.low = low
    device.has_demand = has_demand
    device.ventilation_mode = ventilation_mode
    device.setpoint_temperature_offset_active = setpoint_temperature_offset_active
    device.next_setpoint_temperature = next_setpoint_temperature
    device.next_setpoint_temperature_change = next_setpoint_temperature_change
    device.next_operation_mode = next_operation_mode
    return device


def heating_circuit_device(
    device_id: str = "hdm:HomeMaticIP:hc1",
    operation_mode: HeatingCircuitService.OperationMode = HeatingCircuitService.OperationMode.AUTOMATIC,
    on: bool = False,
    setpoint_temperature_range: tuple[float, float] | None = (5.0, 30.0),
    eco_temperature: float | None = 18.0,
    comfort_temperature: float | None = 21.0,
    eco_temperature_range: tuple[float, float] | None = (5.0, 30.0),
    comfort_temperature_range: tuple[float, float] | None = (5.0, 30.0),
) -> SHCHeatingCircuit:
    """Build a minimal device double for the heating_circuits bucket."""
    device = create_autospec(SHCHeatingCircuit, instance=True, spec_set=True)
    device.name = "Floor Heating"
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "HeatingCircuit"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.setpoint_temperature = 22.0
    device.operation_mode = operation_mode
    device.on = on
    device.setpoint_temperature_range = setpoint_temperature_range
    device.setpoint_temperature_eco = eco_temperature
    device.setpoint_temperature_comfort = comfort_temperature
    device.eco_temperature_range = eco_temperature_range
    device.comfort_temperature_range = comfort_temperature_range
    return device


def thermostat_device(
    device_id: str = "hdm:ZigBee:thermostat1",
    name: str = "Thermostat",
    child_lock: ThermostatService.State = ThermostatService.State.OFF,
    position: int = 50,
    valvestate: ValveTappetService.State = ValveTappetService.State.VALVE_ADAPTION_SUCCESSFUL,
    supports_silentmode: bool = False,
    silentmode: SilentModeService.State = SilentModeService.State.MODE_NORMAL,
    offset: float | None = None,
    step_size: float = 0.5,
    spec: type[SHCThermostat] = SHCThermostat,
) -> SHCThermostat:
    """Build a minimal device double for the thermostats/roomthermostats/wallthermostats buckets."""
    device = create_autospec(spec, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "TRV"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    if spec is SHCThermostat:
        device.child_lock = child_lock
        device.position = position
        device.valvestate = valvestate
        device.supports_silentmode = supports_silentmode
        device.silentmode = silentmode
    device.supports_temperature_offset = offset is not None
    device.offset = offset
    device.min_offset = -5.0
    device.max_offset = 5.0
    device.step_size = step_size
    return device


def thermostat_gen2_device(
    device_id: str = "hdm:ZigBee:thermostatgen2_1",
    name: str = "Thermostat Gen2",
    supports_display_configuration: bool = False,
    humidity_warning_enabled: bool = False,
    display_direction: DisplayDirection.Direction | None = None,
    displayed_temperature: DisplayedTemperatureConfiguration.DisplayedTemperature
    | None = None,
    supports_display_direction: bool | None = None,
    supports_displayed_temperature: bool | None = None,
    valve_type: WallThermostatConfiguration.ValveType | None = None,
    heater_type: WallThermostatConfiguration.HeaterType | None = None,
    terminal_type: TerminalConfiguration.Type | None = None,
    temperature: float = 21.0,
    humidity: float | None = None,
    terminal_temperature: float | None = None,
    display_brightness: int | None = None,
    display_on_time: int | None = None,
    spec: type[SHCThermostatGen2 | SHCRoomThermostat2] = SHCThermostatGen2,
) -> SHCThermostatGen2 | SHCRoomThermostat2:
    """Build a minimal device double for the thermostats/roomthermostats buckets (Gen2)."""
    device = create_autospec(spec, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "TRV_GEN2"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.supports_temperature_offset = False
    device.supports_display_configuration = supports_display_configuration
    device.humidity_warning_enabled = humidity_warning_enabled
    device.supports_display_direction = (
        display_direction is not None
        if supports_display_direction is None
        else supports_display_direction
    )
    device.display_direction = display_direction
    device.supports_displayed_temperature = (
        displayed_temperature is not None
        if supports_displayed_temperature is None
        else supports_displayed_temperature
    )
    device.displayed_temperature = displayed_temperature
    if spec is SHCThermostatGen2:
        device.supports_wall_thermostat_configuration = (
            valve_type is not None or heater_type is not None
        )
        device.valve_type = valve_type
        device.heater_type = heater_type
    if spec is SHCRoomThermostat2:
        device.supports_terminal_configuration = terminal_type is not None
        device.terminal_type = terminal_type
        device.temperature = temperature
        device.supports_humidity = humidity is not None
        device.humidity = humidity
        device.terminal_temperature = terminal_temperature
    device.display_brightness = display_brightness
    device.display_on_time = display_on_time
    device.display_brightness_min = 0
    device.display_brightness_max = 100
    device.display_brightness_step_size = 1
    device.display_on_time_min = 0
    device.display_on_time_max = 3600
    device.display_on_time_step_size = 1
    return device


def intrusion_system_device(
    arming_state: SHCIntrusionSystem.ArmingState = SHCIntrusionSystem.ArmingState.SYSTEM_DISARMED,
    alarm_state: SHCIntrusionSystem.AlarmState = SHCIntrusionSystem.AlarmState.ALARM_OFF,
    profile: SHCIntrusionSystem.Profile = SHCIntrusionSystem.Profile.FULL_PROTECTION,
) -> SHCIntrusionSystem:
    """Build a minimal double for session.intrusion_system."""
    device = create_autospec(SHCIntrusionSystem, instance=True, spec_set=True)
    device.id = "com.bosch.tt.intrusion.system"
    device.name = "Intrusion Detection System"
    device.root_device_id = "test-mac"
    device.manufacturer = "Bosch"
    device.device_model = "IDS"
    device.deleted = False
    device.system_availability = True
    device.arming_state = arming_state
    device.alarm_state = alarm_state
    device.active_configuration_profile = profile
    return device


def water_alarm_system_device(api: MagicMock | None = None) -> SHCWaterAlarmSystem:
    """Build session.water_alarm_system on a mocked API, without a MAC."""
    return SHCWaterAlarmSystem(
        api=api or MagicMock(),
        raw_domain_state={"available": True, "state": "ALARM_OFF"},
        root_device_id=None,
    )


def micromodule_dimmer_device(
    device_id: str = "hdm:ZigBee:dimmer1",
    name: str = "Dimmer",
    binarystate: bool = False,
    brightness: int = 50,
    supports_dimmer_configuration: bool = False,
    edge_phase_control_mode: DimmerConfigurationService.EdgePhaseControlMode
    | None = None,
    dimming_speed: int | None = 5,
    min_brightness: int = 0,
    max_brightness: int = 100,
) -> SHCMicromoduleDimmer:
    """Build a minimal device double for the micromodule_dimmers bucket."""
    device = create_autospec(SHCMicromoduleDimmer, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "MICROMODULE_DIMMER"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.binarystate = binarystate
    device.brightness = brightness
    device.supports_dimmer_configuration = supports_dimmer_configuration
    device.edge_phase_control_mode = edge_phase_control_mode
    device.dimming_speed = dimming_speed
    device.dimmer_configuration = (
        SimpleNamespace(
            min_brightness=min_brightness,
            max_brightness=max_brightness,
            preview_max_brightness=MagicMock(),
            preview_min_brightness=MagicMock(),
        )
        if supports_dimmer_configuration
        else None
    )
    return device


def color_light_device(
    device_id: str = "hdm:HueBridge:light1",
    name: str = "Hue light",
    binarystate: bool = False,
    brightness: int = 0,
    color: int = 0,
    hs_color: tuple[float, float] | None = None,
    supports_brightness: bool = True,
    supports_color_temp: bool = False,
    supports_color_hsb: bool = False,
    min_color_temperature: int = 153,
    max_color_temperature: int = 500,
) -> SHCLight:
    """Build a minimal device double for the hue_lights/ledvance_lights buckets."""
    device = create_autospec(SHCLight, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Signify"
    device.device_model = "HUE_LIGHT"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.binarystate = binarystate
    device.brightness = brightness
    device.color = color
    device.hs_color = hs_color
    device.supports_brightness = supports_brightness
    device.supports_color_temp = supports_color_temp
    device.supports_color_hsb = supports_color_hsb
    device.min_color_temperature = min_color_temperature
    device.max_color_temperature = max_color_temperature
    return device


def micromodule_relay_device(
    device_id: str = "hdm:ZigBee:relay1",
    name: str = "Relay",
    child_lock: bool = False,
    has_child_protection: bool = True,
    supports_switch_configuration: bool = False,
    swap_inputs: bool = False,
    swap_outputs: bool = False,
    impulse_length: float | None = None,
    impulse_length_raises_key_error: bool = False,
    switch_type: SwitchConfiguration.SwitchType | None = None,
    actuator_type: SwitchConfiguration.ActuatorType | None = None,
    output_mode: SwitchConfiguration.OutputMode | None = None,
    profile: str | None = None,
    supported_profiles: list[str] | None = None,
) -> SHCMicromoduleRelay:
    """Build a minimal device double for the micromodule_relays bucket."""
    device = create_autospec(SHCMicromoduleRelay, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "MICROMODULE_RELAY"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.profile = profile
    device.supported_profiles = supported_profiles or []
    device.child_lock = child_lock
    device.device_service_ids = {"ChildProtection"} if has_child_protection else set()
    device.supports_switch_configuration = supports_switch_configuration
    device.swap_inputs = swap_inputs
    device.swap_outputs = swap_outputs
    device.switch_type = switch_type
    device.actuator_type = actuator_type
    device.output_mode = output_mode
    if impulse_length_raises_key_error:
        type(device).impulse_length = PropertyMock(
            side_effect=KeyError("impulseLength")
        )
    else:
        device.impulse_length = impulse_length
    return device


def light_control_device(
    device_id: str = "hdm:ZigBee:lightcontrol1",
    name: str = "Light Control",
    power: float = 12.5,
    energy: float = 3000.0,
) -> SHCLightControl:
    """Build a minimal device double for the micromodule_light_controls bucket."""
    device = create_autospec(SHCLightControl, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "MICROMODULE_LIGHT_CONTROL"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.powerconsumption = power
    device.energyconsumption = energy
    return device


def light_attached_device(
    device_id: str = "hdm:ZigBee:lightcontrol1#2",
    name: str = "Light channel",
    serial: str = "serial-lightcontrol1",
    child_lock: bool = False,
) -> SHCLightSwitch:
    """Build a minimal device double for the micromodule_light_attached bucket.

    Channels of one Light Control II module share the module serial; the
    channel number is the ``#<n>`` suffix of the device ID.
    """
    device = create_autospec(SHCLightSwitch, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = serial
    device.manufacturer = "Bosch"
    device.device_model = "MICROMODULE_LIGHT_ATTACHED"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.child_lock = child_lock
    device.device_service_ids = {"ChildProtection"}
    return device


def light_switch_bsm_device(
    device_id: str = "hdm:ZigBee:lightswitch1",
    name: str = "Light switch",
    child_lock: bool = False,
    has_child_protection: bool = True,
) -> SHCLightSwitchBSM:
    """Build a minimal device double for the light_switches_bsm bucket.

    Backs both the primary "lightswitch" switch and the new child-lock
    switch, so a unique_id collision between the two would surface here.
    """
    device = create_autospec(SHCLightSwitchBSM, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "LIGHT_SWITCH_BSM"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.switchstate = PowerSwitchService.State.OFF
    device.child_lock = child_lock
    device.device_service_ids = {"ChildProtection"} if has_child_protection else set()
    return device


def presence_simulation_system_device(
    device_id: str = "presenceSimulationService",
    name: str = "Presence Simulation",
    enabled: bool = False,
) -> SHCPresenceSimulationSystem:
    """Build a minimal device double for the presence_simulation_system slot."""
    device = create_autospec(SHCPresenceSimulationSystem, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "PRESENCE_SIMULATION_SERVICE"
    device.device_services = [
        create_autospec(
            PresenceSimulationConfigurationService, instance=True, spec_set=True
        )
    ]
    device.deleted = False
    device.status = "AVAILABLE"
    device.enabled = enabled
    return device


def shutter_contact_device(
    device_id: str = "hdm:ZigBee:shuttercontact1",
    name: str = "Shutter contact",
    device_class: str = "GENERIC",
    state: ShutterContactService.State = ShutterContactService.State.CLOSED,
) -> SHCShutterContact:
    """Build a minimal device double for the shutter_contacts bucket."""
    device = create_autospec(SHCShutterContact, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "SWD"
    device.device_class = device_class
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.state = state
    return device


def shutter_contact2_device(
    device_id: str = "hdm:ZigBee:shuttercontact1",
    name: str = "Shutter contact",
    bypass: BypassService.State = BypassService.State.BYPASS_INACTIVE,
    bypass_infinite: bool = False,
    bypass_timeout: int = 5,
    communication_quality: CommunicationQualityService.State = (
        CommunicationQualityService.State.GOOD
    ),
) -> SHCShutterContact2:
    """Build a minimal device double for the shutter_contacts2 bucket."""
    device = create_autospec(SHCShutterContact2, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "SWD2"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.bypass = bypass
    device.bypass_infinite = bypass_infinite
    device.bypass_timeout = bypass_timeout
    device.communicationquality = communication_quality
    return device


def shutter_contact2_plus_device(
    device_id: str = "hdm:ZigBee:shuttercontact1",
    name: str = "Shutter contact",
    bypass: BypassService.State = BypassService.State.BYPASS_INACTIVE,
    bypass_infinite: bool = False,
    vibration_enabled: bool = False,
    vibrationsensor: VibrationSensorService.State = (
        VibrationSensorService.State.NO_VIBRATION
    ),
    sensitivity: VibrationSensorService.SensitivityState = (
        VibrationSensorService.SensitivityState.MEDIUM
    ),
    communication_quality: CommunicationQualityService.State = (
        CommunicationQualityService.State.GOOD
    ),
) -> SHCShutterContact2Plus:
    """Build a minimal device double for a vibration-capable Door/Window Contact II Plus."""
    device = create_autospec(SHCShutterContact2Plus, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "SWD2_PLUS"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.bypass = bypass
    device.bypass_infinite = bypass_infinite
    device.vibrationsensor = vibrationsensor
    device.enabled = vibration_enabled
    device.sensitivity = sensitivity
    device.communicationquality = communication_quality
    return device


class FakeLatestMotionService:
    """Minimal double of a LatestMotion DeviceService's event-callback API."""

    id = "LatestMotion"

    def __init__(self) -> None:
        """Initialize the fake service's callback registry."""
        self._event_callbacks: dict[str, Any] = {}
        self.callbacks: dict[Any, Any] = {}

    def register_event(self, event: str, callback: Any) -> None:
        """Register a callback for the given device id."""
        self._event_callbacks[event] = callback

    def subscribe_callback(self, entity: Any, callback: Any) -> None:
        """Record the generic callback SHCEntity subscribes per service."""
        self.callbacks[entity] = callback

    def unsubscribe_callback(self, entity: Any, callback: Any = None) -> None:
        """Drop the recorded callback."""
        self.callbacks.pop(entity, None)


class FakeKeypadService:
    """Minimal double of a Keypad DeviceService's event-callback API."""

    id = "Keypad"

    def __init__(self) -> None:
        """Initialize the fake service's callback registry."""
        self._event_callbacks: dict[str, Any] = {}

    def register_event(self, event: str, callback: Any) -> None:
        """Register a callback for the given key."""
        self._event_callbacks[event] = callback

    def unregister_event(self, event: str) -> None:
        """Remove the callback for the given key."""
        self._event_callbacks.pop(event, None)

    def subscribe_callback(self, entity: Any, callback: Any) -> None:
        """No-op: SHCEntity subscribes to every device service's generic callback."""

    def unsubscribe_callback(self, entity: Any, callback: Any = None) -> None:
        """No-op counterpart to subscribe_callback."""


class FakeAlarmService:
    """Minimal double of an Alarm DeviceService's event-callback API."""

    id = "Alarm"

    def __init__(self) -> None:
        """Initialize the fake service's callback registry."""
        self._event_callbacks: dict[str, Any] = {}

    def register_event(self, event: str, callback: Any) -> None:
        """Register a callback for the given device id."""
        self._event_callbacks[event] = callback

    def subscribe_callback(self, entity: Any, callback: Any) -> None:
        """No-op: SHCEntity subscribes to every device service's generic callback."""

    def unsubscribe_callback(self, entity: Any, callback: Any = None) -> None:
        """No-op counterpart to subscribe_callback."""


class FakeSurveillanceAlarmService:
    """Minimal double of the SurveillanceAlarm DeviceService callback API."""

    id = "SurveillanceAlarm"

    def __init__(self) -> None:
        """Initialize the fake service's callback registry."""
        self.callbacks: dict[str, Any] = {}

    def subscribe_callback(self, entity: Any, callback: Any) -> None:
        """Remember the callback so tests can fire it."""
        self.callbacks[entity] = callback

    def unsubscribe_callback(self, entity: Any, callback: Any = None) -> None:
        """Forget the callback."""
        self.callbacks.pop(entity, None)


def smoke_detection_system_device(
    alarm: Any = None, triggered: set[str] | None = None
) -> MagicMock:
    """Build a minimal double of the smoke detection system."""
    system = MagicMock()
    system.id = "hdm:ZigBee:smokedetectionsystem"
    system.name = "Smoke Detection System"
    system.root_device_id = "test-mac"
    system.serial = "serial-smokedetectionsystem"
    system.manufacturer = "Bosch"
    system.device_model = "SMOKE_DETECTION_SYSTEM"
    system.deleted = False
    system.status = "AVAILABLE"
    system.alarm = alarm
    system.device_services = [FakeSurveillanceAlarmService()]
    system.triggered_device_ids.return_value = triggered or set()
    return system


def universal_switch_device(
    device_id: str = "hdm:HomeMaticIP:switch1",
    name: str = "Universal Switch",
    keystates: tuple[str, ...] = ("LOWER_BUTTON", "UPPER_BUTTON"),
) -> SHCUniversalSwitch:
    """Build a minimal device double for the universal_switches bucket."""
    device = create_autospec(SHCUniversalSwitch, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "WRC2"
    device.device_services = [FakeKeypadService()]
    device.deleted = False
    device.status = "AVAILABLE"
    device.keystates = list(keystates)
    device.eventtype = None
    device.eventtimestamp = 0
    return device


def motion_detector_device(
    device_id: str = "hdm:HomeMaticIP:motion1",
    name: str = "Motion Detector",
    latestmotion: str = "",
) -> SHCMotionDetector:
    """Build a minimal device double for the motion_detectors bucket."""
    device = create_autospec(SHCMotionDetector, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "MD"
    device.device_services = [FakeLatestMotionService()]
    device.deleted = False
    device.status = "AVAILABLE"
    device.latestmotion = latestmotion
    return device


def motion_detector2_device(
    device_id: str = "hdm:ZigBee:motiondetector1",
    name: str = "Motion Detector",
    pet_immunity_enabled: bool = False,
    tamper_protection_enabled: bool = False,
    supports_smart_sensitivity: bool = False,
    smart_sensitivity_enabled: bool = False,
    supports_tamper_reset: bool = True,
    latestmotion: str = "",
    motion_sensitivity: PirSensorConfigurationService.MotionSensitivity
    | None = PirSensorConfigurationService.MotionSensitivity.MIDDLE,
    smart_sensitivity: dict[str, str] | None = None,
    binaryswitch: bool = False,
    multi_level_switch: int = 0,
    long_poll_interval: PollControlService.PollControlState = PollControlService.PollControlState.LONG,
    occupied: bool = False,
    was_tampered: bool = False,
    temperature: float = 21.5,
    supports_walk_test: bool = False,
    supports_detection_test: bool = False,
    profile: str | None = None,
    supported_profiles: list[str] | None = None,
) -> SHCMotionDetector2:
    """Build a minimal device double for the motion_detectors2 bucket."""
    device = create_autospec(SHCMotionDetector2, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "MD2"
    device.device_services = [FakeLatestMotionService()]
    device.deleted = False
    device.status = "AVAILABLE"
    device.supports_walk_test = supports_walk_test
    device.supports_detection_test = supports_detection_test
    device.profile = profile
    device.supported_profiles = supported_profiles or []
    device.pet_immunity_enabled = pet_immunity_enabled
    device.tamper_protection_enabled = tamper_protection_enabled
    device.supports_smart_sensitivity = supports_smart_sensitivity
    device.smart_sensitivity_enabled = smart_sensitivity_enabled
    device.supports_tamper_reset = supports_tamper_reset
    device.latestmotion = latestmotion
    device.occupied = occupied
    device.was_tampered = was_tampered
    device.temperature = temperature
    device.get_smart_sensitivity.side_effect = lambda context: (
        {"context": context.value, "manualLevel": smart_sensitivity[context.value]}
        if smart_sensitivity
        else None
    )
    device.binaryswitch = binaryswitch
    device.multi_level_switch = multi_level_switch
    device.long_poll_interval = long_poll_interval
    if motion_sensitivity is None:
        del device.motion_sensitivity
    else:
        device.motion_sensitivity = motion_sensitivity
    return device


def smoke_detector_device(
    device_id: str = "hdm:ZigBee:smokedetector1",
    name: str = "Smoke Detector",
    supports_intrusion_alarm: bool = True,
    intrusion_alarm: bool = False,
    alarmstate: AlarmService.State = AlarmService.State.IDLE_OFF,
    smoke_sensitivity: SmokeSensitivityService.SmokeSensitivityLevel | None = None,
    supports_smoke_sensitivity: bool = False,
    pre_alarm_enabled: bool = False,
) -> SHCSmokeDetector:
    """Build a minimal device double for the smoke_detectors bucket."""
    device = create_autospec(SHCSmokeDetector, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "SMOKE_DETECTOR2"
    device.device_services = [FakeAlarmService()]
    device.deleted = False
    device.status = "AVAILABLE"
    device.supports_intrusion_alarm = supports_intrusion_alarm
    device.intrusion_alarm = intrusion_alarm
    device.alarmstate = alarmstate
    device.supports_smoke_sensitivity = supports_smoke_sensitivity
    device.pre_alarm_enabled = pre_alarm_enabled
    device.smoke_sensitivity = smoke_sensitivity
    return device


def twinguard_device(
    device_id: str = "hdm:HomeMaticIP:twinguard1",
    name: str = "Twinguard",
    supports_nightly_promise: bool = False,
    nightly_promise_enabled: bool = False,
    supports_smoke_sensitivity: bool = False,
    pre_alarm_enabled: bool = False,
) -> SHCTwinguard:
    """Build a minimal device double for the twinguards bucket."""
    device = create_autospec(SHCTwinguard, instance=True, spec_set=True)
    device.name = name
    device.id = device_id
    device.root_device_id = "test-mac"
    device.serial = f"serial-{device_id}"
    device.manufacturer = "Bosch"
    device.device_model = "TWINGUARD"
    device.device_services = []
    device.deleted = False
    device.status = "AVAILABLE"
    device.supports_nightly_promise = supports_nightly_promise
    device.supports_smoke_sensitivity = supports_smoke_sensitivity
    device.pre_alarm_enabled = pre_alarm_enabled
    device.nightly_promise_enabled = nightly_promise_enabled
    return device
