"""Test Control4 Switch."""

from collections.abc import Generator
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyControl4.error_handling import BadToken, C4CorruptResponse, C4Exception
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.control4.const import DOMAIN
from homeassistant.components.control4.coordinator import SCAN_INTERVAL
from homeassistant.components.control4.switch import COMMANDED_STATE_TIMEOUT
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

AGENT_ITEM_ID = 3

AGENT_ITEMS = [
    {
        "id": AGENT_ITEM_ID,
        "name": "Advanced Lighting",
        "type": 9,
        "typeName": "agent",
        "proxy": "control4_agent_adv_lighting",
    }
]

ENTITY_ID = "switch.advanced_lighting_movie_night"


def _make_scene(
    scene_id: int = 18, name: str = "Movie Night", is_active: bool = False
) -> dict[str, Any]:
    """Build one scene as the Advanced Lighting agent reports it."""
    return {
        "scene_id": scene_id,
        "name": name,
        "ramp_capable": True,
        "is_active": is_active,
        "full_on": False,
        "full_off": False,
        "user_defined": True,
        "lock_loads": False,
    }


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms which should be loaded during the test."""
    return [Platform.SWITCH]


@pytest.fixture
def mock_agent_items(mock_c4_director: MagicMock) -> None:
    """Add the Advanced Lighting agent to the items reported by the director."""
    mock_c4_director.get_all_item_info.return_value = [
        *mock_c4_director.get_all_item_info.return_value,
        *AGENT_ITEMS,
    ]


@pytest.fixture
def mock_scenes() -> list[dict[str, Any]]:
    """Mock the scenes reported by the Advanced Lighting agent."""
    return [_make_scene()]


@pytest.fixture
def mock_advanced_lighting(
    mock_scenes: list[dict[str, Any]],
) -> Generator[MagicMock]:
    """Mock the agent the coordinator polls for scenes."""
    with patch(
        "homeassistant.components.control4.director_utils.C4AdvancedLighting",
        autospec=True,
    ) as mock_class:
        mock_instance = mock_class.return_value
        # A side_effect rather than a return_value, so a test mutating
        # mock_scenes is reflected on the next poll.
        mock_instance.get_scenes.side_effect = lambda: list(mock_scenes)
        yield mock_instance


@pytest.fixture
def mock_c4_advanced_lighting() -> Generator[MagicMock]:
    """Mock the C4AdvancedLighting class used to send scene commands."""
    with patch(
        "homeassistant.components.control4.switch.C4AdvancedLighting", autospec=True
    ) as mock_class:
        yield mock_class.return_value


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the Control4 integration for testing."""
    await setup_integration(hass, mock_config_entry)
    return mock_config_entry


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_switch_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test scene entities are set up correctly with proper attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("mock_scenes", "expected_state"),
    [
        pytest.param([_make_scene(is_active=True)], STATE_ON, id="active"),
        pytest.param([_make_scene(is_active=False)], STATE_OFF, id="inactive"),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_switch_states(hass: HomeAssistant, expected_state: str) -> None:
    """Test the scene entity reports state from the agent's is_active."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == expected_state


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_turn_on(
    hass: HomeAssistant,
    mock_c4_advanced_lighting: MagicMock,
) -> None:
    """Test turning the scene on activates it through pyControl4."""
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_c4_advanced_lighting.activate_scene.assert_called_once_with(18)
    assert hass.states.get(ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize("mock_scenes", [[_make_scene(is_active=True)]])
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_turn_off(
    hass: HomeAssistant,
    mock_c4_advanced_lighting: MagicMock,
) -> None:
    """Test turning an active scene off deactivates it through pyControl4."""
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_c4_advanced_lighting.deactivate_scene.assert_called_once_with(18)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.parametrize(
    "mock_scenes",
    [[_make_scene(scene_id=0, name="All Off"), _make_scene()]],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_scene_id_zero_creates_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test scene_id 0 is a valid id and is not skipped as falsy."""
    entity_id = entity_registry.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, "scene_0")
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_OFF
    assert hass.states.get(ENTITY_ID) is not None


@pytest.mark.usefixtures("mock_c4_account", "mock_c4_director", "init_integration")
async def test_no_entities_without_agent(hass: HomeAssistant) -> None:
    """Test no entities are created on a system with no Advanced Lighting agent."""
    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.parametrize(
    "mock_scenes",
    [[{"scene_id": 4, "is_active": True}, {"scene_id": 6}, _make_scene()]],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_scene_missing_name_or_state(hass: HomeAssistant) -> None:
    """Test scenes missing a name or state still load, alongside the others.

    A scene the agent reports without a state is unknown, not off.
    """
    state = hass.states.get("switch.advanced_lighting_scene_4")
    assert state is not None
    assert state.name == "Advanced Lighting Scene 4"
    assert state.state == STATE_ON

    state = hass.states.get("switch.advanced_lighting_scene_6")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    assert hass.states.get(ENTITY_ID) is not None


@pytest.mark.usefixtures("mock_c4_account", "mock_advanced_lighting")
async def test_agent_found_by_control_on_os3(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_director: MagicMock,
) -> None:
    """Test the agent is found by its control on OS 3.0, which has no proxy."""
    mock_c4_director.get_all_item_info.return_value = [
        *mock_c4_director.get_all_item_info.return_value,
        {
            "id": AGENT_ITEM_ID,
            "name": "Advanced Lighting",
            "type": 9,
            "typeName": "agent",
            "control": "control4_agent_adv_lighting",
        },
    ]
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID) is not None


@pytest.mark.parametrize("mock_scenes", [[]])
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_no_entities_without_scenes(hass: HomeAssistant) -> None:
    """Test no entities are created when the agent reports no scenes."""
    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.usefixtures("mock_c4_account", "mock_agent_items")
async def test_scenes_retried_after_bad_token(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_advanced_lighting: MagicMock,
) -> None:
    """Test an expired director token is refreshed and the fetch retried."""
    mock_advanced_lighting.get_scenes.side_effect = [
        BadToken("Expired or invalid token"),
        [_make_scene()],
    ]

    with patch(
        "homeassistant.components.control4.director_utils.refresh_tokens",
        new=AsyncMock(),
    ) as mock_refresh:
        await setup_integration(hass, mock_config_entry)

    mock_refresh.assert_called_once()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_switch_unavailable_on_api_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_advanced_lighting: MagicMock,
) -> None:
    """Test the entity becomes unavailable when the agent request fails."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    mock_advanced_lighting.get_scenes.side_effect = C4Exception("Boom")
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_switch_unavailable_when_scene_disappears(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_scenes: list[dict[str, Any]],
) -> None:
    """Test the entity becomes unavailable if the agent stops reporting it."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    mock_scenes.clear()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Advance to the next scene poll."""
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "mock_c4_advanced_lighting",
    "init_integration",
)
async def test_turn_on_holds_until_poll_confirms(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_scenes: list[dict[str, Any]],
) -> None:
    """Test the switch stays on while the scene ramps, without bouncing off."""
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    # The loads are still ramping, so the agent reports the scene inactive.
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    # The ramp has finished.
    mock_scenes[0]["is_active"] = True
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    # Once confirmed, the switch follows the agent again.
    mock_scenes[0]["is_active"] = False
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "mock_c4_advanced_lighting",
    "init_integration",
)
async def test_turn_on_reverts_if_scene_never_activates(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the switch falls back to the reported state after the timeout."""
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    freezer.tick(COMMANDED_STATE_TIMEOUT)
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.usefixtures("mock_c4_account", "mock_agent_items")
async def test_first_scene_poll_failure_does_not_block_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_advanced_lighting: MagicMock,
    mock_scenes: list[dict[str, Any]],
) -> None:
    """Test a failed first scene poll still loads the entry, and adds scenes later."""
    mock_advanced_lighting.get_scenes.side_effect = C4Exception("Boom")
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is None

    mock_advanced_lighting.get_scenes.side_effect = lambda: list(mock_scenes)
    await _poll(hass, freezer)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("mock_c4_account", "mock_agent_items")
async def test_corrupt_scene_response_body_not_logged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_advanced_lighting: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the body of an unparseable scene response stays out of the log.

    Only the opt-in debug traceback still carries the original exception.
    """
    mock_advanced_lighting.get_scenes.side_effect = C4CorruptResponse(
        "Could not parse JSON response (Expecting value): <html>secret-body</html>"
    )
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Could not parse the scenes from the Control4 director" in caplog.text
    logged = [
        record
        for record in caplog.records
        if record.levelno >= logging.INFO and record.name.startswith("homeassistant")
    ]
    assert not any("secret-body" in record.getMessage() for record in logged)
    assert not any(record.exc_info for record in logged)


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_agent_items",
    "mock_advanced_lighting",
    "init_integration",
)
async def test_scene_added_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_scenes: list[dict[str, Any]],
) -> None:
    """Test a scene the agent starts reporting later gets a switch."""
    assert hass.states.get("switch.advanced_lighting_reading") is None

    mock_scenes.append(_make_scene(scene_id=20, name="Reading"))
    await _poll(hass, freezer)

    assert hass.states.get("switch.advanced_lighting_reading") is not None
    assert hass.states.get(ENTITY_ID) is not None
