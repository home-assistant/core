"""Test number platform for Nintendo Parental Controls."""

from unittest.mock import AsyncMock, patch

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
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

ENTITY_ID = "number.home_assistant_test_max_screentime_today"


async def test_number(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test number platform."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.NUMBER],
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("value", [-1, 0, 15, 120, 360])
async def test_set_number(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    value: int,
) -> None:
    """Test setting no limit or a limit in steps of 15 minutes."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.NUMBER],
    ):
        await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        service_data={NumberServiceArgument.VALUE: value},
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_nintendo_device.update_max_daily_playtime.assert_awaited_once_with(
        minutes=value
    )


@pytest.mark.parametrize(
    ("value", "shown_value"),
    [(1, "1"), (14, "14"), (35, "35"), (15.5, "15.5"), (359, "359")],
)
async def test_set_number_not_a_step_of_15(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    value: float,
    shown_value: str,
) -> None:
    """Test limits that break Nintendo's app are refused."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.NUMBER],
    ):
        await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            service_data={NumberServiceArgument.VALUE: value},
            target={TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert err.value.translation_key == "invalid_max_screentime"
    assert err.value.translation_placeholders == {"value": shown_value, "step": "15"}
    mock_nintendo_device.update_max_daily_playtime.assert_not_awaited()
