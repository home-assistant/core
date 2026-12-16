"""DataUpdateCoordinator for the ViCare integration."""

from collections.abc import Callable, Sequence
from datetime import timedelta
import logging
from typing import override

from PyViCare.PyViCareDevice import Device as PyViCareDevice
from PyViCare.PyViCareErrorHistory import active_errors
from PyViCare.PyViCareEvent import EVENT_TYPE_DEVICE_ERROR, ViCareEvent
from PyViCare.PyViCareService import ViCareDeviceAccessor
from PyViCare.PyViCareUtils import (
    PyViCareDeviceCommunicationError,
    PyViCareInternalServerError,
    PyViCareInvalidCredentialsError,
    PyViCareInvalidDataError,
    PyViCareNotPaidForError,
    PyViCareNotSupportedFeatureError,
    PyViCareRateLimitError,
)
import requests

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    OAuth2TokenRequestBaseError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DEFAULT_CACHE_DURATION, DOMAIN
from .types import ViCareConfigEntry
from .utils import retry_after_from

_LOGGER = logging.getLogger(__name__)


BACKOFF_STEPS = (300, 600, 900)  # 5min, 10min, 15min

# A gateway with a device whose errors come from the event history fetches it
# with every Nth feature refresh. Its feature interval stretches by 1/N so both
# together stay within the daily call budget.
ERROR_HISTORY_EVERY = 10
# Newest error events of the gateway per fetch.
ERROR_HISTORY_LIMIT = 100


def feature_interval(gateway_count: int, error_history: bool = False) -> int:
    """Return the seconds between feature fetches of one gateway."""
    interval = DEFAULT_CACHE_DURATION * gateway_count
    if error_history:
        return interval * (ERROR_HISTORY_EVERY + 1) // ERROR_HISTORY_EVERY
    return interval


def reads_error_history(device: PyViCareDevice) -> bool:
    """Return whether the device's errors come from the event history.

    That is a device without errors.raw that reports messages. Reads only the
    features already loaded.
    """
    try:
        device.getDeviceErrors()
    except PyViCareNotSupportedFeatureError:
        return device.reportsDeviceMessages()
    return False


class ViCareCoordinator(DataUpdateCoordinator[None]):
    """Coordinator for a single ViCare gateway.

    In viaGateway mode all devices behind a gateway share one service, so a
    single feature fetch refreshes every device on that gateway. The fetch takes
    the accessor of a representative device. Carries no payload of its own;
    freshness is signalled via ``last_update_success``.

    For devices without ``device.messages.errors.raw`` it also reads the
    errors of the gateway from the event history.
    """

    config_entry: ViCareConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ViCareConfigEntry,
        device: PyViCareDevice,
        accessor: ViCareDeviceAccessor,
        gateway_count: int,
        devices: Sequence[PyViCareDevice],
    ) -> None:
        """Initialise the coordinator for one gateway."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{accessor.serial}",
            update_interval=timedelta(seconds=feature_interval(gateway_count)),
        )
        self._device = device
        self._accessor = accessor
        self._value_readers: list[Callable[[], None]] = []
        self._consecutive_offline_failures: int = 0
        self._gateway_count = gateway_count
        self._devices = devices
        # Decided with the first feature fetch, from the features it loaded.
        self._error_history_device_ids: frozenset[str] | None = None
        # The newest page of the history, None until it was read.
        self._error_events: list[ViCareEvent] | None = None
        self._refreshes_until_error_history = 0

    @callback
    def async_add_value_reader(self, reader: Callable[[], None]) -> Callable[[], None]:
        """Register a reader to run in the executor after each fetch."""
        self._value_readers.append(reader)

        def remove_value_reader() -> None:
            self._value_readers.remove(reader)

        return remove_value_reader

    @property
    def error_history_device_ids(self) -> frozenset[str]:
        """Return the devices whose errors come from the event history."""
        return self._error_history_device_ids or frozenset()

    def active_errors(self, device_id: str) -> list[ViCareEvent] | None:
        """Return the raises of the device's errors that stand.

        None until the history was read.
        """
        if self._error_events is None:
            return None
        return active_errors(self._error_events, device_id)

    @override
    async def _async_update_data(self) -> None:
        """Refresh the gateway's feature payload."""
        await self.hass.async_add_executor_job(self._refresh)
        self.update_interval = timedelta(
            seconds=feature_interval(
                self._gateway_count, bool(self.error_history_device_ids)
            )
        )

    def _refresh(self) -> None:
        """Force a fresh fetch from the Viessmann API."""
        # Read the history before the features, so the time it takes does not
        # eat into the feature cache, which must last until the next refresh.
        if self._error_history_device_ids is not None:
            self._refresh_error_history()
        try:
            self._device.service.clear_cache()
            self._device.service.fetch_all_features(self._accessor)
        except PyViCareNotSupportedFeatureError:
            # PACKAGE_NOT_PAID_FOR: load with no features instead of retrying setup.
            _LOGGER.debug(
                "No accessible features for gateway %s", self._accessor.serial
            )
            self._consecutive_offline_failures = 0
        except PyViCareInvalidCredentialsError as err:
            raise ConfigEntryAuthFailed from err
        except PyViCareRateLimitError as err:
            raise UpdateFailed(
                str(err),
                retry_after=retry_after_from(
                    err,
                    self.update_interval or timedelta(seconds=DEFAULT_CACHE_DURATION),
                ),
            ) from err
        except PyViCareDeviceCommunicationError as err:
            error_str = str(err)
            if getattr(err, "reason", None) == "GATEWAY_OFFLINE":
                self._consecutive_offline_failures += 1
                idx = min(
                    self._consecutive_offline_failures - 1,
                    len(BACKOFF_STEPS) - 1,
                )
                normal_interval = int(
                    (
                        self.update_interval
                        or timedelta(seconds=DEFAULT_CACHE_DURATION)
                    ).total_seconds()
                )
                backoff = max(BACKOFF_STEPS[idx], normal_interval)
                _LOGGER.debug(
                    "ViCare gateway %s is offline (consecutive failures: %d). "
                    "Backing off next refresh for %d seconds",
                    self._accessor.serial,
                    self._consecutive_offline_failures,
                    backoff,
                )
                raise UpdateFailed(
                    error_str,
                    retry_after=backoff,
                ) from err
            raise UpdateFailed(error_str) from err
        except (
            PyViCareInternalServerError,
            PyViCareInvalidDataError,
            requests.RequestException,
        ) as err:
            raise UpdateFailed(str(err)) from err
        else:
            self._consecutive_offline_failures = 0
            if self._error_history_device_ids is None:
                # Known only once the features are loaded.
                self._error_history_device_ids = frozenset(
                    device.accessor.device_id
                    for device in self._devices
                    if reads_error_history(device)
                )
                self._refresh_error_history()
            # Only after a successful fetch: the cache was emptied above, and a
            # reader must not be the one to refill it from the event loop.
            # Iterate a copy, entities deregister from the event loop thread.
            for reader in list(self._value_readers):
                try:
                    reader()
                except Exception:
                    # One unreadable value must not take the whole device down.
                    _LOGGER.exception("Error reading a ViCare entity value")

    def _refresh_error_history(self) -> None:
        """Fetch the error history when due. Runs in the executor."""
        if not self._error_history_device_ids:
            return
        if self._refreshes_until_error_history > 0:
            self._refreshes_until_error_history -= 1
            return
        # A failed fetch waits its turn too, or it would spend a call each refresh.
        self._refreshes_until_error_history = ERROR_HISTORY_EVERY - 1
        try:
            page = self._device.service.fetch_events(
                self._accessor,
                EVENT_TYPE_DEVICE_ERROR,
                gateway_serials=self._accessor.serial,
                limit=ERROR_HISTORY_LIMIT,
            )
        except PyViCareInvalidCredentialsError as err:
            raise ConfigEntryAuthFailed from err
        except OAuth2TokenRequestReauthError:
            raise
        except PyViCareNotPaidForError, PyViCareNotSupportedFeatureError:
            _LOGGER.debug(
                "The event history is not available for gateway %s",
                self._accessor.serial,
            )
            self._error_history_device_ids = frozenset()
            self._error_events = None
            return
        except (
            OAuth2TokenRequestBaseError,
            PyViCareDeviceCommunicationError,
            PyViCareInternalServerError,
            PyViCareInvalidDataError,
            PyViCareRateLimitError,
            requests.RequestException,
            # A token renewal that times out raises it bare.
            TimeoutError,
        ) as err:
            # Keep the last page read until the next fetch.
            _LOGGER.debug(
                "Unable to fetch the error history of gateway %s: %s",
                self._accessor.serial,
                err,
            )
            return
        self._error_events = page.events
