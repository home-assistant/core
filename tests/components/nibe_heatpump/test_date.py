"""Test the Nibe Heat Pump date entities."""

from datetime import date
from typing import Any
from unittest.mock import AsyncMock, patch

from nibe.coil import CoilData
from nibe.exceptions import WriteException, WriteTimeoutException
from nibe.heatpump import Model
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.date import (
    DOMAIN as DATE_DOMAIN,
    DateService,
    DateServiceArgument,
)
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import MockConnection, async_add_model


@pytest.fixture(autouse=True)
async def fixture_single_platform():
    """Only allow this platform to load."""
    with patch("homeassistant.components.nibe_heatpump.PLATFORMS", [Platform.DATE]):
        yield


@pytest.mark.parametrize(
    ("model", "address", "entity_id", "value"),
    [
        (Model.F1255, 48044, "date.holiday_start_date_48044", date(2025, 6, 28)),
        (Model.F1255, 48045, "date.holiday_end_date_48045", date(2025, 7, 12)),
        (Model.F750, 48044, "date.holiday_start_date_48044", date(2007, 1, 1)),
        (Model.F750, 48045, "date.holiday_end_date_48045", None),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update(
    hass: HomeAssistant,
    model: Model,
    entity_id: str,
    address: int,
    value: Any,
    coils: dict[int, Any],
    snapshot: SnapshotAssertion,
) -> None:
    """Test reading of value."""
    coils[address] = value

    await async_add_model(hass, model)

    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state == snapshot


@pytest.mark.parametrize(
    ("model", "address", "entity_id"),
    [
        (Model.F1255, 48044, "date.holiday_start_date_48044"),
        (Model.F1255, 48045, "date.holiday_end_date_48045"),
        (Model.F750, 48044, "date.holiday_start_date_48044"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_value(
    hass: HomeAssistant,
    mock_connection: AsyncMock,
    model: Model,
    entity_id: str,
    address: int,
    coils: dict[int, Any],
) -> None:
    """Test setting of value."""
    coils[address] = date(2025, 6, 28)

    await async_add_model(hass, model)

    await hass.async_block_till_done()
    assert hass.states.get(entity_id)

    # Write value
    await hass.services.async_call(
        DATE_DOMAIN,
        DateService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: entity_id,
            DateServiceArgument.DATE: "2026-12-20",
        },
        blocking=True,
    )

    await hass.async_block_till_done()

    # Verify written
    args = mock_connection.write_coil.call_args
    assert args
    coil = args.args[0]
    assert isinstance(coil, CoilData)
    assert coil.coil.address == address
    assert coil.value == date(2026, 12, 20)
    assert hass.states.get(entity_id).state == "2026-12-20"


@pytest.mark.parametrize(
    ("exception", "translation_key", "translation_placeholders"),
    [
        (
            WriteTimeoutException("timeout writing"),
            "write_timeout",
            {"address": "48044"},
        ),
        (
            WriteException("failed"),
            "write_failed",
            {
                "address": "48044",
                "value": "2026-12-20",
                "error": "failed",
            },
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_value_fail(
    hass: HomeAssistant,
    mock_connection: AsyncMock,
    exception: Exception,
    translation_key: str,
    translation_placeholders: dict[str, Any],
    coils: dict[int, Any],
) -> None:
    """Test setting of value failing."""
    entity_id = "date.holiday_start_date_48044"
    coils[48044] = date(2025, 6, 28)

    await async_add_model(hass, Model.F1255)

    await hass.async_block_till_done()
    assert hass.states.get(entity_id)

    mock_connection.write_coil.side_effect = exception

    # Write value
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DATE_DOMAIN,
            DateService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: entity_id,
                DateServiceArgument.DATE: "2026-12-20",
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == "nibe_heatpump"
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == translation_placeholders


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_update_to_none(
    hass: HomeAssistant,
    mock_connection: MockConnection,
    coils: dict[int, Any],
) -> None:
    """Test an update without a date clears the value."""
    entity_id = "date.holiday_start_date_48044"
    coils[48044] = date(2025, 6, 28)

    await async_add_model(hass, Model.F1255)

    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "2025-06-28"

    mock_connection.mock_coil_update(48044, None)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_UNKNOWN
