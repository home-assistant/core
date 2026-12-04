"""Test the Škoda select platform."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    snapshot_platform,
)
from skoda_public_api.api_layer.exceptions import OpenApiError
from skoda_public_api.models.vehicle import VehicleResponse
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.skoda.const import DOMAIN
from homeassistant.components.skoda.coordinator import UPDATE_INTERVAL
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import VIN

CHARGING_CURRENT_ENTITY_ID = "select.enyaq_coupe_maximum_charging_current"


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Only set up the select platform."""
    with patch("homeassistant.components.skoda._PLATFORMS", [Platform.SELECT]):
        yield


@pytest.mark.usefixtures("mock_skoda_client")
async def test_selects(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Škoda select entities against a snapshot."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    "operations",
    [
        pytest.param(
            [
                {
                    "name": "setChargingCurrent",
                    "vehicleDependentParameters": [{"name": "chargingCurrent"}],
                }
            ],
            id="reduced_only",
        ),
        pytest.param(
            [{"name": "setChargingCurrent", "vehicleDependentParameters": []}],
            id="parameters_undetermined",
        ),
        pytest.param(
            [{"name": "setChargingCurrent"}],
            id="parameters_not_reported",
        ),
        pytest.param(None, id="operations_unavailable"),
    ],
)
async def test_no_select_when_unsupported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    operations: list[dict[str, Any]] | None,
) -> None:
    """Test no select is created unless the vehicle lists the ampere parameter."""
    vehicle = await async_load_json_object_fixture(
        hass, "vehicle_electric.json", DOMAIN
    )
    vehicle["vehicle"]["operations"] = operations
    mock_skoda_client.get_vehicle.return_value = VehicleResponse.model_validate(vehicle)

    await setup_integration(hass, mock_config_entry)

    assert not er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )


async def test_select_charging_current(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test selecting a charging current sends the ampere value."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: CHARGING_CURRENT_ENTITY_ID,
            SelectServiceArgument.OPTION: "5",
        },
        blocking=True,
    )

    mock_skoda_client.set_charging_current.assert_awaited_once_with(VIN, 5)
    assert (state := hass.states.get(CHARGING_CURRENT_ENTITY_ID))
    assert state.state == "5"


async def test_select_charging_current_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test a failed command raises a translated error and keeps the option."""
    await setup_integration(hass, mock_config_entry)
    mock_skoda_client.set_charging_current.side_effect = OpenApiError("boom")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: CHARGING_CURRENT_ENTITY_ID,
                SelectServiceArgument.OPTION: "32",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "command_failed"
    assert (state := hass.states.get(CHARGING_CURRENT_ENTITY_ID))
    assert state.state == "13"


@pytest.mark.parametrize(
    ("ampere", "expected_state"),
    [
        (32, "32"),
        (16, STATE_UNKNOWN),
        (None, STATE_UNKNOWN),
    ],
)
async def test_select_updates_from_vehicle(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    ampere: int | None,
    expected_state: str,
) -> None:
    """Test the select follows the charging current reported by the vehicle."""
    await setup_integration(hass, mock_config_entry)

    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    vehicle.charging.settings.max_charge_current_ac_ampere = ampere
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(CHARGING_CURRENT_ENTITY_ID))
    assert state.state == expected_state
