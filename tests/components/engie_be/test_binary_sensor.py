"""Test the ENGIE Belgium binary sensor platform."""

from collections.abc import Callable
from datetime import date, datetime, timedelta
import logging
from unittest.mock import MagicMock, patch

from aioengiebelgium import (
    EngieBeCommunicationError,
    EngieBeEpexNotPublishedError,
    EpexGranularity,
    EpexPayload,
    EpexSlot,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.engie_be.const import (
    BRUSSELS_TIME_ZONE,
    DOMAIN,
    EPEX_SCAN_INTERVAL,
    HAPPY_HOURS_SCAN_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import (
    EPEX_CURRENT_HOUR_UNIQUE_ID,
    EPEX_TOMORROW_AVAILABLE_UNIQUE_ID,
    HAPPY_HOURS_ACTIVE_UNIQUE_ID,
    advance_time,
    build_epex_payload,
    build_feature_flag,
    build_happy_hour_event,
    build_happy_hour_window,
    get_entity_id,
    get_state,
    setup_dynamic_entry,
    setup_entry,
)


def _after_today(moment: datetime) -> bool:
    """Return True when the moment falls on a later Brussels day than today."""
    return (
        moment.astimezone(BRUSSELS_TIME_ZONE).date()
        > dt_util.now(BRUSSELS_TIME_ZONE).date()
    )


def build_epex_payload_without_tomorrow(
    start: datetime,
    end: datetime,
    granularity: EpexGranularity = EpexGranularity.HOURLY,
) -> EpexPayload:
    """Raise for any window after today and build a payload otherwise."""
    if _after_today(start):
        raise EngieBeEpexNotPublishedError("not published")
    return build_epex_payload(start, end, granularity)


def build_epex_payload_with_partial_tomorrow(
    start: datetime,
    end: datetime,
    granularity: EpexGranularity = EpexGranularity.HOURLY,
) -> EpexPayload:
    """Return one slot for tomorrow windows and a full payload otherwise."""
    if _after_today(start):
        payload = build_epex_payload(start, end, granularity)
        return EpexPayload(slots=payload.slots[:1], slot_duration=payload.slot_duration)
    return build_epex_payload(start, end, granularity)


def _window_slots(
    start: datetime, end: datetime, slot_minutes: int
) -> tuple[EpexSlot, ...]:
    """Build slots of a hardcoded length tiling the given window."""
    window_minutes = int((end - start).total_seconds() // 60)
    return tuple(
        EpexSlot(
            start=moment,
            end=moment + timedelta(minutes=slot_minutes),
            value_eur_per_kwh=0.1,
        )
        for moment in (
            start + timedelta(minutes=offset)
            for offset in range(0, window_minutes, slot_minutes)
        )
    )


_REAL_SLOT_MINUTES = {
    EpexGranularity.HOURLY: 60,
    EpexGranularity.QUARTER_HOURLY: 15,
}


def _payloads_with_tomorrow_slot_lengths(
    tomorrow_hourly_minutes: int, tomorrow_quarter_minutes: int
) -> Callable[..., EpexPayload]:
    """Return an EPEX side effect tiling today with real slot lengths and tomorrow with the given ones."""

    def _payload(
        start: datetime,
        end: datetime,
        granularity: EpexGranularity = EpexGranularity.HOURLY,
    ) -> EpexPayload:
        """Tile the requested window, judging tomorrow by the given slot lengths."""
        if _after_today(start):
            slot_minutes = (
                tomorrow_hourly_minutes
                if granularity is EpexGranularity.HOURLY
                else tomorrow_quarter_minutes
            )
        else:
            slot_minutes = _REAL_SLOT_MINUTES[granularity]
        return EpexPayload(
            slots=_window_slots(start, end, slot_minutes),
            slot_duration=timedelta(minutes=slot_minutes),
        )

    return _payload


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    ("tomorrow_hourly_minutes", "tomorrow_quarter_minutes", "expected"),
    [
        pytest.param(60, 15, STATE_ON, id="real-slot-lengths"),
        pytest.param(45, 15, STATE_OFF, id="wrong-hourly-slot-length"),
        pytest.param(60, 20, STATE_OFF, id="wrong-quarter-slot-length"),
    ],
)
async def test_tomorrow_available_with_hardcoded_slot_lengths(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    tomorrow_hourly_minutes: int,
    tomorrow_quarter_minutes: int,
    expected: str,
) -> None:
    """Test tomorrow availability is judged against the real granularity slot lengths."""
    mock_engie_client.return_value.async_get_epex_prices.side_effect = (
        _payloads_with_tomorrow_slot_lengths(
            tomorrow_hourly_minutes, tomorrow_quarter_minutes
        )
    )
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    state = get_state(
        hass,
        entity_registry,
        Platform.BINARY_SENSOR,
        EPEX_TOMORROW_AVAILABLE_UNIQUE_ID,
    )
    assert state.state == expected


@pytest.mark.usefixtures("frozen_afternoon")
async def test_tomorrow_prices_not_published(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the binary sensor is off while tomorrow's prices are unpublished."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.engie_be")
    mock_engie_client.return_value.async_get_epex_prices.side_effect = (
        build_epex_payload_without_tomorrow
    )
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)
    entity_id = get_entity_id(
        entity_registry, Platform.BINARY_SENSOR, EPEX_TOMORROW_AVAILABLE_UNIQUE_ID
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF

    current_state = get_state(
        hass, entity_registry, Platform.SENSOR, EPEX_CURRENT_HOUR_UNIQUE_ID
    )
    assert float(current_state.state) == pytest.approx(0.15)
    assert "Fetching EPEX prices for 2026-10-04 failed" in caplog.text


@pytest.mark.usefixtures("frozen_afternoon")
async def test_tomorrow_prices_partial(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the binary sensor stays off until tomorrow is fully covered."""
    mock_engie_client.return_value.async_get_epex_prices.side_effect = (
        build_epex_payload_with_partial_tomorrow
    )
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)
    entity_id = get_entity_id(
        entity_registry, Platform.BINARY_SENSOR, EPEX_TOMORROW_AVAILABLE_UNIQUE_ID
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF

    client = mock_engie_client.return_value
    call_count = client.async_get_epex_prices.call_count
    client.async_get_epex_prices.side_effect = build_epex_payload
    freezer.tick(EPEX_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert client.async_get_epex_prices.call_count == call_count + 2

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON


@pytest.mark.usefixtures("frozen_afternoon")
async def test_tomorrow_prices_unavailable_when_fetch_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the binary sensor is unavailable when the EPEX fetch fails at setup."""
    mock_engie_client.return_value.async_get_epex_prices.side_effect = (
        EngieBeCommunicationError("boom")
    )
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    entity_id = get_entity_id(
        entity_registry, Platform.BINARY_SENSOR, EPEX_TOMORROW_AVAILABLE_UNIQUE_ID
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("frozen_afternoon")
async def test_tomorrow_prices_with_stretched_slot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the binary sensor stays off when a slot of tomorrow has the wrong length."""

    def _stretched_tomorrow(
        start: datetime,
        end: datetime,
        granularity: EpexGranularity = EpexGranularity.HOURLY,
    ) -> EpexPayload:
        """Merge the last two slots of tomorrow into one double length slot."""
        payload = build_epex_payload(start, end, granularity)
        if start.astimezone(BRUSSELS_TIME_ZONE).date() != date(2026, 10, 4):
            return payload
        *head, before_last, last = payload.slots
        merged = EpexSlot(
            start=before_last.start,
            end=last.end,
            value_eur_per_kwh=before_last.value_eur_per_kwh,
        )
        return EpexPayload(slots=(*head, merged), slot_duration=payload.slot_duration)

    mock_engie_client.return_value.async_get_epex_prices.side_effect = (
        _stretched_tomorrow
    )
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)
    entity_id = get_entity_id(
        entity_registry, Platform.BINARY_SENSOR, EPEX_TOMORROW_AVAILABLE_UNIQUE_ID
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("frozen_afternoon")
async def test_binary_sensors_snapshot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the binary sensors of a household with a dynamic tariff."""
    with patch(
        "homeassistant.components.engie_be._PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    ("window_offsets", "expected_state"),
    [
        pytest.param([], STATE_OFF, id="no-windows"),
        pytest.param([(-1, 1)], STATE_ON, id="inside-window"),
        pytest.param([(2, 4)], STATE_OFF, id="outside-window"),
        pytest.param([(-3, -1), (2, 4)], STATE_OFF, id="between-windows"),
        pytest.param([(-3, -1), (-1, 1)], STATE_ON, id="second-window-active"),
    ],
)
async def test_happy_hours_active_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    window_offsets: list[tuple[int, int]],
    expected_state: str,
) -> None:
    """Test the Happy Hours binary sensor state for various window configurations."""
    now = dt_util.now(BRUSSELS_TIME_ZONE)
    windows = tuple(
        build_happy_hour_window(
            now + timedelta(hours=start), now + timedelta(hours=end)
        )
        for start, end in window_offsets
    )
    mock_engie_client.return_value.async_get_happy_hour_event.return_value = (
        build_happy_hour_event(*windows)
    )
    await setup_entry(hass, mock_config_entry)

    state = get_state(
        hass, entity_registry, Platform.BINARY_SENSOR, HAPPY_HOURS_ACTIVE_UNIQUE_ID
    )
    assert state.state == expected_state


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_flips_at_window_boundary(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Happy Hours binary sensor flips at the exact window boundary.

    Both boundaries fall before the first hourly poll, so only the boundary
    callbacks can flip the state.
    """
    now = dt_util.now(BRUSSELS_TIME_ZONE)
    window_start = now + timedelta(minutes=20)
    window_end = now + timedelta(minutes=40)
    mock_engie_client.return_value.async_get_happy_hour_event.return_value = (
        build_happy_hour_event(build_happy_hour_window(window_start, window_end))
    )
    await setup_entry(hass, mock_config_entry)
    entity_id = get_entity_id(
        entity_registry, Platform.BINARY_SENSOR, HAPPY_HOURS_ACTIVE_UNIQUE_ID
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF

    freezer.move_to(window_start)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON

    freezer.move_to(window_end)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_not_created_when_not_enrolled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the Happy Hours binary sensor is not created when not enrolled."""
    mock_engie_client.return_value.async_get_feature_flag.return_value = (
        build_feature_flag(False)
    )
    await setup_entry(hass, mock_config_entry)

    assert (
        entity_registry.async_get_entity_id(
            Platform.BINARY_SENSOR, DOMAIN, HAPPY_HOURS_ACTIVE_UNIQUE_ID
        )
        is None
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_appears_on_enrolment(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Happy Hours binary sensor appears when enrolment flips to True."""
    client = mock_engie_client.return_value
    client.async_get_feature_flag.return_value = build_feature_flag(False)
    await setup_entry(hass, mock_config_entry)

    assert (
        entity_registry.async_get_entity_id(
            Platform.BINARY_SENSOR, DOMAIN, HAPPY_HOURS_ACTIVE_UNIQUE_ID
        )
        is None
    )

    client.async_get_feature_flag.return_value = build_feature_flag(True)
    await advance_time(hass, freezer, HAPPY_HOURS_SCAN_INTERVAL)

    state = get_state(
        hass, entity_registry, Platform.BINARY_SENSOR, HAPPY_HOURS_ACTIVE_UNIQUE_ID
    )
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_disappears_on_unenrolment(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Happy Hours binary sensor disappears when enrolment flips to False."""
    client = mock_engie_client.return_value
    client.async_get_feature_flag.return_value = build_feature_flag(True)
    await setup_entry(hass, mock_config_entry)

    assert (
        entity_registry.async_get_entity_id(
            Platform.BINARY_SENSOR, DOMAIN, HAPPY_HOURS_ACTIVE_UNIQUE_ID
        )
        is not None
    )

    client.async_get_feature_flag.return_value = build_feature_flag(False)
    freezer.tick(HAPPY_HOURS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            Platform.BINARY_SENSOR, DOMAIN, HAPPY_HOURS_ACTIVE_UNIQUE_ID
        )
        is None
    )
