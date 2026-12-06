"""Coordinator to handle Opower connections."""

from dataclasses import dataclass
from datetime import datetime, timedelta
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

type OpowerConfigEntry = ConfigEntry[OpowerCoordinator]


@dataclass
class OpowerData:
    """Class to hold Opower data."""

    account: Account
    forecast: Forecast | None
    last_changed: datetime | None
    last_updated: datetime


class OpowerCoordinator(DataUpdateCoordinator[dict[str, OpowerData]]):
    """Handle fetching Opower data, updating sensors and inserting statistics."""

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
            # Data is updated daily on Opower.
            # Refresh every 12h to be at most 12h behind.
            update_interval=timedelta(hours=12),
        )
        self.api = Opower(
            async_create_clientsession(hass, cookie_jar=create_cookie_jar()),
            config_entry.data[CONF_UTILITY],
            config_entry.data[CONF_USERNAME],
            config_entry.data[CONF_PASSWORD],
            config_entry.data.get(CONF_TOTP_SECRET),
            config_entry.data.get(CONF_LOGIN_DATA),
        )

        @callback
        def _dummy_listener() -> None:
            pass

        # Force the coordinator to periodically update by
        # registering at least one listener.
        # Needed when the _async_update_data below returns {}
        # for utilities that don't provide forecast, which results
        # to no sensors added, no registered listeners, and thus
        # _async_update_data not periodically getting called which
        # is needed for _insert_statistics.
        self.async_add_listener(_dummy_listener)

    @override
    async def _async_update_data(
        self,
    ) -> dict[str, OpowerData]:
        """Fetch data from API endpoint."""
        try:
            # Login expires after a few minutes.
            # Given the infrequent updating (every 12h)
            # assume previous session has expired and re-login.
            await self.api.async_login()
        except (InvalidAuth, MfaChallenge) as err:
            raise ConfigEntryAuthFailed from err
        except CannotConnect as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="login_error",
                translation_placeholders={"error": str(err)},
            ) from err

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

        # Because Opower provides historical usage/cost with a delay of a couple of days
        # we need to insert data into statistics.
        last_changed_per_account = await self._insert_statistics(accounts)
        return {
            account.utility_account_id: OpowerData(
                account=account,
                forecast=forecasts.get(account.utility_account_id),
                last_changed=last_changed_per_account.get(account.utility_account_id),
                last_updated=dt_util.utcnow(),
            )
            for account in accounts
        }

    async def _insert_statistics(self, accounts: list[Account]) -> dict[str, datetime]:
        """Insert Opower statistics."""
        last_changed_per_account: dict[str, datetime] = {}
        for account in accounts:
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
            cost_statistic_id = f"{DOMAIN}:{id_prefix}_energy_cost"
            compensation_statistic_id = f"{DOMAIN}:{id_prefix}_energy_compensation"
            consumption_statistic_id = f"{DOMAIN}:{id_prefix}_energy_consumption"
            return_statistic_id = f"{DOMAIN}:{id_prefix}_energy_return"
            _LOGGER.debug(
                "Updating Statistics for %s, %s, %s, and %s",
                cost_statistic_id,
                compensation_statistic_id,
                consumption_statistic_id,
                return_statistic_id,
            )

            name_prefix = (
                f"Opower {self.api.utility.subdomain()} "
                f"{account.meter_type.name.lower()} {account.utility_account_id}"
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
            consumption_metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{name_prefix} consumption",
                source=DOMAIN,
                statistic_id=consumption_statistic_id,
                unit_class=consumption_unit_class,
                unit_of_measurement=consumption_unit,
            )
            return_metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{name_prefix} return",
                source=DOMAIN,
                statistic_id=return_statistic_id,
                unit_class=consumption_unit_class,
                unit_of_measurement=consumption_unit,
            )

            last_stats = await get_instance(self.hass).async_add_executor_job(
                self._get_last_statistics,
                (
                    consumption_statistic_id,
                    cost_statistic_id,
                    compensation_statistic_id,
                ),
            )
            last_stat = last_stats[consumption_statistic_id]
            if not last_stat:
                _LOGGER.debug("Updating statistic for the first time")
                (
                    cost_reads,
                    bill_reads,
                    bill_costs,
                ) = await self._async_get_cost_reads(
                    account, self.api.utility.timezone()
                )
                money_rows: dict[str, list[Any]] = {
                    cost_statistic_id: [],
                    compensation_statistic_id: [],
                }
                consumption_sum = 0.0
                return_sum = 0.0
                last_stats_time = None
            else:
                migrated = await self._async_maybe_migrate_statistics(
                    account.utility_account_id,
                    {
                        cost_statistic_id: compensation_statistic_id,
                        consumption_statistic_id: return_statistic_id,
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
                    # asynchronously. Update the statistics in the next refresh in 12h.
                    _LOGGER.debug(
                        "Statistics migration completed. Skipping update for now"
                    )
                    continue
                cost_reads, bill_reads, bill_costs = await self._async_get_cost_reads(
                    account, self.api.utility.timezone(), last_stat[0]["start"]
                )
                if bill_costs is None:
                    bill_costs = _on_bill_costs(
                        last_stat,
                        last_stats[cost_statistic_id],
                        last_stats[compensation_statistic_id],
                    )
                bill_costs = (
                    bill_costs and account.read_resolution is not ReadResolution.BILLING
                )
                if not cost_reads and not bill_costs:
                    _LOGGER.debug("No recent usage/cost data. Skipping update")
                    continue
                start = dt_util.utc_from_timestamp(last_stat[0]["start"])
                if cost_reads:
                    start = min(cost_reads[0].start_time, start)
                _LOGGER.debug("Getting statistics at: %s", start)
                # In the common case there should be a previous statistic at start time
                # so we only need to fetch one statistic. If there isn't any, fetch all.
                stats = await get_instance(self.hass).async_add_executor_job(
                    self._get_statistics,
                    start,
                    {consumption_statistic_id, return_statistic_id},
                )
                # We are in this code path only if get_last_statistics found a stat
                # so statistics_during_period should also have found at least one.
                assert stats

                def _safe_get_sum(records: list[Any]) -> float:
                    if records and "sum" in records[0]:
                        return float(records[0]["sum"])
                    return 0.0

                consumption_sum = _safe_get_sum(stats.get(consumption_statistic_id, []))
                return_sum = _safe_get_sum(stats.get(return_statistic_id, []))
                last_stats_time = stats[consumption_statistic_id][0]["start"]
                money_rows = {
                    cost_statistic_id: last_stats[cost_statistic_id],
                    compensation_statistic_id: last_stats[compensation_statistic_id],
                }
                # Bill costs aren't stored at usage timestamps, so they continue
                # from their own last rows. Interval costs are recomputed from the
                # usage anchor when they're stored there, to pick up revisions.
                if not bill_costs:
                    anchor = dt_util.utc_from_timestamp(last_stats_time)
                    money_rows |= await get_instance(self.hass).async_add_executor_job(
                        statistics_during_period,
                        self.hass,
                        anchor,
                        anchor + timedelta(seconds=1),
                        set(money_rows),
                        "hour",
                        None,
                        {"sum"},
                    )

            if cost_reads:
                last_changed_per_account[account.utility_account_id] = cost_reads[
                    -1
                ].start_time
            elif last_stats_time is not None:
                last_changed_per_account[account.utility_account_id] = (
                    dt_util.utc_from_timestamp(last_stats_time)
                )

            cost_statistics: list[StatisticData] = []
            compensation_statistics: list[StatisticData] = []
            consumption_statistics = []
            return_statistics = []
            money = (
                (money_rows[cost_statistic_id], cost_statistics, 1),
                (money_rows[compensation_statistic_id], compensation_statistics, -1),
            )
            money_sums = [rows[0]["sum"] if rows else 0.0 for rows, _, _ in money]

            for cost_read in cost_reads:
                start = cost_read.start_time
                if last_stats_time is not None and start.timestamp() <= last_stats_time:
                    continue

                # Prefer the meter's own import and export registers when the
                # utility publishes them. Splitting the net consumption on its
                # sign undercounts both directions on a net-metered site,
                # because an interval that is net-export can still contain real
                # import (and vice versa).
                if cost_read.imported is not None and cost_read.exported is not None:
                    consumption_state = cost_read.imported
                    return_state = cost_read.exported
                else:
                    consumption_state = max(0, cost_read.consumption)
                    return_state = max(0, -cost_read.consumption)

                consumption_sum += consumption_state
                return_sum += return_state

                for index, (rows, statistics, sign) in enumerate(money):
                    if bill_costs or (rows and start.timestamp() <= rows[0]["start"]):
                        continue
                    state = max(0, sign * cost_read.provided_cost)
                    money_sums[index] += state
                    statistics.append(
                        StatisticData(start=start, state=state, sum=money_sums[index])
                    )
                consumption_statistics.append(
                    StatisticData(
                        start=start, state=consumption_state, sum=consumption_sum
                    )
                )
                return_statistics.append(
                    StatisticData(start=start, state=return_state, sum=return_sum)
                )

            if bill_costs:
                cost_rows = money_rows[cost_statistic_id]
                compensation_rows = money_rows[compensation_statistic_id]
                if last_stat:
                    bill_reads = await self._async_get_bill_reads(
                        account,
                        dt_util.utc_from_timestamp(
                            min(cost_rows[0]["start"], compensation_rows[0]["start"])
                        )
                        if cost_rows and compensation_rows
                        else None,
                        dt_util.now(),
                    )
                # A bill that isn't rated yet comes back as $0. Appending it
                # would block the finalized bill from being added later.
                while bill_reads and not bill_reads[-1].provided_cost:
                    bill_reads = bill_reads[:-1]
                for index, (rows, statistics, sign) in enumerate(money):
                    for bill_read in bill_reads:
                        if (
                            rows
                            and bill_read.start_time.timestamp() <= rows[0]["start"]
                        ):
                            continue
                        state = max(0, sign * bill_read.provided_cost)
                        money_sums[index] += state
                        statistics.append(
                            StatisticData(
                                start=bill_read.start_time,
                                state=state,
                                sum=money_sums[index],
                            )
                        )

            _LOGGER.debug(
                "Adding %s statistics for %s",
                len(cost_statistics),
                cost_statistic_id,
            )
            async_add_external_statistics(self.hass, cost_metadata, cost_statistics)
            _LOGGER.debug(
                "Adding %s statistics for %s",
                len(compensation_statistics),
                compensation_statistic_id,
            )
            async_add_external_statistics(
                self.hass, compensation_metadata, compensation_statistics
            )
            _LOGGER.debug(
                "Adding %s statistics for %s",
                len(consumption_statistics),
                consumption_statistic_id,
            )
            async_add_external_statistics(
                self.hass, consumption_metadata, consumption_statistics
            )
            _LOGGER.debug(
                "Adding %s statistics for %s",
                len(return_statistics),
                return_statistic_id,
            )
            async_add_external_statistics(self.hass, return_metadata, return_statistics)

        return last_changed_per_account

    def _get_last_statistics(
        self, statistic_ids: tuple[str, ...]
    ) -> dict[str, list[Any]]:
        """Get the last two statistics of each statistic ID, newest first."""
        return {
            statistic_id: get_last_statistics(
                self.hass, 2, statistic_id, True, {"sum"}
            ).get(statistic_id, [])
            for statistic_id in statistic_ids
        }

    def _get_statistics(
        self, start: datetime, statistic_ids: set[str]
    ) -> dict[str, list[Any]]:
        """Get the statistics at start, or the oldest statistics after start."""
        stats: dict[str, list[Any]] = {}
        for end in (start + timedelta(seconds=1), None):
            stats = statistics_during_period(
                self.hass,
                start,
                end,
                statistic_ids,
                "hour",
                None,
                {"sum"},
            )
            if stats:
                break
            if end:
                _LOGGER.debug(
                    "Not found. Trying to find the oldest statistic after %s",
                    start,
                )
        return stats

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
                           (e.g., {cost_id: compensation_id}).
            metadata_map: Map of all statistic IDs (source and target)
                         to their metadata.

        """
        if not migration_map:
            return False

        need_migration_source_ids = await get_instance(
            self.hass
        ).async_add_executor_job(self._get_need_migration_source_ids, migration_map)
        if not need_migration_source_ids:
            return False

        _LOGGER.info("Starting one-time migration for: %s", need_migration_source_ids)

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
            source_stats = existing_stats.get(source_id)
            if not source_stats:
                need_migration_source_ids.remove(source_id)
                continue
            _LOGGER.debug("Found %d statistics for %s", len(source_stats), source_id)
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

    def _get_need_migration_source_ids(self, migration_map: dict[str, str]) -> set[str]:
        """Return the source IDs whose target statistic does not exist yet."""
        need_migration_source_ids = set()
        for source_id, target_id in migration_map.items():
            last_target_stat = get_last_statistics(
                self.hass,
                1,
                target_id,
                True,
                set(),
            )
            if not last_target_stat:
                need_migration_source_ids.add(source_id)
        return need_migration_source_ids

    async def _async_get_bill_reads(
        self, account: Account, start: datetime | None, end: datetime
    ) -> list[CostRead]:
        """Get cost reads at bill resolution."""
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
        self, account: Account, time_zone_str: str, start_time: float | None = None
    ) -> tuple[list[CostRead], list[CostRead], bool | None]:
        """Get cost reads.

        If start_time is None, get cost reads since account activation,
        otherwise since start_time - 30 days to allow corrections in data from utilities

        We read at different resolutions depending on age:
        - month resolution for all years (since account activation)
        - day resolution for past 3 years (if account's read resolution supports it)
        - hour resolution for past 2 months (if account's read resolution supports it)

        Returns the merged cost reads, the bill reads if they were fetched, and
        whether costs only come with bills, going by the day and hour reads.
        Utilities like ConEd, PSE and SCL only provide costs at bill resolution.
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

        tz = await dt_util.async_get_time_zone(time_zone_str)
        if start_time is None:
            start = None
        else:
            start = datetime.fromtimestamp(start_time, tz=tz) - timedelta(days=30)
        end = dt_util.now(tz)
        cost_reads: list[CostRead] = []
        bill_reads: list[CostRead] = []
        fine_reads: list[CostRead] = []
        if start_time is None or account.read_resolution is ReadResolution.BILLING:
            bill_reads = await self._async_get_bill_reads(account, start, end)
            cost_reads = list(bill_reads)
            if account.read_resolution is ReadResolution.BILLING:
                return cost_reads, bill_reads, False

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
                return cost_reads, bill_reads, _bill_costs(fine_reads)

        hourly_start = end - timedelta(days=2 * 30)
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
        return cost_reads, bill_reads, _bill_costs(fine_reads)


def _bill_costs(reads: list[CostRead]) -> bool | None:
    """Return whether the reads have usage but every cost is $0.

    Return None if the reads have neither usage nor cost.
    """
    if any(read.provided_cost for read in reads):
        return False
    if any(read.consumption or read.imported or read.exported for read in reads):
        return True
    return None


def _on_bill_costs(usage_rows: list[Any], *money_rows_list: list[Any]) -> bool:
    """Return whether bill costs were stored, going by the last statistics.

    Interval costs are stored at every usage timestamp, while bill costs are
    stored at the start of each bill, so their last timestamps differ.
    """
    usage_starts = [row["start"] for row in usage_rows]
    for money_rows in money_rows_list:
        count = min(len(money_rows), len(usage_starts))
        if [row["start"] for row in money_rows[:count]] != usage_starts[:count]:
            return True
    return False
