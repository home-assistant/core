"""Tests Starlink time entities."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from starlink_grpc import GrpcError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.time import (
    DOMAIN as TIME_DOMAIN,
    TimeService,
    TimeServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

ENTITY_ID = "time.starlink_sleep_start"
END_ENTITY_ID = "time.starlink_sleep_end"
SET_SLEEP_CONFIG_TARGET = (
    "homeassistant.components.starlink.coordinator.set_sleep_config"
)


@pytest.mark.freeze_time("2026-06-01 12:00:00+00:00")
@pytest.mark.parametrize(
    "sleep_config",
    [pytest.param([0, 60, True], id="sleep_enabled")],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_unavailable_on_update_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_sleep_config: MagicMock,
) -> None:
    """Test the time entity is unavailable while the coordinator update fails."""
    assert hass.states.get(ENTITY_ID).state == "17:00:00"

    mock_sleep_config.side_effect = GrpcError("error")
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_sleep_config.side_effect = None
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY_ID).state == "17:00:00"


@pytest.mark.freeze_time("2026-06-01 12:00:00+00:00")
@pytest.mark.parametrize(
    ("sleep_config", "entity_id", "value", "expected_call"),
    [
        # Times are local (UTC-7 in June); the dish stores UTC minutes.
        pytest.param([0, 60, True], ENTITY_ID, "18:00:00", (60, 60, True), id="start"),
        pytest.param(
            [0, 60, True], END_ENTITY_ID, "19:00:00", (0, 120, True), id="end"
        ),
        pytest.param(
            [600, 60, True],
            END_ENTITY_ID,
            "02:00:00",
            (600, 1380, True),
            id="end_next_day",
        ),
    ],
    indirect=["sleep_config"],
)
async def test_set_sleep_time(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_id: str,
    value: str,
    expected_call: tuple[int, int, bool],
) -> None:
    """Test setting the sleep start and end updates the dish's schedule."""
    with patch(SET_SLEEP_CONFIG_TARGET) as mock_set_sleep_config:
        await hass.services.async_call(
            TIME_DOMAIN,
            TimeService.SET_VALUE,
            {TargetKey.ENTITY_ID: entity_id, TimeServiceArgument.TIME: value},
            blocking=True,
        )

    mock_set_sleep_config.assert_called_once_with(
        *expected_call, init_integration.runtime_data.channel_context
    )


@pytest.mark.parametrize(
    "sleep_config",
    [pytest.param([0, 60, True], id="sleep_enabled")],
    indirect=True,
)
@pytest.mark.parametrize("entity_id", [ENTITY_ID, END_ENTITY_ID])
@pytest.mark.usefixtures("init_integration")
async def test_set_sleep_time_error(hass: HomeAssistant, entity_id: str) -> None:
    """Test a communication error is raised as HomeAssistantError."""
    with (
        patch(SET_SLEEP_CONFIG_TARGET, side_effect=GrpcError("error")),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            TIME_DOMAIN,
            TimeService.SET_VALUE,
            {TargetKey.ENTITY_ID: entity_id, TimeServiceArgument.TIME: "18:00:00"},
            blocking=True,
        )


@pytest.mark.freeze_time("2026-06-01 12:00:00+00:00")
@pytest.mark.parametrize(
    "sleep_config",
    [pytest.param([0, 60, True], id="sleep_enabled")],
    indirect=True,
)
async def test_all_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all time entities."""
    with patch("homeassistant.components.starlink.PLATFORMS", [Platform.TIME]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.freeze_time("2026-06-01 12:00:00+00:00")
@pytest.mark.parametrize(
    "sleep_config",
    # Starts at 23:00 UTC and lasts 2 hours, so it ends at 01:00 UTC.
    [pytest.param([1380, 120, True], id="ends_next_day")],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_sleep_end_after_midnight(hass: HomeAssistant) -> None:
    """Test the sleep end of a schedule that runs past midnight UTC."""
    # Times are local (UTC-7 in June).
    assert hass.states.get(ENTITY_ID).state == "16:00:00"
    assert hass.states.get(END_ENTITY_ID).state == "18:00:00"
