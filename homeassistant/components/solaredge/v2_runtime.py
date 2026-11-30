"""Basic V2 cadence constants and stored-state helpers shared by the V2 flow."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
import itertools
from typing import Any, override
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import ClientSession
from aiosolaredge.v2 import (
    AbstractAuth,
    BatteryEnergy,
    InvalidResponseError,
    Inventory,
    Overview,
    Reading,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

HOUR = timedelta(hours=1)
WINDOW = timedelta(days=32)
MAX_CALLS = 1500
PERIODS = {
    "energy_today": "day",
    "energy_this_month": "month",
    "energy_this_year": "year",
    "production_energy": "day",
    "purchased_energy": "day",
    "consumption_energy": "day",
    "selfconsumption_energy": "day",
    "feedin_energy": "day",
    "storage_charge_energy": "day",
    "storage_discharge_energy": "day",
}


INVENTORY = ("inverters", "meters", "batteries", "gateways")
# Device fields kept in the stored inventory, so a change can be detected.
_DEVICE_FIELDS = (
    "serialNumber",
    "manufacturer",
    "model",
    "firmware",
    "nameplate",
    "type",
    "active",
    "meterType",
    "form",
)
POWER_WINDOW = timedelta(hours=2)


class BudgetAuth(AbstractAuth):
    """Reserve shared budget before every request, then supply the token."""

    def __init__(
        self,
        session: ClientSession,
        access_token: Callable[[], Awaitable[str]],
        reserve: Callable[[], Awaitable[None]],
    ) -> None:
        """Initialize with the token source and the budget reservation."""
        super().__init__(session)
        self._access_token = access_token
        self._reserve = reserve

    @override
    async def async_get_access_token(self) -> str:
        """Reserve first, so the token is fresh when the request is sent."""
        await self._reserve()
        return await self._access_token()


def period_start(now: datetime, zone: str, period: str) -> datetime:
    """Calendar boundaries in the site's zone, not the HA server's zone."""
    if period not in ("day", "month", "year"):
        raise ValueError("Unknown calendar period")
    start = now.astimezone(ZoneInfo(zone)).replace(
        hour=0, minute=0, second=0, microsecond=0, fold=0
    )
    if period != "day":
        start = start.replace(day=1)
    if period == "year":
        start = start.replace(month=1)
    return start


def inventory_state(inventory: Inventory) -> dict[str, list[dict[str, Any]]]:
    """Store the inventory as allowlisted device fields by type."""
    return {
        key: [
            {name: device.raw[name] for name in _DEVICE_FIELDS if name in device.raw}
            for device in getattr(inventory, key)
        ]
        for key in INVENTORY
    }


def latest_power(samples: list[Reading], now: datetime) -> Reading:
    """Use the newest 15-minute average; a newest null stays null."""
    if not samples:
        raise InvalidResponseError("No power samples")
    reading = samples[-1]
    if reading.timestamp > now or now - reading.timestamp > POWER_WINDOW:
        raise InvalidResponseError("Power sample outside requested window")
    return reading


def overview_readings(
    overview: Overview, period: str, now: datetime
) -> dict[str, Reading]:
    """Map calendar totals to sensor keys; the range end is the timestamp."""
    production = overview.production
    consumption = overview.consumption
    total = production.total if production else None
    key = "energy_today" if period == "day" else f"energy_this_{period}"
    values = {key: total}
    if period == "day":
        values.update(
            production_energy=total,
            purchased_energy=consumption.from_grid if consumption else None,
            consumption_energy=consumption.total if consumption else None,
            selfconsumption_energy=(
                production.to_self_consumption if production else None
            ),
            feedin_energy=production.to_grid if production else None,
        )
    return {name: Reading(value, now) for name, value in values.items()}


def storage_daily(
    counters: dict[str, BatteryEnergy],
    serials: list[str],
    start: datetime,
    now: datetime,
) -> dict[str, Reading]:
    """Observed first-to-last daily counter deltas; missing values stay None.

    Raises InvalidResponseError for batteries outside the inventory, samples
    outside the day or duplicated, and counter resets.
    """
    serials = list(dict.fromkeys(serials))
    if set(counters).difference(serials):
        # Do not invent inventory from telemetry; wait for the inventory cadence.
        raise InvalidResponseError("Storage membership requires inventory")
    result: dict[str, Reading] = {}
    for serial, battery in counters.items():
        for key, samples in (
            ("charge", battery.charged),
            ("discharge", battery.discharged),
        ):
            if samples and (
                samples[0].timestamp < start
                or samples[-1].timestamp > now
                or any(
                    a.timestamp == b.timestamp for a, b in itertools.pairwise(samples)
                )
            ):
                raise InvalidResponseError("Invalid battery sample window")
            observed = [s.value for s in samples if s.value is not None]
            if any(after < before for before, after in itertools.pairwise(observed)):
                raise InvalidResponseError("Battery counter reset")
            value = None
            if (
                len(samples) >= 2
                and samples[0].value is not None
                and samples[-1].value is not None
            ):
                value = samples[-1].value - samples[0].value
            result[f"{serial}_battery_{key}_energy"] = Reading(
                value, samples[-1].timestamp if samples else now
            )
    for key in ("charge", "discharge"):
        readings = [
            result.setdefault(f"{serial}_battery_{key}_energy", Reading(None, now))
            for serial in serials
        ]
        values = [reading.value for reading in readings if reading.value is not None]
        result[f"storage_{key}_energy"] = Reading(
            sum(values) if readings and len(values) == len(readings) else None,
            min((reading.timestamp for reading in readings), default=now),
        )
    return result


def safe_metadata(data: dict) -> dict:
    """Allowlist metadata; never persist owner contacts, location or notes."""
    result = {
        key: data[key]
        for key in (
            "siteId",
            "name",
            "peakPower",
            "activationStatus",
            "installationDate",
            "lastUpdateTime",
        )
        if key in data
    }
    zone = (
        data.get("location", {}).get("timezone")
        if isinstance(data.get("location"), dict)
        else None
    )
    if isinstance(zone, str):
        try:
            ZoneInfo(zone)
        except ValueError, ZoneInfoNotFoundError:
            pass
        else:
            result["timezone"] = zone
    return result


async def async_repair_authorization(
    hass: HomeAssistant, entry_id: str, metadata: dict
) -> None:
    """Make only an explicitly repaired auth-failed batch eligible again.

    Never touch shared reservations/provider pauses or unrelated outage schedules.
    """
    store: Store[dict[str, Any]] = Store(hass, 1, f"solaredge.v2.{entry_id}")
    if (state := await store.async_load()) and (
        jobs := state.pop("auth_failed_jobs", None)
    ):
        state.update(next_poll=0, failed=False)
        for key in jobs:
            state["due"][key] = 0
        # The successful native flow just performed this budgeted site request.
        # Reuse it rather than spending an eleventh rolling-minute reservation;
        # it is current evidence, so an earlier metadata denial no longer applies.
        state["metadata"] = metadata
        state.get("permissions", {}).pop("metadata", None)
        state["due"]["metadata"] = (dt_util.utcnow() + HOUR * 168).timestamp()
        await store.async_save(state)
