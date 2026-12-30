"""Coordinator for the Dexcom integration."""

from datetime import timedelta
import logging
from typing import override

from pydexcom import Dexcom, GlucoseReading
from pydexcom.errors import AccountError, SessionError

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

_SCAN_INTERVAL = timedelta(seconds=180)
# Dexcom publishes a new reading every 5 minutes; allow some upload delay
_READING_INTERVAL = timedelta(minutes=5)
_UPLOAD_MARGIN = timedelta(seconds=20)
_MIN_INTERVAL = timedelta(seconds=30)
# The coordinator timer can fire up to a second early, see update_coordinator
_CLOCK_TOLERANCE = timedelta(seconds=1)
# Dexcom Share sometimes rejects a valid password for an hour or more, so
# only ask for reauthentication when the rejection persists, and poll less
# often meanwhile to avoid an account lockout from repeated failed logins
_MAX_REJECTED_TIME = timedelta(hours=1)
_REJECTED_INTERVAL = timedelta(minutes=15)

type DexcomConfigEntry = ConfigEntry[DexcomCoordinator]


class DexcomCoordinator(DataUpdateCoordinator[GlucoseReading | None]):
    """Dexcom Coordinator."""

    config_entry: DexcomConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DexcomConfigEntry,
        dexcom: Dexcom,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=_SCAN_INTERVAL,
        )
        self.dexcom = dexcom
        self._unchanged_polls = 0
        # Monotonic loop time of the first rejection in the current run
        self._rejected_since: float | None = None

    @override
    async def _async_update_data(self) -> GlucoseReading | None:
        """Fetch data from API endpoint."""
        # Used if the fetch below fails, so an outage is not polled every 30 s
        self.update_interval = _SCAN_INTERVAL
        try:
            reading = await self.hass.async_add_executor_job(
                self.dexcom.get_current_glucose_reading
            )
        except AccountError as error:
            now = self.hass.loop.time()
            if self._rejected_since is None:
                self._rejected_since = now
            # During setup a retry would build a new coordinator and lose the
            # start time, so reauthenticate right away as before
            if (
                now - self._rejected_since >= _MAX_REJECTED_TIME.total_seconds()
                or self.config_entry.state is ConfigEntryState.SETUP_IN_PROGRESS
            ):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="account_error",
                ) from error
            self.update_interval = _REJECTED_INTERVAL
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="account_rejected",
            ) from error
        except SessionError as error:
            # Only an unbroken run of rejections counts
            self._rejected_since = None
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="session_error",
            ) from error
        except Exception:
            # Timeouts and other failures also end the run
            self._rejected_since = None
            raise
        self._rejected_since = None
        self.update_interval = self._next_interval(reading)
        return reading

    def _next_interval(self, reading: GlucoseReading | None) -> timedelta:
        """Return the delay until the next expected reading."""
        if reading is None:
            # No recent reading, the sensor may be offline
            self._unchanged_polls = 0
            return _SCAN_INTERVAL
        expected = reading.datetime + _READING_INTERVAL + _UPLOAD_MARGIN
        now = dt_util.utcnow()
        if (
            self.data is not None
            and reading.datetime == self.data.datetime
            and now >= expected - _CLOCK_TOLERANCE
        ):
            # The next reading is late: retry once soon, then fall back
            self._unchanged_polls += 1
            return _MIN_INTERVAL if self._unchanged_polls == 1 else _SCAN_INTERVAL
        self._unchanged_polls = 0
        # Clamp in case the reading time is ahead of the local clock
        return min(
            max(expected - now, _MIN_INTERVAL),
            _READING_INTERVAL + _UPLOAD_MARGIN,
        )
