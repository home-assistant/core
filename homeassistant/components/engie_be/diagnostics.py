"""Diagnostics support for the ENGIE Belgium integration."""

from datetime import timedelta
import hashlib
from typing import TYPE_CHECKING, Any

from aioengiebelgium import (
    EpexGranularity,
    MonthlyPeaks,
    Peak,
    TouDirectionSchedule,
    TouGridMeterSchedule,
    TouSchedule,
    bare_ean,
)

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_EMAIL
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import BRUSSELS_TIME_ZONE, CONF_REFRESH_TOKEN
from .coordinator import (
    EngieBeEpexCoordinator,
    EngieBeHappyHoursCoordinator,
    EngieBePeaksCoordinator,
    EngieBePricesData,
    EngieBeSolarSurplusCoordinator,
    EngieBeTouCoordinator,
    epex_day_available,
    epex_slots_for_day,
)

if TYPE_CHECKING:
    from . import EngieBeConfigEntry, EngieBeHouseholdCoordinators

TO_REDACT = {
    CONF_ACCESS_TOKEN,
    CONF_EMAIL,
    CONF_REFRESH_TOKEN,
    "title",
    "unique_id",
}


def _hashed_identifier(identifier: str) -> str:
    """Return a short hash that hides an identifier but keeps households and meters apart."""
    return f"**REDACTED_{hashlib.sha256(identifier.encode()).hexdigest()[:16]}"


def _peak_diagnostics(peak: Peak) -> dict[str, float | str | None]:
    """Return the diagnostics of one capacity tariff peak."""
    return {
        "power_kw": peak.peak_kw,
        "energy_kwh": peak.peak_kwh,
        "start": peak.start.isoformat(),
        "end": peak.end.isoformat(),
    }


def _monthly_peaks_diagnostics(monthly: MonthlyPeaks) -> dict[str, Any]:
    """Return the diagnostics of one month of capacity tariff peaks."""
    return {
        "year": monthly.year,
        "month": monthly.month,
        "peak_of_the_month": (
            _peak_diagnostics(monthly.peak_of_the_month)
            if monthly.peak_of_the_month is not None
            else None
        ),
        "daily_peaks": [_peak_diagnostics(peak) for peak in monthly.daily_peaks],
        "skipped_entries": monthly.skipped_entries,
        "previous_peak_of_the_month": (
            _peak_diagnostics(monthly.previous_peak_of_the_month)
            if monthly.previous_peak_of_the_month is not None
            else None
        ),
    }


def _peaks_diagnostics(peaks: EngieBePeaksCoordinator) -> dict[str, Any]:
    """Return the diagnostics of the capacity tariff peaks coordinator."""
    data = peaks.data
    return {
        "last_update_success": peaks.last_update_success,
        "update_interval": str(peaks.update_interval),
        "monthly": (
            _monthly_peaks_diagnostics(data.monthly) if data is not None else None
        ),
        "previous_month": (
            _monthly_peaks_diagnostics(data.previous_month)
            if data is not None and data.previous_month is not None
            else None
        ),
        "peak_month": data.peak_month if data is not None else None,
        "is_fallback": data.is_fallback if data is not None else None,
    }


def _tou_slot_codes(direction: TouDirectionSchedule | None) -> list[str] | None:
    """Return the distinct slot codes of one direction, or None without a schedule."""
    if direction is None:
        return None
    return sorted(
        {
            slot.slot_code
            for weekday in range(7)
            for slot in direction.slots_for_weekday(weekday)
        }
    )


def _tou_schedule_diagnostics(schedule: TouSchedule | None) -> dict[str, Any] | None:
    """Return the diagnostics of one time-of-use schedule, or None without one."""
    if schedule is None:
        return None
    return {
        "active_configuration_id": schedule.active_configuration_id,
        "offtake_slot_codes": _tou_slot_codes(schedule.offtake),
        "injection_slot_codes": _tou_slot_codes(schedule.injection),
    }


def _tou_meter_diagnostics(meter: TouGridMeterSchedule) -> dict[str, Any]:
    """Return the diagnostics of one grid meter's supplier and network schedules."""
    return {
        "supplier": _tou_schedule_diagnostics(meter.supplier),
        "dgo_tgo": _tou_schedule_diagnostics(meter.dgo_tgo),
    }


def _tou_diagnostics(tou: EngieBeTouCoordinator) -> dict[str, Any]:
    """Return the diagnostics of the time-of-use schedules coordinator."""
    data = tou.data
    return {
        "last_update_success": tou.last_update_success,
        "update_interval": str(tou.update_interval),
        "meters": (
            {
                _hashed_identifier(bare_ean(ean)): _tou_meter_diagnostics(meter)
                for ean, meter in data.meters.items()
            }
            if data is not None
            else None
        ),
    }


def _happy_hours_diagnostics(
    happy_hours: EngieBeHappyHoursCoordinator,
) -> dict[str, Any]:
    """Return the diagnostics of the Happy Hours coordinator."""
    data = happy_hours.data
    return {
        "last_update_success": happy_hours.last_update_success,
        "update_interval": str(happy_hours.update_interval),
        "enrolled": data.enrolled if data is not None else None,
        "windows": (
            [
                {"start": window.start.isoformat(), "end": window.end.isoformat()}
                for window in data.event.windows
            ]
            if data is not None
            else None
        ),
        "skipped_entries": data.event.skipped_entries if data is not None else None,
    }


def _solar_surplus_diagnostics(
    solar_surplus: EngieBeSolarSurplusCoordinator,
) -> dict[str, Any]:
    """Return the diagnostics of the solar surplus coordinator."""
    data = solar_surplus.data
    return {
        "last_update_success": solar_surplus.last_update_success,
        "update_interval": str(solar_surplus.update_interval),
        "enabled": data.enabled if data is not None else None,
        "forecasts": (
            {
                _hashed_identifier(bare_ean(ean)): {
                    "day_count": len(forecast.forecasts),
                    "slot_count": len(forecast.all_slots()),
                    "has_solar": forecast.has_solar(),
                    "skipped_entries": forecast.skipped_entries,
                }
                for ean, forecast in data.forecasts.items()
            }
            if data is not None
            else None
        ),
    }


def _household_diagnostics(
    household: EngieBeHouseholdCoordinators,
) -> dict[str, Any]:
    """Return the diagnostics of one business agreement."""
    prices = household.prices
    prices_data: EngieBePricesData | None = prices.data
    slots: dict[str, dict[str, dict[str, dict[str, float | None]]]] = {}
    for (ean, direction, slot_code), price_slot in (
        prices_data.slots.items() if prices_data is not None else ()
    ):
        per_ean = slots.setdefault(_hashed_identifier(bare_ean(ean)), {})
        per_direction = per_ean.setdefault(direction, {})
        per_direction[slot_code] = {
            "price_value": price_slot.price_value,
            "price_value_excl_vat": price_slot.price_value_excl_vat,
        }
    return {
        "ean_count": len(prices_data.eans) if prices_data is not None else None,
        "is_dynamic": household.is_dynamic,
        "last_update_success": prices.last_update_success,
        "update_interval": str(prices.update_interval),
        "energy_types": {
            _hashed_identifier(ean): energy_type
            for ean, energy_type in prices.ean_energy_types.items()
        },
        "slots": slots,
        "peaks": _peaks_diagnostics(household.peaks),
        "happy_hours": _happy_hours_diagnostics(household.happy_hours),
        "solar_surplus": _solar_surplus_diagnostics(household.solar_surplus),
        "tou": (_tou_diagnostics(household.tou) if household.tou is not None else None),
    }


def _epex_diagnostics(epex: EngieBeEpexCoordinator) -> dict[str, Any]:
    """Return the diagnostics of the EPEX day-ahead prices."""
    data = epex.data
    all_slots = [
        slot for granularity in EpexGranularity for slot in data.slots(granularity)
    ]
    first_slot_start = min((slot.start for slot in all_slots), default=None)
    last_slot_end = max((slot.end for slot in all_slots), default=None)
    today = dt_util.now(BRUSSELS_TIME_ZONE).date()
    today_prices: dict[str, dict[str, float | None]] = {}
    for granularity in EpexGranularity:
        values = [
            slot.value_eur_per_kwh
            for slot in epex_slots_for_day(data.slots(granularity), today)
        ]
        today_prices[granularity.name] = {
            "min": min(values) if values else None,
            "max": max(values) if values else None,
        }
    return {
        "last_update_success": epex.last_update_success,
        "update_interval": str(epex.update_interval),
        "slot_counts": {
            granularity.name: len(data.slots(granularity))
            for granularity in EpexGranularity
        },
        "first_slot_start": (
            first_slot_start.isoformat() if first_slot_start is not None else None
        ),
        "last_slot_end": (
            last_slot_end.isoformat() if last_slot_end is not None else None
        ),
        "today_available": epex_day_available(data, today),
        "tomorrow_available": epex_day_available(data, today + timedelta(days=1)),
        "today_prices": today_prices,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: EngieBeConfigEntry
) -> dict[str, Any]:
    """Return the diagnostics of a config entry."""
    if (runtime_data := getattr(entry, "runtime_data", None)) is None:
        return async_redact_data({"entry": entry.as_dict()}, TO_REDACT)
    epex = runtime_data.epex
    relations = runtime_data.relations
    return async_redact_data(
        {
            "entry": entry.as_dict(),
            "relations": {
                "last_update_success": relations.last_update_success,
                "agreement_count": len(relations.data),
                "any_agreements": relations.any_agreements,
            },
            "households": {
                _hashed_identifier(ban): _household_diagnostics(household)
                for ban, household in runtime_data.households.items()
            },
            "epex": _epex_diagnostics(epex) if epex is not None else None,
        },
        TO_REDACT,
    )
