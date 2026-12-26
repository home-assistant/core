"""Tessie integration."""

import asyncio
from collections.abc import Callable
from datetime import datetime
import logging
import time
from typing import TYPE_CHECKING, Any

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
from tesla_fleet_api.tessie import Tessie, TessieStream, Vehicle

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
TELEMETRY_CONFIG_TIMEOUT = 10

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
        if isinstance(err, InvalidToken):
            entry.async_start_reauth(hass)
        else:
            _LOGGER.error("Tessie telemetry stream stopped: %s", err)

    stream = TessieStream(
        session,
        api_key,
        on_auth_error=_handle_stream_error,
    )

    active_vehicles = [
        (vehicle, vehicle["vin"], tessie.vehicles.create(vehicle["vin"]))
        for vehicle in state_of_all_vehicles["results"]
        if vehicle["last_state"] is not None
    ]

    async def _async_fetch_streamed_fields(
        vehicle_api: Vehicle, vin: str
    ) -> frozenset[str]:
        try:
            async with asyncio.timeout(TELEMETRY_CONFIG_TIMEOUT):
                telemetry_config = await vehicle_api.get_fleet_telemetry_config()
        except (TeslaFleetError, ClientError, TimeoutError, ValueError) as err:
            _LOGGER.warning(
                "Could not fetch Fleet Telemetry config for %s; using polling: %s",
                vin,
                err,
            )
            return frozenset()
        if (
            isinstance(telemetry_config, dict)
            and telemetry_config.get("synced")
            and telemetry_config.get("key_paired") is not False
            and isinstance(config := telemetry_config.get("config"), dict)
            and isinstance(fields := config.get("fields"), dict)
            and (supported := frozenset(fields) & SUPPORTED_STREAM_FIELDS)
        ):
            return supported
        return frozenset()

    all_streamed_fields = await asyncio.gather(
        *(
            _async_fetch_streamed_fields(vehicle_api, vin)
            for _, vin, vehicle_api in active_vehicles
        )
    )

    vehicles: list[TessieVehicleData] = []
    for (vehicle, vin, vehicle_api), streamed_fields in zip(
        active_vehicles, all_streamed_fields, strict=True
    ):
        stream_vehicle = stream.get_vehicle(vin) if streamed_fields else None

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


class _VehicleStreamRehydrator:
    """Refresh /state when a vehicle's stream connects and log prolonged outages."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TessieConfigEntry,
        vehicle: TessieVehicleData,
    ) -> None:
        """Initialize the vehicle stream rehydrator."""
        if TYPE_CHECKING:
            assert vehicle.stream_vehicle is not None
        self._hass = hass
        self._entry = entry
        self._vehicle = vehicle
        self._stream_vehicle = vehicle.stream_vehicle
        self._vehicle_name = vehicle.device.name or vehicle.vin
        self._rehydrate_task: asyncio.Task[None] | None = None
        self._retry_unsub: CALLBACK_TYPE | None = None
        self._disconnect_timer_unsub: CALLBACK_TYPE | None = None
        self._pending_connected_at: float | None = None
        self._unavailable_logged = False
        self._unloaded = False

        entry.async_on_unload(
            self._stream_vehicle.listen_connection(self._on_connection)
        )
        entry.async_on_unload(self._cancel_on_unload)
        if not self._stream_vehicle.connected:
            self._schedule_disconnect_log()

    def _clear_retry(self) -> None:
        self._vehicle.on_live_update = None
        if self._retry_unsub is not None:
            self._retry_unsub()
            self._retry_unsub = None

    def _cancel_disconnect_timer(self) -> None:
        if self._disconnect_timer_unsub is not None:
            self._disconnect_timer_unsub()
            self._disconnect_timer_unsub = None

    @callback
    def _on_disconnect_timeout(self, _now: datetime) -> None:
        self._disconnect_timer_unsub = None
        if self._hass.is_stopping:
            return
        self._unavailable_logged = True
        _LOGGER.info(
            "Tessie telemetry stream for %s is unavailable",
            self._vehicle_name,
        )

    def _schedule_disconnect_log(self) -> None:
        if (
            self._disconnect_timer_unsub is None
            and not self._unavailable_logged
            and not self._hass.is_stopping
        ):
            self._disconnect_timer_unsub = async_call_later(
                self._hass,
                STREAM_DISCONNECT_GRACE_PERIOD,
                self._on_disconnect_timeout,
            )

    def _notify(
        self,
        pending: set[Callable[[dict[str, Any], float], bool]],
        connected_at: float,
        data: dict[str, Any] | None = None,
    ) -> bool:
        snapshot = self._vehicle.data_coordinator.data if data is None else data
        for listener in list(pending):
            if listener not in self._vehicle.rehydrate_listeners or listener(
                snapshot, connected_at
            ):
                pending.discard(listener)
        return not pending

    def _register_retry(
        self,
        pending: set[Callable[[dict[str, Any], float], bool]],
        connected_at: float,
    ) -> None:
        coordinator = self._vehicle.data_coordinator

        @callback
        def _on_coordinator_update() -> None:
            if coordinator.last_update_success and self._notify(pending, connected_at):
                self._clear_retry()

        @callback
        def _on_retry_finished() -> None:
            # Consecutive failures don't notify coordinator listeners.
            if (
                not coordinator.last_update_success
                and self._vehicle.on_live_update is _on_live_update
            ):
                _on_live_update()

        @callback
        def _on_live_update() -> None:
            if coordinator.async_on_refresh_finished(_on_retry_finished):
                return
            if self._notify(pending, connected_at, {}):
                self._clear_retry()

        self._vehicle.on_live_update = _on_live_update
        self._retry_unsub = coordinator.async_add_listener(_on_coordinator_update)

    async def _async_rehydrate_loop(self) -> None:
        while self._pending_connected_at is not None and not self._unloaded:
            connected_at = self._pending_connected_at
            self._pending_connected_at = None
            if not self._vehicle.rehydrate_listeners:
                return
            await self._vehicle.data_coordinator.async_refresh()
            if self._unloaded or not self._stream_vehicle.connected:
                return
            if self._pending_connected_at is not None:
                continue
            pending = set(self._vehicle.rehydrate_listeners)
            if not pending:
                return
            data = (
                self._vehicle.data_coordinator.data
                if self._vehicle.data_coordinator.last_update_success
                else {}
            )
            if self._notify(pending, connected_at, data):
                return
            self._register_retry(pending, connected_at)
            return

    def _cancel_on_unload(self) -> None:
        self._unloaded = True
        self._pending_connected_at = None
        self._clear_retry()
        self._cancel_disconnect_timer()
        if self._rehydrate_task is not None and not self._rehydrate_task.done():
            self._rehydrate_task.cancel()
        self._rehydrate_task = None

    @callback
    def _on_connection(self, connected: bool) -> None:
        self._clear_retry()
        if not connected:
            self._pending_connected_at = None
            self._schedule_disconnect_log()
            return

        self._cancel_disconnect_timer()
        if self._unavailable_logged:
            self._unavailable_logged = False
            _LOGGER.info(
                "Tessie telemetry stream for %s is back online",
                self._vehicle_name,
            )
        self._pending_connected_at = time.monotonic()
        if self._rehydrate_task is None or self._rehydrate_task.done():
            self._rehydrate_task = self._entry.async_create_background_task(
                self._hass,
                self._async_rehydrate_loop(),
                f"tessie_rehydrate_{self._vehicle.vin}",
            )


def _register_vehicle_rehydration(
    hass: HomeAssistant,
    entry: TessieConfigEntry,
    vehicle: TessieVehicleData,
) -> None:
    """Refresh /state when a vehicle's stream connects and log prolonged outages."""
    if vehicle.stream_vehicle is None:
        return
    _VehicleStreamRehydrator(hass, entry, vehicle)


async def async_unload_entry(hass: HomeAssistant, entry: TessieConfigEntry) -> None:
    """Unload Tessie Config."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
