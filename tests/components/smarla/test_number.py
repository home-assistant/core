"""Test number platform for Swing2Sleep Smarla integration."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration, update_property_listeners

NUMBER_ENTITIES = [
    {
        "entity_id": "number.smarla_intensity",
        "service": "babywiege",
        "property": "intensity",
    },
]


@pytest.mark.usefixtures("mock_federwiege")
async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Smarla entities."""
    with (
        patch("homeassistant.components.smarla.PLATFORMS", [Platform.NUMBER]),
    ):
        assert await setup_integration(hass, mock_config_entry)

        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


@pytest.mark.parametrize(
    ("service", "parameter"),
    [(NumberService.SET_VALUE, 100)],
)
@pytest.mark.parametrize("entity_info", NUMBER_ENTITIES)
async def test_number_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_federwiege: MagicMock,
    entity_info: dict[str, str],
    service: str,
    parameter: int,
) -> None:
    """Test Smarla Number set behavior."""
    assert await setup_integration(hass, mock_config_entry)

    mock_number_property = mock_federwiege.get_property(
        entity_info["service"], entity_info["property"]
    )

    entity_id = entity_info["entity_id"]

    await hass.services.async_call(
        NUMBER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: parameter},
        blocking=True,
    )
    mock_number_property.set.assert_called_once_with(parameter)


@pytest.mark.parametrize("entity_info", NUMBER_ENTITIES)
async def test_number_state_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_federwiege: MagicMock,
    entity_info: dict[str, str],
) -> None:
    """Test Smarla Number callback."""
    assert await setup_integration(hass, mock_config_entry)

    mock_number_property = mock_federwiege.get_property(
        entity_info["service"], entity_info["property"]
    )

    entity_id = entity_info["entity_id"]

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "1.0"

    mock_number_property.get.return_value = 100

    await update_property_listeners(mock_number_property)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "100.0"
