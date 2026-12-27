"""Test init of Brother integration."""

import logging
from typing import Any
from unittest.mock import AsyncMock

from brother import SnmpError, UnsupportedModelError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.brother.const import (
    CONF_COMMUNITY,
    DOMAIN,
    SECTION_ADVANCED_SETTINGS,
    UPDATE_INTERVAL,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TYPE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import init_integration


async def test_async_setup_entry(
    hass: HomeAssistant,
    mock_brother_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a successful setup entry."""
    await init_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_config_not_ready(
    hass: HomeAssistant,
    mock_brother_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test for setup failure if connection to broker is missing."""
    mock_brother_client.async_update.side_effect = ConnectionError

    await init_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize("exc", [(SnmpError("SNMP Error")), (ConnectionError)])
async def test_error_on_init(
    hass: HomeAssistant,
    exc: Exception,
    mock_config_entry: MockConfigEntry,
    mock_brother: AsyncMock,
    mock_brother_client: AsyncMock,
) -> None:
    """Test for error on init."""
    mock_brother.create.side_effect = exc

    await init_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    ("exc", "level"),
    [
        (ConnectionError, logging.INFO),
        (TimeoutError, logging.INFO),
        (SnmpError("SNMP Error"), logging.ERROR),
        (UnsupportedModelError("error"), logging.ERROR),
    ],
)
async def test_update_failure_log_level(
    hass: HomeAssistant,
    exc: Exception,
    level: int,
    mock_brother_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unreachable printer is logged at info level, not as an error."""
    await init_integration(hass, mock_config_entry)

    mock_brother_client.async_update.side_effect = exc
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        record.levelno
        for record in caplog.records
        if record.name.startswith("homeassistant.components.brother")
        and record.levelno > logging.DEBUG
    ] == [level]


async def test_unload_entry(
    hass: HomeAssistant,
    mock_brother_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test successful unload of entry."""
    await init_integration(hass, mock_config_entry)

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


@pytest.mark.parametrize(
    ("minor_version", "data"),
    [
        pytest.param(1, {CONF_HOST: "localhost", CONF_TYPE: "laser"}, id="1.1"),
        pytest.param(
            2,
            {
                CONF_HOST: "localhost",
                CONF_TYPE: "laser",
                SECTION_ADVANCED_SETTINGS: {CONF_PORT: 161, CONF_COMMUNITY: "public"},
            },
            id="1.2",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_migrate_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    minor_version: int,
    data: dict[str, Any],
) -> None:
    """Test entry migration to minor_version=3."""

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="HL-L2340DW 0123456789",
        unique_id="0123456789",
        data=data,
        minor_version=minor_version,
    )
    config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "0123456789_b/w_counter",
        suggested_object_id="hl_l2340dw_b_w_counter",
        config_entry=config_entry,
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.minor_version == 3
    assert config_entry.data[SECTION_ADVANCED_SETTINGS][CONF_PORT] == 161
    assert config_entry.data[SECTION_ADVANCED_SETTINGS][CONF_COMMUNITY] == "public"
    entry = entity_registry.async_get("sensor.hl_l2340dw_b_w_counter")
    assert entry
    assert entry.unique_id == "0123456789_bw_counter"


@pytest.mark.usefixtures("mock_brother_client")
async def test_interrupted_migration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Recover when version 1.3 was saved before the registry rename."""
    mock_config_entry.add_to_hass(hass)
    legacy = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "0123456789_b/w_counter",
        suggested_object_id="study_counter",
        config_entry=mock_config_entry,
    )
    entity_registry.async_update_entity(legacy.entity_id, name="Study pages")

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    counter = entity_registry.async_get(legacy.entity_id)
    assert counter
    assert counter.id == legacy.id
    assert counter.unique_id == "0123456789_bw_counter"
    assert counter.name == "Study pages"
    assert hass.states.get(legacy.entity_id)


@pytest.mark.usefixtures("mock_brother_client")
async def test_both_counter_ids_registered(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Leave both entries intact if the new unique ID is already in use."""
    mock_config_entry.add_to_hass(hass)
    legacy = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "0123456789_b/w_counter",
        config_entry=mock_config_entry,
    )
    current = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "0123456789_bw_counter",
        config_entry=mock_config_entry,
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(legacy.entity_id) == legacy
    assert hass.states.get(current.entity_id)


async def test_serial_mismatch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_brother: AsyncMock,
    mock_brother_client: AsyncMock,
) -> None:
    """Test if the serial number matches on init."""
    mock_brother_client.serial = "DIFFERENT_SERIAL"

    await init_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
