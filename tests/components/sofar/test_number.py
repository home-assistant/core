"""Tests for the Sofar number platform."""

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

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.sofar.const import DOMAIN, PACKS_SCAN_INTERVAL
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import (
    MOCK_ENTRY_DATA,
    MOCK_HYBRID_MODEL,
    MOCK_HYBRID_SERIAL,
    answer_self_use_saves,
    seed_hybrid_inverter,
)


async def _setup_hybrid(
    hass: HomeAssistant,
) -> tuple[MockConfigEntry, MockModbusConnection]:
    """Set up a hybrid inverter with only the number platform loaded."""
    connection = MockModbusConnection()
    seed_hybrid_inverter(connection.for_unit(1))
    answer_self_use_saves(connection.for_unit(1))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_HYBRID_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_HYBRID_MODEL,
    )
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.sofar.PLATFORMS", [Platform.NUMBER]),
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
    """Test the number entities a hybrid inverter serves after a poll."""
    entry, connection = await _setup_hybrid(hass)
    connection.for_unit(1).holding[0x112C] = 80
    freezer.tick(timedelta(seconds=PACKS_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_battery_priority_cutoff(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a new cut-off is saved into rule 8, flags untouched."""
    _, connection = await _setup_hybrid(hass)
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_priority_cutoff_soc"
    )
    assert entity_id is not None

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 75},
        blocking=True,
    )
    unit = connection.for_unit(1)
    assert unit.holding[0x112C] == 75
    assert unit.holding[0x112B] == 0b10
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == "75"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_battery_priority_cutoff_modbus_error(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a failed write raises a translated error."""
    _, connection = await _setup_hybrid(hass)
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, DOMAIN, f"{MOCK_HYBRID_SERIAL}_battery_priority_cutoff_soc"
    )
    assert entity_id is not None
    connection.for_unit(1).fail_write(0x112C, ModbusError("busy"))

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 75},
            blocking=True,
        )
    assert exc_info.value.translation_key == "write_failed"
