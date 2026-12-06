"""Helpers to help coordinate updates."""

from abc import abstractmethod
import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Generator
from datetime import datetime, timedelta
from functools import partial
import logging
from random import randint
from time import monotonic
from typing import Any, Generic, Protocol, TypeVar, cast, final, override
import urllib.error

import aiohttp
from propcache.api import cached_property
import requests

from homeassistant import config_entries
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import (
    CALLBACK_TYPE,
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    HassJob,
    HassJobType,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
    OAuth2TokenRequestError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.util.dt import utcnow

from . import entity, event
from .debounce import Debouncer
from .restore_state import (
    RESTORE_SCOPE_CONFIG_ENTRIES,
    RESTORE_SCOPE_DOMAINS,
    RestoreScope,
    _async_get_restore_store_manager,
)
from .typing import Undefined

REQUEST_REFRESH_DEFAULT_COOLDOWN = 10
REQUEST_REFRESH_DEFAULT_IMMEDIATE = True

_DataT = TypeVar("_DataT", default=dict[str, Any])


class UpdateFailed(HomeAssistantError):
    """Raised when an update has failed."""

    def __init__(
        self,
        *args: Any,
        retry_after: float | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize exception.

        Args:
            retry_after: Seconds to wait before retrying the update, overriding
                the coordinator's normal update interval. On the first refresh,
                this is forwarded to ConfigEntryNotReady so the config entry
                setup retry honors it.
        """
        super().__init__(*args, **kwargs)
        self.retry_after = retry_after


class UpdateFailedUnreachable(UpdateFailed):
    """Raised when an update failed because the device or service is unreachable.

    Use for any device or service that cannot be reached, e.g. a device that
    was turned off. The failure is logged at info level instead of error.
    """


def _setup_retry_translation_key(cause: BaseException | None) -> str | None:
    """Return the translation key for a setup retry caused by a generic error."""
    # Timeouts first: some timeouts are also client or request errors
    if isinstance(cause, (TimeoutError, requests.exceptions.Timeout)) or (
        isinstance(cause, urllib.error.URLError)
        and (isinstance(cause.reason, TimeoutError) or cause.reason == "timed out")
    ):
        return "update_failed_timeout"
    if isinstance(
        cause,
        (
            aiohttp.ClientError,
            requests.exceptions.RequestException,
            urllib.error.URLError,
        ),
    ):
        return "update_failed"
    return None


class BaseDataUpdateCoordinatorProtocol(Protocol):
    """Base protocol type for DataUpdateCoordinator."""

    @callback
    def async_add_listener(
        self, update_callback: CALLBACK_TYPE, context: Any = None
    ) -> Callable[[], None]:
        """Listen for data updates."""


class DataUpdateCoordinator(BaseDataUpdateCoordinatorProtocol, Generic[_DataT]):
    """Class to manage fetching data from single endpoint.

    Setting :attr:`always_update` to ``False`` will cause coordinator to only
    callback listeners when data has changed. This requires that the data
    implements ``__eq__`` or uses a python object that already does.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        logger: logging.Logger,
        *,
        config_entry: config_entries.ConfigEntry | Undefined | None = Undefined,
        name: str,
        update_interval: timedelta | None = None,
        update_method: Callable[[], Awaitable[_DataT]] | None = None,
        setup_method: Callable[[], Awaitable[None]] | None = None,
        request_refresh_debouncer: Debouncer[Coroutine[Any, Any, None]] | None = None,
        always_update: bool = True,
        phase_anchored: bool = False,
    ) -> None:
        """Initialize global data updater.

        With `phase_anchored`, the next refresh is scheduled from the
        start of the current one instead of its end, so a slow refresh
        does not stretch the update interval; an overrun refresh fires
        right away.
        """
        self.hass = hass
        self.logger = logger
        self.name = name
        self.update_method = update_method
        self.setup_method = setup_method
        self._update_interval_seconds: float | None = None
        self.update_interval = update_interval
        self._shutdown_requested = False
        if config_entry is Undefined:
            # late import to avoid circular imports
            from . import frame  # noqa: PLC0415

            # It is not planned to enforce this for custom integrations.
            # see https://github.com/home-assistant/core/pull/138161#discussion_r1958184241
            frame.report_usage(
                "relies on ContextVar, but should pass the config entry explicitly.",
                core_behavior=frame.ReportBehavior.ERROR,
                core_integration_behavior=frame.ReportBehavior.ERROR,
                custom_integration_behavior=frame.ReportBehavior.IGNORE,
            )

            self.config_entry = config_entries.current_entry.get()
        else:
            self.config_entry = config_entry
        self.always_update = always_update
        self._phase_anchored = phase_anchored
        self._tick_start: float | None = None

        # It's None before the first successful update.
        # Components should call async_config_entry_first_refresh
        # to make sure the first update was successful.
        # Set type to just T to remove annoying checks that data is not None
        # when it was already checked during setup.
        # Use data_or_none where data can be read before the first update.
        self.data: _DataT = None  # type: ignore[assignment]

        # Pick a random microsecond in range 0.05..0.50 to stagger the refreshes
        # and avoid a thundering herd.
        self._microsecond = (
            randint(event.RANDOM_MICROSECOND_MIN, event.RANDOM_MICROSECOND_MAX) / 10**6
        )

        self._listeners: dict[int, tuple[CALLBACK_TYPE, object | None]] = {}
        self._last_listener_id: int = 0
        self._unsub_refresh: CALLBACK_TYPE | None = None
        self._unsub_shutdown: CALLBACK_TYPE | None = None
        self._request_refresh_task: asyncio.TimerHandle | None = None
        self._retry_after: float | None = None
        self.last_update_success = True
        self.last_exception: BaseException | None = None

        if request_refresh_debouncer is None:
            request_refresh_debouncer = Debouncer(
                hass,
                logger,
                cooldown=REQUEST_REFRESH_DEFAULT_COOLDOWN,
                immediate=REQUEST_REFRESH_DEFAULT_IMMEDIATE,
                function=self._async_refresh,
            )
        else:
            request_refresh_debouncer.function = self._async_refresh

        self._debounced_refresh = request_refresh_debouncer

        if self.config_entry:
            self.config_entry.async_on_unload(self.async_shutdown)

    async def async_register_shutdown(self) -> None:
        """Register shutdown on HomeAssistant stop.

        Should only be used by coordinators that are not linked to a config entry.
        """
        if self.config_entry:
            raise RuntimeError("This should only be used outside of config entries.")

        async def _on_hass_stop(_: Event) -> None:
            """Shutdown coordinator on HomeAssistant stop."""
            # Already cleared on EVENT_HOMEASSISTANT_STOP, via async_fire_internal
            self._unsub_shutdown = None
            await self.async_shutdown()

        self._unsub_shutdown = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, _on_hass_stop
        )

    @callback
    @override
    def async_add_listener(
        self, update_callback: CALLBACK_TYPE, context: Any = None
    ) -> Callable[[], None]:
        """Listen for data updates."""
        schedule_refresh = not self._listeners
        self._last_listener_id += 1
        self._listeners[self._last_listener_id] = (update_callback, context)

        # This is the first listener, set up interval.
        if schedule_refresh:
            self._schedule_refresh()

        return partial(self.__async_remove_listener_internal, self._last_listener_id)

    @callback
    def __async_remove_listener_internal(self, listener_id: int) -> None:
        """Remove a listener.

        This is an internal function that is not to be overridden
        in subclasses as it may change in the future.
        """
        self._listeners.pop(listener_id)
        if not self._listeners:
            self._unschedule_refresh()
            self._debounced_refresh.async_cancel()

    @callback
    def async_update_listeners(self) -> None:
        """Update all registered listeners."""
        for update_callback, _ in list(self._listeners.values()):
            try:
                update_callback()
            except Exception:
                self.logger.exception(
                    "Unexpected error updating listener %s for %s",
                    id(update_callback),
                    self.name,
                )

    async def async_shutdown(self) -> None:
        """Cancel any scheduled call, and ignore new runs."""
        self._shutdown_requested = True
        self._async_unsub_refresh()
        self._async_unsub_shutdown()
        self._debounced_refresh.async_shutdown()

    @callback
    def _unschedule_refresh(self) -> None:
        """Unschedule any pending refresh since there is no longer any listeners."""
        self._async_unsub_refresh()
        self._debounced_refresh.async_cancel()

    def async_contexts(self) -> Generator[Any]:
        """Return all registered contexts."""
        yield from (
            context for _, context in self._listeners.values() if context is not None
        )

    def _async_unsub_refresh(self) -> None:
        """Cancel any scheduled call."""
        if self._unsub_refresh:
            self._unsub_refresh()
            self._unsub_refresh = None

    def _async_unsub_shutdown(self) -> None:
        """Cancel any scheduled call."""
        if self._unsub_shutdown:
            self._unsub_shutdown()
            self._unsub_shutdown = None

    @final
    @property
    def data_or_none(self) -> _DataT | None:
        """Return the data, or None before the first successful update.

        `data` is annotated as `_DataT` rather than `_DataT | None`, so that
        entities set up after `async_config_entry_first_refresh` need no checks.
        Use this instead in code that can run before the first successful
        update, for example `_async_update_data` reusing the previous data, or
        entities of a coordinator that is refreshed in the background after setup.
        """
        return self.data

    @property
    def update_interval(self) -> timedelta | None:
        """Interval between updates."""
        return self._update_interval

    @update_interval.setter
    def update_interval(self, value: timedelta | None) -> None:
        """Set interval between updates."""
        self._update_interval = value
        self._update_interval_seconds = value.total_seconds() if value else None

    @callback
    def _schedule_refresh(self) -> None:
        """Schedule a refresh."""
        if self._update_interval_seconds is None:
            return

        if self.config_entry and self.config_entry.pref_disable_polling:
            return

        # We do not cancel the debouncer here. If the refresh interval is shorter
        # than the debouncer cooldown, this would cause the debounce to never be called
        self._async_unsub_refresh()

        # We use loop.call_at because DataUpdateCoordinator does
        # not need an exact update interval which also avoids
        # calling dt_util.utcnow() on every update.
        hass = self.hass
        loop = hass.loop

        update_interval = self._update_interval_seconds
        tick_start = self._tick_start if self._phase_anchored else None
        if self._retry_after is not None:
            # A retry is a one-off deviation from the phase, so it is
            # scheduled from the end of this refresh, as the interval.
            update_interval = self._retry_after
            self._retry_after = None
            tick_start = None

        if tick_start is not None:
            # An overrun tick is clamped to a small positive delay so
            # it fires right away instead of stacking on the loop.
            next_refresh = tick_start + update_interval
            if next_refresh <= loop.time():
                next_refresh = loop.time() + 0.1
        else:
            next_refresh = int(loop.time()) + self._microsecond + update_interval
        # Cancelled when Home Assistant stops so a refresh can't fire during
        # the close stage, after shared resources like aiohttp sessions are closed
        refresh_job = HassJob(
            self.__wrap_handle_refresh_interval,
            f"{self.name} refresh interval",
            job_type=HassJobType.Callback,
            cancel_on_shutdown=True,
        )
        self._unsub_refresh = loop.call_at(
            next_refresh, self.__wrap_handle_refresh_interval, refresh_job
        ).cancel

    @callback
    def __wrap_handle_refresh_interval(self, _: HassJob) -> None:
        """Handle a refresh interval occurrence."""
        if self.config_entry:
            self.config_entry.async_create_background_task(
                self.hass,
                self._handle_refresh_interval(),
                name=f"{self.name} - {self.config_entry.title} - refresh",
                eager_start=True,
            )
        else:
            self.hass.async_create_background_task(
                self._handle_refresh_interval(),
                name=f"{self.name} - refresh",
                eager_start=True,
            )

    async def _handle_refresh_interval(self, _now: datetime | None = None) -> None:
        """Handle a refresh interval occurrence."""
        self._unsub_refresh = None
        async with self._debounced_refresh.async_lock():
            await self._async_refresh(log_failures=True, scheduled=True)

    async def async_request_refresh(self) -> None:
        """Request a refresh.

        Refresh will wait a bit to see if it can batch them.
        """
        await self._debounced_refresh.async_call()

    async def _async_update_data(self) -> _DataT:
        """Fetch the latest data from the source."""
        if self.update_method is None:
            raise NotImplementedError("Update method not implemented")
        return await self.update_method()

    async def async_config_entry_first_refresh(self) -> None:
        """Refresh data for the first time when a config entry is setup.

        Will automatically raise ConfigEntryNotReady if the refresh
        fails. Additionally logging is handled by config entry setup
        to ensure that multiple retries do not cause log spam.
        """
        async with self._debounced_refresh.async_lock():
            await self._async_config_entry_first_refresh()

    async def _async_config_entry_first_refresh(self) -> None:
        """Refresh data for the first time when a config entry is setup.

        Will automatically raise ConfigEntryNotReady if the refresh
        fails. Additionally logging is handled by config entry setup
        to ensure that multiple retries do not cause log spam.
        """
        if self.config_entry is None:
            raise ConfigEntryError(
                "Detected code that uses `async_config_entry_first_refresh`,"
                " which is only supported for coordinators with a config entry"
            )
        if (
            self.config_entry.state
            is not config_entries.ConfigEntryState.SETUP_IN_PROGRESS
        ):
            raise ConfigEntryError(
                "`async_config_entry_first_refresh` called when"
                f" config entry state is"
                f" {self.config_entry.state},"
                " but should only be called in state"
                f" {config_entries.ConfigEntryState.SETUP_IN_PROGRESS}"
            )
        if await self.__wrap_async_setup():
            await self._async_refresh(
                log_failures=False,
                raise_on_auth_failed=True,
                raise_on_entry_error=True,
            )
            if self.last_update_success:
                return
        cause = self.last_exception
        translation_domain = getattr(cause, "translation_domain", None)
        translation_key = getattr(cause, "translation_key", None)
        # Errors the coordinator handles itself have no translation of their own
        if translation_key is None and (
            translation_key := _setup_retry_translation_key(cause)
        ):
            translation_domain = HOMEASSISTANT_DOMAIN
        ex = ConfigEntryNotReady(
            translation_domain=translation_domain,
            translation_key=translation_key,
            translation_placeholders=getattr(cause, "translation_placeholders", None),
            retry_after=getattr(cause, "retry_after", None),
        )
        ex.__cause__ = cause
        raise ex

    async def __wrap_async_setup(self) -> bool:
        """Error handling for _async_setup."""
        try:
            await self._async_setup()

        except OAuth2TokenRequestError as err:
            self.last_exception = err
            if isinstance(err, OAuth2TokenRequestReauthError):
                self.last_update_success = False
                # Non-recoverable error
                raise ConfigEntryAuthFailed from err

        except (
            TimeoutError,
            requests.exceptions.Timeout,
            aiohttp.ClientError,
            requests.exceptions.RequestException,
            urllib.error.URLError,
            UpdateFailed,
            ConfigEntryNotReady,
        ) as err:
            self.last_exception = err

        except (ConfigEntryError, ConfigEntryAuthFailed) as err:
            self.last_exception = err
            self.last_update_success = False
            raise

        except Exception as err:  # pylint: disable=broad-except
            self.last_exception = err
            self.logger.exception("Unexpected error fetching %s data", self.name)
        else:
            return True

        self.last_update_success = False
        return False

    async def _async_setup(self) -> None:
        """Set up the coordinator.

        Can be overwritten by integrations to load data or resources
        only once during the first refresh.
        """
        if self.setup_method is None:
            return
        await self.setup_method()

    async def async_refresh(self) -> None:
        """Refresh data and log errors."""
        async with self._debounced_refresh.async_lock():
            await self._async_refresh(log_failures=True)

    async def _async_refresh(  # noqa: C901
        self,
        log_failures: bool = True,
        raise_on_auth_failed: bool = False,
        scheduled: bool = False,
        raise_on_entry_error: bool = False,
    ) -> None:
        """Refresh data."""
        self._async_unsub_refresh()
        self._debounced_refresh.async_cancel()

        if self._shutdown_requested or (scheduled and self.hass.is_stopping):
            return

        if self._phase_anchored:
            self._tick_start = self.hass.loop.time()

        if log_timing := self.logger.isEnabledFor(logging.DEBUG):
            start = monotonic()

        auth_failed = False
        previous_update_success = self.last_update_success
        previous_data = self.data

        try:
            self.data = await self._async_update_data()

        except (TimeoutError, requests.exceptions.Timeout) as err:
            self.last_exception = err
            if self.last_update_success:
                if log_failures:
                    self.logger.error("Timeout fetching %s data", self.name)
                    self.logger.debug("Full error:", exc_info=True)
                self.last_update_success = False

        except OAuth2TokenRequestError as err:
            self.last_exception = err
            if isinstance(err, OAuth2TokenRequestReauthError):
                # Non-recoverable error
                auth_failed = True
                if self.last_update_success:
                    if log_failures:
                        self.logger.error(
                            "Authentication failed while fetching %s data: %s",
                            self.name,
                            err,
                        )
                    self.last_update_success = False
                if raise_on_auth_failed:
                    raise ConfigEntryAuthFailed from err

                if self.config_entry:
                    self.config_entry.async_start_reauth_if_available(self.hass)
                return

            # Recoverable error
            if self.last_update_success:
                if log_failures:
                    self.logger.error("Error fetching %s data: %s", self.name, err)
                self.last_update_success = False

        except (aiohttp.ClientError, requests.exceptions.RequestException) as err:
            self.last_exception = err
            if self.last_update_success:
                if log_failures:
                    self.logger.error("Error requesting %s data: %s", self.name, err)
                    self.logger.debug("Full error:", exc_info=True)
                self.last_update_success = False

        except urllib.error.URLError as err:
            self.last_exception = err
            if self.last_update_success:
                if log_failures:
                    if err.reason == "timed out":
                        self.logger.error("Timeout fetching %s data", self.name)
                    else:
                        self.logger.error(
                            "Error requesting %s data: %s", self.name, err
                        )
                    self.logger.debug("Full error:", exc_info=True)
                self.last_update_success = False

        except UpdateFailed as err:
            self.last_exception = err
            # During async_config_entry_first_refresh the retry_after is passed on
            # to ConfigEntryNotReady, so the config entry setup retry honors it
            if err.retry_after is not None and not raise_on_entry_error:
                self._retry_after = err.retry_after
                self.logger.debug(
                    "Retry after triggered. Scheduling next update in %s second(s)",
                    err.retry_after,
                )

            if self.last_update_success:
                if log_failures and isinstance(err, UpdateFailedUnreachable):
                    self.logger.info("%s is unavailable: %s", self.name, err)
                elif log_failures:
                    self.logger.error("Error fetching %s data: %s", self.name, err)
                    self.logger.debug("Full error:", exc_info=True)
                self.last_update_success = False

        except ConfigEntryNotReady as err:
            self.last_exception = err
            if self.last_update_success:
                if log_failures:
                    self.logger.error("Error fetching %s data: %s", self.name, err)
                    self.logger.debug("Full error:", exc_info=True)
                self.last_update_success = False

        except ConfigEntryError as err:
            self.last_exception = err
            if self.last_update_success:
                if log_failures:
                    self.logger.error(
                        "Config entry setup failed while fetching %s data: %s",
                        self.name,
                        err,
                    )
                    self.logger.debug("Full error:", exc_info=True)
                self.last_update_success = False
            if raise_on_entry_error:
                raise

        except ConfigEntryAuthFailed as err:
            auth_failed = True
            self.last_exception = err
            if self.last_update_success:
                if log_failures:
                    self.logger.error(
                        "Authentication failed while fetching %s data: %s",
                        self.name,
                        err,
                    )
                    self.logger.debug("Full error:", exc_info=True)
                self.last_update_success = False
            if raise_on_auth_failed:
                raise

            if self.config_entry:
                self.config_entry.async_start_reauth_if_available(self.hass)
        except NotImplementedError as err:
            self.last_exception = err
            self.last_update_success = False
            raise

        except asyncio.CancelledError as err:
            self.last_exception = err
            self.last_update_success = False

            if (task := asyncio.current_task()) and task.cancelling() > 0:
                raise

        except Exception as err:
            self.last_exception = err
            self.last_update_success = False
            self.logger.exception("Unexpected error fetching %s data", self.name)

        else:
            if not self.last_update_success:
                self.last_update_success = True
                self.logger.info("Fetching %s data recovered", self.name)

        finally:
            if log_timing:
                self.logger.debug(
                    "Finished fetching %s data in %.3f seconds (success: %s)",
                    self.name,
                    monotonic() - start,
                    self.last_update_success,
                )
            if not auth_failed and self._listeners and not self.hass.is_stopping:
                self._schedule_refresh()
            self._tick_start = None

        self._async_refresh_finished()

        if not self.last_update_success and not previous_update_success:
            return

        if (
            self.always_update
            or self.last_update_success != previous_update_success
            or previous_data != self.data
        ):
            self.async_update_listeners()

    @callback
    def _async_refresh_finished(self) -> None:
        """Handle when a refresh has finished.

        Called when refresh is finished before listeners are updated.

        To be overridden by subclasses.
        """

    @callback
    def async_set_update_error(self, err: Exception) -> None:
        """Manually set an error, log the message and notify listeners."""
        self.last_exception = err
        if self.last_update_success:
            self.logger.error("Error requesting %s data: %s", self.name, err)
            self.last_update_success = False
            self.async_update_listeners()

    @callback
    def async_set_updated_data(self, data: _DataT) -> None:
        """Manually update data, notify listeners and reset refresh interval."""
        self._async_unsub_refresh()
        self._debounced_refresh.async_cancel()

        self.data = data
        self.last_update_success = True
        self.logger.debug(
            "Manually updated %s data",
            self.name,
        )

        if self._listeners:
            self._schedule_refresh()

        self.async_update_listeners()


class TimestampDataUpdateCoordinator(DataUpdateCoordinator[_DataT]):
    """DataUpdateCoordinator which keeps track of the last successful update."""

    last_update_success_time: datetime | None = None

    @callback
    @override
    def _async_refresh_finished(self) -> None:
        """Handle when a refresh has finished."""
        super()._async_refresh_finished()
        if self.last_update_success:
            self.last_update_success_time = utcnow()


class RestoreDataUpdateCoordinator(DataUpdateCoordinator[_DataT]):
    """DataUpdateCoordinator that persists data and restores it on creation.

    Only use this when the data cannot be fetched again on startup, e.g. for push
    or webhook based integrations, or when fetching it is costly or wakes up a
    device; otherwise fetch fresh data instead. Restored data is set before the
    first refresh, and entities using it are available until a refresh fails;
    async_config_entry_first_refresh still raises ConfigEntryNotReady if the
    first refresh fails.

    Data is saved periodically and on shutdown, together with that of all other
    restore coordinators. It is serialized only when saved, so replace it rather
    than mutate it in place. It must be made of dicts with str keys, lists, str,
    int, finite float, bool and None, or it is not saved; override
    _serialize_data and _restore_data to convert other types. Bump
    storage_version when the stored format changes, as data stored under another
    version is only restored if _restore_data migrates it. Data no live
    coordinator has owned for a week is removed.

    Stored data is kept per config entry, or per domain when there is no config
    entry, and storage_key tells apart multiple coordinators within it. It must
    be stable and unique within the config entry or domain; a second live
    coordinator with the same key raises ValueError. Coordinators with a config
    entry release their key on unload or failed setup, but domain scoped ones
    only release it in async_shutdown, so shut the old one down before
    recreating it, e.g. on a YAML reload. Stored data is restored at the end of
    __init__, so a subclass assigning self.data in its own __init__ after calling
    super shadows it, and _restore_data cannot use attributes the subclass sets
    after calling super. Subclasses overriding _async_refresh_finished or
    async_set_updated_data must call super, or data is no longer saved.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        logger: logging.Logger,
        *,
        config_entry: config_entries.ConfigEntry | None,
        domain: str | None = None,
        name: str,
        storage_key: str = "",
        storage_version: int = 1,
        update_interval: timedelta | None = None,
        update_method: Callable[[], Awaitable[_DataT]] | None = None,
        setup_method: Callable[[], Awaitable[None]] | None = None,
        request_refresh_debouncer: Debouncer[Coroutine[Any, Any, None]] | None = None,
        always_update: bool = True,
    ) -> None:
        """Initialize the restoring data update coordinator."""
        storage_scope: RestoreScope
        if config_entry is not None:
            storage_scope = (RESTORE_SCOPE_CONFIG_ENTRIES, config_entry.entry_id)
        elif domain is not None:
            storage_scope = (RESTORE_SCOPE_DOMAINS, domain)
        else:
            raise ValueError("config_entry or domain is required")
        super().__init__(
            hass,
            logger,
            config_entry=config_entry,
            name=name,
            update_interval=update_interval,
            update_method=update_method,
            setup_method=setup_method,
            request_refresh_debouncer=request_refresh_debouncer,
            always_update=always_update,
        )
        store_manager = _async_get_restore_store_manager(hass)
        # Set before registering, as a failed setup still calls async_shutdown
        self._storage_key = storage_key
        self._storage_scope = storage_scope
        self._storage_version = storage_version
        self._store_manager = store_manager
        store_manager.async_register(
            self,
            storage_scope,
            storage_key,
            storage_version,
            lambda: self._serialize_data(self.data),
        )
        if (stored := store_manager.async_get(storage_scope, storage_key)) is None:
            return
        try:
            restored = self._restore_data(*stored)
        except Exception:
            # Stored data is a cache, losing it must not fail the setup
            self.logger.exception("Error restoring stored data of %s", self.name)
            self.async_remove_stored_data()
            return
        if restored is not None:
            self.data = restored

    @override
    async def async_shutdown(self) -> None:
        """Free the storage key so it can be reused by a new coordinator."""
        self._store_manager.async_unregister(
            self, self._storage_scope, self._storage_key
        )
        await super().async_shutdown()

    def _serialize_data(self, data: _DataT) -> Any:
        """Return data converted to JSON types for storage."""
        return data

    def _restore_data(self, data: Any, version: int) -> _DataT | None:
        """Return the data to restore from what was stored, or None for nothing.

        data is what _serialize_data returned when it was stored under version.
        """
        if version != self._storage_version:
            return None
        return cast(_DataT, data)

    @callback
    def _schedule_save(self) -> None:
        """Schedule saving the current data to storage."""
        self._store_manager.async_schedule_save(
            self, self._storage_scope, self._storage_key
        )

    @override
    @callback
    def _async_refresh_finished(self) -> None:
        """Persist data after a successful refresh."""
        super()._async_refresh_finished()
        if self.last_update_success:
            self._schedule_save()

    @override
    @callback
    def async_set_updated_data(self, data: _DataT) -> None:
        """Manually update data and persist it."""
        # The base method does not route through _async_refresh_finished, so persist
        # here to cover push and webhook based sources.
        super().async_set_updated_data(data)
        self._schedule_save()

    @callback
    def async_remove_stored_data(self) -> None:
        """Remove the stored data of this coordinator.

        Safe to call when nothing is stored.
        """
        self._store_manager.async_remove_data(
            self, self._storage_scope, self._storage_key
        )


class BaseCoordinatorEntity[
    _BaseDataUpdateCoordinatorT: BaseDataUpdateCoordinatorProtocol
](entity.Entity):
    """Base class for all Coordinator entities."""

    def __init__(
        self, coordinator: _BaseDataUpdateCoordinatorT, context: Any = None
    ) -> None:
        """Create the entity with a DataUpdateCoordinator."""
        self.coordinator = coordinator
        self.coordinator_context = context

    @cached_property
    @override
    def should_poll(self) -> bool:
        """No need to poll. Coordinator notifies entity of updates."""
        return False

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_listener(
                self._handle_coordinator_update, self.coordinator_context
            )
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()

    @abstractmethod
    async def async_update(self) -> None:
        """Update the entity.

        Only used by the generic entity update service.
        """


class CoordinatorEntity[
    _DataUpdateCoordinatorT: DataUpdateCoordinator[Any] = DataUpdateCoordinator[
        dict[str, Any]
    ]
](BaseCoordinatorEntity[_DataUpdateCoordinatorT]):
    """A class for entities using DataUpdateCoordinator."""

    def __init__(
        self, coordinator: _DataUpdateCoordinatorT, context: Any = None
    ) -> None:
        """Create the entity with a DataUpdateCoordinator.

        Passthrough to BaseCoordinatorEntity.

        Necessary to bind TypeVar to correct scope.
        """
        super().__init__(coordinator, context)

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return self.coordinator.last_update_success

    @override
    async def async_update(self) -> None:
        """Update the entity.

        Only used by the generic entity update service.
        """
        # Ignore manual update requests if the entity is disabled
        if not self.enabled:
            return

        await self.coordinator.async_request_refresh()
