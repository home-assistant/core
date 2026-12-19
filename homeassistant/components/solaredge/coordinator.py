"""Provides the data update coordinators for SolarEdge."""

from abc import ABC, abstractmethod
import asyncio
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from itertools import pairwise
from typing import TYPE_CHECKING, Any, override

from aiosolaredge.v2 import (
    AbstractAuth,
    AuthenticationError,
    BatteryEnergy,
    BatteryTelemetry,
    Inventory,
    MeterTelemetry,
    Overview,
    PermissionDeniedError,
    RateLimitError,
    Reading,
    Resolution,
    Site,
    SolarEdgeV2,
    SolarEdgeV2Error,
)
from solaredge_web import EnergyData, SolarEdgeWeb

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    async_list_statistic_ids,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.unit_conversion import EnergyConverter

from .const import (
    CONF_SITE_ID,
    DETAILS_UPDATE_DELAY,
    DOMAIN,
    ENERGY_DETAILS_DELAY,
    INVENTORY_UPDATE_DELAY,
    LOGGER,
    MODULE_STATISTICS_UPDATE_DELAY,
    OVERVIEW_UPDATE_DELAY,
    POWER_FLOW_UPDATE_DELAY,
    STORAGE_DATA_UPDATE_DELAY,
    TELEMETRY_CACHE_DURATION,
)

if TYPE_CHECKING:
    from .types import SolarEdgeConfigEntry

# Month, year and lifetime totals change slowly; refresh them once a day to
# stay within the API's monthly allowance.
DAILY = timedelta(hours=24)


class SolarEdgeAuth(AbstractAuth):
    """Give the library Home Assistant's OAuth access token."""

    def __init__(self, hass: HomeAssistant, oauth_session: OAuth2Session) -> None:
        """Initialize the auth."""
        super().__init__(aiohttp_client.async_get_clientsession(hass))
        self._oauth_session = oauth_session

    @override
    async def async_get_access_token(self) -> str:
        """Return a valid access token."""
        await self._oauth_session.async_ensure_token_valid()
        return str(self._oauth_session.token["access_token"])


@dataclass
class _Response:
    """A shared response and the period it belongs to."""

    fetched: datetime
    period: date | None
    value: Any


class SolarEdgeSite:
    """The site's V2 client and the responses its coordinators share.

    Several coordinators need the same response (for example the day's
    overview feeds both the overview and energy-details sensors), so each
    response is fetched once and reused while it is fresh. This also keeps
    the monthly-limit block and meter support shared across coordinators.
    """

    def __init__(self, client: SolarEdgeV2, site_id: str) -> None:
        """Initialize the site."""
        self.client = client
        self.site_id = site_id
        self._responses: dict[str, _Response] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._monthly_limit_until: datetime | None = None
        self.meter_supported: bool | None = None
        # Calendar days, months and years are the site's, not Home Assistant's.
        self.timezone: tzinfo = dt_util.get_default_time_zone()

    def now(self) -> datetime:
        """Return the current time in the site's timezone."""
        return dt_util.now(self.timezone)

    def remember(self, key: str, value: Any) -> None:
        """Store a response fetched outside a coordinator."""
        self._responses[key] = _Response(dt_util.utcnow(), None, value)
        if isinstance(value, Site):
            self._use_timezone(value)

    def _use_timezone(self, site: Site) -> None:
        if site.timezone and (zone := dt_util.get_time_zone(site.timezone)):
            self.timezone = zone

    async def fetch[T](
        self,
        key: str,
        max_age: timedelta,
        request: Callable[[], Coroutine[Any, Any, T]],
        *,
        period: date | None = None,
    ) -> tuple[T, bool]:
        """Return a fresh response and whether it was fetched just now."""
        async with self._locks.setdefault(key, asyncio.Lock()):
            now = dt_util.utcnow()
            cached = self._responses.get(key)
            if (
                cached is not None
                and cached.period == period
                and now - cached.fetched < max_age
            ):
                return cached.value, False
            if (
                self._monthly_limit_until is not None
                and now < self._monthly_limit_until
            ):
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="monthly_credit_limit",
                    retry_after=(self._monthly_limit_until - now).total_seconds(),
                )
            try:
                value = await request()
            except (AuthenticationError, PermissionDeniedError) as err:
                raise ConfigEntryAuthFailed from err
            except RateLimitError as err:
                if not err.monthly_exhausted:
                    raise UpdateFailed(
                        translation_domain=DOMAIN,
                        translation_key="rate_limit",
                        retry_after=err.retry_after,
                    ) from err
                self._monthly_limit_until = now + timedelta(
                    seconds=seconds_until_month_reset(self.now())
                )
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="monthly_credit_limit",
                    retry_after=(self._monthly_limit_until - now).total_seconds(),
                ) from err
            except SolarEdgeV2Error as err:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="api_request_failed",
                    translation_placeholders={
                        "service": key,
                        "status": str(err.http_status),
                    },
                ) from err
            self._responses[key] = _Response(now, period, value)
            return value, True

    async def site(self) -> Site:
        """Return the site details."""
        site, _ = await self.fetch(
            "site", DETAILS_UPDATE_DELAY, lambda: self.client.site(self.site_id)
        )
        self._use_timezone(site)
        return site

    async def inventory(self) -> Inventory:
        """Return the site's devices."""
        inventory, _ = await self.fetch(
            "inventory",
            INVENTORY_UPDATE_DELAY,
            lambda: self.client.inventory(self.site_id),
        )
        return inventory

    async def day_overview(self, now: datetime) -> Overview:
        """Return today's energy totals."""
        midnight = _midnight(now)
        overview, _ = await self.fetch(
            "overview",
            TELEMETRY_CACHE_DURATION,
            lambda: self.client.overview(self.site_id, midnight, now),
            period=midnight.date(),
        )
        return overview

    async def meters(self, now: datetime) -> dict[str, MeterTelemetry]:
        """Return meter telemetry, or nothing if the site has no meters."""
        if self.meter_supported is False:
            return {}
        try:
            meters, _ = await self.fetch(
                "meters",
                TELEMETRY_CACHE_DURATION,
                lambda: self.client.meter_telemetry(
                    self.site_id, now - timedelta(hours=1), now
                ),
            )
        except UpdateFailed as err:
            if not _not_found(err):
                raise
            self.meter_supported = False
            return {}
        self.meter_supported = True
        return meters

    async def production_power(self, now: datetime) -> float | None:
        """Return the newest production power, from meters or the site."""
        if (
            power := _meter_value(await self.meters(now), "production_power")
        ) is not None:
            return power
        readings, _ = await self.fetch(
            "power",
            TELEMETRY_CACHE_DURATION,
            lambda: self.client.power(self.site_id, now - timedelta(hours=1), now),
        )
        return _latest(readings)

    async def storage(self, now: datetime) -> dict[str, BatteryTelemetry]:
        """Return today's battery telemetry, or nothing without storage."""
        midnight = _midnight(now)
        try:
            storage, _ = await self.fetch(
                "storage",
                STORAGE_DATA_UPDATE_DELAY,
                lambda: self.client.storage_telemetry(self.site_id, midnight, now),
                period=midnight.date(),
            )
        except UpdateFailed as err:
            if not _not_found(err):
                raise
            return {}
        return storage


class SolarEdgeDataService(ABC):
    """Get and update the latest data."""

    coordinator: DataUpdateCoordinator[None]

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SolarEdgeConfigEntry,
        site: SolarEdgeSite,
    ) -> None:
        """Initialize the data object."""
        self.site = site
        self.site_id = site.site_id

        self.data: dict[str, Any] = {}
        self.attributes: dict[str, Any] = {}

        self.hass = hass
        self.config_entry = config_entry

    @callback
    def async_setup(self) -> None:
        """Coordinator creation."""
        self.coordinator = DataUpdateCoordinator(
            self.hass,
            LOGGER,
            config_entry=self.config_entry,
            name=str(self),
            update_method=self.async_update_data,
            update_interval=self.update_interval,
        )

    @property
    @abstractmethod
    def update_interval(self) -> timedelta:
        """Update interval."""

    @abstractmethod
    async def async_update_data(self) -> None:
        """Update data."""


class SolarEdgeOverviewDataService(SolarEdgeDataService):
    """Get and update the latest overview data."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SolarEdgeConfigEntry,
        site: SolarEdgeSite,
    ) -> None:
        """Initialize the overview data service."""
        super().__init__(hass, config_entry, site)
        self._lifetime: float | None = None
        self._lifetime_day: date | None = None
        self._lifetime_day_energy: float | None = None

    @property
    @override
    def update_interval(self) -> timedelta:
        """Update interval."""
        return OVERVIEW_UPDATE_DELAY

    @override
    async def async_update_data(self) -> None:
        """Update the data from the SolarEdge Monitoring API."""
        site = self.site
        now = self.site.now()
        month_start = _midnight(now).replace(day=1)
        year_start = month_start.replace(month=1)

        overview = await site.day_overview(now)
        monthly, _ = await site.fetch(
            "energy_month",
            DAILY,
            lambda: site.client.energy(
                site.site_id, month_start, now, Resolution.TOTAL
            ),
            period=month_start.date(),
        )
        yearly, _ = await site.fetch(
            "energy_year",
            DAILY,
            lambda: site.client.energy(site.site_id, year_start, now, Resolution.TOTAL),
            period=year_start.date(),
        )
        lifetime, refreshed = await site.fetch(
            "lifetime", DAILY, lambda: site.client.lifetime_energy(site.site_id)
        )

        today = overview.production.total if overview.production else None
        month = _latest(monthly)
        year = _latest(yearly)
        api_lifetime = lifetime.value
        # The API sometimes reports a lifetime of zero while the period totals
        # are fine; see https://github.com/home-assistant/core/issues/59285.
        if api_lifetime == 0 and any((v or 0) > 0 for v in (today, month, year)):
            LOGGER.warning("Ignoring invalid lifetime energy value 0")
            api_lifetime = None

        self.data = {
            "lifeTimeData": self._estimate_lifetime(
                api_lifetime, today, now.date(), refreshed
            ),
            "lastYearData": year,
            "lastMonthData": month,
            "lastDayData": today,
            "currentPower": await site.production_power(now),
        }
        LOGGER.debug("Updated SolarEdge overview: %s", self.data)

    def _estimate_lifetime(
        self,
        api_lifetime: float | None,
        today: float | None,
        day: date,
        refreshed: bool,
    ) -> float | None:
        """Advance lifetime energy with today's production between refreshes."""
        if api_lifetime is None:
            return self._lifetime
        if refreshed or self._lifetime is None:
            self._lifetime = max(self._lifetime or 0.0, api_lifetime)
        elif today is not None:
            if self._lifetime_day != day:
                delta = today
            elif self._lifetime_day_energy is None:
                delta = 0.0
            else:
                delta = max(0.0, today - self._lifetime_day_energy)
            self._lifetime += delta
        else:
            return self._lifetime
        self._lifetime_day = day
        self._lifetime_day_energy = today
        return self._lifetime


class SolarEdgeDetailsDataService(SolarEdgeDataService):
    """Get and update the latest details data."""

    @property
    @override
    def update_interval(self) -> timedelta:
        """Update interval."""
        return DETAILS_UPDATE_DELAY

    @override
    async def async_update_data(self) -> None:
        """Update the data from the SolarEdge Monitoring API."""
        site = await self.site.site()
        self.data = {"status": site.activation_status}
        self.attributes = {
            "name": site.name,
            # The library reports watts; this attribute has always been kW.
            "peak_power": None if site.peak_power is None else site.peak_power / 1000,
            "installation_date": (
                site.installation_date.isoformat() if site.installation_date else None
            ),
        }
        LOGGER.debug(
            "Updated SolarEdge details: %s, %s",
            self.data.get("status"),
            self.attributes,
        )


class SolarEdgeInventoryDataService(SolarEdgeDataService):
    """Get and update the latest inventory data."""

    @property
    @override
    def update_interval(self) -> timedelta:
        """Update interval."""
        return INVENTORY_UPDATE_DELAY

    @override
    async def async_update_data(self) -> None:
        """Update the data from the SolarEdge Monitoring API."""
        inventory = await self.site.inventory()
        self.data = {}
        self.attributes = {}
        for key in ("inverters", "meters", "batteries", "gateways", "sensors"):
            devices = _unique_devices(getattr(inventory, key, []))
            self.data[key] = len(devices)
            self.attributes[key] = {key: [device.raw for device in devices]}
        LOGGER.debug("Updated SolarEdge inventory: %s, %s", self.data, self.attributes)


class SolarEdgeEnergyDetailsService(SolarEdgeDataService):
    """Get and update today's energy details."""

    unit = UnitOfEnergy.WATT_HOUR

    @property
    @override
    def update_interval(self) -> timedelta:
        """Update interval."""
        return ENERGY_DETAILS_DELAY

    @override
    async def async_update_data(self) -> None:
        """Update the data from the SolarEdge Monitoring API."""
        now = self.site.now()
        overview = await self.site.day_overview(now)
        production = overview.production
        consumption = overview.consumption
        values = {
            "Production": production.total if production else None,
            "SelfConsumption": production.to_self_consumption if production else None,
            "FeedIn": production.to_grid if production else None,
            "Purchased": consumption.from_grid if consumption else None,
            "Consumption": consumption.total if consumption else None,
        }
        self.data = {key: value for key, value in values.items() if value is not None}
        self.attributes = {key: {"date": now.isoformat()} for key in self.data}
        LOGGER.debug(
            "Updated SolarEdge energy details: %s, %s", self.data, self.attributes
        )


class SolarEdgePowerFlowDataService(SolarEdgeDataService):
    """Get and update the latest power flow data."""

    unit = UnitOfPower.WATT

    @property
    @override
    def update_interval(self) -> timedelta:
        """Update interval."""
        return POWER_FLOW_UPDATE_DELAY

    @override
    async def async_update_data(self) -> None:
        """Update the data from the SolarEdge Monitoring API."""
        now = self.site.now()
        meters = await self.site.meters(now)
        imported = _meter_value(meters, "import_power")
        exported = _meter_value(meters, "export_power")

        self.data = {
            "PV": await self.site.production_power(now),
            "LOAD": _meter_value(meters, "consumption_power"),
            "GRID": None,
        }
        self.attributes = {key: {"status": "Active"} for key in self.data}

        if imported is not None or exported is not None:
            net_grid = (imported or 0.0) - (exported or 0.0)
            self.data["GRID"] = abs(net_grid)
            if net_grid < 0:
                self.data["grid_flow_direction"] = "export"
                if self.data["GRID"]:
                    self.data["GRID"] *= -1
            else:
                self.data["grid_flow_direction"] = "import"

        if (await self.site.inventory()).batteries:
            self._add_storage(await self.site.storage(now))
        LOGGER.debug("Updated SolarEdge power flow: %s, %s", self.data, self.attributes)

    def _add_storage(self, storage: dict[str, BatteryTelemetry]) -> None:
        """Add the batteries' combined power and, for one battery, its level."""
        charge = _sum_latest(battery.charge_power for battery in storage.values())
        discharge = _sum_latest(battery.discharge_power for battery in storage.values())
        level = (
            _latest(next(iter(storage.values())).state_of_energy)
            if len(storage) == 1
            else None
        )
        power: float | None = None
        status: str | None = None
        if charge is not None or discharge is not None:
            net = (discharge or 0.0) - (charge or 0.0)
            power = abs(net)
            status = "Charging" if net < 0 else "Discharging" if net > 0 else "Idle"
            if net < 0:
                self.data["storage_flow_direction"] = "charge"
                if power:
                    power *= -1
            elif net > 0:
                self.data["storage_flow_direction"] = "discharge"
        if level is None and power is None:
            return
        self.data["STORAGE"] = power
        self.data["storage_level"] = level
        self.attributes["STORAGE"] = {"status": status}


class SolarEdgeStorageDataService(SolarEdgeDataService):
    """Get and update the latest storage data."""

    @property
    @override
    def update_interval(self) -> timedelta:
        """Update interval."""
        return STORAGE_DATA_UPDATE_DELAY

    @override
    async def async_update_data(self) -> None:
        """Update the data from the SolarEdge Monitoring API."""
        now = self.site.now()
        midnight = _midnight(now)
        storage = await self.site.storage(now)
        counters: dict[str, BatteryEnergy] = {}
        if storage:
            counters, _ = await self.site.fetch(
                "storage_energy",
                STORAGE_DATA_UPDATE_DELAY,
                lambda: self.site.client.storage_lifetime_energy(
                    self.site_id, midnight, now
                ),
                period=midnight.date(),
            )

        self.data = {}
        self.attributes = {}
        total_charge: float | None = None
        total_discharge: float | None = None
        charge_complete = True
        discharge_complete = True
        for serial, battery in storage.items():
            if not (
                battery.state_of_energy
                or battery.charge_power
                or battery.discharge_power
            ):
                continue
            charge = _latest(battery.charge_power)
            discharge = _latest(battery.discharge_power)
            self.data[f"{serial}_state_of_charge"] = _latest(battery.state_of_energy)
            self.data[f"{serial}_power"] = (
                None
                if charge is None and discharge is None
                else (discharge or 0) - (charge or 0)
            )
            energy = counters.get(serial)
            charged = _delta(energy.charged) if energy else None
            discharged = _delta(energy.discharged) if energy else None
            self.data[f"{serial}_charge_energy"] = charged
            self.data[f"{serial}_discharge_energy"] = discharged
            if charged is not None:
                total_charge = (total_charge or 0) + charged
            else:
                charge_complete = False
            if discharged is not None:
                total_discharge = (total_discharge or 0) + discharged
            else:
                discharge_complete = False

        self.data["charge_energy"] = total_charge if charge_complete else None
        self.data["discharge_energy"] = total_discharge if discharge_complete else None
        LOGGER.debug("Updated SolarEdge storage data: %s", self.data)


def seconds_until_month_reset(now: datetime) -> float:
    """Return the seconds until the next calendar month starts in now's zone."""
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    reset = (first + timedelta(days=32)).replace(day=1)
    return (reset - now).total_seconds()


def _midnight(now: datetime) -> datetime:
    """Return the start of the local day."""
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _not_found(err: UpdateFailed) -> bool:
    """Return whether a failed request means the endpoint is not available."""
    cause = err.__cause__
    return isinstance(cause, SolarEdgeV2Error) and cause.http_status == 404


def _latest(readings: list[Reading]) -> float | None:
    """Return the newest non-null value."""
    return next(
        (reading.value for reading in reversed(readings) if reading.value is not None),
        None,
    )


def _sum_latest(series: Iterable[list[Reading]]) -> float | None:
    """Return the sum of each series' newest value, or None if none have one."""
    total: float | None = None
    for readings in series:
        if (value := _latest(readings)) is not None:
            total = (total or 0) + value
    return total


def _meter_value(meters: dict[str, MeterTelemetry], name: str) -> float | None:
    """Return the sum of each meter's newest value for one series."""
    return _sum_latest(getattr(meter, name) for meter in meters.values())


def _delta(readings: list[Reading]) -> float | None:
    """Return the change between non-null counter samples, unless they reset."""
    values = [reading.value for reading in readings if reading.value is not None]
    if len(values) < 2 or any(after < before for before, after in pairwise(values)):
        return None
    return values[-1] - values[0]


def _unique_devices(devices: list[Any]) -> list[Any]:
    """Return devices with a serial number, once per serial.

    Virtual meters have no serial, and a physical meter is listed once per
    role, so one entry per serial counts each device once.
    """
    seen: set[str] = set()
    result = []
    for device in devices:
        if device.serial_number is None or device.serial_number in seen:
            continue
        seen.add(device.serial_number)
        result.append(device)
    return result


class SolarEdgeModulesCoordinator(DataUpdateCoordinator[None]):
    """Handle fetching SolarEdge Modules data and inserting statistics."""

    config_entry: SolarEdgeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SolarEdgeConfigEntry,
    ) -> None:
        """Initialize the data handler."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name="SolarEdge Modules",
            # API refreshes every 15 minutes, but since we only have statistics
            # and no sensors, refresh every 12h.
            update_interval=MODULE_STATISTICS_UPDATE_DELAY,
        )
        self.api = SolarEdgeWeb(
            username=config_entry.data[CONF_USERNAME],
            password=config_entry.data[CONF_PASSWORD],
            site_id=config_entry.data[CONF_SITE_ID],
            session=aiohttp_client.async_get_clientsession(hass),
        )
        self.site_id = config_entry.data[CONF_SITE_ID]
        self.title = config_entry.title
        self._serial_to_legacy_id: dict[str, str] = {}
        self._legacy_id_map_initialized = False

        @callback
        def _dummy_listener() -> None:
            pass

        # Force the coordinator to periodically update by registering a listener.
        # Needed because there are no sensors added.
        self.async_add_listener(_dummy_listener)

    @override
    async def _async_update_data(self) -> None:
        """Fetch data from API endpoint and update statistics."""
        equipment: dict[str, dict[str, Any]] = {
            equipment_id: equipment_data
            for equipment_id, equipment_data in (
                await self.api.async_get_equipment()
            ).items()
            if equipment_data.get("type") in ("INVERTER", "STRING", "OPTIMIZER")
        }
        await self._async_build_legacy_id_map(equipment)
        # We fetch last week's data from the API and refresh
        # every 12h so we overwrite recent statistics. This is
        # intended to allow adding any corrected/updated data.
        energy_data_list: list[EnergyData] = await self.api.async_get_energy_data()
        if not energy_data_list:
            LOGGER.warning(
                "No data received from SolarEdge API for site: %s", self.site_id
            )
            return
        last_sums = await self._async_get_last_sums(
            equipment.keys(),
            energy_data_list[0].start_time.replace(
                tzinfo=dt_util.get_default_time_zone()
            ),
        )
        for equipment_id, equipment_data in equipment.items():
            display_name = equipment_data.get("name", f"Equipment {equipment_id}")
            statistic_id = self.get_statistic_id(equipment_id)
            statistic_metadata = StatisticMetaData(
                mean_type=StatisticMeanType.ARITHMETIC,
                has_sum=True,
                name=f"{self.title} {display_name}",
                source=DOMAIN,
                statistic_id=statistic_id,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement=UnitOfEnergy.WATT_HOUR,
            )
            statistic_sum = last_sums[statistic_id]
            statistics = []
            for energy_data in energy_data_list:
                start_time = energy_data.start_time.replace(
                    tzinfo=dt_util.get_default_time_zone()
                )
                value = energy_data.values.get(equipment_id, 0.0)
                statistic_sum += value
                statistics.append(
                    StatisticData(
                        start=start_time,
                        state=value,
                        sum=statistic_sum,
                    )
                )
            LOGGER.debug(
                "Adding %s statistics for %s %s",
                len(statistics),
                statistic_id,
                display_name,
            )
            async_add_external_statistics(self.hass, statistic_metadata, statistics)

    async def _async_build_legacy_id_map(
        self, equipment: dict[str, dict[str, Any]]
    ) -> None:
        """Build a map from serial numbers to legacy numeric statistic IDs.

        The old API returned numeric equipment IDs; the new API returns serials.
        To preserve existing statistics, we map each serial's name (the last
        part after splitting by space, e.g. "1.1.1") to the old statistic ID
        by matching the statistic name. This runs once per coordinator lifecycle.
        """
        if self._legacy_id_map_initialized:
            return

        all_stats = await async_list_statistic_ids(self.hass)

        prefix = f"{DOMAIN}:{self.site_id}_"
        # Map the short name (e.g. "1.1.1") to the old numeric statistic ID.
        # Multiple numeric IDs may share the same name, e.g. after a module
        # replacement; those matches are ambiguous and skipped.
        name_to_legacy: dict[str, str] = {}
        ambiguous_names: set[str] = set()
        for stat in all_stats:
            stat_id = stat["statistic_id"]
            if not stat_id.startswith(prefix):
                continue
            suffix = stat_id[len(prefix) :]
            if not suffix.isdigit():
                continue
            name = stat.get("name", "")
            # Use the last part after splitting by space (e.g. "solaredge 1.1.1" -> "1.1.1").
            short_name = name.rsplit(" ", 1)[-1] if name else ""
            if not short_name:
                continue
            if short_name in name_to_legacy:
                del name_to_legacy[short_name]
                ambiguous_names.add(short_name)
            elif short_name not in ambiguous_names:
                name_to_legacy[short_name] = stat_id

        self._legacy_id_map_initialized = True

        if not name_to_legacy and not ambiguous_names:
            return

        # Map each serial to its old statistic ID via the equipment name.
        for serial, data in equipment.items():
            name = data.get("name", "")
            short_name = name.rsplit(" ", 1)[-1] if name else ""
            if not short_name:
                continue
            if short_name in ambiguous_names:
                LOGGER.warning(
                    "Skipping legacy statistics migration for %s %s: multiple "
                    "numeric statistics share the name %s, so the match is "
                    "ambiguous",
                    self.site_id,
                    name,
                    short_name,
                )
                continue
            if short_name in name_to_legacy:
                self._serial_to_legacy_id[serial] = name_to_legacy[short_name]

        if self._serial_to_legacy_id:
            LOGGER.debug(
                "Mapped %s legacy SolarEdge statistics to serials for site %s",
                len(self._serial_to_legacy_id),
                self.site_id,
            )

    def get_statistic_id(self, equipment_id: int | str) -> str:
        """Return the statistic ID for this equipment_id.

        If a legacy numeric ID exists for this serial, reuse it for backward
        compatibility. Otherwise, create a new serial-based ID.
        """
        if isinstance(equipment_id, str) and equipment_id in self._serial_to_legacy_id:
            return self._serial_to_legacy_id[equipment_id]
        if isinstance(equipment_id, str):
            equipment_id = slugify(equipment_id)
        return f"{DOMAIN}:{self.site_id}_{equipment_id}"

    async def _async_get_last_sums(
        self, equipment_ids: Iterable[int | str], start_time: datetime
    ) -> dict[str, float]:
        """Get the last sum from the recorder before start_time for each statistic."""
        statistic_ids = {self.get_statistic_id(eq_id) for eq_id in equipment_ids}
        LOGGER.debug(
            "Getting sum for %s statistic IDs before: %s",
            len(statistic_ids),
            start_time,
        )
        return await get_instance(self.hass).async_add_executor_job(
            self._get_last_sums, statistic_ids, start_time
        )

    def _get_last_sums(
        self, statistic_ids: set[str], start_time: datetime
    ) -> dict[str, float]:
        """Get the last sum before start_time for each statistic."""
        # The statistics are cumulative, so the sums must continue from the last
        # sum before the window. Taking it from the change of the first statistic
        # in the window works even when the previous statistics are older than
        # the window, and unlike the absolute last statistic it is not reset by
        # an earlier update that already wrote statistics inside the window.
        # See https://github.com/home-assistant/core/issues/186653 .
        current_stats = statistics_during_period(
            self.hass,
            start_time,
            None,
            statistic_ids,
            "hour",
            None,
            {"sum", "change"},
        )
        result = {}
        for statistic_id in statistic_ids:
            statistic_sum: float | None = None
            window_stats = current_stats.get(statistic_id) or []
            # The change is relative to the last sum before start_time, so
            # subtracting it from the first statistic that has a sum recovers
            # that sum. Leading statistics without a sum are skipped.
            for stat in window_stats:
                stat_sum = stat["sum"]
                stat_change = stat["change"]
                if stat_sum is not None and stat_change is not None:
                    statistic_sum = stat_sum - stat_change
                    break
            if statistic_sum is None:
                # No statistic in the window has a usable sum, so continue from
                # the last statistic before start_time. Fetch one more than the
                # number of statistics in the window, since all of them can be
                # missing a sum.
                last_stats = get_last_statistics(
                    self.hass,
                    len(window_stats) + 1,
                    statistic_id,
                    True,
                    {"sum"},
                )
                for last_stat in last_stats.get(statistic_id, []):
                    if (
                        last_stat["start"] < start_time.timestamp()
                        and last_stat["sum"] is not None
                    ):
                        statistic_sum = last_stat["sum"]
                        break
            if statistic_sum is None:
                # Expected for new installations or if the statistics were
                # cleared, e.g. from the developer tools
                statistic_sum = 0.0
            result[statistic_id] = statistic_sum
        return result
