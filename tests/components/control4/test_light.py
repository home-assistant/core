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
    ("parent_name", "model", "categories"),
    [
        ("Extend Light", "Extend Light", ["lights"]),
        ("Home Assistant Light", "HA Light", ["lights"]),
        ("Kitchen Light", "C4-SW120277", ["lights"]),
        ("Wireless Switch", "LSZ-101", []),
        ("Wireless Dimmer", "LDZ-102", []),
        ("Relay", "ZWave Relay", ["lights"]),
    ],
)
async def test_light_device_name(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_c4_director: MagicMock,
    mock_config_entry: MockConfigEntry,
    parent_name: str,
    model: str,
    categories: list[str],
) -> None:
    """Use the single light proxy name even if the parent has no category."""
    mock_c4_director.get_all_item_info.return_value.extend(
        [
            LIGHT_ITEMS[0],
            {
                **LIGHT_ITEMS[1],
                "name": parent_name,
                "model": model,
                "categories": categories,
            },
        ]
    )
    await setup_integration(hass, mock_config_entry)

    entity_id = entity_registry.async_get_entity_id(LIGHT_DOMAIN, DOMAIN, "345")
    assert entity_id is not None
    assert (entity := entity_registry.async_get(entity_id))
    assert entity.device_id is not None
    assert (device := device_registry.async_get(entity.device_id))
    assert device.name == "Kitchen Light"
    assert device.model == model
    assert device.manufacturer == "Control4"
    assert hass.states.get(entity_id).attributes["friendly_name"] == "Kitchen Light"


@pytest.mark.usefixtures("mock_c4_account")
@pytest.mark.parametrize(
    ("parent_name", "proxy_name", "expected"),
    [
        ("Kitchen Pendant", "Light", "Kitchen Pendant"),
        ("Kitchen Pendant", " LIGHT ", "Kitchen Pendant"),
        ("Kitchen Pendant", "C4-SW120277", "Kitchen Pendant"),
        ("Kitchen Pendant", "Kitchen", "Kitchen Pendant"),
        ("Kitchen Pendant", " ", "Kitchen Pendant"),
        ("Light", "Kitchen Pendant", "Kitchen Pendant"),
        ("Wireless Switch", "Light", "Light"),
        ("C4-SW120277", "Kitchen", "Kitchen"),
        ("Kitchen", "Switch", "Kitchen"),
        ("Kitchen Panel", "Kitchen Light", "Kitchen Light"),
    ],
)
async def test_generic_light_proxy_name(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_c4_director: MagicMock,
    mock_config_entry: MockConfigEntry,
    parent_name: str,
    proxy_name: str,
    expected: str,
) -> None:
    """Prefer a descriptive name for a single light, using the proxy to break ties."""
    mock_c4_director.get_all_item_info.return_value.extend(
        [
            {**LIGHT_ITEMS[0], "name": proxy_name},
            {**LIGHT_ITEMS[1], "name": parent_name, "roomName": "Kitchen"},
        ]
    )
    mock_director_variables(mock_c4_director, {345: {"LIGHT_STATE": 1}})
    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "678"), mock_config_entry.entry_id
    )
    assert device and device.name == expected
    assert [state.name for state in hass.states.async_all(Platform.LIGHT)] == [expected]


@pytest.mark.usefixtures("mock_c4_account")
@pytest.mark.parametrize(
    ("sibling_category", "expected_names"),
    [
        ("lights", {"Outlet Kitchen Light", "Outlet Fan"}),
        ("other", {"Outlet Kitchen Light"}),
    ],
)
async def test_shared_light_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_c4_director: MagicMock,
    mock_config_entry: MockConfigEntry,
    sibling_category: str,
    expected_names: set[str],
) -> None:
    """A second proxy in any category keeps the shared device name."""
    mock_c4_director.get_all_item_info.return_value.extend(
        [
            LIGHT_ITEMS[0],
            {**LIGHT_ITEMS[1], "name": "Outlet"},
            {
                **LIGHT_ITEMS[0],
                "id": 346,
                "name": "Fan",
                "categories": [sibling_category],
            },
        ]
    )
    mock_director_variables(
        mock_c4_director, {345: {"LIGHT_STATE": 1}, 346: {"LIGHT_STATE": 0}}
    )
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "678"), mock_config_entry.entry_id
    )
    assert device and device.name == "Outlet"
    assert {
        state.name for state in hass.states.async_all(Platform.LIGHT)
    } == expected_names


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
