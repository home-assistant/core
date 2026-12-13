"""Tests for the Sofar switch platform."""

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from modbus_connection import ModbusError
from modbus_connection.mock import MockModbusConnection
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.sofar.const import DOMAIN, PACKS_SCAN_INTERVAL
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import (
    MOCK_ENTRY_DATA,
    MOCK_HYBRID_MODEL,
    MOCK_HYBRID_SERIAL,
    MOCK_MODEL,
    MOCK_SERIAL,
    answer_self_use_saves,
    seed_hybrid_inverter,
    seed_pv_inverter,
)


async def _setup_pv(
    hass: HomeAssistant, *, remote_on: bool = False
) -> tuple[MockConfigEntry, MockModbusConnection]:
    """Set up a PV-only inverter with only the switch platform loaded."""
    connection = MockModbusConnection()
    seed_pv_inverter(connection.for_unit(1))
    if remote_on:
        connection.for_unit(1).holding[0x1104] = 1
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MOCK_SERIAL, data=MOCK_ENTRY_DATA, title=MOCK_MODEL
    )
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.sofar.PLATFORMS", [Platform.SWITCH]),
        patch(
            "homeassistant.components.sofar.async_get_unit",
            side_effect=lambda hass, entry, params, unit_id: connection.for_unit(
                unit_id
            ),
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    return entry, connection


async def _setup_hybrid(
    hass: HomeAssistant, *, rule: int = 8
) -> tuple[MockConfigEntry, MockModbusConnection]:
    """Set up a hybrid with ``rule`` in the time-of-use rule view."""
    connection = MockModbusConnection()
    unit = connection.for_unit(1)
    seed_hybrid_inverter(unit)
    unit.holding[0x1120] = rule
    answer_self_use_saves(unit)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.sofar.PLATFORMS", [Platform.SWITCH]),
        patch(
            "homeassistant.components.sofar.async_get_unit",
            side_effect=lambda hass, entry, params, unit_id: connection.for_unit(
                unit_id
            ),
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    return entry, connection


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_hybrid_entities(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the switch entities a hybrid inverter serves after a poll."""
    entry, connection = await _setup_hybrid(hass)
    connection.for_unit(1).holding[0x112B] = 0b01
    freezer.tick(timedelta(seconds=PACKS_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_pv_entities(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the switch entities a PV-only inverter serves after a poll."""
    entry, connection = await _setup_pv(hass)
    connection.for_unit(1).holding[0x1104] = 1  # remote switch on
    freezer.tick(timedelta(seconds=PACKS_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.parametrize(
    ("remote_on", "service", "initial", "final"),
    [
        pytest.param(False, SwitchService.TURN_ON, STATE_OFF, STATE_ON, id="turn_on"),
        pytest.param(True, SwitchService.TURN_OFF, STATE_ON, STATE_OFF, id="turn_off"),
    ],
)
async def test_remote_switch_toggle(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    remote_on: bool,
    service: str,
    initial: str,
    final: str,
) -> None:
    """Test toggling the remote switch writes the register."""
    await _setup_pv(hass, remote_on=remote_on)
    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_remote_switch_on_off"
    )
    assert entity_id is not None
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == initial

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == final


async def test_turn_on_modbus_error(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a write failure propagates as-is."""
    _, connection = await _setup_pv(hass)
    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_remote_switch_on_off"
    )
    assert entity_id is not None
    connection.for_unit(1).fail_write(0x1104, ModbusError("busy"))

    with pytest.raises(ModbusError, match="busy"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("key", "service", "flags", "expected"),
    [
        pytest.param(
            "grid_charging",
            SwitchService.TURN_ON,
            0b11,
            STATE_ON,
            id="grid_charging_on",
        ),
        pytest.param(
            "battery_priority",
            SwitchService.TURN_OFF,
            0b00,
            STATE_OFF,
            id="priority_off",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_self_use_switch_writes_its_bit(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    key: str,
    service: str,
    flags: int,
    expected: str,
) -> None:
    """Test a self-use switch saves rule 8 with only its own bit changed."""
    _, connection = await _setup_hybrid(hass)
    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_{key}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id}, blocking=True
    )
    unit = connection.for_unit(1)
    assert unit.holding[0x112B] == flags
    assert unit.holding[0x112C] == 70
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_self_use_switches_are_unknown_under_another_rule(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test SofarCloud leaving another rule selected hides the settings."""
    await _setup_hybrid(hass, rule=4)
    for key in ("grid_charging", "battery_priority"):
        entity_id = entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_{key}"
        )
        assert entity_id is not None
        assert (state := hass.states.get(entity_id)) is not None
        assert state.state == STATE_UNKNOWN, key


async def test_only_battery_priority_is_enabled_by_default(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test battery priority shows unasked, since it can hold the battery."""
    await _setup_hybrid(hass)
    for key, disabled_by in (
        ("battery_priority", None),
        ("grid_charging", er.RegistryEntryDisabler.INTEGRATION),
    ):
        entity_id = entity_registry.async_get_entity_id(
            SWITCH_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_{key}"
        )
        assert entity_id is not None
        assert (registry_entry := entity_registry.async_get(entity_id)) is not None
        assert registry_entry.disabled_by is disabled_by, key
