"""Support for Zabbix."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
import errno
import json
import logging
import math
import os
import queue
import socket
import threading
import time
from typing import override
from urllib.parse import urljoin

import probatio
from zabbix_utils import ItemValue, Sender, ZabbixAPI
from zabbix_utils.exceptions import APIRequestError, ProcessingError

from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PATH,
    CONF_SSL,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    event as event_helper,
    state as state_helper,
)
from homeassistant.helpers.entityfilter import (
    INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA,
    convert_include_exclude_filter,
)
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CONF_PUBLISH_STATES_HOST = "publish_states_host"
CONF_PUBLISH_STRING_STATES = "publish_string_states"

DEFAULT_SSL = False
DEFAULT_PATH = "zabbix"
DEFAULT_SENDER_PORT = 10051

TIMEOUT = 5
RETRY_DELAY = 20
QUEUE_BACKLOG_SECONDS = 300
RETRY_INTERVAL = 60  # seconds
RETRY_MESSAGE = f"%s Retrying in {RETRY_INTERVAL} seconds."

DISCOVERY_RETRY = 300
DISCOVERY_REFRESH = 3600
BATCH_TIMEOUT = 1
BATCH_BUFFER_SIZE = 100

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA.extend(
            {
                probatio.Required(CONF_HOST): cv.string,
                probatio.Optional(probatio.Secret(CONF_PASSWORD)): cv.string,
                probatio.Optional(CONF_PATH, default=DEFAULT_PATH): cv.string,
                probatio.Optional(CONF_SSL, default=DEFAULT_SSL): cv.boolean,
                probatio.Optional(CONF_USERNAME): cv.string,
                probatio.Optional(CONF_PUBLISH_STATES_HOST): cv.string,
                probatio.Optional(
                    CONF_PUBLISH_STRING_STATES, default=False
                ): cv.boolean,
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


def setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Zabbix component."""

    conf = config[DOMAIN]
    protocol = "https" if conf[CONF_SSL] else "http"

    url = urljoin(f"{protocol}://{conf[CONF_HOST]}", conf[CONF_PATH])
    username = conf.get(CONF_USERNAME)
    password = conf.get(CONF_PASSWORD)

    publish_states_host = conf.get(CONF_PUBLISH_STATES_HOST)
    publish_string_states = conf[CONF_PUBLISH_STRING_STATES]

    entities_filter = convert_include_exclude_filter(conf)

    def retry_api(_now: datetime) -> None:
        if not hass.is_stopping and not connect_api():
            hass.data[DOMAIN] = None

    def connect_api() -> bool:
        try:
            zapi = ZabbixAPI(url=url, user=username, password=password)
        except APIRequestError as err:
            _LOGGER.error("Unable to login to the Zabbix API: %s", err)
            return False
        except (OSError, ProcessingError) as err:
            _LOGGER.error(RETRY_MESSAGE, err)
            event_helper.call_later(hass, RETRY_INTERVAL, retry_api)
            return True

        _LOGGER.debug("Connected to Zabbix API Version %s", zapi.api_version())
        hass.data[DOMAIN] = zapi
        return True

    # zabbix-utils also accepts API credentials from the environment.
    has_user = bool(username or os.getenv("ZABBIX_USER"))
    has_password = bool(password or os.getenv("ZABBIX_PASSWORD"))
    if publish_states_host and not (
        has_user or has_password or os.getenv("ZABBIX_TOKEN")
    ):
        hass.data[DOMAIN] = None
    elif has_user != has_password:
        _LOGGER.error("Both username and password are required for Zabbix API login")
        return False
    elif not connect_api():
        return False

    def update_metrics(
        metrics: list[ItemValue],
        item_type: str,
        keys: set[str],
        key_values: dict[str, float | str],
    ):
        keys.update(key_values)
        for key, value in key_values.items():
            metric = ItemValue(
                publish_states_host, f"homeassistant.{item_type}[{key}]", value
            )
            metrics.append(metric)

    def event_to_metrics(
        event: Event, float_keys: set[str], string_keys: set[str]
    ) -> list[ItemValue] | None:
        """Add an event to the outgoing Zabbix list."""
        state = event.data.get("new_state")
        if state is None or state.state in (STATE_UNKNOWN, "", STATE_UNAVAILABLE):
            return None

        entity_id = state.entity_id
        if not entities_filter(entity_id):
            return None

        floats: dict[str, float | str] = {}
        strings: dict[str, float | str] = {}
        try:
            _state_as_value = float(state.state)
            floats[entity_id] = _state_as_value
        except ValueError:
            try:
                _state_as_value = float(state_helper.state_as_number(state))
                floats[entity_id] = _state_as_value
            except ValueError:
                if publish_string_states:
                    strings[entity_id] = str(state.state)

        for key, value in state.attributes.items():
            # For each value we try to cast it as float
            # But if we cannot do it we store the value
            # as string
            attribute_id = f"{entity_id}/{key}"
            try:
                float_value = float(value)
            except ValueError, TypeError:
                float_value = None
            if float_value is None or not math.isfinite(float_value):
                # Don't store string attributes for now
                pass
            else:
                floats[attribute_id] = float_value

        metrics: list[ItemValue] = []
        update_metrics(metrics, "float", float_keys, floats)

        if not publish_string_states:
            return metrics

        update_metrics(metrics, "string", string_keys, strings)
        return metrics

    if publish_states_host:
        zabbix_sender = Sender(
            server=conf[CONF_HOST], port=DEFAULT_SENDER_PORT, timeout=TIMEOUT
        )
        instance = ZabbixThread(zabbix_sender, event_to_metrics, publish_states_host)
        instance.setup(hass)

    return True


def _send_error_description(err: Exception) -> str:
    """Describe the failure without logging exception text or server data."""
    match err:
        case ProcessingError():
            message = str(err)
            if message.startswith("Couldn't connect to all of cluster nodes:"):
                return "could not connect to any Zabbix node"
            if message.startswith("Error creating socket for "):
                return "could not create a network socket"
            if message.startswith("Received unexpected response:"):
                return "response is missing processing statistics"
        case OSError(args=(dict(),)):
            # zabbix-utils raises OSError with the entire unsuccessful reply.
            return "server returned an unsuccessful response"
        case socket.gaierror():
            return "host name resolution failed"
        case TimeoutError():
            return "operation timed out"
        case ConnectionResetError():
            return "connection reset by peer"
        case ConnectionRefusedError():
            return "connection refused"
        case OSError():
            if type(err.errno) is int and err.errno in errno.errorcode:
                return os.strerror(err.errno)
            return "network operation failed"
        case json.JSONDecodeError():
            return "response is not valid JSON"
        case UnicodeDecodeError():
            return "response contains invalid text encoding"
        case UnicodeEncodeError():
            return "could not encode outgoing data"
    return "could not process the request or response"


@dataclass(slots=True)
class _SendStats:
    """Track failed sends separately from valid replies that reject items."""

    kind: str
    failures: int = 0
    rejections: int = 0
    reported_failures: set[str] = field(default_factory=set)

    def record_failure(self, err: Exception) -> None:
        """Log each distinct cause once until the next valid reply."""
        cause = type(err).__name__
        if isinstance(err, OSError) and type(err.errno) is int:
            cause = f"{cause}, errno={err.errno}"
        reason = f"{_send_error_description(err)} ({cause})"

        log = _LOGGER.debug if reason in self.reported_failures else _LOGGER.error
        self.reported_failures.add(reason)
        self.failures += 1
        if isinstance(err, (OSError, ProcessingError)):
            log("Failed to send Zabbix %s: %s", self.kind, reason)
        else:
            log("Zabbix error for %s: %s", self.kind, reason)

    def record_response(self, processed: int, failed: int, total: int) -> bool:
        """A valid reply ends an outage even when Zabbix rejects some items."""
        if self.failures:
            _LOGGER.info(
                "Zabbix is responding again for %s (failed sends=%d)",
                self.kind,
                self.failures,
            )
            self.failures = 0
            self.reported_failures.clear()

        if failed or processed != total:
            warn = _LOGGER.debug if self.rejections else _LOGGER.warning
            self.rejections += 1
            warn("Zabbix accepted %d of %d %s", processed, total, self.kind)
            return False

        if self.rejections:
            _LOGGER.info(
                "Zabbix accepted all %s in this batch (batches with rejections=%d)",
                self.kind,
                self.rejections,
            )
            self.rejections = 0
        return True


class ZabbixThread(threading.Thread):
    """A threaded event handler class."""

    MAX_TRIES = 3

    def __init__(
        self,
        zabbix_sender: Sender,
        event_to_metrics: Callable[[Event, set[str], set[str]], list[ItemValue] | None],
        publish_states_host: str,
    ) -> None:
        """Initialize the listener."""
        threading.Thread.__init__(self, name="Zabbix", daemon=True)
        self.queue: queue.Queue = queue.Queue()
        self.zabbix_sender = zabbix_sender
        self.event_to_metrics = event_to_metrics
        self.measurements = _SendStats("measurements")
        self.discovery = _SendStats("discovery items")
        self.stopping = threading.Event()
        self._drained = False
        self._shutdown_deadline = math.inf
        self.float_keys: set[str] = set()
        self.string_keys: set[str] = set()
        self.publish_states_host = publish_states_host
        self.discovered = 0
        self.retry_discovery_at = 0.0
        self.refresh_at = 0.0
        self.rediscover = False

    def setup(self, hass: HomeAssistant) -> None:
        """Set up the thread and start it."""
        hass.bus.listen(EVENT_STATE_CHANGED, self._event_listener)
        hass.bus.listen_once(EVENT_HOMEASSISTANT_STOP, self._shutdown)
        self.start()
        _LOGGER.debug("Started publishing state changes to Zabbix")

    def _shutdown(self, event: Event) -> None:
        """Shut down the thread."""
        self._shutdown_deadline = time.monotonic() + TIMEOUT
        self.stopping.set()
        self.queue.shutdown()
        self.join(timeout=TIMEOUT)
        if self.is_alive():
            _LOGGER.warning("Zabbix sender timed out while flushing pending events")

    @callback
    def _event_listener(self, event: Event[EventStateChangedData]) -> None:
        """Listen for new messages on the bus and queue them for Zabbix."""
        with suppress(queue.ShutDown):
            self.queue.put((time.monotonic(), event))

    def get_metrics(self) -> tuple[int, list[ItemValue]]:
        """Return a batch of events formatted for writing."""
        queue_seconds = QUEUE_BACKLOG_SECONDS + self.MAX_TRIES * RETRY_DELAY

        count = 0
        metrics: list[ItemValue] = []

        dropped = 0

        while len(metrics) < BATCH_BUFFER_SIZE:
            timeout = None if count == 0 else BATCH_TIMEOUT
            try:
                timestamp, event = self.queue.get(timeout=timeout)
            except queue.Empty:
                break
            except queue.ShutDown:
                self._drained = True
                break

            count += 1
            if time.monotonic() - timestamp >= queue_seconds:
                dropped += 1
                continue
            if event_metrics := self.event_to_metrics(
                event, self.float_keys, self.string_keys
            ):
                metrics.extend(event_metrics)

        if dropped:
            _LOGGER.warning("Catching up, dropped %d old events", dropped)

        return count, metrics

    def _send(self, items: list[ItemValue], *, discovery: bool = False) -> bool:
        """Retry failed measurement sends, even if some values may have arrived."""
        stats = self.discovery if discovery else self.measurements
        retries = 0 if discovery or self.stopping.is_set() else self.MAX_TRIES
        for attempt in range(retries + 1):
            if time.monotonic() >= self._shutdown_deadline or (
                attempt and self.stopping.is_set()
            ):
                return False
            try:
                response = self.zabbix_sender.send(items)
                processed, failed = response.processed, response.failed
            except (OSError, ProcessingError) as err:
                if attempt == retries or self.stopping.wait(RETRY_DELAY):
                    stats.record_failure(err)
                    return False
            except (ValueError, TypeError, AttributeError, KeyError) as err:
                # The client can raise decoder or parser errors after delivery.
                stats.record_failure(err)
                return False
            else:
                return stats.record_response(processed, failed, len(items))
        return False

    def write_to_zabbix(self, metrics: list[ItemValue]) -> None:
        """Confirm discovery separately from the measurements it enables."""
        now = time.monotonic()
        key_count = len(self.float_keys) + len(self.string_keys)
        if (
            key_count
            and now >= self.retry_discovery_at
            and (
                key_count > self.discovered
                or (self.rediscover and now >= self.refresh_at)
            )
        ):
            discovery = [
                ItemValue(
                    self.publish_states_host,
                    f"homeassistant.{kind}s_discovery",
                    json.dumps([{"{#KEY}": key} for key in sorted(keys)]),
                )
                for kind, keys in (
                    ("float", self.float_keys),
                    ("string", self.string_keys),
                )
                if keys
            ]
            if self._send(discovery, discovery=True):
                self.discovered = key_count
                self.rediscover = False
                self.refresh_at = now + DISCOVERY_REFRESH
            else:
                self.retry_discovery_at = now + DISCOVERY_RETRY

        if not self._send(metrics):
            self.rediscover = True

    @override
    def run(self) -> None:
        """Process incoming events."""
        while not self._drained and time.monotonic() < self._shutdown_deadline:
            count, metrics = self.get_metrics()
            if metrics:
                self.write_to_zabbix(metrics)
            for _ in range(count):
                self.queue.task_done()
