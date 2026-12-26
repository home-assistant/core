"""Shared pizone discovery service for iZone.

Started on first use (entry setup, Search, HomeKit, manual host) rather than
from ``async_setup``, and shared by every entry and flow. pizone's
``create_discovery`` binds UDP port 7005 but never broadcasts on its own, so
this module scans once at start and then every few minutes to find new bridges.

It stops once nothing needs it: unloading an entry checks straight away, and a
short idle timer covers searches and setups that end without loading an entry.
Start and stop hold the same lock, so neither can run while the other is
half done.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
import logging

import pizone

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, async_noop, callback
from homeassistant.helpers import aiohttp_client, discovery_flow
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util.hass_dict import HassKey

from .const import DISCOVERY_IDLE_SECONDS, DISCOVERY_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class DiscoveryRuntime:
    """HA-owned handles for a running pizone discovery service."""

    service: pizone.DiscoveryService
    unsub_scan: Callable[[], None]
    unsub_stop: Callable[[], None]
    cancel_idle_stop: Callable[[], None] | None = None


@dataclass(slots=True)
class DiscoveryState:
    """Shared discovery slot stored in ``hass.data``.

    ``runtime`` is set while the service is running. ``lock`` is held by start
    and stop for their whole run.
    """

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    runtime: DiscoveryRuntime | None = None


DATA_DISCOVERY_SERVICE: HassKey[DiscoveryState] = HassKey("izone_discovery")


@callback
def async_note_integration_discovery(
    hass: HomeAssistant, endpoint: pizone.ControllerEndpoint
) -> None:
    """Start a config flow when discovery reports an unclaimed endpoint."""
    discovery_flow.async_create_flow(
        hass,
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": endpoint.uid,
        },
        data={CONF_HOST: endpoint.host},
    )


@callback
def async_schedule_idle_stop(hass: HomeAssistant) -> None:
    """Schedule a delayed shutdown check for the shared discovery service."""
    state = hass.data.get(DATA_DISCOVERY_SERVICE)
    if state is None or state.runtime is None:
        return

    runtime = state.runtime
    if runtime.cancel_idle_stop is not None:
        runtime.cancel_idle_stop()

    def _fire_idle_stop() -> None:
        runtime.cancel_idle_stop = None
        hass.async_create_task(async_maybe_stop_discovery(hass))

    runtime.cancel_idle_stop = hass.loop.call_later(
        DISCOVERY_IDLE_SECONDS, _fire_idle_stop
    ).cancel


async def async_ensure_discovery(hass: HomeAssistant) -> pizone.DiscoveryService:
    """Start the shared discovery service if it isn't running, and return it.

    Raises:
        OSError: Discovery UDP socket could not be bound.
        RuntimeError: A process-global discovery service already exists outside
            this Home Assistant instance's tracking.
    """
    if (state := hass.data.get(DATA_DISCOVERY_SERVICE)) is None:
        state = hass.data[DATA_DISCOVERY_SERVICE] = DiscoveryState()
    async with state.lock:
        if state.runtime is not None:
            return state.runtime.service

        _LOGGER.debug("Starting iZone discovery service")

        @callback
        def _on_endpoint_discovered(
            endpoint: pizone.ControllerEndpoint,
        ) -> None:
            async_note_integration_discovery(hass, endpoint)
            async_schedule_idle_stop(hass)

        service = await pizone.create_discovery(
            on_endpoint_discovered=_on_endpoint_discovered,
            session=aiohttp_client.async_get_clientsession(hass),
        )

        async def _async_scan(_now: datetime | None = None) -> None:
            try:
                await service.scan()
            except ConnectionError:
                _LOGGER.debug("iZone discovery scan skipped; transport not ready")

        unsub_scan = async_track_time_interval(
            hass, _async_scan, DISCOVERY_SCAN_INTERVAL, cancel_on_shutdown=True
        )

        async def _async_stop_on_shutdown(_event: Event) -> None:
            # listen_once removes itself before this runs; avoid a second unsub.
            runtime.unsub_stop = async_noop
            await async_stop_discovery(hass)

        runtime = DiscoveryRuntime(
            service=service,
            unsub_scan=unsub_scan,
            unsub_stop=hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STOP, _async_stop_on_shutdown
            ),
        )
        state.runtime = runtime

        await _async_scan()
        async_schedule_idle_stop(hass)
        return service


async def async_search(hass: HomeAssistant) -> None:
    """Search the LAN, offering verified controllers and logging the rest.

    Returns once every reply has been checked.

    Raises:
        OSError: Discovery UDP socket could not be bound.
    """
    service = await async_ensure_discovery(hass)
    for unverified in (await service.discover_all()).unverified:
        _LOGGER.warning("Search found a controller that can't be added: %s", unverified)


async def async_discover_endpoint(
    hass: HomeAssistant, uid: str
) -> pizone.ControllerEndpoint | None:
    """Resolve one endpoint by UID for confirm / targeted HomeKit lookup.

    Starts shared discovery if needed. Uses cache when the UID is already known.

    Raises:
        OSError: Discovery UDP socket could not be bound.
    """
    service = await async_ensure_discovery(hass)
    return await service.discover_by_uid(uid)


async def async_discover_by_host(
    hass: HomeAssistant, host: str
) -> pizone.ControllerEndpoint:
    """HTTP-probe a controller at *host* for config-flow validation.

    Starts shared discovery if needed.

    Raises:
        OSError: Discovery UDP socket could not be bound.
        UnpairedBridgeError: Probed UID is the unpaired placeholder.
        EndpointVerifyError: No address answers as an iZone controller.
    """
    service = await async_ensure_discovery(hass)
    return await service.discover_by_host(host)


async def async_maybe_stop_discovery(hass: HomeAssistant) -> None:
    """Stop discovery when nothing needs it.

    A loaded entry keeps it running without a timer; unloading the entry checks
    again. Setup in progress or in retry, or an open config flow, keeps it
    running and checks again after an idle delay.
    """
    if (state := hass.data.get(DATA_DISCOVERY_SERVICE)) is None:
        return

    async with state.lock:
        if state.runtime is None or hass.config_entries.async_loaded_entries(DOMAIN):
            return

        if any(
            entry.state
            in (
                config_entries.ConfigEntryState.SETUP_IN_PROGRESS,
                config_entries.ConfigEntryState.SETUP_RETRY,
            )
            for entry in hass.config_entries.async_entries(DOMAIN)
        ) or any(
            flow["context"].get("source") != config_entries.SOURCE_IGNORE
            for flow in hass.config_entries.flow.async_progress_by_handler(
                DOMAIN, include_uninitialized=True
            )
        ):
            async_schedule_idle_stop(hass)
            return

        await _async_close(state)


async def async_stop_discovery(hass: HomeAssistant) -> None:
    """Stop the shared discovery service whatever is using it."""
    if (state := hass.data.get(DATA_DISCOVERY_SERVICE)) is None:
        return

    async with state.lock:
        await _async_close(state)


async def _async_close(state: DiscoveryState) -> None:
    """Close the running service; the caller holds ``state.lock``."""
    if (runtime := state.runtime) is None:
        return
    state.runtime = None

    if runtime.cancel_idle_stop is not None:
        runtime.cancel_idle_stop()
    runtime.unsub_scan()
    runtime.unsub_stop()
    await runtime.service.close()
    _LOGGER.debug("Stopped iZone discovery service")
