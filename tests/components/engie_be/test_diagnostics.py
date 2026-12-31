"""Test the diagnostics of the ENGIE Belgium integration."""

from datetime import datetime
from unittest.mock import MagicMock

from aioengiebelgium import (
    EngieBeCommunicationError,
    EpexGranularity,
    EpexPayload,
    FeatureFlag,
    MonthlyPeaks,
    TouSchedule,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.engie_be.const import BRUSSELS_TIME_ZONE
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .conftest import (
    build_bi_horaire_tou_schedule,
    build_epex_payload,
    build_happy_hour_event,
    build_happy_hours_flag,
    build_monthly_peaks,
    build_peak,
    build_solar_forecasts,
    build_tou_schedules,
    setup_dynamic_entry,
    setup_entry,
)


def _build_payload_without_final_quarter(
    start: datetime, end: datetime, granularity: EpexGranularity
) -> EpexPayload:
    """Build a payload that drops the last quarter-hourly slot of the window."""
    payload = build_epex_payload(start, end, granularity)
    if granularity is not EpexGranularity.QUARTER_HOURLY:
        return payload
    return EpexPayload(slots=payload.slots[:-1], slot_duration=payload.slot_duration)


@pytest.mark.usefixtures("frozen_afternoon", "mock_engie_client")
async def test_diagnostics_fixed_tariff(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the diagnostics of a household on a fixed tariff."""
    await setup_entry(hass, mock_config_entry)

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(exclude=props("entry_id", "created_at", "modified_at"))


@pytest.mark.usefixtures("frozen_afternoon")
async def test_diagnostics_dynamic_tariff(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the diagnostics of a household on a dynamic tariff."""
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(exclude=props("entry_id", "created_at", "modified_at"))


@pytest.mark.usefixtures("frozen_afternoon")
async def test_diagnostics_happy_hours(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the diagnostics of a household enrolled in Happy Hours."""
    client = mock_engie_client.return_value
    client.async_get_feature_flag.return_value = build_happy_hours_flag(enrolled=True)
    client.async_get_happy_hour_event.return_value = build_happy_hour_event(
        (
            datetime(2026, 10, 3, 15, 0, tzinfo=BRUSSELS_TIME_ZONE),
            datetime(2026, 10, 3, 17, 0, tzinfo=BRUSSELS_TIME_ZONE),
        )
    )
    await setup_entry(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert [
        household["happy_hours"] for household in diagnostics["households"].values()
    ] == snapshot


@pytest.mark.usefixtures("frozen_afternoon")
async def test_diagnostics_solar_surplus(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test the diagnostics of a household with solar surplus forecasts."""
    client = mock_engie_client.return_value
    client.async_get_feature_flag.return_value = FeatureFlag(value=True)
    client.async_get_solar_surplus_forecasts.return_value = build_solar_forecasts()
    await setup_entry(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    (household,) = diagnostics["households"].values()
    assert household["solar_surplus"]["enabled"] is True
    assert list(household["solar_surplus"]["forecasts"].values()) == [
        {"day_count": 1, "slot_count": 4, "has_solar": True, "skipped_entries": 0}
    ]


@pytest.mark.usefixtures("frozen_afternoon")
async def test_diagnostics_setup_retry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the diagnostics of an entry whose first relations fetch failed."""
    mock_engie_client.return_value.async_get_customer_account_relations.side_effect = (
        EngieBeCommunicationError("boom")
    )
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(exclude=props("entry_id", "created_at", "modified_at"))


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    "failing_method",
    [
        pytest.param("async_get_prices", id="prices"),
        pytest.param("async_get_monthly_peaks", id="peaks"),
        pytest.param("async_get_tou_schedules", id="tou"),
        pytest.param("async_get_feature_flag", id="happy_hours"),
    ],
)
async def test_diagnostics_fetch_failure(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    snapshot: SnapshotAssertion,
    failing_method: str,
) -> None:
    """Test the diagnostics of a household whose prices or peaks fetch failed."""
    getattr(
        mock_engie_client.return_value, failing_method
    ).side_effect = EngieBeCommunicationError("boom")
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(exclude=props("entry_id", "created_at", "modified_at"))


@pytest.mark.usefixtures("frozen_afternoon")
async def test_diagnostics_no_peak_in_either_month(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the peaks diagnostics when neither this month nor last month has a peak."""
    mock_engie_client.return_value.async_get_monthly_peaks.side_effect = (
        lambda ban, year, month: build_monthly_peaks(year, month)
    )
    await setup_entry(hass, mock_config_entry)

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(exclude=props("entry_id", "created_at", "modified_at"))


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    ("year", "month"),
    [
        pytest.param(None, None, id="both-missing"),
        pytest.param(2026, None, id="month-missing"),
        pytest.param(None, 10, id="year-missing"),
    ],
)
async def test_diagnostics_peak_with_missing_month_metadata(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    snapshot: SnapshotAssertion,
    year: int | None,
    month: int | None,
) -> None:
    """Test the peaks diagnostics when the reported peak carries no year or month."""
    peak = build_peak(datetime(2026, 10, 15, 18, 0, tzinfo=BRUSSELS_TIME_ZONE))
    mock_engie_client.return_value.async_get_monthly_peaks.side_effect = (
        lambda ban, requested_year, requested_month: MonthlyPeaks(
            year=year,
            month=month,
            peak_of_the_month=peak,
            daily_peaks=(peak,),
        )
    )
    await setup_entry(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    (household,) = result["households"].values()
    assert household["peaks"] == snapshot()


@pytest.mark.usefixtures("frozen_afternoon")
async def test_diagnostics_epex_truncated_quarter_hour(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the diagnostics when the quarter-hourly slots end before the hourly ones."""
    mock_engie_client.return_value.async_get_epex_prices.side_effect = (
        _build_payload_without_final_quarter
    )
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(exclude=props("entry_id", "created_at", "modified_at"))


@pytest.mark.usefixtures("frozen_afternoon")
async def test_diagnostics_tou_without_injection_schedule(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the time-of-use diagnostics of a meter with only an offtake schedule."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_tou_schedules(
            supplier=TouSchedule(
                active_configuration_id="supplier-config-1",
                offtake=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert [
        household["tou"] for household in diagnostics["households"].values()
    ] == snapshot


@pytest.mark.usefixtures("frozen_afternoon")
async def test_diagnostics_tou_with_network_schedule(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the time-of-use diagnostics of a meter with a network schedule."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
                injection=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert [
        household["tou"] for household in diagnostics["households"].values()
    ] == snapshot
