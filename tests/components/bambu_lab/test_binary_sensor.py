"""Tests for the Bambu Lab binary sensor platform."""

from dataclasses import replace
from unittest.mock import MagicMock, patch

from aiobambulab import AmsFeature, ExtruderPosition, PrinterFeature, TrayState
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import push_update, setup_integration

DOOR = "binary_sensor.x1_carbon_door"
TOP_COVER = "binary_sensor.x1_carbon_top_cover"
AMS_DRYING = "binary_sensor.ams_a_drying"
AMS_HT_DRYING = "binary_sensor.ht_a_drying"
EXTERNAL_SPOOL_LOADED = "binary_sensor.x1_carbon_external_spool_loaded"
AMS_SLOT_1_LOADED = "binary_sensor.ams_a_slot_1_loaded"
AMS_SLOT_2_LOADED = "binary_sensor.ams_a_slot_2_loaded"
AMS_HT_SLOT_LOADED = "binary_sensor.ht_a_slot_loaded"


@pytest.fixture
def mock_door_and_top_cover(mock_bambu_lab_client: MagicMock) -> MagicMock:
    """Return the client of a printer with a closed door and top cover."""
    mock_bambu_lab_client.features = (
        PrinterFeature.DOOR_SENSOR | PrinterFeature.TOP_COVER_SENSOR
    )
    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state, door_open=False, top_cover_open=False
    )
    return mock_bambu_lab_client


@pytest.mark.usefixtures("mock_door_and_top_cover")
async def test_binary_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the binary sensors of a printer."""
    with patch(
        "homeassistant.components.bambu_lab._PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("features", "entity_ids"),
    [
        pytest.param(PrinterFeature.CAMERA_IMAGES, set(), id="none"),
        pytest.param(PrinterFeature.DOOR_SENSOR, {DOOR}, id="door"),
        pytest.param(
            PrinterFeature.DOOR_SENSOR | PrinterFeature.TOP_COVER_SENSOR,
            {DOOR, TOP_COVER},
            id="door_and_top_cover",
        ),
    ],
)
async def test_sensors_of_the_printer(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    features: PrinterFeature,
    entity_ids: set[str],
) -> None:
    """Test a printer only has the binary sensors of its own sensors."""
    mock_bambu_lab_client.features = features

    await setup_integration(hass, mock_config_entry)

    assert set(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == entity_ids


@pytest.mark.parametrize(
    ("entity_id", "field"),
    [
        pytest.param(DOOR, "door_open", id="door"),
        pytest.param(TOP_COVER, "top_cover_open", id="top_cover"),
    ],
)
async def test_update(
    hass: HomeAssistant,
    mock_door_and_top_cover: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    field: str,
) -> None:
    """Test a binary sensor follows the printer."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_OFF

    mock_door_and_top_cover.state = replace(
        mock_door_and_top_cover.state, **{field: True}
    )
    push_update(mock_door_and_top_cover)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_ON


@pytest.mark.usefixtures("mock_bambu_lab_client")
async def test_unknown(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """Test the door is unknown while the printer has not told about it."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(DOOR)) is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_ams")
async def test_ams_binary_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the binary sensors of a printer with AMS units."""
    with patch(
        "homeassistant.components.bambu_lab._PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_ams_without_drying(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test only an AMS that dries its filament gets a binary sensor for it."""
    mock_ams.ams_features.side_effect = {
        0: AmsFeature.HUMIDITY,
        128: AmsFeature.DRYING,
    }.get

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AMS_DRYING) is None
    assert hass.states.get(AMS_HT_DRYING) is not None


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [
        pytest.param(45, STATE_ON, id="drying"),
        pytest.param(0, STATE_OFF, id="not_drying"),
        pytest.param(None, STATE_UNKNOWN, id="not_reported"),
    ],
)
async def test_ams_drying_update(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
    minutes: int | None,
    expected: str,
) -> None:
    """Test the drying binary sensor of an AMS follows the printer."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(AMS_DRYING)) is not None
    assert state.state == STATE_OFF
    assert (state := hass.states.get(AMS_HT_DRYING)) is not None
    assert state.state == STATE_ON

    ams = mock_ams.state.ams
    mock_ams.state = replace(
        mock_ams.state,
        ams={**ams, 0: replace(ams[0], drying_remaining_minutes=minutes)},
    )
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (state := hass.states.get(AMS_DRYING)) is not None
    assert state.state == expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_external_spool")
async def test_external_spool_binary_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the binary sensors of a printer with an external spool."""
    with patch(
        "homeassistant.components.bambu_lab._PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_external_spool_loaded_update(
    hass: HomeAssistant,
    mock_external_spool: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the external spool tells whether its filament is loaded."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(EXTERNAL_SPOOL_LOADED)) is not None
    assert state.state == STATE_OFF

    spools = mock_external_spool.state.external_spools
    spool = replace(spools[ExtruderPosition.RIGHT], state=TrayState.LOADED)
    mock_external_spool.state = replace(
        mock_external_spool.state, external_spools={ExtruderPosition.RIGHT: spool}
    )
    push_update(mock_external_spool)
    await hass.async_block_till_done()

    assert (state := hass.states.get(EXTERNAL_SPOOL_LOADED)) is not None
    assert state.state == STATE_ON

    mock_external_spool.state = replace(mock_external_spool.state, external_spools={})
    push_update(mock_external_spool)
    await hass.async_block_till_done()

    assert (state := hass.states.get(EXTERNAL_SPOOL_LOADED)) is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("loaded", "slot_1", "slot_2"),
    [
        pytest.param(1, STATE_OFF, STATE_ON, id="another_slot"),
        pytest.param(None, STATE_OFF, STATE_OFF, id="no_slot"),
    ],
)
async def test_ams_slot_loaded_update(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
    loaded: int | None,
    slot_1: str,
    slot_2: str,
) -> None:
    """Test each slot of an AMS tells whether its filament is loaded."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(AMS_SLOT_1_LOADED)) is not None
    assert state.state == STATE_ON
    assert (state := hass.states.get(AMS_SLOT_2_LOADED)) is not None
    assert state.state == STATE_OFF
    assert (state := hass.states.get(AMS_HT_SLOT_LOADED)) is not None
    assert state.state == STATE_OFF

    ams = mock_ams.state.ams
    trays = {
        tray_id: replace(
            tray, state=TrayState.LOADED if tray_id == loaded else TrayState.READY
        )
        for tray_id, tray in ams[0].trays.items()
    }
    mock_ams.state = replace(
        mock_ams.state, ams={**ams, 0: replace(ams[0], trays=trays)}
    )
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (state := hass.states.get(AMS_SLOT_1_LOADED)) is not None
    assert state.state == slot_1
    assert (state := hass.states.get(AMS_SLOT_2_LOADED)) is not None
    assert state.state == slot_2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ams_unknown_model_without_slot_loaded(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the slots of an AMS of an unknown model do not tell if they are loaded."""
    ams = mock_ams.state.ams
    mock_ams.state = replace(
        mock_ams.state, ams={**ams, 0: replace(ams[0], model=None)}
    )

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AMS_SLOT_1_LOADED) is None
    assert hass.states.get(AMS_HT_SLOT_LOADED) is not None
