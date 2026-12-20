"""aioasuswrt and AsusRouter bridge classes."""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Coroutine
import functools
import logging
from typing import Any, NamedTuple, override

from aioasuswrt.asuswrt import AsusWrt as AsusWrtLegacy
from aiohttp import ClientSession, CookieJar
from asusrouter import AsusRouter, AsusRouterError
from asusrouter.config import ARConfigKey
from asusrouter.config.connection import ARConnectionConfigKey
from asusrouter.modules.clients import ARClient, ARClientsSourceUniversal
from asusrouter.modules.clock import ARClockSourceUniversal
from asusrouter.modules.common.metrics import ARMetricType
from asusrouter.modules.led import ARLedAction, ARLedField, ARLedSourceUniversal
from asusrouter.modules.source import ARDataSource
from asusrouter.modules.sysinfo import ARSysInfoSourceUniversal, ARSysInfoType
from asusrouter.modules.system_status import ARSystemStatusSource, ARSystemType
from asusrouter.modules.temperature import ARTemperatureSourceUniversal
from asusrouter.modules.traffic import ARTrafficSource, ARTrafficType
from asusrouter.tools.identifiers import MacAddress

from homeassistant.const import (
    CONF_HOST,
    CONF_MODE,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.update_coordinator import UpdateFailed

from .const import (
    CONF_DNSMASQ,
    CONF_INTERFACE,
    CONF_REQUIRE_IP,
    CONF_SSH_KEY,
    DEFAULT_DNSMASQ,
    DEFAULT_INTERFACE,
    KEY_METHOD,
    KEY_SENSORS,
    PROTOCOL_HTTP,
    PROTOCOL_HTTPS,
    PROTOCOL_TELNET,
    SENSORS_BYTES,
    SENSORS_LED,
    SENSORS_LOAD_AVG,
    SENSORS_MEMORY,
    SENSORS_RATES,
    SENSORS_TEMPERATURES_LEGACY,
    SENSORS_UPTIME,
)
from .helpers import (
    CPU,
    LOAD_AVG,
    MEMORY,
    MEMORY_SIZES,
    TEMPERATURES,
    UPTIME,
    WAN_BYTES,
    WAN_RATES,
    rename,
)

SENSORS_TYPE_BYTES = "sensors_bytes"
SENSORS_TYPE_COUNT = "sensors_count"
SENSORS_TYPE_CPU = "sensors_cpu"
SENSORS_TYPE_LED = "sensors_led"
SENSORS_TYPE_LOAD_AVG = "sensors_load_avg"
SENSORS_TYPE_MEMORY = "sensors_memory"
SENSORS_TYPE_RATES = "sensors_rates"
SENSORS_TYPE_TEMPERATURES = "sensors_temperatures"
SENSORS_TYPE_UPTIME = "sensors_uptime"


class WrtDevice(NamedTuple):
    """WrtDevice structure."""

    ip: str | None
    name: str | None
    conneted_to: str | None


_LOGGER = logging.getLogger(__name__)

type _FuncType[_T] = Callable[
    [_T],
    Awaitable[
        list[str]
        | tuple[float | None, float | None]
        | list[float]
        | dict[str, float | str | None]
        | dict[str, float]
    ],
]
type _ReturnFuncType[_T] = Callable[[_T], Coroutine[Any, Any, dict[str, Any]]]


def handle_errors_and_zip[_AsusWrtBridgeT: AsusWrtBridge](
    exceptions: type[Exception] | tuple[type[Exception], ...], keys: list[str] | None
) -> Callable[[_FuncType[_AsusWrtBridgeT]], _ReturnFuncType[_AsusWrtBridgeT]]:
    """Run library methods and zip results or manage exceptions."""

    def _handle_errors_and_zip(
        func: _FuncType[_AsusWrtBridgeT],
    ) -> _ReturnFuncType[_AsusWrtBridgeT]:
        """Run library methods and zip results or manage exceptions."""

        @functools.wraps(func)
        async def _wrapper(
            self: _AsusWrtBridgeT,
        ) -> dict[str, float | str | None] | dict[str, float]:
            try:
                data = await func(self)
            except exceptions as exc:
                raise UpdateFailed(exc) from exc

            if keys is None:
                if not isinstance(data, dict):
                    raise UpdateFailed("Received invalid data type")
                return data

            if isinstance(data, dict):
                return dict(zip(keys, list(data.values()), strict=False))
            return dict(zip(keys, data, strict=False))

        return _wrapper

    return _handle_errors_and_zip


class AsusWrtBridge(ABC):
    """The Base Bridge abstract class."""

    @staticmethod
    def get_bridge(
        hass: HomeAssistant,
        conf: dict[str, str | int],
        options: dict[str, str | bool | int] | None = None,
    ) -> AsusWrtBridge:
        """Get Bridge instance."""
        if conf[CONF_PROTOCOL] in (PROTOCOL_HTTPS, PROTOCOL_HTTP):
            session = async_create_clientsession(
                hass,
                cookie_jar=CookieJar(unsafe=True, quote_cookie=False),
            )
            return AsusWrtHttpBridge(conf, session)
        return AsusWrtLegacyBridge(conf, options)

    def __init__(self, host: str) -> None:
        """Initialize Bridge."""
        self._configuration_url = f"http://{host}"
        self._host = host
        self._firmware: str | None = None
        self._label_mac: str | None = None
        self._model: str | None = None
        self._model_id: str | None = None
        self._serial_number: str | None = None

    @property
    def configuration_url(self) -> str:
        """Return configuration URL."""
        return self._configuration_url

    @property
    def host(self) -> str:
        """Return hostname."""
        return self._host

    @property
    def firmware(self) -> str | None:
        """Return firmware information."""
        return self._firmware

    @property
    def label_mac(self) -> str | None:
        """Return label mac information."""
        return self._label_mac

    @property
    def model(self) -> str | None:
        """Return model information."""
        return self._model

    @property
    def model_id(self) -> str | None:
        """Return model_id information."""
        return self._model_id

    @property
    def serial_number(self) -> str | None:
        """Return serial number information."""
        return self._serial_number

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """Get connected status."""

    @abstractmethod
    async def async_connect(self) -> None:
        """Connect to the device."""

    @abstractmethod
    async def async_disconnect(self) -> None:
        """Disconnect to the device."""

    @abstractmethod
    async def async_get_connected_devices(self) -> dict[str, WrtDevice]:
        """Get list of connected devices."""

    @abstractmethod
    async def async_get_available_sensors(self) -> dict[str, dict[str, Any]]:
        """Return a dictionary of available sensors for this bridge."""

    async def async_set_led(self, turn_on: bool) -> None:
        """Turn the router LEDs on or off."""
        raise NotImplementedError


class AsusWrtLegacyBridge(AsusWrtBridge):
    """The Bridge that use legacy library."""

    def __init__(
        self, conf: dict[str, Any], options: dict[str, Any] | None = None
    ) -> None:
        """Initialize Bridge."""
        super().__init__(conf[CONF_HOST])
        self._protocol: str = conf[CONF_PROTOCOL]
        self._api: AsusWrtLegacy = self._get_api(conf, options)

    @staticmethod
    def _get_api(
        conf: dict[str, Any], options: dict[str, Any] | None = None
    ) -> AsusWrtLegacy:
        """Get the AsusWrtLegacy API."""
        opt = options or {}

        return AsusWrtLegacy(
            conf[CONF_HOST],
            conf.get(CONF_PORT),
            conf[CONF_PROTOCOL] == PROTOCOL_TELNET,
            conf[CONF_USERNAME],
            conf.get(CONF_PASSWORD, ""),
            conf.get(CONF_SSH_KEY, ""),
            conf[CONF_MODE],
            opt.get(CONF_REQUIRE_IP, True),
            interface=opt.get(CONF_INTERFACE, DEFAULT_INTERFACE),
            dnsmasq=opt.get(CONF_DNSMASQ, DEFAULT_DNSMASQ),
        )

    @property
    @override
    def is_connected(self) -> bool:
        """Get connected status."""
        return self._api.is_connected

    @override
    async def async_connect(self) -> None:
        """Connect to the device."""
        await self._api.connection.async_connect()

        # get main router properties
        if self._label_mac is None:
            await self._get_label_mac()
        if self._firmware is None:
            await self._get_firmware()
        if self._model is None:
            await self._get_model()

    @override
    async def async_disconnect(self) -> None:
        """Disconnect to the device."""
        await self._api.async_disconnect()

    @override
    async def async_get_connected_devices(self) -> dict[str, WrtDevice]:
        """Get list of connected devices."""
        api_devices = await self._api.async_get_connected_devices()
        return {
            format_mac(mac): WrtDevice(dev.ip, dev.name, None)
            for mac, dev in api_devices.items()
        }

    async def _get_nvram_info(self, info_type: str) -> dict[str, Any]:
        """Get AsusWrt router info from nvram."""
        info = {}
        try:
            info = await self._api.async_get_nvram(info_type)
        except OSError as exc:
            _LOGGER.warning(
                "Error calling method async_get_nvram(%s): %s", info_type, exc
            )

        return info

    async def _get_label_mac(self) -> None:
        """Get label mac information."""
        label_mac = await self._get_nvram_info("LABEL_MAC")
        if label_mac and "label_mac" in label_mac:
            self._label_mac = format_mac(label_mac["label_mac"])

    async def _get_firmware(self) -> None:
        """Get firmware information."""
        firmware = await self._get_nvram_info("FIRMWARE")
        if firmware and "firmver" in firmware:
            firmver: str = firmware["firmver"]
            if "buildno" in firmware:
                firmver += f" (build {firmware['buildno']})"
            self._firmware = firmver

    async def _get_model(self) -> None:
        """Get model information."""
        model = await self._get_nvram_info("MODEL")
        if model and "model" in model:
            self._model = model["model"]

    @override
    async def async_get_available_sensors(self) -> dict[str, dict[str, Any]]:
        """Return a dictionary of available sensors for this bridge."""
        sensors_temperatures = await self._get_available_temperature_sensors()
        return {
            SENSORS_TYPE_BYTES: {
                KEY_SENSORS: SENSORS_BYTES,
                KEY_METHOD: self._get_bytes,
            },
            SENSORS_TYPE_LOAD_AVG: {
                KEY_SENSORS: SENSORS_LOAD_AVG,
                KEY_METHOD: self._get_load_avg,
            },
            SENSORS_TYPE_RATES: {
                KEY_SENSORS: SENSORS_RATES,
                KEY_METHOD: self._get_rates,
            },
            SENSORS_TYPE_TEMPERATURES: {
                KEY_SENSORS: sensors_temperatures,
                KEY_METHOD: self._get_temperatures,
            },
        }

    async def _get_available_temperature_sensors(self) -> list[str]:
        """Check which temperature information is available on the router."""
        availability = await self._api.async_find_temperature_commands()
        return [SENSORS_TEMPERATURES_LEGACY[i] for i in range(3) if availability[i]]

    @handle_errors_and_zip((IndexError, OSError, ValueError), SENSORS_BYTES)
    async def _get_bytes(self) -> tuple[float | None, float | None]:
        """Fetch byte information from the router."""
        return await self._api.async_get_bytes_total()

    @handle_errors_and_zip((IndexError, OSError, ValueError), SENSORS_RATES)
    async def _get_rates(self) -> tuple[float, float]:
        """Fetch rates information from the router."""
        return await self._api.async_get_current_transfer_rates()

    @handle_errors_and_zip((IndexError, OSError, ValueError), SENSORS_LOAD_AVG)
    async def _get_load_avg(self) -> list[float]:
        """Fetch load average information from the router."""
        return await self._api.async_get_loadavg()

    @handle_errors_and_zip((OSError, ValueError), None)
    async def _get_temperatures(self) -> dict[str, float]:
        """Fetch temperatures information from the router."""
        return await self._api.async_get_temperature()


class AsusWrtHttpBridge(AsusWrtBridge):
    """The Bridge that use HTTP library."""

    def __init__(self, conf: dict[str, Any], session: ClientSession) -> None:
        """Initialize Bridge that use HTTP library."""
        super().__init__(conf[CONF_HOST])
        # Get API configuration
        config = self._get_api_config()
        self._api = self._get_api(conf, session, config)
        self._system_status_source = ARSystemStatusSource()

    @staticmethod
    def _get_api(
        conf: dict[str, Any], session: ClientSession, config: dict[ARConfigKey, Any]
    ) -> AsusRouter:
        """Get the AsusRouter API."""
        return AsusRouter(
            hostname=conf[CONF_HOST],
            username=conf[CONF_USERNAME],
            password=conf.get(CONF_PASSWORD, ""),
            use_ssl=conf[CONF_PROTOCOL] == PROTOCOL_HTTPS,
            port=conf.get(CONF_PORT),
            session=session,
            config=config,
            connection_config={
                # Force legacy CPU/RAM data fetch for a unified data format
                ARConnectionConfigKey.FORCE_LEGACY_SYSTEM_STATUS: True,
            },
        )

    def _get_api_config(self) -> dict[ARConfigKey, Any]:
        """Get configuration for the API."""
        return {
            # Enable automatic temperature data correction in the library
            ARConfigKey.OPTIMISTIC_TEMPERATURE: True,
            # Disable `warning`-level log message when temperature
            # is corrected by setting it to already notified.
            ARConfigKey.NOTIFIED_OPTIMISTIC_TEMPERATURE: True,
        }

    @property
    @override
    def is_connected(self) -> bool:
        """Get connected status."""
        return self._api.connected

    @override
    async def async_connect(self) -> None:
        """Connect to the device."""
        if not await self._api.async_connect():
            raise AsusRouterError("Cannot connect to the device")

        # get main router properties
        identity = self._api.description
        if mac := identity.mac:
            self._label_mac = format_mac(str(mac))
        self._configuration_url = self._api.webpanel
        self._firmware = str(identity.firmware) or None
        # The AiMesh model name is the friendliest one
        node = identity.aimesh.get(identity.mac)
        self._model = (
            (node.model_display if node else None)
            or identity.model_original
            or identity.model
        )
        self._model_id = identity.model
        self._serial_number = (
            str(identity.serial) if identity.serial is not None else None
        )

    @override
    async def async_disconnect(self) -> None:
        """Disconnect to the device."""
        await self._api.async_disconnect()

    async def _get_data(self, source: ARDataSource, force: bool = False) -> Any:
        """Get data from the device."""
        try:
            data = await self._api.async_fetch_data(source, force=force)
        except AsusRouterError as ex:
            raise UpdateFailed(ex) from ex
        return (data or {}).get(source) or {}

    async def _get_sensors(
        self, method: Callable[[], Awaitable[dict[str, Any]]]
    ) -> list[str]:
        """Get the available sensors."""
        try:
            sensors = list(await method())
        except UpdateFailed as ex:
            _LOGGER.warning("Cannot get available sensors with exception: %s", ex)
            return []
        _LOGGER.debug("Available sensors: %s", sensors)
        return sensors

    @override
    async def async_get_connected_devices(self) -> dict[str, WrtDevice]:
        """Get list of connected devices."""
        data = await self._api.async_fetch_data(ARClientsSourceUniversal)
        clients: dict[MacAddress, ARClient] | None = (data or {}).get(
            ARClientsSourceUniversal
        )
        # None -> no data fetched in backend, empty dict -> no clients
        if clients is None:
            raise AsusRouterError("No client data received")
        return {
            format_mac(str(mac)): WrtDevice(
                str(client.connection.ip),
                client.name,
                str(client.connection.node) if client.connection.node else None,
            )
            for mac, client in clients.items()
            if client.online
            and client.connection is not None
            and client.connection.ip is not None
        }

    @override
    async def async_get_available_sensors(self) -> dict[str, dict[str, Any]]:
        """Return a dictionary of available sensors for this bridge."""
        return {
            SENSORS_TYPE_BYTES: {
                KEY_SENSORS: SENSORS_BYTES,
                KEY_METHOD: self._get_bytes,
            },
            SENSORS_TYPE_CPU: {
                KEY_SENSORS: await self._get_sensors(self._get_cpu_usage_fresh),
                KEY_METHOD: self._get_cpu_usage,
            },
            SENSORS_TYPE_LOAD_AVG: {
                KEY_SENSORS: await self._get_sensors(self._get_load_avg),
                KEY_METHOD: self._get_load_avg,
            },
            SENSORS_TYPE_MEMORY: {
                KEY_SENSORS: SENSORS_MEMORY,
                KEY_METHOD: self._get_memory_usage,
            },
            SENSORS_TYPE_RATES: {
                KEY_SENSORS: SENSORS_RATES,
                KEY_METHOD: self._get_rates,
            },
            SENSORS_TYPE_UPTIME: {
                KEY_SENSORS: SENSORS_UPTIME,
                KEY_METHOD: self._get_uptime,
            },
            SENSORS_TYPE_LED: {
                KEY_SENSORS: await self._get_sensors(self._get_known_led),
                KEY_METHOD: self._get_led,
            },
            SENSORS_TYPE_TEMPERATURES: {
                KEY_SENSORS: await self._get_sensors(self._get_temperatures),
                KEY_METHOD: self._get_temperatures,
            },
        }

    @override
    async def async_set_led(self, turn_on: bool) -> None:
        """Turn the router LEDs on or off."""
        if not await self._api.async_run_action(ARLedAction(state=turn_on)):
            raise AsusRouterError("Router did not accept the LED command")

    async def _get_wan(self) -> dict[ARMetricType, Any]:
        """Fetch the WAN traffic of the router."""
        data = await self._get_data(ARTrafficSource(link=ARTrafficType.WAN))
        return data.get(ARTrafficType.WAN) or {}

    async def _get_system_status(self, force: bool = False) -> dict[ARSystemType, Any]:
        """Fetch the CPU and RAM status of the router."""
        data = await self._get_data(self._system_status_source, force=force)
        return data.get(self._api.description.mac) or {}

    async def _get_bytes(self) -> dict[str, Any]:
        """Fetch byte information from the router."""
        return rename(await self._get_wan(), WAN_BYTES)

    async def _get_rates(self) -> dict[str, Any]:
        """Fetch rates information from the router."""
        # Convert from bits/s to Bytes/s for compatibility with legacy sensors
        return {
            key: value / 8
            for key, value in rename(await self._get_wan(), WAN_RATES).items()
        }

    async def _get_load_avg(self) -> dict[str, Any]:
        """Fetch cpu load avg information from the router."""
        data = await self._get_data(ARSysInfoSourceUniversal)
        return rename(data.get(ARSysInfoType.LOAD_AVERAGE) or {}, LOAD_AVG)

    async def _get_temperatures(self) -> dict[str, Any]:
        """Fetch temperatures information from the router."""
        return rename(await self._get_data(ARTemperatureSourceUniversal), TEMPERATURES)

    async def _get_cpu_usage(self, force: bool = False) -> dict[str, Any]:
        """Fetch cpu information from the router."""
        status = await self._get_system_status(force=force)
        usage = {
            system_type: values.get(ARMetricType.USAGE)
            for system_type, values in status.items()
        }
        return rename(usage, CPU)

    async def _get_cpu_usage_fresh(self) -> dict[str, Any]:
        """Fetch cpu information from two fresh samples."""
        # Legacy CPU usage is a delta, so the first sample has none
        await self._get_system_status(force=True)
        return await self._get_cpu_usage(force=True)

    async def _get_memory_usage(self) -> dict[str, Any]:
        """Fetch memory information from the router."""
        status = await self._get_system_status()
        ram = status.get(ARSystemType.RAM) or {}
        # Convert sizes from bytes to KiB for compatibility with legacy sensors
        memory = {
            metric: value / 1024 if metric in MEMORY_SIZES else value
            for metric, value in ram.items()
        }
        return rename(memory, MEMORY)

    async def _get_uptime(self) -> dict[str, Any]:
        """Fetch uptime from the router."""
        return rename(await self._get_data(ARClockSourceUniversal), UPTIME)

    async def _get_led(self) -> dict[str, bool | None]:
        """Fetch the LED state from the router."""
        data = await self._get_data(ARLedSourceUniversal)
        return {SENSORS_LED[0]: data.get(ARLedField.STATE)}

    async def _get_known_led(self) -> dict[str, bool]:
        """Fetch the LED state if the router reports one."""
        # Routers without LED control report no state
        return {
            key: value
            for key, value in (await self._get_led()).items()
            if value is not None
        }
