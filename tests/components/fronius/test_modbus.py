"""Tests for the Fronius Modbus TCP (SunSpec) support."""

import asyncio
from datetime import timedelta
from logging import ERROR
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from fronius_modbus import Controls, Mppt, Storage
from fronius_modbus.testing import MpptModuleSpec, build_sunspec_map
from modbus_connection import ModbusConnectionError
from modbus_connection.mock import MockModbusConnection, WriteEvent
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.fronius.const import (
    AUTO_REVERT_SECONDS,
    CONF_AUTO_REVERT_POWER_LIMIT,
    DOMAIN,
    HEARTBEAT_INTERVAL,
    SOLAR_NET_RESCAN_TIMER,
)
from homeassistant.components.fronius.coordinator import (
    FroniusModbusInverterUpdateCoordinator,
    FroniusModbusSettingsUpdateCoordinator,
)
from homeassistant.components.modbus import ModbusDeviceInUseError
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    EntityCategory,
    EntityStateAttribute,
    Platform,
    TargetKey,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import MOCK_HOST, mock_responses, setup_fronius_integration

# module names as reported by real GEN24 hybrid inverters
GEN24_HYBRID_MODULES = [
    MpptModuleSpec(
        id_str="MPPT 1", current=82, voltage=4021, power=3300, energy=1_000_000
    ),
    MpptModuleSpec(
        id_str="MPPT 2", current=41, voltage=4022, power=1650, energy=500_000
    ),
    MpptModuleSpec(id_str="StCha 3", current=0, voltage=0, power=0, energy=200_000),
    MpptModuleSpec(
        id_str="StDisCha 4", current=12, voltage=3990, power=480, energy=150_000
    ),
]

POWER_LIMIT = "number.gen24_storage_ac_power_limit"
POWER_LIMITING = "switch.gen24_storage_ac_power_limiting"
DISCHARGE_LIMIT = "number.gen24_storage_battery_discharge_power_limit"
DISCHARGE_LIMITING = "switch.gen24_storage_battery_discharge_power_limiting"
MINIMUM_RESERVE = "number.gen24_storage_battery_minimum_reserve"
POWER_LIMIT_REFERENCE = "sensor.gen24_storage_ac_power_limit_reference"
LIMIT_REFERENCE = "sensor.gen24_storage_battery_power_limit_reference"

# number, switch, value to set, model holding it, its enable register
LIMITS = [
    pytest.param(POWER_LIMIT, POWER_LIMITING, 60, "controls", "enabled", id="power"),
    pytest.param(
        DISCHARGE_LIMIT,
        DISCHARGE_LIMITING,
        -50,
        "storage",
        "discharge_limit_enabled",
        id="battery",
    ),
]


def assert_state(
    hass: HomeAssistant, entity_id: str, expected_state: str | float
) -> None:
    """Assert the state of an entity."""
    state = hass.states.get(entity_id)
    assert state, f"State for {entity_id} not found"
    assert state.state == str(expected_state)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "float_mode",
    [pytest.param(True, id="float"), pytest.param(False, id="int_sf")],
)
async def test_gen24_storage_mppt(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    float_mode: bool,
) -> None:
    """Test MPPT entities of a GEN24 hybrid inverter for both data types."""
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(
            GEN24_HYBRID_MODULES, float_mode=float_mode, storage_wcha_max=5000
        )
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch("homeassistant.components.fronius.PLATFORMS", [Platform.SENSOR]):
        config_entry = await setup_fronius_integration(
            hass, is_logger=False, unique_id="12345678"
        )
    assert config_entry.state is ConfigEntryState.LOADED

    assert_state(hass, "sensor.gen24_storage_mppt_1_dc_current_modbus", 8.2)
    assert_state(hass, "sensor.gen24_storage_mppt_1_dc_voltage_modbus", 402.1)
    assert_state(hass, "sensor.gen24_storage_mppt_1_dc_power", 3300)
    assert_state(hass, "sensor.gen24_storage_mppt_1_energy", 1000000)
    assert_state(hass, "sensor.gen24_storage_mppt_2_dc_power", 1650)
    assert_state(hass, "sensor.gen24_storage_mppt_3_dc_power", 0)
    assert_state(hass, "sensor.gen24_storage_mppt_4_dc_power", 480)

    # derived totals: PV strings only, charge/discharge from storage modules
    assert_state(hass, "sensor.gen24_storage_pv_energy_total", 1500000)
    assert_state(hass, "sensor.gen24_storage_battery_charging_energy_total", 200000)
    assert_state(hass, "sensor.gen24_storage_battery_discharging_energy_total", 150000)

    entity_entry = entity_registry.async_get("sensor.gen24_storage_mppt_1_dc_power")
    assert entity_entry
    assert entity_entry.unique_id == "12345678-modbus-mppt_1_power_dc"
    # Modbus and SolarAPI readings of a module share its child device
    solar_api_entry = entity_registry.async_get(
        "sensor.gen24_storage_mppt_1_dc_current"
    )
    assert solar_api_entry
    assert solar_api_entry.unique_id == "12345678-current_dc"
    assert entity_entry.device_id == solar_api_entry.device_id
    mppt_1 = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "12345678-mppt-1"), config_entry.entry_id
    )
    assert mppt_1
    assert entity_entry.device_id == mppt_1.id
    # storage modules of a hybrid are children as well
    assert device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "12345678-mppt-4"), config_entry.entry_id
    )

    solar_net = config_entry.runtime_data
    assert len(solar_net.modbus.inverter_coordinators) == 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_verto_plus_five_modules(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
) -> None:
    """Test a Verto Plus exposing 3 PV trackers plus storage charge/discharge."""
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(
            [
                MpptModuleSpec(
                    id_str="MPPT 1", current=82, voltage=4021, power=3300, energy=1_000
                ),
                MpptModuleSpec(
                    id_str="MPPT 2", current=41, voltage=4022, power=1650, energy=2_000
                ),
                MpptModuleSpec(
                    id_str="MPPT 3", current=20, voltage=4023, power=800, energy=3_000
                ),
                MpptModuleSpec(
                    id_str="StCha 4", current=0, voltage=0, power=0, energy=4_000
                ),
                MpptModuleSpec(
                    id_str="StDisCha 5",
                    current=12,
                    voltage=3990,
                    power=480,
                    energy=5_000,
                ),
            ],
            storage_wcha_max=5000,
        )
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch("homeassistant.components.fronius.PLATFORMS", [Platform.SENSOR]):
        await setup_fronius_integration(hass, is_logger=False, unique_id="12345678")

    assert_state(hass, "sensor.gen24_storage_mppt_3_dc_power", 800)
    assert_state(hass, "sensor.gen24_storage_mppt_4_dc_power", 0)
    assert_state(hass, "sensor.gen24_storage_mppt_5_dc_current_modbus", 1.2)
    assert_state(hass, "sensor.gen24_storage_mppt_5_dc_voltage_modbus", 399.0)
    assert_state(hass, "sensor.gen24_storage_mppt_5_dc_power", 480)
    assert_state(hass, "sensor.gen24_storage_mppt_5_energy", 5000)
    assert_state(hass, "sensor.gen24_storage_pv_energy_total", 6000)
    assert_state(hass, "sensor.gen24_storage_battery_charging_energy_total", 4000)
    assert_state(hass, "sensor.gen24_storage_battery_discharging_energy_total", 5000)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("storage_id_str", "expected_pv_energy_total"),
    [
        # a bidirectional storage module is excluded from the PV total
        pytest.param("Battery 1", 1000000, id="storage_matched_by_id_str"),
        # 2-module inverters default to PV even with a detected storage -
        # safe since Symo Hybrid doesn't support lifetime energy anyway
        pytest.param("String 2", 1500000, id="inconclusive_defaults_to_pv"),
    ],
)
async def test_hybrid_bidirectional_storage(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    storage_id_str: str,
    expected_pv_energy_total: int,
) -> None:
    """Test 2-module inverters with a detected storage.

    No separate charge/discharge energy is available in either case.
    """
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(
            [
                MpptModuleSpec(
                    id_str="String 1",
                    current=82,
                    voltage=4021,
                    power=3300,
                    energy=1_000_000,
                ),
                MpptModuleSpec(
                    id_str=storage_id_str,
                    current=41,
                    voltage=4022,
                    power=1650,
                    energy=500_000,
                ),
            ],
            storage_wcha_max=5000,
        )
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch("homeassistant.components.fronius.PLATFORMS", [Platform.SENSOR]):
        await setup_fronius_integration(hass, is_logger=False, unique_id="12345678")

    assert_state(hass, "sensor.gen24_storage_pv_energy_total", expected_pv_energy_total)
    assert_state(hass, "sensor.gen24_storage_mppt_2_dc_power", 1650)
    # no separable charge/discharge energy without dedicated modules
    assert hass.states.get("sensor.gen24_storage_battery_charging_energy_total") is None
    assert (
        hass.states.get("sensor.gen24_storage_battery_discharging_energy_total") is None
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_datamanager_multiple_inverters(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
) -> None:
    """Test Modbus entities for multiple inverters behind a Datamanager."""
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(
            [
                MpptModuleSpec(
                    id_str="String 1",
                    current=82,
                    voltage=4021,
                    power=3300,
                    energy=1_000_000,
                ),
                MpptModuleSpec(
                    id_str="String 2",
                    current=41,
                    voltage=4022,
                    power=1650,
                    energy=500_000,
                ),
            ]
        )
    )
    mock_fronius_modbus.for_unit(2).holding.update(
        build_sunspec_map(
            [
                MpptModuleSpec(
                    id_str="String 1",
                    current=50,
                    voltage=3000,
                    power=1500,
                    energy=250_000,
                ),
            ]
        )
    )
    mock_responses(aioclient_mock, fixture_set="primo_s0", inverter_ids=[1, 2])
    await setup_fronius_integration(hass, is_logger=True)

    assert_state(hass, "sensor.primo_5_0_1_mppt_1_dc_power", 3300)
    assert_state(hass, "sensor.primo_5_0_1_mppt_2_dc_power", 1650)
    assert_state(hass, "sensor.primo_5_0_1_pv_energy_total", 1500000)
    assert_state(hass, "sensor.primo_3_0_1_mppt_1_dc_power", 1500)
    assert_state(hass, "sensor.primo_3_0_1_pv_energy_total", 250000)
    # no storage in this system - no charge/discharge entities
    assert hass.states.get("sensor.primo_5_0_1_battery_charging_energy_total") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_custom_modbus_port(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    mock_modbus_unavailable: MagicMock,
) -> None:
    """Test the unit is asked for on the configured Modbus port."""
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(GEN24_HYBRID_MODULES, storage_wcha_max=5000)
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch("homeassistant.components.fronius.PLATFORMS", [Platform.SENSOR]):
        await setup_fronius_integration(
            hass, is_logger=False, unique_id="12345678", modbus_port=1502
        )

    params = mock_modbus_unavailable.call_args.args[2]
    assert params.host == "fronius"
    assert params.port == 1502
    assert_state(hass, "sensor.gen24_storage_mppt_1_dc_power", 3300)


async def test_modbus_unavailable(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the entry loads HTTP-only when the Modbus probe is refused."""
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    config_entry = await setup_fronius_integration(
        hass, is_logger=False, unique_id="12345678"
    )
    assert config_entry.state is ConfigEntryState.LOADED

    assert not config_entry.runtime_data.modbus.inverter_coordinators
    assert not [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if "-modbus-" in entry.unique_id
    ]


async def test_modbus_device_in_use(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_modbus_unavailable: MagicMock,
) -> None:
    """Test the entry loads HTTP-only when the device is in use on other settings."""
    mock_modbus_unavailable.side_effect = ModbusDeviceInUseError("in use")
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    config_entry = await setup_fronius_integration(
        hass, is_logger=False, unique_id="12345678"
    )

    assert config_entry.state is ConfigEntryState.LOADED
    assert not config_entry.runtime_data.modbus.inverter_coordinators


async def test_unrelated_error_is_not_handled_as_device_in_use(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_modbus_unavailable: MagicMock,
) -> None:
    """Test only the dedicated error leaves the entry HTTP-only."""
    mock_modbus_unavailable.side_effect = HomeAssistantError("other")
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    config_entry = await setup_fronius_integration(
        hass, is_logger=False, unique_id="12345678"
    )

    assert config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_no_mppt_model(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a SunSpec device without MPPT model still gets its controls.

    The power limit and battery setpoints live in their own models, so they
    do not depend on the MPPT data being there.
    """
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map([], include_mppt_model=False)
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    config_entry = await setup_fronius_integration(
        hass, is_logger=False, unique_id="12345678"
    )
    assert config_entry.state is ConfigEntryState.LOADED

    assert config_entry.runtime_data.modbus.inverter_coordinators == []
    modbus_entities = [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if "-modbus-" in entry.unique_id
    ]
    # no MPPT sensors, but the controls and their derived values are there
    assert not [entry for entry in modbus_entities if "mppt" in entry.unique_id]
    assert "number" in {entry.domain for entry in modbus_entities}

    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # the re-scan finds the controls already set up
    assert len(config_entry.runtime_data.modbus.settings_coordinators) == 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_not_implemented_values(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test not-implemented sentinel values don't create entities."""
    modules = [
        MpptModuleSpec(
            id_str="String 1", current=82, voltage=4021, power=3300, energy=1_000_000
        ),
        # all values not implemented
        MpptModuleSpec(id_str="String 2"),
    ]
    unit = mock_fronius_modbus.for_unit(1)
    unit.holding.update(build_sunspec_map(modules))
    mock_responses(aioclient_mock, fixture_set="gen24")
    with patch("homeassistant.components.fronius.PLATFORMS", [Platform.SENSOR]):
        await setup_fronius_integration(hass, is_logger=False)

    assert_state(hass, "sensor.inverter_name_mppt_1_dc_power", 3300)
    assert hass.states.get("sensor.inverter_name_mppt_2_dc_power") is None
    assert hass.states.get("sensor.inverter_name_mppt_2_energy") is None
    # PV total unknown when a PV module doesn't report energy
    assert hass.states.get("sensor.inverter_name_pv_energy_total") is None

    # an implemented value turning into a sentinel becomes unknown
    modules[0].energy = 0
    unit.holding.clear()
    unit.holding.update(build_sunspec_map(modules))
    freezer.tick(FroniusModbusInverterUpdateCoordinator.default_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert_state(hass, "sensor.inverter_name_mppt_1_energy", "unknown")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_data_type_changed_at_runtime(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test re-discovery when the register map shifts due to a data type change."""
    unit = mock_fronius_modbus.for_unit(1)
    unit.holding.update(build_sunspec_map(GEN24_HYBRID_MODULES, float_mode=True))
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch("homeassistant.components.fronius.PLATFORMS", [Platform.SENSOR]):
        await setup_fronius_integration(hass, is_logger=False, unique_id="12345678")
    assert_state(hass, "sensor.gen24_storage_mppt_1_dc_power", 3300)

    # switching int+SF shifts the model 160 address
    unit.holding.clear()
    unit.holding.update(build_sunspec_map(GEN24_HYBRID_MODULES, float_mode=False))
    freezer.tick(FroniusModbusInverterUpdateCoordinator.default_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert_state(hass, "sensor.gen24_storage_mppt_1_dc_power", 3300)

    # a broken register map makes the update fail and entities unavailable
    unit.holding.clear()
    freezer.tick(FroniusModbusInverterUpdateCoordinator.default_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert_state(hass, "sensor.gen24_storage_mppt_1_dc_power", "unavailable")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_connection_lost_recovers(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a dropped Modbus link heals without reloading the entry.

    The connection re-establishes a dropped link on the next request, so
    entities recover on the next poll.
    """
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(GEN24_HYBRID_MODULES)
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch("homeassistant.components.fronius.PLATFORMS", [Platform.SENSOR]):
        config_entry = await setup_fronius_integration(
            hass, is_logger=False, unique_id="12345678"
        )
    assert config_entry.runtime_data.modbus.inverter_coordinators

    mock_fronius_modbus.simulate_connection_lost()
    await hass.async_block_till_done()

    freezer.tick(FroniusModbusInverterUpdateCoordinator.default_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # the entry was not reloaded and the values are back
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data.modbus.inverter_coordinators
    assert_state(hass, "sensor.gen24_storage_mppt_1_dc_power", 3300)


async def test_modbus_retried_after_setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_modbus_unavailable: MagicMock,
    mock_modbus_connection: MockModbusConnection,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an inverter asleep at setup time gets its Modbus entities later.

    An inverter without a grid-powered datalogger answers nothing while it is
    powered down, so discovery fails and the re-scan has to try again.
    """
    unit = mock_modbus_connection.for_unit(1)
    unit.holding.update(build_sunspec_map(GEN24_HYBRID_MODULES))
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch("homeassistant.components.fronius.PLATFORMS", [Platform.SENSOR]):
        config_entry = await setup_fronius_integration(
            hass, is_logger=False, unique_id="12345678"
        )
    assert not config_entry.runtime_data.modbus.inverter_coordinators
    assert hass.states.get("sensor.gen24_storage_mppt_1_dc_power") is None

    # the inverter wakes up and starts answering
    mock_modbus_unavailable.side_effect = lambda hass, entry, params, unit_id: (
        mock_modbus_connection.for_unit(unit_id)
    )
    unit.fail_requests(None)

    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER, seconds=1))
    async_fire_time_changed(hass)
    # the re-scan refreshes the new coordinator in a background task
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.runtime_data.modbus.inverter_coordinators
    assert_state(hass, "sensor.gen24_storage_mppt_1_dc_power", 3300)
    # the Modbus sensors of the re-scan are told apart from the SolarAPI ones
    entry = entity_registry.async_get("sensor.gen24_storage_mppt_1_dc_power")
    assert entry
    assert "-modbus-" in entry.unique_id
    # the hold on the shared connection is taken once, not once per re-scan
    assert mock_modbus_unavailable.call_count == 1


async def test_control_refused_creates_no_control_entities(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device that rejects writes gets readings but no controls.

    "Inverter control via Modbus" has to be enabled on the device web
    interface; without it every write is refused, so offering the controls
    would only produce entities that error when used.
    """
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(GEN24_HYBRID_MODULES, storage_wcha_max=5000)
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch(
        "fronius_modbus.Controls.probe_write_access", AsyncMock(return_value=False)
    ):
        config_entry = await setup_fronius_integration(
            hass, is_logger=False, unique_id="12345678"
        )

    assert config_entry.runtime_data.modbus.settings_coordinators == []
    assert not [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if entry.domain == "number"
    ]
    # read with the settings, and of no use without the limits
    assert hass.states.get(POWER_LIMIT_REFERENCE) is None
    assert hass.states.get(LIMIT_REFERENCE) is None


@pytest.mark.parametrize(
    ("entity_id", "key", "expected", "limit_entity_id"),
    [
        pytest.param(
            POWER_LIMIT_REFERENCE,
            "ac_power_limit_reference",
            "8000",
            POWER_LIMIT,
            id="power",
        ),
        pytest.param(
            LIMIT_REFERENCE,
            "battery_power_limit_reference",
            "12800",
            DISCHARGE_LIMIT,
            id="battery",
        ),
    ],
)
async def test_power_limit_references(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    key: str,
    expected: str,
    limit_entity_id: str,
) -> None:
    """Test the powers the limits are a percentage of are sensors."""
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(GEN24_HYBRID_MODULES, storage_wcha_max=12800, max_power=8000)
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    await setup_fronius_integration(hass, is_logger=False, unique_id="12345678")

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.POWER
    )

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.unique_id == f"12345678-modbus-{key}"
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
    # on the inverter, next to the limit it belongs to
    limit_entry = entity_registry.async_get(limit_entity_id)
    assert limit_entry
    assert entity_entry.device_id == limit_entry.device_id


async def test_no_battery_power_limit_reference_without_storage(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
) -> None:
    """Test an inverter without a storage only gets its own reference sensor."""
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(GEN24_HYBRID_MODULES)
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    await setup_fronius_integration(hass, is_logger=False, unique_id="12345678")

    assert_state(hass, POWER_LIMIT_REFERENCE, 10000)
    assert hass.states.get(LIMIT_REFERENCE) is None


async def _setup_with_controls(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    connection: MockModbusConnection,
    auto_revert_power_limit: bool = False,
) -> MockConfigEntry:
    """Set up an inverter that accepts control writes."""
    connection.for_unit(1).holding.update(
        build_sunspec_map(
            GEN24_HYBRID_MODULES, storage_wcha_max=12800, storage_min_reserve=20.0
        )
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch(
        "homeassistant.components.fronius.PLATFORMS",
        [Platform.NUMBER, Platform.SWITCH],
    ):
        return await setup_fronius_integration(
            hass,
            is_logger=False,
            unique_id="12345678",
            auto_revert_power_limit=auto_revert_power_limit,
        )


async def _turn_on_limit(
    hass: HomeAssistant, number: str, switch: str, limit: float
) -> None:
    """Set a limit and put it into effect."""
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: number, NumberServiceArgument.VALUE: limit},
        blocking=True,
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: switch},
        blocking=True,
    )


async def _turn_on_power_limit(hass: HomeAssistant, limit: float) -> None:
    """Set the AC power limit and put it into effect."""
    await _turn_on_limit(hass, POWER_LIMIT, POWER_LIMITING, limit)


def _model(config_entry: MockConfigEntry, model: str) -> Controls | Storage:
    """Return a model of the inverter as the settings coordinator sees it."""
    coordinator = config_entry.runtime_data.modbus.settings_coordinators[0]
    return getattr(coordinator.modbus_inverter, model)


@pytest.mark.parametrize(("number", "switch", "limit", "model", "enable_field"), LIMITS)
async def test_limit_carries_the_configured_fallback_period(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    number: str,
    switch: str,
    limit: float,
    model: str,
    enable_field: str,
) -> None:
    """Test the inverter is told when to revert a limit Home Assistant set."""
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    component = _model(config_entry, model)

    await _turn_on_limit(hass, number, switch, limit)

    assert_state(hass, number, float(limit))
    assert getattr(component, enable_field) is True
    assert component.revert_seconds == AUTO_REVERT_SECONDS


@pytest.mark.parametrize(("number", "switch", "limit", "model", "enable_field"), LIMITS)
async def test_active_limit_is_sent_again_before_it_reverts(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
    number: str,
    switch: str,
    limit: float,
    model: str,
    enable_field: str,
) -> None:
    """Test an active limit is refreshed, so only an outage lets it revert."""
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    component = _model(config_entry, model)
    await _turn_on_limit(hass, number, switch, limit)

    writes: list[WriteEvent] = []
    mock_fronius_modbus.for_unit(1).on_write(writes.append)
    freezer.tick(HEARTBEAT_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # the fallback period, the limit and the enable register that arms it
    assert len(writes) == 3
    assert_state(hass, number, float(limit))
    assert getattr(component, enable_field) is True
    assert component.revert_seconds == AUTO_REVERT_SECONDS


async def test_heartbeat_leaves_a_released_limit_released(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the heartbeat doesn't take control back that the user handed over.

    While no limit is in force there is no period counting down either, so
    the inverter is left to whatever source it fell back to.
    """
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    controls = config_entry.runtime_data.modbus.settings_coordinators[
        0
    ].modbus_inverter.controls
    assert controls.enabled is False

    writes: list[WriteEvent] = []
    mock_fronius_modbus.for_unit(1).on_write(writes.append)
    freezer.tick(HEARTBEAT_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not writes
    assert controls.enabled is False


async def test_limit_without_a_fallback_period_is_left_alone(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a limit is not refreshed while the inverter is not to revert it."""
    config_entry = await _setup_with_controls(hass, aioclient_mock, mock_fronius_modbus)
    controls = config_entry.runtime_data.modbus.settings_coordinators[
        0
    ].modbus_inverter.controls
    await _turn_on_power_limit(hass, 60)
    assert controls.revert_seconds == 0

    writes: list[WriteEvent] = []
    mock_fronius_modbus.for_unit(1).on_write(writes.append)
    freezer.tick(timedelta(hours=9))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not writes


@pytest.mark.parametrize(("number", "switch", "limit", "model", "enable_field"), LIMITS)
async def test_turning_the_setting_off_frees_a_running_limit(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
    number: str,
    switch: str,
    limit: float,
    model: str,
    enable_field: str,
) -> None:
    """Test a limit stops reverting as soon as the setting is turned off.

    The inverter would otherwise keep counting down the period it was given
    with the limit, and drop it once Home Assistant stops refreshing it.
    """
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    await _turn_on_limit(hass, number, switch, limit)

    result = await config_entry.start_reconfigure_flow(hass)
    with patch(
        "homeassistant.components.fronius.PLATFORMS",
        [Platform.NUMBER, Platform.SWITCH],
    ):
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: MOCK_HOST, CONF_AUTO_REVERT_POWER_LIMIT: False},
        )
        await hass.async_block_till_done()

    assert config_entry.data[CONF_AUTO_REVERT_POWER_LIMIT] is False
    freezer.tick(FroniusModbusSettingsUpdateCoordinator.default_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    component = _model(config_entry, model)
    assert getattr(component, enable_field) is True
    assert component.revert_seconds == 0


async def test_heartbeat_stops_with_the_limit(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test no beat is left running once the limit is switched off."""
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    # silence the pollers and let the runs they had scheduled drain, so that
    # anything reaching the device from here on is the heartbeat
    for coordinator in (
        *config_entry.runtime_data.modbus.inverter_coordinators,
        *config_entry.runtime_data.modbus.settings_coordinators,
    ):
        coordinator.update_interval = None
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await _turn_on_power_limit(hass, 60)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: POWER_LIMITING},
        blocking=True,
    )

    unit = mock_fronius_modbus.for_unit(1)
    unit.read_events.clear()
    freezer.tick(HEARTBEAT_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not unit.read_events


@pytest.mark.parametrize(
    ("number", "switch", "limit", "message"),
    [
        pytest.param(
            POWER_LIMIT,
            POWER_LIMITING,
            60,
            "Could not send the AC power limit",
            id="power",
        ),
        pytest.param(
            DISCHARGE_LIMIT,
            DISCHARGE_LIMITING,
            -50,
            "Could not send the battery limits",
            id="battery",
        ),
    ],
)
async def test_a_failed_resend_of_the_limit_is_logged(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    number: str,
    switch: str,
    limit: float,
    message: str,
) -> None:
    """Test an inverter gone quiet while a limit is kept alive doesn't raise."""
    await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    await _turn_on_limit(hass, number, switch, limit)
    mock_fronius_modbus.for_unit(1).fail_requests(ModbusConnectionError("gone"))

    freezer.tick(HEARTBEAT_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert message in caplog.text


async def test_unconfigured_device_is_left_alone(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
) -> None:
    """Test a setup without the option touching nothing but the write probe.

    Whatever period such a device holds was put there by something else, so
    clearing it would take away another controller's safety net.
    """
    config_entry = await _setup_with_controls(hass, aioclient_mock, mock_fronius_modbus)
    await _turn_on_power_limit(hass, 60)

    writes: list[WriteEvent] = []
    mock_fronius_modbus.for_unit(1).on_write(writes.append)
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    # only the write access probe, the limit itself is not sent again
    assert len(writes) == 1


@pytest.mark.parametrize(("number", "switch", "limit", "model", "enable_field"), LIMITS)
async def test_heartbeat_leaves_a_limit_released_on_the_device_released(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
    number: str,
    switch: str,
    limit: float,
    model: str,
    enable_field: str,
) -> None:
    """Test the heartbeat decides on a fresh read, not on the last poll.

    Something else may release the limit between two polls - the heartbeat
    must not take that back.
    """
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    component = _model(config_entry, model)
    await _turn_on_limit(hass, number, switch, limit)

    await component.write(enable_field, False)
    # the write leaves the coordinator's picture of the device behind
    assert getattr(component, enable_field) is True

    freezer.tick(HEARTBEAT_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert getattr(component, enable_field) is False


@pytest.mark.parametrize(
    ("modules", "include_mppt_model"),
    [
        pytest.param(GEN24_HYBRID_MODULES, True, id="mppt_model"),
        pytest.param([], False, id="no_mppt_model"),
    ],
)
async def test_controls_enabled_later_get_their_entities(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    modules: list[MpptModuleSpec],
    include_mppt_model: bool,
) -> None:
    """Test entities appear for controls a re-scan finds after setup.

    The platforms are set up once, so a coordinator that only comes up on a
    later re-scan has to be handed to them through the dispatcher - which
    every platform listens to, including those it has nothing for. Whether
    the device also has an MPPT model decides whether a readings coordinator
    is already there when the controls arrive.
    """
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(
            modules, include_mppt_model=include_mppt_model, storage_wcha_max=12800
        )
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch(
        "fronius_modbus.Controls.probe_write_access", AsyncMock(return_value=False)
    ):
        config_entry = await setup_fronius_integration(
            hass, is_logger=False, unique_id="12345678"
        )
    assert hass.states.get("number.gen24_storage_ac_power_limit") is None

    # inverter control via Modbus is enabled on the device web interface
    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.runtime_data.modbus.settings_coordinators
    assert hass.states.get("number.gen24_storage_ac_power_limit")
    assert hass.states.get("switch.gen24_storage_ac_power_limiting")
    assert not [record for record in caplog.records if record.levelno >= ERROR]


async def test_readings_recover_when_only_the_controls_came_up(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a re-scan still adds the MPPT data after it failed once.

    The two coordinators are independent: one of them answering is no reason
    to stop retrying the other.
    """
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(GEN24_HYBRID_MODULES, storage_wcha_max=12800)
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")
    with patch.object(
        Mppt, "async_update", side_effect=ModbusConnectionError("no answer")
    ):
        config_entry = await setup_fronius_integration(
            hass, is_logger=False, unique_id="12345678"
        )
        assert not config_entry.runtime_data.modbus.inverter_coordinators
        assert config_entry.runtime_data.modbus.settings_coordinators

    freezer.tick(timedelta(minutes=SOLAR_NET_RESCAN_TIMER, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.runtime_data.modbus.inverter_coordinators
    # the settings coordinator that was already up is not added a second time
    assert len(config_entry.runtime_data.modbus.settings_coordinators) == 1


async def test_unloading_stops_the_heartbeat(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test no beat outlives the config entry.

    A limit that is already in force when the entry is set up schedules a
    beat during the first refresh, before the heartbeat is started.
    """
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    await _turn_on_power_limit(hass, 60)
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    unit = mock_fronius_modbus.for_unit(1)
    unit.read_events.clear()
    freezer.tick(HEARTBEAT_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not unit.read_events


async def test_heartbeat_does_not_undo_a_write_it_overlaps(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a beat under way cannot re-assert a limit the user just released."""
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    coordinator = config_entry.runtime_data.modbus.settings_coordinators[0]
    controls = coordinator.modbus_inverter.controls
    # silence the pollers and drain what they had scheduled, so that the beat
    # is the only thing reading the device
    for poller in (
        *config_entry.runtime_data.modbus.inverter_coordinators,
        *config_entry.runtime_data.modbus.settings_coordinators,
    ):
        poller.update_interval = None
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    await _turn_on_power_limit(hass, 60)

    writing = asyncio.Event()
    release = asyncio.Event()
    original_write = Controls.write

    async def blocking_write(self: Controls, field: str, value: float | bool) -> None:
        """Hold the beat after it decided the limit is still in force."""
        if not writing.is_set():
            writing.set()
            await release.wait()
        await original_write(self, field, value)

    with patch.object(Controls, "write", blocking_write):
        freezer.tick(HEARTBEAT_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await writing.wait()

        switched_off = hass.async_create_task(
            hass.services.async_call(
                SWITCH_DOMAIN,
                SwitchService.TURN_OFF,
                {TargetKey.ENTITY_ID: POWER_LIMITING},
                blocking=True,
            )
        )
        for _ in range(10):
            await asyncio.sleep(0)
        release.set()
        await switched_off
    await hass.async_block_till_done(wait_background_tasks=True)

    # what the device holds, not what the last refresh happened to leave behind
    await controls.async_update()
    assert controls.enabled is False


async def test_clearing_the_period_is_tried_again(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a write that fails while taking a period back is repeated.

    Losing that one write would leave the inverter counting down to drop a
    limit the user asked to keep.
    """
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    await _turn_on_power_limit(hass, 60)
    original_write = Controls.write
    failed = False

    async def write_once_refused(self: Controls, field: str, value: float | bool):
        """Refuse the first attempt at the period, then behave."""
        nonlocal failed
        if field == "revert_seconds" and not failed:
            failed = True
            raise ModbusConnectionError("no answer")
        await original_write(self, field, value)

    result = await config_entry.start_reconfigure_flow(hass)
    with patch.object(Controls, "write", write_once_refused):
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: MOCK_HOST, CONF_AUTO_REVERT_POWER_LIMIT: False},
        )
        await hass.async_block_till_done()

    coordinator = config_entry.runtime_data.modbus.settings_coordinators[0]
    controls = coordinator.modbus_inverter.controls
    assert failed
    await controls.async_update()
    assert controls.revert_seconds == AUTO_REVERT_SECONDS

    freezer.tick(timedelta(minutes=5, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await controls.async_update()
    assert controls.revert_seconds == 0


async def test_wrongly_registered_sensors_are_moved_over(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test 2026.9 Modbus sensors keep their entity ID and history.

    A re-scan registered them with the SolarAPI unique ID format, which the
    fixed platform would otherwise leave behind as a stale entity.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="f1e2b9837e8adaed6fa682acaa216fd8",
        unique_id="12345678",
        data={CONF_HOST: MOCK_HOST, "is_logger": False, "modbus_port": 502},
        minor_version=2,
    )
    config_entry.add_to_hass(hass)
    stale = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "12345678-mppt_1_power_dc",
        config_entry=config_entry,
        suggested_object_id="gen24_storage_mppt_1_dc_power",
    )
    untouched = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "12345678-energy_total",
        config_entry=config_entry,
        suggested_object_id="gen24_storage_total_energy",
    )
    # a restart has already registered a second entity for this one
    superseded = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "12345678-mppt_2_power_dc",
        config_entry=config_entry,
        suggested_object_id="gen24_storage_mppt_2_dc_power_old",
    )
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "12345678-modbus-mppt_2_power_dc",
        config_entry=config_entry,
        suggested_object_id="gen24_storage_mppt_2_dc_power",
    )
    mock_fronius_modbus.for_unit(1).holding.update(
        build_sunspec_map(GEN24_HYBRID_MODULES, storage_wcha_max=12800)
    )
    mock_responses(aioclient_mock, fixture_set="gen24_storage")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (entry := entity_registry.async_get(stale.entity_id))
    assert entry.unique_id == "12345678-modbus-mppt_1_power_dc"
    # a SolarAPI sensor keeps its own format
    assert (entry := entity_registry.async_get(untouched.entity_id))
    assert entry.unique_id == "12345678-energy_total"
    # and one whose place is taken is left where it is
    assert (entry := entity_registry.async_get(superseded.entity_id))
    assert entry.unique_id == "12345678-mppt_2_power_dc"


async def test_battery_settings_leave_a_foreign_period_alone(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
) -> None:
    """Test only a battery limit write sets the battery fallback period.

    The period only covers the charge and discharge limits, so writing the
    minimum reserve has no reason to take another controller's period away.
    """
    config_entry = await _setup_with_controls(hass, aioclient_mock, mock_fronius_modbus)
    storage = _model(config_entry, "storage")
    await storage.write("revert_seconds", 600)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: MINIMUM_RESERVE,
            NumberServiceArgument.VALUE: 30,
        },
        blocking=True,
    )
    assert_state(hass, MINIMUM_RESERVE, 30.0)
    assert storage.revert_seconds == 600

    await _turn_on_limit(hass, DISCHARGE_LIMIT, DISCHARGE_LIMITING, -50)
    assert storage.revert_seconds == 0


async def test_battery_writes_do_not_hold_back_the_power_limit_beat(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_fronius_modbus: MockModbusConnection,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the beat keeps its pace while other settings are written.

    A write only restarts the period of the model it went to, so frequent
    battery writes must not keep pushing back the AC power limit's beat.
    """
    config_entry = await _setup_with_controls(
        hass, aioclient_mock, mock_fronius_modbus, auto_revert_power_limit=True
    )
    controls = _model(config_entry, "controls")
    await _turn_on_power_limit(hass, 60)
    sent_again = False

    def note_power_limit(event: WriteEvent) -> None:
        nonlocal sent_again
        sent_again |= controls.resolved_fields["power_limit"].address == event.address

    mock_fronius_modbus.for_unit(1).on_write(note_power_limit)
    for reserve in (30, 40):
        freezer.tick(HEARTBEAT_INTERVAL * 2 / 3)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: MINIMUM_RESERVE,
                NumberServiceArgument.VALUE: reserve,
            },
            blocking=True,
        )

    assert sent_again
