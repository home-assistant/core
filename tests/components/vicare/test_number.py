"""Test ViCare number entity."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberEntityCapabilityAttribute,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from . import MODULE, setup_integration
from .conftest import Fixture, MockPyViCare


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
        patch(f"{MODULE}.PLATFORMS", [Platform.NUMBER]),
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


DHW_HYGIENE_TEMPERATURE = "number.model0_dhw_legionella_protection_temperature"


async def setup_number_platform(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_vicare: MockPyViCare,
) -> None:
    """Set up the number platform with the given mocked devices."""
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.NUMBER]),
    ):
        await setup_integration(hass, mock_config_entry)


def serve_dhw_hygiene_temperature(mock_vicare: MockPyViCare) -> None:
    """Fill the hygiene temperature feature, which the fixture leaves empty."""
    feature = next(
        feature
        for feature in mock_vicare.services["gateway0"]._features["deviceId0"]
        if feature["feature"] == "heating.dhw.temperature.hygiene"
    )
    feature["isEnabled"] = True
    feature["properties"] = {
        "value": {"type": "number", "unit": "celsius", "value": 70}
    }
    feature["commands"] = {
        "setTemperature": {
            "isExecutable": True,
            "name": "setTemperature",
            "params": {
                "targetTemperature": {
                    "constraints": {"min": 60, "max": 70, "stepping": 1},
                    "required": True,
                    "type": "number",
                }
            },
            "uri": feature["uri"] + "/commands/setTemperature",
        }
    }


async def test_dhw_hygiene_temperature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the legionella protection temperature and its limits."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    serve_dhw_hygiene_temperature(mock_vicare)
    await setup_number_platform(hass, mock_config_entry, mock_vicare)

    await async_update_entity(hass, DHW_HYGIENE_TEMPERATURE)

    state = hass.states.get(DHW_HYGIENE_TEMPERATURE)
    assert state.state == "70"
    assert state.attributes[NumberEntityCapabilityAttribute.MIN] == 60
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == 70
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == 1


async def test_dhw_hygiene_temperature_set_value(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that setting the legionella protection temperature sends the command."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    serve_dhw_hygiene_temperature(mock_vicare)
    await setup_number_platform(hass, mock_config_entry, mock_vicare)
    await async_update_entity(hass, DHW_HYGIENE_TEMPERATURE)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: DHW_HYGIENE_TEMPERATURE, NumberServiceArgument.VALUE: 65},
        blocking=True,
    )

    device = mock_vicare.devices[0]
    device.service.setProperty.assert_called_once_with(
        device.accessor,
        "heating.dhw.temperature.hygiene",
        "setTemperature",
        {"targetTemperature": 65},
    )


async def test_no_dhw_hygiene_temperature_without_value(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a hygiene temperature feature without a value gets no number."""
    await setup_number_platform(
        hass,
        mock_config_entry,
        MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")]),
    )

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.translation_key == "dhw_hygiene_temperature"
    ]
