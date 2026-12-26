"""Tessie Data Coordinator."""

import asyncio
from datetime import timedelta
from http import HTTPStatus
import logging
import time
from typing import TYPE_CHECKING, Any, override

from aiohttp import ClientError, ClientResponseError
from tesla_fleet_api.const import TeslaEnergyPeriod
from tesla_fleet_api.exceptions import InvalidToken, MissingToken, TeslaFleetError
from tesla_fleet_api.tessie import EnergySite, Vehicle

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN, ENERGY_HISTORY_FIELDS

if TYPE_CHECKING:
    from . import TessieConfigEntry

# This matches the update interval Tessie performs server side
TESSIE_SYNC_INTERVAL = 10
TESSIE_FLEET_API_SYNC_INTERVAL = timedelta(seconds=30)
TESSIE_ENERGY_HISTORY_INTERVAL = timedelta(seconds=60)

_LOGGER = logging.getLogger(__name__)


def flatten(data: dict[str, Any], parent: str | None = None) -> dict[str, Any]:
    """Flatten the data structure."""
    result = {}
    for key, value in data.items():
        if parent:
            key = f"{parent}_{key}"
        if isinstance(value, dict):
            result.update(flatten(value, key))
        else:
            result[key] = value
    return result


class TessieStateUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching data from the Tessie API."""

    config_entry: TessieConfigEntry
    last_refresh_started_at: float = 0.0
    _refreshing = False
    _snapshot_unsub: CALLBACK_TYPE | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TessieConfigEntry,
        api: Vehicle,
        api_key: str,
        vin: str,
        data: dict[str, Any],
    ) -> None:
        """Initialize Tessie Data Update Coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="Tessie",
            update_interval=timedelta(seconds=TESSIE_SYNC_INTERVAL),
        )
        self.api = api
        self.api_key = api_key
        self.vin = vin
        self.session = async_get_clientsession(hass)
        self.data = flatten(data)
        self._queued_snapshots: set[CALLBACK_TYPE] = set()
        self._refresh_callbacks: set[CALLBACK_TYPE] = set()

    async def async_request_snapshot(self, listener: CALLBACK_TYPE) -> None:
        """Deliver a manual update even if the coordinator debounces the request."""
        self._queued_snapshots.add(listener)
        # Removing the last coordinator listener cancels debounced reads.
        if self._snapshot_unsub is None:
            self._snapshot_unsub = self.async_add_listener(lambda: None)
        if not self._refreshing:
            await self.async_request_refresh()

    @callback
    def async_cancel_snapshot(self, listener: CALLBACK_TYPE) -> None:
        """Drop a removed entity's request without cancelling other requests."""
        self._queued_snapshots.discard(listener)
        self._refresh_callbacks.discard(listener)
        if not self._queued_snapshots:
            self._release_snapshot()

    @callback
    def _release_snapshot(self) -> None:
        """Remove the temporary listener before normal coordinator notification."""
        if self._snapshot_unsub is not None:
            self._snapshot_unsub()
            self._snapshot_unsub = None

    @callback
    def async_on_refresh_finished(self, listener: CALLBACK_TYPE) -> bool:
        """Register a one-shot listener only if a /state request is in progress."""
        if not self._refreshing:
            return False
        self._refresh_callbacks.add(listener)
        return True

    @callback
    @override
    def _async_refresh_finished(self) -> None:
        """Finish pending command and telemetry updates before notifying listeners."""
        if self._queued_snapshots:
            # Requests received during this read need one subsequent snapshot.
            self.config_entry.async_create_task(
                self.hass, self.async_request_refresh(), "Tessie manual refresh"
            )
        else:
            self._release_snapshot()
        callbacks, self._refresh_callbacks = self._refresh_callbacks, set()
        for listener in callbacks:
            listener()

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Update vehicle data using Tessie API."""
        self.last_refresh_started_at = time.monotonic()
        self._refresh_callbacks.update(self._queued_snapshots)
        self._queued_snapshots.clear()
        self._refreshing = True
        try:
            vehicle = await self.api.state(use_cache=True)
        except asyncio.CancelledError:
            # Only task cancellation skips the coordinator's refresh-finished hook.
            if (task := asyncio.current_task()) and task.cancelling():
                self._release_snapshot()
                self._queued_snapshots.clear()
                self._refresh_callbacks.clear()
            raise
        except (InvalidToken, MissingToken) as e:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from e
        except TeslaFleetError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from e
        except ClientResponseError as e:
            if e.status == HTTPStatus.UNAUTHORIZED:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="auth_failed",
                ) from e
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from e
        except ClientError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from e
        finally:
            self._refreshing = False
        return flatten(vehicle)


class TessieEnergySiteLiveCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching energy site live status from the Tessie API."""

    config_entry: TessieConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TessieConfigEntry,
        api: EnergySite,
        data: dict[str, Any],
    ) -> None:
        """Initialize Tessie Energy Site Live coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="Tessie Energy Site Live",
            update_interval=TESSIE_FLEET_API_SYNC_INTERVAL,
        )
        self.api = api

        # Convert Wall Connectors from array to dict
        data["wall_connectors"] = {
            wc["din"]: wc for wc in (data.get("wall_connectors") or [])
        }
        self.data = data

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Update energy site data using Tessie API."""

        try:
            data = (await self.api.live_status())["response"]
        except (InvalidToken, MissingToken) as e:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from e
        except TeslaFleetError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from e

        # Convert Wall Connectors from array to dict
        data["wall_connectors"] = {
            wc["din"]: wc for wc in (data.get("wall_connectors") or [])
        }

        return data


class TessieEnergySiteInfoCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching energy site info from the Tessie API."""

    config_entry: TessieConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: TessieConfigEntry, api: EnergySite
    ) -> None:
        """Initialize Tessie Energy Info coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="Tessie Energy Site Info",
            update_interval=TESSIE_FLEET_API_SYNC_INTERVAL,
        )
        self.api = api

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Update energy site data using Tessie API."""

        try:
            data = (await self.api.site_info())["response"]
        except (InvalidToken, MissingToken) as e:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from e
        except TeslaFleetError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from e

        return flatten(data)


class TessieEnergyHistoryCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching energy history from the Tessie API."""

    config_entry: TessieConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TessieConfigEntry,
        api: EnergySite,
    ) -> None:
        """Initialize Tessie Energy History coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="Tessie Energy History",
            update_interval=TESSIE_ENERGY_HISTORY_INTERVAL,
        )
        self.api = api
        self.data = {}

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Update energy history data using Tessie API."""

        try:
            data = (await self.api.energy_history(TeslaEnergyPeriod.DAY))["response"]
        except (InvalidToken, MissingToken) as e:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from e
        except TeslaFleetError as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from e

        if (
            not data
            or not isinstance(data.get("time_series"), list)
            or not data["time_series"]
        ):
            _LOGGER.warning(
                "Tessie returned no energy history"
                " time_series for coordinator %s;"
                " skipping update",
                self.config_entry.entry_id,
            )
            return self.data

        time_series = data["time_series"]
        output: dict[str, Any] = {}
        for key in ENERGY_HISTORY_FIELDS:
            values = [p[key] for p in time_series if key in p]
            output[key] = sum(values) if values else None

        output["_period_start"] = dt_util.parse_datetime(time_series[0]["timestamp"])

        return output
