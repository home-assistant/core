"""Support for Iperf3 network measurement tool."""

import logging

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
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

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
            async_track_time_interval(hass, client.update, DEFAULT_INTERVAL)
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

    def update(self, now=None):
        """Get the latest data from iperf3."""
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
        client = self.create_client()
        client.reverse = test_type == ATTR_DOWNLOAD
        try:
            result = client.run()
        except (AttributeError, OSError, ValueError) as error:
            _LOGGER.error("Iperf3 error: %s", error)
            return None

        if result is not None and hasattr(result, "error") and result.error is not None:
            _LOGGER.error("Iperf3 error: %s", result.error)
            return None

        return result
