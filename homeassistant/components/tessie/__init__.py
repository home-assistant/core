"""Tessie integration."""

import asyncio
from datetime import datetime
import logging
import time

from aiohttp import ClientError
from tesla_fleet_api.const import Scope
from tesla_fleet_api.exceptions import (
    Forbidden,
    GatewayTimeout,
    InvalidResponse,
    InvalidToken,
    MissingToken,
    RateLimited,
    ServiceUnavailable,
    SubscriptionRequired,
    TeslaFleetError,
)
from tesla_fleet_api.tessie import Tessie, TessieStream

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ACCESS_TOKEN, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, MODELS, STREAM_DISCONNECT_GRACE_PERIOD
from .coordinator import (
    TessieEnergyHistoryCoordinator,
    TessieEnergySiteInfoCoordinator,
    TessieEnergySiteLiveCoordinator,
    TessieStateUpdateCoordinator,
)
from .models import TessieData, TessieEnergyData, TessieVehicleData

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.DEVICE_TRACKER,
    Platform.LOCK,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.UPDATE,
]

_LOGGER = logging.getLogger(__name__)

SUPPORTED_STREAM_FIELDS: frozenset[str] = frozenset({"Locked", "ChargePortLatch"})

type TessieConfigEntry = ConfigEntry[TessieData]

RETRY_EXCEPTIONS = (
    InvalidResponse,
    RateLimited,
    ServiceUnavailable,
    GatewayTimeout,
)


async def async_setup_entry(hass: HomeAssistant, entry: TessieConfigEntry) -> None:
    """Set up Tessie config."""
    api_key = entry.data[CONF_ACCESS_TOKEN]
    session = async_get_clientsession(hass)
    tessie = Tessie(session, api_key)

    try:
        state_of_all_vehicles = await tessie.list_vehicles(only_active=True)
    except (InvalidToken, MissingToken) as e:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed",
        ) from e
    except RETRY_EXCEPTIONS as e:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from e
    except TeslaFleetError as e:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from e
    except ClientError as e:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from e

    def _handle_stream_error(err: TeslaFleetError) -> None:
        if isinstance(err, (InvalidToken, Forbidden)):
            entry.async_start_reauth(hass)
        else:
            _LOGGER.error("Tessie telemetry stream stopped: %s", err)

    stream = TessieStream(
        session,
        api_key,
        on_auth_error=_handle_stream_error,
    )

    vehicles: list[TessieVehicleData] = []
    for vehicle in state_of_all_vehicles["results"]:
        if vehicle["last_state"] is None:
            continue

        vin = vehicle["vin"]
        vehicle_api = tessie.vehicles.create(vin)

        streamed_fields: frozenset[str] = frozenset()
        stream_vehicle = None
        try:
            telemetry_config = await vehicle_api.get_fleet_telemetry_config()
        except (TeslaFleetError, ClientError, TimeoutError) as err:
            _LOGGER.debug(
                "Could not fetch Fleet Telemetry config for %s; using polling: %s",
                vin,
                err,
            )
        else:
            if (
                isinstance(telemetry_config, dict)
                and telemetry_config.get("synced")
                and isinstance(config := telemetry_config.get("config"), dict)
                and isinstance(fields := config.get("fields"), dict)
                and (supported := frozenset(fields) & SUPPORTED_STREAM_FIELDS)
            ):
                streamed_fields = supported
                stream_vehicle = stream.get_vehicle(vin)

        vehicles.append(
            TessieVehicleData(
                api=vehicle_api,
                vin=vin,
                data_coordinator=TessieStateUpdateCoordinator(
                    hass,
                    entry,
                    api=vehicle_api,
                    api_key=api_key,
                    vin=vin,
                    data=vehicle["last_state"],
                ),
                device=DeviceInfo(
                    identifiers={(DOMAIN, vin)},
                    manufacturer="Tesla",
                    configuration_url="https://my.tessie.com/",
                    name=vehicle["last_state"]["display_name"],
                    model=MODELS.get(
                        vehicle["last_state"]["vehicle_config"]["car_type"],
                        vehicle["last_state"]["vehicle_config"]["car_type"],
                    ),
                    sw_version=vehicle["last_state"]["vehicle_state"][
                        "car_version"
                    ].split(" ")[0],
                    hw_version=vehicle["last_state"]["vehicle_config"]["driver_assist"],
                    serial_number=vin,
                ),
                stream_vehicle=stream_vehicle,
                streamed_fields=streamed_fields,
            )
        )

    # Energy Sites
    energysites: list[TessieEnergyData] = []

    try:
        scopes = await tessie.scopes()
    except (TeslaFleetError, ClientError) as e:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from e

    if Scope.ENERGY_DEVICE_DATA in scopes:
        try:
            products = (await tessie.products())["response"]
        except (TeslaFleetError, ClientError) as e:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from e

        for product in products:
            if "energy_site_id" in product:
                site_id = product["energy_site_id"]
                if not (
                    product["components"]["battery"]
                    or product["components"]["solar"]
                    or "wall_connectors" in product["components"]
                ):
                    _LOGGER.debug(
                        "Skipping Energy Site %s as it has no components",
                        site_id,
                    )
                    continue

                api = tessie.energySites.create(site_id)

                try:
                    live_status = (await api.live_status())["response"]
                except (InvalidToken, Forbidden, SubscriptionRequired) as e:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN,
                        translation_key="auth_failed",
                    ) from e
                except TeslaFleetError as e:
                    raise ConfigEntryNotReady(
                        translation_domain=DOMAIN,
                        translation_key="cannot_connect",
                    ) from e
                except ClientError as e:
                    raise ConfigEntryNotReady(
                        translation_domain=DOMAIN,
                        translation_key="cannot_connect",
                    ) from e

                powerwall = (
                    product["components"]["battery"] or product["components"]["solar"]
                )

                energysites.append(
                    TessieEnergyData(
                        api=api,
                        id=site_id,
                        live_coordinator=(
                            TessieEnergySiteLiveCoordinator(
                                hass, entry, api, live_status
                            )
                            if isinstance(live_status, dict)
                            else None
                        ),
                        info_coordinator=TessieEnergySiteInfoCoordinator(
                            hass, entry, api
                        ),
                        history_coordinator=(
                            TessieEnergyHistoryCoordinator(hass, entry, api)
                            if powerwall
                            else None
                        ),
                        device=DeviceInfo(
                            identifiers={(DOMAIN, str(site_id))},
                            manufacturer="Tesla",
                            name=product.get("site_name", "Energy Site"),
                        ),
                    )
                )

        # Populate coordinator data before forwarding to platforms
        await asyncio.gather(
            *(
                energysite.live_coordinator.async_config_entry_first_refresh()
                for energysite in energysites
                if energysite.live_coordinator is not None
            ),
            *(
                energysite.info_coordinator.async_config_entry_first_refresh()
                for energysite in energysites
            ),
            *(
                energysite.history_coordinator.async_config_entry_first_refresh()
                for energysite in energysites
                if energysite.history_coordinator is not None
            ),
        )

    active_stream = stream if stream.vehicles else None
    entry.runtime_data = TessieData(vehicles, energysites, stream=active_stream)

    # Register energy site devices before forwarding to platforms so wall
    # connector entities can resolve their via_device parent at construction.
    device_registry = dr.async_get(hass)
    for energysite in energysites:
        device_registry.async_get_or_create_from_info(
            config_entry_id=entry.entry_id, device_info=energysite.device
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if active_stream is not None:

        async def _async_close_stream(_event: Event) -> None:
            await active_stream.async_close()

        for vehicle in vehicles:
            _register_vehicle_rehydration(hass, entry, vehicle)

        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_close_stream)
        )
        entry.async_on_unload(active_stream.async_close)
        active_stream.start()


def _register_vehicle_rehydration(
    hass: HomeAssistant,
    entry: TessieConfigEntry,
    vehicle: TessieVehicleData,
) -> None:
    """Refresh /state when a vehicle's stream connects and log prolonged outages."""
    if vehicle.stream_vehicle is None:
        return
    stream_vehicle = vehicle.stream_vehicle
    vehicle_name = vehicle.device.name or vehicle.vin
    rehydrate_task: asyncio.Task[None] | None = None
    retry_unsub: CALLBACK_TYPE | None = None
    disconnect_timer_unsub: CALLBACK_TYPE | None = None
    pending_connected_at: float | None = None
    unavailable_logged = False
    unloaded = False

    def _clear_retry() -> None:
        nonlocal retry_unsub
        if retry_unsub is not None:
            retry_unsub()
            retry_unsub = None

    def _cancel_disconnect_timer() -> None:
        nonlocal disconnect_timer_unsub
        if disconnect_timer_unsub is not None:
            disconnect_timer_unsub()
            disconnect_timer_unsub = None

    @callback
    def _on_disconnect_timeout(_now: datetime) -> None:
        nonlocal disconnect_timer_unsub, unavailable_logged
        disconnect_timer_unsub = None
        unavailable_logged = True
        _LOGGER.warning(
            "Tessie telemetry stream for %s is unavailable",
            vehicle_name,
        )

    def _schedule_disconnect_log() -> None:
        nonlocal disconnect_timer_unsub
        if disconnect_timer_unsub is None and not unavailable_logged:
            disconnect_timer_unsub = async_call_later(
                hass,
                STREAM_DISCONNECT_GRACE_PERIOD,
                _on_disconnect_timeout,
            )

    def _notify(connected_at: float) -> bool:
        data = vehicle.data_coordinator.data
        results = [
            listener(data, connected_at)
            for listener in list(vehicle.rehydrate_listeners)
        ]
        return all(results)

    def _register_retry(connected_at: float) -> None:
        nonlocal retry_unsub

        @callback
        def _on_coordinator_update() -> None:
            if vehicle.data_coordinator.last_update_success and _notify(connected_at):
                _clear_retry()

        retry_unsub = vehicle.data_coordinator.async_add_listener(
            _on_coordinator_update
        )

    async def _async_rehydrate_loop() -> None:
        nonlocal pending_connected_at
        while pending_connected_at is not None and not unloaded:
            connected_at = pending_connected_at
            pending_connected_at = None
            await vehicle.data_coordinator.async_refresh()
            if unloaded or not stream_vehicle.connected:
                return
            if pending_connected_at is not None:
                continue
            if vehicle.data_coordinator.last_update_success and _notify(connected_at):
                return
            _register_retry(connected_at)
            return

    def _cancel_on_unload() -> None:
        nonlocal pending_connected_at, rehydrate_task, unloaded
        unloaded = True
        pending_connected_at = None
        _clear_retry()
        _cancel_disconnect_timer()
        if rehydrate_task is not None and not rehydrate_task.done():
            rehydrate_task.cancel()
        rehydrate_task = None

    @callback
    def _on_connection(connected: bool) -> None:
        nonlocal pending_connected_at, rehydrate_task, unavailable_logged
        _clear_retry()
        if not connected:
            pending_connected_at = None
            _schedule_disconnect_log()
            return

        _cancel_disconnect_timer()
        if unavailable_logged:
            unavailable_logged = False
            _LOGGER.info(
                "Tessie telemetry stream for %s is back online",
                vehicle_name,
            )
        pending_connected_at = time.monotonic()
        if rehydrate_task is None or rehydrate_task.done():
            rehydrate_task = entry.async_create_background_task(
                hass,
                _async_rehydrate_loop(),
                f"tessie_rehydrate_{vehicle.vin}",
            )

    entry.async_on_unload(stream_vehicle.listen_connection(_on_connection))
    entry.async_on_unload(_cancel_on_unload)
    if not stream_vehicle.connected:
        _schedule_disconnect_log()


async def async_unload_entry(hass: HomeAssistant, entry: TessieConfigEntry) -> None:
    """Unload Tessie Config."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
