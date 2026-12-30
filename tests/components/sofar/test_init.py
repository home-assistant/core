"""Tests for the Sofar integration setup and unload."""

from collections.abc import Callable
from datetime import timedelta
import logging
from typing import Any
from unittest.mock import _patch, patch

from freezegun.api import FrozenDateTimeFactory
from modbus_connection import (
    GatewayTargetError,
    ModbusConnectionError,
    ModbusError,
    ModbusExceptionError,
    ModbusSerialParams,
    ModbusTcpParams,
    ModbusTimeoutError,
    ServerDeviceBusyError,
)
from modbus_connection.mock import MockModbusConnection, MockModbusUnit
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.sofar.const import (
    CONF_BAUDRATE,
    DOMAIN,
    FAULT_LOG,
    PACKS_SCAN_INTERVAL,
    SCAN_INTERVAL,
    SERVED_COMPONENTS,
    SETTINGS_SCAN_INTERVAL,
)
from homeassistant.components.sofar.coordinator import SofarRuntimeData
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PORT, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from . import (
    FAULT_LOG_REGISTER,
    MOCK_ENTRY_DATA,
    MOCK_HW_VERSION,
    MOCK_HYBRID_MODEL,
    MOCK_HYBRID_SERIAL,
    MOCK_LEGACY_MODEL,
    MOCK_LEGACY_SERIAL,
    MOCK_MODEL,
    MOCK_SERIAL,
    MOCK_SERIAL_ENTRY_DATA,
    MOCK_SW_VERSION,
    MOCK_TCP_INPUT,
    MOCK_UNRECOGNIZED_SERIAL,
    ONLINE_GROUPS_REGISTER,
    declare_pv_in_masks,
    deny_meter_energy,
    seed_battery_tower,
    seed_hybrid_inverter,
    seed_pv_inverter,
    serve_meter_energy,
)

BATTERY_3_VOLTAGE_REGISTER = 0x0612


def _heal_after_one_failure(unit: MockModbusUnit, address: int) -> None:
    """Fail a register once, so the next read finds it healthy."""
    unit.fail_read(address, ModbusError("busy"))
    read = unit.read_holding_registers

    async def read_and_heal(address_: int, count: int) -> list[int]:
        try:
            return await read(address_, count)
        except ModbusError:
            unit.fail_read(address, None)
            raise

    unit.read_holding_registers = read_and_heal


async def test_setup_and_unload_entry(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a config entry sets up and unloads with runtime_data populated."""
    entry = init_integration
    assert entry.state is ConfigEntryState.LOADED
    assert isinstance(entry.runtime_data, SofarRuntimeData)

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("data", "expected_params"),
    [
        pytest.param(
            {**MOCK_ENTRY_DATA, CONF_PORT: 1502},
            ModbusTcpParams(host="192.168.1.100", port=1502),
            id="tcp",
        ),
        pytest.param(
            {**MOCK_SERIAL_ENTRY_DATA, CONF_BAUDRATE: 19200},
            ModbusSerialParams(device="/dev/ttyUSB0", baudrate=19200),
            id="serial",
        ),
    ],
)
async def test_setup_connects_over_the_configured_link(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    data: dict[str, Any],
    expected_params: ModbusSerialParams | ModbusTcpParams,
) -> None:
    """Test setup opens the link the entry is configured for."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MOCK_SERIAL, data=data, title=MOCK_MODEL
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
            unit_id
        ),
    ) as mock_get_unit:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_get_unit.assert_called_once_with(hass, entry, expected_params, 1)


@pytest.mark.parametrize("key", ["serial_number", "waiting_time"])
async def test_setup_removes_stale_sensor_entities(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    key: str,
) -> None:
    """Test an upgrade drops the entity of a removed sensor."""
    mock_config_entry.add_to_hass(hass)
    entry = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        f"{MOCK_SERIAL}_{key}",
        config_entry=mock_config_entry,
    )

    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
            unit_id
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(entry.entity_id) is None


def _seed_without_extra_data(hass: HomeAssistant, entity_id: str) -> None:
    """Restore a total the way a non-sensor entity stores it: no extra data."""
    mock_restore_cache(hass, [State(entity_id, "120.0")])


def _seed_with_unusable_value(hass: HomeAssistant, entity_id: str) -> None:
    """Restore a total that was unknown when it was written."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity_id, STATE_UNKNOWN),
                {"native_value": None, "native_unit_of_measurement": "kWh"},
            )
        ],
    )


@pytest.mark.parametrize(
    "seed_restore_cache",
    [
        pytest.param(_seed_without_extra_data, id="no_extra_data"),
        pytest.param(_seed_with_unusable_value, id="no_value"),
    ],
)
async def test_setup_skips_seeding_an_unusable_restored_total(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    seed_restore_cache: Callable[[HomeAssistant, str], None],
) -> None:
    """Test a restored total without a usable number seeds no high-water mark."""
    mock_config_entry.add_to_hass(hass)
    entry = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        f"{MOCK_SERIAL}_load_consumption_total",
        config_entry=mock_config_entry,
    )
    seed_restore_cache(hass, entry.entity_id)

    with (
        patch(
            "homeassistant.components.sofar.async_get_unit",
            side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
                unit_id
            ),
        ),
        patch("sofar_modbus.CorrectedTotal.seed") as mock_seed,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    # A seed attempt would raise on the unusable value, so setup surviving
    # is half the assertion.
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_seed.assert_not_called()


METER_ENERGY_KEYS = (
    "load_consumption_today",
    "load_consumption_total",
    "import_energy_today",
    "import_energy_total",
    "export_energy_today",
    "export_energy_total",
)


async def test_setup_creates_no_meter_sensors_a_model_denies(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an unmetered model publishes none of the meter sensors."""
    mock_config_entry.add_to_hass(hass)
    deny_meter_energy(mock_connection.for_unit(1))

    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
            unit_id
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert not any(
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_{key}"
        )
        for key in METER_ENERGY_KEYS
    )
    # Solar generation shares the block but its own addresses stay valid.
    assert (
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_solar_generation_total"
        )
        is not None
    )


async def test_setup_keeps_meter_sensors_a_model_serves(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a metered model keeps all six sensors and their real values."""
    mock_config_entry.add_to_hass(hass)
    serve_meter_energy(mock_connection.for_unit(1))

    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
            unit_id
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert all(
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_{key}"
        )
        for key in METER_ENERGY_KEYS
    )
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_load_consumption_total"
    )
    assert hass.states.get(entity_id).state == "1000.0"


@pytest.mark.parametrize(
    ("platform", "key"),
    [
        pytest.param(SENSOR_DOMAIN, "load_consumption_total", id="denied_meter"),
        pytest.param(SENSOR_DOMAIN, "offgrid_frequency", id="offgrid_sensor"),
        pytest.param(SELECT_DOMAIN, "charger_use_mode", id="charger_select"),
        pytest.param(SELECT_DOMAIN, "eps_control", id="eps_select"),
    ],
)
@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_removes_entities_the_inverter_does_not_serve(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    platform: str,
    key: str,
) -> None:
    """Test an upgrade drops entities the PV model turns out not to serve."""
    mock_config_entry.add_to_hass(hass)
    deny_meter_energy(mock_connection.for_unit(1))
    entity_registry.async_get_or_create(
        platform, DOMAIN, f"{MOCK_SERIAL}_{key}", config_entry=mock_config_entry
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        entity_registry.async_get_entity_id(platform, DOMAIN, f"{MOCK_SERIAL}_{key}")
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_grid_frequency"
        )
        is not None
    )


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_while_asleep_keeps_what_only_setup_finds(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a silent restart without a stored set keeps the EPS select."""
    seed_hybrid_inverter(mock_connection.for_unit(1))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)
    # The serial's type has no EPS; only the setup probe adds it.
    entity_registry.async_get_or_create(
        SELECT_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_eps_control", config_entry=entry
    )
    mock_connection.for_unit(1).fail_requests(ModbusTimeoutError("asleep"))

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert (
        entity_registry.async_get_entity_id(
            SELECT_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_eps_control"
        )
        is not None
    )


@pytest.mark.parametrize(
    "stored",
    [
        pytest.param({}, id="first_setup"),
        pytest.param({SERVED_COMPONENTS: ["energy"]}, id="stored_without_log"),
    ],
)
@pytest.mark.usefixtures("mock_get_unit")
async def test_fault_log_timing_out_at_setup_keeps_its_event(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_connection: MockModbusConnection,
    stored: dict[str, Any],
) -> None:
    """Test a fault log probe timing out at setup deletes nothing."""
    mock_connection.for_unit(1).fail_read(
        FAULT_LOG_REGISTER, ModbusTimeoutError("stuck")
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_SERIAL,
        data={**MOCK_ENTRY_DATA, **stored},
        title=MOCK_MODEL,
    )
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        EVENT_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_fault", config_entry=entry
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert FAULT_LOG not in entry.data[SERVED_COMPONENTS]
    assert (
        entity_registry.async_get_entity_id(
            EVENT_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_fault"
        )
        is not None
    )


@pytest.mark.usefixtures("mock_get_unit")
async def test_busy_charge_cutoff_mask_keeps_its_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a busy answer on the battery config mask retries setup."""
    unit = mock_connection.for_unit(1)
    seed_hybrid_inverter(unit)
    unit.fail_read(0x1040, ServerDeviceBusyError())
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        f"{MOCK_HYBRID_SERIAL}_bat_config_charge_cutoff_soc",
        config_entry=entry,
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert (
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_bat_config_charge_cutoff_soc"
        )
        is not None
    )


async def test_setup_keeps_meter_sensors_when_no_mask_is_published(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a model publishing no usable mask keeps polling the meter block."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
            unit_id
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert all(
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_{key}"
        )
        is not None
        for key in METER_ENERGY_KEYS
    )


def _unrecognized_entry(connection: MockModbusConnection) -> MockConfigEntry:
    """An entry whose serial misses the prefix table, seeded as PV."""
    seed_pv_inverter(connection.for_unit(1), serial=MOCK_UNRECOGNIZED_SERIAL)
    return MockConfigEntry(
        domain=DOMAIN, unique_id=MOCK_UNRECOGNIZED_SERIAL, data=MOCK_ENTRY_DATA
    )


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_takes_the_type_from_the_masks(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an unrecognized serial sets up as the type its masks declare."""
    entry = _unrecognized_entry(mock_connection)
    declare_pv_in_masks(mock_connection.for_unit(1))
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.states.async_all()) == 38
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{MOCK_UNRECOGNIZED_SERIAL}_pv_power_1"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "2.5"


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_fails_when_the_masks_decline(
    hass: HomeAssistant, mock_connection: MockModbusConnection
) -> None:
    """Test setup fails permanently when no mask settles the type."""
    entry = _unrecognized_entry(mock_connection)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == "unrecognized_inverter_model"


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_while_asleep_fills_in_without_a_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a silent inverter loads unavailable and fills in without a reload."""
    mock_config_entry.add_to_hass(hass)
    mock_connection.for_unit(1).fail_requests(ModbusTimeoutError("asleep"))
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    states = hass.states.async_all()
    assert len(states) == 38
    assert {state.state for state in states} == {STATE_UNAVAILABLE}
    assert "inverter is not answering" in caplog.text

    mock_connection.for_unit(1).fail_requests(None)
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_reload.assert_not_called()
    assert mock_config_entry.data[SERVED_COMPONENTS] == snapshot
    assert mock_config_entry.state is ConfigEntryState.LOADED
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_pv_power_1"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "2.5"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.sw_version == MOCK_SW_VERSION


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_while_asleep_reloads_once_for_what_the_inverter_serves(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a dawn that times out the reload's setup reloads only once."""
    mock_config_entry.add_to_hass(hass)
    unit = mock_connection.for_unit(1)
    deny_meter_energy(unit)
    unit.fail_requests(ModbusTimeoutError("asleep"))
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    schedule_reload = hass.config_entries.async_schedule_reload

    def _fall_silent_and_reload(entry_id: str) -> None:
        unit.fail_requests(ModbusTimeoutError("waking"))
        schedule_reload(entry_id)

    unit.fail_requests(None)
    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        side_effect=_fall_silent_and_reload,
    ) as mock_reload:
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert mock_config_entry.state is ConfigEntryState.LOADED
        unit.fail_requests(None)
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_reload.call_count == 1
    assert mock_config_entry.data[SERVED_COMPONENTS] == snapshot
    assert not any(
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_{key}"
        )
        for key in METER_ENERGY_KEYS
    )


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_while_asleep_builds_from_the_stored_components(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a silent restart keeps no sensors an earlier setup ruled out."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_SERIAL,
        data={**MOCK_ENTRY_DATA, SERVED_COMPONENTS: ["energy"]},
        title=MOCK_MODEL,
    )
    entry.add_to_hass(hass)
    for key in METER_ENERGY_KEYS:
        entity_registry.async_get_or_create(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_{key}", config_entry=entry
        )
    mock_connection.for_unit(1).fail_requests(ModbusTimeoutError("asleep"))

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.states.async_all()) == 2
    assert not any(
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_{key}"
        )
        for key in METER_ENERGY_KEYS
    )


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_takes_the_type_once_the_masks_answer(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a silent inverter leaves the type to a later poll."""
    entry = _unrecognized_entry(mock_connection)
    unit = mock_connection.for_unit(1)
    declare_pv_in_masks(unit)
    unit.fail_requests(ModbusTimeoutError("asleep"))
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.states.async_all()) == 0

    unit.fail_requests(None)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.states.async_all()) == 38


@pytest.mark.parametrize(
    ("platform", "key", "interval", "state"),
    [
        pytest.param(
            SENSOR_DOMAIN, "grid_frequency", SCAN_INTERVAL, "50.0", id="reading"
        ),
        pytest.param(
            BUTTON_DOMAIN,
            "rtc_sync",
            SETTINGS_SCAN_INTERVAL,
            STATE_UNKNOWN,
            id="button",
        ),
    ],
)
@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_while_asleep_fills_in_a_mask_typed_inverter(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_connection: MockModbusConnection,
    entity_registry: er.EntityRegistry,
    platform: str,
    key: str,
    interval: int,
    state: str,
) -> None:
    """Test a silent restart fills in what only the masks' type allows."""
    entry = _unrecognized_entry(mock_connection)
    unit = mock_connection.for_unit(1)
    declare_pv_in_masks(unit)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    unit.fail_requests(ModbusTimeoutError("asleep"))
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    unit.fail_requests(None)
    freezer.tick(timedelta(seconds=interval))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(
        platform, DOMAIN, f"{MOCK_UNRECOGNIZED_SERIAL}_{key}"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == state


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_while_asleep_keeps_meter_sensors_of_an_unsettled_type(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a silent restart keeps meter sensors before the masks answer."""
    entry = _unrecognized_entry(mock_connection)
    unit = mock_connection.for_unit(1)
    declare_pv_in_masks(unit)
    unit.fail_requests(ModbusTimeoutError("asleep"))
    entry.add_to_hass(hass)
    meter_sensors = [
        entity_registry.async_get_or_create(
            SENSOR_DOMAIN,
            DOMAIN,
            f"{MOCK_UNRECOGNIZED_SERIAL}_{key}",
            config_entry=entry,
        ).entity_id
        for key in METER_ENERGY_KEYS
    ]

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert all(
        entity_registry.async_get(entity_id) is not None for entity_id in meter_sensors
    )


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_while_asleep_keeps_the_device_versions(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test firmware versions read on an earlier setup are not wiped."""
    mock_config_entry.add_to_hass(hass)
    device_id = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, MOCK_SERIAL)},
        hw_version=MOCK_HW_VERSION,
        sw_version=MOCK_SW_VERSION,
    ).id

    mock_connection.for_unit(1).fail_requests(ModbusTimeoutError("asleep"))
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    device = device_registry.async_get(device_id)
    assert device is not None
    assert device.hw_version == MOCK_HW_VERSION
    assert device.sw_version == MOCK_SW_VERSION


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ValueError("bug"), id="unexpected_error"),
        pytest.param(ModbusExceptionError(0x02), id="exception_response"),
    ],
)
@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_retries_unless_the_inverter_is_silent(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    error: Exception,
) -> None:
    """Test only a timeout is taken for a sleeping inverter."""
    mock_config_entry.add_to_hass(hass)
    mock_connection.for_unit(1).fail_requests(error)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_retries_without_the_adapter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup retries when the link itself cannot be opened."""
    mock_config_entry.add_to_hass(hass)
    with patch.object(
        MockModbusConnection,
        "_connect_client",
        side_effect=ModbusTimeoutError("no adapter"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_settings_failure_does_not_block_reading_sensors(
    hass: HomeAssistant,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a settings-block failure still lets reading sensors set up."""
    mock_config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.sofar.async_get_unit",
            side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
                unit_id
            ),
        ),
        patch(
            "sofar_modbus.SofarInverter.async_update_settings",
            side_effect=ModbusConnectionError("settings unreachable"),
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.async_entity_ids("sensor")
    assert mock_config_entry.runtime_data.settings.last_update_success is False


async def test_settings_recover_without_a_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the settings coordinator recovers on its own once the link heals."""
    connection = MockModbusConnection()
    seed_hybrid_inverter(connection.for_unit(1))
    unit = connection.for_unit(1)
    # A settings-only register, so the readings poll still sets up.
    unit.fail_read(0x1105, ModbusConnectionError("settings unreachable"))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: connection.for_unit(unit_id),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.runtime_data.settings.last_update_success is False

    unit.fail_read(0x1105, None)
    freezer.tick(timedelta(seconds=SETTINGS_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.runtime_data.settings.last_update_success is True


async def test_sensor_platform_is_forwarded(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the sensor platform is set up as part of config entry setup."""
    assert hass.states.async_entity_ids("sensor")


async def test_device_info_carries_the_firmware_versions(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test the identity registers reach the device, not the state machine."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL), init_integration.entry_id
    )

    assert device is not None
    assert device.hw_version == MOCK_HW_VERSION
    assert device.sw_version == MOCK_SW_VERSION
    assert device.serial_number == MOCK_SERIAL


async def test_device_versions_need_a_reload_to_recover(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a failed identity read is not retried until the entry reloads."""
    connection = MockModbusConnection()
    seed_hybrid_inverter(connection.for_unit(1))
    unit = connection.for_unit(1)
    # Inside the identity block, so the whole component fails to read.
    unit.fail_read(0x044D, ModbusConnectionError("identity unreachable"))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: connection.for_unit(unit_id),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, MOCK_HYBRID_SERIAL), entry.entry_id
        )
        assert device is not None
        assert device.hw_version is None
        assert device.sw_version is None

        unit.fail_read(0x044D, None)
        freezer.tick(timedelta(seconds=SETTINGS_SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, MOCK_HYBRID_SERIAL), entry.entry_id
        )
        assert device is not None
        assert device.hw_version is None

        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_HYBRID_SERIAL), entry.entry_id
    )
    assert device is not None
    assert device.hw_version == MOCK_HW_VERSION
    assert device.sw_version == MOCK_SW_VERSION


async def test_every_component_failing_recovers_on_a_later_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    entity_registry: er.EntityRegistry,
    mock_connection: MockModbusConnection,
    init_integration: MockConfigEntry,
) -> None:
    """Test sensors go unavailable while no component answers, then return."""
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_pv_power_1"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "2.5"

    mock_connection.for_unit(1).fail_requests(ModbusError("illegal data address"))
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    # One coordinator error, not a warning per failed component.
    assert "No component answered" in caplog.text
    assert "its entities are unavailable" not in caplog.text

    mock_connection.for_unit(1).fail_requests(None)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "2.5"
    assert "is available again" not in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ModbusTimeoutError("asleep"), id="asleep"),
        pytest.param(GatewayTargetError(), id="silent_behind_gateway"),
        pytest.param(ModbusConnectionError("link lost"), id="link_lost"),
    ],
)
async def test_unreachable_inverter_is_logged_at_info(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_connection: MockModbusConnection,
    init_integration: MockConfigEntry,
    error: ModbusError,
) -> None:
    """Test an unreachable inverter is logged at info, not as an error."""
    mock_connection.for_unit(1).fail_requests(error)
    freezer.tick(timedelta(seconds=SETTINGS_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        "homeassistant.components.sofar.coordinator",
        logging.INFO,
        f"{init_integration.title} is unavailable: The inverter cannot be reached",
    ) in caplog.record_tuples
    assert "Error fetching" not in caplog.text


async def test_unreachable_adapter_is_logged_at_info(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_connection: MockModbusConnection,
    init_integration: MockConfigEntry,
) -> None:
    """Test a timeout opening the link is logged at info."""
    mock_connection.simulate_connection_lost()
    with patch.object(
        MockModbusConnection,
        "_connect_client",
        side_effect=ModbusTimeoutError("no adapter"),
    ):
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        "homeassistant.components.sofar.coordinator",
        logging.INFO,
        f"{init_integration.title} is unavailable: The inverter cannot be reached",
    ) in caplog.record_tuples


@pytest.mark.usefixtures("mock_get_unit")
async def test_silent_link_is_reconnected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test only three silent polls in a row on one link drop it."""
    mock_config_entry.add_to_hass(hass)
    unit = mock_connection.for_unit(1)
    silent = ModbusTimeoutError("silent")
    unit.fail_requests(silent)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    async def poll(error: ModbusError | None) -> bool:
        unit.fail_requests(error)
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        return unit.connected

    connected = [
        await poll(silent),
        await poll(ModbusError("busy")),
        await poll(silent),
        await poll(None),
        await poll(silent),
        await poll(silent),
        await poll(silent),
        await poll(None),
        await poll(silent),
        await poll(silent),
    ]
    mock_connection.simulate_connection_lost()
    connected.append(await poll(silent))

    assert connected == [
        True,
        True,
        True,
        True,
        True,
        True,
        False,
        True,
        True,
        True,
        True,
    ]


async def test_failed_teardown_still_reports_unreachable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_connection: MockModbusConnection,
    init_integration: MockConfigEntry,
) -> None:
    """Test a link that fails to tear down still reads as unreachable."""
    unit = mock_connection.for_unit(1)
    unit.fail_requests(ModbusTimeoutError("silent"))
    with patch.object(
        unit, "disconnect", side_effect=ModbusConnectionError("teardown")
    ) as mock_disconnect:
        for _ in range(3):
            freezer.tick(timedelta(seconds=SCAN_INTERVAL))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    mock_disconnect.assert_awaited_once()
    assert "Unexpected error" not in caplog.text


async def test_component_failure_is_logged_once_until_it_recovers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_connection: MockModbusConnection,
    init_integration: MockConfigEntry,
) -> None:
    """Test a failing component warns once, then logs its recovery once."""
    unit = mock_connection.for_unit(1)
    unit.fail_read(0x0484, ModbusTimeoutError("stuck"))
    for _ in range(2):
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert caplog.text.count("grid failed to refresh") == 1

    unit.fail_read(0x0484, None)
    for _ in range(2):
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert caplog.text.count("grid is available again") == 1


async def test_pv_strings_become_their_own_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test every PV string the inverter serves gets a device of its own."""
    inverter = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL), init_integration.entry_id
    )
    assert inverter is not None

    strings = [
        device
        for device in dr.async_entries_for_config_entry(
            device_registry, init_integration.entry_id
        )
        if device.via_device_id == inverter.id
    ]

    # Two MPPTs on this model, so strings 3 to 10 are not served at all.
    assert {device.name for device in strings} == {"PV string 1", "PV string 2"}


async def test_pv_aggregate_stays_on_the_inverter(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test a total living in a per-string component is not moved off."""
    inverter = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL), init_integration.entry_id
    )
    assert inverter is not None

    # pv_power_total sits in the pv_1_2 component but measures all strings.
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_pv_power_total"
    )
    assert entity_id is not None
    assert entity_registry.async_get(entity_id).device_id == inverter.id


async def test_only_wired_battery_strings_become_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test strings are counted by what answers, not by the register map."""
    connection = MockModbusConnection()
    seed_hybrid_inverter(connection.for_unit(1))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: connection.for_unit(unit_id),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    inverter = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_HYBRID_SERIAL), entry.entry_id
    )
    assert inverter is not None
    battery_names = {
        device.name
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        if device.via_device_id == inverter.id and device.name.startswith("Battery")
    }

    # The seed wires strings 1 and 3; the map allows 8, the rest must not.
    assert battery_names == {"Battery 1", "Battery 3"}
    assert (
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_voltage_2"
        )
        is None
    )

    inverter = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_HYBRID_SERIAL), entry.entry_id
    )
    assert inverter is not None
    # A combined total is the inverter's, not any one string's.
    total_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_capacity_total"
    )
    assert total_id is not None
    assert entity_registry.async_get(total_id).device_id == inverter.id


async def test_total_survives_a_torn_first_poll_after_reload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a reload's first poll is protected by the pre-reload total."""
    mock_config_entry.add_to_hass(hass)
    unit = mock_connection.for_unit(1)
    unit.holding[0x068A] = 0
    unit.holding[0x068B] = 10000  # load_consumption_total -> 1000.0 kWh

    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
            unit_id
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity_id = entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_load_consumption_total"
        )
        assert entity_id is not None
        assert hass.states.get(entity_id).state == "1000.0"

        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        # A torn read on the reload's first poll, inside the 1% dip band.
        unit.holding[0x068B] = 9995

        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "1000.0"


async def test_battery_string_appears_once_its_block_answers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a string whose block failed at setup is added when it recovers."""
    connection = MockModbusConnection()
    unit = connection.for_unit(1)
    seed_hybrid_inverter(unit)
    # Inside the battery_3_8 block, so string 3 cannot be seen at setup.
    unit.fail_read(BATTERY_3_VOLTAGE_REGISTER, ModbusError("block busy"))

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: connection.for_unit(unit_id),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    unique_id = f"{MOCK_HYBRID_SERIAL}_battery_voltage_3"
    assert entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id) is None

    unit.fail_read(BATTERY_3_VOLTAGE_REGISTER, None)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # No reload: the coordinator's own listener sees the string answering.
    entity_id = entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id)
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "51.5"


async def _setup_hybrid(
    hass: HomeAssistant, connection: MockModbusConnection
) -> MockConfigEntry:
    """Set up a hybrid entry against a connection the caller still owns."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: connection.for_unit(unit_id),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    return entry


@pytest.mark.parametrize(
    ("identifiers", "removable"),
    [
        pytest.param({(DOMAIN, MOCK_HYBRID_SERIAL)}, False, id="inverter"),
        pytest.param(
            {(DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_1")}, False, id="wired_string"
        ),
        pytest.param(
            {(DOMAIN, f"{MOCK_HYBRID_SERIAL}_pv_string_2")}, False, id="pv_string"
        ),
        pytest.param(
            {(DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_9")}, True, id="string_off_the_map"
        ),
        pytest.param(
            {(DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_x")}, True, id="unparseable_part"
        ),
        pytest.param(
            {(DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_\u00b2")},
            True,
            id="non_decimal_digit",
        ),
        pytest.param(
            {(DOMAIN, f"{MOCK_HYBRID_SERIAL}_gizmo_1")}, True, id="unknown_part_kind"
        ),
        pytest.param({("other", MOCK_HYBRID_SERIAL)}, True, id="foreign_identifier"),
    ],
)
async def test_only_absent_battery_strings_can_be_removed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    identifiers: set[tuple[str, str]],
    removable: bool,
) -> None:
    """Test removal is refused for anything the inverter still reports."""
    assert await async_setup_component(hass, "config", {})
    connection = MockModbusConnection()
    seed_hybrid_inverter(connection.for_unit(1))
    entry = await _setup_hybrid(hass, connection)

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers=identifiers
    )
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)

    assert response["success"] is removable
    assert (device_registry.async_get(device.id) is None) is removable


async def test_bts_packs_become_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test each pack of a BTS tower gets its own device on the inverter."""
    connection = MockModbusConnection()
    seed_hybrid_inverter(connection.for_unit(1))
    seed_battery_tower(connection.for_unit(1), groups=3)
    entry = await _setup_hybrid(hass, connection)

    inverter = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_HYBRID_SERIAL), entry.entry_id
    )
    assert inverter is not None
    assert {
        (device.name, device.serial_number, device.model, device.sw_version)
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        if device.via_device_id == inverter.id
        and device.name.startswith("Battery pack")
    } == {
        ("Battery pack 1.1", "PACK0", "BTS 5K", "10033"),
        ("Battery pack 2.1", "PACK1", "BTS 5K", "10033"),
        ("Battery pack 3.1", "PACK2", "BTS 5K", "10033"),
    }
    assert "battery_packs" in entry.data[SERVED_COMPONENTS]


async def test_hybrid_without_a_tower_gets_no_packs(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a tower-typed hybrid running another battery gets no packs."""
    connection = MockModbusConnection()
    seed_hybrid_inverter(connection.for_unit(1))
    entry = await _setup_hybrid(hass, connection)

    assert not any(
        device.name.startswith("Battery pack")
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    )
    assert "battery_packs" not in entry.data[SERVED_COMPONENTS]


@pytest.mark.usefixtures("mock_get_unit")
async def test_a_known_tower_survives_a_silent_probe(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_connection: MockModbusConnection,
) -> None:
    """Test a tower an earlier setup saw is kept when its probe times out."""
    unit = mock_connection.for_unit(1)
    seed_hybrid_inverter(unit)
    seed_battery_tower(unit, groups=3)
    unit.fail_read(0x9007, ModbusTimeoutError("tower silent"))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data={**MOCK_ENTRY_DATA, SERVED_COMPONENTS: ["battery_packs", "grid"]},
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert "battery_packs" in entry.data[SERVED_COMPONENTS]
    # The silent packs must not read as a readings failure.
    assert (
        f"{MOCK_HYBRID_MODEL} battery packs is unavailable: "
        "The battery tower cannot be reached" in caplog.text
    )


async def test_only_silent_bts_packs_can_be_removed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test only a silent pack's device can go, and it returns on answering."""
    assert await async_setup_component(hass, "config", {})
    connection = MockModbusConnection()
    unit = connection.for_unit(1)
    seed_hybrid_inverter(unit)
    seed_battery_tower(unit, groups=3)
    entry = await _setup_hybrid(hass, connection)
    pack = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_pack_0_0"), entry.entry_id
    )
    assert pack is not None
    client = await hass_ws_client(hass)

    assert (await client.remove_device(pack.id))["success"] is False

    # Group 0 drops out of the tower's online bitmap.
    unit.holding[ONLINE_GROUPS_REGISTER] = 0b110
    freezer.tick(timedelta(seconds=PACKS_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (await client.remove_device(pack.id))["success"] is True
    assert device_registry.async_get(pack.id) is None

    unit.holding[ONLINE_GROUPS_REGISTER] = 0b111
    freezer.tick(timedelta(seconds=PACKS_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_pack_0_0"), entry.entry_id
        )
        is not None
    )


async def test_an_absent_string_is_removable_while_the_entry_is_unloaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a string whose liveness cannot be checked is taken on trust."""
    assert await async_setup_component(hass, "config", {})
    connection = MockModbusConnection()
    seed_hybrid_inverter(connection.for_unit(1))
    entry = await _setup_hybrid(hass, connection)

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_1"), entry.entry_id
    )
    assert device is not None
    client = await hass_ws_client(hass)

    assert (await client.remove_device(device.id))["success"]
    assert device_registry.async_get(device.id) is None


async def test_a_removed_string_comes_back_without_a_restart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing a string does not bar it from being added again."""
    assert await async_setup_component(hass, "config", {})
    connection = MockModbusConnection()
    unit = connection.for_unit(1)
    seed_hybrid_inverter(unit)
    entry = await _setup_hybrid(hass, connection)

    unit.holding[BATTERY_3_VOLTAGE_REGISTER] = 0
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_3"), entry.entry_id
    )
    assert device is not None
    client = await hass_ws_client(hass)
    assert (await client.remove_device(device.id))["success"]

    unique_id = f"{MOCK_HYBRID_SERIAL}_battery_voltage_3"
    assert entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id) is None

    unit.holding[BATTERY_3_VOLTAGE_REGISTER] = 515
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id)
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "51.5"


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(MOCK_TCP_INPUT, id="legacy_tcp"),
        pytest.param(MOCK_SERIAL_ENTRY_DATA, id="reconfigured_while_disabled"),
    ],
)
@pytest.mark.usefixtures("mock_get_unit")
async def test_migrate_entry_adds_the_connection_type(
    hass: HomeAssistant, snapshot: SnapshotAssertion, data: dict[str, Any]
) -> None:
    """Test migration marks legacy entries as TCP and keeps a set type."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_SERIAL,
        data=data,
        title=MOCK_MODEL,
        minor_version=1,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.minor_version == 2
    assert entry.data == snapshot


@pytest.mark.parametrize(
    ("stored", "log_error", "log_stored", "has_event"),
    [
        pytest.param({}, None, True, True, id="first_good_setup_stores_it"),
        pytest.param(
            {SERVED_COMPONENTS: [FAULT_LOG]},
            ModbusTimeoutError("stuck"),
            True,
            True,
            id="stored_log_survives_a_timeout",
        ),
        pytest.param(
            {},
            ModbusTimeoutError("stuck"),
            False,
            False,
            id="unknown_log_timing_out_is_not_stored",
        ),
        pytest.param(
            {"has_fault_log": True},
            ModbusTimeoutError("stuck"),
            False,
            False,
            id="beta_flag_alone_probes_again",
        ),
    ],
)
@pytest.mark.usefixtures("mock_get_unit")
async def test_setup_remembers_the_fault_log(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_connection: MockModbusConnection,
    stored: dict[str, Any],
    log_error: ModbusError | None,
    log_stored: bool,
    has_event: bool,
) -> None:
    """Test a fault log once seen keeps its event through a failed read."""
    mock_connection.for_unit(1).fail_read(FAULT_LOG_REGISTER, log_error)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_SERIAL,
        data={**MOCK_ENTRY_DATA, **stored},
        title=MOCK_MODEL,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (FAULT_LOG in entry.data[SERVED_COMPONENTS]) is log_stored
    assert (
        entity_registry.async_get_entity_id(
            EVENT_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_fault"
        )
        is not None
    ) is has_event


def _patch_legacy_unit(connection: MockModbusConnection) -> _patch:
    """Hand out units on an older inverter's connection when the entry sets up."""
    return patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: connection.for_unit(unit_id),
    )


async def test_legacy_setup_and_unload(
    hass: HomeAssistant,
    init_legacy_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an older inverter sets up with its versions and only sensors."""
    entry = init_legacy_integration
    entry_id = entry.entry_id
    assert entry.state is ConfigEntryState.LOADED
    runtime_data = entry.runtime_data
    assert runtime_data.readings is runtime_data.settings is runtime_data.packs

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_LEGACY_SERIAL), entry_id
    )
    assert device is not None
    assert device.model == MOCK_LEGACY_MODEL
    assert device.serial_number == MOCK_LEGACY_SERIAL
    assert device.sw_version == "V300"
    assert device.hw_version == "V100"
    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert entities
    assert {entity.domain for entity in entities} == {SENSOR_DOMAIN}
    assert not [
        record
        for record in caplog.get_records("setup")
        if record.levelno >= logging.ERROR
    ]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_legacy_setup_while_asleep_reads_the_versions_on_waking(
    hass: HomeAssistant,
    mock_legacy_connection: MockModbusConnection,
    mock_legacy_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an older inverter asleep at setup gets its versions once it answers."""
    unit = mock_legacy_connection.for_unit(1)
    unit.fail_requests(ModbusTimeoutError("asleep"))
    mock_legacy_config_entry.add_to_hass(hass)
    with _patch_legacy_unit(mock_legacy_connection):
        await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_legacy_config_entry.state is ConfigEntryState.LOADED
    entry_id = mock_legacy_config_entry.entry_id
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_LEGACY_SERIAL), entry_id
    )
    assert device is not None
    assert device.sw_version is None

    unit.fail_requests(None)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    device = device_registry.async_get(device.id)
    assert device is not None
    assert device.sw_version == "V300"
    assert device.hw_version == "V100"


async def test_legacy_setup_retries_unless_the_inverter_is_silent(
    hass: HomeAssistant,
    mock_legacy_connection: MockModbusConnection,
    mock_legacy_config_entry: MockConfigEntry,
) -> None:
    """Test only a timeout is taken for a sleeping older inverter."""
    mock_legacy_connection.for_unit(1).fail_requests(ModbusExceptionError(0x02))
    mock_legacy_config_entry.add_to_hass(hass)
    with _patch_legacy_unit(mock_legacy_connection):
        await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_legacy_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_legacy_setup_survives_an_unreadable_identity(
    hass: HomeAssistant,
    mock_legacy_connection: MockModbusConnection,
    mock_legacy_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a lost identity record leaves the versions out, not the entry."""
    unit = mock_legacy_connection.for_unit(1)
    unit.fail_read(0x2000, ModbusTimeoutError("lost"), register_type="input")
    mock_legacy_config_entry.add_to_hass(hass)
    with _patch_legacy_unit(mock_legacy_connection):
        await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_legacy_config_entry.state is ConfigEntryState.LOADED
    attempts = [
        event
        for event in unit.read_events
        if event.register_type == "input" and event.address == 0x2000
    ]
    assert len(attempts) == 3
    entry_id = mock_legacy_config_entry.entry_id
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_LEGACY_SERIAL), entry_id
    )
    assert device is not None
    assert device.sw_version is None


async def test_legacy_setup_seeds_the_restored_totals(
    hass: HomeAssistant,
    mock_legacy_connection: MockModbusConnection,
    mock_legacy_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a restored total holds through a reading just below it."""
    mock_legacy_config_entry.add_to_hass(hass)
    entry = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        f"{MOCK_LEGACY_SERIAL}_solar_generation_total",
        config_entry=mock_legacy_config_entry,
    )
    # The inverter reads 33691 kWh, within a torn read's dip of this.
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entry.entity_id, "33700.0"),
                {"native_value": 33700.0, "native_unit_of_measurement": "kWh"},
            )
        ],
    )
    with _patch_legacy_unit(mock_legacy_connection):
        await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entry.entity_id).state == "33700.0"


async def test_legacy_silent_link_is_reconnected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_legacy_integration: MockConfigEntry,
    mock_legacy_connection: MockModbusConnection,
) -> None:
    """Test three silent polls in a row drop an older inverter's link."""
    unit = mock_legacy_connection.for_unit(1)
    unit.fail_requests(ModbusTimeoutError("silent"))

    connected = []
    for _ in range(3):
        freezer.tick(timedelta(seconds=SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        connected.append(unit.connected)

    assert connected == [True, True, False]


@pytest.mark.parametrize(
    ("identifier", "removable"),
    [
        pytest.param(MOCK_LEGACY_SERIAL, False, id="inverter"),
        pytest.param(f"{MOCK_LEGACY_SERIAL}_pv_string_1", False, id="pv_string"),
        pytest.param(f"{MOCK_LEGACY_SERIAL}_battery_1", True, id="other"),
    ],
)
async def test_legacy_devices_removal(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_legacy_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    identifier: str,
    removable: bool,
) -> None:
    """Test an older inverter keeps itself and its strings, not other devices."""
    assert await async_setup_component(hass, "config", {})
    device = device_registry.async_get_or_create(
        config_entry_id=init_legacy_integration.entry_id,
        identifiers={(DOMAIN, identifier)},
    )
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)

    assert response["success"] is removable
