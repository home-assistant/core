"""Tests for the Bambu Lab sensor platform."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, patch

from aiobambulab import (
    AmsFeature,
    AmsTray,
    ExternalSpool,
    Extruder,
    ExtruderPosition,
    Filament,
    FilamentSource,
    Nozzle,
    PrinterFeature,
    PrintStage,
    PrintState,
    RackSlot,
    RackSlotState,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.bambu_lab.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.translation import async_get_translations

from . import push_update, setup_integration

PRINT_STATUS = "sensor.x1_carbon_print_status"
CURRENT_STAGE = "sensor.x1_carbon_current_stage"
PRINT_FINISH = "sensor.x1_carbon_print_finish"
LOADED_FILAMENT = "sensor.x1_carbon_loaded_filament"
LOADED_FILAMENT_TYPE = "sensor.x1_carbon_loaded_filament_type"
LEFT_LOADED_FILAMENT = "sensor.x1_carbon_left_loaded_filament"
RIGHT_LOADED_FILAMENT = "sensor.x1_carbon_right_loaded_filament"
AMS_HUMIDITY = "sensor.ams_a_humidity"
AMS_TEMPERATURE = "sensor.ams_a_temperature"
AMS_HT_HUMIDITY = "sensor.ht_a_humidity"
AMS_HT_TEMPERATURE = "sensor.ht_a_temperature"
AMS_SLOT_1 = "sensor.ams_a_slot_1"
AMS_SLOT_1_REMAINING = "sensor.ams_a_slot_1_remaining"
AMS_HT_SLOT = "sensor.ht_a_slot"
AMS_DRYING_FINISH = "sensor.ams_a_drying_finish"
AMS_HT_DRYING_FINISH = "sensor.ht_a_drying_finish"
EXTERNAL_SPOOL = "sensor.x1_carbon_external_spool"
LEFT_EXTERNAL_SPOOL = "sensor.x1_carbon_left_external_spool"
RIGHT_EXTERNAL_SPOOL = "sensor.x1_carbon_right_external_spool"
MOUNTED_HOTEND = "sensor.x1_carbon_hotend_rack_mounted_hotend"
HOTEND_1 = "sensor.x1_carbon_hotend_rack_hotend_1"
HOTEND_2 = "sensor.x1_carbon_hotend_rack_hotend_2"
HOTEND_1_FILAMENT = "sensor.x1_carbon_hotend_rack_hotend_1_filament"
HOTEND_2_FILAMENT = "sensor.x1_carbon_hotend_rack_hotend_2_filament"
TOOL_RACK_HOTEND_1_FILAMENT = "sensor.x1_carbon_tool_rack_hotend_1_filament"
ACTIVE_TOOL = "sensor.x1_carbon_tool_rack_active_tool"
TOOL_1 = "sensor.x1_carbon_tool_rack_tool_1"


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
                position=ExtruderPosition.LEFT, temperature=38, target_temperature=0
            ),
            ExtruderPosition.RIGHT: Extruder(
                position=ExtruderPosition.RIGHT,
                temperature=218,
                target_temperature=220,
                active=True,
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
    assert hass.states.get("sensor.x1_carbon_nozzle_target_temperature") is None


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
        stage=PrintStage.PAUSED_FILAMENT_RUNOUT,
        progress=43,
    )
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert hass.states.get(PRINT_STATUS).state == "paused"
    assert hass.states.get(CURRENT_STAGE).state == "paused_filament_runout"
    assert hass.states.get("sensor.x1_carbon_print_progress").state == "43"


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        pytest.param(0, "0", id="not_heating"),
        pytest.param(100, "100", id="heating"),
        pytest.param(None, STATE_UNKNOWN, id="not_reported"),
    ],
)
async def test_target_temperatures(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    target: int | None,
    expected: str,
) -> None:
    """Test the target temperatures follow what the printer pushes."""
    await setup_integration(hass, mock_config_entry)

    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state,
        extruders={
            ExtruderPosition.RIGHT: Extruder(
                position=ExtruderPosition.RIGHT, target_temperature=target
            )
        },
        bed_target_temperature=target,
    )
    push_update(mock_bambu_lab_client)
    await hass.async_block_till_done()

    assert (
        hass.states.get("sensor.x1_carbon_nozzle_target_temperature").state == expected
    )
    assert hass.states.get("sensor.x1_carbon_bed_target_temperature").state == expected


async def test_current_stage_unknown(
    hass: HomeAssistant,
    mock_bambu_lab_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the stage is unknown when the printer reports one that is not known."""
    mock_bambu_lab_client.state = replace(mock_bambu_lab_client.state, stage=None)

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(CURRENT_STAGE).state == STATE_UNKNOWN


async def test_current_stage_translations(hass: HomeAssistant) -> None:
    """Test every stage of the library has a name."""
    translations = await async_get_translations(hass, "en", "entity", [DOMAIN])

    assert {
        key.rsplit(".", 1)[1]
        for key in translations
        if key.startswith(f"component.{DOMAIN}.entity.sensor.current_stage.state.")
    } == set(PrintStage)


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
        0: AmsFeature.TEMPERATURE | AmsFeature.DRYING,
        128: AmsFeature.HUMIDITY,
    }.__getitem__

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AMS_HUMIDITY) is None
    assert hass.states.get(AMS_TEMPERATURE) is not None
    assert hass.states.get(AMS_HT_HUMIDITY) is not None
    assert hass.states.get(AMS_HT_TEMPERATURE) is None
    assert hass.states.get(AMS_DRYING_FINISH) is not None
    assert hass.states.get(AMS_HT_DRYING_FINISH) is None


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


async def test_ams_drying_finish(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the moment an AMS finishes drying is only known while it dries."""
    freezer.move_to("2026-11-15 12:00:00+00:00")
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AMS_DRYING_FINISH).state == STATE_UNKNOWN
    assert hass.states.get(AMS_HT_DRYING_FINISH).state == "2026-11-15T13:30:00+00:00"

    # The remaining time is in whole minutes, the moment must not move with it.
    freezer.tick(timedelta(seconds=90))
    ams = mock_ams.state.ams
    mock_ams.state = replace(
        mock_ams.state,
        ams={**ams, 128: replace(ams[128], drying_remaining_minutes=89)},
    )
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert hass.states.get(AMS_HT_DRYING_FINISH).state == "2026-11-15T13:30:00+00:00"

    mock_ams.state = replace(
        mock_ams.state,
        ams={**ams, 128: replace(ams[128], drying_remaining_minutes=0)},
    )
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert hass.states.get(AMS_HT_DRYING_FINISH).state == STATE_UNKNOWN


async def test_ams_unknown_model(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an AMS of an unknown model has no slot sensors."""
    ams = mock_ams.state.ams
    mock_ams.state = replace(
        mock_ams.state, ams={**ams, 0: replace(ams[0], model=None)}
    )

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AMS_SLOT_1) is None
    assert hass.states.get(AMS_HT_SLOT) is not None


@pytest.mark.parametrize(
    (
        "filament",
        "expected_state",
        "expected_color",
        "expected_remaining",
    ),
    [
        pytest.param(None, "empty", None, STATE_UNKNOWN, id="empty"),
        pytest.param(
            Filament(type="ABS", name="ABS-GF", color="161616FF", remaining=12),
            "ABS-GF",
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


PLA_TRAY = AmsTray(
    id=0, filament=Filament(type="PLA", name="PLA Basic", color="00AE42FF")
)
PETG = Filament(type="PETG", name="PETG HF", color="FF6A13FF")


@pytest.mark.parametrize(
    ("source", "expected_state", "expected_color", "expected_type"),
    [
        pytest.param(
            FilamentSource(ams_id=0, tray_id=0),
            "PLA Basic",
            "#00AE42FF",
            "PLA",
            id="ams_slot",
        ),
        pytest.param(
            FilamentSource(external_spool=ExtruderPosition.RIGHT),
            "PETG HF",
            "#FF6A13FF",
            "PETG",
            id="external_spool",
        ),
        pytest.param(
            FilamentSource(ams_id=0, tray_id=1),
            STATE_UNKNOWN,
            None,
            STATE_UNKNOWN,
            id="unknown_spool",
        ),
    ],
)
async def test_loaded_filament(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
    source: FilamentSource,
    expected_state: str,
    expected_color: str | None,
    expected_type: str,
) -> None:
    """Test the loaded filament is the one of the slot or spool it comes from."""
    state = mock_ams.state
    mock_ams.state = replace(
        state,
        ams={**state.ams, 0: replace(state.ams[0], trays={0: PLA_TRAY})},
        external_spools={
            ExtruderPosition.RIGHT: ExternalSpool(
                extruder=ExtruderPosition.RIGHT, filament=PETG
            )
        },
    )
    await setup_integration(hass, mock_config_entry)

    assert (loaded := hass.states.get(LOADED_FILAMENT)) is not None
    assert loaded.state == "none"
    assert loaded.attributes["color"] is None
    assert (loaded_type := hass.states.get(LOADED_FILAMENT_TYPE)) is not None
    assert loaded_type.state == "none"

    extruder = replace(state.extruders[ExtruderPosition.RIGHT], filament_source=source)
    mock_ams.state = replace(
        mock_ams.state, extruders={ExtruderPosition.RIGHT: extruder}
    )
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (loaded := hass.states.get(LOADED_FILAMENT)) is not None
    assert loaded.state == expected_state
    assert loaded.attributes["color"] == expected_color
    assert (loaded_type := hass.states.get(LOADED_FILAMENT_TYPE)) is not None
    assert loaded_type.state == expected_type

    mock_ams.state = replace(
        mock_ams.state,
        extruders={ExtruderPosition.RIGHT: replace(extruder, filament_source=None)},
    )
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (loaded := hass.states.get(LOADED_FILAMENT)) is not None
    assert loaded.state == "none"
    assert (loaded_type := hass.states.get(LOADED_FILAMENT_TYPE)) is not None
    assert loaded_type.state == "none"


async def test_loaded_filament_of_each_extruder(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test each of two extruders has the filament of its own slot or spool."""
    state = mock_ams.state
    mock_ams.state = replace(
        state,
        ams={**state.ams, 0: replace(state.ams[0], trays={0: PLA_TRAY})},
        external_spools={
            ExtruderPosition.LEFT: ExternalSpool(
                extruder=ExtruderPosition.LEFT, filament=PETG
            )
        },
        extruders={
            ExtruderPosition.LEFT: Extruder(
                position=ExtruderPosition.LEFT,
                filament_source=FilamentSource(external_spool=ExtruderPosition.LEFT),
            ),
            ExtruderPosition.RIGHT: Extruder(
                position=ExtruderPosition.RIGHT,
                active=True,
                filament_source=FilamentSource(ams_id=0, tray_id=0),
            ),
        },
    )

    await setup_integration(hass, mock_config_entry)

    assert (loaded := hass.states.get(LEFT_LOADED_FILAMENT)) is not None
    assert loaded.state == "PETG HF"
    assert (loaded := hass.states.get(RIGHT_LOADED_FILAMENT)) is not None
    assert loaded.state == "PLA Basic"


@pytest.fixture
def mock_rack(mock_bambu_lab_client: MagicMock) -> MagicMock:
    """Return the client of a printer with a rack, its first hotend mounted."""
    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state,
        nozzle_rack={
            1: RackSlot(
                number=1,
                state=RackSlotState.MOUNTED,
                nozzle=Nozzle(
                    diameter=0.4,
                    type="HS01",
                    filament=Filament(type="PLA", name="PLA Basic", color="00AE42FF"),
                ),
            ),
            2: RackSlot(
                number=2,
                state=RackSlotState.DOCKED,
                nozzle=Nozzle(diameter=0.6, type="HH05"),
            ),
            3: RackSlot(number=3),
        },
    )
    return mock_bambu_lab_client


@pytest.fixture
def mock_tool_rack(mock_rack: MagicMock) -> MagicMock:
    """Return the client of a printer that changes tools."""
    mock_rack.features |= PrinterFeature.TOOL_CHANGER
    return mock_rack


@pytest.mark.freeze_time("2026-11-15 12:00:00+00:00")
@pytest.mark.usefixtures("mock_rack")
async def test_hotend_rack_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors of a printer with a hotend rack."""
    with patch("homeassistant.components.bambu_lab._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.freeze_time("2026-11-15 12:00:00+00:00")
@pytest.mark.usefixtures("mock_tool_rack")
async def test_tool_rack_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors of a printer that changes tools."""
    with patch("homeassistant.components.bambu_lab._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("features", "name"),
    [
        pytest.param(PrinterFeature(0), "Hotend rack", id="hotend_rack"),
        pytest.param(PrinterFeature.TOOL_CHANGER, "Tool rack", id="tool_rack"),
    ],
)
async def test_rack_device(
    hass: HomeAssistant,
    mock_rack: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    features: PrinterFeature,
    name: str,
) -> None:
    """Test the rack is a child device of the printer, named after what it holds."""
    mock_rack.features |= features

    await setup_integration(hass, mock_config_entry)

    printer = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.unique_id), mock_config_entry.entry_id
    )
    assert printer is not None
    (rack,) = dr.async_entries_for_parent_device(device_registry, printer.id)
    assert rack.name == name


def _swap_hotends(client: MagicMock, *, mount_second: bool) -> None:
    """Put the first hotend back in the rack, and mount the second one if asked."""
    rack = client.state.nozzle_rack
    client.state = replace(
        client.state,
        nozzle_rack={
            **rack,
            1: replace(rack[1], state=RackSlotState.DOCKED),
            2: replace(
                rack[2],
                state=RackSlotState.MOUNTED if mount_second else RackSlotState.DOCKED,
            ),
        },
    )


@pytest.mark.parametrize(
    ("mount_second", "expected"),
    [
        pytest.param(True, "2", id="other_hotend"),
        pytest.param(False, "none", id="no_hotend"),
    ],
)
async def test_mounted_hotend_update(
    hass: HomeAssistant,
    mock_rack: MagicMock,
    mock_config_entry: MockConfigEntry,
    mount_second: bool,
    expected: str,
) -> None:
    """Test the mounted hotend follows the printer, and each slot keeps its hotend."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(MOUNTED_HOTEND)) is not None
    assert state.state == "1"

    _swap_hotends(mock_rack, mount_second=mount_second)
    push_update(mock_rack)
    await hass.async_block_till_done()

    assert (state := hass.states.get(MOUNTED_HOTEND)) is not None
    assert state.state == expected
    assert (state := hass.states.get(HOTEND_1)) is not None
    assert state.state == "standard_0_4"
    assert (state := hass.states.get(HOTEND_2)) is not None
    assert state.state == "high_0_6"


async def test_no_active_tool(
    hass: HomeAssistant,
    mock_tool_rack: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a printer that changes tools has no active tool once all are parked."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(MOUNTED_HOTEND) is None
    assert (state := hass.states.get(ACTIVE_TOOL)) is not None
    assert state.state == "1"
    assert (state := hass.states.get(TOOL_1)) is not None
    assert state.state == "standard_0_4"

    _swap_hotends(mock_tool_rack, mount_second=False)
    push_update(mock_tool_rack)
    await hass.async_block_till_done()

    assert (state := hass.states.get(ACTIVE_TOOL)) is not None
    assert state.state == "none"


@pytest.mark.parametrize(
    ("nozzle", "expected"),
    [
        pytest.param(Nozzle(type="CP00"), "cutter", id="cutter"),
        pytest.param(Nozzle(type="CE00"), "pen", id="pen"),
        pytest.param(Nozzle(type="F000"), STATE_UNKNOWN, id="unknown_tool"),
        pytest.param(
            Nozzle(diameter=0.2, type="HU01"), STATE_UNKNOWN, id="unknown_nozzle"
        ),
    ],
)
async def test_rack_slot_tool(
    hass: HomeAssistant,
    mock_rack: MagicMock,
    mock_config_entry: MockConfigEntry,
    nozzle: Nozzle,
    expected: str,
) -> None:
    """Test a slot tells which tool it holds when that is not a known nozzle."""
    rack = mock_rack.state.nozzle_rack
    mock_rack.state = replace(
        mock_rack.state, nozzle_rack={**rack, 2: replace(rack[2], nozzle=nozzle)}
    )

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(HOTEND_2)) is not None
    assert state.state == expected


async def test_rack_slot_removed(
    hass: HomeAssistant,
    mock_rack: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensor of a slot is unavailable once the rack no longer has it."""
    await setup_integration(hass, mock_config_entry)

    rack = mock_rack.state.nozzle_rack
    mock_rack.state = replace(mock_rack.state, nozzle_rack={1: rack[1]})
    push_update(mock_rack)
    await hass.async_block_till_done()

    assert (state := hass.states.get(HOTEND_1)) is not None
    assert state.state == "standard_0_4"
    assert (state := hass.states.get(HOTEND_2)) is not None
    assert state.state == STATE_UNAVAILABLE


async def test_rack_removed(
    hass: HomeAssistant,
    mock_rack: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors of the rack are unavailable once the printer has no rack."""
    await setup_integration(hass, mock_config_entry)

    mock_rack.state = replace(mock_rack.state, nozzle_rack={})
    push_update(mock_rack)
    await hass.async_block_till_done()

    assert (state := hass.states.get(MOUNTED_HOTEND)) is not None
    assert state.state == STATE_UNAVAILABLE
    assert (state := hass.states.get(HOTEND_1)) is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("filament", "expected_state", "expected_color"),
    [
        pytest.param(
            Filament(type="PETG", name="PETG HF", color="FF6A13FF"),
            "PETG HF",
            "#FF6A13FF",
            id="other_filament",
        ),
        pytest.param(
            Filament(color="161616FF"),
            STATE_UNKNOWN,
            "#161616FF",
            id="unknown_filament",
        ),
        pytest.param(None, "none", None, id="no_filament"),
    ],
)
async def test_hotend_filament_update(
    hass: HomeAssistant,
    mock_rack: MagicMock,
    mock_config_entry: MockConfigEntry,
    filament: Filament | None,
    expected_state: str,
    expected_color: str | None,
) -> None:
    """Test the filament of a hotend follows the printer."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(HOTEND_1_FILAMENT)) is not None
    assert state.state == "PLA Basic"
    assert state.attributes["color"] == "#00AE42FF"
    assert (state := hass.states.get(HOTEND_2_FILAMENT)) is not None
    assert state.state == "none"

    rack = mock_rack.state.nozzle_rack
    nozzle = replace(rack[1].nozzle, filament=filament)
    mock_rack.state = replace(
        mock_rack.state, nozzle_rack={**rack, 1: replace(rack[1], nozzle=nozzle)}
    )
    push_update(mock_rack)
    await hass.async_block_till_done()

    assert (state := hass.states.get(HOTEND_1_FILAMENT)) is not None
    assert state.state == expected_state
    assert state.attributes["color"] == expected_color


@pytest.mark.usefixtures("mock_tool_rack")
async def test_tool_rack_without_filament(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the tools of a printer that changes tools have no filament sensor."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(TOOL_1) is not None
    assert hass.states.get(TOOL_RACK_HOTEND_1_FILAMENT) is None


@pytest.mark.freeze_time("2026-11-15 12:00:00+00:00")
@pytest.mark.usefixtures("mock_external_spool")
async def test_external_spool_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors of a printer with an external spool."""
    with patch("homeassistant.components.bambu_lab._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_external_spool_of_each_extruder(
    hass: HomeAssistant,
    mock_two_extruders: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a printer with two extruders has a sensor for the spool of each."""
    mock_two_extruders.state = replace(
        mock_two_extruders.state,
        external_spools={
            ExtruderPosition.RIGHT: ExternalSpool(
                extruder=ExtruderPosition.RIGHT,
                filament=Filament(type="PLA", name="PLA Basic"),
            ),
            ExtruderPosition.LEFT: ExternalSpool(extruder=ExtruderPosition.LEFT),
        },
    )

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(RIGHT_EXTERNAL_SPOOL)) is not None
    assert state.state == "PLA Basic"
    assert (state := hass.states.get(LEFT_EXTERNAL_SPOOL)) is not None
    assert state.state == "empty"
    assert hass.states.get(EXTERNAL_SPOOL) is None


@pytest.mark.parametrize(
    ("filament", "expected_state", "expected_color"),
    [
        pytest.param(None, "empty", None, id="empty"),
        pytest.param(
            Filament(type="ABS", name="ABS-GF", color="161616FF"),
            "ABS-GF",
            "#161616FF",
            id="other_filament",
        ),
        pytest.param(
            Filament(color="161616FF"),
            STATE_UNKNOWN,
            "#161616FF",
            id="unknown_filament",
        ),
    ],
)
async def test_external_spool_update(
    hass: HomeAssistant,
    mock_external_spool: MagicMock,
    mock_config_entry: MockConfigEntry,
    filament: Filament | None,
    expected_state: str,
    expected_color: str | None,
) -> None:
    """Test the sensor of an external spool follows the printer."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(EXTERNAL_SPOOL)) is not None
    assert state.state == "PETG HF"

    spools = mock_external_spool.state.external_spools
    spool = replace(spools[ExtruderPosition.RIGHT], filament=filament)
    mock_external_spool.state = replace(
        mock_external_spool.state, external_spools={ExtruderPosition.RIGHT: spool}
    )
    push_update(mock_external_spool)
    await hass.async_block_till_done()

    assert (state := hass.states.get(EXTERNAL_SPOOL)) is not None
    assert state.state == expected_state
    assert state.attributes["color"] == expected_color


async def test_external_spool_removed(
    hass: HomeAssistant,
    mock_external_spool: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensor is unavailable once the printer no longer reports the spool."""
    await setup_integration(hass, mock_config_entry)

    mock_external_spool.state = replace(mock_external_spool.state, external_spools={})
    push_update(mock_external_spool)
    await hass.async_block_till_done()

    assert (state := hass.states.get(EXTERNAL_SPOOL)) is not None
    assert state.state == STATE_UNAVAILABLE
