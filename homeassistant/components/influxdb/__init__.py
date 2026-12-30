"""Support for sending data to an Influx database."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
import logging
import math
import queue
import re
import threading
import time
from typing import Any, override

from influxdb_client import InfluxDBClient as InfluxDBClientV2
from influxdb_client.client.write_api import SYNCHRONOUS
from influxdb_client.rest import ApiException
import probatio
import requests.exceptions
import urllib3.exceptions

from homeassistant import config as conf_util
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_API_VERSION,
    CONF_DOMAIN,
    CONF_ENTITY_ID,
    CONF_EXCLUDE,
    CONF_HOST,
    CONF_INCLUDE,
    CONF_PASSWORD,
    CONF_PATH,
    CONF_PORT,
    CONF_SSL,
    CONF_TIMEOUT,
    CONF_TOKEN,
    CONF_UNIT_OF_MEASUREMENT,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, state as state_helper
from homeassistant.helpers.entity_values import EntityValues
from homeassistant.helpers.entityfilter import (
    INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA,
    convert_include_exclude_filter,
)

from .const import (
    API_VERSION_2,
    BATCH_BUFFER_SIZE,
    BATCH_TIMEOUT,
    CATCHING_UP_MESSAGE,
    CLIENT_ERROR_V1,
    CLIENT_ERROR_V2,
    CODE_INVALID_INPUTS,
    CONF_BUCKET,
    CONF_COMPONENT_CONFIG,
    CONF_COMPONENT_CONFIG_DOMAIN,
    CONF_COMPONENT_CONFIG_GLOB,
    CONF_DB_NAME,
    CONF_DEFAULT_MEASUREMENT,
    CONF_IGNORE_ATTRIBUTES,
    CONF_MEASUREMENT_ATTR,
    CONF_ORG,
    CONF_OVERRIDE_MEASUREMENT,
    CONF_PRECISION,
    CONF_RETRY_COUNT,
    CONF_SSL_CA_CERT,
    CONF_TAGS,
    CONF_TAGS_ATTRIBUTES,
    CONNECTION_ERROR,
    DEFAULT_API_VERSION,
    DEFAULT_HOST_V2,
    DEFAULT_MEASUREMENT_ATTR,
    DEFAULT_SSL_V2,
    DOMAIN,
    EVENT_NEW_STATE,
    INFLUX_CONF_FIELDS,
    INFLUX_CONF_MEASUREMENT,
    INFLUX_CONF_ORG,
    INFLUX_CONF_STATE,
    INFLUX_CONF_TAGS,
    INFLUX_CONF_TIME,
    INFLUX_CONF_VALUE,
    QUERY_ERROR,
    QUEUE_BACKLOG_SECONDS,
    RE_DECIMAL,
    RESUMED_MESSAGE,
    RETRY_DELAY,
    TEST_QUERY_V1,
    TEST_QUERY_V2,
    TIMEOUT,
    WRITE_ERROR,
    WROTE_MESSAGE,
)

_LOGGER = logging.getLogger(__name__)

type InfluxDBConfigEntry = ConfigEntry[InfluxThread]


RE_DIGIT_PAIR = re.compile(r"\d\d")
RE_DIGIT_DOT_DIGIT = re.compile(r"\d\.\d")


def _has_digit_tail(value: str) -> bool:
    """Return True if the value holds a number with at most one decimal point."""
    dots = value.count(".")
    if dots == 0:
        return RE_DIGIT_PAIR.search(value) is not None
    if dots == 1:
        return RE_DIGIT_DOT_DIGIT.search(value) is not None
    return False


def create_influx_url(conf: dict) -> dict:
    """Build URL used from config inputs and default when necessary."""
    if conf[CONF_API_VERSION] == API_VERSION_2:
        if CONF_SSL not in conf:
            conf[CONF_SSL] = DEFAULT_SSL_V2
        if CONF_HOST not in conf:
            conf[CONF_HOST] = DEFAULT_HOST_V2

        url = conf[CONF_HOST]
        if conf[CONF_SSL]:
            url = f"https://{url}"
        else:
            url = f"http://{url}"

        if CONF_PORT in conf:
            url = f"{url}:{conf[CONF_PORT]}"

        if CONF_PATH in conf:
            url = f"{url}{conf[CONF_PATH]}"

        conf[CONF_URL] = url

    return conf


def validate_version_specific_config(conf: dict) -> dict:
    """Ensure correct config fields are provided based on API version used."""
    if conf.get(CONF_API_VERSION, DEFAULT_API_VERSION) == API_VERSION_2:
        if CONF_TOKEN not in conf:
            raise probatio.Invalid(
                f"{CONF_TOKEN} and {CONF_BUCKET} are required when"
                f" {CONF_API_VERSION} is {API_VERSION_2}"
            )

        if CONF_USERNAME in conf:
            raise probatio.Invalid(
                f"{CONF_USERNAME} and {CONF_PASSWORD} are only allowed when"
                f" {CONF_API_VERSION} is {DEFAULT_API_VERSION}"
            )

    elif CONF_TOKEN in conf:
        raise probatio.Invalid(
            f"{CONF_TOKEN} and {CONF_BUCKET} are only allowed when"
            f" {CONF_API_VERSION} is {API_VERSION_2}"
        )

    return conf


_CUSTOMIZE_ENTITY_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_OVERRIDE_MEASUREMENT): cv.string,
        probatio.Optional(CONF_IGNORE_ATTRIBUTES): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
    }
)

INFLUX_SCHEMA = INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA.extend(
    {
        probatio.Optional(CONF_PRECISION): probatio.In(["ms", "s", "us", "ns"]),
        probatio.Optional(CONF_RETRY_COUNT, default=0): cv.positive_int,
        probatio.Optional(CONF_DEFAULT_MEASUREMENT): cv.string,
        probatio.Optional(
            CONF_MEASUREMENT_ATTR, default=DEFAULT_MEASUREMENT_ATTR
        ): probatio.In(["unit_of_measurement", "domain__device_class", "entity_id"]),
        probatio.Optional(CONF_OVERRIDE_MEASUREMENT): cv.string,
        probatio.Optional(CONF_TAGS, default={}): probatio.Schema(
            {cv.string: cv.string}
        ),
        probatio.Optional(CONF_TAGS_ATTRIBUTES, default=[]): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional(CONF_IGNORE_ATTRIBUTES, default=[]): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional(CONF_COMPONENT_CONFIG, default={}): probatio.Schema(
            {cv.entity_id: _CUSTOMIZE_ENTITY_SCHEMA}
        ),
        probatio.Optional(CONF_COMPONENT_CONFIG_GLOB, default={}): probatio.Schema(
            {cv.string: _CUSTOMIZE_ENTITY_SCHEMA}
        ),
        probatio.Optional(CONF_COMPONENT_CONFIG_DOMAIN, default={}): probatio.Schema(
            {cv.string: _CUSTOMIZE_ENTITY_SCHEMA}
        ),
    }
)

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.All(
            cv.removed(CONF_API_VERSION, raise_if_present=False),
            cv.removed(CONF_HOST, raise_if_present=False),
            cv.removed(CONF_PORT, raise_if_present=False),
            cv.removed(CONF_SSL, raise_if_present=False),
            cv.removed(CONF_VERIFY_SSL, raise_if_present=False),
            cv.removed(CONF_SSL_CA_CERT, raise_if_present=False),
            cv.removed(CONF_USERNAME, raise_if_present=False),
            cv.removed(CONF_PASSWORD, raise_if_present=False),
            cv.removed(CONF_DB_NAME, raise_if_present=False),
            cv.removed(CONF_TOKEN, raise_if_present=False),
            cv.removed(CONF_ORG, raise_if_present=False),
            cv.removed(CONF_BUCKET, raise_if_present=False),
            cv.removed(CONF_PATH, raise_if_present=False),
            INFLUX_SCHEMA,
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


def _single_line(value: str) -> str:
    """Return the value with its line breaks replaced by spaces.

    Line protocol has no escape for a line break, in a string field it ends
    the point, and the escape the clients use for tags is not one either.
    """
    return " ".join(value.splitlines())


def _generate_event_to_json(conf: dict) -> Callable[[Event], dict[str, Any] | None]:
    """Build event to json converter and add to config."""
    entity_filter = convert_include_exclude_filter(conf)
    tags = {key: _single_line(value) for key, value in conf[CONF_TAGS].items()}
    tags_attributes: list[str] = conf[CONF_TAGS_ATTRIBUTES]
    default_measurement = conf.get(CONF_DEFAULT_MEASUREMENT)
    measurement_attr: str = conf[CONF_MEASUREMENT_ATTR]
    override_measurement = conf.get(CONF_OVERRIDE_MEASUREMENT)
    global_ignore_attributes = set(conf[CONF_IGNORE_ATTRIBUTES])
    component_config = EntityValues(
        conf[CONF_COMPONENT_CONFIG],
        conf[CONF_COMPONENT_CONFIG_DOMAIN],
        conf[CONF_COMPONENT_CONFIG_GLOB],
    )

    def event_to_json(event: Event) -> dict[str, Any] | None:
        """Convert event into json in format Influx expects."""
        state: State | None = event.data.get(EVENT_NEW_STATE)
        if (
            state is None
            or state.state in (STATE_UNKNOWN, "", STATE_UNAVAILABLE, None)
            or not entity_filter(state.entity_id)
        ):
            return None

        try:
            _include_state = _include_value = False

            _state_as_value = float(state.state)
            _include_value = True
        except ValueError:
            try:
                _state_as_value = float(state_helper.state_as_number(state))
                _include_state = _include_value = True
            except ValueError:
                _include_state = True

        include_uom = True
        include_dc = True
        entity_config = component_config.get(state.entity_id)
        measurement = entity_config.get(CONF_OVERRIDE_MEASUREMENT)
        if measurement in (None, ""):
            if override_measurement:
                measurement = override_measurement
            else:
                if measurement_attr == "entity_id":
                    measurement = state.entity_id
                elif measurement_attr == "domain__device_class":
                    device_class = state.attributes.get(
                        EntityStateAttribute.DEVICE_CLASS
                    )
                    if device_class is None:
                        # This entity doesn't have a device_class set, use only domain
                        measurement = state.domain
                    else:
                        measurement = f"{state.domain}__{device_class}"
                        include_dc = False
                else:
                    measurement = state.attributes.get(measurement_attr)
                if measurement in (None, ""):
                    if default_measurement:
                        measurement = default_measurement
                    else:
                        measurement = state.entity_id
                else:
                    include_uom = measurement_attr != "unit_of_measurement"

        if isinstance(measurement, str):
            measurement = _single_line(measurement)

        json: dict[str, Any] = {
            INFLUX_CONF_MEASUREMENT: measurement,
            INFLUX_CONF_TAGS: {
                CONF_DOMAIN: state.domain,
                CONF_ENTITY_ID: state.object_id,
            },
            INFLUX_CONF_TIME: event.time_fired,
            INFLUX_CONF_FIELDS: {},
        }
        if _include_state:
            json[INFLUX_CONF_FIELDS][INFLUX_CONF_STATE] = _single_line(state.state)
        if _include_value:
            json[INFLUX_CONF_FIELDS][INFLUX_CONF_VALUE] = _state_as_value

        ignore_attributes = set(entity_config.get(CONF_IGNORE_ATTRIBUTES, []))
        ignore_attributes.update(global_ignore_attributes)
        for key, value in state.attributes.items():
            if key in tags_attributes:
                json[INFLUX_CONF_TAGS][key] = (
                    _single_line(value) if isinstance(value, str) else value
                )
            elif (
                (key != CONF_UNIT_OF_MEASUREMENT or include_uom)
                and (key != "device_class" or include_dc)
                and key not in ignore_attributes
            ):
                # If the key is already in fields
                if key in json[INFLUX_CONF_FIELDS]:
                    key = f"{key}_"
                # Prevent column data errors in influxDB.
                # For each value we try to cast it as float
                # But if we cannot do it we store the value
                # as string add "_str" postfix to the field key
                try:
                    json[INFLUX_CONF_FIELDS][key] = float(value)
                except ValueError, TypeError:
                    new_key = f"{key}_str"
                    new_value = _single_line(str(value))
                    json[INFLUX_CONF_FIELDS][new_key] = new_value

                    if _has_digit_tail(new_value):
                        json[INFLUX_CONF_FIELDS][key] = float(
                            RE_DECIMAL.sub("", new_value)
                        )

                # Infinity and NaN are not valid floats in InfluxDB
                with suppress(KeyError, TypeError):
                    if not math.isfinite(json[INFLUX_CONF_FIELDS][key]):
                        del json[INFLUX_CONF_FIELDS][key]

        # InfluxDB reserves "time"; leave the valid "time_str" field unchanged.
        fields = json[INFLUX_CONF_FIELDS]
        if INFLUX_CONF_TIME in fields:
            key = f"{INFLUX_CONF_TIME}_"
            while key in fields:
                key = f"{key}_"
            fields[key] = fields.pop(INFLUX_CONF_TIME)

        json[INFLUX_CONF_TAGS].update(tags)

        return json

    return event_to_json


@dataclass
class InfluxClient:
    """An InfluxDB client wrapper for V1 or V2."""

    data_repositories: list[str]
    write: Callable[[str], None]
    query: Callable[[str, str], list[Any]]
    close: Callable[[], None]


def get_influx_connection(  # noqa: C901
    conf, test_write=False, test_read=False
) -> InfluxClient:
    """Create the correct influx connection for the API version."""
    kwargs: dict[str, Any] = {
        CONF_TIMEOUT: TIMEOUT,
    }
    precision = conf.get(CONF_PRECISION)

    if conf[CONF_API_VERSION] == API_VERSION_2:
        kwargs[CONF_TIMEOUT] = TIMEOUT * 1000
        kwargs[CONF_URL] = conf[CONF_URL]
        kwargs[CONF_TOKEN] = conf[CONF_TOKEN]
        kwargs[INFLUX_CONF_ORG] = conf[CONF_ORG]
        kwargs[CONF_VERIFY_SSL] = conf[CONF_VERIFY_SSL]
        if (cert := conf.get(CONF_SSL_CA_CERT)) is not None:
            kwargs[CONF_SSL_CA_CERT] = cert
        bucket = conf.get(CONF_BUCKET)
        influx = InfluxDBClientV2(**kwargs)
        query_api = influx.query_api()
        # Asynchronous writes hide errors from the retry logic of InfluxThread
        write_api = influx.write_api(write_options=SYNCHRONOUS)

        def write_v2(json):
            """Write data to V2 influx."""
            data = {"bucket": bucket, "record": json}

            if precision is not None:
                data["write_precision"] = precision

            for attempt in range(2):
                try:
                    write_api.write(**data)
                except (
                    urllib3.exceptions.ProtocolError,
                    ConnectionResetError,
                    BrokenPipeError,
                ) as exc:
                    if attempt:
                        raise ConnectionError(CONNECTION_ERROR % exc) from exc
                    # The server closed an idle keep-alive connection just as
                    # the pooled connection was reused. Retry once on a fresh
                    # connection; the points are identical (their time is
                    # event.time_fired), so replaying is safe.
                    _LOGGER.debug(
                        "InfluxDB v2 write hit a closed connection, retrying once: %s",
                        exc,
                    )
                except (urllib3.exceptions.HTTPError, OSError) as exc:
                    raise ConnectionError(CONNECTION_ERROR % exc) from exc
                except ApiException as exc:
                    if exc.status == CODE_INVALID_INPUTS:
                        raise ValueError(WRITE_ERROR % (json, exc)) from exc
                    raise ConnectionError(CLIENT_ERROR_V2 % exc) from exc
                else:
                    return

        def query_v2(query, _=None):
            """Query V2 influx."""
            try:
                return query_api.query(query)
            except (urllib3.exceptions.HTTPError, OSError) as exc:
                raise ConnectionError(CONNECTION_ERROR % exc) from exc
            except ApiException as exc:
                if exc.status == CODE_INVALID_INPUTS:
                    raise ValueError(QUERY_ERROR % (query, exc)) from exc
                raise ConnectionError(CLIENT_ERROR_V2 % exc) from exc

        def close_v2():
            """Close V2 influx client."""
            influx.close()

        buckets = []
        if test_write:
            # Try to write b"" to influx. If we can connect and creds are valid
            # Then invalid inputs is returned. Anything else is a broken config
            with suppress(ValueError):
                write_v2(b"")

        if test_read:
            tables = query_v2(TEST_QUERY_V2)
            if tables and tables[0].records:
                buckets = [bucket.values["name"] for bucket in tables[0].records]
            else:
                buckets = []

        return InfluxClient(buckets, write_v2, query_v2, close_v2)

    # Else it's a V1 client. Imported here because the influxdb package loads
    # pandas (~40 MB), which V2 setups would otherwise pay for.
    from influxdb import InfluxDBClient, exceptions  # noqa: PLC0415

    if (cert := conf.get(CONF_SSL_CA_CERT)) is not None and conf[CONF_VERIFY_SSL]:
        kwargs[CONF_VERIFY_SSL] = cert
    else:
        kwargs[CONF_VERIFY_SSL] = conf[CONF_VERIFY_SSL]

    if (db_name := conf.get(CONF_DB_NAME)) is not None:
        kwargs[CONF_DB_NAME] = db_name

    if (user_name := conf.get(CONF_USERNAME)) is not None:
        kwargs[CONF_USERNAME] = user_name

    if (password := conf.get(CONF_PASSWORD)) is not None:
        kwargs[CONF_PASSWORD] = password

    if CONF_HOST in conf:
        kwargs[CONF_HOST] = conf[CONF_HOST]

    if (path := conf.get(CONF_PATH)) is not None and path != "/":
        kwargs[CONF_PATH] = path

    if (port := conf.get(CONF_PORT)) is not None:
        kwargs[CONF_PORT] = port

    if (ssl := conf.get(CONF_SSL)) is not None:
        kwargs[CONF_SSL] = ssl

    influx = InfluxDBClient(**kwargs)

    def write_v1(json):
        """Write data to V1 influx."""
        try:
            influx.write_points(json, time_precision=precision)
        except (
            requests.exceptions.RequestException,
            exceptions.InfluxDBServerError,
            OSError,
        ) as exc:
            raise ConnectionError(CONNECTION_ERROR % exc) from exc
        except exceptions.InfluxDBClientError as exc:
            if exc.code == CODE_INVALID_INPUTS:
                raise ValueError(WRITE_ERROR % (json, exc)) from exc
            raise ConnectionError(CLIENT_ERROR_V1 % exc) from exc

    def query_v1(query, database=None):
        """Query V1 influx."""
        try:
            return list(influx.query(query, database=database).get_points())
        except (
            requests.exceptions.RequestException,
            exceptions.InfluxDBServerError,
            OSError,
        ) as exc:
            raise ConnectionError(CONNECTION_ERROR % exc) from exc
        except exceptions.InfluxDBClientError as exc:
            if exc.code == CODE_INVALID_INPUTS:
                raise ValueError(QUERY_ERROR % (query, exc)) from exc
            raise ConnectionError(CLIENT_ERROR_V1 % exc) from exc

    def close_v1():
        """Close the V1 Influx client."""
        influx.close()

    databases = []
    if test_write:
        write_v1([])

    if test_read:
        databases = [db["name"] for db in query_v1(TEST_QUERY_V1)]

    return InfluxClient(databases, write_v1, query_v1, close_v1)


async def async_setup_entry(hass: HomeAssistant, entry: InfluxDBConfigEntry) -> None:
    """Set up InfluxDB from a config entry."""
    data = entry.data

    hass_config = await conf_util.async_hass_config_yaml(hass)

    influx_yaml = CONFIG_SCHEMA(hass_config).get(DOMAIN, {})
    default_filter_settings: dict[str, Any] = {
        "entity_globs": [],
        "entities": [],
        "domains": [],
    }

    options = {
        CONF_RETRY_COUNT: influx_yaml.get(CONF_RETRY_COUNT, 0),
        CONF_PRECISION: influx_yaml.get(CONF_PRECISION),
        CONF_MEASUREMENT_ATTR: influx_yaml.get(
            CONF_MEASUREMENT_ATTR, DEFAULT_MEASUREMENT_ATTR
        ),
        CONF_DEFAULT_MEASUREMENT: influx_yaml.get(CONF_DEFAULT_MEASUREMENT),
        CONF_OVERRIDE_MEASUREMENT: influx_yaml.get(CONF_OVERRIDE_MEASUREMENT),
        CONF_INCLUDE: influx_yaml.get(CONF_INCLUDE, default_filter_settings),
        CONF_EXCLUDE: influx_yaml.get(CONF_EXCLUDE, default_filter_settings),
        CONF_TAGS: influx_yaml.get(CONF_TAGS, {}),
        CONF_TAGS_ATTRIBUTES: influx_yaml.get(CONF_TAGS_ATTRIBUTES, []),
        CONF_IGNORE_ATTRIBUTES: influx_yaml.get(CONF_IGNORE_ATTRIBUTES, []),
        CONF_COMPONENT_CONFIG: influx_yaml.get(CONF_COMPONENT_CONFIG, {}),
        CONF_COMPONENT_CONFIG_DOMAIN: influx_yaml.get(CONF_COMPONENT_CONFIG_DOMAIN, {}),
        CONF_COMPONENT_CONFIG_GLOB: influx_yaml.get(CONF_COMPONENT_CONFIG_GLOB, {}),
    }

    config = data | options

    try:
        influx = await hass.async_add_executor_job(get_influx_connection, config, True)
    except ConnectionError as err:
        raise ConfigEntryNotReady(err) from err

    influx_thread = InfluxThread(
        hass, entry, influx, _generate_event_to_json(config), config[CONF_RETRY_COUNT]
    )
    await hass.async_add_executor_job(influx_thread.start)

    entry.runtime_data = influx_thread

    # Config entries are not unloaded when Home Assistant stops
    async def _async_shutdown(event: Event) -> None:
        await hass.async_add_executor_job(influx_thread.shutdown)

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_shutdown)
    )


async def async_unload_entry(hass: HomeAssistant, entry: InfluxDBConfigEntry) -> None:
    """Unload a config entry."""
    influx_thread = entry.runtime_data

    # Run shutdown in the executor so the event loop isn't blocked
    await hass.async_add_executor_job(influx_thread.shutdown)


class InfluxThread(threading.Thread):
    """A threaded event handler class."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: InfluxDBConfigEntry,
        influx: InfluxClient,
        event_to_json: Callable[[Event], dict[str, Any] | None],
        max_tries: int,
    ) -> None:
        """Initialize the listener."""
        threading.Thread.__init__(self, name=DOMAIN)
        self.queue: queue.SimpleQueue[threading.Event | tuple[float, Event] | None] = (
            queue.SimpleQueue()
        )
        self.influx = influx
        self.event_to_json = event_to_json
        self.max_tries = max_tries
        self.write_errors = 0
        self._shutdown = False
        entry.async_on_unload(
            hass.bus.async_listen(EVENT_STATE_CHANGED, self._event_listener)
        )

    def shutdown(self) -> None:
        """Shutdown the influx thread."""
        self.queue.put(None)
        self.join()
        self.influx.close()

    @callback
    def _event_listener(self, event):
        """Listen for new messages on the bus and queue them for Influx."""
        item = (time.monotonic(), event)
        self.queue.put(item)

    @staticmethod
    def batch_timeout():
        """Return number of seconds to wait for more events."""
        return BATCH_TIMEOUT

    def get_events_json(self):
        """Return a batch of events formatted for writing."""
        queue_seconds = QUEUE_BACKLOG_SECONDS + self.max_tries * RETRY_DELAY

        count = 0
        json = []
        done_events: list[threading.Event] = []

        dropped = 0

        with suppress(queue.Empty):
            while len(json) < BATCH_BUFFER_SIZE and not self._shutdown:
                timeout = None if count == 0 else self.batch_timeout()
                item = self.queue.get(timeout=timeout)
                count += 1

                if item is None:
                    self._shutdown = True
                elif type(item) is tuple:
                    timestamp, event = item
                    age = time.monotonic() - timestamp

                    if age < queue_seconds:
                        if event_json := self.event_to_json(event):
                            json.append(event_json)
                    else:
                        dropped += 1
                elif isinstance(item, threading.Event):
                    done_events.append(item)

        if dropped:
            _LOGGER.warning(CATCHING_UP_MESSAGE, dropped)

        return count, json, done_events

    def write_to_influxdb(self, json):
        """Write preprocessed events to influxdb, with retry."""
        for retry in range(self.max_tries + 1):
            try:
                self.influx.write(json)

                if self.write_errors:
                    _LOGGER.error(RESUMED_MESSAGE, self.write_errors)
                    self.write_errors = 0

                _LOGGER.debug(WROTE_MESSAGE, len(json))
                break
            except ValueError as err:
                _LOGGER.error(err)
                break
            except ConnectionError as err:
                if retry < self.max_tries:
                    time.sleep(RETRY_DELAY)
                else:
                    if not self.write_errors:
                        _LOGGER.error(err)
                    self.write_errors += len(json)

    @override
    def run(self):
        """Process incoming events."""
        while not self._shutdown:
            _, json, done_events = self.get_events_json()
            try:
                if json:
                    self.write_to_influxdb(json)
            finally:
                # Set the events of block_till_done only after the batch is written
                for done_event in done_events:
                    done_event.set()

    def block_till_done(self):
        """Block till all events processed.

        Currently only used for testing.
        """
        event = threading.Event()
        self.queue.put(event)
        event.wait()
