"""Tests for the Bambu Lab sensor platform."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, patch

from aiobambulab import AmsFeature, Extruder, ExtruderPosition, Filament, PrintState
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import push_update, setup_integration

PRINT_STATUS = "sensor.x1_carbon_print_status"
PRINT_FINISH = "sensor.x1_carbon_print_finish"
AMS_HUMIDITY = "sensor.ams_a_humidity"
AMS_TEMPERATURE = "sensor.ams_a_temperature"
AMS_HT_HUMIDITY = "sensor.ht_a_humidity"
AMS_HT_TEMPERATURE = "sensor.ht_a_temperature"
AMS_SLOT_1 = "sensor.ams_a_slot_1"
AMS_SLOT_1_REMAINING = "sensor.ams_a_slot_1_remaining"
AMS_HT_SLOT = "sensor.ht_a_slot"


@pytest.mark.freeze_time("2026-11-15 12:00:00+00:00")
@pytest.mark.usefixtures("mock_bambu_lab_client")
async def test_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors of a printer."""
    with patch("homeassistant.components.bambu_lab._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_no_chamber_temperature(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a printer without chamber sensor has no sensor for it."""
    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state, chamber_temperature=None
    )

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.x1_carbon_bed_temperature") is not None
    assert hass.states.get("sensor.x1_carbon_chamber_temperature") is None


@pytest.fixture
def mock_two_extruders(mock_bambu_lab_client: MagicMock) -> MagicMock:
    """Return the client of a printer with two extruders, the right one printing."""
    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state,
        extruders={
            ExtruderPosition.LEFT: Extruder(
                position=ExtruderPosition.LEFT, temperature=38
            ),
            ExtruderPosition.RIGHT: Extruder(
                position=ExtruderPosition.RIGHT, temperature=220, active=True
            ),
        },
    )
    return mock_bambu_lab_client


@pytest.mark.freeze_time("2026-11-15 12:00:00+00:00")
@pytest.mark.usefixtures("mock_two_extruders")
async def test_two_extruders(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a printer with two extruders has the sensors of each nozzle."""
    with patch("homeassistant.components.bambu_lab._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_switching_nozzle(
    hass: HomeAssistant,
    mock_two_extruders: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test no nozzle is active while the printer switches between them."""
    await setup_integration(hass, mock_config_entry)

    mock_two_extruders.state = replace(
        mock_two_extruders.state,
        extruders={
            position: replace(extruder, active=False)
            for position, extruder in mock_two_extruders.state.extruders.items()
        },
    )
    push_update(mock_two_extruders)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.x1_carbon_active_nozzle").state == STATE_UNKNOWN


async def test_no_extruders(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a printer that reports no extruders has no nozzle temperature."""
    mock_bambu_lab_client.state = replace(mock_bambu_lab_client.state, extruders={})

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.x1_carbon_bed_temperature") is not None
    assert hass.states.get("sensor.x1_carbon_nozzle_temperature") is None


async def test_update(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors follow what the printer pushes."""
    await setup_integration(hass, mock_config_entry)

    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state,
        print_state=PrintState.PAUSED,
        progress=43,
    )
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert hass.states.get(PRINT_STATUS).state == "paused"
    assert hass.states.get("sensor.x1_carbon_print_progress").state == "43"


async def test_print_finish(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the moment the print finishes only moves when the estimate changes."""
    freezer.move_to("2026-11-15 12:00:00+00:00")
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(PRINT_FINISH).state == "2026-11-15T13:13:00+00:00"

    # The printer rounds to minutes, and its clock is not ours.
    freezer.tick(timedelta(seconds=90))
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert hass.states.get(PRINT_FINISH).state == "2026-11-15T13:13:00+00:00"

    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state, remaining_minutes=80
    )
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert hass.states.get(PRINT_FINISH).state == "2026-11-15T13:21:30+00:00"


async def test_print_finish_of_next_print(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new print does not report the moment the previous one finished."""
    freezer.move_to("2026-11-15 12:00:00+00:00")
    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state, remaining_minutes=1
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(PRINT_FINISH).state == "2026-11-15T12:01:00+00:00"

    printing = mock_bambu_lab_client.state
    mock_bambu_lab_client.state = replace(
        printing, print_state=PrintState.FINISHED, remaining_minutes=0
    )
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert hass.states.get(PRINT_FINISH).state == STATE_UNKNOWN

    # A minute later a print of one minute starts: within the ignored variance
    # of the previous estimate.
    freezer.tick(timedelta(seconds=90))
    mock_bambu_lab_client.state = printing
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert hass.states.get(PRINT_FINISH).state == "2026-11-15T12:02:30+00:00"


@pytest.mark.parametrize(
    "changes",
    [
        {"remaining_minutes": None},
        {"print_state": PrintState.FINISHED, "remaining_minutes": 0},
        {"print_state": PrintState.IDLE},
    ],
    ids=["no_estimate", "finished", "idle"],
)
async def test_print_finish_unknown(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    changes: dict[str, PrintState | int | None],
) -> None:
    """Test there is no moment the print finishes without a print in progress."""
    await setup_integration(hass, mock_config_entry)

    mock_bambu_lab_client.state = replace(mock_bambu_lab_client.state, **changes)
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert hass.states.get(PRINT_FINISH).state == STATE_UNKNOWN


async def test_unavailable(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors are unavailable while the printer is not connected."""
    await setup_integration(hass, mock_config_entry)

    mock_bambu_lab_client.available = False
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert hass.states.get(PRINT_STATUS).state == STATE_UNAVAILABLE

    mock_bambu_lab_client.available = True
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert hass.states.get(PRINT_STATUS).state == "printing"


@pytest.mark.freeze_time("2026-11-15 12:00:00+00:00")
@pytest.mark.usefixtures("mock_ams")
async def test_ams_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors of a printer with AMS units."""
    with patch("homeassistant.components.bambu_lab._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_ams_without_sensors(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an AMS only gets the sensors of what it measures."""
    mock_ams.ams_features.side_effect = {
        0: AmsFeature.TEMPERATURE,
        128: AmsFeature.HUMIDITY,
    }.__getitem__

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AMS_HUMIDITY) is None
    assert hass.states.get(AMS_TEMPERATURE) is not None
    assert hass.states.get(AMS_HT_HUMIDITY) is not None
    assert hass.states.get(AMS_HT_TEMPERATURE) is None


async def test_ams_update(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors of an AMS follow the printer."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(AMS_HUMIDITY)) is not None
    assert state.state == "17"

    ams = mock_ams.state.ams
    mock_ams.state = replace(
        mock_ams.state, ams={**ams, 0: replace(ams[0], humidity=21)}
    )
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (state := hass.states.get(AMS_HUMIDITY)) is not None
    assert state.state == "21"


async def test_ams_removed(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors of an AMS are unavailable once the printer no longer has it."""
    await setup_integration(hass, mock_config_entry)

    mock_ams.state = replace(mock_ams.state, ams={128: mock_ams.state.ams[128]})
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (state := hass.states.get(AMS_HUMIDITY)) is not None
    assert state.state == STATE_UNAVAILABLE
    assert (state := hass.states.get(AMS_HT_HUMIDITY)) is not None
    assert state.state == "15"


async def test_ams_unknown_model(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an AMS of an unknown model has no sensors."""
    ams = mock_ams.state.ams
    mock_ams.state = replace(
        mock_ams.state, ams={**ams, 0: replace(ams[0], model=None)}
    )

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AMS_SLOT_1) is None
    assert hass.states.get(AMS_HUMIDITY) is None
    assert hass.states.get(AMS_HT_SLOT) is not None


@pytest.mark.parametrize(
    (
        "filament",
        "expected_state",
        "expected_type",
        "expected_color",
        "expected_remaining",
    ),
    [
        pytest.param(None, "empty", None, None, STATE_UNKNOWN, id="empty"),
        pytest.param(
            Filament(type="ABS", name="ABS-GF", color="161616FF", remaining=12),
            "ABS-GF",
            "ABS",
            "#161616FF",
            "12",
            id="other_filament",
        ),
    ],
)
async def test_ams_slot_update(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
    filament: Filament | None,
    expected_state: str,
    expected_type: str | None,
    expected_color: str | None,
    expected_remaining: str,
) -> None:
    """Test the sensors of a slot follow the printer."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(AMS_SLOT_1)) is not None
    assert state.state == "PLA Basic"

    ams = mock_ams.state.ams
    trays = {**ams[0].trays, 0: replace(ams[0].trays[0], filament=filament)}
    mock_ams.state = replace(
        mock_ams.state, ams={**ams, 0: replace(ams[0], trays=trays)}
    )
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (state := hass.states.get(AMS_SLOT_1)) is not None
    assert state.state == expected_state
    assert state.attributes["type"] == expected_type
    assert state.attributes["color"] == expected_color
    assert (state := hass.states.get(AMS_SLOT_1_REMAINING)) is not None
    assert state.state == expected_remaining


async def test_ams_slot_removed(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors of a slot are unavailable once the AMS no longer has it."""
    await setup_integration(hass, mock_config_entry)

    ams = mock_ams.state.ams
    mock_ams.state = replace(
        mock_ams.state, ams={**ams, 128: replace(ams[128], trays={})}
    )
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (state := hass.states.get(AMS_HT_SLOT)) is not None
    assert state.state == STATE_UNAVAILABLE
    assert (state := hass.states.get(AMS_HT_HUMIDITY)) is not None
    assert state.state == "15"
