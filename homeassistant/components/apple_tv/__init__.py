"""The Apple TV integration."""

import asyncio
from collections.abc import Callable
from datetime import datetime
import logging
from random import randrange
import time
from typing import Any, cast, override

from pyatv import connect, exceptions, scan
from pyatv.conf import AppleTV
from pyatv.const import DeviceModel, PowerState, Protocol
from pyatv.convert import model_str
from pyatv.interface import AppleTV as AppleTVInterface, DeviceListener

from homeassistant.components import zeroconf
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_NAME,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CREDENTIALS,
    CONF_IDENTIFIERS,
    CONF_START_OFF,
    DOMAIN,
    SIGNAL_CONNECTED,
    SIGNAL_DISCONNECTED,
)
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

DEFAULT_NAME_TV = "Apple TV"
DEFAULT_NAME_HP = "HomePod"

BACKOFF_TIME_LOWER_LIMIT = 15  # seconds
BACKOFF_TIME_UPPER_LIMIT = 300  # Five minutes

# pyatv can keep a connection alive while the device stops delivering playback
# updates, leaving entities on a stale state until the integration is reloaded
# (home-assistant/core#184074). Closing and reconnecting makes pyatv subscribe
# again, but reconnects are rate limited so a flapping device cannot cause a
# reconnect loop.
RECONNECT_INTERVAL = 60  # seconds

PLATFORMS = [Platform.BINARY_SENSOR, Platform.MEDIA_PLAYER, Platform.REMOTE]

AUTH_EXCEPTIONS = (
    exceptions.AuthenticationError,
    exceptions.InvalidCredentialsError,
    exceptions.NoCredentialsError,
)
CONNECTION_TIMEOUT_EXCEPTIONS = (
    OSError,
    asyncio.CancelledError,
    TimeoutError,
    exceptions.ConnectionLostError,
    exceptions.ConnectionFailedError,
)
DEVICE_EXCEPTIONS = (
    exceptions.ProtocolError,
    exceptions.NoServiceError,
    exceptions.PairingError,
    exceptions.BackOffError,
    exceptions.DeviceIdMissingError,
)


type AppleTvConfigEntry = ConfigEntry[AppleTVManager]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Apple TV component."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: AppleTvConfigEntry) -> None:
    """Set up a config entry for Apple TV."""
    manager = AppleTVManager(hass, entry)

    if manager.is_on:
        address = entry.data[CONF_ADDRESS]

        try:
            await manager.async_first_connect()
        except AUTH_EXCEPTIONS as ex:
            raise ConfigEntryAuthFailed(
                f"{address}: Authentication failed, try reconfiguring device: {ex}"
            ) from ex
        except CONNECTION_TIMEOUT_EXCEPTIONS as ex:
            raise ConfigEntryNotReady(f"{address}: {ex}") from ex
        except DEVICE_EXCEPTIONS as ex:
            _LOGGER.debug(
                "Error setting up apple_tv at %s: %s", address, ex, exc_info=ex
            )
            raise ConfigEntryNotReady(f"{address}: {ex}") from ex

    entry.runtime_data = manager

    async def on_hass_stop(event: Event) -> None:
        """Stop push updates when hass stops."""
        await manager.disconnect()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_hass_stop)
    )
    entry.async_on_unload(manager.disconnect)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await manager.init()


async def async_unload_entry(hass: HomeAssistant, entry: AppleTvConfigEntry) -> None:
    """Unload an Apple TV config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


class AppleTVManager(DeviceListener):
    """Connection and power manager for an Apple TV.

    An instance is used per device to share the same power state between
    several platforms. It also manages scanning and connection establishment
    in case of problems.
    """

    atv: AppleTVInterface | None = None
    _connection_attempts = 0
    _connection_was_lost = False
    _task: asyncio.Task[None] | None = None
    _saw_standby = False
    _last_reconnect = 0.0
    _reconnect_unsub: Callable[[], None] | None = None
    _pending_reconnect_reason: str | None = None
    _pending_reconnect_wake = False
    _pending_reconnect_error = False

    def __init__(self, hass: HomeAssistant, config_entry: AppleTvConfigEntry) -> None:
        """Initialize power manager."""
        self.config_entry = config_entry
        self.hass = hass
        self.is_on = not config_entry.options.get(CONF_START_OFF, False)

    async def init(self) -> None:
        """Initialize power management."""
        if self.is_on:
            await self.connect()

    @override
    def connection_lost(self, exception: Exception) -> None:
        """Device was unexpectedly disconnected.

        This is a callback function from pyatv.interface.DeviceListener.
        """
        _LOGGER.warning(
            'Connection lost to Apple TV "%s"', self.config_entry.data[CONF_NAME]
        )
        self._connection_was_lost = True
        self._handle_disconnect()

    @override
    def connection_closed(self) -> None:
        """Device connection was (intentionally) closed.

        This is a callback function from pyatv.interface.DeviceListener.
        """
        self._handle_disconnect()

    def _handle_disconnect(self) -> None:
        """Handle that the device disconnected and restart connect loop."""
        self._close_connection()
        self._saw_standby = False
        self._async_cancel_scheduled_reconnect()
        # Entities must clear the lost transport before they are told about a
        # new connection: a connect loop that completes without suspending
        # would otherwise dispatch SIGNAL_CONNECTED first, leaving entities
        # without a transport while the manager is connected.
        self._dispatch_send(SIGNAL_DISCONNECTED)
        self._start_connect_loop()

    @callback
    def async_power_state_updated(
        self, old_state: PowerState, new_state: PowerState
    ) -> None:
        """Handle a power state update coming from the device.

        Entities are the pyatv power listener and forward updates here. A device
        that stays connected while it sleeps does not always resume playback
        updates when it wakes up, so the connection is re-established on wake.
        """
        if new_state is PowerState.Off:
            self._saw_standby = True
        elif new_state is PowerState.On and self._saw_standby:
            # Only an explicit "on" is a wake. After standby a device also
            # reports "unknown" without having woken up, and tearing down the
            # connection then would not be warranted.
            self._saw_standby = False
            self.async_reconnect("wake from standby", wake=True)

    @callback
    def async_reconnect(self, reason: str, *, wake: bool = False) -> None:
        """Re-establish the connection to the device.

        pyatv can keep a connection alive while the device stops delivering
        playback updates, which leaves entities on a stale state until the
        integration is reloaded (see #184074). Closing and reconnecting makes
        pyatv subscribe to those updates again. Reconnects are rate limited so a
        flapping device cannot cause a reconnect loop, but a request that falls
        inside the rate limit window is postponed rather than dropped.

        A request made because the device woke up (wake) is dropped if the device
        went back to standby while it waited, as reconnecting would wake it up
        again for nothing. Wake requests are tracked separately from playback
        errors, so an error that is no longer needed can be dropped without
        losing a pending wake.
        """
        if not self.atv or not self.is_on:
            return

        name: str = self.config_entry.data[CONF_NAME]
        remaining = RECONNECT_INTERVAL - (time.monotonic() - self._last_reconnect)
        if remaining > 0:
            _LOGGER.debug(
                "Postponing reconnect to %s (%s) for %d seconds",
                name,
                reason,
                remaining,
            )
            self._async_schedule_reconnect(remaining, reason, wake)
            return

        self._async_reconnect_now(reason)

    @callback
    def _async_schedule_reconnect(self, delay: float, reason: str, wake: bool) -> None:
        """Schedule a single reconnect for when the rate limit expires."""
        self._pending_reconnect_reason = reason
        # A wake and a playback error can both be waiting. Keep them apart: the
        # wake still has to happen if updates resume, and the error must not be
        # dropped by a wake that arrives after it.
        if wake:
            self._pending_reconnect_wake = True
        else:
            self._pending_reconnect_error = True
        if self._reconnect_unsub:
            return

        self._reconnect_unsub = async_call_later(
            self.hass, delay, self._async_pending_reconnect
        )

    @callback
    def _async_pending_reconnect(self, _now: datetime) -> None:
        """Reconnect once the rate limit has expired."""
        self._reconnect_unsub = None
        reason = self._pending_reconnect_reason or "postponed"
        wake = self._pending_reconnect_wake
        error = self._pending_reconnect_error
        self._pending_reconnect_reason = None
        self._pending_reconnect_wake = False
        self._pending_reconnect_error = False

        if wake and not error and self._saw_standby:
            _LOGGER.debug(
                "Skipping reconnect to %s (%s), device went back to standby",
                self.config_entry.data[CONF_NAME],
                reason,
            )
            return

        # The timer is cancelled whenever the connection goes away, so this
        # cannot fire for a device that is no longer connected.
        self._async_reconnect_now(reason)

    @callback
    def _async_reconnect_now(self, reason: str) -> None:
        """Close the connection so the connect loop establishes a new one."""
        self._async_cancel_scheduled_reconnect()
        self._last_reconnect = time.monotonic()
        _LOGGER.debug(
            "Reconnecting to %s (%s)", self.config_entry.data[CONF_NAME], reason
        )
        self._handle_disconnect()

    @callback
    def _async_cancel_scheduled_reconnect(self) -> None:
        """Cancel a reconnect that is waiting for the rate limit to expire."""
        if self._reconnect_unsub:
            self._reconnect_unsub()
            self._reconnect_unsub = None
        self._pending_reconnect_reason = None
        self._pending_reconnect_wake = False
        self._pending_reconnect_error = False

    def _close_connection(self) -> None:
        """Close the connection, after detaching this manager from it."""
        atv = self.atv
        self.atv = None
        if atv is None:
            return

        # Detach first: a late connection_closed carries no session identity.
        atv.listener = cast(DeviceListener, None)  # pyatv accepts None to detach
        atv.close()

    @callback
    def async_playback_recovered(self) -> None:
        """Drop a postponed reconnect when playback updates resume.

        pyatv keeps delivering updates after an error, so a session can recover
        within the rate limit window. Tearing it down then would be pointless
        and would wake a device that has gone back to standby. Only the error
        recovery is dropped: a postponed wake is kept, as updates arriving do
        not tell whether the wake was handled.
        """
        if self._reconnect_unsub is None or not self._pending_reconnect_error:
            return

        self._pending_reconnect_error = False
        if self._pending_reconnect_wake:
            # Only the wake is left waiting for the rate limit to expire
            self._pending_reconnect_reason = "wake from standby"
            return

        _LOGGER.debug(
            "Playback updates resumed for %s, cancelling reconnect",
            self.config_entry.data[CONF_NAME],
        )
        self._async_cancel_scheduled_reconnect()

    async def connect(self) -> None:
        """Connect to device."""
        self.is_on = True
        self._start_connect_loop()

    async def disconnect(self) -> None:
        """Disconnect from device."""
        _LOGGER.debug("Disconnecting from device")
        self.is_on = False
        self._saw_standby = False
        self._async_cancel_scheduled_reconnect()
        try:
            self._close_connection()
            if self._task:
                self._task.cancel()
                self._task = None
        except Exception:
            _LOGGER.exception("An error occurred while disconnecting")
        finally:
            # The session is detached before it is closed, so pyatv will not
            # call back into the manager: entities are told here instead that
            # the transport is gone.
            self._dispatch_send(SIGNAL_DISCONNECTED)

    def _start_connect_loop(self) -> None:
        """Start background connect loop to device."""
        # A task that already finished (e.g. an eager started loop that
        # reconnected within the same call) must not block a new attempt.
        if (
            self.atv is None
            and self.is_on
            and (self._task is None or self._task.done())
        ):
            self._task = self.config_entry.async_create_background_task(
                self.hass,
                self._connect_loop(),
                name=f"apple_tv connect loop {self.config_entry.title}",
                eager_start=True,
            )
        else:
            _LOGGER.debug(
                "Not starting connect loop (%s, %s)", self.atv is None, self.is_on
            )

    async def _connect_once(self, raise_missing_credentials: bool) -> None:
        """Connect to device once."""
        if conf := await self._scan():
            await self._connect(conf, raise_missing_credentials)

    async def async_first_connect(self) -> None:
        """Connect to device for the first time."""
        connect_ok = False
        try:
            await self._connect_once(raise_missing_credentials=True)
            connect_ok = True
        finally:
            if not connect_ok:
                await self.disconnect()

    async def connect_once(self, raise_missing_credentials: bool) -> None:
        """Try to connect once."""
        try:
            await self._connect_once(raise_missing_credentials)
        except exceptions.AuthenticationError:
            self.config_entry.async_start_reauth(self.hass)
            await self.disconnect()
            _LOGGER.exception(
                "Authentication failed for %s, try reconfiguring device",
                self.config_entry.data[CONF_NAME],
            )
            return
        except asyncio.CancelledError:
            pass
        except Exception:
            _LOGGER.exception("Failed to connect")

    async def _connect_loop(self) -> None:
        """Connect loop background task function."""
        _LOGGER.debug("Starting connect loop")

        # Try to find device and connect as long as the user has said that
        # we are allowed to connect and we are not already connected.
        while self.is_on and self.atv is None:
            await self.connect_once(raise_missing_credentials=False)
            if self.atv is not None:
                # Calling self.connect_once may have set self.atv
                break  # type: ignore[unreachable]
            self._connection_attempts += 1
            backoff = min(
                max(
                    BACKOFF_TIME_LOWER_LIMIT,
                    randrange(2**self._connection_attempts),
                ),
                BACKOFF_TIME_UPPER_LIMIT,
            )

            _LOGGER.debug("Reconnecting in %d seconds", backoff)
            await asyncio.sleep(backoff)

        _LOGGER.debug("Connect loop ended")
        self._task = None

    async def _scan(self) -> AppleTV | None:
        """Try to find device by scanning for it."""
        config_entry = self.config_entry
        identifiers: set[str] = set(
            config_entry.data.get(CONF_IDENTIFIERS, [config_entry.unique_id])
        )
        address: str = config_entry.data[CONF_ADDRESS]
        hass = self.hass

        # Only scan for and set up protocols that was successfully paired
        protocols = {
            Protocol(int(protocol)) for protocol in config_entry.data[CONF_CREDENTIALS]
        }

        _LOGGER.debug("Discovering device %s", config_entry.title)
        aiozc = await zeroconf.async_get_async_instance(hass)
        atvs = await scan(
            hass.loop,
            identifier=identifiers,
            protocol=protocols,
            hosts=[address],
            aiozc=aiozc,
        )
        if atvs:
            return cast(AppleTV, atvs[0])

        _LOGGER.debug(
            "Failed to find device %s with address %s",
            config_entry.title,
            address,
        )
        # We no longer multicast scan for the device since as
        # soon as async_step_zeroconf runs, it will update the
        # address and reload the config entry when the device
        # is found.
        return None

    async def _connect(self, conf: AppleTV, raise_missing_credentials: bool) -> None:
        """Connect to device."""
        config_entry = self.config_entry
        credentials: dict[int, str | None] = config_entry.data[CONF_CREDENTIALS]
        name: str = config_entry.data[CONF_NAME]
        missing_protocols = []
        for protocol_int, creds in credentials.items():
            protocol = Protocol(int(protocol_int))
            if conf.get_service(protocol) is not None:
                conf.set_credentials(protocol, creds)  # type: ignore[arg-type]
            else:
                missing_protocols.append(protocol.name)

        if missing_protocols:
            missing_protocols_str = ", ".join(missing_protocols)
            if raise_missing_credentials:
                raise ConfigEntryNotReady(
                    f"Protocol(s) {missing_protocols_str} not yet found for {name},"
                    " waiting for discovery."
                )
            _LOGGER.debug(
                "Protocol(s) %s not yet found for %s, trying later",
                missing_protocols_str,
                name,
            )
            return

        _LOGGER.debug("Connecting to device %s", self.config_entry.data[CONF_NAME])
        session = async_get_clientsession(self.hass)
        atv = await connect(conf, self.hass.loop, session=session)
        self.atv = atv
        self.atv.listener = self
        # A connection made while the device is asleep must be re-established
        # when it wakes up, as playback updates might not be resumed otherwise.
        # Devices without power state support are never considered asleep.
        try:
            self._saw_standby = atv.power.power_state is PowerState.Off
        except exceptions.NotSupportedError:
            self._saw_standby = False

        self._dispatch_send(SIGNAL_CONNECTED, self.atv)
        self._address_updated(str(conf.address))

        self._async_setup_device_registry()

        self._connection_attempts = 0
        if self._connection_was_lost:
            _LOGGER.warning(
                'Connection was re-established to device "%s"',
                self.config_entry.data[CONF_NAME],
            )
            self._connection_was_lost = False

    @callback
    def _async_setup_device_registry(self) -> None:
        assert self.config_entry.unique_id is not None
        name: str = self.config_entry.data[CONF_NAME]
        device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, self.config_entry.unique_id)},
            manufacturer="Apple",
            name=name,
            suggested_area=name.removesuffix(f" {DEFAULT_NAME_TV}").removesuffix(
                f" {DEFAULT_NAME_HP}"
            ),
        )

        if self.atv:
            dev_info = self.atv.device_info

            device_info.model = (
                dev_info.raw_model
                if dev_info.model is DeviceModel.Unknown and dev_info.raw_model
                else model_str(dev_info.model)
            )
            device_info.sw_version = dev_info.version

            if dev_info.mac:
                device_info.connections = {(dr.CONNECTION_NETWORK_MAC, dev_info.mac)}

        device_registry = dr.async_get(self.hass)
        device_registry.async_get_or_create_from_info(
            config_entry_id=self.config_entry.entry_id, device_info=device_info
        )

    @property
    def is_connecting(self) -> bool:
        """Return true if connection is in progress."""
        return self._task is not None and not self._task.done()

    def _address_updated(self, address: str) -> None:
        """Update cached address in config entry."""
        _LOGGER.debug("Changing address to %s", address)
        self.hass.config_entries.async_update_entry(
            self.config_entry, data={**self.config_entry.data, CONF_ADDRESS: address}
        )

    def _dispatch_send(self, signal: str, *args: Any) -> None:
        """Dispatch a signal to all entities managed by this manager."""
        async_dispatcher_send(
            self.hass, f"{signal}_{self.config_entry.unique_id}", *args
        )
