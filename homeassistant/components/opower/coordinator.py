"""Coordinator to handle Opower connections."""

from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from itertools import pairwise
import logging
from typing import Any, cast, override

from opower import (
    Account,
    AggregateType,
    CostRead,
    Forecast,
    MeterType,
    Opower,
    ReadResolution,
    UsageRead,
    create_cookie_jar,
)
from opower.exceptions import ApiException, CannotConnect, InvalidAuth, MfaChallenge

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter, VolumeConverter

from .const import CONF_LOGIN_DATA, CONF_TOTP_SECRET, CONF_UTILITY, DOMAIN

_LOGGER = logging.getLogger(__name__)

# How far before now hourly reads go, and how far back the fetch reaches for cost
# that lags usage. Cost lagging further is left, so an account whose pricing
# stopped isn't refetched at length on every update.
MAX_COST_LAG = timedelta(days=2 * 30)

# Stored cost rows further apart than this are bills, closer than
# INTERVAL_COST_SPACING are interval reads.
BILL_SPACING = timedelta(days=7).total_seconds()
INTERVAL_COST_SPACING = timedelta(days=2).total_seconds()
# How far back to look for nonzero interval costs when the latest are $0
INTERVAL_COST_LOOKBACK = timedelta(days=60)

# Full historical/forecast/bill refresh cadence, and hourly cadence for
# utilities with realtime usage support.
FULL_UPDATE_INTERVAL = timedelta(hours=12)
REALTIME_UPDATE_INTERVAL = timedelta(hours=1)


@dataclass
class OpowerRuntimeData:
    """Runtime data for the Opower integration."""

    coordinator: OpowerCoordinator
    statistics_coordinator: OpowerStatisticsCoordinator


type OpowerConfigEntry = ConfigEntry[OpowerRuntimeData]


@dataclass
class _StatisticSeries:
    """Rows for one statistic and the start of its last stored row, if any."""

    metadata: StatisticMetaData
    rows: list[tuple[datetime, float]]
    last_start: float | None
    # Cost on a day/hour account: stored bill rows may precede interval rows
    after_bills: bool = False
    # Intermediate realtime backfill/revision: derive the pre-row total from
    # the first resumed row so the first incoming row can be inserted/replaced.
    replace_first: bool = False


@dataclass
class _Baseline:
    """Where a statistic resumes from.

    Rows at or before `after` are not written; None means every row is
    written. `kept` holds stored rows after it that no new row replaces.
    """

    total: float
    after: float | None
    kept: list[tuple[datetime, float]] = field(default_factory=list)


def _should_update(series: _StatisticSeries) -> bool:
    """Whether a statistic has rows that can be written without a discontinuity."""
    if not series.rows:
        return False
    if (
        series.last_start is not None
        and series.rows[-1][0].timestamp() < series.last_start
    ):
        # Likely a truncated response
        _LOGGER.debug(
            "Reads for %s end before its last statistic; skipping",
            series.metadata["statistic_id"],
        )
        return False
    return True


def _has_bill_spacing(rows: list[Any], usage_start: float | None) -> bool:
    """Whether stored cost rows (newest first) are at bill resolution.

    Interval costs are stored at usage timestamps, even when lagging usage.
    """
    if len(rows) >= 2:
        return bool(rows[0]["start"] - rows[1]["start"] > BILL_SPACING)
    return (
        len(rows) == 1
        and usage_start is not None
        and usage_start - rows[0]["start"] > BILL_SPACING
    )


def _has_interval_costs(rows: list[Any]) -> bool | None:
    """Whether stored cost rows (newest first) end with nonzero interval costs.

    None if the last two can't tell: $0 interval rows after earlier nonzero ones.
    """
    if len(rows) < 2 or rows[0]["start"] - rows[1]["start"] > INTERVAL_COST_SPACING:
        return False
    if rows[0].get("state") or rows[1].get("state"):
        return True
    # Sums only grow, so a $0 sum means every cost so far was $0
    return None if rows[0].get("sum") else False


def _resume_records(records: list[Any], start: float, after_bills: bool) -> list[Any]:
    """Return the stored rows (oldest first) a statistic resumes from.

    Rows before start are only there to tell bills apart. With after_bills,
    interval cost rows that follow a bill don't replace it, so they resume after
    the last bill. A bill has no row within BILL_SPACING before or after it; a
    longer gap after an interval row is just missing interval costs.
    """
    first = next(
        (index for index, record in enumerate(records) if record["start"] >= start),
        len(records),
    )
    if not after_bills:
        return records[first:]
    for index in range(len(records) - 1, first, -1):
        # At index 1, no row is stored within BILL_SPACING before the first
        if records[index]["start"] - records[index - 1]["start"] > BILL_SPACING and (
            index < 2
            or records[index - 1]["start"] - records[index - 2]["start"] > BILL_SPACING
        ):
            return records[index:]
    return records[first:]


def _usage_pair(read: CostRead | UsageRead) -> tuple[float, float]:
    """Return (imported, exported) usage for a CostRead or UsageRead."""
    if read.imported is not None and read.exported is not None:
        return (read.imported, read.exported)
    return (max(0.0, read.consumption), max(0.0, -read.consumption))


def _overlaps_intervals(
    start_ts: float, end_ts: float, intervals: list[tuple[float, float]]
) -> bool:
    """Whether [start_ts, end_ts) overlaps any interval in intervals."""
    return any(c_start < end_ts and start_ts < c_end for c_start, c_end in intervals)


def _aggregate_realtime_usage_reads(
    usage_reads: list[UsageRead],
) -> list[CostRead]:
    """Aggregate realtime usage reads into complete hourly UTC CostReads."""
    buckets: dict[datetime, dict[tuple[datetime, datetime], UsageRead]] = defaultdict(
        dict
    )
    one_hour = timedelta(hours=1)
    for read in usage_reads:
        start_utc = read.start_time.astimezone(UTC)
        end_utc = read.end_time.astimezone(UTC)
        hour_start = start_utc.replace(minute=0, second=0, microsecond=0)
        if end_utc <= start_utc or end_utc > hour_start + one_hour:
            continue
        buckets[hour_start][(start_utc, end_utc)] = read

    hourly_reads: list[CostRead] = []
    for hour_start in sorted(buckets):
        hour_end = hour_start + one_hour
        expected = hour_start
        total = 0.0
        imported = 0.0
        exported = 0.0
        for (r_start, r_end), read in sorted(buckets[hour_start].items()):
            if r_start != expected:
                break
            total += read.consumption
            r_imported, r_exported = _usage_pair(read)
            imported += r_imported
            exported += r_exported
            expected = r_end
        else:
            if expected == hour_end:
                hourly_reads.append(
                    CostRead(
                        start_time=hour_start,
                        end_time=hour_end,
                        consumption=total,
                        provided_cost=None,
                        imported=imported,
                        exported=exported,
                    )
                )
    return hourly_reads


@dataclass
class OpowerData:
    """Class to hold Opower account and forecast data."""

    account: Account
    forecast: Forecast | None


@dataclass
class OpowerStatisticsData:
    """Class to hold Opower statistics status."""

    last_changed: datetime | None
    last_updated: datetime


@contextmanager
def _handle_opower_auth_errors(
    cannot_connect_key: str = "api_error",
) -> Iterator[None]:
    """Translate Opower auth and connection errors into coordinator exceptions."""
    try:
        yield
    except (InvalidAuth, MfaChallenge) as err:
        raise ConfigEntryAuthFailed from err
    except CannotConnect as err:
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key=cannot_connect_key,
            translation_placeholders={"error": str(err)},
        ) from err


class OpowerCoordinator(DataUpdateCoordinator[dict[str, OpowerData]]):
    """Handle fetching Opower account and forecast data."""

    config_entry: OpowerConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: OpowerConfigEntry,
    ) -> None:
        """Initialize the data handler."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="Opower",
            update_interval=FULL_UPDATE_INTERVAL,
        )
        self.api = Opower(
            async_create_clientsession(hass, cookie_jar=create_cookie_jar()),
            config_entry.data[CONF_UTILITY],
            config_entry.data[CONF_USERNAME],
            config_entry.data[CONF_PASSWORD],
            config_entry.data.get(CONF_TOTP_SECRET),
            config_entry.data.get(CONF_LOGIN_DATA),
        )

    @override
    async def _async_setup(self) -> None:
        """Log in to Opower once during coordinator setup."""
        with _handle_opower_auth_errors("login_error"):
            await self.api.async_login(force=False)

    @override
    async def _async_update_data(
        self,
    ) -> dict[str, OpowerData]:
        """Fetch account and forecast data from API endpoint."""
        with _handle_opower_auth_errors():
            try:
                accounts = await self.api.async_get_accounts()
            except ApiException as err:
                _LOGGER.error("Error getting accounts: %s", err)
                raise

            try:
                forecasts_list = await self.api.async_get_forecast()
            except ApiException as err:
                _LOGGER.error("Error getting forecasts: %s", err)
                raise

        forecasts = {f.account.utility_account_id: f for f in forecasts_list}
        _LOGGER.debug("Updating sensor data with: %s", forecasts)

        return {
            account.utility_account_id: OpowerData(
                account=account,
                forecast=forecasts.get(account.utility_account_id),
            )
            for account in accounts
        }


class OpowerStatisticsCoordinator(
    DataUpdateCoordinator[dict[str, OpowerStatisticsData]]
):
    """Handle fetching Opower historical/realtime usage and inserting statistics."""

    config_entry: OpowerConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: OpowerConfigEntry,
        api: Opower,
    ) -> None:
        """Initialize the statistics handler."""
        self.api = api
        # Utilities with realtime usage support publish data within a few hours
        # instead of days, so poll hourly; otherwise refresh every 12h.
        update_interval = (
            REALTIME_UPDATE_INTERVAL
            if self.api.utility.supports_realtime_usage()
            else FULL_UPDATE_INTERVAL
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="Opower statistics",
            update_interval=update_interval,
        )
        self._last_full_update: datetime | None = None
        # Per-consumption-statistic-id realtime tracking rebuilt on each 12h
        # full refresh so intermediate hourly ticks can fill gaps/revisions
        # without overwriting verified historical intervals.
        self._verified_intervals: dict[str, list[tuple[float, float]]] = {}
        self._written_realtime: dict[str, dict[float, tuple[float, float]]] = {}

        @callback
        def _dummy_listener() -> None:
            pass

        # Force the coordinator to periodically update by
        # registering at least one listener.
        # Needed when all diagnostic sensors are disabled or no sensors are
        # added, so _async_update_data still runs periodically for
        # _insert_statistics.
        self.async_add_listener(_dummy_listener)

    @override
    async def _async_update_data(
        self,
    ) -> dict[str, OpowerStatisticsData]:
        """Fetch historical or realtime data and insert statistics."""
        with _handle_opower_auth_errors():
            try:
                accounts = await self.api.async_get_accounts()
            except ApiException as err:
                _LOGGER.error("Error getting accounts: %s", err)
                raise

            supports_realtime = self.api.utility.supports_realtime_usage()
            has_realtime_accounts = supports_realtime and any(
                account.read_resolution
                not in (ReadResolution.BILLING, ReadResolution.DAY)
                for account in accounts
            )
            if supports_realtime:
                self.update_interval = (
                    REALTIME_UPDATE_INTERVAL
                    if has_realtime_accounts
                    else FULL_UPDATE_INTERVAL
                )

            now = dt_util.utcnow()
            if (
                has_realtime_accounts
                and self._last_full_update is not None
                and self.data is not None
                and now - self._last_full_update < FULL_UPDATE_INTERVAL
            ):
                (
                    last_changed_per_account,
                    updated_accounts,
                ) = await self._insert_realtime_statistics(accounts)
                updated_at = dt_util.utcnow()
                result: dict[str, OpowerStatisticsData] = {}
                for account in accounts:
                    account_id = account.utility_account_id
                    prev = self.data.get(account_id)
                    result[account_id] = OpowerStatisticsData(
                        last_changed=last_changed_per_account.get(account_id),
                        last_updated=(
                            updated_at
                            if account_id in updated_accounts or prev is None
                            else prev.last_updated
                        ),
                    )
                return result

            # Because Opower provides historical usage/cost with a delay of a couple of days
            # we need to insert data into statistics.
            last_changed_per_account, full_complete = await self._insert_statistics(
                accounts
            )
        if full_complete:
            self._last_full_update = now
        updated_at = dt_util.utcnow()
        return {
            account.utility_account_id: OpowerStatisticsData(
                last_changed=last_changed_per_account.get(account.utility_account_id),
                last_updated=updated_at,
            )
            for account in accounts
        }

    def _statistic_prefixes(self, account: Account) -> tuple[str, str]:
        """Return (id_prefix, name_prefix) for an account's statistics."""
        id_prefix = (
            (
                f"{self.api.utility.subdomain()}_{account.meter_type.name}_"
                f"{account.utility_account_id}"
            )
            # Some utilities like AEP have "-" in their account id.
            # Other utilities like ngny-gas have "-" in their subdomain.
            # Replace it with "_" to avoid "Invalid statistic_id"
            .replace("-", "_")
            .lower()
        )
        name_prefix = (
            f"Opower {self.api.utility.subdomain()} "
            f"{account.meter_type.name.lower()} {account.utility_account_id}"
        )
        return id_prefix, name_prefix

    def _usage_statistic_metadata(
        self,
        account: Account,
        id_prefix: str,
        name_prefix: str,
    ) -> tuple[StatisticMetaData, StatisticMetaData]:
        """Build consumption and return metadata for an account."""
        consumption_unit_class = (
            EnergyConverter.UNIT_CLASS
            if account.meter_type is MeterType.ELEC
            else VolumeConverter.UNIT_CLASS
        )
        consumption_unit = (
            UnitOfEnergy.KILO_WATT_HOUR
            if account.meter_type is MeterType.ELEC
            else UnitOfVolume.CENTUM_CUBIC_FEET
        )
        return (
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{name_prefix} consumption",
                source=DOMAIN,
                statistic_id=f"{DOMAIN}:{id_prefix}_energy_consumption",
                unit_class=consumption_unit_class,
                unit_of_measurement=consumption_unit,
            ),
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{name_prefix} return",
                source=DOMAIN,
                statistic_id=f"{DOMAIN}:{id_prefix}_energy_return",
                unit_class=consumption_unit_class,
                unit_of_measurement=consumption_unit,
            ),
        )

    async def _insert_statistics(
        self, accounts: list[Account]
    ) -> tuple[dict[str, datetime], bool]:
        """Insert Opower statistics and report whether full refresh completed."""
        last_changed_per_account: dict[str, datetime] = {}
        full_complete = True
        for account in accounts:
            id_prefix, name_prefix = self._statistic_prefixes(account)
            cost_statistic_id = f"{DOMAIN}:{id_prefix}_energy_cost"
            compensation_statistic_id = f"{DOMAIN}:{id_prefix}_energy_compensation"
            consumption_metadata, return_metadata = self._usage_statistic_metadata(
                account, id_prefix, name_prefix
            )
            consumption_statistic_id = consumption_metadata["statistic_id"]
            return_statistic_id = return_metadata["statistic_id"]
            _LOGGER.debug(
                "Updating Statistics for %s, %s, %s, and %s",
                cost_statistic_id,
                compensation_statistic_id,
                consumption_statistic_id,
                return_statistic_id,
            )

            cost_metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{name_prefix} cost",
                source=DOMAIN,
                statistic_id=cost_statistic_id,
                unit_class=None,
                unit_of_measurement=None,
            )
            compensation_metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{name_prefix} compensation",
                source=DOMAIN,
                statistic_id=compensation_statistic_id,
                unit_class=None,
                unit_of_measurement=None,
            )

            last_stats = await get_instance(self.hass).async_add_executor_job(
                self._get_last_stats,
                [
                    consumption_statistic_id,
                    return_statistic_id,
                    cost_statistic_id,
                    compensation_statistic_id,
                ],
            )
            last_starts = {
                statistic_id: rows[0]["start"] if rows else None
                for statistic_id, rows in last_stats.items()
            }
            last_consumption_start = last_starts[consumption_statistic_id]
            last_cost_start = last_starts[cost_statistic_id]
            stored_cost_rows = [
                last_stats[cost_statistic_id],
                last_stats[compensation_statistic_id],
            ]
            stored_bill_costs = (
                account.read_resolution is not ReadResolution.BILLING
                and any(
                    _has_bill_spacing(rows, last_consumption_start)
                    for rows in stored_cost_rows
                )
            )
            if last_consumption_start is not None:
                # Advanced below only by consumption that is actually written
                last_changed_per_account[account.utility_account_id] = (
                    dt_util.utc_from_timestamp(last_consumption_start)
                )
            # Before a backfill too: it keeps stored rows, so they're migrated first
            migrated = await self._async_maybe_migrate_statistics(
                account.utility_account_id,
                # Only a source with statistics and a target without needs it
                {
                    source_id: target_id
                    for source_id, target_id in (
                        (cost_statistic_id, compensation_statistic_id),
                        (consumption_statistic_id, return_statistic_id),
                    )
                    if last_starts[source_id] is not None
                    and last_starts[target_id] is None
                },
                {
                    cost_statistic_id: cost_metadata,
                    compensation_statistic_id: compensation_metadata,
                    consumption_statistic_id: consumption_metadata,
                    return_statistic_id: return_metadata,
                },
            )
            if migrated:
                # Skip update to avoid working on old data since
                # the migration is done
                # asynchronously. Update the statistics in the next refresh.
                _LOGGER.debug("Statistics migration completed. Skipping update for now")
                full_complete = False
                continue
            if last_consumption_start is None:
                _LOGGER.debug("Updating statistic for the first time")
                start_time = None
            else:
                start_time = last_consumption_start
                if (
                    last_cost_start is not None
                    # Bill costs come from the bill reads, so they don't lag
                    and not (
                        account.read_resolution is not ReadResolution.BILLING
                        and any(
                            len(rows) >= 2
                            and rows[0]["start"] - rows[1]["start"] > BILL_SPACING
                            for rows in stored_cost_rows
                        )
                    )
                    and (dt_util.utcnow() - MAX_COST_LAG).timestamp()
                    <= last_cost_start
                    < start_time
                ):
                    # Cost lags usage (the utility hasn't priced the latest reads
                    # yet): reach back far enough to fill it in.
                    start_time = last_cost_start
            tz = await dt_util.async_get_time_zone(self.api.utility.timezone())
            cost_reads, bill_reads, fine_reads = await self._async_get_cost_reads(
                account, tz, start_time
            )
            verified_intervals: list[tuple[float, float]] = []
            realtime_extra: list[CostRead] = []
            if (
                self.api.utility.supports_realtime_usage()
                and account.read_resolution
                not in (ReadResolution.BILLING, ReadResolution.DAY)
                and cost_reads
            ):
                verified_intervals = [
                    (read.start_time.timestamp(), read.end_time.timestamp())
                    for read in cost_reads
                ]
                realtime_extra = (
                    await self._async_get_realtime_extra(account, verified_intervals)
                    or []
                )
                if realtime_extra:
                    # Merge unpriced realtime reads into cost_reads only (not
                    # fine_reads) so _async_costs_only_on_bills evaluates only
                    # historical reads.
                    cost_reads = sorted(
                        cost_reads + realtime_extra,
                        key=lambda read: read.start_time.timestamp(),
                    )
            bill_costs = account.read_resolution is not ReadResolution.BILLING and (
                # Without day/hour reads, fetched bills are all there is
                stored_bill_costs or (not fine_reads and bool(bill_reads))
                if (
                    only_on_bills := await self._async_costs_only_on_bills(
                        fine_reads,
                        stored_cost_rows,
                        [cost_statistic_id, compensation_statistic_id],
                    )
                )
                is None
                else only_on_bills
            )
            if not cost_reads and not bill_costs:
                _LOGGER.debug("No recent usage/cost data. Skipping update")
                continue

            # Usage for every read; cost only for the reads the utility has priced.
            # Each statistic resumes from its own rows, so cost fills in once it's
            # published.
            consumption_rows: list[tuple[datetime, float]] = []
            return_rows: list[tuple[datetime, float]] = []
            for cost_read in cost_reads:
                # Prefer the meter's own import and export registers when the
                # utility publishes them. Splitting the net consumption on its
                # sign undercounts both directions on a net-metered site,
                # because an interval that is net-export can still contain real
                # import (and vice versa).
                imported, exported = _usage_pair(cost_read)
                consumption_rows.append((cost_read.start_time, imported))
                return_rows.append((cost_read.start_time, exported))
            if bill_costs:
                # The day/hour reads have no cost, so keep the bill costs
                last_compensation_start = last_starts[compensation_statistic_id]
                if bill_reads is None:
                    bill_reads = await self._async_get_bill_reads(
                        account,
                        datetime.fromtimestamp(
                            min(last_cost_start, last_compensation_start), tz=tz
                        )
                        if last_cost_start is not None
                        and last_compensation_start is not None
                        else None,
                        dt_util.now(tz),
                    )
                # A bill that isn't rated yet has no cost or $0. Writing it would
                # leave the finalized bill out, since only later rows are written.
                while bill_reads and not bill_reads[-1].provided_cost:
                    bill_reads = bill_reads[:-1]
                cost_source = bill_reads
            else:
                cost_source = cost_reads
            priced = [
                (cost_read.start_time, cost_read.provided_cost)
                for cost_read in cost_source
                if cost_read.provided_cost is not None
            ]
            all_series = [
                _StatisticSeries(
                    consumption_metadata, consumption_rows, last_consumption_start
                ),
                _StatisticSeries(
                    return_metadata, return_rows, last_starts[return_statistic_id]
                ),
                _StatisticSeries(
                    cost_metadata,
                    [(start, max(0, cost)) for start, cost in priced],
                    last_cost_start,
                    account.read_resolution is not ReadResolution.BILLING,
                ),
                _StatisticSeries(
                    compensation_metadata,
                    [(start, max(0, -cost)) for start, cost in priced],
                    last_starts[compensation_statistic_id],
                    account.read_resolution is not ReadResolution.BILLING,
                ),
            ]
            if bill_costs:
                # Keep bill rows spaced apart from the rows before them, so
                # they're still recognized as bills
                for series in all_series[2:]:
                    if series.last_start is not None:
                        series.rows = [
                            row
                            for row in series.rows
                            if row[0].timestamp() > series.last_start + BILL_SPACING
                        ]
            if last_consumption_start is None:
                # A backfill fetches the full history at coarse resolution (bill,
                # then day, then hour): a statistic already stored keeps its finer
                # rows and is written only after its last one.
                filtered = all_series[:2] if bill_costs else all_series
            elif stored_bill_costs and not bill_costs:
                # Bills aren't stored at usage timestamps, so cost continues after
                # its last row rather than replacing rows from the usage window
                filtered = all_series[2:]
            else:
                filtered = []
            for series in filtered:
                if series.last_start is not None:
                    series.rows = [
                        row
                        for row in series.rows
                        if row[0].timestamp() > series.last_start
                    ]
            written = await self._async_add_statistics(
                [series for series in all_series if _should_update(series)]
            )
            if verified_intervals:
                self._update_realtime_tracking(
                    consumption_statistic_id,
                    verified_intervals,
                    realtime_extra,
                    consumption_statistic_id in written,
                )
            if consumption_written := written.get(consumption_statistic_id):
                last_changed_per_account[account.utility_account_id] = max(
                    consumption_written,
                    last_changed_per_account.get(
                        account.utility_account_id, consumption_written
                    ),
                )

        return last_changed_per_account, full_complete

    def _update_realtime_tracking(
        self,
        consumption_statistic_id: str,
        verified_intervals: list[tuple[float, float]],
        realtime_extra: list[CostRead],
        consumption_written: bool,
    ) -> None:
        """Update in-memory verified intervals and written realtime values."""
        self._verified_intervals[consumption_statistic_id] = verified_intervals
        if consumption_written:
            self._written_realtime[consumption_statistic_id] = {
                read.start_time.timestamp(): _usage_pair(read)
                for read in realtime_extra
            }
            return
        if existing_realtime := self._written_realtime.get(consumption_statistic_id):
            self._written_realtime[consumption_statistic_id] = {
                ts: pair
                for ts, pair in existing_realtime.items()
                if not _overlaps_intervals(ts, ts + 3600, verified_intervals)
            }

    async def _async_get_realtime_extra(
        self,
        account: Account,
        verified_intervals: list[tuple[float, float]],
    ) -> list[CostRead] | None:
        """Fetch complete hourly realtime reads not overlapping verified_intervals.

        Returns None on transient API/connection errors.
        """
        try:
            realtime_usage_reads = await self.api.async_get_realtime_usage_reads(
                account
            )
        except (ApiException, CannotConnect) as err:
            _LOGGER.debug(
                "Error getting realtime usage reads for %s; skipping: %s",
                account.utility_account_id,
                err,
            )
            return None
        realtime_reads = _aggregate_realtime_usage_reads(realtime_usage_reads)
        _LOGGER.debug(
            "Got %s realtime usage reads (%s complete hourly reads)",
            len(realtime_usage_reads),
            len(realtime_reads),
        )
        return [
            read
            for read in realtime_reads
            if not _overlaps_intervals(
                read.start_time.timestamp(),
                read.end_time.timestamp(),
                verified_intervals,
            )
        ]

    async def _insert_realtime_statistics(
        self, accounts: list[Account]
    ) -> tuple[dict[str, datetime], set[str]]:
        """Insert realtime usage statistics on intermediate hourly ticks."""
        last_changed_per_account = {
            account_id: data.last_changed
            for account_id, data in (self.data or {}).items()
            if data.last_changed is not None
        }
        updated_accounts: set[str] = set()
        for account in accounts:
            if account.read_resolution in (ReadResolution.BILLING, ReadResolution.DAY):
                continue
            consumption_metadata, return_metadata = self._usage_statistic_metadata(
                account, *self._statistic_prefixes(account)
            )
            consumption_statistic_id = consumption_metadata["statistic_id"]
            if not (
                verified_intervals := self._verified_intervals.get(
                    consumption_statistic_id
                )
            ):
                continue
            return_statistic_id = return_metadata["statistic_id"]
            last_stats = await get_instance(self.hass).async_add_executor_job(
                self._get_last_stats,
                [consumption_statistic_id, return_statistic_id],
            )
            last_starts = {
                statistic_id: rows[0]["start"] if rows else None
                for statistic_id, rows in last_stats.items()
            }
            last_consumption_start = last_starts[consumption_statistic_id]
            if last_consumption_start is None:
                continue
            last_return_start = last_starts[return_statistic_id]
            unverified = await self._async_get_realtime_extra(
                account, verified_intervals
            )
            if unverified is None:
                continue
            updated_accounts.add(account.utility_account_id)
            if not unverified:
                continue

            written_realtime = self._written_realtime.setdefault(
                consumption_statistic_id, {}
            )
            changed_index = next(
                (
                    index
                    for index, read in enumerate(unverified)
                    if read.start_time.timestamp() > last_consumption_start
                    or written_realtime.get(read.start_time.timestamp())
                    != _usage_pair(read)
                ),
                None,
            )
            if changed_index is None:
                continue

            to_write = unverified[changed_index:]
            usage_pairs = [(read.start_time, *_usage_pair(read)) for read in to_write]
            consumption_rows = [(start, imported) for start, imported, _ in usage_pairs]
            return_rows = [(start, exported) for start, _, exported in usage_pairs]

            all_series = [
                _StatisticSeries(
                    consumption_metadata,
                    consumption_rows,
                    last_consumption_start,
                    replace_first=True,
                ),
            ]
            if last_return_start is not None:
                all_series.append(
                    _StatisticSeries(
                        return_metadata,
                        return_rows,
                        last_return_start,
                        replace_first=True,
                    )
                )

            written = await self._async_add_statistics(all_series)
            if consumption_written := written.get(consumption_statistic_id):
                for read in to_write:
                    written_realtime[read.start_time.timestamp()] = _usage_pair(read)
                last_changed_per_account[account.utility_account_id] = max(
                    consumption_written,
                    last_changed_per_account.get(
                        account.utility_account_id, consumption_written
                    ),
                )

        return last_changed_per_account, updated_accounts

    async def _async_costs_only_on_bills(
        self,
        reads: list[CostRead],
        stored_cost_rows: list[list[Any]],
        statistic_ids: list[str],
    ) -> bool | None:
        """Whether day/hour reads have usage but no cost, as with ConEd, PSE and SCL.

        None if the reads can't tell: they have no usage, or no cost at all (a
        transient /cost failure falls back to usage only) while interval costs
        are stored.
        """
        if any(read.provided_cost for read in reads):
            return False
        usage_reads = [
            read for read in reads if read.consumption or read.imported or read.exported
        ]
        if not usage_reads:
            return None
        if any(read.provided_cost is not None for read in usage_reads):
            return True
        interval_costs = [_has_interval_costs(rows) for rows in stored_cost_rows]
        if any(interval_costs):
            return None
        unclear = [
            (statistic_id, rows[0]["start"])
            for statistic_id, rows, has_costs in zip(
                statistic_ids, stored_cost_rows, interval_costs, strict=True
            )
            if has_costs is None
        ]
        if not unclear:
            return True
        had_interval_costs = await get_instance(self.hass).async_add_executor_job(
            self._had_interval_costs, unclear
        )
        return None if had_interval_costs else True

    def _had_interval_costs(self, last_starts: list[tuple[str, float]]) -> bool:
        """Whether any statistic had nonzero interval costs shortly before its last row.

        Runs in the recorder executor.
        """
        for statistic_id, last_start in last_starts:
            end = dt_util.utc_from_timestamp(last_start)
            records = statistics_during_period(
                self.hass,
                end - INTERVAL_COST_LOOKBACK,
                end + timedelta(seconds=1),
                {statistic_id},
                "hour",
                None,
                {"state"},
            ).get(statistic_id, [])
            if any(
                later["start"] - earlier["start"] <= INTERVAL_COST_SPACING
                and bool(earlier.get("state") or later.get("state"))
                for earlier, later in pairwise(records)
            ):
                return True
        return False

    def _get_last_stats(self, statistic_ids: list[str]) -> dict[str, list[Any]]:
        """Return the last two statistics of each statistic_id, newest first.

        Runs in the recorder executor; all lookups share one job.
        """
        return {
            statistic_id: get_last_statistics(
                self.hass, 2, statistic_id, True, {"state", "sum"}
            ).get(statistic_id, [])
            for statistic_id in statistic_ids
        }

    def _get_baselines(
        self, all_series: list[_StatisticSeries]
    ) -> list[_Baseline | None]:
        """Return where each statistic resumes from.

        Runs in the recorder executor, so all statistics share one job, and those
        that resume from the same time share one query. None for a statistic that
        had rows when the update started but has none now (cleared during the
        update): writing it from 0 for this window alone would leave its older
        history missing for good, so it waits for the next update.
        """
        by_start: dict[datetime, list[_StatisticSeries]] = {}
        starts: list[datetime | None] = []
        for series in all_series:
            if series.last_start is None:
                starts.append(None)
                continue
            start = min(
                series.rows[0][0], dt_util.utc_from_timestamp(series.last_start)
            )
            starts.append(start)
            by_start.setdefault(start, []).append(series)
        stats_by_start: dict[datetime, dict[str, list[Any]]] = {}
        for start, group in by_start.items():
            _LOGGER.debug("Getting statistics from: %s", start)
            stats_by_start[start] = statistics_during_period(
                self.hass,
                # Enough before it to tell whether its first cost row is a bill
                start - timedelta(seconds=BILL_SPACING),
                dt_util.utc_from_timestamp(
                    max(cast(float, series.last_start) for series in group)
                )
                + timedelta(seconds=1),
                {series.metadata["statistic_id"] for series in group},
                "hour",
                None,
                {"state", "sum"},
            )
        baselines: list[_Baseline | None] = []
        for series, series_start in zip(all_series, starts, strict=True):
            if series_start is None:
                baselines.append(_Baseline(0.0, None))
                continue
            records = _resume_records(
                stats_by_start[series_start].get(series.metadata["statistic_id"], []),
                series_start.timestamp(),
                series.after_bills,
            )
            if not records:
                baselines.append(None)
                continue
            # A stored row the response has no new value for (unpriced, or the
            # read is missing) is written back, so the sums after it stay right
            new_starts = {start.timestamp() for start, _ in series.rows}
            after: float | None
            if series.replace_first and series_start == series.rows[0][0]:
                total = float(records[0].get("sum") or 0.0) - float(
                    records[0].get("state") or 0.0
                )
                after = None
                kept_records = records
            else:
                total = float(records[0].get("sum") or 0.0)
                after = records[0]["start"]
                kept_records = records[1:]
            baselines.append(
                _Baseline(
                    total,
                    after,
                    [
                        (
                            dt_util.utc_from_timestamp(record["start"]),
                            float(record.get("state") or 0.0),
                        )
                        for record in kept_records
                        if record["start"] not in new_starts
                    ],
                )
            )
        return baselines

    async def _async_add_statistics(
        self, all_series: list[_StatisticSeries]
    ) -> dict[str, datetime]:
        """Add statistics, each resuming from its own stored rows.

        Rows at or before the statistic it resumes from are skipped; the rest
        replace what's there, so data the utility corrects or prices later is
        picked up. Returns the start of the last row written per statistic.
        """
        if not all_series:
            return {}
        baselines = await get_instance(self.hass).async_add_executor_job(
            self._get_baselines, all_series
        )
        written: dict[str, datetime] = {}
        for series, baseline in zip(all_series, baselines, strict=True):
            statistic_id = series.metadata["statistic_id"]
            if baseline is None:
                _LOGGER.debug(
                    "Statistics for %s were removed during the update; skipping",
                    statistic_id,
                )
                continue
            total = baseline.total
            statistics = []
            # New rows replace kept ones, and a later duplicate an earlier one
            for start, state in sorted(
                {**dict(baseline.kept), **dict(series.rows)}.items()
            ):
                if baseline.after is None or start.timestamp() > baseline.after:
                    total += state
                    statistics.append(
                        StatisticData(start=start, state=state, sum=total)
                    )
            if not statistics:
                continue
            _LOGGER.debug("Adding %s statistics for %s", len(statistics), statistic_id)
            async_add_external_statistics(self.hass, series.metadata, statistics)
            written[statistic_id] = statistics[-1]["start"]
        return written

    async def _async_maybe_migrate_statistics(
        self,
        utility_account_id: str,
        migration_map: dict[str, str],
        metadata_map: dict[str, StatisticMetaData],
    ) -> bool:
        """Perform one-time statistics migration based on the provided map.

        Splits negative values from source IDs into target IDs.

        Args:
            utility_account_id: The account ID (for issue_id).
            migration_map: Map from source statistic ID to target statistic ID
                           (e.g., {cost_id: compensation_id}), for targets
                           without statistics.
            metadata_map: Map of all statistic IDs (source and target)
                         to their metadata.

        """
        if not migration_map:
            return False

        need_migration_source_ids = set(migration_map)
        processed_stats: dict[str, list[StatisticData]] = {}

        existing_stats = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            dt_util.utc_from_timestamp(0),
            None,
            need_migration_source_ids,
            "hour",
            None,
            {"start", "state", "sum"},
        )
        for source_id in list(need_migration_source_ids):
            # statistics_during_period leaves out a statistic without rows
            source_stats = existing_stats.get(source_id)
            _LOGGER.debug(
                "Found %d statistics for %s", len(source_stats or []), source_id
            )
            if not source_stats:
                need_migration_source_ids.remove(source_id)
                continue
            target_id = migration_map[source_id]

            updated_source_stats: list[StatisticData] = []
            new_target_stats: list[StatisticData] = []
            updated_source_sum = 0.0
            new_target_sum = 0.0
            need_migration = False

            prev_sum = 0.0
            for stat in source_stats:
                start = dt_util.utc_from_timestamp(stat["start"])
                curr_sum = cast(float, stat["sum"])
                state = curr_sum - prev_sum
                prev_sum = curr_sum
                if state < 0:
                    need_migration = True

                updated_source_state = max(0, state)
                new_target_state = max(0, -state)

                updated_source_sum += updated_source_state
                new_target_sum += new_target_state

                updated_source_stats.append(
                    StatisticData(
                        start=start, state=updated_source_state, sum=updated_source_sum
                    )
                )
                new_target_stats.append(
                    StatisticData(
                        start=start, state=new_target_state, sum=new_target_sum
                    )
                )

            if need_migration:
                processed_stats[source_id] = updated_source_stats
                processed_stats[target_id] = new_target_stats
            else:
                need_migration_source_ids.remove(source_id)

        if not need_migration_source_ids:
            _LOGGER.debug("No migration needed")
            return False

        _LOGGER.info("Starting one-time migration for: %s", need_migration_source_ids)
        for stat_id, stats in processed_stats.items():
            _LOGGER.debug("Applying %d migrated stats for %s", len(stats), stat_id)
            async_add_external_statistics(self.hass, metadata_map[stat_id], stats)

        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id=f"return_to_grid_migration_{self.config_entry.entry_id}_{utility_account_id}",
            config_entry_id=self.config_entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="return_to_grid_migration",
            translation_placeholders={
                "utility_account_id": utility_account_id,
                "energy_settings": "/config/energy",
                "target_ids": "\n".join(
                    {
                        str(metadata_map[v]["name"])
                        for k, v in migration_map.items()
                        if k in need_migration_source_ids
                    }
                ),
            },
        )

        return True

    async def _async_get_bill_reads(
        self, account: Account, start: datetime | None, end: datetime
    ) -> list[CostRead]:
        """Get cost reads at bill resolution.

        start and end must be in the utility's time zone: opower takes their dates.
        """
        _LOGGER.debug("Getting monthly cost reads: %s - %s", start, end)
        try:
            bill_reads = await self.api.async_get_cost_reads(
                account, AggregateType.BILL, start, end
            )
        except ApiException as err:
            _LOGGER.error("Error getting monthly cost reads: %s", err)
            raise
        _LOGGER.debug("Got %s monthly cost reads", len(bill_reads))
        return bill_reads

    async def _async_get_cost_reads(
        self, account: Account, tz: tzinfo | None, start_time: float | None = None
    ) -> tuple[list[CostRead], list[CostRead] | None, list[CostRead]]:
        """Get cost reads.

        If start_time is None, get cost reads since account activation,
        otherwise since start_time - 30 days to allow corrections in data from utilities

        We read at different resolutions depending on age:
        - month resolution for all years (since account activation)
        - day resolution for past 3 years (if account's read resolution supports it)
        - hour resolution for past 2 months (if account's read resolution supports it)

        Returns the merged reads, the bill reads if they were fetched, and the
        day and hour reads.
        """

        def _update_with_finer_cost_reads(
            cost_reads: list[CostRead], finer_cost_reads: list[CostRead]
        ) -> None:
            for i, cost_read in enumerate(cost_reads):
                for j, finer_cost_read in enumerate(finer_cost_reads):
                    if cost_read.start_time == finer_cost_read.start_time:
                        cost_reads[i:] = finer_cost_reads[j:]
                        return
                    if cost_read.end_time == finer_cost_read.start_time:
                        cost_reads[i + 1 :] = finer_cost_reads[j:]
                        return
                    if cost_read.end_time < finer_cost_read.start_time:
                        break
            cost_reads += finer_cost_reads

        if start_time is None:
            start = None
        else:
            start = datetime.fromtimestamp(start_time, tz=tz) - timedelta(days=30)
        end = dt_util.now(tz)
        cost_reads: list[CostRead] = []
        bill_reads: list[CostRead] | None = None
        fine_reads: list[CostRead] = []
        if start_time is None or account.read_resolution is ReadResolution.BILLING:
            bill_reads = await self._async_get_bill_reads(account, start, end)
            cost_reads = list(bill_reads)
            if account.read_resolution is ReadResolution.BILLING:
                return cost_reads, bill_reads, fine_reads

        if start_time is None or account.read_resolution is ReadResolution.DAY:
            daily_start = end - timedelta(days=3 * 365)
            if start is not None:
                daily_start = max(start, daily_start)
            _LOGGER.debug("Getting daily cost reads: %s - %s", daily_start, end)
            try:
                daily_cost_reads = await self.api.async_get_cost_reads(
                    account, AggregateType.DAY, daily_start, end
                )
            except ApiException as err:
                _LOGGER.error("Error getting daily cost reads: %s", err)
                raise
            _LOGGER.debug("Got %s daily cost reads", len(daily_cost_reads))
            _update_with_finer_cost_reads(cost_reads, daily_cost_reads)
            fine_reads += daily_cost_reads
            if account.read_resolution is ReadResolution.DAY:
                return cost_reads, bill_reads, fine_reads

        hourly_start = end - MAX_COST_LAG
        if start is not None:
            hourly_start = max(start, hourly_start)
        _LOGGER.debug("Getting hourly cost reads: %s - %s", hourly_start, end)
        try:
            hourly_cost_reads = await self.api.async_get_cost_reads(
                account, AggregateType.HOUR, hourly_start, end
            )
        except ApiException as err:
            _LOGGER.error("Error getting hourly cost reads: %s", err)
            raise
        _LOGGER.debug("Got %s hourly cost reads", len(hourly_cost_reads))
        _update_with_finer_cost_reads(cost_reads, hourly_cost_reads)
        fine_reads += hourly_cost_reads
        _LOGGER.debug("Got %s cost reads", len(cost_reads))
        return cost_reads, bill_reads, fine_reads
