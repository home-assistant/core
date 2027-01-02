"""Test Control4 Cover."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.control4.const import DOMAIN
from homeassistant.components.control4.coordinator import SCAN_INTERVAL
from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from . import mock_director_variables, setup_integration

ENTITY_ID = "cover.living_room_shade"


def _make_cover_data(
    level: int | None = 50,
    fully_closed: bool = False,
    fully_open: bool = False,
    opening: bool = False,
    closing: bool = False,
) -> dict[int, dict[str, Any]]:
    """Build mock cover variable data for item ID 234."""
    return {
        234: {
            "Level": level,
            "Fully Closed": fully_closed,
            "Fully Open": fully_open,
            "Opening": opening,
            "Closing": closing,
        }
    }


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms which should be loaded during the test."""
    return [Platform.COVER]


@pytest.fixture
def mock_cover_variables() -> dict[int, dict[str, Any]]:
    """Mock cover variable data for default blind state."""
    return _make_cover_data()


@pytest.fixture
def mock_cover_update_variables(
    mock_c4_director: MagicMock, mock_cover_variables: dict[int, dict[str, Any]]
) -> None:
    """Mock the cover variables reported by the director."""
    mock_director_variables(mock_c4_director, mock_cover_variables)


@pytest.fixture
def mock_c4_blind() -> Generator[MagicMock]:
    """Mock C4Blind class."""
    with patch(
        "homeassistant.components.control4.cover.C4Blind", autospec=True
    ) as mock_class:
        mock_instance = mock_class.return_value
        mock_instance.open = AsyncMock()
        mock_instance.close = AsyncMock()
        mock_instance.stop = AsyncMock()
        mock_instance.set_level_target = AsyncMock()
        yield mock_instance


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the Control4 integration for testing."""
    await setup_integration(hass, mock_config_entry)
    return mock_config_entry


@pytest.mark.usefixtures("mock_c4_account", "mock_cover_update_variables")
@pytest.mark.parametrize(
    ("parent_name", "proxy_name", "device_name", "friendly_name"),
    [
        ("Living Room", "Shade", "Living Room", "Living Room Shade"),
        (None, "Blind", "Living Room", "Living Room Blind"),
        ("QSWS2-1BRLI", "Blinds", "Living Room", "Living Room Blinds"),
        ("Curtain", "Curtain", "Living Room", "Living Room Curtain"),
        ("Shade", "West Shade", "West Shade", "West Shade"),
        ("Living Room", "West Shade", "West Shade", "West Shade"),
        ("West Window", "Shade", "West Window", "West Window Shade"),
    ],
)
async def test_cover_names(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_c4_director: MagicMock,
    mock_config_entry: MockConfigEntry,
    parent_name: str | None,
    proxy_name: str,
    device_name: str,
    friendly_name: str,
) -> None:
    """Retain room context for generic covers without replacing configured names."""
    items = mock_c4_director.get_all_item_info.return_value
    next(item for item in items if item["id"] == 234)["name"] = proxy_name
    parent = next(item for item in items if item["id"] == 567)
    parent["categories"] = ["blinds_shades"]
    if parent_name is not None:
        parent["name"] = parent_name

    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "567"), mock_config_entry.entry_id
    )
    assert device and device.name == device_name
    assert [state.name for state in hass.states.async_all(Platform.COVER)] == [
        friendly_name
    ]


@pytest.mark.usefixtures("mock_c4_account")
@pytest.mark.parametrize(
    ("parent_fields", "expected"),
    [
        ({"name": "Window Panel"}, "Window Panel"),
        ({}, "Living Room"),
        ({"name": "QSWS2-1BRLI"}, "Living Room"),
        ({"name": "Shade"}, "Living Room"),
    ],
)
async def test_shared_cover_names(
    hass: HomeAssistant,
    mock_c4_director: MagicMock,
    mock_config_entry: MockConfigEntry,
    parent_fields: dict[str, str],
    expected: str,
) -> None:
    """Keep separate cover labels with a descriptive parent or room name."""
    items = mock_c4_director.get_all_item_info.return_value
    parent = next(item for item in items if item["id"] == 567)
    parent.update(parent_fields, categories=["blinds_shades"])
    shade = next(item for item in items if item["id"] == 234)
    shade["name"] = "Shade"
    items.append({**shade, "id": 235, "name": "Curtain"})
    data = _make_cover_data()
    mock_director_variables(mock_c4_director, {234: data[234], 235: data[234]})

    await setup_integration(hass, mock_config_entry)

    assert {state.name for state in hass.states.async_all(Platform.COVER)} == {
        f"{expected} Shade",
        f"{expected} Curtain",
    }


@pytest.mark.usefixtures("mock_c4_account", "mock_cover_update_variables")
@pytest.mark.parametrize("area_name", ["Living Room", "Living Room Upstairs"])
async def test_cover_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    area_name: str,
) -> None:
    """Suggest only existing matching areas and respect user assignments on reload."""
    area = area_registry.async_create(area_name)
    await setup_integration(hass, mock_config_entry)

    entity_id = entity_registry.async_get_entity_id(COVER_DOMAIN, DOMAIN, "234")
    assert entity_id is not None
    assert (entity := entity_registry.async_get(entity_id))
    assert entity.device_id is not None
    assert (device := device_registry.async_get(entity.device_id))
    assert device.name == "Living Room Shade"
    assert device.area_id == (area.id if area_name == "Living Room" else None)
    assert list(area_registry.async_list_areas()) == [area]

    other = area_registry.async_create("Office")
    device_registry.async_update_device(
        device.id, area_id=other.id, name_by_user="West Shade"
    )
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state != STATE_UNAVAILABLE
    assert state.name == "West Shade"

    assert (updated := device_registry.async_get(device.id))
    assert updated.area_id == other.id
    assert updated.name_by_user == "West Shade"
    assert (entry := entity_registry.async_get(entity_id))
    assert entry.device_id == device.id


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_cover_update_variables",
    "init_integration",
)
async def test_cover_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test cover entities are set up correctly with proper attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("mock_cover_variables", "expected_state", "expected_position"),
    [
        pytest.param(
            _make_cover_data(level=0, fully_closed=True),
            CoverState.CLOSED,
            0,
            id="closed",
        ),
        pytest.param(
            _make_cover_data(level=100, fully_open=True),
            CoverState.OPEN,
            100,
            id="open",
        ),
        pytest.param(
            _make_cover_data(level=42),
            CoverState.OPEN,
            42,
            id="partial",
        ),
        pytest.param(
            _make_cover_data(level=70, opening=True),
            CoverState.OPENING,
            70,
            id="opening",
        ),
        pytest.param(
            _make_cover_data(level=30, closing=True),
            CoverState.CLOSING,
            30,
            id="closing",
        ),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_cover_update_variables",
    "init_integration",
)
async def test_cover_states(
    hass: HomeAssistant,
    expected_state: str,
    expected_position: int,
) -> None:
    """Test cover entity reports the correct state across positions."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == expected_state
    assert (
        state.attributes[CoverEntityStateAttribute.CURRENT_POSITION]
        == expected_position
    )


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_cover_update_variables",
    "init_integration",
)
async def test_open_cover(
    hass: HomeAssistant,
    mock_c4_blind: MagicMock,
) -> None:
    """Test opening the cover dispatches to pyControl4."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_c4_blind.open.assert_called_once_with()


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_cover_update_variables",
    "init_integration",
)
async def test_close_cover(
    hass: HomeAssistant,
    mock_c4_blind: MagicMock,
) -> None:
    """Test closing the cover dispatches to pyControl4."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_c4_blind.close.assert_called_once_with()


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_cover_update_variables",
    "init_integration",
)
async def test_stop_cover(
    hass: HomeAssistant,
    mock_c4_blind: MagicMock,
) -> None:
    """Test stopping the cover dispatches to pyControl4."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_c4_blind.stop.assert_called_once_with()


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_cover_update_variables",
    "init_integration",
)
async def test_set_cover_position(
    hass: HomeAssistant,
    mock_c4_blind: MagicMock,
) -> None:
    """Test setting cover position calls set_level_target with the requested value."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: ENTITY_ID, CoverServiceArgument.POSITION: 75},
        blocking=True,
    )
    mock_c4_blind.set_level_target.assert_called_once_with(75)


@pytest.mark.parametrize("mock_cover_variables", [{}])
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_cover_update_variables",
    "init_integration",
)
async def test_cover_not_created_when_no_initial_data(
    hass: HomeAssistant,
) -> None:
    """Test cover entity is not created when coordinator has no initial data."""
    state = hass.states.get(ENTITY_ID)
    assert state is None


@pytest.mark.parametrize(
    ("mock_cover_variables", "expected_position", "expected_state"),
    [
        pytest.param(
            {234: {"Fully Open": False}},
            None,
            STATE_UNKNOWN,
            id="level_missing",
        ),
        pytest.param(
            {234: {"Level": 0}},
            0,
            CoverState.CLOSED,
            id="level_only_closed",
        ),
        pytest.param(
            {234: {"Level": 80}},
            80,
            CoverState.OPEN,
            id="level_only_open",
        ),
    ],
)
@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_cover_update_variables",
    "init_integration",
)
async def test_cover_partial_variables(
    hass: HomeAssistant,
    expected_position: int | None,
    expected_state: str,
) -> None:
    """Cover handles missing variables — falls back to position-derived is_closed."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes.get(CoverEntityStateAttribute.CURRENT_POSITION)
        == expected_position
    )
    assert state.state == expected_state


@pytest.mark.usefixtures(
    "mock_c4_account",
    "mock_c4_director",
    "mock_cover_update_variables",
    "init_integration",
)
async def test_cover_unavailable_when_data_disappears(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_cover_variables: dict,
) -> None:
    """Cover becomes unavailable if coordinator stops returning its idx."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    mock_cover_variables.clear()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
