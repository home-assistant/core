"""Samsung TV DMR/UPnP device handling."""

from collections.abc import Callable, Sequence

import aiohttp
from async_upnp_client.aiohttp import AiohttpNotifyServer, AiohttpSessionRequester
from async_upnp_client.client import UpnpService, UpnpStateVariable
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.exceptions import (
    UpnpActionResponseError,
    UpnpCommunicationError,
    UpnpConnectionError,
    UpnpError,
    UpnpResponseError,
    UpnpXmlContentError,
)
from async_upnp_client.profiles.dlna import DmrDevice
from async_upnp_client.utils import async_get_local_ip

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN, LOGGER, UPNP_SVC_RENDERING_CONTROL


async def async_probe_rendering_control_location(
    hass: HomeAssistant, host: str
) -> str | None:
    """Return the renderer location of a Tizen TV, without SSDP.

    SSDP doesn't cross subnets/VLANs, but Tizen TVs serve their
    renderer description on a fixed URL, so try it directly.
    """
    location = f"http://{host}:9197/dmr"
    try:
        async with async_get_clientsession(hass).get(
            location, timeout=aiohttp.ClientTimeout(total=5)
        ) as resp:
            description = await resp.text()
    except aiohttp.ClientError, TimeoutError:
        LOGGER.debug("No renderer description at %s", location)
        return None
    if resp.status == 200 and UPNP_SVC_RENDERING_CONTROL in description:
        return location
    return None


class SamsungTVDmrDevice:
    """Wrapper for the UPnP/DMR device lifecycle."""

    def __init__(
        self,
        hass: HomeAssistant,
        ssdp_rendering_control_location: str,
        host: str,
        on_event_callback: Callable[[], None],
    ) -> None:
        """Initialize the DMR device wrapper."""
        self._hass = hass
        self._ssdp_rendering_control_location = ssdp_rendering_control_location
        self._host = host
        self._on_event_callback = on_event_callback
        self._dmr_device: DmrDevice | None = None
        self._upnp_server: AiohttpNotifyServer | None = None
        self._resubscribe_failed = False

    @property
    def volume_level(self) -> float | None:
        """Current volume level from the DMR device."""
        if self._dmr_device is None:
            return None
        return self._dmr_device.volume_level

    @property
    def is_volume_muted(self) -> bool | None:
        """Whether volume is muted, from the DMR device."""
        if self._dmr_device is None:
            return None
        return self._dmr_device.is_volume_muted

    async def async_ensure_subscribed(self) -> None:
        """Create the DMR device if needed, else re-subscribe if subscription was lost."""
        if (dmr_device := self._dmr_device) is None:
            await self._async_startup()
            return
        if dmr_device.is_subscribed:
            return
        try:
            await dmr_device.async_subscribe_services(auto_resubscribe=True)
        except UpnpCommunicationError as err:
            # Re-subscription is retried on every update, so only warn about the
            # first failure, and log the recovery at info level.
            if self._resubscribe_failed:
                LOGGER.debug("Device rejected re-subscription: %r", err, exc_info=True)
                return
            self._resubscribe_failed = True
            LOGGER.warning(
                "Device rejected re-subscription to DMR events on %s, "
                "will keep retrying: %r",
                self._host,
                err,
            )
            return
        if self._resubscribe_failed:
            self._resubscribe_failed = False
            LOGGER.info("Device re-subscribed to DMR events on %s", self._host)

    async def _async_startup(self) -> None:
        """Create the UPnP device, start the notify server and subscribe to events."""
        session = async_get_clientsession(self._hass)
        upnp_requester = AiohttpSessionRequester(session)
        # Samsung TVs send invalid values, e.g. PlaybackStorageMedium "NETWORK,NONE"
        upnp_factory = UpnpFactory(upnp_requester, non_strict=True)
        try:
            upnp_device = await upnp_factory.async_create_device(
                self._ssdp_rendering_control_location
            )
        except (UpnpConnectionError, UpnpResponseError, UpnpXmlContentError) as err:
            LOGGER.debug("Unable to create Upnp DMR device: %r", err, exc_info=True)
            return
        _, event_ip = await async_get_local_ip(
            self._ssdp_rendering_control_location, self._hass.loop
        )
        source = (event_ip or "0.0.0.0", 0)
        self._upnp_server = AiohttpNotifyServer(
            requester=upnp_requester,
            source=source,
            callback_url=None,
            loop=self._hass.loop,
        )
        await self._upnp_server.async_start_server()
        self._dmr_device = DmrDevice(upnp_device, self._upnp_server.event_handler)
        try:
            self._dmr_device.on_event = self._on_upnp_event
            await self._dmr_device.async_subscribe_services(auto_resubscribe=True)
        except UpnpResponseError as err:
            # Rejected subscription is OK, the variables are polled instead
            LOGGER.debug("Device rejected subscription: %r", err)
        except UpnpError as err:
            # Don't leave the device half-constructed
            self._dmr_device.on_event = None
            self._dmr_device = None
            await self._upnp_server.async_stop_server()
            self._upnp_server = None
            LOGGER.debug("Error while subscribing during device connect: %r", err)
            raise

    async def async_unsubscribe(self) -> None:
        """Unsubscribe from DMR events, keeping the device for a later re-subscribe."""
        # The TV is off; log the next re-subscription failure again.
        self._resubscribe_failed = False
        if self._dmr_device is not None and self._dmr_device.is_subscribed:
            await self._dmr_device.async_unsubscribe_services()

    async def async_shutdown(self) -> None:
        """Shut down the DMR device and stop the UPnP server."""
        if (dmr_device := self._dmr_device) is not None:
            self._dmr_device = None
            dmr_device.on_event = None
            await dmr_device.async_unsubscribe_services()
        if (upnp_server := self._upnp_server) is not None:
            self._upnp_server = None
            await upnp_server.async_stop_server()

    async def async_set_volume_level(self, volume: float) -> None:
        """Set volume level via DMR."""
        if self._dmr_device is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="upnp_not_available",
                translation_placeholders={"host": self._host},
            )
        try:
            await self._dmr_device.async_set_volume_level(volume)
        except UpnpActionResponseError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="error_set_volume",
                translation_placeholders={
                    "error": repr(err),
                    "host": self._host,
                },
            ) from err

    @callback
    def _on_upnp_event(
        self,
        service: UpnpService,
        state_variables: Sequence[UpnpStateVariable],
    ) -> None:
        """State variable(s) changed, notify entity."""
        self._on_event_callback()
