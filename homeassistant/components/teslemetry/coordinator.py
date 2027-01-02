"""Teslemetry Data Coordinator."""

from abc import abstractmethod
from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict
from datetime import date, datetime, time, timedelta, tzinfo
from functools import partial
import logging
from typing import TYPE_CHECKING, Any, override

from aiohttp import ClientError
from tesla_fleet_api.const import VehicleDataEndpoint
from tesla_fleet_api.exceptions import (
    Forbidden,
    GatewayTimeout,
    InsufficientCredits,
    InvalidResponse,
    InvalidToken,
    LoginRequired,
    RateLimited,
    ServiceUnavailable,
    SubscriptionRequired,
    TeslaFleetError,
)
from tesla_fleet_api.router import (
    LOCAL_SITE_INFO_KEYS,
    merge_live_status,
    merge_site_info,
)
from tesla_fleet_api.tesla.charging import ChargingSession
from tesla_fleet_api.tesla.powerwall import (
    PowerwallClient,
    PowerwallEnergySite,
    PowerwallError,
    PowerwallRateLimitError,
)
from tesla_fleet_api.teslemetry import EnergySite, Teslemetry, Vehicle
from teslemetry_stream import TeslemetryStream
from teslemetry_stream.const import EnergyTotalsEvent, WallConnectorTotalsEvent

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOGGER
from .helpers import (
    async_call_with_token_refresh,
    async_update_device_sw_version,
    flatten,
    gateway_issue_id,
)

if TYPE_CHECKING:
    from .models import TeslemetryConfigEntry

RETRY_EXCEPTIONS = (
    InvalidResponse,
    RateLimited,
    ServiceUnavailable,
    GatewayTimeout,
)


def _get_retry_after(e: TeslaFleetError) -> float:
    """Calculate wait time from exception."""
    if isinstance(e.data, dict):
        if after := e.data.get("after"):
            return float(after)
    return 10.0


VEHICLE_INTERVAL = timedelta(seconds=60)
VEHICLE_WAIT = timedelta(minutes=15)
METADATA_INTERVAL = timedelta(hours=1)
CHARGING_HISTORY_INTERVAL = timedelta(hours=6)
# A failed read makes the sensors unavailable, so do not wait for the next interval.
CHARGING_HISTORY_RETRY_AFTER = timedelta(minutes=15).total_seconds()
# A paired Powerwall's LAN gateway is not on the stream, so it is polled: the
# live document every 5s and the slower-changing config.json every 30s.
ENERGY_LIVE_INTERVAL = timedelta(seconds=5)
ENERGY_LIVE_LOCAL_MAX_BACKOFF = timedelta(minutes=1)
# Wait for consecutive failed local polls before raising gateway_not_found so a
# brief startup miss does not surface a repair.
ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD = 3
ENERGY_CONFIG_INTERVAL = timedelta(seconds=30)
LOCAL_STATUS_INTERVAL = timedelta(seconds=10)
LOCAL_COMPONENTS_INTERVAL = timedelta(seconds=30)
LOCAL_CONFIG_INTERVAL = timedelta(minutes=10)
# Teslemetry streams live_status after each 30s poll of the site, so this long
# without one on a connected stream means Tesla stopped answering for it.
ENERGY_LIVE_STREAM_TIMEOUT = timedelta(minutes=5)

# Start of the day the energy history totals cover. Kept out of
# ENERGY_HISTORY_FIELDS, which is the list of keys that become sensors.
PERIOD_START = "_period_start"

# Wh delivered per Wall Connector DIN on the reported day.
WALL_CONNECTOR_TOTALS = "totals"

# Keys within tariff_content_v2 kept as nested dicts rather than flattened,
# since entities and calendars read them as whole structures.
TARIFF_SKIP_KEYS = ["daily_charges", "demand_charges", "energy_charges", "seasons"]

# Teslemetry's reauth keeps a valid Tesla grant, so only a fresh Tesla login
# that re-asks for declined scopes can restore them.
ISSUE_MISSING_SCOPES = "missing_scopes"
MISSING_SCOPES_URL = "https://teslemetry.com/login?prompt_missing_scopes=1"

# Insufficient credits will not resolve themselves quickly, so back off polling
# instead of hammering the API at the coordinator's normal interval.
INSUFFICIENT_CREDITS_RETRY_AFTER = timedelta(hours=1).total_seconds()

ENDPOINTS = [
    VehicleDataEndpoint.CHARGE_STATE,
    VehicleDataEndpoint.CLIMATE_STATE,
    VehicleDataEndpoint.DRIVE_STATE,
    VehicleDataEndpoint.LOCATION_DATA,
    VehicleDataEndpoint.VEHICLE_STATE,
    VehicleDataEndpoint.VEHICLE_CONFIG,
]


class TeslemetryMetadataCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator to poll for subscription changes via metadata."""

    config_entry: TeslemetryConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        teslemetry: Teslemetry,
    ) -> None:
        """Initialize Teslemetry Metadata coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name="Teslemetry Metadata",
            update_interval=METADATA_INTERVAL,
        )
        self.teslemetry = teslemetry

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch latest metadata for subscription status."""
        try:
            data = await async_call_with_token_refresh(
                self.hass, self.config_entry, self.teslemetry.metadata
            )
        except (InvalidToken, SubscriptionRequired, LoginRequired) as e:
            raise ConfigEntryAuthFailed from e
        except RETRY_EXCEPTIONS as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
                retry_after=_get_retry_after(e),
            ) from e
        except TeslaFleetError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
            ) from e

        return data


class TeslemetryChargingHistoryCoordinator(
    DataUpdateCoordinator[dict[str, list[ChargingSession]] | None]
):
    """Coordinator to poll the Supercharger history of the account."""

    config_entry: TeslemetryConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        teslemetry: Teslemetry,
        vins: set[str],
    ) -> None:
        """Initialize Teslemetry Charging History coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name="Teslemetry Charging History",
            update_interval=CHARGING_HISTORY_INTERVAL,
        )
        self.teslemetry = teslemetry
        self.vins = vins

    @override
    async def _async_update_data(self) -> dict[str, list[ChargingSession]]:
        """Fetch all Supercharger sessions, newest first, grouped by VIN."""
        try:
            sessions = await async_call_with_token_refresh(
                self.hass,
                self.config_entry,
                self.teslemetry.charging.sessions_history,
            )
        except (InvalidToken, SubscriptionRequired, LoginRequired) as e:
            raise ConfigEntryAuthFailed from e
        except Forbidden as e:
            # The vehicle coordinator owns the missing_scopes repair and would
            # clear one created here on its next poll.
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed_missing_scopes",
            ) from e
        except (RateLimited, ServiceUnavailable, GatewayTimeout) as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
                retry_after=_get_retry_after(e),
            ) from e
        except TeslaFleetError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
                retry_after=CHARGING_HISTORY_RETRY_AFTER,
            ) from e
        except (ClientError, TimeoutError) as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="not_ready_connection_error",
                retry_after=CHARGING_HISTORY_RETRY_AFTER,
            ) from e

        # The history can include vehicles that have left the account.
        grouped: dict[str, list[ChargingSession]] = {vin: [] for vin in self.vins}
        for session in sessions:
            if session.vin in grouped:
                grouped[session.vin].append(session)
        return grouped


class TeslemetryVehicleDataCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching data from the Teslemetry API."""

    config_entry: TeslemetryConfigEntry
    vin: str

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        api: Vehicle,
        product: dict[str, Any],
    ) -> None:
        """Initialize Teslemetry Vehicle Update Coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name="Teslemetry Vehicle",
        )
        if product["command_signing"] == "off":
            # Only allow automatic polling if its included
            self.update_interval = VEHICLE_INTERVAL

        self.api = api
        self.vin = product["vin"]
        self.data = flatten(product)

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Update vehicle data using Teslemetry API."""
        try:
            data = (
                await async_call_with_token_refresh(
                    self.hass,
                    self.config_entry,
                    partial(self.api.vehicle_data, endpoints=ENDPOINTS),
                )
            )["response"]
        except (InvalidToken, SubscriptionRequired, LoginRequired) as e:
            raise ConfigEntryAuthFailed from e
        except InsufficientCredits as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed_insufficient_credits",
                retry_after=INSUFFICIENT_CREDITS_RETRY_AFTER,
            ) from e
        except Forbidden as e:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"{ISSUE_MISSING_SCOPES}_{self.config_entry.entry_id}",
                config_entry_id=self.config_entry.entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=ISSUE_MISSING_SCOPES,
                learn_more_url=MISSING_SCOPES_URL,
            )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed_missing_scopes",
            ) from e
        except RETRY_EXCEPTIONS as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
                retry_after=_get_retry_after(e),
            ) from e
        except TeslaFleetError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
            ) from e

        ir.async_delete_issue(
            self.hass, DOMAIN, f"{ISSUE_MISSING_SCOPES}_{self.config_entry.entry_id}"
        )
        data = flatten(data)
        if version := data.get("vehicle_state_car_version"):
            # Consume firmware opportunistically rather than through a listener
            # that would keep this coordinator polling after every entity is
            # disabled. Drop the build suffix (e.g. "2024.44.25 x" -> "2024.44.25").
            async_update_device_sw_version(
                self.hass, self.vin, self.config_entry.entry_id, version.split(" ")[0]
            )
        return data


def _index_wall_connectors(data: dict[str, Any]) -> dict[str, Any]:
    """Convert the live_status wall_connectors list into a DIN-keyed dict."""
    data["wall_connectors"] = {
        wc["din"]: wc for wc in (data.get("wall_connectors") or [])
    }
    return data


class TeslemetryEnergySiteLiveCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage energy site live status from the Teslemetry stream.

    Cloud updates are driven by ``live_status`` stream events; the REST update
    method is retained for the deterministic setup cold read and manual
    recovery only, so success/error state is stream-owned. A paired site also
    polls its LAN gateway and overlays the locally-owned keys, without touching
    that state.
    """

    config_entry: TeslemetryConfigEntry
    updated_once: bool

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        api: EnergySite,
        data: dict[str, Any],
        stream: TeslemetryStream,
    ) -> None:
        """Initialize Teslemetry Energy Site Live coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name="Teslemetry Energy Site Live",
        )
        self.api = api
        self._stream = stream
        self._cancel_stream_timeout: CALLBACK_TYPE | None = None
        config_entry.async_on_unload(self._async_cancel_stream_timeout)
        self._async_restart_stream_timeout()
        self._local: PowerwallEnergySite | None = None
        # Kept un-indexed as the merge base, since _index_wall_connectors mutates.
        self._cloud_live = deepcopy(data)
        self._local_live: dict[str, Any] | None = None
        self._local_poll_in_progress = False
        self._local_backoff_ticks = 1
        self._local_ticks_to_skip = 0
        self._local_failures = 0
        self._on_gateway_not_found: Callable[[], None] | None = None
        self._local_reached = False
        self.data = _index_wall_connectors(data)

    @property
    def local_live_available(self) -> bool:
        """Return if the last LAN gateway read succeeded."""
        return self._local_live is not None

    def enable_local_polling(
        self,
        local: PowerwallEnergySite,
        *,
        on_gateway_not_found: Callable[[], None] | None = None,
    ) -> None:
        """Poll a paired site's LAN gateway and merge it over the cloud stream."""
        self._local = local
        self._on_gateway_not_found = on_gateway_not_found

        @callback
        def _async_clear_gateway_not_found() -> None:
            self._on_gateway_not_found = None

        self.config_entry.async_on_unload(_async_clear_gateway_not_found)
        # Its own timer, not update_interval, so stream pushes cannot postpone it.
        self.config_entry.async_on_unload(
            async_track_time_interval(
                self.hass,
                partial(self._async_local_poll, local),
                ENERGY_LIVE_INTERVAL,
            )
        )

    async def _async_local_poll(
        self, local: PowerwallEnergySite, now: datetime
    ) -> None:
        """Read the LAN gateway and publish the merged view.

        A failed read falls back to the cloud values and doubles the gap between
        reads up to ENERGY_LIVE_LOCAL_MAX_BACKOFF.
        """
        # live_status is several sequential reads and can outrun the interval.
        if self._local_poll_in_progress:
            return
        # Skip ticks rather than reschedule so the unload-cancelled timer is kept.
        if self._local_ticks_to_skip:
            self._local_ticks_to_skip -= 1
            return
        self._local_poll_in_progress = True
        try:
            try:
                local_live = (await local.live_status())["response"]
            except PowerwallError as e:
                self._local_live = None
                LOGGER.log(
                    logging.DEBUG if self._local_backoff_ticks > 1 else logging.WARNING,
                    "Local live poll for %s failed, using cloud values: %s",
                    self.api.energy_site_id,
                    e,
                )
                self._local_backoff_ticks = min(
                    self._local_backoff_ticks * 2,
                    ENERGY_LIVE_LOCAL_MAX_BACKOFF // ENERGY_LIVE_INTERVAL,
                )
                self._local_ticks_to_skip = self._local_backoff_ticks - 1
                if self._on_gateway_not_found is not None and not isinstance(
                    e, PowerwallRateLimitError
                ):
                    self._local_failures += 1
                    if self._local_failures >= ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD:
                        on_gateway_not_found = self._on_gateway_not_found
                        self._on_gateway_not_found = None
                        on_gateway_not_found()
            else:
                if self._local_backoff_ticks > 1:
                    LOGGER.info(
                        "Local live poll for %s recovered", self.api.energy_site_id
                    )
                self._local_backoff_ticks = 1
                self._local_failures = 0
                self._on_gateway_not_found = None
                # load_power goes negative when the gateway omits AC-coupled solar.
                self._local_live = local_live
                if not self._local_reached:
                    self._local_reached = True
                    ir.async_delete_issue(
                        self.hass,
                        DOMAIN,
                        gateway_issue_id(
                            self.config_entry.entry_id, self.api.energy_site_id
                        ),
                    )
            self.data = self._merged()
            # Not async_set_updated_data: availability stays with the stream.
            self.async_update_listeners()
        finally:
            self._local_poll_in_progress = False

    def _merged(self) -> dict[str, Any]:
        """Overlay the cached local snapshot onto the cached cloud snapshot."""
        return _index_wall_connectors(
            merge_live_status(self._cloud_live, self._local_live)
        )

    @callback
    def _async_cancel_stream_timeout(self) -> None:
        if self._cancel_stream_timeout is not None:
            self._cancel_stream_timeout()
            self._cancel_stream_timeout = None

    @callback
    def _async_restart_stream_timeout(self) -> None:
        self._async_cancel_stream_timeout()
        self._cancel_stream_timeout = async_call_later(
            self.hass, ENERGY_LIVE_STREAM_TIMEOUT, self._async_handle_stream_timeout
        )

    @callback
    def _async_handle_stream_timeout(self, _now: datetime) -> None:
        """Fail the coordinator when a connected stream stops sending live_status."""
        self._cancel_stream_timeout = None
        # The connection listener reports a dropped stream; check again later.
        if not self._stream.connected:
            self._async_restart_stream_timeout()
            return
        self.async_set_update_error(
            UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="live_status_timeout",
                translation_placeholders={
                    "site_id": str(self.api.energy_site_id),
                    "minutes": str(
                        int(ENERGY_LIVE_STREAM_TIMEOUT.total_seconds() // 60)
                    ),
                },
            )
        )

    def handle_stream_update(self, data: dict[str, Any]) -> None:
        """Handle a live_status document from the stream."""
        self._async_restart_stream_timeout()
        if self._local is None:
            self.async_set_updated_data(_index_wall_connectors(data))
            return
        self._cloud_live = data
        self.async_set_updated_data(self._merged())

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Cold-read the cloud live_status (setup and manual recovery only)."""
        try:
            data: dict[str, Any] = (
                await async_call_with_token_refresh(
                    self.hass, self.config_entry, self.api.live_status
                )
            )["response"]
        except (InvalidToken, SubscriptionRequired, LoginRequired) as e:
            raise ConfigEntryAuthFailed from e
        except RETRY_EXCEPTIONS as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
                retry_after=_get_retry_after(e),
            ) from e
        except TeslaFleetError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
            ) from e
        self._async_restart_stream_timeout()
        if self._local is None:
            return _index_wall_connectors(data)
        self._cloud_live = data
        return self._merged()


class TeslemetryEnergySiteInfoCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage energy site info from the Teslemetry stream.

    Site info and the V2 tariff are two independently replaceable partitions.
    The flattened coordinator view is recomposed from both whenever either
    changes, so a removed field or a cleared tariff never lingers. Cloud updates
    are driven by stream events; the REST update method is retained for the
    deterministic setup cold read and manual recovery only, so success/error
    state is stream-owned. A paired site also polls its LAN ``config.json`` and
    overlays the locally-owned keys, without touching that state.
    """

    config_entry: TeslemetryConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        api: EnergySite,
        product: dict[str, Any],
    ) -> None:
        """Initialize Teslemetry Energy Info coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name="Teslemetry Energy Site Info",
        )
        self.api = api
        self._site_info: dict[str, Any] = product
        self._tariff_content_v2: dict[str, Any] | None = None
        self._local: PowerwallEnergySite | None = None
        self._local_config: dict[str, Any] | None = None
        self._cloud_optimistic: dict[str, Any] = {}
        # Lets a poll in flight detect a command that landed during its read.
        self._local_config_generation = 0
        self._local_poll_in_progress = False
        self.data = product

    def enable_local_polling(self, local: PowerwallEnergySite) -> None:
        """Poll a paired site's LAN config.json and merge it over the cloud."""
        self._local = local
        # Its own timer, not update_interval, so stream pushes cannot postpone it.
        self.config_entry.async_on_unload(
            async_track_time_interval(
                self.hass,
                partial(self._async_local_poll, local),
                ENERGY_CONFIG_INTERVAL,
            )
        )

    async def _async_local_poll(
        self, local: PowerwallEnergySite, now: datetime
    ) -> None:
        """Read the LAN config.json and publish the merged view.

        A failed read falls back to the cloud values.
        """
        if self._local_poll_in_progress:
            return
        self._local_poll_in_progress = True
        generation = self._local_config_generation
        try:
            try:
                local_config = await local.local_config()
            except PowerwallError as e:
                local_config = None
                LOGGER.debug(
                    "Local config poll for %s failed, using cloud values: %s",
                    self.api.energy_site_id,
                    e,
                )
            # A command landed mid-read, so this snapshot predates its value.
            if self._local_config_generation != generation:
                return
            self._local_config = local_config
            if local_config is not None:
                for key in LOCAL_SITE_INFO_KEYS:
                    # A key the gateway did not report keeps its held value.
                    if local_config.get(key) is not None:
                        self._cloud_optimistic.pop(key, None)
            self.data = self._merged()
            # Not async_set_updated_data: availability stays with the stream.
            self.async_update_listeners()
        finally:
            self._local_poll_in_progress = False

    def async_set_command_value(self, key: str, value: Any) -> None:
        """Hold a successful command value until its source next reports.

        Every key is held until the next cloud site_info, and on a paired site
        a locally-owned key also until a LAN poll reports it, so no update in
        between can revert it.
        """
        if self._local is not None and key in LOCAL_SITE_INFO_KEYS:
            self._local_config = {**(self._local_config or {}), key: value}
            self._local_config_generation += 1
        self._cloud_optimistic[key] = value
        self.data = self._merged()
        self.async_update_listeners()

    def _compose(self) -> dict[str, Any]:
        """Flatten the two partitions into the coordinator view."""
        result = flatten(self._site_info, skip_keys=TARIFF_SKIP_KEYS)
        if self._tariff_content_v2 is not None:
            result.update(
                flatten(
                    {"tariff_content_v2": self._tariff_content_v2},
                    skip_keys=TARIFF_SKIP_KEYS,
                )
            )
        return result

    def _merged(self) -> dict[str, Any]:
        """Overlay the local config onto the cloud view and held command values."""
        return merge_site_info(
            self._compose() | self._cloud_optimistic, self._local_config
        )

    def _ingest_site_info(self, site_info: dict[str, Any]) -> dict[str, Any]:
        """Split a full REST site_info response into both partitions.

        The REST document carries both tariff versions inline; the V2 tariff
        moves to its own partition (matching the slim stream event shape) so
        removal semantics stay identical across both delivery paths.
        """
        site_info = dict(site_info)
        self._tariff_content_v2 = site_info.pop("tariff_content_v2", None)
        self._site_info = site_info
        self._cloud_optimistic = {}
        return self._merged()

    def handle_site_info(self, site_info: dict[str, Any]) -> None:
        """Handle a slim site_info document from the stream."""
        self._site_info = site_info
        self._cloud_optimistic = {}
        self.async_set_updated_data(self._merged())

    def handle_tariff_content_v2(self, tariff: dict[str, Any] | None) -> None:
        """Handle a V2 tariff document (or removal) from the stream."""
        self._tariff_content_v2 = tariff
        self.async_set_updated_data(self._merged())

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Cold-read the cloud site_info (setup and manual recovery only)."""
        try:
            data = (
                await async_call_with_token_refresh(
                    self.hass, self.config_entry, self.api.site_info
                )
            )["response"]
        except (InvalidToken, SubscriptionRequired, LoginRequired) as e:
            raise ConfigEntryAuthFailed from e
        except RETRY_EXCEPTIONS as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
                retry_after=_get_retry_after(e),
            ) from e
        except TeslaFleetError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"message": e.message},
            ) from e

        return self._ingest_site_info(data)


class TeslemetryStreamTotalsCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Base class for daily energy totals pushed by the Teslemetry stream.

    The server sums each day itself and publishes the totals; there is no
    REST poll and no local accumulation.
    """

    config_entry: TeslemetryConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        site_id: int,
        name: str,
    ) -> None:
        """Initialize the stream totals coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{name} {site_id}",
        )
        self.site_id = site_id
        self.time_zone: tzinfo | None = None
        self.data = {}

    async def async_set_time_zone(self, name: str | None) -> None:
        """Resolve the site's installation timezone."""
        if not name:
            return
        if (zone := await dt_util.async_get_time_zone(name)) is None:
            LOGGER.warning(
                "Unknown timezone %s for energy site %s, falling back to the Home Assistant timezone",
                name,
                self.site_id,
            )
            return
        self.time_zone = zone

    def _period_start(self, day: str) -> datetime:
        """Return the start of a site-local day reported by the stream."""
        # The server finalises a day after the site's local midnight, so a late
        # event must stay on the day it reports rather than the current one.
        return datetime.combine(
            date.fromisoformat(day),
            time(),
            tzinfo=self.time_zone or dt_util.get_default_time_zone(),
        )


class TeslemetryEnergyHistoryCoordinator(TeslemetryStreamTotalsCoordinator):
    """Class to manage energy site history totals from the Teslemetry stream."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        site_id: int,
    ) -> None:
        """Initialize Teslemetry Energy History coordinator."""
        super().__init__(hass, config_entry, site_id, "Teslemetry Energy History")

    def handle_stream_update(self, event: EnergyTotalsEvent) -> None:
        """Handle an energy_totals document from the stream."""
        data: dict[str, Any] = asdict(event.totals)
        data[PERIOD_START] = self._period_start(event.date)
        self.async_set_updated_data(data)


class TeslemetryLocalCoordinator[_DataT](DataUpdateCoordinator[_DataT]):
    """Base class for polling a locally paired Powerwall gateway."""

    config_entry: TeslemetryConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        client: PowerwallClient,
        name: str,
        update_interval: timedelta,
    ) -> None:
        """Initialize a local Powerwall coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=name,
            update_interval=update_interval,
        )
        self.client = client

    @abstractmethod
    async def _async_fetch(self) -> _DataT:
        """Fetch the payload from the local gateway."""

    @override
    async def _async_update_data(self) -> _DataT:
        """Update data from the local gateway."""
        try:
            return await self._async_fetch()
        except PowerwallError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="local_update_failed",
                translation_placeholders={"message": str(e)},
            ) from e


class TeslemetryLocalStatusCoordinator(TeslemetryLocalCoordinator[dict[str, Any]]):
    """Class to poll the status of a locally paired Powerwall gateway."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        client: PowerwallClient,
        site_id: int,
    ) -> None:
        """Initialize the local Powerwall status coordinator."""
        super().__init__(
            hass,
            config_entry,
            client,
            f"Teslemetry Powerwall Status {site_id}",
            LOCAL_STATUS_INTERVAL,
        )

    @override
    async def _async_fetch(self) -> dict[str, Any]:
        """Fetch the gateway status."""
        return await self.client.get_status()


class TeslemetryWallConnectorTotalsCoordinator(TeslemetryStreamTotalsCoordinator):
    """Class to manage daily Wall Connector energy totals from the Teslemetry stream."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        site_id: int,
    ) -> None:
        """Initialize Teslemetry Wall Connector Totals coordinator."""
        super().__init__(
            hass, config_entry, site_id, "Teslemetry Wall Connector Totals"
        )
        self._created_at: datetime | None = None

    def handle_stream_update(self, event: WallConnectorTotalsEvent) -> None:
        """Handle a wall_connector_totals document from the stream."""
        # A connect-time replay can be older than a live event already applied.
        if self._created_at is not None and event.created_at < self._created_at:
            return
        self._created_at = event.created_at
        self.async_set_updated_data(
            {
                WALL_CONNECTOR_TOTALS: event.totals,
                PERIOD_START: self._period_start(event.date),
            }
        )


class TeslemetryLocalComponentsCoordinator(TeslemetryLocalCoordinator[dict[str, Any]]):
    """Class to poll the components of a locally paired Powerwall gateway."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        client: PowerwallClient,
        site_id: int,
    ) -> None:
        """Initialize the local Powerwall components coordinator."""
        super().__init__(
            hass,
            config_entry,
            client,
            f"Teslemetry Powerwall Components {site_id}",
            LOCAL_COMPONENTS_INTERVAL,
        )

    @override
    async def _async_fetch(self) -> dict[str, Any]:
        """Fetch the gateway components."""
        return await self.client.get_components()


class TeslemetryLocalConfigCoordinator(TeslemetryLocalCoordinator[dict[str, Any]]):
    """Class to poll the configuration of a locally paired Powerwall gateway."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TeslemetryConfigEntry,
        client: PowerwallClient,
        site_id: int,
    ) -> None:
        """Initialize the local Powerwall configuration coordinator."""
        super().__init__(
            hass,
            config_entry,
            client,
            f"Teslemetry Powerwall Config {site_id}",
            LOCAL_CONFIG_INTERVAL,
        )

    @override
    async def _async_fetch(self) -> dict[str, Any]:
        """Fetch the gateway configuration."""
        return await self.client.get_config()
