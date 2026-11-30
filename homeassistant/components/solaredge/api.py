"""SolarEdge Developer Platform V2 adapter.

The aiosolaredge library holds the API protocol. This module adds Home
Assistant's quota-saving caching and reshapes the results into the V1 layout
the coordinators already use.
"""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import date, datetime, timedelta
import time
from typing import Any, override

from aiohttp import ClientError, ClientSession
from aiosolaredge.v2 import (
    AbstractAuth,
    AuthenticationError,
    BatteryEnergy,
    BatteryTelemetry,
    InvalidResponseError,
    MeterTelemetry,
    PermissionDeniedError,
    RateLimitError,
    Reading,
    Resolution,
    SolarEdgeV2 as SolarEdgeV2Client,
    SolarEdgeV2ConnectionError,
    SolarEdgeV2Error,
)

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util

from .const import TELEMETRY_CACHE_DURATION

type AccessTokenProvider = Callable[[], Awaitable[str]]


class SolarEdgeApiError(Exception):
    """Base SolarEdge API error."""


class SolarEdgeAuthError(ConfigEntryAuthFailed, SolarEdgeApiError):
    """SolarEdge authentication error."""


class SolarEdgeConnectionError(ClientError, SolarEdgeApiError):
    """SolarEdge connection error."""


class SolarEdgeNotFoundError(SolarEdgeApiError):
    """SolarEdge resource is not available for this site."""


class SolarEdgeRateLimitError(UpdateFailed, SolarEdgeApiError):
    """SolarEdge rate or credit limit error."""

    def __init__(self, *, retry_after: int | None, monthly_limit: bool) -> None:
        """Initialize the error."""
        super().__init__(
            "Monthly API credit limit reached"
            if monthly_limit
            else "API call rate limit reached"
        )
        self.retry_after = retry_after
        self.monthly_limit = monthly_limit


class _TokenAuth(AbstractAuth):
    """Pass Home Assistant's OAuth token to the library."""

    def __init__(
        self, session: ClientSession, access_token_provider: AccessTokenProvider
    ) -> None:
        """Initialize the auth."""
        super().__init__(session)
        self._access_token_provider = access_token_provider

    @override
    async def async_get_access_token(self) -> str:
        """Return a valid access token."""
        return await self._access_token_provider()


class SolarEdgeV2:
    """Client for the SolarEdge Developer Platform V2 API."""

    def __init__(
        self,
        session: ClientSession,
        access_token_provider: AccessTokenProvider,
    ) -> None:
        """Initialize the API client."""
        self._client = SolarEdgeV2Client(_TokenAuth(session, access_token_provider))
        self._cache: dict[str, tuple[float, Any]] = {}
        self._cache_locks: dict[str, asyncio.Lock] = {}
        self._monthly_limit_until: datetime | None = None
        self._meter_supported: bool | None = None
        self._lifetime_output: float | None = None
        self._lifetime_day: date | None = None
        self._lifetime_day_energy: float | None = None

    async def _request[T](self, request: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Run a library request and map its errors."""
        if (
            self._monthly_limit_until is not None
            and dt_util.now() < self._monthly_limit_until
        ):
            raise SolarEdgeRateLimitError(retry_after=None, monthly_limit=True)
        try:
            return await request()
        except ValueError as err:
            # The library rejects site IDs that are not numeric; no such site.
            raise SolarEdgeNotFoundError from err
        except (AuthenticationError, PermissionDeniedError) as err:
            raise SolarEdgeAuthError from err
        except RateLimitError as err:
            if not err.monthly_exhausted:
                raise SolarEdgeRateLimitError(
                    retry_after=(
                        None if err.retry_after is None else int(err.retry_after)
                    ),
                    monthly_limit=False,
                ) from err
            now = dt_util.now()
            self._monthly_limit_until = (
                now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                + timedelta(days=32)
            ).replace(day=1)
            raise SolarEdgeRateLimitError(
                retry_after=int((self._monthly_limit_until - now).total_seconds()),
                monthly_limit=True,
            ) from err
        except InvalidResponseError as err:
            raise SolarEdgeApiError("Unexpected API response") from err
        except SolarEdgeV2ConnectionError as err:
            raise SolarEdgeConnectionError from err
        except SolarEdgeV2Error as err:
            if err.http_status == 404:
                raise SolarEdgeNotFoundError from err
            raise SolarEdgeConnectionError from err

    async def _cached[T](
        self,
        cache_key: str,
        max_age: timedelta,
        request: Callable[[], Coroutine[Any, Any, T]],
    ) -> tuple[T, bool]:
        """Return a cached result and whether it was fetched from the API."""
        self._retire_obsolete_cache_keys(cache_key)
        async with self._cache_locks.setdefault(cache_key, asyncio.Lock()):
            now = time.monotonic()
            if (cached := self._cache.get(cache_key)) and now - cached[
                0
            ] < max_age.total_seconds():
                return cached[1], False
            result = await self._request(request)
            self._cache[cache_key] = (now, result)
            return result, True

    def _retire_obsolete_cache_keys(self, cache_key: str) -> None:
        """Retire dated cache entries replaced by a newer period."""
        parts = cache_key.split(":")
        if (
            parts[0] not in {"energy", "overview", "storage", "storage_energy"}
            or len(parts) < 3
        ):
            return
        family = ":".join(parts[:-1])
        for key in self._cache.keys() | self._cache_locks.keys():
            if key == cache_key or not key.startswith(f"{family}:"):
                continue
            lock = self._cache_locks.get(key)
            if lock is not None and lock.locked():
                continue
            self._cache.pop(key, None)
            self._cache_locks.pop(key, None)

    async def get_details(self, site_id: str) -> dict[str, Any]:
        """Return site details in the V1-compatible shape."""
        site, _ = await self._cached(
            f"details:{site_id}",
            timedelta(hours=24),
            lambda: self._client.site(site_id),
        )
        return {
            "details": {
                "id": str(site.site_id or site_id),
                "name": site.name,
                "status": site.activation_status,
                # V1 reported peak power in kW.
                "peakPower": (
                    None if site.peak_power is None else site.peak_power / 1000
                ),
                "installationDate": site.raw.get("installationDate"),
                "lastUpdateTime": site.raw.get("lastUpdateTime"),
                "type": site.raw.get("type"),
                "primaryModule": site.raw.get("primaryModule", {}),
            }
        }

    async def get_overview(self, site_id: str) -> dict[str, Any]:
        """Return site overview in the V1-compatible shape."""
        now = dt_util.now()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = day_start.replace(day=1)
        year_start = month_start.replace(month=1)

        daily, _ = await self._cached(
            f"overview:{site_id}:day:{day_start.date().isoformat()}",
            TELEMETRY_CACHE_DURATION,
            lambda: self._client.overview(site_id, day_start, now),
        )
        monthly = await self._period_energy(site_id, month_start, now, "month")
        yearly = await self._period_energy(site_id, year_start, now, "year")
        lifetime, lifetime_refreshed = await self._cached(
            f"lifetime:{site_id}",
            timedelta(hours=24),
            lambda: self._client.lifetime_energy(site_id),
        )
        meters = await self._meter_telemetry(site_id, now)

        daily_energy = daily.production.total if daily.production else None
        api_lifetime = lifetime.value
        if api_lifetime == 0 and any(
            (energy or 0) > 0 for energy in (daily_energy, monthly, yearly)
        ):
            api_lifetime = None
        lifetime_energy = self._estimated_lifetime_energy(
            api_lifetime,
            daily_energy,
            day_start.date(),
            lifetime_refreshed,
        )
        current_power = _latest_meter_value(meters, "production_power")
        if current_power is None:
            current_power = _latest(await self._site_power(site_id, now))
        return {
            "overview": {
                "lifeTimeData": {"energy": lifetime_energy},
                "lastYearData": {"energy": yearly},
                "lastMonthData": {"energy": monthly},
                "lastDayData": {"energy": daily_energy},
                "currentPower": {"power": current_power},
                "lastUpdateTime": lifetime.timestamp.isoformat(),
            }
        }

    def _estimated_lifetime_energy(
        self,
        api_lifetime: float | None,
        daily_energy: float | None,
        current_day: date,
        refreshed: bool,
    ) -> float | None:
        """Estimate lifetime energy between quota-saving API refreshes."""
        if api_lifetime is None:
            return self._lifetime_output

        if refreshed or self._lifetime_output is None:
            self._lifetime_output = max(self._lifetime_output or 0.0, api_lifetime)
            self._lifetime_day = current_day
            self._lifetime_day_energy = daily_energy
        elif daily_energy is not None:
            if self._lifetime_day != current_day:
                delta = daily_energy
            elif self._lifetime_day_energy is None:
                delta = 0.0
            else:
                delta = max(0.0, daily_energy - self._lifetime_day_energy)
            self._lifetime_output += delta
            self._lifetime_day = current_day
            self._lifetime_day_energy = daily_energy
        return self._lifetime_output

    async def _period_energy(
        self, site_id: str, start: datetime, end: datetime, period: str
    ) -> float | None:
        """Return total production energy for a time period, in Wh."""
        readings, _ = await self._cached(
            f"energy:{site_id}:{period}:{start.date().isoformat()}",
            timedelta(hours=24),
            lambda: self._client.energy(site_id, start, end, Resolution.TOTAL),
        )
        return _latest(readings)

    async def get_inventory(self, site_id: str) -> dict[str, Any]:
        """Return device inventory in the V1-compatible shape."""
        inventory, _ = await self._cached(
            f"devices:{site_id}",
            timedelta(hours=24),
            lambda: self._client.inventory(site_id),
        )
        result: dict[str, list[dict[str, Any]]] = {
            "inverters": [],
            "batteries": [],
            "meters": [],
            "gateways": [],
            "sensors": [],
        }
        for key in ("inverters", "batteries", "meters", "gateways"):
            seen: set[str] = set()
            for device in getattr(inventory, key):
                serial = device.serial_number
                # Virtual meters have no serial, and a physical meter is
                # listed once per role, so keep one entry per serial.
                if serial is None or serial in seen:
                    continue
                seen.add(serial)
                result[key].append({**device.raw, "SN": serial})
        return {"Inventory": result}

    async def _meter_telemetry(
        self, site_id: str, now: datetime
    ) -> dict[str, MeterTelemetry]:
        """Get the latest meter telemetry."""
        if self._meter_supported is False:
            return {}
        try:
            result, _ = await self._cached(
                f"meter:{site_id}",
                TELEMETRY_CACHE_DURATION,
                lambda: self._client.meter_telemetry(
                    site_id, now - timedelta(hours=1), now
                ),
            )
        except SolarEdgeNotFoundError:
            self._meter_supported = False
            return {}
        self._meter_supported = True
        return result

    async def _site_power(self, site_id: str, now: datetime) -> list[Reading]:
        """Get site production power when no meter reports it."""
        result, _ = await self._cached(
            f"power:{site_id}",
            TELEMETRY_CACHE_DURATION,
            lambda: self._client.power(site_id, now - timedelta(hours=1), now),
        )
        return result

    async def get_current_power_flow(self, site_id: str) -> dict[str, Any]:
        """Return meter telemetry in the V1 power-flow shape."""
        now = dt_util.now()
        meters = await self._meter_telemetry(site_id, now)
        storage: dict[str, BatteryTelemetry] = {}
        if (cached_inventory := self._cache.get(f"devices:{site_id}")) and (
            cached_inventory[1].batteries
        ):
            storage = await self._storage_telemetry(
                site_id,
                now.replace(hour=0, minute=0, second=0, microsecond=0),
                now,
            )
        production = _latest_meter_value(meters, "production_power")
        consumption = _latest_meter_value(meters, "consumption_power")
        imported = _latest_meter_value(meters, "import_power")
        exported = _latest_meter_value(meters, "export_power")
        if production is None:
            production = _latest(await self._site_power(site_id, now))

        net_grid = (
            (imported or 0.0) - (exported or 0.0)
            if imported is not None or exported is not None
            else None
        )
        exporting = net_grid is not None and net_grid < 0
        grid = abs(net_grid) if net_grid is not None else None
        connections = []
        if grid is not None:
            connections.append(
                {"from": "GRID", "to": "Load"}
                if not exporting
                else {"from": "PV", "to": "GRID"}
            )
        power_flow: dict[str, Any] = {
            "unit": "W",
            "connections": connections,
            "PV": {"status": "Active", "currentPower": production},
            "LOAD": {"status": "Active", "currentPower": consumption},
            "GRID": {"status": "Active", "currentPower": grid},
        }
        charge_power, discharge_power, state_of_energy = _latest_storage_values(storage)
        storage_power: float | None = None
        status: str | None = None
        if charge_power is not None or discharge_power is not None:
            net_storage = (discharge_power or 0.0) - (charge_power or 0.0)
            charging = net_storage < 0
            discharging = net_storage > 0
            storage_power = abs(net_storage)
            status = (
                "Charging" if charging else "Discharging" if discharging else "Idle"
            )
            if charging:
                power_flow["connections"].append({"from": "PV", "to": "STORAGE"})
            elif discharging:
                power_flow["connections"].append({"from": "STORAGE", "to": "Load"})
        if state_of_energy is not None or storage_power is not None:
            power_flow["STORAGE"] = {
                "status": status,
                "currentPower": storage_power,
                "chargeLevel": state_of_energy,
            }
        return {"siteCurrentPowerFlow": power_flow}

    async def get_energy_details(
        self,
        site_id: str,
        start: datetime,
        end: datetime,
        *,
        time_unit: str,
    ) -> dict[str, Any]:
        """Return overview totals in the V1 energy-details shape."""
        overview, _ = await self._cached(
            f"overview:{site_id}:day:{start.date().isoformat()}",
            TELEMETRY_CACHE_DURATION,
            lambda: self._client.overview(site_id, start, end),
        )
        production = overview.production
        consumption = overview.consumption
        values = {
            "Production": production.total if production else None,
            "SelfConsumption": production.to_self_consumption if production else None,
            "FeedIn": production.to_grid if production else None,
            "Purchased": consumption.from_grid if consumption else None,
            "Consumption": consumption.total if consumption else None,
        }
        return {
            "energyDetails": {
                "unit": "Wh",
                "meters": [
                    {
                        "type": meter_type,
                        "values": [{"date": end.isoformat(), "value": value}],
                    }
                    for meter_type, value in values.items()
                    if value is not None
                ],
            }
        }

    async def get_storage_data(
        self,
        site_id: str,
        start: datetime,
        end: datetime,
    ) -> dict[str, Any]:
        """Return storage telemetry in the V1-compatible shape."""
        telemetry = await self._storage_telemetry(site_id, start, end)
        if not telemetry:
            return {"storageData": {"batteries": []}}
        counters = await self._storage_energy(site_id, start, end)
        return {
            "storageData": {
                "batteries": [
                    {
                        "serialNumber": serial,
                        "telemetries": _battery_telemetries(
                            battery, counters.get(serial)
                        ),
                    }
                    for serial, battery in telemetry.items()
                ]
            }
        }

    async def _storage_telemetry(
        self, site_id: str, start: datetime, end: datetime
    ) -> dict[str, BatteryTelemetry]:
        """Get storage telemetry with quota-aware caching."""
        try:
            result, _ = await self._cached(
                f"storage:{site_id}:{start.date().isoformat()}",
                timedelta(hours=4),
                lambda: self._client.storage_telemetry(site_id, start, end),
            )
        except SolarEdgeNotFoundError:
            return {}
        return result

    async def _storage_energy(
        self, site_id: str, start: datetime, end: datetime
    ) -> dict[str, BatteryEnergy]:
        """Get battery lifetime energy counters with quota-aware caching."""
        try:
            result, _ = await self._cached(
                f"storage_energy:{site_id}:{start.date().isoformat()}",
                timedelta(hours=4),
                lambda: self._client.storage_lifetime_energy(site_id, start, end),
            )
        except SolarEdgeNotFoundError:
            return {}
        return result


def _latest(readings: list[Reading]) -> float | None:
    """Return the newest non-null value."""
    return next(
        (reading.value for reading in reversed(readings) if reading.value is not None),
        None,
    )


def _latest_meter_value(meters: dict[str, MeterTelemetry], key: str) -> float | None:
    """Return the sum of each meter's newest value for a series."""
    latest: float | None = None
    for meter in meters.values():
        if (value := _latest(getattr(meter, key))) is not None:
            latest = (latest or 0) + value
    return latest


def _battery_telemetries(
    battery: BatteryTelemetry, counters: BatteryEnergy | None
) -> list[dict[str, Any]]:
    """Merge a battery's samples into V1 telemetries, oldest first."""
    by_time: dict[datetime, dict[str, Any]] = {}

    def add(readings: list[Reading], key: str) -> None:
        for reading in readings:
            by_time.setdefault(reading.timestamp, {})[key] = reading.value

    add(battery.charge_power, "charge")
    add(battery.discharge_power, "discharge")
    add(battery.state_of_energy, "batteryPercentageState")
    if counters is not None:
        add(counters.charged, "lifeTimeEnergyCharged")
        add(counters.discharged, "lifeTimeEnergyDischarged")
    telemetries = []
    for timestamp in sorted(by_time):
        sample = by_time[timestamp]
        charge = sample.pop("charge", None)
        discharge = sample.pop("discharge", None)
        power = (
            None
            if charge is None and discharge is None
            else (discharge or 0) - (charge or 0)
        )
        telemetries.append(
            {
                "timeStamp": timestamp.isoformat(),
                "power": power,
                "batteryPercentageState": sample.get("batteryPercentageState"),
                "lifeTimeEnergyCharged": sample.get("lifeTimeEnergyCharged"),
                "lifeTimeEnergyDischarged": sample.get("lifeTimeEnergyDischarged"),
            }
        )
    return telemetries


def _latest_storage_values(
    storage: dict[str, BatteryTelemetry],
) -> tuple[float | None, float | None, float | None]:
    """Return aggregate latest storage telemetry."""
    charge_power: float | None = None
    discharge_power: float | None = None
    state_of_energy: float | None = None
    for battery in storage.values():
        if (value := _latest(battery.charge_power)) is not None:
            charge_power = (charge_power or 0) + value
        if (value := _latest(battery.discharge_power)) is not None:
            discharge_power = (discharge_power or 0) + value
        if (value := _latest(battery.state_of_energy)) is not None:
            state_of_energy = value
    return (
        charge_power,
        discharge_power,
        state_of_energy if len(storage) == 1 else None,
    )
