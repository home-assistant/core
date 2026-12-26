"""Tests for myuplink switch module."""

from unittest.mock import MagicMock, patch

from aiohttp import ClientError
from myuplink import DevicePoint
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN, NumberService
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

pytestmark = pytest.mark.parametrize("platforms", [(Platform.NUMBER,)])

ENTITY_ID = "number.gotham_city_heating_offset_climate_system_1"
ENTITY_FRIENDLY_NAME = "Gotham City Heating offset climate system 1"
ENTITY_UID = "robin-r-1234-20240201-123456-aa-bb-cc-dd-ee-ff-47011"


async def test_entity_registry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_myuplink_client: MagicMock,
    setup_platform: None,
) -> None:
    """Test that the entities are registered in the entity registry."""

    entry = entity_registry.async_get(ENTITY_ID)
    assert entry.unique_id == ENTITY_UID


async def test_set_value(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    setup_platform: None,
) -> None:
    """Test the value of the number entity can be set."""

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: ENTITY_ID, "value": 1},
        blocking=True,
    )
    await hass.async_block_till_done()
    mock_myuplink_client.async_set_device_points.assert_called_once()


async def test_api_failure(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    setup_platform: None,
) -> None:
    """Test handling of exception from API."""

    mock_myuplink_client.async_set_device_points.side_effect = ClientError
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: ENTITY_ID, "value": 1},
            blocking=True,
        )
    mock_myuplink_client.async_set_device_points.assert_called_once()


@pytest.mark.parametrize(
    "load_device_points_file",
    ["device_points_nibe_smo20.json"],
)
async def test_entity_registry_smo20(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_myuplink_client: MagicMock,
    setup_platform: None,
) -> None:
    """Test that the entities are registered in the entity registry."""

    entry = entity_registry.async_get("number.gotham_city_change_in_curve")
    assert entry.unique_id == "robin-r-1234-20240201-123456-aa-bb-cc-dd-ee-ff-47028"


@pytest.mark.parametrize(
    ("parameter_id", "name", "unit", "value", "minimum", "maximum", "step", "scale"),
    [
        ("47046", "stop temp. per. increase", "°C", 60, 550, 700, 10, "0.1"),
        ("47051", "period", "days", 14, 1, 90, 1, "1"),
    ],
)
async def test_f1145_periodic_hot_water_numbers(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_myuplink_client: MagicMock,
    platforms: list[Platform],
    parameter_id: str,
    name: str,
    unit: str,
    value: int,
    minimum: int,
    maximum: int,
    step: int,
    scale: str,
) -> None:
    """Set up periodic hot water controls from F1145 datapoints."""
    mock_myuplink_client.async_get_device_points.return_value = [
        DevicePoint(
            {
                "category": "F1145-8",
                "parameterId": parameter_id,
                "parameterName": name,
                "parameterUnit": unit,
                "value": value,
                "writable": True,
                "enumValues": [],
                "minValue": minimum,
                "maxValue": maximum,
                "stepValue": step,
                "scaleValue": scale,
            }
        )
    ]

    with patch("homeassistant.components.myuplink.PLATFORMS", platforms):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN,
        "myuplink",
        f"robin-r-1234-20240201-123456-aa-bb-cc-dd-ee-ff-{parameter_id}",
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == value
    assert state.attributes["min"] == minimum * float(scale)
    assert state.attributes["max"] == maximum * float(scale)
    assert state.attributes["step"] == step * float(scale)
    mock_myuplink_client.async_set_device_points.assert_not_called()


async def test_number_states(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: None,
) -> None:
    """Test number entity state."""

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
