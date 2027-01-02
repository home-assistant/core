"""Test the Teslemetry sensor platform."""

from collections.abc import Callable
from copy import deepcopy
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientConnectionError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.const import Scope
from tesla_fleet_api.exceptions import (
    Forbidden,
    InvalidToken,
    ServiceUnavailable,
    TeslaFleetError,
)
from tesla_fleet_api.tesla.powerwall import PowerwallConnectionError
from teslemetry_stream import Signal
from teslemetry_stream.const import EnergyHistoryTotals

from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.teslemetry.const import (
    DOMAIN,
    ENERGY_HISTORY_FIELDS,
    STREAM_DISCONNECT_GRACE,
    SUBENTRY_TYPE_ENERGY_SITE,
)
from homeassistant.components.teslemetry.coordinator import (
    CHARGING_HISTORY_INTERVAL,
    ISSUE_MISSING_SCOPES,
    LOCAL_COMPONENTS_INTERVAL,
    LOCAL_CONFIG_INTERVAL,
    LOCAL_STATUS_INTERVAL,
    VEHICLE_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    CommonServiceArgument,
    EntityCategory,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, State
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from . import (
    _TEST_RSA_KEY_PEM,
    SITE_ID,
    assert_entities,
    assert_entities_alt,
    setup_paired_platform,
    setup_platform,
)
from .const import (
    CHARGING_HISTORY,
    ENERGY_TOTALS,
    ENERGY_TOTALS_NULL,
    LIVE_STATUS,
    METADATA,
    POWERWALL_COMPONENTS,
    POWERWALL_CONFIG,
    POWERWALL_STATUS,
    PRODUCTS,
    SITE_INFO,
    VEHICLE_DATA_ALT,
)

# VIN used across the Teslemetry test fixtures.
VEHICLE_VIN = "LRW3F7EK4NC700000"

AC_CHARGING_ENERGY_IN_ENTITY = "sensor.test_ac_charging_energy_in"
AC_CHARGING_POWER_ENTITY = "sensor.test_ac_charging_power"
CHARGE_ENERGY_ADDED_ENTITY = "sensor.test_charge_energy_added"
CHARGER_POWER_ENTITY = "sensor.test_charger_power"
ENERGY_HISTORY_ENTITY = "sensor.energy_site_battery_discharged"
# Midnight in Australia/Brisbane, the timezone site_info.json declares. Home
# Assistant runs on US/Pacific in tests, so a last_reset derived from its clock
# or from the event's created_at cannot produce this.
SITE_MIDNIGHT = "2024-09-18T00:00:00+10:00"
SUPERCHARGER_COST_ENTITY = "sensor.test_supercharger_cost_aud"
SUPERCHARGER_ENERGY_ENTITY = "sensor.test_supercharger_energy"
LAST_SUPERCHARGER_COST_ENTITY = "sensor.test_last_supercharger_cost"
LAST_SUPERCHARGER_ENERGY_ENTITY = "sensor.test_last_supercharger_energy"
WALL_CONNECTOR_ENERGY_ENTITY = "sensor.wall_connector_energy_delivered"
WALL_CONNECTOR_ENERGY_ENTITY_2 = "sensor.wall_connector_energy_delivered_2"

LOCAL_COMPONENTS_KEYS = (
    *(
        f"pv_string_{string}_{measurement}"
        for string in "abcdef"
        for measurement in ("voltage", "current", "state")
    ),
    "pv_power",
)

SUPERCHARGER_KEYS = (
    "supercharger_energy",
    "supercharger_cost_aud",
    "last_supercharger_session",
    "last_supercharger_energy",
    "last_supercharger_cost",
    "last_supercharger_location",
)

LOCAL_UNIT_KEYS = ("energy_remaining", "full_pack_energy", "percentage_charged")
LEADER_DIN = "1707000-30-L--TG10000000000A"
# Powerwalls are keyed by DIN and expansions by serial number.
LOCAL_UNIT_IDS = (LEADER_DIN, "TG10000000002C", "TG10000000003D")
POWERWALL_3_KEYS = (
    "battery_power",
    "ac_power",
    "ac_voltage_ab",
    "ac_voltage_an",
    "ac_voltage_bn",
    "ac_frequency",
    "pch_firmware",
    "pws_firmware",
)

# Per-tire TPMS warning objects including the Tesla Semi.
TPMS_NO_WARNINGS = {
    "frontLeft": False,
    "frontRight": False,
    "rearLeft": False,
    "rearRight": False,
    "semiMiddleAxleLeft2": False,
    "semiMiddleAxleRight2": False,
    "semiRearAxleLeft": False,
    "semiRearAxleLeft2": False,
    "semiRearAxleRight": False,
    "semiRearAxleRight2": False,
}


def _metadata_with_driver_assist(driver_assist: str | None) -> dict:
    """Return a metadata response with the vehicle's driver-assist hardware set."""
    metadata = deepcopy(METADATA)
    metadata["vehicles"][VEHICLE_VIN]["config"]["driver_assist"] = driver_assist
    return metadata


def _live_status(**overrides: object) -> dict:
    """Return a copy of the live_status document with overrides applied."""
    data = deepcopy(LIVE_STATUS["response"])
    data.update(overrides)
    return data


async def test_energy_live_status_stream_updates(
    hass: HomeAssistant,
    mock_energy_live_stream: MagicMock,
) -> None:
    """A streamed live_status document drives the energy sensor states."""
    await setup_platform(hass, [Platform.SENSOR])

    # The REST cold read populated the fixture values.
    assert hass.states.get("sensor.energy_site_solar_power").state == "1.185"
    assert hass.states.get("sensor.wall_connector_power").state == "0.0"

    live_status = _live_status(solar_power=456)
    live_status["wall_connectors"][0]["wall_connector_power"] = 789
    mock_energy_live_stream.send(live_status)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.energy_site_solar_power").state == "0.456"
    assert hass.states.get("sensor.wall_connector_power").state == "0.789"


@pytest.mark.usefixtures("mock_energy_only")
async def test_energy_only_account_streams_live_status(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_stream_listen: AsyncMock,
    mock_energy_live_stream: MagicMock,
) -> None:
    """An energy-only account starts one stream and streams live_status to sensors."""
    entry = await setup_platform(hass, [Platform.SENSOR])
    assert entry.state is ConfigEntryState.LOADED

    # The account-wide stream is started and the live_status listener registered.
    mock_stream_listen.assert_called_once()
    mock_energy_live_stream.assert_called_once()

    mock_energy_live_stream.send(_live_status(solar_power=999))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.energy_site_solar_power").state == "0.999"

    # Credit sensors are still created for an energy-only account.
    assert entry.unique_id is not None
    assert entity_registry.async_get_entity_id(
        Platform.SENSOR, "teslemetry", f"{entry.unique_id}_credit_quota"
    )


@pytest.mark.parametrize(
    ("has_battery", "expected"),
    [
        pytest.param(True, "0", id="battery"),
        pytest.param(False, None, id="no_battery"),
    ],
)
async def test_energy_percentage_charged_requires_battery(
    hass: HomeAssistant,
    mock_live_status: AsyncMock,
    mock_site_info: AsyncMock,
    has_battery: bool,
    expected: str | None,
) -> None:
    """The battery level sensor is created for battery sites even when Tesla omits it at 0 %."""
    live_status = deepcopy(LIVE_STATUS)
    del live_status["response"]["percentage_charged"]
    mock_live_status.side_effect = lambda: deepcopy(live_status)
    site_info = deepcopy(SITE_INFO)
    site_info["response"]["components"]["battery"] = has_battery
    mock_site_info.side_effect = lambda: deepcopy(site_info)

    await setup_platform(hass, [Platform.SENSOR])

    state = hass.states.get("sensor.energy_site_percentage_charged")
    assert (state and state.state) == expected


@pytest.mark.parametrize(
    ("grid_services_enabled", "expected"),
    [
        pytest.param(True, "0.0", id="grid_services"),
        pytest.param(False, None, id="no_grid_services"),
    ],
)
async def test_energy_grid_services_power_requires_grid_services(
    hass: HomeAssistant,
    mock_live_status: AsyncMock,
    mock_site_info: AsyncMock,
    grid_services_enabled: bool,
    expected: str | None,
) -> None:
    """The grid services power sensor is created for enrolled sites even when Tesla omits it outside an event."""
    live_status = deepcopy(LIVE_STATUS)
    del live_status["response"]["grid_services_power"]
    mock_live_status.side_effect = lambda: deepcopy(live_status)
    site_info = deepcopy(SITE_INFO)
    site_info["response"]["components"]["grid_services_enabled"] = grid_services_enabled
    mock_site_info.side_effect = lambda: deepcopy(site_info)

    await setup_platform(hass, [Platform.SENSOR])

    state = hass.states.get("sensor.energy_site_grid_services_power")
    assert (state and state.state) == expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
    mock_energy_totals_stream: MagicMock,
    mock_wall_connector_totals_stream: MagicMock,
) -> None:
    """Tests that the sensor entities with the legacy polling are correct."""

    freezer.move_to("2024-01-01 00:00:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entry = await setup_platform(hass, [Platform.SENSOR])

    mock_energy_totals_stream.send()
    mock_wall_connector_totals_stream.send()
    await hass.async_block_till_done()

    assert_entities(hass, entry.entry_id, entity_registry, snapshot)

    # Coordinator refresh
    mock_vehicle_data.return_value = VEHICLE_DATA_ALT
    freezer.tick(VEHICLE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert_entities_alt(hass, entry.entry_id, entity_registry, snapshot)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_streaming(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_vehicle_data: AsyncMock,
    mock_metadata: AsyncMock,
    mock_add_listener: AsyncMock,
) -> None:
    """Tests that the sensor entities with streaming are correct."""

    freezer.move_to("2024-01-01 00:00:00+00:00")

    # miles_since_reset and self_driving_miles_since_reset are HW4-only fields.
    mock_metadata.return_value = _metadata_with_driver_assist("TeslaAP4")

    entry = await setup_platform(hass, [Platform.SENSOR])

    # Stream update
    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                Signal.BATTERY_LEVEL: 90,
                Signal.DC_CHARGING_ENERGY_IN: 10,
                Signal.AC_CHARGING_ENERGY_IN: 10.543,
                Signal.AC_CHARGING_POWER: 2,
                Signal.CHARGING_CABLE_TYPE: None,
                Signal.TIME_TO_FULL_CHARGE: 0.166666667,
                Signal.MINUTES_TO_ARRIVAL: None,
                Signal.LIFETIME_ENERGY_GAINED_REGEN: 1234.5,
                Signal.MILES_SINCE_RESET: 678.9,
                Signal.SELF_DRIVING_MILES_SINCE_RESET: 123.4,
            },
            "credits": {
                "type": "wake_up",
                "cost": 20,
                "name": "wake_up",
                "balance": 1980,
                "quota": {
                    "used": 212,
                    "fraction": 0.212,
                    "reset_at": "2026-07-10T00:00:00.000Z",
                },
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    # A credit event without quota data should not clear quota usage.
    mock_add_listener.send(
        {
            "credits": {
                "type": "wake_up",
                "cost": 0,
                "name": "wake_up",
                "balance": 1980,
            },
            "createdAt": "2024-10-04T10:45:18.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.teslemetry_command_quota_used").state == "21.2"

    # Reload the entry
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    # Assert the entities restored their values with concrete assertions
    assert hass.states.get("sensor.test_charging").state == "charging"
    assert hass.states.get("sensor.test_battery_level").state == "90"
    assert hass.states.get(CHARGE_ENERGY_ADDED_ENTITY).state == "10"
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "2"
    assert hass.states.get(AC_CHARGING_ENERGY_IN_ENTITY).state == "10.543"
    assert hass.states.get("sensor.test_charge_cable").state == "unknown"
    assert hass.states.get("sensor.test_time_to_full_charge").state == "unknown"
    assert hass.states.get("sensor.test_time_to_arrival").state == "unknown"
    assert hass.states.get("sensor.teslemetry_command_credits").state == "1980"
    assert (quota_state := hass.states.get("sensor.teslemetry_command_quota_used"))
    assert quota_state.state == "21.2"

    assert (regen := hass.states.get("sensor.test_lifetime_energy_gained_regen"))
    assert regen.state == "1234.5"
    assert regen.attributes["device_class"] == "energy"
    assert regen.attributes["state_class"] == "total_increasing"
    assert regen.attributes["unit_of_measurement"] == "kWh"

    # Distance sensors are declared in native miles, HA displays them in the
    # hass unit system's default (km in tests).
    assert (miles := hass.states.get("sensor.test_miles_since_reset"))
    assert miles.state == "1092.5836416"
    assert miles.attributes["device_class"] == "distance"
    assert miles.attributes["state_class"] == "total_increasing"
    assert miles.attributes["unit_of_measurement"] == "km"

    assert (fsd_miles := hass.states.get("sensor.test_self_driving_miles_since_reset"))
    assert fsd_miles.state == "198.5930496"
    assert fsd_miles.attributes["device_class"] == "distance"
    assert fsd_miles.attributes["state_class"] == "total_increasing"
    assert fsd_miles.attributes["unit_of_measurement"] == "km"

    assert [
        entity_registry.async_get(entity_id)
        for entity_id in (
            AC_CHARGING_ENERGY_IN_ENTITY,
            "sensor.test_lifetime_energy_gained_regen",
            "sensor.test_miles_since_reset",
            "sensor.test_self_driving_miles_since_reset",
        )
    ] == snapshot


@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param(AC_CHARGING_ENERGY_IN_ENTITY, id="ac_charging_energy_in"),
        pytest.param(AC_CHARGING_POWER_ENTITY, id="ac_charging_power"),
        pytest.param(
            "sensor.test_lifetime_energy_gained_regen",
            id="lifetime_energy_gained_regen",
        ),
        pytest.param("sensor.test_miles_since_reset", id="miles_since_reset"),
        pytest.param(
            "sensor.test_self_driving_miles_since_reset",
            id="self_driving_miles_since_reset",
        ),
    ],
)
async def test_new_streaming_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_metadata: AsyncMock,
    mock_add_listener: AsyncMock,
    entity_id: str,
) -> None:
    """Test the newer streaming sensors are disabled-by-default diagnostics."""

    # miles_since_reset and self_driving_miles_since_reset are HW4-only fields.
    mock_metadata.return_value = _metadata_with_driver_assist("TeslaAP4")

    await setup_platform(hass, [Platform.SENSOR])

    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entry.entity_category is EntityCategory.DIAGNOSTIC


@pytest.mark.parametrize(
    "entity_id",
    [
        "sensor.test_miles_since_reset",
        "sensor.test_self_driving_miles_since_reset",
    ],
    ids=["miles_since_reset", "self_driving_miles_since_reset"],
)
@pytest.mark.parametrize(
    ("firmware", "driver_assist", "expected"),
    [
        ("2025.44.25.5", "TeslaAP4", True),
        ("2025.44.25.5", "TeslaAP3", False),
        ("2025.44.25.5", None, False),
        ("2025.44.25.4", "TeslaAP4", False),
        ("2025.44.25.4", "TeslaAP3", False),
    ],
    ids=[
        "hw4_at_threshold",
        "hw3_at_threshold",
        "unknown_at_threshold",
        "hw4_below_threshold",
        "hw3_below_threshold",
    ],
)
async def test_hw4_mileage_sensors_gating(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_metadata: AsyncMock,
    mock_products: AsyncMock,
    mock_add_listener: AsyncMock,
    entity_id: str,
    firmware: str,
    driver_assist: str | None,
    expected: bool,
) -> None:
    """Test HW4 mileage sensors need both AP4 hardware and qualifying firmware."""

    metadata = _metadata_with_driver_assist(driver_assist)
    metadata["vehicles"][VEHICLE_VIN]["firmware"] = firmware
    mock_metadata.return_value = metadata

    # A streaming vehicle is never polled, so vehicle_config is only in metadata.
    products = deepcopy(PRODUCTS)
    del products["response"][0]["vehicle_config"]
    mock_products.return_value = products

    await setup_platform(hass, [Platform.SENSOR])

    assert (entity_registry.async_get(entity_id) is not None) is expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("signal", "entity_id", "streamed_value", "expected_state"),
    [
        (
            Signal.TPMS_PRESSURE_FL,
            "sensor.test_tire_pressure_front_left",
            2.7,
            39.679063381059,
        ),
        (
            Signal.TPMS_PRESSURE_FR,
            "sensor.test_tire_pressure_front_right",
            2.7,
            39.679063381059,
        ),
        (
            Signal.TPMS_PRESSURE_RL,
            "sensor.test_tire_pressure_rear_left",
            2.7,
            39.679063381059,
        ),
        (
            Signal.TPMS_PRESSURE_RR,
            "sensor.test_tire_pressure_rear_right",
            2.7,
            39.679063381059,
        ),
        (
            Signal.ISOLATION_RESISTANCE,
            "sensor.test_isolation_resistance",
            2.5,
            2.5,
        ),
    ],
    ids=["tpms_fl", "tpms_fr", "tpms_rl", "tpms_rr", "isolation_resistance"],
)
async def test_sensors_streaming_unit_conversion(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    mock_add_listener: AsyncMock,
    signal: Signal,
    entity_id: str,
    streamed_value: float,
    expected_state: float,
) -> None:
    """Test streamed TPMS pressure and isolation resistance are converted to their declared units."""

    await setup_platform(hass, [Platform.SENSOR])

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {signal: streamed_value},
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(expected_state)


async def test_sensors_streaming_dc_charging(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
) -> None:
    """Test streamed charge energy added and charger power cover DC charging."""
    await setup_platform(hass, [Platform.SENSOR])
    vin = VEHICLE_DATA_ALT["response"]["vin"]

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {
                Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                Signal.AC_CHARGING_ENERGY_IN: 0,
                Signal.AC_CHARGING_POWER: 0,
                Signal.DC_CHARGING_ENERGY_IN: 31.5,
                Signal.DC_CHARGING_POWER: 148.2,
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(CHARGE_ENERGY_ADDED_ENTITY).state == "31.5"
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "148.2"

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {
                Signal.AC_CHARGING_POWER: 7,
                Signal.DC_CHARGING_POWER: 0,
            },
            "createdAt": "2024-10-04T10:45:18.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "7"


async def test_sensors_streaming_ac_charging_energy_added(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
) -> None:
    """Test charge energy added uses battery energy rather than wall energy on AC."""
    await setup_platform(hass, [Platform.SENSOR])

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                Signal.AC_CHARGING_ENERGY_IN: 1.543,
                Signal.AC_CHARGING_POWER: 7,
                Signal.DC_CHARGING_ENERGY_IN: 1.24,
                Signal.DC_CHARGING_POWER: 0,
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(CHARGE_ENERGY_ADDED_ENTITY).state == "1.24"
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "7"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_streaming_ac_charging_power(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
) -> None:
    """Test AC charging power reports only the AC draw beside charger power."""
    await setup_platform(hass, [Platform.SENSOR])
    vin = VEHICLE_DATA_ALT["response"]["vin"]

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {
                Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                Signal.AC_CHARGING_POWER: 7.2,
                Signal.DC_CHARGING_POWER: 0,
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(AC_CHARGING_POWER_ENTITY))
    assert state.state == "7.2"
    assert state.attributes["friendly_name"] == "Test AC charging power"
    assert state.attributes["device_class"] == "power"
    assert state.attributes["state_class"] == "measurement"
    assert state.attributes["unit_of_measurement"] == "kW"
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "7.2"

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {
                Signal.AC_CHARGING_POWER: 0,
                Signal.DC_CHARGING_POWER: 148.2,
            },
            "createdAt": "2024-10-04T10:45:18.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(AC_CHARGING_POWER_ENTITY).state == "0"
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "148.2"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_streaming_ac_charging_power_ended(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
) -> None:
    """Test AC charging power drops to zero on a charge state alone."""
    await setup_platform(hass, [Platform.SENSOR])
    vin = VEHICLE_DATA_ALT["response"]["vin"]

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {
                Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                Signal.AC_CHARGING_POWER: 7.2,
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(AC_CHARGING_POWER_ENTITY).state == "7.2"

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateComplete"},
            "createdAt": "2024-10-04T10:45:18.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(AC_CHARGING_POWER_ENTITY).state == "0"


async def test_sensors_streaming_dc_charging_ended(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
) -> None:
    """Test charger power drops a lingering DC value once charging stops."""
    await setup_platform(hass, [Platform.SENSOR])
    vin = VEHICLE_DATA_ALT["response"]["vin"]

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {
                Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                Signal.AC_CHARGING_POWER: 0,
                Signal.DC_CHARGING_POWER: 148.2,
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "148.2"

    # DC power is not reset, only the charge state changes
    mock_add_listener.send(
        {
            "vin": vin,
            "data": {Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateDisconnected"},
            "createdAt": "2024-10-04T10:45:18.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "0"

    # A lingering DC value resent while not charging stays ignored
    mock_add_listener.send(
        {
            "vin": vin,
            "data": {Signal.DC_CHARGING_POWER: 148.2},
            "createdAt": "2024-10-04T10:45:19.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "0"

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {
                Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                Signal.AC_CHARGING_POWER: 7,
            },
            "createdAt": "2024-10-04T10:45:20.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(CHARGER_POWER_ENTITY).state == "7"


@pytest.mark.parametrize(
    ("messages", "expected_state"),
    [
        pytest.param(
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.DC_CHARGING_POWER: 150,
                },
                {Signal.DC_CHARGING_POWER: 0},
            ],
            "0",
            id="dc_power_zero_without_ac",
        ),
        pytest.param(
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.DC_CHARGING_POWER: 150,
                },
                {Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateComplete"},
            ],
            "0",
            id="charging_ended_without_ac",
        ),
        pytest.param(
            [{Signal.DC_CHARGING_POWER: 150}],
            "150",
            id="dc_power_before_any_charge_state",
        ),
        pytest.param(
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.DC_CHARGING_POWER: 150,
                },
                {Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateComplete"},
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.AC_CHARGING_POWER: 7,
                },
            ],
            "7",
            id="ac_charging_after_dc_session",
        ),
    ],
)
async def test_sensors_streaming_charger_power_sequence(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
    messages: list[dict[Signal, str | float | None]],
    expected_state: str,
) -> None:
    """Test charger power once each streamed message has been processed."""
    await setup_platform(hass, [Platform.SENSOR])

    for message in messages:
        mock_add_listener.send(
            {
                "vin": VEHICLE_DATA_ALT["response"]["vin"],
                "data": message,
                "createdAt": "2024-10-04T10:45:17.537Z",
            }
        )
        await hass.async_block_till_done()
    assert hass.states.get(CHARGER_POWER_ENTITY).state == expected_state


@pytest.mark.parametrize(
    ("restored_state", "messages", "expected_state"),
    [
        pytest.param(
            "148.2",
            [{Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateDisconnected"}],
            "0",
            id="charging_ended_before_any_charge_state",
        ),
        pytest.param(
            "148.2",
            [
                {Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging"},
                {Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateDisconnected"},
            ],
            "0",
            id="charging_ended_after_charging_state",
        ),
        pytest.param(
            "148.2",
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.AC_CHARGING_POWER: 0,
                }
            ],
            "148.2",
            id="ac_power_zero_while_dc_charging",
        ),
        pytest.param(
            "148.2",
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.AC_CHARGING_POWER: 0,
                },
                {Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateComplete"},
            ],
            "0",
            id="held_ac_power_zero_released_when_charging_ends",
        ),
        pytest.param(
            "148.2",
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.AC_CHARGING_POWER: 0,
                },
                {Signal.DC_CHARGING_POWER: 150},
            ],
            "150",
            id="held_ac_power_zero_superseded_by_dc_power",
        ),
        pytest.param(
            "7.2",
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.DC_CHARGING_POWER: 0,
                }
            ],
            "7.2",
            id="dc_power_zero_while_ac_charging",
        ),
        pytest.param(
            "148.2",
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.AC_CHARGING_POWER: None,
                }
            ],
            "148.2",
            id="ac_power_null_while_dc_charging",
        ),
        pytest.param(
            "148.2",
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateCharging",
                    Signal.AC_CHARGING_POWER: 0,
                    Signal.DC_CHARGING_POWER: None,
                }
            ],
            "0",
            id="no_power_from_either_source",
        ),
        pytest.param(
            "7.2",
            [{Signal.AC_CHARGING_POWER: 0}],
            "0",
            id="ac_power_zero_before_any_charge_state",
        ),
        pytest.param(
            "148.2",
            [{Signal.DC_CHARGING_POWER: 0}],
            "0",
            id="dc_power_zero_before_any_charge_state",
        ),
        pytest.param(
            "7.2",
            [
                {
                    Signal.DETAILED_CHARGE_STATE: "DetailedChargeStateUnknown",
                    Signal.AC_CHARGING_POWER: 0,
                }
            ],
            "0",
            id="ac_power_zero_with_unknown_charge_state",
        ),
    ],
)
async def test_sensors_streaming_charger_power_restored(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
    restored_state: str,
    messages: list[dict[Signal, str | float | None]],
    expected_state: str,
) -> None:
    """Test when a restored charger power is kept or replaced."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(CHARGER_POWER_ENTITY, restored_state),
                {
                    "native_value": float(restored_state),
                    "native_unit_of_measurement": "kW",
                },
            ),
        ),
    )
    await setup_platform(hass, [Platform.SENSOR])
    assert hass.states.get(CHARGER_POWER_ENTITY).state == restored_state

    for message in messages:
        mock_add_listener.send(
            {
                "vin": VEHICLE_DATA_ALT["response"]["vin"],
                "data": message,
                "createdAt": "2024-10-04T10:45:17.537Z",
            }
        )
        await hass.async_block_till_done()
    assert hass.states.get(CHARGER_POWER_ENTITY).state == expected_state


@pytest.mark.parametrize(
    ("updates", "expected_delay", "expected_energy"),
    [
        pytest.param(
            [
                {
                    Signal.MINUTES_TO_ARRIVAL: 12.5,
                    Signal.ROUTE_TRAFFIC_MINUTES_DELAY: 3,
                    Signal.EXPECTED_ENERGY_PERCENT_AT_TRIP_ARRIVAL: 62,
                },
                # The car keeps reporting the last trip's arrival energy and
                # traffic delay after arriving, but MinutesToArrival goes null.
                {
                    Signal.MINUTES_TO_ARRIVAL: None,
                    Signal.ROUTE_TRAFFIC_MINUTES_DELAY: 0,
                    Signal.EXPECTED_ENERGY_PERCENT_AT_TRIP_ARRIVAL: 62,
                },
            ],
            ["3", STATE_UNKNOWN],
            ["62", STATE_UNKNOWN],
            id="route_ends",
        ),
        pytest.param(
            [
                {
                    Signal.MINUTES_TO_ARRIVAL: 12.5,
                    Signal.ROUTE_TRAFFIC_MINUTES_DELAY: 3,
                },
                {
                    Signal.MINUTES_TO_ARRIVAL: None,
                    Signal.ROUTE_TRAFFIC_MINUTES_DELAY: 0,
                },
                {
                    Signal.MINUTES_TO_ARRIVAL: 30.0,
                    Signal.ROUTE_TRAFFIC_MINUTES_DELAY: 5,
                },
            ],
            ["3", STATE_UNKNOWN, "5"],
            [],
            id="route_restarts",
        ),
        pytest.param(
            [
                {
                    Signal.MINUTES_TO_ARRIVAL: 12.5,
                    Signal.ROUTE_TRAFFIC_MINUTES_DELAY: 3,
                },
                {Signal.MINUTES_TO_ARRIVAL: None},
                {Signal.MINUTES_TO_ARRIVAL: 20.0},
            ],
            ["3", STATE_UNKNOWN, "3"],
            [],
            id="route_restarts_with_unchanged_value",
        ),
        pytest.param(
            [
                {Signal.ROUTE_TRAFFIC_MINUTES_DELAY: 3},
                {Signal.MINUTES_TO_ARRIVAL: 12.5},
            ],
            ["3"],
            [],
            id="waits_for_minutes_to_arrival",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_streaming_active_route(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
    updates: list[dict[Signal, float | None]],
    expected_delay: list[str],
    expected_energy: list[str],
) -> None:
    """Test the streaming active route sensors only report during navigation."""
    await setup_platform(hass, [Platform.SENSOR])
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    for data in updates:
        mock_add_listener.send(
            {
                "vin": VEHICLE_DATA_ALT["response"]["vin"],
                "data": data,
                "createdAt": "2026-09-28T08:40:00.000Z",
            }
        )
        await hass.async_block_till_done()

    assert [
        event.data["new_state"].state
        for event in events
        if event.data["entity_id"] == "sensor.test_traffic_delay"
    ] == expected_delay
    assert [
        event.data["new_state"].state
        for event in events
        if event.data["entity_id"] == "sensor.test_state_of_charge_at_arrival"
    ] == expected_energy


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_streaming_tpms_none_clears_state(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    mock_add_listener: AsyncMock,
) -> None:
    """A None streamed TPMS pressure must clear the entity, not pass through the converter."""
    entity_id = "sensor.test_tire_pressure_front_left"
    await setup_platform(hass, [Platform.SENSOR])
    vin = VEHICLE_DATA_ALT["response"]["vin"]

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {Signal.TPMS_PRESSURE_FL: 2.7},
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state != STATE_UNKNOWN

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {Signal.TPMS_PRESSURE_FL: None},
            "createdAt": "2024-10-04T10:45:18.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("signal", "entity_id"),
    [
        pytest.param(
            Signal.TPMS_HARD_WARNINGS,
            "sensor.test_tire_pressure_hard_warnings",
            id="hard",
        ),
        pytest.param(
            Signal.TPMS_SOFT_WARNINGS,
            "sensor.test_tire_pressure_soft_warnings",
            id="soft",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_streaming_tpms_warnings(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
    signal: Signal,
    entity_id: str,
) -> None:
    """Test TPMS warning sensors report how many tires are in warning."""
    await setup_platform(hass, [Platform.SENSOR])
    vin = VEHICLE_DATA_ALT["response"]["vin"]

    for warnings, expected_state in (
        ({**TPMS_NO_WARNINGS, "frontRight": True, "rearLeft": True}, "2"),
        (TPMS_NO_WARNINGS, "0"),
        (None, STATE_UNKNOWN),
    ):
        mock_add_listener.send(
            {
                "vin": vin,
                "data": {signal: warnings},
                "createdAt": "2024-10-04T10:45:17.537Z",
            }
        )
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == expected_state


@pytest.mark.parametrize(
    "raw_value",
    [
        pytest.param("FollowDistanceUnknown", id="unknown"),
        pytest.param(None, id="none"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cruise_follow_distance_unknown(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    mock_add_listener: AsyncMock,
    raw_value: str | None,
) -> None:
    """An unknown streamed follow distance must clear the numeric sensor."""
    entity_id = "sensor.test_cruise_follow_distance"
    await setup_platform(hass, [Platform.SENSOR])
    vin = VEHICLE_DATA_ALT["response"]["vin"]

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {Signal.CRUISE_FOLLOW_DISTANCE: "FollowDistance3"},
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "3"

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {Signal.CRUISE_FOLLOW_DISTANCE: raw_value},
            "createdAt": "2024-10-04T10:45:18.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("key", "signal", "raw_value", "state"),
    [
        ("di_state_f", Signal.DI_STATE_F, "Standby", "standby"),
        ("di_state_r", Signal.DI_STATE_R, "Standby", "standby"),
        ("di_state_rel", Signal.DI_STATE_REL, "Standby", "standby"),
        ("di_state_rer", Signal.DI_STATE_RER, "Standby", "standby"),
        ("sentry_mode", Signal.SENTRY_MODE, "Armed", "armed"),
        (
            "forward_collision_warning",
            Signal.FORWARD_COLLISION_WARNING,
            "Average",
            "average",
        ),
        (
            "guest_mode_mobile_access_state",
            Signal.GUEST_MODE_MOBILE_ACCESS_STATE,
            "Authenticated",
            "authenticated",
        ),
        (
            "lane_departure_avoidance",
            Signal.LANE_DEPARTURE_AVOIDANCE,
            "Warning",
            "warning",
        ),
        ("powershare_status", Signal.POWERSHARE_STATUS, "Enabled", "enabled"),
        ("powershare_stop_reason", Signal.POWERSHARE_STOP_REASON, "Fault", "fault"),
        ("powershare_type", Signal.POWERSHARE_TYPE, "Home", "home"),
        (
            "scheduled_charging_mode",
            Signal.SCHEDULED_CHARGING_MODE,
            "StartAt",
            "start_at",
        ),
        ("speed_limit_warning", Signal.SPEED_LIMIT_WARNING, "Chime", "chime"),
        ("tonneau_tent_mode", Signal.TONNEAU_TENT_MODE, "Active", "active"),
        ("lights_turn_signal", Signal.LIGHTS_TURN_SIGNAL, "Left", "left"),
        ("hvac_power_state", Signal.HVAC_POWER, "On", "on"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_streaming_enum_none_clears_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_vehicle_data: AsyncMock,
    mock_add_listener: AsyncMock,
    key: str,
    signal: Signal,
    raw_value: str,
    state: str,
) -> None:
    """A None streamed value must clear the entity, not leave it stale."""
    await setup_platform(hass, [Platform.SENSOR])
    vin = VEHICLE_DATA_ALT["response"]["vin"]
    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, f"{vin}-{key}")
    assert entity_id is not None

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {signal: raw_value},
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == state

    mock_add_listener.send(
        {
            "vin": vin,
            "data": {signal: None},
            "createdAt": "2024-10-04T10:45:18.537Z",
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


def test_energy_history_fields_match_stream_totals() -> None:
    """The sensor key list mirrors the totals the stream event carries."""
    assert list(EnergyHistoryTotals.__dataclass_fields__) == ENERGY_HISTORY_FIELDS


async def test_energy_history_stream_updates(
    hass: HomeAssistant,
    mock_energy_totals_stream: MagicMock,
) -> None:
    """A streamed energy_totals event drives the history sensors and their last_reset."""
    await setup_platform(hass, [Platform.SENSOR])

    # Nothing has streamed yet, so the sensors are available but hold no value.
    assert (state := hass.states.get(ENERGY_HISTORY_ENTITY))
    assert state.state == STATE_UNKNOWN
    assert "last_reset" not in state.attributes

    mock_energy_totals_stream.send()
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENERGY_HISTORY_ENTITY))
    assert state.state == "0.036"
    assert state.attributes["state_class"] == "total"
    assert state.attributes["last_reset"] == SITE_MIDNIGHT
    assert hass.states.get("sensor.energy_site_solar_generated").state == "0.724"


async def test_energy_history_late_event_keeps_previous_day(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_energy_totals_stream: MagicMock,
) -> None:
    """A late event finalising the previous day keeps that day's last_reset.

    The server finalises a day after the site's local midnight. Deriving
    last_reset from the current day instead would start a second cycle and bank
    the whole of the previous day again.
    """
    # 00:05 on the 19th in Brisbane, so "today" at the site is no longer the 18th.
    freezer.move_to("2024-09-18T14:05:00+00:00")
    await setup_platform(hass, [Platform.SENSOR])

    mock_energy_totals_stream.send(date="2024-09-18")
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENERGY_HISTORY_ENTITY))
    assert state.attributes["last_reset"] == SITE_MIDNIGHT


async def test_energy_history_cache_snapshot_populates_sensors(
    hass: HomeAssistant,
    mock_energy_totals_stream: MagicMock,
) -> None:
    """The connect-time snapshot is applied exactly like a live update."""
    await setup_platform(hass, [Platform.SENSOR])

    mock_energy_totals_stream.send(is_cache=True)
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENERGY_HISTORY_ENTITY))
    assert state.state == "0.036"
    assert state.attributes["last_reset"] == SITE_MIDNIGHT


@pytest.mark.parametrize(
    ("totals", "expected"),
    [
        pytest.param(ENERGY_TOTALS, "0.0", id="absent_field_sent_as_zero"),
        pytest.param(ENERGY_TOTALS_NULL, STATE_UNKNOWN, id="empty_day_sent_as_null"),
    ],
)
async def test_energy_history_zero_and_null_totals(
    hass: HomeAssistant,
    mock_energy_totals_stream: MagicMock,
    totals: dict[str, float | None],
    expected: str,
) -> None:
    """A zero total reads as zero and a null total reads as unknown, never unavailable."""
    await setup_platform(hass, [Platform.SENSOR])

    mock_energy_totals_stream.send(totals)
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.energy_site_grid_imported"))
    assert state.state == expected
    assert state.attributes["last_reset"] == SITE_MIDNIGHT


@pytest.mark.parametrize(
    "installation_time_zone",
    [pytest.param("", id="not_provided"), pytest.param("Mars/Olympus", id="unknown")],
)
async def test_energy_history_time_zone_fallback(
    hass: HomeAssistant,
    mock_site_info: AsyncMock,
    mock_energy_totals_stream: MagicMock,
    installation_time_zone: str,
) -> None:
    """Without a usable site timezone, last_reset falls back to Home Assistant's."""
    site_info = deepcopy(SITE_INFO)
    site_info["response"]["installation_time_zone"] = installation_time_zone
    mock_site_info.side_effect = lambda: deepcopy(site_info)

    await setup_platform(hass, [Platform.SENSOR])

    mock_energy_totals_stream.send()
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENERGY_HISTORY_ENTITY))
    # Home Assistant runs on US/Pacific in tests, which was in PDT on this date.
    assert state.attributes["last_reset"] == "2024-09-18T00:00:00-07:00"


@pytest.mark.parametrize(
    ("entity_id", "connected", "expected_state"),
    [
        pytest.param(ENERGY_HISTORY_ENTITY, True, "0.036", id="history_connected"),
        pytest.param(
            ENERGY_HISTORY_ENTITY, False, STATE_UNAVAILABLE, id="history_disconnected"
        ),
        pytest.param(
            WALL_CONNECTOR_ENERGY_ENTITY, True, "7.25", id="wall_connector_connected"
        ),
        pytest.param(
            WALL_CONNECTOR_ENERGY_ENTITY,
            False,
            STATE_UNAVAILABLE,
            id="wall_connector_disconnected",
        ),
    ],
)
async def test_energy_history_update_entity_service(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
    mock_energy_totals_stream: MagicMock,
    mock_wall_connector_totals_stream: MagicMock,
    entity_id: str,
    connected: bool,
    expected_state: str,
) -> None:
    """The generic update service leaves the stream totals sensors as the stream set them.

    The stream is their only source, so the service must neither fail on a
    healthy stream nor revive stale totals while it is down.
    """
    await setup_platform(hass, [Platform.SENSOR])
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})

    mock_energy_totals_stream.send()
    mock_wall_connector_totals_stream.send()
    await hass.async_block_till_done()
    mock_add_connection_listener.send(connected)
    freezer.tick(STREAM_DISCONNECT_GRACE)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert "NotImplementedError" not in caplog.text
    assert (state := hass.states.get(entity_id))
    assert state.state == expected_state


async def test_energy_history_unavailable_while_stream_disconnected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
    mock_energy_totals_stream: MagicMock,
) -> None:
    """A dropped stream makes the history sensors unavailable until a snapshot returns."""
    await setup_platform(hass, [Platform.SENSOR])

    mock_energy_totals_stream.send()
    await hass.async_block_till_done()
    assert hass.states.get(ENERGY_HISTORY_ENTITY).state == "0.036"

    mock_add_connection_listener.send(False)
    freezer.tick(STREAM_DISCONNECT_GRACE)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ENERGY_HISTORY_ENTITY).state == STATE_UNAVAILABLE

    mock_energy_totals_stream.send(is_cache=True)
    await hass.async_block_till_done()
    assert hass.states.get(ENERGY_HISTORY_ENTITY).state == "0.036"


@pytest.mark.parametrize(
    ("components", "absent"),
    [
        pytest.param(
            {"battery": False},
            {
                "grid_energy_exported_from_battery",
                "battery_energy_exported",
                "battery_energy_imported_from_grid",
                "battery_energy_imported_from_solar",
                "battery_energy_imported_from_generator",
                "consumer_energy_imported_from_battery",
                "total_battery_charge",
                "total_battery_discharge",
            },
            id="solar_only",
        ),
        pytest.param(
            {"solar": False},
            {
                "solar_energy_exported",
                "grid_energy_exported_from_solar",
                "battery_energy_imported_from_solar",
                "consumer_energy_imported_from_solar",
                "total_solar_generation",
            },
            id="battery_only",
        ),
    ],
)
async def test_energy_history_sensors_match_site_components(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_site_info: AsyncMock,
    components: dict[str, bool],
    absent: set[str],
) -> None:
    """History sensors are only created for the components a site has."""
    site_info = deepcopy(SITE_INFO)
    site_info["response"]["components"].update(components)
    mock_site_info.side_effect = lambda: deepcopy(site_info)

    await setup_platform(hass, [Platform.SENSOR])

    created = {
        key
        for key in ENERGY_HISTORY_FIELDS
        if entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, f"123456-{key}")
    }
    assert created == set(ENERGY_HISTORY_FIELDS) - absent


@pytest.mark.parametrize(
    ("scopes", "expected"),
    [
        pytest.param(METADATA["scopes"], True, id="location_scope"),
        pytest.param(
            [scope for scope in METADATA["scopes"] if scope != "vehicle_location"],
            False,
            id="no_location_scope",
        ),
    ],
)
async def test_location_sensors_require_location_scope(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_metadata: AsyncMock,
    scopes: list[str],
    expected: bool,
) -> None:
    """Test location sensors are only created with the vehicle location scope."""

    mock_metadata.return_value = {**METADATA, "scopes": scopes}

    await setup_platform(hass, [Platform.SENSOR])

    for key in ("gps_heading", "drive_state_active_route_destination"):
        assert (
            entity_registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{VEHICLE_VIN}-{key}"
            )
            is not None
        ) is expected


async def test_wall_connector_totals_stream_updates(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_wall_connector_totals_stream: MagicMock,
) -> None:
    """Streamed wall_connector_totals drive each Wall Connector's daily energy sensor."""
    entry = await setup_platform(hass, [Platform.SENSOR])

    mock_wall_connector_totals_stream.assert_called_once()

    # Nothing has streamed yet, so the sensors are available but hold no value.
    assert (state := hass.states.get(WALL_CONNECTOR_ENERGY_ENTITY))
    assert state.state == STATE_UNKNOWN
    assert "last_reset" not in state.attributes

    # The connect-time snapshot replay populates the sensors; a Wall Connector
    # absent from the totals had no session that day.
    mock_wall_connector_totals_stream.send(is_cache=True)
    await hass.async_block_till_done()

    assert (state := hass.states.get(WALL_CONNECTOR_ENERGY_ENTITY))
    assert state.state == "7.25"
    assert state.attributes["state_class"] == "total"
    assert state.attributes["last_reset"] == SITE_MIDNIGHT
    assert (state := hass.states.get(WALL_CONNECTOR_ENERGY_ENTITY_2))
    assert state.state == "0.0"
    assert state.attributes["last_reset"] == SITE_MIDNIGHT

    # A live update while charging, including a DIN the site has no device for.
    mock_wall_connector_totals_stream.send(
        {"abd-123": 8100, "bcd-234": 1200, "zzz-999": 500},
        created_at="2024-09-18T09:20:00.000Z",
    )
    await hass.async_block_till_done()

    assert hass.states.get(WALL_CONNECTOR_ENERGY_ENTITY).state == "8.1"
    assert hass.states.get(WALL_CONNECTOR_ENERGY_ENTITY_2).state == "1.2"
    assert not any(
        "zzz" in entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    )

    # A replay read before the applied update is rejected.
    mock_wall_connector_totals_stream.send(is_cache=True)
    await hass.async_block_till_done()

    assert hass.states.get(WALL_CONNECTOR_ENERGY_ENTITY).state == "8.1"


async def test_wall_connector_totals_unavailable_while_stream_disconnected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_add_connection_listener: MagicMock,
    mock_wall_connector_totals_stream: MagicMock,
) -> None:
    """A dropped stream makes the totals sensors unavailable until a snapshot returns."""
    await setup_platform(hass, [Platform.SENSOR])

    mock_wall_connector_totals_stream.send()
    await hass.async_block_till_done()
    assert hass.states.get(WALL_CONNECTOR_ENERGY_ENTITY).state == "7.25"

    mock_add_connection_listener.send(False)
    freezer.tick(STREAM_DISCONNECT_GRACE)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(WALL_CONNECTOR_ENERGY_ENTITY).state == STATE_UNAVAILABLE

    mock_wall_connector_totals_stream.send(is_cache=True)
    await hass.async_block_till_done()
    assert hass.states.get(WALL_CONNECTOR_ENERGY_ENTITY).state == "7.25"


def _local_entity_ids(entity_registry: er.EntityRegistry) -> dict[str, str]:
    """Return the entity ids of the local components sensors by key."""
    return {
        key: entity_id
        for key in LOCAL_COMPONENTS_KEYS
        if (
            entity_id := entity_registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{SITE_ID}-{key}"
            )
        )
    }


def _components_without(name: str) -> dict[str, Any]:
    """Return the gateway components without one leader PCH signal."""
    data = deepcopy(POWERWALL_COMPONENTS)
    pch = data["components"]["pch"][0]
    pch["signals"] = [signal for signal in pch["signals"] if signal["name"] != name]
    return data


async def test_local_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a paired energy site creates the local PV sensors."""
    await setup_paired_platform(hass, [Platform.SENSOR])

    entity_ids = _local_entity_ids(entity_registry)
    assert entity_ids.keys() == set(LOCAL_COMPONENTS_KEYS)
    for entity_id in entity_ids.values():
        assert entity_registry.async_get(entity_id) == snapshot(
            name=f"{entity_id}-entry"
        )
        assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")


async def test_local_sensors_unpaired(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_components: AsyncMock,
) -> None:
    """Test an energy site without local pairing creates no local sensors."""
    await setup_platform(hass, [Platform.SENSOR])

    mock_powerwall_components.assert_not_called()
    assert not _local_entity_ids(entity_registry)


@pytest.mark.parametrize(
    ("signal", "missing"),
    [
        pytest.param("PCH_PvVoltageF", "pv_string_f_voltage", id="voltage"),
        pytest.param("PCH_PvCurrentE", "pv_string_e_current", id="current"),
        pytest.param("PCH_PvState_D", "pv_string_d_state", id="state"),
        pytest.param("PCH_SlowPvPowerSum", "pv_power", id="power"),
    ],
)
async def test_local_sensors_missing_signal(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_components: AsyncMock,
    signal: str,
    missing: str,
) -> None:
    """Test a signal absent from the first refresh skips its sensor."""
    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = _components_without(signal)

    await setup_paired_platform(hass, [Platform.SENSOR])

    assert _local_entity_ids(entity_registry).keys() == set(LOCAL_COMPONENTS_KEYS) - {
        missing
    }


async def test_local_sensors_first_refresh_failure(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_components: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors from a failed first local refresh recover without a reload."""
    mock_powerwall_components.side_effect = PowerwallConnectionError("offline")

    entry = await setup_paired_platform(hass, [Platform.SENSOR])

    assert entry.state is ConfigEntryState.LOADED
    entity_ids = _local_entity_ids(entity_registry)
    assert entity_ids.keys() == set(LOCAL_COMPONENTS_KEYS)
    for entity_id in entity_ids.values():
        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_UNAVAILABLE

    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = POWERWALL_COMPONENTS
    freezer.tick(LOCAL_COMPONENTS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_ids["pv_string_a_voltage"]))
    assert state.state == "385.2"


async def test_local_sensors_poll_failure(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_components: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed local poll makes the sensors unavailable until it recovers."""
    await setup_paired_platform(hass, [Platform.SENSOR])
    entity_id = _local_entity_ids(entity_registry)["pv_string_a_current"]
    assert (state := hass.states.get(entity_id))
    assert state.state == "6.42"

    mock_powerwall_components.side_effect = PowerwallConnectionError("offline")
    freezer.tick(LOCAL_COMPONENTS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE

    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = _components_without("PCH_PvCurrentA")
    freezer.tick(LOCAL_COMPONENTS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN


LOCAL_STATUS_KEYS = ("conductor_power", "solar_rgm_power")


def _local_status_entity_ids(entity_registry: er.EntityRegistry) -> dict[str, str]:
    """Return the entity ids of the local status sensors by key."""
    return {
        key: entity_id
        for key in LOCAL_STATUS_KEYS
        if (
            entity_id := entity_registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{SITE_ID}-{key}"
            )
        )
    }


def _without_meter(location: str) -> dict[str, Any]:
    """Return the gateway status without a meter aggregate location."""
    data = deepcopy(POWERWALL_STATUS)
    data["control"]["meterAggregates"] = [
        meter
        for meter in data["control"]["meterAggregates"]
        if meter["location"] != location
    ]
    return data


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_local_status_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a paired energy site creates the local status sensors."""
    await setup_paired_platform(hass, [Platform.SENSOR])

    entity_ids = _local_status_entity_ids(entity_registry)
    assert entity_ids.keys() == set(LOCAL_STATUS_KEYS)
    for entity_id in entity_ids.values():
        assert entity_registry.async_get(entity_id) == snapshot(
            name=f"{entity_id}-entry"
        )
        assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")


async def test_local_status_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the local status sensors are disabled by default."""
    await setup_paired_platform(hass, [Platform.SENSOR])

    entity_ids = _local_status_entity_ids(entity_registry)
    assert entity_ids.keys() == set(LOCAL_STATUS_KEYS)
    for entity_id in entity_ids.values():
        assert (entry := entity_registry.async_get(entity_id))
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_local_status_sensors_unpaired(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_status: AsyncMock,
) -> None:
    """Test an energy site without local pairing creates no local sensors."""
    await setup_platform(hass, [Platform.SENSOR])

    mock_powerwall_status.assert_not_called()
    assert not _local_status_entity_ids(entity_registry)


@pytest.mark.parametrize(
    ("location", "missing"),
    [
        pytest.param("SOLAR_RGM", "solar_rgm_power", id="solar_rgm"),
        pytest.param("CONDUCTOR", "conductor_power", id="conductor"),
    ],
)
async def test_local_status_sensors_missing_signal(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_status: AsyncMock,
    location: str,
    missing: str,
) -> None:
    """Test a meter absent from the first refresh skips its sensor."""
    mock_powerwall_status.side_effect = None
    mock_powerwall_status.return_value = _without_meter(location)

    await setup_paired_platform(hass, [Platform.SENSOR])

    assert _local_status_entity_ids(entity_registry).keys() == set(
        LOCAL_STATUS_KEYS
    ) - {missing}


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_local_status_sensors_first_refresh_failure(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_status: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors from a failed first local refresh recover without a reload."""
    mock_powerwall_status.side_effect = PowerwallConnectionError("offline")

    entry = await setup_paired_platform(hass, [Platform.SENSOR])

    assert entry.state is ConfigEntryState.LOADED
    entity_ids = _local_status_entity_ids(entity_registry)
    assert entity_ids.keys() == set(LOCAL_STATUS_KEYS)
    for entity_id in entity_ids.values():
        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_UNAVAILABLE

    mock_powerwall_status.side_effect = None
    mock_powerwall_status.return_value = POWERWALL_STATUS
    freezer.tick(LOCAL_STATUS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_ids["solar_rgm_power"]))
    assert state.state == "2.84"
    assert (state := hass.states.get(entity_ids["conductor_power"]))
    assert state.state == "0.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_local_status_sensors_poll_failure(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_status: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed local poll makes the sensors unavailable until it recovers."""
    await setup_paired_platform(hass, [Platform.SENSOR])
    entity_ids = _local_status_entity_ids(entity_registry)
    assert entity_ids.keys() == set(LOCAL_STATUS_KEYS)
    entity_id = entity_ids["solar_rgm_power"]
    assert (state := hass.states.get(entity_id))
    assert state.state == "2.84"

    mock_powerwall_status.side_effect = PowerwallConnectionError("offline")
    freezer.tick(LOCAL_STATUS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for entity_id in entity_ids.values():
        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_UNAVAILABLE

    status = deepcopy(POWERWALL_STATUS)
    status["control"]["meterAggregates"][4]["realPowerW"] = 1500
    mock_powerwall_status.side_effect = None
    mock_powerwall_status.return_value = status
    freezer.tick(LOCAL_STATUS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_ids["solar_rgm_power"]))
    assert state.state == "1.5"


def _local_unit_entity_ids(entity_registry: er.EntityRegistry) -> list[str]:
    """Return the entity ids of the local battery unit sensors."""
    return [
        entity_id
        for unit_id in LOCAL_UNIT_IDS
        for key in LOCAL_UNIT_KEYS
        if (
            entity_id := entity_registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{SITE_ID}-{unit_id}-{key}"
            )
        )
    ]


async def test_local_unit_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a paired energy site creates a device with energy sensors per battery unit."""
    entry = await setup_paired_platform(hass, [Platform.SENSOR])
    (subentry_id,) = entry.subentries

    entity_ids = _local_unit_entity_ids(entity_registry)
    assert len(entity_ids) == len(LOCAL_UNIT_IDS) * len(LOCAL_UNIT_KEYS)
    for entity_id in entity_ids:
        assert (entity_entry := entity_registry.async_get(entity_id)) == snapshot(
            name=f"{entity_id}-entry"
        )
        assert entity_entry.config_subentry_id == subentry_id
        assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")

    assert (
        site := device_registry.async_get_device_by_identifier(
            (DOMAIN, str(SITE_ID)), entry.entry_id
        )
    )
    for unit_id in LOCAL_UNIT_IDS:
        assert (
            device := device_registry.async_get_device_by_identifier(
                (DOMAIN, f"{SITE_ID}-{unit_id}"), entry.entry_id
            )
        )
        assert device == snapshot(name=f"{unit_id}-device")
        assert device.config_subentry_id == subentry_id
        assert device.via_device_id == site.id


@pytest.mark.parametrize(
    ("remaining", "full_pack", "expected"),
    [
        pytest.param(7.21, 14.42, "50.0", id="half"),
        pytest.param(None, 14.42, STATE_UNKNOWN, id="remaining_missing"),
        pytest.param(7.21, None, STATE_UNKNOWN, id="full_pack_missing"),
        pytest.param(7.21, 0, STATE_UNKNOWN, id="full_pack_zero"),
        pytest.param(0, 14.42, "0.0", id="empty"),
    ],
)
async def test_local_unit_percentage_charged(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_powerwall_components: AsyncMock,
    remaining: float | None,
    full_pack: float | None,
    expected: str,
) -> None:
    """Test a unit's percentage charged is its remaining energy over its full pack."""
    await setup_paired_platform(hass, [Platform.SENSOR])
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{SITE_ID}-{LEADER_DIN}-percentage_charged"
    )
    assert (state := hass.states.get(entity_id))
    assert state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)

    components = deepcopy(POWERWALL_COMPONENTS)
    bms = components["components"]["bms"][0]
    values = {
        "BMS_nominalEnergyRemaining": remaining,
        "BMS_nominalFullPackEnergy": full_pack,
    }
    bms["signals"] = [
        {**signal, "value": values.get(signal["name"], signal["value"])}
        for signal in bms["signals"]
    ]
    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = components
    freezer.tick(LOCAL_COMPONENTS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == expected


async def test_local_unit_sensors_unpaired(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an energy site without local pairing creates no battery unit sensors."""
    await setup_platform(hass, [Platform.SENSOR])

    assert not _local_unit_entity_ids(entity_registry)


def _powerwall_components_without_batteries() -> dict[str, Any]:
    """Return the gateway components before it lists any battery."""
    components = deepcopy(POWERWALL_COMPONENTS)
    components["components"]["bms"] = []
    return components


@pytest.mark.parametrize(
    ("status", "components", "interval"),
    [
        pytest.param(
            lambda: deepcopy(POWERWALL_STATUS),
            PowerwallConnectionError("offline"),
            LOCAL_COMPONENTS_INTERVAL,
            id="components_unreachable",
        ),
        pytest.param(
            PowerwallConnectionError("offline"),
            lambda: deepcopy(POWERWALL_COMPONENTS),
            LOCAL_STATUS_INTERVAL,
            id="status_unreachable",
        ),
        pytest.param(
            lambda: deepcopy(POWERWALL_STATUS),
            _powerwall_components_without_batteries,
            LOCAL_COMPONENTS_INTERVAL,
            id="no_batteries_yet",
        ),
        pytest.param(
            lambda: {"control": {}},
            lambda: deepcopy(POWERWALL_COMPONENTS),
            LOCAL_STATUS_INTERVAL,
            id="no_powerwalls_yet",
        ),
    ],
)
async def test_local_unit_devices_kept_until_units_known(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_powerwall_status: AsyncMock,
    mock_powerwall_components: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    status: Callable[[], dict[str, Any]] | Exception,
    components: Callable[[], dict[str, Any]] | Exception,
    interval: timedelta,
) -> None:
    """Test unit devices survive an incomplete answer at startup and recover."""
    entry = await setup_paired_platform(hass, [Platform.SENSOR])
    entity_ids = _local_unit_entity_ids(entity_registry)
    assert len(entity_ids) == len(LOCAL_UNIT_IDS) * len(LOCAL_UNIT_KEYS)

    mock_powerwall_status.side_effect = status
    mock_powerwall_components.side_effect = components
    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.SENSOR]),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        for unit_id in LOCAL_UNIT_IDS:
            assert device_registry.async_get_device_by_identifier(
                (DOMAIN, f"{SITE_ID}-{unit_id}"), entry.entry_id
            )
        assert _local_unit_entity_ids(entity_registry) == entity_ids
        assert hass.states.get(entity_ids[0]).state == STATE_UNAVAILABLE

        # The first complete answer adds the entities without a reload.
        mock_powerwall_status.side_effect = lambda: deepcopy(POWERWALL_STATUS)
        mock_powerwall_components.side_effect = lambda: deepcopy(POWERWALL_COMPONENTS)
        freezer.tick(interval)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(entity_ids[0]).state == "10.54"

        # Later polls do not add the units again, and the status is only polled
        # to find them because its own sensors are disabled.
        mock_powerwall_status.reset_mock()
        freezer.tick(LOCAL_COMPONENTS_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    mock_powerwall_status.assert_not_called()
    assert [hass.states.get(entity_id).state for entity_id in entity_ids].count(
        STATE_UNAVAILABLE
    ) == 0
    assert "does not generate unique IDs" not in caplog.text
    (subentry_id,) = entry.subentries
    assert entity_registry.async_get(entity_ids[0]).config_subentry_id == subentry_id


async def test_local_unit_devices_kept_on_cloud_fallback(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test unit devices survive a paired site falling back to cloud control."""
    entry = await setup_paired_platform(hass, [Platform.SENSOR])
    entity_ids = _local_unit_entity_ids(entity_registry)
    assert len(entity_ids) == len(LOCAL_UNIT_IDS) * len(LOCAL_UNIT_KEYS)

    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            side_effect=OSError("key file unreadable"),
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.SENSOR]),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    for unit_id in LOCAL_UNIT_IDS:
        assert device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{SITE_ID}-{unit_id}"), entry.entry_id
        )
    assert _local_unit_entity_ids(entity_registry) == entity_ids


async def test_local_unit_sensor_missing_signal(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_components: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a battery unit sensor is only created once the gateway reports its signal."""
    components = deepcopy(POWERWALL_COMPONENTS)
    bms = components["components"]["bms"][0]
    bms["signals"] = [
        signal
        for signal in bms["signals"]
        if signal["name"] != "BMS_nominalEnergyRemaining"
    ]
    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = components

    await setup_paired_platform(hass, [Platform.SENSOR])

    assert not entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{SITE_ID}-{LEADER_DIN}-energy_remaining"
    )
    assert entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{SITE_ID}-{LEADER_DIN}-full_pack_energy"
    )

    mock_powerwall_components.return_value = deepcopy(POWERWALL_COMPONENTS)
    freezer.tick(LOCAL_COMPONENTS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_ids = _local_unit_entity_ids(entity_registry)
    assert len(entity_ids) == len(LOCAL_UNIT_IDS) * len(LOCAL_UNIT_KEYS)
    assert hass.states.get(entity_ids[0]).state == "10.54"


async def test_local_unit_added_while_running(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_powerwall_components: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an expansion pack connected after setup gets its device and sensors."""
    components = deepcopy(POWERWALL_COMPONENTS)
    for kind in ("bms", "hvp"):
        del components["components"][kind][2:]
    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = components

    entry = await setup_paired_platform(hass, [Platform.SENSOR])
    identifier = (DOMAIN, f"{SITE_ID}-{LOCAL_UNIT_IDS[2]}")
    assert not device_registry.async_get_device_by_identifier(
        identifier, entry.entry_id
    )
    assert len(_local_unit_entity_ids(entity_registry)) == 6

    mock_powerwall_components.return_value = deepcopy(POWERWALL_COMPONENTS)
    freezer.tick(LOCAL_COMPONENTS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_identifier(identifier, entry.entry_id)
    entity_ids = _local_unit_entity_ids(entity_registry)
    assert len(entity_ids) == len(LOCAL_UNIT_IDS) * len(LOCAL_UNIT_KEYS)
    assert hass.states.get(entity_ids[0]).state == "10.54"
    assert hass.states.get(entity_ids[7]).state == "14.38"


async def test_local_unit_sensors_follow_reordered_units(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_components: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test each unit keeps its own readings when the gateway lists units in a new order."""
    await setup_paired_platform(hass, [Platform.SENSOR])
    entity_ids = [
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{SITE_ID}-{unit_id}-energy_remaining"
        )
        for unit_id in LOCAL_UNIT_IDS
    ]
    expected = ["10.54", "11.83", "11.27"]
    assert [hass.states.get(entity_id).state for entity_id in entity_ids] == expected

    components = deepcopy(POWERWALL_COMPONENTS)
    for kind in ("bms", "hvp"):
        rows = components["components"][kind]
        rows[1], rows[2] = rows[2], rows[1]
    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = components
    mock_powerwall_components.reset_mock()
    freezer.tick(LOCAL_COMPONENTS_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_powerwall_components.assert_awaited_once()
    assert [hass.states.get(entity_id).state for entity_id in entity_ids] == expected


async def test_local_unit_kept_without_capacity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_powerwall_components: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an expansion pack survives a reload while its capacity reads zero."""
    entry = await setup_paired_platform(hass, [Platform.SENSOR])
    entity_ids = _local_unit_entity_ids(entity_registry)
    assert len(entity_ids) == len(LOCAL_UNIT_IDS) * len(LOCAL_UNIT_KEYS)

    components = deepcopy(POWERWALL_COMPONENTS)
    (capacity,) = (
        signal
        for signal in components["components"]["bms"][2]["signals"]
        if signal["name"] == "BMS_nominalFullPackEnergy"
    )
    capacity["value"] = 0
    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = components
    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.SENSOR]),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

        assert device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{SITE_ID}-{LOCAL_UNIT_IDS[2]}"), entry.entry_id
        )
        assert _local_unit_entity_ids(entity_registry) == entity_ids
        assert hass.states.get(entity_ids[7]).state == STATE_UNAVAILABLE

        mock_powerwall_components.return_value = deepcopy(POWERWALL_COMPONENTS)
        freezer.tick(LOCAL_COMPONENTS_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_ids[7]).state == "14.38"


async def test_local_unit_without_serial_skipped(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_components: AsyncMock,
) -> None:
    """Test a battery unit with neither a DIN nor a serial number gets no device."""
    components = deepcopy(POWERWALL_COMPONENTS)
    components["components"]["hvp"][2]["serialNumber"] = ""
    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = components

    entry = await setup_paired_platform(hass, [Platform.SENSOR])

    assert [
        entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.unique_id.endswith("-energy_remaining")
        and entity.unique_id.startswith(f"{SITE_ID}-")
    ] == [
        f"{SITE_ID}-{LEADER_DIN}-energy_remaining",
        f"{SITE_ID}-TG10000000002C-energy_remaining",
    ]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_local_powerwall_3_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the Powerwall 3 PCH and PWS sensors go on the Powerwall 3 device only."""
    entry = await setup_paired_platform(hass, [Platform.SENSOR])

    entries = {
        entity.unique_id: entity
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.unique_id.startswith(
            tuple(f"{SITE_ID}-{unit_id}-" for unit_id in LOCAL_UNIT_IDS)
        )
        and entity.unique_id.endswith(POWERWALL_3_KEYS)
    }
    # Expansions have no PCH, so they get none of these sensors.
    assert sorted(entries) == sorted(
        f"{SITE_ID}-{LEADER_DIN}-{key}" for key in POWERWALL_3_KEYS
    )
    (subentry_id,) = entry.subentries
    for entity in entries.values():
        assert entity == snapshot(name=f"{entity.entity_id}-entry")
        assert entity.config_subentry_id == subentry_id
        assert hass.states.get(entity.entity_id) == snapshot(
            name=f"{entity.entity_id}-state"
        )


async def test_local_powerwall_3_sensors_enabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test only the Powerwall 3 battery and AC real power are enabled by default."""
    entry = await setup_paired_platform(hass, [Platform.SENSOR])

    assert {
        entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.unique_id.startswith(f"{SITE_ID}-{LEADER_DIN}-")
        and entity.unique_id.endswith(POWERWALL_3_KEYS)
        and not entity.disabled
    } == {
        f"{SITE_ID}-{LEADER_DIN}-battery_power",
        f"{SITE_ID}-{LEADER_DIN}-ac_power",
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_local_powerwall_3_sensors_skip_expansion_slot(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_status: AsyncMock,
    mock_powerwall_components: AsyncMock,
) -> None:
    """Test an expansion and a follower never read another Powerwall 3's PCH row."""
    follower_din = "1707000-30-L--TG10000000004E"
    status = deepcopy(POWERWALL_STATUS)
    status["control"]["batteryBlocks"].append(
        {"din": follower_din, "disableReasons": []}
    )
    # A leader, an expansion at slot 1 and a follower, with an extra PCH row at slot 1.
    components = deepcopy(POWERWALL_COMPONENTS)
    components["components"]["pch"].append(deepcopy(components["components"]["pch"][0]))
    mock_powerwall_status.side_effect = None
    mock_powerwall_status.return_value = status
    mock_powerwall_components.side_effect = None
    mock_powerwall_components.return_value = components

    await setup_paired_platform(hass, [Platform.SENSOR])

    assert entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{SITE_ID}-TG10000000002C-energy_remaining"
    )
    # The leader only reports its own PCH, so a follower has no readings.
    for unit_id in ("TG10000000002C", follower_din):
        assert not entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{SITE_ID}-{unit_id}-battery_power"
        )


LOCAL_CONFIG_KEYS = ("country", "distributor", "grid_code")


def _local_config_entity_ids(entity_registry: er.EntityRegistry) -> dict[str, str]:
    """Return the entity ids of the local config sensors by key."""
    return {
        key: entity_id
        for key in LOCAL_CONFIG_KEYS
        if (
            entity_id := entity_registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{SITE_ID}-{key}"
            )
        )
    }


def _config_without(key: str) -> dict[str, Any]:
    """Return the gateway config without a site info key."""
    data = deepcopy(POWERWALL_CONFIG)
    del data["site_info"][key]
    return data


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_local_config_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a paired energy site creates the local config sensors."""
    await setup_paired_platform(hass, [Platform.SENSOR])

    entity_ids = _local_config_entity_ids(entity_registry)
    assert entity_ids.keys() == set(LOCAL_CONFIG_KEYS)
    for entity_id in entity_ids.values():
        assert entity_registry.async_get(entity_id) == snapshot(
            name=f"{entity_id}-entry"
        )
        assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")


async def test_local_config_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the local config sensors are disabled by default."""
    await setup_paired_platform(hass, [Platform.SENSOR])

    entity_ids = _local_config_entity_ids(entity_registry)
    assert entity_ids.keys() == set(LOCAL_CONFIG_KEYS)
    for entity_id in entity_ids.values():
        assert (entry := entity_registry.async_get(entity_id))
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_local_config_sensors_unpaired(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_config: AsyncMock,
) -> None:
    """Test an energy site without local pairing creates no local config sensors."""
    await setup_platform(hass, [Platform.SENSOR])

    mock_powerwall_config.assert_not_called()
    assert not _local_config_entity_ids(entity_registry)


async def test_local_config_sensors_removed_with_subentry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test unpairing the gateway removes the local config sensors."""
    entry = await setup_paired_platform(hass, [Platform.SENSOR])
    assert _local_config_entity_ids(entity_registry).keys() == set(LOCAL_CONFIG_KEYS)

    subentry_id = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0].subentry_id
    with patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.SENSOR]):
        assert hass.config_entries.async_remove_subentry(entry, subentry_id)
        await hass.async_block_till_done()

    assert not _local_config_entity_ids(entity_registry)


async def test_local_config_sensors_kept_for_other_account(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an unpaired account keeps the sensors of an account paired with the site."""
    entry = await setup_platform(hass, [Platform.SENSOR])
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other-account")
    other_entry.add_to_hass(hass)
    for key in LOCAL_CONFIG_KEYS:
        entity_registry.async_get_or_create(
            Platform.SENSOR, DOMAIN, f"{SITE_ID}-{key}", config_entry=other_entry
        )

    with patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert _local_config_entity_ids(entity_registry).keys() == set(LOCAL_CONFIG_KEYS)


@pytest.mark.parametrize(
    ("config", "missing"),
    [
        pytest.param(_config_without("grid_code"), {"grid_code"}, id="grid_code"),
        pytest.param(_config_without("country"), {"country"}, id="country"),
        pytest.param(_config_without("distributor"), {"distributor"}, id="distributor"),
        pytest.param({}, set(LOCAL_CONFIG_KEYS), id="site_info"),
    ],
)
async def test_local_config_sensors_missing_signal(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_config: AsyncMock,
    config: dict[str, Any],
    missing: set[str],
) -> None:
    """Test a value absent from the first refresh skips its sensor."""
    mock_powerwall_config.side_effect = None
    mock_powerwall_config.return_value = config

    await setup_paired_platform(hass, [Platform.SENSOR])

    assert (
        _local_config_entity_ids(entity_registry).keys()
        == set(LOCAL_CONFIG_KEYS) - missing
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_local_config_sensors_first_refresh_failure(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_config: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors from a failed first local refresh recover without a reload."""
    mock_powerwall_config.side_effect = PowerwallConnectionError("offline")

    entry = await setup_paired_platform(hass, [Platform.SENSOR])

    assert entry.state is ConfigEntryState.LOADED
    entity_ids = _local_config_entity_ids(entity_registry)
    assert entity_ids.keys() == set(LOCAL_CONFIG_KEYS)
    for entity_id in entity_ids.values():
        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_UNAVAILABLE

    mock_powerwall_config.side_effect = None
    mock_powerwall_config.return_value = POWERWALL_CONFIG
    freezer.tick(LOCAL_CONFIG_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_ids["country"]))
    assert state.state == "Australia"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_local_config_sensors_poll_failure(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_powerwall_config: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed local poll makes the sensors unavailable until it recovers."""
    await setup_paired_platform(hass, [Platform.SENSOR])
    entity_id = _local_config_entity_ids(entity_registry)["distributor"]
    assert (state := hass.states.get(entity_id))
    assert state.state == "Energex"

    mock_powerwall_config.side_effect = PowerwallConnectionError("offline")
    freezer.tick(LOCAL_CONFIG_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE

    config = deepcopy(POWERWALL_CONFIG)
    config["site_info"]["distributor"] = "Ergon Energy"
    mock_powerwall_config.side_effect = None
    mock_powerwall_config.return_value = config
    freezer.tick(LOCAL_CONFIG_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == "Ergon Energy"


def _metadata_without_charging_scope() -> dict[str, Any]:
    """Return a metadata response for a login that declined the charging scope."""
    metadata = deepcopy(METADATA)
    metadata["scopes"].remove(Scope.VEHICLE_CHARGING_CMDS)
    return metadata


def _supercharger_entity_ids(entity_registry: er.EntityRegistry) -> list[str]:
    """Return the entity IDs of the registered Supercharger sensors."""
    return [
        entity_id
        for key in SUPERCHARGER_KEYS
        if (
            entity_id := entity_registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{VEHICLE_VIN}-{key}"
            )
        )
    ]


async def _async_poll_charging_history(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Run the next poll of the charging history."""
    freezer.tick(CHARGING_HISTORY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _recorded_states(events: list[Event], entity_id: str) -> list[str]:
    """Return every state written for an entity."""
    return [
        event.data["new_state"].state
        for event in events
        if event.data["entity_id"] == entity_id
    ]


async def test_supercharger_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_charging_history: AsyncMock,
) -> None:
    """Test existing history is reported at once, without a zero that statistics would count from."""
    mock_charging_history.return_value = CHARGING_HISTORY
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    await setup_platform(hass, [Platform.SENSOR])
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_ids = _supercharger_entity_ids(entity_registry)
    assert len(entity_ids) == len(SUPERCHARGER_KEYS)
    for entity_id in entity_ids:
        assert entity_registry.async_get(entity_id) == snapshot(
            name=f"{entity_id}-entry"
        )
        assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")
    assert _recorded_states(events, SUPERCHARGER_ENERGY_ENTITY) == ["72.5"]
    assert _recorded_states(events, SUPERCHARGER_COST_ENTITY) == ["34.55"]


async def test_supercharger_first_session(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_charging_history: AsyncMock,
) -> None:
    """Test a first session adds the cost from zero, so statistics include it."""
    await setup_platform(hass, [Platform.SENSOR])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _supercharger_entity_ids(entity_registry) == [SUPERCHARGER_ENERGY_ENTITY]
    assert hass.states.get(SUPERCHARGER_ENERGY_ENTITY).state == "0.0"

    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    mock_charging_history.return_value = {
        "data": CHARGING_HISTORY["data"][1:],
        "totalResults": 1,
    }
    await _async_poll_charging_history(hass, freezer)

    assert len(_supercharger_entity_ids(entity_registry)) == len(SUPERCHARGER_KEYS)
    assert _recorded_states(events, SUPERCHARGER_ENERGY_ENTITY) == ["42.5"]
    assert _recorded_states(events, SUPERCHARGER_COST_ENTITY) == ["0.0", "19.55"]


async def test_supercharger_first_session_during_restart(
    hass: HomeAssistant,
    mock_charging_history: AsyncMock,
) -> None:
    """Test the cost of a tracked vehicle starts from zero when a restart reveals it."""
    entry = await setup_platform(hass, [Platform.SENSOR])
    await hass.async_block_till_done(wait_background_tasks=True)

    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    mock_charging_history.return_value = {
        "data": CHARGING_HISTORY["data"][1:],
        "totalResults": 1,
    }
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _recorded_states(events, SUPERCHARGER_COST_ENTITY) == ["0.0", "19.55"]


@pytest.mark.parametrize(
    ("fees", "energy", "cost"),
    [
        pytest.param([], STATE_UNKNOWN, STATE_UNKNOWN, id="not_billed_yet"),
        pytest.param(
            [{"uom": "min", "usageBase": 28, "totalDue": 0}],
            STATE_UNKNOWN,
            "0.0",
            id="free_and_billed_by_minute",
        ),
        pytest.param(
            [{}, {"currencyCode": "NZD"}], "60.0", STATE_UNKNOWN, id="two_currencies"
        ),
    ],
)
async def test_supercharger_last_session_fees(
    hass: HomeAssistant,
    mock_charging_history: AsyncMock,
    fees: list[dict[str, Any]],
    energy: str,
    cost: str,
) -> None:
    """Test the last session only reports an energy or cost that its fees state."""
    history = deepcopy(CHARGING_HISTORY)
    session = history["data"][0]
    session["fees"] = [{**session["fees"][0], **fee} for fee in fees]
    mock_charging_history.return_value = history

    await setup_platform(hass, [Platform.SENSOR])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(LAST_SUPERCHARGER_ENERGY_ENTITY).state == energy
    assert hass.states.get(LAST_SUPERCHARGER_COST_ENTITY).state == cost


async def test_supercharger_costs_per_currency(
    hass: HomeAssistant,
    mock_charging_history: AsyncMock,
) -> None:
    """Test costs in different currencies are never added together."""
    history = deepcopy(CHARGING_HISTORY)
    history["data"][0]["fees"][0]["currencyCode"] = "NZD"
    history["data"][0]["fees"][1]["currencyCode"] = "NZD"
    mock_charging_history.return_value = history

    await setup_platform(hass, [Platform.SENSOR])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(SUPERCHARGER_COST_ENTITY).state == "19.55"
    assert hass.states.get("sensor.test_supercharger_cost_nzd").state == "15.0"


async def test_supercharger_sensors_survive_restart(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_charging_history: AsyncMock,
    mock_metadata: AsyncMock,
) -> None:
    """Test a failed first read keeps the sensors, and losing the scope removes them."""
    mock_charging_history.return_value = CHARGING_HISTORY
    entry = await setup_platform(hass, [Platform.SENSOR])
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_ids = _supercharger_entity_ids(entity_registry)
    assert len(entity_ids) == len(SUPERCHARGER_KEYS)

    mock_charging_history.side_effect = TeslaFleetError
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _supercharger_entity_ids(entity_registry) == entity_ids
    assert {hass.states.get(entity_id).state for entity_id in entity_ids} == {
        STATE_UNAVAILABLE
    }

    mock_metadata.return_value = _metadata_without_charging_scope()
    mock_charging_history.reset_mock()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not _supercharger_entity_ids(entity_registry)
    mock_charging_history.assert_not_called()


@pytest.mark.parametrize(
    ("error", "reauth_flows"),
    [
        pytest.param(Forbidden, 0, id="forbidden"),
        pytest.param(ServiceUnavailable, 0, id="service_unavailable"),
        pytest.param(TeslaFleetError, 0, id="other_error"),
        pytest.param(InvalidToken, 1, id="invalid_token"),
    ],
)
async def test_supercharger_read_error(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    mock_charging_history: AsyncMock,
    error: type[TeslaFleetError],
    reauth_flows: int,
) -> None:
    """Test a failed read is unavailable and only a login error asks for reauth."""
    mock_charging_history.return_value = CHARGING_HISTORY
    entry = await setup_platform(hass, [Platform.SENSOR])
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_charging_history.reset_mock()
    mock_charging_history.side_effect = error
    await _async_poll_charging_history(hass, freezer)

    mock_charging_history.assert_called()
    assert hass.states.get(SUPERCHARGER_ENERGY_ENTITY).state == STATE_UNAVAILABLE
    assert len(list(entry.async_get_active_flows(hass, {"reauth"}))) == reauth_flows
    assert not issue_registry.async_get_issue(
        DOMAIN, f"{ISSUE_MISSING_SCOPES}_{entry.entry_id}"
    )


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(TeslaFleetError, id="api_error"),
        pytest.param(ClientConnectionError, id="connection_error"),
        pytest.param(TimeoutError, id="timeout"),
    ],
)
async def test_supercharger_read_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_charging_history: AsyncMock,
    error: type[Exception],
) -> None:
    """Test the sensors recover 15 minutes after a failed read."""
    mock_charging_history.return_value = CHARGING_HISTORY
    await setup_platform(hass, [Platform.SENSOR])
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_charging_history.side_effect = error
    await _async_poll_charging_history(hass, freezer)
    assert hass.states.get(SUPERCHARGER_ENERGY_ENTITY).state == STATE_UNAVAILABLE

    mock_charging_history.side_effect = None
    # The coordinator can schedule a poll up to a second late.
    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(SUPERCHARGER_ENERGY_ENTITY).state == "72.5"


async def test_supercharger_history_of_removed_vehicle(
    hass: HomeAssistant,
    mock_charging_history: AsyncMock,
) -> None:
    """Test sessions of a vehicle that left the account are ignored."""
    history = deepcopy(CHARGING_HISTORY)
    history["data"][0]["vin"] = "5YJ3E1EA1JF000001"
    mock_charging_history.return_value = history

    await setup_platform(hass, [Platform.SENSOR])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(SUPERCHARGER_ENERGY_ENTITY).state == "42.5"
