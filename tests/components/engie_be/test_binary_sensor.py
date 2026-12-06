"""Test the ENGIE Belgium binary sensor platform."""

from datetime import date, datetime, time, timedelta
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
    EPEX_SCAN_INTERVAL,
)
from homeassistant.components.engie_be.coordinator import epex_slots_cover_day
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import (
    EPEX_CURRENT_HOUR_UNIQUE_ID,
    EPEX_TOMORROW_AVAILABLE_UNIQUE_ID,
    build_epex_payload,
    get_entity_id,
    get_state,
    setup_dynamic_entry,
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


def _day_slots(day: date, slot_minutes: int) -> tuple[EpexSlot, ...]:
    """Build slots of a hardcoded length tiling one Brussels calendar day."""
    start = datetime.combine(day, time(), tzinfo=BRUSSELS_TIME_ZONE)
    return tuple(
        EpexSlot(
            start=moment,
            end=moment + timedelta(minutes=slot_minutes),
            value_eur_per_kwh=0.1,
        )
        for moment in (
            start + timedelta(minutes=offset)
            for offset in range(0, 24 * 60, slot_minutes)
        )
    )


@pytest.mark.parametrize(
    ("granularity", "slot_minutes", "expected"),
    [
        pytest.param(EpexGranularity.HOURLY, 60, True, id="hourly-slots"),
        pytest.param(
            EpexGranularity.QUARTER_HOURLY, 15, True, id="quarter-hourly-slots"
        ),
        pytest.param(EpexGranularity.HOURLY, 45, False, id="wrong-slot-length"),
    ],
)
def test_epex_slots_cover_day_with_hardcoded_slot_lengths(
    granularity: EpexGranularity, slot_minutes: int, expected: bool
) -> None:
    """Test day coverage is judged against the real granularity slot lengths."""
    day = date(2026, 10, 15)
    assert (
        epex_slots_cover_day(_day_slots(day, slot_minutes), day, granularity)
        is expected
    )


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
