"""Tests for the Bosch SHC sensor platform."""

from collections.abc import Generator
from datetime import timedelta
from unittest.mock import MagicMock, patch

from boschshcpy import (
    BatteryLevelService,
    CommunicationQualityService,
    SHCRoomThermostat2,
    TerminalConfiguration,
)
from boschshcpy.services_impl import (
    OutdoorSirenPowerSupplyService,
    RoomClimateControlService,
    ValveTappetService,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.sensor import (
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.util import dt as dt_util

from .conftest import (
    battery_only_device,
    climate_control_device,
    light_control_device,
    micromodule_blinds_device,
    micromodule_shutter_control_device,
    motion_detector2_device,
    outdoor_siren_device,
    setup_integration,
    shutter_contact2_device,
    shutter_control_device,
    smart_plug_compact_device,
    smart_plug_device,
    thermostat_device,
    thermostat_gen2_device,
    twinguard_device,
)


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Restrict bosch_shc setup to the sensor platform."""
    with patch("homeassistant.components.bosch_shc.PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.mark.usefixtures("mock_session")
async def test_open_windows_doors_sensor(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The whole-home open-doors/open-windows summary is exposed and polled."""
    mock_session.api.get_open_windows.return_value = {
        "openDoors": [{"name": "Front Door"}],
        "openWindows": [{"name": "Kitchen Window"}, {"name": "Bedroom Window"}],
        "openOthers": [{"name": "Cat Flap"}],
    }
    await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.mock_title_open_doors_and_windows"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "4"
    assert state.attributes["open_doors"] == ["Front Door"]
    assert state.attributes["open_windows"] == ["Kitchen Window", "Bedroom Window"]
    assert state.attributes["open_others"] == ["Cat Flap"]

    hub_device = device_registry.async_get_device_by_identifier(
        ("bosch_shc", "test-mac"), mock_config_entry.entry_id
    )
    assert hub_device is not None
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.device_id == hub_device.id

    mock_session.api.get_open_windows.return_value = {
        "openDoors": [],
        "openWindows": [],
        "openOthers": [],
    }
    await async_update_entity(hass, entity_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0"


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "thermostats": [
                thermostat_device(valvestate=ValveTappetService.State.VALVE_TOO_TIGHT)
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_thermostat_valve_tappet_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A thermostat's valve motor status is exposed as an ENUM sensor."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.thermostat_valve_motor_status")
    assert state is not None
    assert state.state == "valve_too_tight"


@pytest.mark.parametrize(
    "device_buckets",
    [{"thermostats": [thermostat_device()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_thermostat_valvetappet_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The raw valve tappet percentage sensor stays opt-in, superseded by the valve entity."""
    await setup_integration(hass, mock_config_entry)

    entry = entity_registry.async_get("sensor.thermostat_valvetappet")
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "thermostats": [
                thermostat_device(valvestate=ValveTappetService.State.VALVE_TOO_TIGHT)
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_thermostat_valvetappet_state_attribute_preserved(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Enabling the legacy percentage sensor still surfaces its valve_tappet_state attribute."""
    await setup_integration(hass, mock_config_entry)

    with patch("homeassistant.config_entries.RELOAD_AFTER_UPDATE_DELAY", 1):
        entity_registry.async_update_entity(
            "sensor.thermostat_valvetappet", disabled_by=None
        )
        await hass.async_block_till_done(wait_background_tasks=True)

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("sensor.thermostat_valvetappet")
    assert state is not None
    assert state.attributes["valve_tappet_state"] == "VALVE_TOO_TIGHT"


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "roomthermostats": [
                thermostat_gen2_device(
                    device_id="hdm:ZigBee:roomthermostat2_1",
                    name="Room Thermostat 2",
                    temperature=22.5,
                    humidity=45.0,
                    terminal_type=TerminalConfiguration.Type.FLOOR_SENSOR_CONNECTED,
                    terminal_temperature=28.5,
                    spec=SHCRoomThermostat2,
                )
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_room_thermostat_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A Room Thermostat II exposes room temperature, humidity and floor temperature."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.room_thermostat_2_temperature").state == "22.5"
    humidity = hass.states.get("sensor.room_thermostat_2_humidity")
    assert humidity.state == "45.0"
    assert (
        humidity.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )
    assert hass.states.get("sensor.room_thermostat_2_floor_temperature").state == "28.5"


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "roomthermostats": [
                thermostat_gen2_device(
                    device_id="hdm:ZigBee:roomthermostat2_1",
                    name="Room Thermostat 2",
                    spec=SHCRoomThermostat2,
                )
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_room_thermostat_optional_sensors_absent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Humidity and floor temperature are skipped when the device has none."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.room_thermostat_2_temperature") is not None
    assert hass.states.get("sensor.room_thermostat_2_humidity") is None
    assert hass.states.get("sensor.room_thermostat_2_floor_temperature") is None


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "roomthermostats": [
                thermostat_gen2_device(
                    device_id="hdm:ZigBee:roomthermostat2_1",
                    name="Room Thermostat 2",
                    terminal_type=TerminalConfiguration.Type.OUTDOOR_SENSOR_CONNECTED,
                    terminal_temperature=5.0,
                    spec=SHCRoomThermostat2,
                )
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_room_thermostat_no_floor_temperature_for_other_probe(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A terminal reading from a non-floor probe is not labeled as floor temperature."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.room_thermostat_2_floor_temperature") is None


def _twinguard_with_readings() -> MagicMock:
    """Build a Twinguard double with climate readings and ratings."""
    device = twinguard_device()
    device.temperature = 21.5
    device.humidity = 48.0
    device.purity = 750
    device.description = "Good air"
    for rating in (
        "combined_rating",
        "temperature_rating",
        "humidity_rating",
        "purity_rating",
    ):
        value = MagicMock()
        value.name = "GOOD"
        setattr(device, rating, value)
    return device


def _siren_power_supply() -> MagicMock:
    """Build an outdoor siren power-supply service double."""
    power_supply = MagicMock(spec=OutdoorSirenPowerSupplyService)
    power_supply.battery_percentage_remaining = 80
    power_supply.main_power_supply = (
        OutdoorSirenPowerSupplyService.MainPowerSupply.SOLAR
    )
    power_supply.solar_charging_score = (
        OutdoorSirenPowerSupplyService.SolarChargingScore.GOOD
    )
    return power_supply


@pytest.mark.parametrize(
    "device_buckets",
    [{"twinguards": [_twinguard_with_readings()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_twinguard_humidity_is_measurement(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Twinguard humidity is a measurement so long-term statistics are kept."""
    await setup_integration(hass, mock_config_entry)

    humidity = hass.states.get("sensor.twinguard_humidity")
    assert humidity is not None
    assert humidity.state == "48.0"
    assert (
        humidity.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )


@pytest.mark.parametrize(
    "device_buckets",
    [{"outdoor_sirens": [outdoor_siren_device(power_supply=_siren_power_supply())]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_outdoor_siren_power_supply_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The siren reports battery level, power source and solar charging."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.outdoor_siren_siren_battery").state == "80"
    assert hass.states.get("sensor.outdoor_siren_siren_power_source").state == "solar"
    assert hass.states.get("sensor.outdoor_siren_siren_solar_charging").state == "good"


@pytest.mark.parametrize(
    "device_buckets",
    [{"outdoor_sirens": [outdoor_siren_device()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_outdoor_siren_without_power_supply(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """No power-supply sensors are created without power-supply support."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.outdoor_siren_siren_battery") is None


@pytest.mark.parametrize(
    "device_buckets",
    [{"motion_detectors2": [motion_detector2_device(temperature=21.5)]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_motion_detector2_temperature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The Motion Detector II reports its temperature."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.motion_detector_temperature").state == "21.5"


_MD2_PUSH_DEVICE = motion_detector2_device(temperature=21.5)


@pytest.mark.parametrize(
    "device_buckets", [{"motion_detectors2": [_MD2_PUSH_DEVICE]}], indirect=True
)
@pytest.mark.usefixtures("mock_session")
async def test_motion_detector2_temperature_push_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A pushed device update refreshes the Motion Detector II temperature."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("sensor.motion_detector_temperature").state == "21.5"

    service_callback = next(
        iter(_MD2_PUSH_DEVICE.device_services[0].callbacks.values())
    )
    _MD2_PUSH_DEVICE.temperature = 19.0
    await hass.async_add_executor_job(service_callback)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.motion_detector_temperature").state == "19.0"


@pytest.mark.parametrize(
    "device_buckets",
    [{"micromodule_light_controls": [light_control_device()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_light_control_power_and_energy(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The Light Control reports power and energy."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.light_control_power").state == "12.5"
    assert hass.states.get("sensor.light_control_energy").state == "3.0"


@pytest.mark.parametrize(
    ("device_buckets", "expected"),
    [
        pytest.param(
            {"motion_detectors": [battery_only_device(batterylevel=level)]},
            expected,
            id=level.name.lower(),
        )
        for level, expected in (
            (BatteryLevelService.State.OK, "ok"),
            (BatteryLevelService.State.LOW_BATTERY, "low_battery"),
            (BatteryLevelService.State.CRITICAL_LOW, "critically_low_battery"),
            (
                BatteryLevelService.State.CRITICALLY_LOW_BATTERY,
                "critically_low_battery",
            ),
            (BatteryLevelService.State.NOT_AVAILABLE, STATE_UNKNOWN),
        )
    ],
    indirect=["device_buckets"],
)
@pytest.mark.usefixtures("mock_session", "entity_registry_enabled_by_default")
async def test_battery_level_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    expected: str,
) -> None:
    """Battery devices report their granular battery level."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.motion_battery_level")
    assert state is not None
    assert state.state == expected


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "shutter_contacts": [
                battery_only_device(
                    device_id="hdm:HomeMaticIP:nobattery",
                    name="No battery",
                    supports_batterylevel=False,
                )
            ],
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session", "entity_registry_enabled_by_default")
async def test_no_battery_level_without_support(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Devices without the BatteryLevel service get no sensor."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.no_battery_battery_level") is None


@pytest.mark.parametrize(
    "device_buckets",
    [{"motion_detectors": [battery_only_device()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_battery_level_disabled_by_default(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """The battery level is diagnostic detail, so it starts disabled."""
    await setup_integration(hass, mock_config_entry)

    entry = entity_registry.async_get("sensor.motion_battery_level")
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entry.unique_id == "serial-hdm:HomeMaticIP:motion1_battery_level"


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "shutter_contacts2": [
                shutter_contact2_device(
                    communication_quality=CommunicationQualityService.State.BAD
                )
            ],
            "micromodule_blinds": [micromodule_blinds_device()],
            "micromodule_shutter_controls": [micromodule_shutter_control_device()],
            "smart_plugs_compact": [smart_plug_compact_device()],
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_communication_quality_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Devices that report their radio link quality get a sensor for it."""
    await setup_integration(hass, mock_config_entry)

    assert (
        hass.states.get("sensor.shutter_contact_communication_quality").state == "BAD"
    )
    assert hass.states.get("sensor.blinds_communication_quality").state == "GOOD"
    assert (
        hass.states.get("sensor.micromodule_shutter_communication_quality").state
        == "GOOD"
    )
    assert (
        hass.states.get("sensor.smart_plug_compact_communication_quality").state
        == "GOOD"
    )


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "smart_plugs": [
                smart_plug_device(
                    device_id="hdm:ZigBee:plug-pv",
                    energy_yield=2500.0,
                )
            ],
            "smart_plugs_compact": [
                smart_plug_compact_device(
                    device_id="hdm:ZigBee:compact-pv",
                    name="Compact PV",
                    energy_yield=500.0,
                )
            ],
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_pv_yield_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A plug in Mini-PV mode reports its yield energy."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.smart_plug_energy_yield").state == "2.5"
    assert hass.states.get("sensor.compact_pv_energy_yield").state == "0.5"


@pytest.mark.parametrize(
    "device_buckets", [{"smart_plugs": [smart_plug_device()]}], indirect=True
)
@pytest.mark.usefixtures("mock_session")
async def test_plug_without_pv_has_no_yield_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A plug that does not report a yield gets no yield entities."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.smart_plug_energy_yield") is None


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "climate_controls": [
                climate_control_device(
                    next_setpoint_temperature=18.5,
                    next_setpoint_temperature_change="2026-11-25T22:00:00Z",
                    next_operation_mode=RoomClimateControlService.OperationMode.MANUAL,
                )
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_next_setpoint_temperature(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The room climate reports its next setpoint, change time and mode."""
    mock_session.room.return_value.name = "Living Room"
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.living_room_next_setpoint_temperature")
    assert state is not None
    assert state.state == "18.5"
    change = hass.states.get("sensor.living_room_next_setpoint_change")
    assert change is not None
    assert change.state == "2026-11-25T22:00:00+00:00"
    mode = hass.states.get("sensor.living_room_next_operation_mode")
    assert mode is not None
    assert mode.state == "manual"


@pytest.mark.parametrize(
    "device_buckets",
    [{"climate_controls": [climate_control_device()]}],
    indirect=True,
)
async def test_next_setpoint_temperature_unknown(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Without a scheduled change the sensor is unknown."""
    mock_session.room.return_value.name = "Living Room"
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.living_room_next_setpoint_temperature")
    assert state is not None
    assert state.state == STATE_UNKNOWN
    for entity_id in (
        "sensor.living_room_next_setpoint_change",
        "sensor.living_room_next_operation_mode",
    ):
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "device_buckets",
    [{"climate_controls": [climate_control_device()]}],
    indirect=True,
)
async def test_next_setpoint_shares_room_device_name(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Sensor, climate and binary sensor keep one device named after the room."""
    mock_session.room.return_value.name = "Living Room"
    with patch(
        "homeassistant.components.bosch_shc.PLATFORMS",
        [Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    entry = entity_registry.async_get("sensor.living_room_next_setpoint_temperature")
    assert entry is not None
    device = device_registry.async_get(entry.device_id)
    assert device is not None
    assert device.name == "Living Room"
    platforms = {
        item.domain for item in er.async_entries_for_device(entity_registry, device.id)
    }
    assert platforms == {"binary_sensor", "climate", "sensor"}


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "shutter_controls": [
                shutter_control_device(
                    device_id="hdm:ZigBee:calibrated",
                    name="Calibrated Shutter",
                    reference_moving_time_top_to_bottom_ms=21500,
                    reference_moving_time_bottom_to_top_ms=23000,
                ),
                shutter_control_device(
                    device_id="hdm:ZigBee:uncalibrated",
                    name="Uncalibrated Shutter",
                    calibrated=False,
                ),
            ],
            "micromodule_shutter_controls": [
                micromodule_shutter_control_device(
                    device_id="hdm:ZigBee:micromodule",
                    name="Micromodule Shutter",
                    reference_moving_time_top_to_bottom_ms=18000,
                ),
            ],
            "micromodule_blinds": [
                micromodule_blinds_device(
                    reference_moving_time_top_to_bottom_ms=19000,
                ),
            ],
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_reference_moving_time_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Shutter devices expose their calibrated travel times in seconds."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(
        "sensor.calibrated_shutter_reference_moving_time_top_to_bottom"
    )
    assert state is not None
    assert state.state == "21.5"
    state = hass.states.get(
        "sensor.calibrated_shutter_reference_moving_time_bottom_to_top"
    )
    assert state is not None
    assert state.state == "23.0"

    state = hass.states.get(
        "sensor.uncalibrated_shutter_reference_moving_time_top_to_bottom"
    )
    assert state is not None
    assert state.state == "unknown"

    state = hass.states.get(
        "sensor.micromodule_shutter_reference_moving_time_top_to_bottom"
    )
    assert state is not None
    assert state.state == "18.0"
    state = hass.states.get("sensor.blinds_reference_moving_time_top_to_bottom")
    assert state is not None
    assert state.state == "19.0"
