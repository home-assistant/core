"""Roborock Coordinator."""

from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any, override

from propcache.api import cached_property
from roborock import B01Props
from roborock.data import HomeDataScene
from roborock.devices.device import RoborockDevice
from roborock.devices.traits.a01 import DyadApi, ZeoApi
from roborock.devices.traits.b01 import Q7PropertiesApi, Q10PropertiesApi
from roborock.devices.traits.v1 import PropertiesApi
from roborock.exceptions import RoborockDeviceBusy, RoborockException
from roborock.roborock_message import (
    RoborockB01Props,
    RoborockDyadDataProtocol,
    RoborockZeoProtocol,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util, slugify

from .const import (
    A01_UPDATE_INTERVAL,
    DOMAIN,
    IMAGE_CACHE_INTERVAL,
    Q10_UPDATE_INTERVAL,
    V1_CLOUD_IN_CLEANING_INTERVAL,
    V1_CLOUD_NOT_CLEANING_INTERVAL,
    V1_LOCAL_IN_CLEANING_INTERVAL,
    V1_LOCAL_NOT_CLEANING_INTERVAL,
)
from .models import DeviceState, get_device_info

SCAN_INTERVAL = timedelta(seconds=30)

# Roborock devices have a known issue where they go offline for a short period
# around 3AM local time for ~1 minute and reset both the local connection
# and MQTT connection. To avoid log spam, we will avoid reporting failures refreshing
# data until this duration has passed.
MIN_UNAVAILABLE_DURATION = timedelta(minutes=2)

_LOGGER = logging.getLogger(__name__)


class RoborockCoordinators:
    """Roborock coordinators type."""

    def __init__(
        self,
    ) -> None:
        """Initialize."""
        self._coordinators: dict[
            str,
            RoborockDataUpdateCoordinator
            | RoborockDataUpdateCoordinatorA01
            | RoborockB01Q7UpdateCoordinator
            | RoborockB01Q10UpdateCoordinator,
        ] = {}

    def add(
        self,
        coordinator: RoborockDataUpdateCoordinator
        | RoborockDataUpdateCoordinatorA01
        | RoborockB01Q7UpdateCoordinator
        | RoborockB01Q10UpdateCoordinator,
    ) -> None:
        """Add a coordinator."""
        self._coordinators[coordinator.duid] = coordinator

    def __contains__(self, duid: str) -> bool:
        """Check if a coordinator exists by DUID."""
        return duid in self._coordinators

    def keys(self) -> list[str]:
        """Return DUIDs of all registered coordinators."""
        return list(self._coordinators.keys())

    def values(
        self,
    ) -> list[
        RoborockDataUpdateCoordinator
        | RoborockDataUpdateCoordinatorA01
        | RoborockB01Q7UpdateCoordinator
        | RoborockB01Q10UpdateCoordinator
    ]:
        """Return all coordinators."""
        return self.v1 + self.a01 + self.b01_q7 + self.b01_q10

    @property
    def v1(self) -> list[RoborockDataUpdateCoordinator]:
        """Return V1 coordinators."""
        return [
            coord
            for coord in self._coordinators.values()
            if isinstance(coord, RoborockDataUpdateCoordinator)
        ]

    @property
    def a01(self) -> list[RoborockDataUpdateCoordinatorA01]:
        """Return A01 coordinators."""
        return [
            coord
            for coord in self._coordinators.values()
            if isinstance(coord, RoborockDataUpdateCoordinatorA01)
        ]

    @property
    def b01_q7(self) -> list[RoborockB01Q7UpdateCoordinator]:
        """Return Q7 coordinators."""
        return [
            coord
            for coord in self._coordinators.values()
            if isinstance(coord, RoborockB01Q7UpdateCoordinator)
        ]

    @property
    def b01_q10(self) -> list[RoborockB01Q10UpdateCoordinator]:
        """Return Q10 coordinators."""
        return [
            coord
            for coord in self._coordinators.values()
            if isinstance(coord, RoborockB01Q10UpdateCoordinator)
        ]


type RoborockConfigEntry = ConfigEntry[RoborockCoordinators]


class RoborockDataUpdateCoordinator(DataUpdateCoordinator[DeviceState | None]):
    """Class to manage fetching data from the API."""

    config_entry: RoborockConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoborockConfigEntry,
        device: RoborockDevice,
        properties_api: PropertiesApi,
    ) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            # Assume we can use the local api.
            update_interval=V1_LOCAL_NOT_CLEANING_INTERVAL,
        )
        self._device = device
        self.properties_api = properties_api
        self.device_info = get_device_info(device)
        if mac := properties_api.network_info.mac:
            self.device_info.connections = {(dr.CONNECTION_NETWORK_MAC, mac)}
        # Tracks the last successful update to control when we report failure
        # to the base class. This is reset on successful data update.
        self._last_update_success_time: datetime | None = None
        self._has_connected_locally: bool = False
        self._unsubs: list[Callable[[], None]] = []
        self._setup_completed = False
        self.map_coordinator = RoborockMapUpdateCoordinator(hass, config_entry, self)

    @cached_property
    def dock_device_info(self) -> DeviceInfo:
        """Gets the device info for the dock.

        This must happen after the coordinator does the first update.
        Which will be the case when this is called.
        """
        dock_type = self.properties_api.status.dock_type
        return DeviceInfo(
            name=f"{self._device.device_info.name} Dock",
            identifiers={(DOMAIN, f"{self.duid}_dock")},
            manufacturer="Roborock",
            model=f"{self._device.product.model} Dock",
            model_id=str(dock_type.value) if dock_type is not None else "Unknown",
            sw_version=self._device.device_info.fv,
        )

    @override
    async def _async_setup(self) -> None:
        """Set up the coordinator."""
        try:
            await self.properties_api.status.refresh()
        except RoborockException as err:
            if self.properties_api.home.home_map_info is None:
                try:
                    await self.properties_api.home.discover_home()
                except RoborockException:
                    pass
                else:
                    self.map_coordinator.data = dt_util.utcnow() - IMAGE_CACHE_INTERVAL
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_data_fail",
            ) from err

        await self._verify_api()

        # This populates a cache of maps/rooms so we have the information
        # even for maps that are inactive but is a no-op if we already have
        # the information. This will cycle through all the available maps and
        # requires the device to be idle. If the device is busy cleaning, then
        # we'll retry later in the map coordinator and in the mean time we won't
        # have all map/room information.
        try:
            await self.properties_api.home.discover_home()
        except RoborockDeviceBusy:
            _LOGGER.info("Home discovery skipped while device is busy/cleaning")
        except RoborockException as err:
            _LOGGER.debug("Failed to get maps: %s", err)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="map_failure",
            ) from err
        else:
            self.map_coordinator.data = dt_util.utcnow() - IMAGE_CACHE_INTERVAL

        self._unsubs.append(
            self.properties_api.status.add_update_listener(self._handle_trait_update)
        )
        self._unsubs.append(
            self.properties_api.consumables.add_update_listener(
                self._handle_trait_update
            )
        )
        self._unsubs.append(
            self.properties_api.home.add_update_listener(self.async_update_listeners)
        )

    async def _verify_api(self) -> None:
        """Verify that the api is reachable."""
        if self._device.is_connected:
            self._has_connected_locally |= self._device.is_local_connected
            issue_id = f"cloud_api_used_{self.config_entry.entry_id}_{self.duid_slug}"
            if self._has_connected_locally:
                async_delete_issue(self.hass, DOMAIN, issue_id)
            else:
                self.update_interval = V1_CLOUD_NOT_CLEANING_INTERVAL
                async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=IssueSeverity.WARNING,
                    translation_key="cloud_api_used",
                    translation_placeholders={"device_name": self._device.name},
                    config_entry_id=self.config_entry.entry_id,
                    learn_more_url="https://www.home-assistant.io/integrations/roborock/#the-integration-tells-me-it-cannot-reach-my-vacuum-and-is-using-the-cloud-api-and-that-this-is-not-supported-or-i-am-having-any-networking-issues",
                )

    async def _update_device_prop(self) -> None:
        """Update device properties."""
        await _refresh_traits(
            [
                trait
                for trait in (
                    self.properties_api.status,
                    self.properties_api.consumables,
                    self.properties_api.clean_summary,
                    self.properties_api.dnd,
                    self.properties_api.dust_collection_mode,
                    self.properties_api.wash_towel_mode,
                    self.properties_api.smart_wash_params,
                    self.properties_api.sound_volume,
                    self.properties_api.child_lock,
                    self.properties_api.flow_led_status,
                    self.properties_api.valley_electricity_timer,
                )
                if trait is not None
            ]
        )
        _LOGGER.debug("Updated device properties")

    @override
    async def _async_update_data(self) -> DeviceState | None:
        """Update data via library."""
        if not self._setup_completed:
            await self._async_setup()
            self._setup_completed = True
        else:
            await self._verify_api()
        try:
            # Update device props and standard api information
            await self._update_device_prop()
        except UpdateFailed:
            if self._should_suppress_update_failure():
                _LOGGER.debug(
                    "Suppressing update failure until unavailable duration passed"
                )
                return self.data
            raise

        if self.properties_api.status.in_cleaning:
            if self._device.is_local_connected:
                self.update_interval = V1_LOCAL_IN_CLEANING_INTERVAL
            else:
                self.update_interval = V1_CLOUD_IN_CLEANING_INTERVAL
        elif self._device.is_local_connected:
            self.update_interval = V1_LOCAL_NOT_CLEANING_INTERVAL
        else:
            self.update_interval = V1_CLOUD_NOT_CLEANING_INTERVAL
        self._last_update_success_time = dt_util.utcnow()
        _LOGGER.debug("Data update successful %s", self._last_update_success_time)
        return self._device_state

    def _should_suppress_update_failure(self) -> bool:
        """Determine if we should suppress update failure reporting.

        We suppress reporting update failures until a minimum duration has
        passed since the last successful update. This is used to avoid reporting
        the device as unavailable for short periods, a known issue.

        The intent is to apply to routine background state refreshes and not
        other failures such as the first update or map updates.
        """
        if self._last_update_success_time is None:
            # Never had a successful update, do not suppress
            return False
        failure_duration = dt_util.utcnow() - self._last_update_success_time
        _LOGGER.debug("Update failure duration: %s", failure_duration)
        return failure_duration < MIN_UNAVAILABLE_DURATION

    @property
    def _device_state(self) -> DeviceState:
        """Return the current device state."""
        return DeviceState(
            status=self.properties_api.status,
            dnd_timer=self.properties_api.dnd,
            consumable=self.properties_api.consumables,
            clean_summary=self.properties_api.clean_summary,
        )

    @callback
    def _handle_trait_update(self) -> None:
        """Handle trait updates from push notifications."""
        _LOGGER.debug("Trait updated, updating coordinator data")
        self.async_set_updated_data(self._device_state)
        # We optimize streaming updates to catch state transitions immediately, but
        # secondary updates (like refreshing the map) can happen on their own interval.

    @override
    async def async_shutdown(self) -> None:
        """Shutdown coordinator and unsubscribe update listeners."""
        await self.map_coordinator.async_shutdown()
        await super().async_shutdown()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    async def get_routines(self) -> list[HomeDataScene]:
        """Get routines."""
        try:
            return await self.properties_api.routines.get_routines()
        except RoborockException as err:
            # pylint: disable-next=home-assistant-log-and-raise
            _LOGGER.error("Failed to get routines %s", err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={
                    "command": "get_scenes",
                },
            ) from err

    async def execute_routines(self, routine_id: int) -> None:
        """Execute routines."""
        try:
            await self.properties_api.routines.execute_routine(routine_id)
        except RoborockException as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={
                    "command": "execute_scene",
                },
            ) from err

    @cached_property
    def duid(self) -> str:
        """Get the unique id of the device as specified by Roborock."""
        return self._device.duid

    @cached_property
    def duid_slug(self) -> str:
        """Get the slug of the duid."""
        return slugify(self.duid)

    @property
    def device(self) -> RoborockDevice:
        """Get the RoborockDevice."""
        return self._device


class RoborockMapUpdateCoordinator(DataUpdateCoordinator[datetime | None]):
    """Class to manage fetching V1 Roborock map updates."""

    config_entry: RoborockConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoborockConfigEntry,
        status_coordinator: RoborockDataUpdateCoordinator,
    ) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_map",
            update_interval=None,
        )
        self._status_coordinator = status_coordinator
        self.device_info = status_coordinator.device_info
        self.duid_slug = status_coordinator.duid_slug
        self.home_trait = status_coordinator.properties_api.home
        self._last_state: str | None = None
        self._last_status_available = True
        self._last_update_attempt = dt_util.utcnow()
        self._updating = False
        self._unsubs: list[Callable[[], None]] = []

    @property
    def status_available(self) -> bool:
        """Return whether the status coordinator is available."""
        return self._status_coordinator.last_update_success

    async def async_setup(self) -> None:
        """Perform initial map refresh and subscribe to status coordinator updates."""
        self._last_status_available = self._status_coordinator.last_update_success
        if self._status_coordinator.last_update_success:
            self._last_state = self._status_coordinator.properties_api.status.state_name
            await self.async_refresh()
        self._unsubs.append(
            self._status_coordinator.async_add_listener(self._handle_status_update)
        )
        self._unsubs.append(
            self.home_trait.add_update_listener(self._handle_home_update)
        )
        self._handle_status_update()

    @callback
    def _handle_home_update(self) -> None:
        """Handle home trait updates triggered outside the map coordinator."""
        if self._updating:
            return
        self.data = dt_util.utcnow()
        self.last_update_success = True
        self.async_update_listeners()

    @callback
    def _handle_status_update(self) -> None:
        """Trigger map refreshes on state changes or periodically while cleaning."""
        status_available = self._status_coordinator.last_update_success
        availability_changed = status_available != self._last_status_available
        self._last_status_available = status_available
        if availability_changed:
            self.async_update_listeners()
        if not status_available:
            return
        status = self._status_coordinator.properties_api.status
        state_changed = self._last_state != status.state_name
        self._last_state = status.state_name

        if state_changed or (
            status.in_cleaning
            and (dt_util.utcnow() - self._last_update_attempt) > IMAGE_CACHE_INTERVAL
        ):
            self.config_entry.async_create_background_task(
                self.hass,
                self.async_request_refresh(),
                name=f"roborock_map_refresh_{self.duid_slug}",
            )

    @override
    async def _async_update_data(self) -> datetime | None:
        """Update the currently selected map."""
        self._last_update_attempt = dt_util.utcnow()
        self._updating = True
        try:
            await self.home_trait.discover_home()
            await self.home_trait.refresh()
        except RoborockException as err:
            _LOGGER.debug("Failed to update map: %s", err)
            return self.data
        finally:
            self._updating = False
        return dt_util.utcnow()

    @override
    async def async_shutdown(self) -> None:
        """Shutdown coordinator and unsubscribe from status updates."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        await super().async_shutdown()


async def _refresh_traits(traits: list[Any]) -> None:
    """Refresh a list of traits serially.

    We refresh traits serially to avoid overloading the cloud servers or device
    with requests. If any single trait fails to refresh, we stop the whole
    update process and raise UpdateFailed.
    """
    for trait in traits:
        try:
            await trait.refresh()
        except RoborockException as ex:
            _LOGGER.debug(
                "Failed to update data (%s): %s", trait.__class__.__name__, ex
            )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_data_fail",
            ) from ex


class RoborockDataUpdateCoordinatorA01[
    _V: RoborockDyadDataProtocol | RoborockZeoProtocol
](DataUpdateCoordinator[dict[_V, StateType]]):
    """Class to manage fetching data from the API for A01 devices."""

    config_entry: RoborockConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoborockConfigEntry,
        device: RoborockDevice,
    ) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=A01_UPDATE_INTERVAL,
        )
        self._device = device
        self.device_info = get_device_info(device)
        self.request_protocols: list[_V] = []

    @cached_property
    def duid(self) -> str:
        """Get the unique id of the device as specified by Roborock."""
        return self._device.duid

    @cached_property
    def duid_slug(self) -> str:
        """Get the slug of the duid."""
        return slugify(self.duid)

    @property
    def device(self) -> RoborockDevice:
        """Get the RoborockDevice."""
        return self._device


ZEO_REQUEST_PROTOCOLS = [
    RoborockZeoProtocol.STATE,
    RoborockZeoProtocol.COUNTDOWN,
    RoborockZeoProtocol.WASHING_LEFT,
    RoborockZeoProtocol.ERROR,
    RoborockZeoProtocol.TIMES_AFTER_CLEAN,
    RoborockZeoProtocol.DETERGENT_EMPTY,
    RoborockZeoProtocol.SOFTENER_EMPTY,
    RoborockZeoProtocol.DETERGENT_TYPE,
    RoborockZeoProtocol.SOFTENER_TYPE,
    RoborockZeoProtocol.MODE,
    RoborockZeoProtocol.PROGRAM,
    RoborockZeoProtocol.TEMP,
    RoborockZeoProtocol.RINSE_TIMES,
    RoborockZeoProtocol.SPIN_LEVEL,
    RoborockZeoProtocol.DRYING_MODE,
    RoborockZeoProtocol.SOUND_SET,
]


class RoborockWashingMachineUpdateCoordinator(
    RoborockDataUpdateCoordinatorA01[RoborockZeoProtocol]
):
    """Coordinator for Zeo devices."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoborockConfigEntry,
        device: RoborockDevice,
        api: ZeoApi,
    ) -> None:
        """Initialize."""
        super().__init__(hass, config_entry, device)
        self.api = api
        supported_schema_ids = device.product.supported_schema_ids
        self.request_protocols = [
            protocol
            for protocol in ZEO_REQUEST_PROTOCOLS
            if not supported_schema_ids or protocol in supported_schema_ids
        ]

    @override
    async def _async_update_data(
        self,
    ) -> dict[RoborockZeoProtocol, StateType]:
        try:
            return await self.api.query_values(self.request_protocols)
        except RoborockException as ex:
            _LOGGER.debug("Failed to update washing machine data: %s", ex)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_data_fail",
            ) from ex


DYAD_REQUEST_PROTOCOLS = [
    RoborockDyadDataProtocol.STATUS,
    RoborockDyadDataProtocol.POWER,
    RoborockDyadDataProtocol.MESH_LEFT,
    RoborockDyadDataProtocol.BRUSH_LEFT,
    RoborockDyadDataProtocol.ERROR,
    RoborockDyadDataProtocol.TOTAL_RUN_TIME,
]


class RoborockWetDryVacUpdateCoordinator(
    RoborockDataUpdateCoordinatorA01[RoborockDyadDataProtocol]
):
    """Coordinator for Dyad devices."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoborockConfigEntry,
        device: RoborockDevice,
        api: DyadApi,
    ) -> None:
        """Initialize."""
        super().__init__(hass, config_entry, device)
        self.api = api
        self._unsub_update = api.add_update_listener(self._handle_update)
        supported_schema_ids = device.product.supported_schema_ids
        self.request_protocols = [
            protocol
            for protocol in DYAD_REQUEST_PROTOCOLS
            if not supported_schema_ids or protocol in supported_schema_ids
        ]

    @override
    async def _async_update_data(
        self,
    ) -> dict[RoborockDyadDataProtocol, StateType]:
        try:
            await self.api.query_values(self.request_protocols)
        except RoborockException as ex:
            _LOGGER.debug("Failed to update wet dry vac data: %s", ex)
            if not self._should_suppress_update_failure():
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="update_data_fail",
                ) from ex
        return self.api.values

    def _should_suppress_update_failure(self) -> bool:
        """Determine if we should suppress update failure reporting.

        The device leaves the network while it sleeps on its dock, so a poll can
        fail while the device is still reporting its state on its own.
        """
        if (last_message_time := self.api.last_message_time) is None:
            return False
        failure_duration = dt_util.utcnow() - last_message_time
        _LOGGER.debug("Update failure duration: %s", failure_duration)
        return failure_duration < MIN_UNAVAILABLE_DURATION

    @callback
    def _handle_update(self) -> None:
        """Apply the state the device reported on its own."""
        _LOGGER.debug("Wet dry vac state updated, updating coordinator data")
        self.data = self.api.values
        self.last_update_success = True
        self.async_update_listeners()

    @override
    async def async_shutdown(self) -> None:
        """Stop following the device state on shutdown."""
        self._unsub_update()
        await super().async_shutdown()


class RoborockDataUpdateCoordinatorB01(DataUpdateCoordinator[B01Props]):
    """Class to manage fetching data from the API for B01 devices."""

    config_entry: RoborockConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoborockConfigEntry,
        device: RoborockDevice,
    ) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=A01_UPDATE_INTERVAL,
        )
        self._device = device
        self.device_info = get_device_info(device)

    @cached_property
    def duid(self) -> str:
        """Get the unique id of the device as specified by Roborock."""
        return self._device.duid

    @cached_property
    def duid_slug(self) -> str:
        """Get the slug of the duid."""
        return slugify(self.duid)

    @property
    def device(self) -> RoborockDevice:
        """Get the RoborockDevice."""
        return self._device


class RoborockB01Q7UpdateCoordinator(RoborockDataUpdateCoordinatorB01):
    """Coordinator for B01 Q7 devices."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoborockConfigEntry,
        device: RoborockDevice,
        api: Q7PropertiesApi,
    ) -> None:
        """Initialize."""
        super().__init__(hass, config_entry, device)
        self.api = api
        self.request_protocols: list[RoborockB01Props] = [
            RoborockB01Props.STATUS,
            RoborockB01Props.MAIN_BRUSH,
            RoborockB01Props.SIDE_BRUSH,
            RoborockB01Props.DUST_BAG_USED,
            RoborockB01Props.MOP_LIFE,
            RoborockB01Props.MAIN_SENSOR,
            RoborockB01Props.CLEANING_TIME,
            RoborockB01Props.REAL_CLEAN_TIME,
            RoborockB01Props.HYPA,
            RoborockB01Props.WIND,
            RoborockB01Props.WATER,
            RoborockB01Props.MODE,
            RoborockB01Props.CLEAN_PATH_PREFERENCE,
            RoborockB01Props.QUANTITY,
            RoborockB01Props.REPEAT_STATE,
        ]

    @override
    async def _async_update_data(
        self,
    ) -> B01Props:
        try:
            data = await self.api.query_values(self.request_protocols)
        except RoborockException as ex:
            _LOGGER.debug("Failed to update Q7 data: %s", ex)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_data_fail",
            ) from ex
        if data is None:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_data_fail",
            )
        await self.async_refresh_q7_map()
        return data

    async def async_refresh_q7_map(self) -> bool:
        """Refresh the Q7 map list and map content traits.

        Returns True when the traits were refreshed without errors.
        Never raises; callers fall back to the cached trait values on failure.
        """
        try:
            await self.api.map.refresh()
            if self.api.map.current_map_id is not None:
                await self.api.map_content.refresh()
        except RoborockException as ex:
            _LOGGER.debug("Failed to refresh Q7 map: %s", ex)
            return False
        return True


class RoborockB01Q10UpdateCoordinator(DataUpdateCoordinator[None]):
    """Coordinator for B01 Q10 devices.

    The Q10 uses push-based MQTT status updates. The `refresh()` call sends a
    REQUEST_DPS command (fire-and-forget) to solicit a status push from the
    device; the response arrives asynchronously through the MQTT subscribe loop.

    Entities manage their own state updates through listening to individual
    traits on the Q10PropertiesApi. Each trait has its own update listener
    that will notify the entity of changes.
    """

    config_entry: RoborockConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: RoborockConfigEntry,
        device: RoborockDevice,
        api: Q10PropertiesApi,
    ) -> None:
        """Initialize RoborockB01Q10UpdateCoordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=Q10_UPDATE_INTERVAL,
        )
        self._device = device
        self.api = api
        self.device_info = get_device_info(device)

    @override
    async def _async_update_data(self) -> None:
        """Request a status push from the device.

        This coordinator does not wait for any specific MQTT payload because
        push messages are asynchronous and not guaranteed to contain every
        field. Entities subscribe to trait updates and update as values arrive.
        """
        try:
            await self.api.refresh()
        except RoborockException as ex:
            _LOGGER.debug("Failed to request Q10 data: %s", ex)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="request_fail",
            ) from ex

    @cached_property
    def duid(self) -> str:
        """Get the unique id of the device as specified by Roborock."""
        return self._device.duid

    @cached_property
    def duid_slug(self) -> str:
        """Get the slug of the duid."""
        return slugify(self.duid)

    @property
    def device(self) -> RoborockDevice:
        """Get the RoborockDevice."""
        return self._device


type RoborockCoordinatorType = (
    RoborockDataUpdateCoordinator
    | RoborockDataUpdateCoordinatorA01[Any]
    | RoborockB01Q7UpdateCoordinator
    | RoborockB01Q10UpdateCoordinator
)
