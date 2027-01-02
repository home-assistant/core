"""Support for Iperf3 network measurement tool."""

import asyncio
from collections.abc import Callable
from datetime import datetime
from functools import partial
import logging
import threading
import traceback
from typing import Any

import iperf3
import probatio

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_HOSTS,
    CONF_MONITORED_CONDITIONS,
    CONF_PARALLEL,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_SCAN_INTERVAL,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .const import (
    ATTR_DOWNLOAD,
    ATTR_UPLOAD,
    ATTR_VERSION,
    CONF_DURATION,
    CONF_MANUAL,
    DATA_UPDATED,
    DEFAULT_DURATION,
    DEFAULT_INTERVAL,
    DEFAULT_PARALLEL,
    DEFAULT_PORT,
    DEFAULT_PROTOCOL,
    DOMAIN,
    PROTOCOLS,
)
from .issue import async_deprecate_yaml_issue
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

type Iperf3ConfigEntry = ConfigEntry[Iperf3Data]

# libiperf can run only one test per process. Held in the executor thread, so
# cancelling the waiting task, e.g. on shutdown, can't let a second test in.
_LIBIPERF_LOCK = threading.Lock()
_DATA_TEST_LOCK: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_test_lock")

SENSOR_KEYS: list[str] = [ATTR_DOWNLOAD, ATTR_UPLOAD]

HOST_CONFIG_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Optional(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
        probatio.Optional(CONF_DURATION, default=DEFAULT_DURATION): probatio.Range(
            5, 10
        ),
        probatio.Optional(CONF_PARALLEL, default=DEFAULT_PARALLEL): probatio.Range(
            1, 20
        ),
        probatio.Optional(CONF_PROTOCOL, default=DEFAULT_PROTOCOL): probatio.In(
            PROTOCOLS
        ),
    }
)

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Required(CONF_HOSTS): probatio.All(
                    probatio.EnsureList(), [HOST_CONFIG_SCHEMA]
                ),
                probatio.Optional(
                    CONF_MONITORED_CONDITIONS, default=SENSOR_KEYS
                ): probatio.All(probatio.EnsureList(), [probatio.In(SENSOR_KEYS)]),
                probatio.Optional(
                    CONF_SCAN_INTERVAL, default=DEFAULT_INTERVAL
                ): probatio.All(cv.time_period, cv.positive_timedelta),
                probatio.Optional(CONF_MANUAL, default=False): cv.boolean,
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)

_PLATFORMS: list[Platform] = [Platform.SENSOR]


@callback
@singleton(_DATA_TEST_LOCK)
def _async_get_test_lock(hass: HomeAssistant) -> asyncio.Lock:
    """Return the lock the tests of all hosts queue on."""
    return asyncio.Lock()


async def async_run_exclusively[_T](
    hass: HomeAssistant, target: Callable[..., _T], *args: Any
) -> _T:
    """Run an iperf3 test function in the executor while no other test runs."""
    lock = _async_get_test_lock(hass)
    # Waiting happens in the event loop, so queued tests don't hold threads
    await lock.acquire()
    return await _async_run_and_release(hass, lock, target, *args)


async def _async_run_and_release[_T](
    hass: HomeAssistant, lock: asyncio.Lock, target: Callable[..., _T], *args: Any
) -> _T:
    """Run an iperf3 test function in the executor and release the lock after it."""
    try:
        job = hass.async_add_executor_job(_run_exclusively, target, *args)
    except BaseException:
        lock.release()
        raise
    # A cancelled caller can't stop a test in libiperf, so the lock stays held
    # until the job is done
    job.add_done_callback(partial(_async_release_after_job, lock))
    # Unlike awaiting the job, waiting for it doesn't cancel it with the caller
    await asyncio.wait((job,))
    return job.result()


@callback
def _async_release_after_job(lock: asyncio.Lock, job: asyncio.Future[Any]) -> None:
    """Let the next test start, and retrieve an error no cancelled caller will."""
    lock.release()
    if not job.cancelled():
        job.exception()


def _run_exclusively[_T](target: Callable[..., _T], *args: Any) -> _T:
    """Run an iperf3 test function while no other test is in libiperf."""
    with _LIBIPERF_LOCK:
        return target(*args)


def clear_frames(error: BaseException) -> None:
    """Clear the traceback frames of an exception and of its whole chain.

    A log record or a caller can keep a traceback, and with it a client whose
    deletion calls into libiperf, past the end of the test.
    """
    seen: set[int] = set()
    pending: list[BaseException | None] = [error]
    while pending:
        if (exc := pending.pop()) is None or id(exc) in seen:
            continue
        seen.add(id(exc))
        traceback.clear_frames(exc.__traceback__)
        pending += (exc.__cause__, exc.__context__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the iperf3 component."""

    async_setup_services(hass)

    if DOMAIN not in config:
        return True

    hass.async_create_task(_yaml_import(hass, config))

    return True


async def _yaml_import(hass: HomeAssistant, config: ConfigType) -> None:
    """Import YAML."""
    for conf in config[DOMAIN][CONF_HOSTS]:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=conf
        )

        if result.get("type") is FlowResultType.CREATE_ENTRY or (
            result.get("type") is FlowResultType.ABORT
            and result.get("reason") == "already_configured"
        ):
            async_deprecate_yaml_issue(hass, conf)
        else:
            async_deprecate_yaml_issue(hass, conf, import_success=False)


async def async_setup_entry(hass: HomeAssistant, entry: Iperf3ConfigEntry) -> None:
    """Set up Iperf3 from a config entry."""

    client = Iperf3Data(hass, entry)

    if not entry.pref_disable_polling:
        entry.async_on_unload(
            async_track_time_interval(
                hass, client.async_scheduled_update, DEFAULT_INTERVAL
            )
        )

    entry.runtime_data = client

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: Iperf3ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, _PLATFORMS)


class Iperf3Data:
    """Get the latest data from iperf3."""

    def __init__(self, hass: HomeAssistant, entry: Iperf3ConfigEntry) -> None:
        """Initialize the data object."""
        self._hass = hass
        self._entry = entry

        self.data = {ATTR_DOWNLOAD: None, ATTR_UPLOAD: None, ATTR_VERSION: None}
        self._queued_update: asyncio.Task[None] | None = None
        self._running_update: asyncio.Task[None] | None = None
        self._skipped = False
        self._skip_logged = False

    def create_client(self):
        """Create a new iperf3 client to use for measurement."""
        client = iperf3.Client()
        client.duration = self._entry.options.get(CONF_DURATION, DEFAULT_DURATION)
        client.server_hostname = self._entry.data[CONF_HOST]
        client.port = self._entry.data[CONF_PORT]
        client.num_streams = self._entry.options.get(CONF_PARALLEL, DEFAULT_PARALLEL)
        client.protocol = self._entry.options.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)
        client.verbose = False
        return client

    @property
    def protocol(self):
        """Return the protocol used for this connection."""
        return self._entry.options.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)

    @property
    def host(self):
        """Return the host connected to."""
        return self._entry.data[CONF_HOST]

    @property
    def port(self):
        """Return the port on the host connected to."""
        return self._entry.data[CONF_PORT]

    @callback
    def async_scheduled_update(self, now: datetime) -> None:
        """Update on the scan interval, unless the last update hasn't finished."""
        if self._queued_update is None and self._running_update is None:
            self.async_queue_update()
            return
        self._skipped = True
        if not self._skip_logged:
            self._skip_logged = True
            _LOGGER.warning(
                "Scheduled updates of %s are falling behind, skipping the "
                "intervals while an update is still running",
                self.host,
            )

    @callback
    def async_queue_update(self) -> asyncio.Task[None]:
        """Queue an update, or return the queued one if its tests haven't started."""
        if self._queued_update is None:
            self._queued_update = self._entry.async_create_background_task(
                self._hass,
                self._async_run_update(),
                f"iperf3 update of {self.host}",
                eager_start=False,
            )
            # Also runs when the task is cancelled before it has started
            self._queued_update.add_done_callback(self._async_update_done)
        return self._queued_update

    async def _async_run_update(self) -> None:
        """Run the tests once no other host's test is running."""
        task = asyncio.current_task()
        lock = _async_get_test_lock(self._hass)
        await lock.acquire()
        # Results of this update may predate later calls, which queue another
        self._queued_update = None
        self._running_update = task
        try:
            await _async_run_and_release(self._hass, lock, self._update)
        finally:
            self._async_update_done(task)

    @callback
    def _async_update_done(self, task: asyncio.Future[None] | None) -> None:
        """Allow the next update, and warn again only after one that kept up."""
        if task is self._queued_update:
            self._queued_update = None
        elif task is self._running_update:
            self._running_update = None
        else:
            return
        if not self._skipped:
            self._skip_logged = False
        self._skipped = False

    def _update(self) -> None:
        """Run the download and upload tests and store the results."""
        if self.protocol == "udp":
            # UDP only have 1 way attribute
            result = self._run_test(ATTR_DOWNLOAD)
            self.data[ATTR_DOWNLOAD] = self.data[ATTR_UPLOAD] = getattr(
                result, "Mbps", None
            )
            self.data[ATTR_VERSION] = getattr(result, "version", None)
        else:
            result = self._run_test(ATTR_DOWNLOAD)
            self.data[ATTR_DOWNLOAD] = getattr(result, "received_Mbps", None)
            self.data[ATTR_VERSION] = getattr(result, "version", None)
            self.data[ATTR_UPLOAD] = getattr(
                self._run_test(ATTR_UPLOAD), "sent_Mbps", None
            )

        dispatcher_send(self._hass, DATA_UPDATED, self.host)

    def _run_test(self, test_type):
        """Run and return the iperf3 data."""
        try:
            result = self._run_client(test_type)
        except (AttributeError, OSError, ValueError) as error:
            clear_frames(error)
            _LOGGER.error("Iperf3 error: %s", error)
            return None
        except Exception as error:
            clear_frames(error)
            raise

        if result is not None and hasattr(result, "error") and result.error is not None:
            _LOGGER.error("Iperf3 error: %s", result.error)
            return None

        return result

    def _run_client(self, test_type: str) -> Any:
        """Run a test with a new client."""
        client = self.create_client()
        client.reverse = test_type == ATTR_DOWNLOAD
        return client.run()
