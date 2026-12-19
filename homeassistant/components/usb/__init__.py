"""The USB Discovery integration."""

import asyncio
from collections.abc import Callable, Coroutine, Sequence
from contextlib import suppress
from datetime import datetime, timedelta
import logging
import os
import sys
from typing import Any, overload

from aiousbwatcher import AIOUSBWatcher, InotifyNotAvailableError
import probatio

from homeassistant import config_entries
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api import ActiveConnection
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    HomeAssistant,
    async_noop,
    callback as hass_callback,
)
from homeassistant.generated.usb import SERIAL_PORT_SELECTOR_INTEGRATIONS
from homeassistant.helpers import config_validation as cv, discovery_flow
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.service_info.usb import UsbServiceInfo
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import USBMatcher, async_get_custom_components, async_get_usb
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .consumers import UNSCANNABLE_PORT_SCHEMES, async_get_serial_port_consumers
from .models import SerialDevice, SerialPortConsumer, USBDevice
from .serial_proxy_stub import register_serialx_transport
from .utils import (
    has_unique_serial_number,
    scan_serial_ports,
    serial_path_udev_id,
    usb_device_from_path,
    usb_device_matches_matcher,
    usb_serial_device_from_port,
    usb_service_info_from_device,
    usb_unique_id_from_service_info,
)

_LOGGER = logging.getLogger(__name__)
_USB_DATA: HassKey[USBDiscovery] = HassKey(DOMAIN)

PORT_EVENT_CALLBACK_TYPE = Callable[[set[USBDevice], set[USBDevice]], None]
SERIAL_PORT_SCANNER_TYPE = Callable[[HomeAssistant], Sequence[USBDevice | SerialDevice]]

POLLING_MONITOR_SCAN_PERIOD = timedelta(seconds=5)
REQUEST_SCAN_COOLDOWN = 10  # 10 second cooldown
ADD_REMOVE_SCAN_COOLDOWN = 5  # 5 second cooldown to give devices a chance to register

__all__ = [
    "DOMAIN",
    "SerialDevice",
    "SerialPortConsumer",
    "USBCallbackMatcher",
    "USBDevice",
    "async_find_moved_serial_port",
    "async_get_serial_port_consumers",
    "async_is_serial_port_present",
    "async_notify_serial_ports_changed",
    "async_rediscover",
    "async_register_port_event_callback",
    "async_register_scan_request_callback",
    "async_register_serial_port_scanner",
    "async_scan_serial_ports",
    "has_unique_serial_number",
    "scan_serial_ports",
    "serial_path_udev_id",
    "usb_device_from_path",
    "usb_device_matches_matcher",
    "usb_serial_device_from_port",
    "usb_service_info_from_device",
    "usb_unique_id_from_service_info",
]

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


class USBCallbackMatcher(USBMatcher):
    """Callback matcher for the USB integration."""


@hass_callback
def async_register_scan_request_callback(
    hass: HomeAssistant, callback: CALLBACK_TYPE
) -> CALLBACK_TYPE:
    """Register to receive a callback when a scan should be initiated."""
    return hass.data[_USB_DATA].async_register_scan_request_callback(callback)


@hass_callback
def async_register_initial_scan_callback(
    hass: HomeAssistant, callback: CALLBACK_TYPE
) -> CALLBACK_TYPE:
    """Register to receive a callback when the initial USB scan is done.

    If the initial scan is already done, the callback is called immediately.
    """
    return hass.data[_USB_DATA].async_register_initial_scan_callback(callback)


@hass_callback
def async_register_port_event_callback(
    hass: HomeAssistant, callback: PORT_EVENT_CALLBACK_TYPE
) -> CALLBACK_TYPE:
    """Register to receive a callback when a USB device is connected or disconnected."""
    return hass.data[_USB_DATA].async_register_port_event_callback(callback)


async def async_scan_serial_ports(
    hass: HomeAssistant,
) -> Sequence[USBDevice | SerialDevice]:
    """Scan serial ports and return USB and other serial devices."""
    return await hass.data[_USB_DATA].async_scan_serial_ports()


async def async_is_serial_port_present(hass: HomeAssistant, device_path: str) -> bool:
    """Return whether a port with this device path is currently present."""
    if "://" not in device_path:
        return await hass.async_add_executor_job(os.path.exists, device_path)

    # Ports contributed by a scanner, such as ESPHome serial proxies, are named by URLs
    return any(
        port.device == device_path for port in await async_scan_serial_ports(hass)
    )


@hass_callback
def async_find_moved_serial_port(hass: HomeAssistant, device_path: str) -> str | None:
    """Return the path a configured port's device is now at, if it has moved."""
    return hass.data[_USB_DATA].async_find_moved_serial_port(device_path)


@hass_callback
def async_notify_serial_ports_changed(hass: HomeAssistant) -> None:
    """Rescan after ports a scanner contributes appeared or disappeared."""
    # Unlike `async_request_scan`, this also rescans while the udev watcher is running
    hass.data[_USB_DATA].async_delayed_add_remove_scan()


@hass_callback
def async_rediscover(hass: HomeAssistant, domain: str) -> None:
    """Start discovery flows again for the connected devices that match a domain."""
    # Callers may run without USB discovery set up, e.g. removing a disabled entry
    if usb_discovery := hass.data.get(_USB_DATA):
        usb_discovery.async_rediscover(domain)


@hass_callback
def async_register_serial_port_scanner(
    hass: HomeAssistant, scanner: SERIAL_PORT_SCANNER_TYPE
) -> CALLBACK_TYPE:
    """Register a scanner that contributes additional serial ports to scans."""
    return hass.data[_USB_DATA].async_register_serial_port_scanner(scanner)


@hass_callback
def async_get_usb_matchers_for_device(
    hass: HomeAssistant, device: USBDevice
) -> list[USBMatcher]:
    """Return a list of matchers that match the given device."""
    return hass.data[_USB_DATA].async_get_usb_matchers_for_device(device)


@overload
def human_readable_device_name(
    device: str,
    serial_number: str | None,
    manufacturer: str | None,
    description: str | None,
    vid: str | None,
    pid: str | None,
) -> str: ...


@overload
def human_readable_device_name(
    device: str,
    serial_number: str | None,
    manufacturer: str | None,
    description: str | None,
    vid: int | None,
    pid: int | None,
) -> str: ...


def human_readable_device_name(
    device: str,
    serial_number: str | None,
    manufacturer: str | None,
    description: str | None,
    vid: str | int | None,
    pid: str | int | None,
) -> str:
    """Return a human readable name from USBDevice attributes."""
    device_details = f"{device}, s/n: {serial_number or 'n/a'}"
    manufacturer_details = f" - {manufacturer}" if manufacturer else ""
    vendor_details = f" - {vid}:{pid}" if vid is not None else ""
    full_details = f"{device_details}{manufacturer_details}{vendor_details}"

    if not description:
        return full_details
    return f"{description[:26]} - {full_details}"


def get_serial_by_id(dev_path: str) -> str:
    """Return a /dev/serial/by-id match for given device if available."""
    by_id = "/dev/serial/by-id"
    if not os.path.isdir(by_id):
        return dev_path

    for path in (entry.path for entry in os.scandir(by_id) if entry.is_symlink()):
        if os.path.realpath(path) == dev_path:
            return path
    return dev_path


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the USB Discovery integration."""
    usb = await async_get_usb(hass)
    usb_discovery = USBDiscovery(hass, usb)
    await usb_discovery.async_setup()
    hass.data[_USB_DATA] = usb_discovery
    websocket_api.async_register_command(hass, websocket_usb_scan)
    websocket_api.async_register_command(hass, websocket_usb_list_serial_ports)
    websocket_api.async_register_command(hass, websocket_usb_list_serial_integrations)

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, register_serialx_transport())

    return True


async def async_request_scan(hass: HomeAssistant) -> None:
    """Request a USB scan."""
    usb_discovery = hass.data[_USB_DATA]
    if not usb_discovery.observer_active:
        await usb_discovery.async_request_scan()


class USBDiscovery:
    """Manage USB Discovery."""

    def __init__(
        self,
        hass: HomeAssistant,
        usb: list[USBMatcher],
    ) -> None:
        """Init USB Discovery."""
        self.hass = hass
        self.usb = usb
        self.observer_active = False
        self._request_debouncer: Debouncer[Coroutine[Any, Any, None]] | None = None
        self._add_remove_debouncer: Debouncer[Coroutine[Any, Any, None]] | None = None
        self._request_callbacks: list[CALLBACK_TYPE] = []
        self.initial_scan_done = False
        self._initial_scan_callbacks: list[CALLBACK_TYPE] = []
        self._port_event_callbacks: set[PORT_EVENT_CALLBACK_TYPE] = set()
        self._serial_port_scanners: list[SERIAL_PORT_SCANNER_TYPE] = []
        self._last_processed_devices: set[USBDevice] = set()
        self._scan_lock = asyncio.Lock()

    async def async_setup(self) -> None:
        """Set up USB Discovery."""
        try:
            await self._async_start_aiousbwatcher()
        except InotifyNotAvailableError as ex:
            _LOGGER.info(
                "Falling back to periodic filesystem polling for development, "
                "aiousbwatcher is not available on this system: %s",
                ex,
            )
            self._async_start_monitor_polling()

        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, self.async_start)
        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self.async_stop)

    async def async_start(self, event: Event) -> None:
        """Start USB Discovery and run a manual scan."""
        await self._async_scan_serial()

    @hass_callback
    def async_stop(self, event: Event) -> None:
        """Stop USB Discovery."""
        if self._request_debouncer:
            self._request_debouncer.async_shutdown()

    @hass_callback
    def _async_start_monitor_polling(self) -> None:
        """Start monitoring hardware with polling (for development only!)."""

        async def _scan(event_time: datetime) -> None:
            await self._async_scan_serial()

        stop_callback = async_track_time_interval(
            self.hass, _scan, POLLING_MONITOR_SCAN_PERIOD
        )

        @hass_callback
        def _stop_polling(event: Event) -> None:
            stop_callback()

        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stop_polling)

    async def _async_start_aiousbwatcher(self) -> None:
        """Start monitoring hardware with aiousbwatcher.

        Returns True if successful.
        """

        @hass_callback
        def _usb_change_callback() -> None:
            self.async_delayed_add_remove_scan()

        watcher = AIOUSBWatcher()
        watcher.async_register_callback(_usb_change_callback)
        cancel = watcher.async_start()

        @hass_callback
        def _async_stop_watcher(event: Event) -> None:
            cancel()

        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_watcher)

        self.observer_active = True

    @hass_callback
    def async_register_scan_request_callback(
        self,
        _callback: CALLBACK_TYPE,
    ) -> CALLBACK_TYPE:
        """Register a scan request callback."""
        self._request_callbacks.append(_callback)

        @hass_callback
        def _async_remove_callback() -> None:
            self._request_callbacks.remove(_callback)

        return _async_remove_callback

    @hass_callback
    def async_register_initial_scan_callback(
        self,
        callback: CALLBACK_TYPE,
    ) -> CALLBACK_TYPE:
        """Register an initial scan callback."""
        if self.initial_scan_done:
            callback()
            return async_noop

        self._initial_scan_callbacks.append(callback)

        @hass_callback
        def _async_remove_callback() -> None:
            if callback not in self._initial_scan_callbacks:
                return
            self._initial_scan_callbacks.remove(callback)

        return _async_remove_callback

    @hass_callback
    def async_register_port_event_callback(
        self,
        callback: PORT_EVENT_CALLBACK_TYPE,
    ) -> CALLBACK_TYPE:
        """Register a port event callback."""
        self._port_event_callbacks.add(callback)

        @hass_callback
        def _async_remove_callback() -> None:
            self._port_event_callbacks.discard(callback)

        return _async_remove_callback

    @hass_callback
    def async_register_serial_port_scanner(
        self,
        scanner: SERIAL_PORT_SCANNER_TYPE,
    ) -> CALLBACK_TYPE:
        """Register a scanner that contributes additional serial ports to scans."""
        self._serial_port_scanners.append(scanner)

        @hass_callback
        def _async_remove_callback() -> None:
            with suppress(ValueError):
                self._serial_port_scanners.remove(scanner)

        return _async_remove_callback

    async def async_scan_serial_ports(self) -> Sequence[USBDevice | SerialDevice]:
        """Scan serial ports and return USB and other serial devices.

        Ports returned by registered scanners override real ports with the same
        device path, letting integrations enhance the metadata for known devices.
        """
        ports: dict[str, USBDevice | SerialDevice] = {
            p.device: p
            for p in await self.hass.async_add_executor_job(scan_serial_ports)
        }

        for scanner in self._serial_port_scanners:
            try:
                for port in scanner(self.hass):
                    ports[port.device] = port
            except Exception:
                _LOGGER.exception("Error in USB scanner callback")

        return list(ports.values())

    @hass_callback
    def async_find_moved_serial_port(self, device_path: str) -> str | None:
        """Return the path a configured port's device is now at, if it has moved."""
        # Only a by-id path or a serial proxy URL names its device
        if (udev_id := serial_path_udev_id(device_path)) is None:
            return None

        ports = self._last_processed_devices
        if any(port.device == device_path for port in ports):
            return None

        # Identical devices without a unique serial number share a name, so a lone match
        # may be another device while the configured one is unplugged
        candidates = [
            port.device
            for port in ports
            if has_unique_serial_number(port)
            and serial_path_udev_id(port.device) == udev_id
        ]
        if len(candidates) != 1:
            return None

        return candidates[0]

    @hass_callback
    def async_get_usb_matchers_for_device(self, device: USBDevice) -> list[USBMatcher]:
        """Return a list of matchers that match the given device."""
        matched = [
            matcher
            for matcher in self.usb
            if usb_device_matches_matcher(device, matcher)
        ]

        if not matched:
            return []

        # Sort by specificity (most fields matched first)
        sorted_by_most_targeted = sorted(matched, key=lambda item: -len(item))

        # Only return matchers with the same specificity as the most specific one
        most_matched_fields = len(sorted_by_most_targeted[0])
        return [
            matcher
            for matcher in sorted_by_most_targeted
            if len(matcher) == most_matched_fields
        ]

    @hass_callback
    def _async_create_discovery_flows(
        self, device: USBDevice, domain: str | None = None
    ) -> None:
        """Create discovery flows for a device, optionally for one domain only."""
        matched = [
            matcher
            for matcher in self.async_get_usb_matchers_for_device(device)
            if domain is None or matcher["domain"] == domain
        ]
        if not matched:
            return

        service_info = usb_service_info_from_device(device)

        for matcher in matched:
            discovery_flow.async_create_flow(
                self.hass,
                matcher["domain"],
                {"source": config_entries.SOURCE_USB},
                service_info,
            )

    @hass_callback
    def async_rediscover(self, domain: str) -> None:
        """Create discovery flows for a domain for the connected devices."""
        for device in self._last_processed_devices:
            self._async_create_discovery_flows(device, domain)

    async def _async_process_discovered_usb_device(self, device: USBDevice) -> None:
        """Process a USB discovery."""
        _LOGGER.debug("Discovered USB Device: %s", device)
        self._async_create_discovery_flows(device)

    async def _async_process_removed_usb_device(self, device: USBDevice) -> None:
        """Process a USB removal."""
        _LOGGER.debug("Removed USB Device: %s", device)
        matched = self.async_get_usb_matchers_for_device(device)
        if not matched:
            return

        service_info = usb_service_info_from_device(device)

        for matcher in matched:
            for flow in self.hass.config_entries.flow.async_progress_by_init_data_type(
                UsbServiceInfo,
                lambda flow_service_info: flow_service_info == service_info,
            ):
                if matcher["domain"] != flow["handler"]:
                    continue

                _LOGGER.debug("Aborting existing flow %s", flow["flow_id"])
                self.hass.config_entries.flow.async_abort(flow["flow_id"])

    async def _async_process_ports(self, usb_devices: Sequence[USBDevice]) -> None:
        """Process each discovered port."""
        _LOGGER.debug("USB devices: %r", usb_devices)

        # CP2102N chips create *two* serial ports on macOS: `/dev/cu.usbserial-` and
        # `/dev/cu.SLAB_USBtoUART*`. The former does not work and we should ignore them.
        if sys.platform == "darwin":
            silabs_serials = {
                dev.serial_number
                for dev in usb_devices
                if dev.device.startswith("/dev/cu.SLAB_USBtoUART")
            }

            filtered_usb_devices = {
                dev
                for dev in usb_devices
                if dev.serial_number not in silabs_serials
                or (
                    dev.serial_number in silabs_serials
                    and dev.device.startswith("/dev/cu.SLAB_USBtoUART")
                )
            }
        else:
            filtered_usb_devices = set(usb_devices)

        added_devices = filtered_usb_devices - self._last_processed_devices
        removed_devices = self._last_processed_devices - filtered_usb_devices
        self._last_processed_devices = filtered_usb_devices

        _LOGGER.debug(
            "Added devices: %r, removed devices: %r", added_devices, removed_devices
        )

        if added_devices or removed_devices:
            for callback in self._port_event_callbacks.copy():
                try:
                    callback(added_devices, removed_devices)
                except Exception:
                    _LOGGER.exception("Error in USB port event callback")

        for usb_device in removed_devices:
            await self._async_process_removed_usb_device(usb_device)

        for usb_device in added_devices:
            await self._async_process_discovered_usb_device(usb_device)

    @hass_callback
    def async_delayed_add_remove_scan(self) -> None:
        """Request a serial scan after a debouncer delay."""
        if not self._add_remove_debouncer:
            self._add_remove_debouncer = Debouncer(
                self.hass,
                _LOGGER,
                cooldown=ADD_REMOVE_SCAN_COOLDOWN,
                immediate=False,
                function=self._async_scan,
                background=True,
            )
        self._add_remove_debouncer.async_schedule_call()

    async def _async_scan_serial(self) -> None:
        """Scan serial ports."""
        _LOGGER.debug("Executing USB serial device scan")
        async with self._scan_lock:
            # Only consider USB-serial ports for discovery
            usb_ports = [
                p
                for p in await self.async_scan_serial_ports()
                if isinstance(p, USBDevice)
            ]

            await self._async_process_ports(usb_ports)
        if self.initial_scan_done:
            return

        self.initial_scan_done = True
        while self._initial_scan_callbacks:
            self._initial_scan_callbacks.pop()()

    async def _async_scan(self) -> None:
        """Scan for USB devices and notify callbacks to scan as well."""
        for callback in self._request_callbacks:
            callback()
        await self._async_scan_serial()

    async def async_request_scan(self) -> None:
        """Request a serial scan."""
        if not self._request_debouncer:
            self._request_debouncer = Debouncer(
                self.hass,
                _LOGGER,
                cooldown=REQUEST_SCAN_COOLDOWN,
                immediate=True,
                function=self._async_scan,
                background=True,
            )
        await self._request_debouncer.async_call()


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "usb/scan"})
@websocket_api.async_response
async def websocket_usb_scan(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Scan for new usb devices."""
    await async_request_scan(hass)
    connection.send_result(msg["id"])


@hass_callback
def _async_serialize_port(
    hass: HomeAssistant, port: USBDevice | SerialDevice, *, present: bool = True
) -> dict[str, Any]:
    """Serialize a serial port for the websocket API."""
    entry: dict[str, Any] = {
        "device": port.device,
        "resolved_device": port.resolved_device,
        "serial_number": port.serial_number,
        "manufacturer": port.manufacturer,
        "description": port.description,
        "interface_description": port.interface_description,
        "interface_num": port.interface_num,
        "matching_integrations": [],
        "present": present,
    }

    if isinstance(port, USBDevice):
        entry["vid"] = port.vid
        entry["pid"] = port.pid
        entry["bcd_device"] = port.bcd_device
        matchers = async_get_usb_matchers_for_device(hass, port)
        entry["matching_integrations"] = list(
            dict.fromkeys(matcher["domain"] for matcher in matchers)
        )

    return entry


@hass_callback
def _async_get_discovery_flows(
    hass: HomeAssistant, device: str
) -> list[dict[str, str]]:
    """Return the in-progress USB discovery flows for a device path."""
    return [
        {"flow_id": flow["flow_id"], "domain": flow["handler"]}
        for flow in hass.config_entries.flow.async_progress_by_init_data_type(
            UsbServiceInfo, lambda service_info: service_info.device == device
        )
    ]


def _serialize_consumer(consumer: SerialPortConsumer) -> dict[str, Any]:
    """Serialize a serial port consumer for the websocket API."""
    return {
        "kind": consumer.kind,
        "title": consumer.title,
        "active": consumer.active,
        "domain": consumer.domain,
        "config_entry_id": consumer.config_entry_id,
        "slug": consumer.slug,
    }


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "usb/list_serial_ports",
        probatio.Optional("include_usage", default=False): bool,
    }
)
@websocket_api.async_response
async def websocket_usb_list_serial_ports(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List serial ports, optionally with the integrations and apps using them."""
    try:
        ports = await async_scan_serial_ports(hass)
    except OSError as err:
        connection.send_error(msg["id"], websocket_api.ERR_UNKNOWN_ERROR, str(err))
        return

    result = [_async_serialize_port(hass, port) for port in ports]

    if not msg["include_usage"]:
        connection.send_result(msg["id"], result)
        return

    consumers = await async_get_serial_port_consumers(hass, ports)

    # Configured ports missing from the scan are absent, except for URLs no
    # scanner can contribute, which are assumed present while claimed
    scanned_devices = {port.device for port in ports}
    result.extend(
        _async_serialize_port(
            hass,
            SerialDevice(
                device=device,
                serial_number=None,
                manufacturer=None,
                description=None,
            ),
            present=device.startswith(UNSCANNABLE_PORT_SCHEMES),
        )
        for device in consumers
        if device not in scanned_devices
    )

    for entry in result:
        device = entry["device"]
        entry["consumers"] = [
            _serialize_consumer(consumer) for consumer in consumers.get(device, [])
        ]
        entry["discovery_flows"] = _async_get_discovery_flows(hass, device)

    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {probatio.Required("type"): "usb/list_serial_integrations"}
)
@websocket_api.async_response
async def websocket_usb_list_serial_integrations(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List the core integrations whose config flow uses SerialPortSelector."""
    custom_components = await async_get_custom_components(hass)
    connection.send_result(
        msg["id"],
        [
            domain
            for domain in SERIAL_PORT_SELECTOR_INTEGRATIONS
            if domain not in custom_components
        ],
    )
