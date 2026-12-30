"""Test Control4 Light."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.control4.const import DOMAIN
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.const import STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import mock_director_variables, setup_integration

LIGHT_ITEMS = [
    {
        "id": 345,
        "name": "Kitchen Light",
        "type": 7,
        "parentId": 678,
        "categories": ["lights"],
    },
    {
        "id": 678,
        "name": "Kitchen Light",
        "type": 6,
        "manufacturer": "Control4",
        "model": "C4-SW120277",
        "categories": ["lights"],
    },
]


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms which should be loaded during the test."""
    return [Platform.LIGHT]


@pytest.fixture
def mock_light_items(mock_c4_director: MagicMock) -> None:
    """Add a light to the items reported by the director."""
    mock_c4_director.get_all_item_info.return_value = [
        *mock_c4_director.get_all_item_info.return_value,
        *LIGHT_ITEMS,
    ]


@pytest.fixture
def mock_light_variables(
    mock_c4_director: MagicMock, light_variables: list[dict[str, Any]]
) -> None:
    """Mock a director where only some light variables exist."""
    reported_names = {variable["varName"] for variable in light_variables}

    def get_all_item_variable_value(variable_names: set[str]) -> list[dict[str, Any]]:
        if not variable_names & reported_names:
            # pyControl4 returns an empty list when no item has the variables.
            return []
        return light_variables

    mock_c4_director.get_all_item_variable_value.side_effect = (
        get_all_item_variable_value
    )


@pytest.mark.usefixtures("mock_c4_account", "mock_light_items", "mock_light_variables")
@pytest.mark.parametrize(
    "light_variables",
    [
        pytest.param(
            [{"id": 345, "varName": "LIGHT_STATE", "value": 1}],
            id="no_dimmers",
        ),
        pytest.param(
            [{"id": 345, "varName": "LIGHT_LEVEL", "value": 100}],
            id="only_dimmers",
        ),
    ],
)
async def test_light_created_when_other_light_type_missing(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test lights are created when the system has only one type of light."""
    await setup_integration(hass, mock_config_entry)

    entity_id = entity_registry.async_get_entity_id(LIGHT_DOMAIN, DOMAIN, "345")
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_ON


@pytest.mark.usefixtures("mock_c4_account", "mock_light_variables")
@pytest.mark.parametrize(
    "light_variables", [[{"id": 345, "varName": "LIGHT_STATE", "value": 1}]]
)
@pytest.mark.parametrize(
    ("parent_name", "shared", "device_name", "friendly_name"),
    [
        ("Extend Light", False, "Kitchen Light", "Kitchen Light"),
        ("Kitchen Light", False, "Kitchen Light", "Kitchen Light"),
        ("Kitchen", False, "Kitchen Light", "Kitchen Light"),
        ("Kitchen Panel", False, "Kitchen Panel", "Kitchen Panel Kitchen Light"),
        ("Extend Light", True, "Extend Light", "Extend Light Kitchen Light"),
    ],
)
async def test_light_device_name(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_c4_director: MagicMock,
    mock_config_entry: MockConfigEntry,
    parent_name: str,
    shared: bool,
    device_name: str,
    friendly_name: str,
) -> None:
    """Use the light proxy name only for a single proxy with a generic parent."""
    items = mock_c4_director.get_all_item_info.return_value
    items.extend(
        [
            LIGHT_ITEMS[0],
            {
                **LIGHT_ITEMS[1],
                "name": parent_name,
                "model": "Extend Light",
                "roomName": "Kitchen",
            },
        ]
    )
    if shared:
        items.append({**LIGHT_ITEMS[0], "id": 346, "name": "Hall Light"})

    await setup_integration(hass, mock_config_entry)

    entity_id = entity_registry.async_get_entity_id(LIGHT_DOMAIN, DOMAIN, "345")
    assert entity_id is not None
    assert (entity := entity_registry.async_get(entity_id))
    assert entity.device_id is not None
    assert (device := device_registry.async_get(entity.device_id))
    assert device.name == device_name
    assert device.model == "Extend Light"
    assert hass.states.get(entity_id).attributes["friendly_name"] == friendly_name


@pytest.mark.usefixtures("mock_c4_account", "mock_light_items")
async def test_light_missing_parent_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_c4_director: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Skip a malformed proxy and continue setting up subsequent lights."""
    mock_c4_director.get_all_item_info.return_value.insert(
        0, {"id": 346, "type": 7, "name": "Hall Light", "categories": ["lights"]}
    )
    mock_director_variables(
        mock_c4_director, {345: {"LIGHT_STATE": 1}, 346: {"LIGHT_STATE": 1}}
    )

    await setup_integration(hass, mock_config_entry)

    assert "Unknown device properties received from Control4" in caplog.text
    assert entity_registry.async_get_entity_id(LIGHT_DOMAIN, DOMAIN, "346") is None
    entity_id = entity_registry.async_get_entity_id(LIGHT_DOMAIN, DOMAIN, "345")
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_ON
