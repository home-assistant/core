"""Tests for the Bambu Lab binary sensor platform."""

from dataclasses import replace
from unittest.mock import MagicMock, patch

from aiobambulab import PrinterFeature
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import push_update, setup_integration

DOOR = "binary_sensor.x1_carbon_door"
TOP_COVER = "binary_sensor.x1_carbon_top_cover"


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
