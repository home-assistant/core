"""Support for KEBA charging stations."""

import asyncio
from collections.abc import Callable
import logging
from typing import Any

from keba_kecontact.connection import KebaKeContact
from keba_kecontact.keba_protocol import KebaProtocol
import probatio

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import CONF_HOST, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    HomeAssistant,
    callback,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    discovery,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_FS,
    CONF_FS_FALLBACK,
    CONF_FS_INTERVAL,
    CONF_FS_PERSIST,
    CONF_FS_TIMEOUT,
    CONF_RFID,
    DEFAULT_FS,
    DEFAULT_FS_FALLBACK,
    DEFAULT_FS_INTERVAL,
    DEFAULT_FS_PERSIST,
    DEFAULT_FS_TIMEOUT,
    DEFAULT_RFID,
    DOMAIN,
    INTEGRATION_TITLE,
    KebaServiceArgument,
)
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS = (Platform.BINARY_SENSOR, Platform.LOCK, Platform.SENSOR)

MAX_POLLING_INTERVAL = 5  # in seconds
MAX_FAST_POLLING_COUNT = 4

DATA_HASS_CONFIG: HassKey[ConfigType] = HassKey(f"{DOMAIN}_hass_config")
DATA_NOTIFY_LOADED: HassKey[bool] = HassKey(f"{DOMAIN}_notify_loaded")

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Required(CONF_HOST): cv.string,
                probatio.Optional(CONF_RFID, default=DEFAULT_RFID): cv.string,
                probatio.Optional(CONF_FS, default=DEFAULT_FS): cv.boolean,
                probatio.Optional(
                    CONF_FS_TIMEOUT, default=DEFAULT_FS_TIMEOUT
                ): cv.positive_int,
                probatio.Optional(
                    CONF_FS_FALLBACK, default=DEFAULT_FS_FALLBACK
                ): cv.positive_int,
                probatio.Optional(
                    CONF_FS_PERSIST, default=DEFAULT_FS_PERSIST
                ): cv.positive_int,
                probatio.Optional(
                    CONF_FS_INTERVAL, default=DEFAULT_FS_INTERVAL
                ): cv.positive_int,
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)

type KebaConfigEntry = ConfigEntry[KebaHandler]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the KEBA charging station integration."""
    hass.data[DATA_HASS_CONFIG] = config
    async_setup_services(hass)

    if DOMAIN in config:
        hass.async_create_task(_async_import_yaml(hass, dict(config[DOMAIN])))

    return True


async def _async_import_yaml(hass: HomeAssistant, import_data: dict[str, Any]) -> None:
    """Import the YAML configuration into a config entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=import_data
    )

    if result["type"] is FlowResultType.ABORT and result["reason"] not in (
        "already_configured",
        "single_instance_allowed",
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_{result['reason']}",
            breaks_in_ha_version="2027.7.0",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"deprecated_yaml_import_issue_{result['reason']}",
            translation_placeholders={
                "domain": DOMAIN,
                "integration_title": INTEGRATION_TITLE,
                "host": import_data[CONF_HOST],
            },
        )
        return

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2027.7.0",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": INTEGRATION_TITLE,
        },
    )


async def async_setup_entry(hass: HomeAssistant, entry: KebaConfigEntry) -> None:
    """Set up a KEBA charging station from a config entry."""
    host: str = entry.data[CONF_HOST]
    options = entry.options
    keba = KebaHandler(
        hass,
        host,
        options.get(CONF_RFID, DEFAULT_RFID),
        options.get(CONF_FS_INTERVAL, DEFAULT_FS_INTERVAL),
    )

    # Wait for KebaHandler setup complete (initial values loaded)
    try:
        found = await keba.setup()
    except OSError as err:
        # No reply from the station, a host name that does not resolve, or
        # UDP port 7090 in use.
        keba.close()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": host},
        ) from err
    if not found:
        keba.close()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": host},
        )
    if keba.serial != entry.unique_id:
        # The entities are identified by the serial number, so another station
        # must not take over the ones of the station this entry was set up for.
        keba.close()
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="wrong_station",
            translation_placeholders={"host": host},
        )

    # Set failsafe mode at start up of Home Assistant
    failsafe = options.get(CONF_FS, DEFAULT_FS)
    timeout = options.get(CONF_FS_TIMEOUT, DEFAULT_FS_TIMEOUT) if failsafe else 0
    fallback = options.get(CONF_FS_FALLBACK, DEFAULT_FS_FALLBACK) if failsafe else 0
    persist = options.get(CONF_FS_PERSIST, DEFAULT_FS_PERSIST) if failsafe else 0
    try:
        await keba.set_failsafe(timeout, fallback, persist)
    except ValueError as ex:
        _LOGGER.warning("Could not set failsafe mode %s", ex)

    entry.runtime_data = keba

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # The display is a legacy notify service, kept so that automations using it
    # keep working. It is loaded once and stays when the entry is unloaded:
    # without a name it registers as notify.notify only if no other integration
    # has done so, and removing it on unload would remove theirs.
    if DATA_NOTIFY_LOADED not in hass.data:
        hass.data[DATA_NOTIFY_LOADED] = True
        hass.async_create_task(
            discovery.async_load_platform(
                hass, Platform.NOTIFY, DOMAIN, {}, hass.data[DATA_HASS_CONFIG]
            )
        )

    @callback
    def _async_close(event: Event) -> None:
        """Stop polling and release the UDP port when Home Assistant stops."""
        keba.close()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_close)
    )

    # Start periodic polling of charging station data
    keba.start_periodic_request()


async def async_unload_entry(hass: HomeAssistant, entry: KebaConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    entry.runtime_data.close()


class KebaHandler(KebaKeContact):
    """Representation of a KEBA charging station connection."""

    def __init__(
        self, hass: HomeAssistant, host: str, rfid: str, refresh_interval: int
    ) -> None:
        """Initialize charging station connection."""
        super().__init__(host, self.hass_callback)

        self._update_listeners: list[Callable[[], None]] = []
        self._hass = hass
        self.rfid = rfid
        self.serial: str | None = None  # set in setup()
        self.device_name = "keba"  # correct device name will be set in setup()
        self.device_id = "keba_wallbox_"  # correct device id will be set in setup()

        # Ensure at least MAX_POLLING_INTERVAL seconds delay
        self._refresh_interval = max(MAX_POLLING_INTERVAL, refresh_interval)
        self._fast_polling_count = MAX_FAST_POLLING_COUNT
        self._polling_task: asyncio.Task[None] | None = None
        self._closed = False

    @property
    def device_info(self) -> DeviceInfo:
        """Return the device the entities of the charging station belong to."""
        return DeviceInfo(
            identifiers={(DOMAIN, str(self.serial))},
            manufacturer="KEBA",
            name=self.device_name,
            serial_number=self.serial,
            sw_version=self.get_value("Firmware"),
        )

    def start_periodic_request(self):
        """Start periodic data polling."""
        self._polling_task = self._hass.loop.create_task(self._periodic_request())

    @callback
    def close(self) -> None:
        """Stop polling and close the connection to the charging station."""
        self._closed = True
        if self._polling_task is not None:
            self._polling_task.cancel()
            self._polling_task = None
        # keba-kecontact 1.3.0 cannot close its UDP endpoint itself, and port
        # 7090 stays bound until it is closed.
        if (
            self.keba_protocol is not None
            and (transport := self.keba_protocol._transport) is not None  # noqa: SLF001
        ):
            transport.close()

    async def _periodic_request(self):
        """Send  periodic update requests."""
        await self.request_data()

        if self._fast_polling_count < MAX_FAST_POLLING_COUNT:
            self._fast_polling_count += 1
            _LOGGER.debug("Periodic data request executed, now wait for 2 seconds")
            await asyncio.sleep(2)
        else:
            _LOGGER.debug(
                "Periodic data request executed, now wait for %s seconds",
                self._refresh_interval,
            )
            await asyncio.sleep(self._refresh_interval)

        _LOGGER.debug("Periodic data request rescheduled")
        self._polling_task = self._hass.loop.create_task(self._periodic_request())

    async def setup(self, loop=None):
        """Initialize KebaHandler object."""
        # keba-kecontact 1.3.0 keeps the reports in a class attribute, and its
        # setup() takes a product name left there by an earlier connection for
        # a reply from this station.
        KebaProtocol.data.clear()

        await super().setup(loop)

        # Request initial values and extract serial number
        await self.request_data()
        if (
            self.get_value("Serial") is not None
            and self.get_value("Product") is not None
        ):
            self.serial = str(self.get_value("Serial"))
            self.device_id = f"keba_wallbox_{self.serial}"
            self.device_name = self.get_value("Product")
            return True

        return False

    def hass_callback(self, data):
        """Handle component notification via callback."""

        # Inform entities about updated values
        for listener in self._update_listeners:
            listener()

        _LOGGER.debug("Notifying %d listeners", len(self._update_listeners))

    def _set_fast_polling(self):
        if self._closed:
            # A command that was still running while the entry was unloaded.
            return
        _LOGGER.debug("Fast polling enabled")
        self._fast_polling_count = 0
        self._polling_task.cancel()
        self._polling_task = self._hass.loop.create_task(self._periodic_request())

    @callback
    def add_update_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Add a listener for update notifications, and return its remover."""
        self._update_listeners.append(listener)

        # initial data is already loaded, thus update the component
        listener()

        @callback
        def remove_listener() -> None:
            self._update_listeners.remove(listener)

        return remove_listener

    async def async_request_data(self, param):
        """Request new data in async way."""
        await self.request_data()
        _LOGGER.debug("New data from KEBA wallbox requested")

    async def async_set_energy(self, param):
        """Set energy target in async way."""
        await self.set_energy(param[KebaServiceArgument.ENERGY])
        self._set_fast_polling()

    async def async_set_current(self, param):
        """Set current maximum in async way."""
        await self.set_current(param[KebaServiceArgument.CURRENT])
        # No fast polling as this function might be called regularly

    async def async_start(self, param=None):
        """Authorize EV in async way."""
        await self.start(self.rfid)
        self._set_fast_polling()

    async def async_stop(self, param=None):
        """De-authorize EV in async way."""
        await self.stop(self.rfid)
        self._set_fast_polling()

    async def async_enable_ev(self, param=None):
        """Enable EV in async way."""
        await self.enable(True)
        self._set_fast_polling()

    async def async_disable_ev(self, param=None):
        """Disable EV in async way."""
        await self.enable(False)
        self._set_fast_polling()

    async def async_set_failsafe(self, param=None):
        """Set failsafe mode in async way."""
        await self.set_failsafe(
            param[KebaServiceArgument.FAILSAFE_TIMEOUT],
            param[KebaServiceArgument.FAILSAFE_FALLBACK],
            param[KebaServiceArgument.FAILSAFE_PERSIST],
        )
        self._set_fast_polling()
