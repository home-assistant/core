"""Tests for the Edifier Infrared button platform."""

from infrared_protocols.codes.edifier.models import EdifierCommandSet, EdifierModel
from infrared_protocols.codes.edifier.r1700bts import EdifierR1700BTsCode
from infrared_protocols.codes.edifier.s1000w import EdifierS1000WCode
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.components.common import (
    assert_availability_follows_source_entity,
)
from pytest_homeassistant.components.infrared import EMITTER_ENTITY_ID
from pytest_homeassistant.components.infrared.common import MockInfraredEmitterEntity
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.edifier_infrared.button import COMMAND_SET_BUTTONS
from homeassistant.components.edifier_infrared.const import SUPPORTED_COMMAND_SETS
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

BLUETOOTH_BUTTON_ENTITY_ID = "button.edifier_r1700bts_bluetooth"


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to set up."""
    return [Platform.BUTTON]


@pytest.mark.usefixtures("init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the button entities are created with correct attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("model", "entity_id", "expected_code"),
    [
        (
            EdifierModel.R1700BTS,
            "button.edifier_r1700bts_bluetooth",
            EdifierR1700BTsCode.BLUETOOTH,
        ),
        (
            EdifierModel.R1700BTS,
            "button.edifier_r1700bts_line_1",
            EdifierR1700BTsCode.LINE_1,
        ),
        (
            EdifierModel.R1700BTS,
            "button.edifier_r1700bts_line_2",
            EdifierR1700BTsCode.LINE_2,
        ),
        (
            EdifierModel.R1700BTS,
            "button.edifier_r1700bts_fx_on",
            EdifierR1700BTsCode.FX_ON,
        ),
        (
            EdifierModel.R1700BTS,
            "button.edifier_r1700bts_fx_off",
            EdifierR1700BTsCode.FX_OFF,
        ),
        (
            EdifierModel.S1000W,
            "button.edifier_s1000w_bluetooth",
            EdifierS1000WCode.BLUETOOTH,
        ),
        (EdifierModel.S1000W, "button.edifier_s1000w_line_1", EdifierS1000WCode.LINE_1),
        (EdifierModel.S1000W, "button.edifier_s1000w_line_2", EdifierS1000WCode.LINE_2),
        (
            EdifierModel.S1000W,
            "button.edifier_s1000w_optical",
            EdifierS1000WCode.OPTICAL,
        ),
        (EdifierModel.S1000W, "button.edifier_s1000w_coaxial", EdifierS1000WCode.COAX),
        (EdifierModel.S1000W, "button.edifier_s1000w_wi_fi", EdifierS1000WCode.WIFI),
    ],
    indirect=["model"],
)
@pytest.mark.usefixtures("init_integration")
async def test_button_press_sends_correct_code(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    entity_id: str,
    expected_code: EdifierR1700BTsCode | EdifierS1000WCode,
) -> None:
    """Test each button press sends the correct IR code."""
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    assert mock_infrared_emitter_entity.send_command_calls[0] == expected_code


@pytest.mark.usefixtures("init_integration")
async def test_button_availability_follows_ir_entity(
    hass: HomeAssistant,
) -> None:
    """Test button becomes unavailable when IR entity is unavailable."""
    await assert_availability_follows_source_entity(
        hass, BLUETOOTH_BUTTON_ENTITY_ID, [EMITTER_ENTITY_ID]
    )


def test_command_sets_match_supported_command_sets() -> None:
    """Test that the button platform implements every supported command set."""
    # R1280T only has volume and mute codes, which are covered by the media player
    assert set(COMMAND_SET_BUTTONS) == set(SUPPORTED_COMMAND_SETS) - {
        EdifierCommandSet.R1280T
    }
