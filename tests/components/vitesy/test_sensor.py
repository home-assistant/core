"""Test the Vitesy sensor platform."""

from typing import Any
from unittest.mock import AsyncMock, patch

from aiovitesy.api import VitesyDevice, VitesyReading
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.vitesy.coordinator import UPDATE_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import DEVICE_ID, NATEDE_DEVICE_ID

AIR_QUALITY_SCORE = "sensor.kitchen_shelfy_air_quality_score"
FAN_SPEED = "sensor.kitchen_shelfy_fan_speed"
FILTER_CHANGE_DUE = "sensor.kitchen_shelfy_filter_change_due"
FRIDGE_TEMPERATURE = "sensor.kitchen_shelfy_fridge_temperature"
LAST_UPDATE = "sensor.kitchen_shelfy_last_update"
POWER_LEVEL = "sensor.kitchen_shelfy_power_level"
NATEDE_TEMPERATURE = "sensor.living_room_natede_temperature"
NATEDE_VOC = "sensor.living_room_natede_volatile_organic_compounds_parts"
NATEDE_VOC_INDEX = "sensor.living_room_natede_volatile_organic_compounds_index"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_vitesy_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.vitesy.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_sensor_unavailable_when_device_disconnected(
    hass: HomeAssistant,
    mock_vitesy_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_devices: dict[str, VitesyDevice],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors go unavailable when the device reports as disconnected."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AIR_QUALITY_SCORE).state == "49.0458333333333"

    mock_devices[DEVICE_ID].connected = False
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(AIR_QUALITY_SCORE).state == STATE_UNAVAILABLE


async def test_air_quality_score_without_value(
    hass: HomeAssistant,
    mock_vitesy_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_devices: dict[str, VitesyDevice],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the score sensor reports unknown when the measurement drops it."""
    await setup_integration(hass, mock_config_entry)

    mock_devices[DEVICE_ID].measurement = {
        **mock_devices[DEVICE_ID].measurement,
        "score": None,
    }
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(AIR_QUALITY_SCORE).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("attribute", "update", "entity_id", "warning"),
    [
        pytest.param(
            "measurement",
            {"sensors_data": [{"id": "TMP01-SY", "value": {"avg": "n/a"}}]},
            FRIDGE_TEMPERATURE,
            "Ignoring non-numeric value for reading TMP01-SY on Kitchen Shelfy: 'n/a'",
            id="reading_non_numeric_avg",
        ),
        pytest.param(
            "measurement",
            {"sensors_data": [{"id": "TMP01-SY", "value": "n/a"}]},
            FRIDGE_TEMPERATURE,
            "Ignoring non-numeric value for reading TMP01-SY on Kitchen Shelfy: 'n/a'",
            id="reading_non_numeric_scalar",
        ),
        pytest.param(
            "maintenance",
            {"filter": {"due_date": "not-a-date"}},
            FILTER_CHANGE_DUE,
            "Ignoring unparsable filter due date for Kitchen Shelfy: not-a-date",
            id="due_date_unparsable",
        ),
        pytest.param(
            "measurement",
            {"timestamp": "not-a-date"},
            LAST_UPDATE,
            "Ignoring unparsable measurement timestamp for Kitchen Shelfy: not-a-date",
            id="measurement_timestamp_unparsable",
        ),
        pytest.param(
            "programs",
            {"eco-s1": {"metadata": {"fan": "TURBO", "power": "HIGH"}}},
            FAN_SPEED,
            "Ignoring unknown program fan level for Kitchen Shelfy: turbo",
            id="program_level_unknown",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_unknown_on_invalid_value(
    hass: HomeAssistant,
    mock_vitesy_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_devices: dict[str, VitesyDevice],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    attribute: str,
    update: dict[str, Any],
    entity_id: str,
    warning: str,
) -> None:
    """Test a sensor reports unknown and warns when its value turns invalid."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(entity_id).state != STATE_UNKNOWN

    device = mock_devices[DEVICE_ID]
    setattr(device, attribute, {**getattr(device, attribute), **update})
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_UNKNOWN
    assert warning in caplog.text


@pytest.mark.parametrize(
    ("program_id", "fan_speed", "power_level"),
    [
        pytest.param("performance-s1", "high", "low", id="other_program"),
        pytest.param("unknown-s1", STATE_UNKNOWN, STATE_UNKNOWN, id="unknown_program"),
    ],
)
async def test_program_levels_follow_active_program(
    hass: HomeAssistant,
    mock_vitesy_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_devices: dict[str, VitesyDevice],
    freezer: FrozenDateTimeFactory,
    program_id: str,
    fan_speed: str,
    power_level: str,
) -> None:
    """Test fan speed and power level follow the device's active program."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(FAN_SPEED).state == "mid"
    assert hass.states.get(POWER_LEVEL).state == "high"

    mock_devices[DEVICE_ID].program_id = program_id
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(FAN_SPEED).state == fan_speed
    assert hass.states.get(POWER_LEVEL).state == power_level


async def test_sensors_absent_from_measurement_are_not_created(
    hass: HomeAssistant,
    mock_vitesy_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_devices: dict[str, VitesyDevice],
) -> None:
    """Test only the readings the device actually reports become entities."""
    device = mock_devices[DEVICE_ID]
    device.measurement = {"score": 0.5}
    device.maintenance = {}
    device.programs = {"eco-s1": {"id": "eco-s1"}}

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AIR_QUALITY_SCORE) is not None
    for absent in (
        "battery",
        "fridge_temperature",
        "door_openings",
        "door_open_duration",
        "filter_change_due",
        "fridge_cleaning_due",
        "fan_speed",
        "power_level",
        "last_update",
    ):
        assert hass.states.get(f"sensor.kitchen_shelfy_{absent}") is None


async def test_reading_sensor_follows_reported_value(
    hass: HomeAssistant,
    mock_vitesy_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_devices: dict[str, VitesyDevice],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a reading sensor follows its value and reports unknown without one."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(NATEDE_TEMPERATURE).state == "21.25"

    mock_devices[NATEDE_DEVICE_ID].readings["tmp"].value = None
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(NATEDE_TEMPERATURE).state == STATE_UNKNOWN


async def test_last_update_disabled_by_default(
    hass: HomeAssistant,
    mock_vitesy_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the last update sensor is disabled by default."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(LAST_UPDATE) is None
    entry = entity_registry.async_get(LAST_UPDATE)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.parametrize(
    ("reading", "entity_id", "absent_entity_id", "state", "unit"),
    [
        pytest.param(
            VitesyReading("SN02VD-N2", "voc", "ppm", 0.8),
            NATEDE_VOC,
            NATEDE_VOC_INDEX,
            "0.8",
            "ppm",
            id="concentration",
        ),
        pytest.param(
            VitesyReading("TGS2602VA-N0", "voc", "", 1.0),
            NATEDE_VOC_INDEX,
            NATEDE_VOC,
            "1.0",
            None,
            id="unitless_index",
        ),
    ],
)
async def test_voc_sensor_follows_reading_unit(
    hass: HomeAssistant,
    mock_vitesy_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_devices: dict[str, VitesyDevice],
    reading: VitesyReading,
    entity_id: str,
    absent_entity_id: str,
    state: str,
    unit: str | None,
) -> None:
    """Test a unitless VOC reading becomes an index sensor instead of ppm."""
    mock_devices[NATEDE_DEVICE_ID].readings["voc"] = reading

    await setup_integration(hass, mock_config_entry)

    assert (voc := hass.states.get(entity_id)) is not None
    assert voc.state == state
    assert voc.attributes.get("unit_of_measurement") == unit
    assert hass.states.get(absent_entity_id) is None
