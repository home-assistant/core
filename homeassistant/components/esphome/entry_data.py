"""Runtime entry data for ESPHome stored in hass.data."""

import asyncio
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
import logging
from typing import TYPE_CHECKING, Any, Final, TypedDict, cast
from weakref import WeakKeyDictionary

from aioesphomeapi import (
    COMPONENT_TYPE_TO_INFO,
    AlarmControlPanelInfo,
    APIClient,
    APIConnectionError,
    APIVersion,
    BinarySensorInfo,
    CameraInfo,
    CameraState,
    ClimateInfo,
    CoverInfo,
    DateInfo,
    DateTimeInfo,
    DeviceCapabilities,
    DeviceInfo,
    DeviceRelation,
    DeviceWizard,
    EntityInfo,
    EntityState,
    Event,
    EventInfo,
    FanInfo,
    InfraredInfo,
    LightInfo,
    LockInfo,
    MediaPlayerInfo,
    MediaPlayerSupportedFormat,
    NumberInfo,
    RadioFrequencyInfo,
    SelectInfo,
    SensorInfo,
    SensorState,
    SwitchInfo,
    TextInfo,
    TextSensorInfo,
    TimeInfo,
    UpdateInfo,
    UserService,
    ValveInfo,
    WaterHeaterInfo,
    WizardInputField,
    build_device_unique_id,
)
from aioesphomeapi.model import ButtonInfo, SerialProxyIdentity
from aioesphomeapi.model_conversions import STATE_TYPE_TO_INFO_TYPE
from bleak_esphome.backend.device import ESPHomeBluetoothDevice
from typing_extensions import Sentinel as sentinel

from homeassistant import config_entries
from homeassistant.components import usb
from homeassistant.components.assist_satellite import AssistSatelliteConfiguration
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import discovery_flow, entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.service_info.esphome import ESPHomeServiceInfo
from homeassistant.helpers.storage import Store

from .const import CONF_NOISE_PSK, DOMAIN
from .dashboard import async_get_dashboard

type ESPHomeConfigEntry = ConfigEntry[RuntimeEntryData]
type EntityStateKey = tuple[type[EntityState], int, int]  # (state_type, device_id, key)
type EntityInfoKey = tuple[type[EntityInfo], int, int]  # (info_type, device_id, key)
type DeviceEntityKey = tuple[int, int]  # (device_id, key)

INFO_TO_COMPONENT_TYPE: Final = {v: k for k, v in COMPONENT_TYPE_TO_INFO.items()}

# CameraState (raw image bytes) and Event (momentary) are never persisted.
STATE_TYPE_TO_COMPONENT_TYPE: Final[dict[type[EntityState], str]] = {
    state_type: component_type
    for state_type, info_type in STATE_TYPE_TO_INFO_TYPE.items()
    if state_type not in (CameraState, Event)
    and (component_type := INFO_TO_COMPONENT_TYPE.get(info_type)) is not None
}
COMPONENT_TYPE_TO_STATE_TYPE: Final[dict[str, type[EntityState]]] = {
    component_type: state_type
    for state_type, component_type in STATE_TYPE_TO_COMPONENT_TYPE.items()
}

_SENTINEL = sentinel("_SENTINEL")
SAVE_DELAY = 120
WIZARD_INPUT_SAVE_DELAY = 5
_LOGGER = logging.getLogger(__name__)

_SUPPORTED_DEVICE_RELATIONS = {DeviceRelation.VIA, DeviceRelation.CHILD}

# Mapping from ESPHome info type to HA platform
INFO_TYPE_TO_PLATFORM: dict[type[EntityInfo], Platform] = {
    AlarmControlPanelInfo: Platform.ALARM_CONTROL_PANEL,
    BinarySensorInfo: Platform.BINARY_SENSOR,
    ButtonInfo: Platform.BUTTON,
    CameraInfo: Platform.CAMERA,
    ClimateInfo: Platform.CLIMATE,
    CoverInfo: Platform.COVER,
    DateInfo: Platform.DATE,
    DateTimeInfo: Platform.DATETIME,
    EventInfo: Platform.EVENT,
    FanInfo: Platform.FAN,
    InfraredInfo: Platform.INFRARED,
    LightInfo: Platform.LIGHT,
    RadioFrequencyInfo: Platform.RADIO_FREQUENCY,
    LockInfo: Platform.LOCK,
    MediaPlayerInfo: Platform.MEDIA_PLAYER,
    NumberInfo: Platform.NUMBER,
    SelectInfo: Platform.SELECT,
    SensorInfo: Platform.SENSOR,
    SwitchInfo: Platform.SWITCH,
    TextInfo: Platform.TEXT,
    TextSensorInfo: Platform.SENSOR,
    TimeInfo: Platform.TIME,
    UpdateInfo: Platform.UPDATE,
    ValveInfo: Platform.VALVE,
    WaterHeaterInfo: Platform.WATER_HEATER,
}


@callback
def async_notify_serial_ports_changed(hass: HomeAssistant) -> None:
    """Have the usb integration rescan, as a udev event would for a local port."""
    if "usb" in hass.config.components:
        usb.async_notify_serial_ports_changed(hass)


@callback
def async_migrate_unique_id(
    ent_reg: er.EntityRegistry,
    platform_domain: str,
    old_unique_id: str,
    new_unique_id: str,
) -> None:
    """Migrate a registry entry to a new unique_id unless it is claimed."""
    if old_unique_id == new_unique_id or not (
        entity_id := ent_reg.async_get_entity_id(platform_domain, DOMAIN, old_unique_id)
    ):
        return
    if ent_reg.async_get_entity_id(platform_domain, DOMAIN, new_unique_id):
        _LOGGER.debug(
            "Cannot migrate unique_id %s -> %s: already claimed",
            old_unique_id,
            new_unique_id,
        )
        return
    ent_reg.async_update_entity(entity_id, new_unique_id=new_unique_id)


class StoreData(TypedDict, total=False):
    """ESPHome storage data."""

    device_info: dict[str, Any]
    device_capabilities: dict[str, Any]
    device_wizard: dict[str, Any]
    wizard_inputs: dict[str, list[str]]
    services: list[dict[str, Any]]
    api_version: dict[str, Any]
    states: dict[str, list[dict[str, Any]]]
    expected_disconnect: bool


class ESPHomeStorage(Store[StoreData]):
    """ESPHome Storage."""


@dataclass(slots=True)
class RuntimeEntryData:
    """Store runtime data for esphome config entries."""

    entry_id: str
    title: str
    client: APIClient
    store: ESPHomeStorage
    state: defaultdict[type[EntityState], dict[DeviceEntityKey, EntityState]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    # When the disconnect callback is called, we mark all states
    # as stale so we will always dispatch a state update when the
    # device reconnects. This is the same format as state_subscriptions.
    stale_state: set[EntityStateKey] = field(default_factory=set)
    info: dict[type[EntityInfo], dict[DeviceEntityKey, EntityInfo]] = field(
        default_factory=dict
    )
    services: dict[int, UserService] = field(default_factory=dict)
    available: bool = False
    expected_disconnect: bool = False  # Last disconnect was expected (e.g. deep sleep)
    device_info: DeviceInfo | None = None
    # ESPHome ids of the supported sub devices, and of those that are child devices
    sub_device_ids: set[int] = field(default_factory=set)
    child_device_ids: set[int] = field(default_factory=set)
    device_capabilities: DeviceCapabilities | None = None
    device_wizard: DeviceWizard | None = None
    # Entity ids the user picked for the wizard inputs, by input key. The device
    # keeps a pick in RAM only, so every pick is sent again on each connection.
    wizard_inputs: dict[int, list[str]] = field(default_factory=dict)
    # Identity of the device behind each serial proxy port, keyed by instance index.
    # Filled from the device on connect and kept current by its hotplug messages, so
    # the USB port scanner can answer without asking the device.
    serial_proxy_identities: dict[int, SerialProxyIdentity] = field(
        default_factory=dict
    )
    bluetooth_device: ESPHomeBluetoothDevice | None = None
    api_version: APIVersion = field(default_factory=APIVersion)
    main_device_entry_id: str | None = None
    cleanup_callbacks: list[CALLBACK_TYPE] = field(default_factory=list)
    disconnect_callbacks: set[CALLBACK_TYPE] = field(default_factory=set)
    state_subscriptions: dict[EntityStateKey, CALLBACK_TYPE] = field(
        default_factory=dict
    )
    device_update_subscriptions: set[CALLBACK_TYPE] = field(default_factory=set)
    static_info_update_subscriptions: set[Callable[[list[EntityInfo]], None]] = field(
        default_factory=set
    )
    loaded_platforms: set[Platform] = field(default_factory=set)
    platform_load_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Set once the first connection has finished scanner setup or teardown.
    first_connect_done: asyncio.Event = field(default_factory=asyncio.Event)
    _storage_contents: StoreData | None = None
    _pending_storage: Callable[[], StoreData] | None = None
    _cleaned_up: bool = False
    entity_info_callbacks: dict[
        type[EntityInfo], list[Callable[[list[EntityInfo]], None]]
    ] = field(default_factory=dict)
    entity_info_key_updated_callbacks: dict[
        EntityInfoKey, list[Callable[[EntityInfo], None]]
    ] = field(default_factory=dict)
    original_options: dict[str, Any] = field(default_factory=dict)
    # Keyed by the entity object so cleanup can never touch another
    # entity's entry and never-added entities self clean via GC
    media_player_formats: WeakKeyDictionary[
        Entity, list[MediaPlayerSupportedFormat]
    ] = field(default_factory=WeakKeyDictionary)
    assist_satellite_config_update_callbacks: list[
        Callable[[AssistSatelliteConfiguration], None]
    ] = field(default_factory=list)
    assist_satellite_set_wake_words_callbacks: list[Callable[[list[str]], None]] = (
        field(default_factory=list)
    )
    assist_satellite_wake_words: dict[int, str] = field(default_factory=dict)
    entity_removal_callbacks: dict[EntityInfoKey, list[CALLBACK_TYPE]] = field(
        default_factory=dict
    )

    @property
    def name(self) -> str:
        """Return the name of the device."""
        device_info = self.device_info
        return (device_info and device_info.name) or self.title

    @property
    def friendly_name(self) -> str:
        """Return the friendly name of the device."""
        device_info = self.device_info
        return (device_info and device_info.friendly_name) or self.name.title().replace(
            "_", " "
        )

    @callback
    def async_register_static_info_callback(
        self,
        entity_info_type: type[EntityInfo],
        callback_: Callable[[list[EntityInfo]], None],
    ) -> CALLBACK_TYPE:
        """Register to receive callbacks when static info changes."""
        callbacks = self.entity_info_callbacks.setdefault(entity_info_type, [])
        callbacks.append(callback_)
        return partial(callbacks.remove, callback_)

    @callback
    def async_register_key_static_info_updated_callback(
        self,
        static_info: EntityInfo,
        callback_: Callable[[EntityInfo], None],
    ) -> CALLBACK_TYPE:
        """Register callbacks when static info is updated for a specific key."""
        callback_key = (type(static_info), static_info.device_id, static_info.key)
        callbacks = self.entity_info_key_updated_callbacks.setdefault(callback_key, [])
        callbacks.append(callback_)
        return partial(callbacks.remove, callback_)

    @callback
    def async_remove_entities(
        self, hass: HomeAssistant, static_infos: Iterable[EntityInfo], mac: str
    ) -> None:
        """Schedule the removal of an entity."""
        # Remove from entity registry first so the entity is fully removed
        ent_reg = er.async_get(hass)
        for info in static_infos:
            if entry := ent_reg.async_get_entity_id(
                INFO_TYPE_TO_PLATFORM[type(info)],
                DOMAIN,
                build_device_unique_id(mac, info),
            ):
                ent_reg.async_remove(entry)

    @callback
    def async_update_entity_infos(self, static_infos: Iterable[EntityInfo]) -> None:
        """Call static info updated callbacks."""
        callbacks = self.entity_info_key_updated_callbacks
        for static_info in static_infos:
            for callback_ in callbacks.get(
                (type(static_info), static_info.device_id, static_info.key), ()
            ):
                callback_(static_info)

    @callback
    def async_update_entity_keys(
        self,
        info_type: type[EntityInfo],
        rekeys: Iterable[tuple[EntityInfo, EntityInfo]],
    ) -> None:
        """Notify entities registered under their old key that the key changed."""
        callbacks = self.entity_info_key_updated_callbacks
        # Snapshot all old keys' callbacks first: entities re-subscribe
        # during dispatch and a new key may be another entity's old key
        snapshots = [
            (
                tuple(callbacks.get((info_type, old_info.device_id, old_info.key), ())),
                old_info,
                new_info,
            )
            for old_info, new_info in rekeys
        ]
        for entity_callbacks, old_info, new_info in snapshots:
            if not entity_callbacks:
                _LOGGER.debug(
                    "%s: no subscriber for key change %s -> %s",
                    new_info.name or new_info.object_id,
                    old_info.key,
                    new_info.key,
                )
                continue
            for callback_ in entity_callbacks:
                callback_(new_info)

    async def _ensure_platforms_loaded(
        self,
        hass: HomeAssistant,
        entry: ESPHomeConfigEntry,
        platforms: set[Platform],
    ) -> None:
        async with self.platform_load_lock:
            if needed := platforms - self.loaded_platforms:
                await hass.config_entries.async_forward_entry_setups(entry, needed)
            self.loaded_platforms |= needed

    async def async_update_static_infos(
        self,
        hass: HomeAssistant,
        entry: ESPHomeConfigEntry,
        infos: list[EntityInfo],
        mac: str,
    ) -> None:
        """Distribute an update of static infos to all platforms."""
        # First, load all platforms
        needed_platforms: set[Platform] = set()

        if self.device_info:
            if async_get_dashboard(hass):
                # Only load the update platform if the device_info is set
                # When we restore the entry, the device_info may not be set yet
                # and we don't want to load the update platform since it needs
                # a complete device_info.
                needed_platforms.add(Platform.UPDATE)
            if self.device_info.voice_assistant_feature_flags_compat(self.api_version):
                needed_platforms.add(Platform.BINARY_SENSOR)
                needed_platforms.add(Platform.SELECT)

        # Make a dict of the EntityInfo by type and send
        # them to the listeners for each specific EntityInfo type
        info_types_to_platform = INFO_TYPE_TO_PLATFORM
        infos_by_type: defaultdict[type[EntityInfo], list[EntityInfo]] = defaultdict(
            list
        )
        ent_reg = er.async_get(hass)
        unsupported_device_ids: set[int] = set()
        for info in infos:
            if info.device_id and info.device_id not in self.sub_device_ids:
                unsupported_device_ids.add(info.device_id)
                continue
            info_type = type(info)
            if platform := info_types_to_platform.get(info_type):
                needed_platforms.add(platform)
                infos_by_type[info_type].append(info)
                # Migrate legacy unique ids to the version 3 format that fixes
                # UTF-8 collisions. Skip when a version 3 id already exists so a
                # downgrade then upgrade keeps the original entity. When two
                # legacy ids collided (the bug this fixes) only one registry
                # entry exists for it, so the first iterated info claims it and
                # the rest get fresh version 3 ids.
                async_migrate_unique_id(
                    ent_reg,
                    platform,
                    build_device_unique_id(mac, info, version=1),
                    build_device_unique_id(mac, info, version=3),
                )
            else:
                _LOGGER.warning(
                    "Entity type %s is not supported in this version of Home Assistant",
                    info_type,
                )
        if unsupported_device_ids:
            _LOGGER.warning(
                "The relation of sub devices %s to the main device is not supported "
                "in this version of Home Assistant, ignoring them and their entities",
                sorted(unsupported_device_ids),
            )
        await self._ensure_platforms_loaded(hass, entry, needed_platforms)

        for type_, callbacks in self.entity_info_callbacks.items():
            # If all entities for a type are removed, we
            # still need to call the callbacks with an empty list
            # to make sure the entities are removed.
            entity_infos = infos_by_type.get(type_, [])
            for callback_ in callbacks:
                callback_(entity_infos)

        # Finally update static info subscriptions
        for callback_ in self.static_info_update_subscriptions:
            callback_(infos)

    @callback
    def async_subscribe_device_updated(self, callback_: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Subscribe to state updates."""
        self.device_update_subscriptions.add(callback_)
        return partial(self.device_update_subscriptions.remove, callback_)

    @callback
    def async_subscribe_static_info_updated(
        self, callback_: Callable[[list[EntityInfo]], None]
    ) -> CALLBACK_TYPE:
        """Subscribe to static info updates."""
        self.static_info_update_subscriptions.add(callback_)
        return partial(self.static_info_update_subscriptions.remove, callback_)

    @callback
    def async_subscribe_state_update(
        self,
        device_id: int,
        state_type: type[EntityState],
        state_key: int,
        entity_callback: CALLBACK_TYPE,
    ) -> CALLBACK_TYPE:
        """Subscribe to state updates."""
        subscription_key = (state_type, device_id, state_key)
        self.state_subscriptions[subscription_key] = entity_callback

        @callback
        def _unsubscribe() -> None:
            # A re-keyed entity may have taken over this slot
            if self.state_subscriptions.get(subscription_key) is entity_callback:
                del self.state_subscriptions[subscription_key]

        return _unsubscribe

    @callback
    def async_mark_states_stale(self) -> None:
        """Mark all cached states stale so the next update is always dispatched."""
        self.stale_state = {
            (state_type, device_id, key)
            for state_type, states in self.state.items()
            for device_id, key in states
        }

    @callback
    def async_update_state(self, state: EntityState) -> None:
        """Distribute an update of state information to the target."""
        key = state.key
        device_id = state.device_id
        state_type = type(state)
        stale_state = self.stale_state
        current_state_by_type = self.state[state_type]
        state_key = (device_id, key)
        current_state = current_state_by_type.get(state_key, _SENTINEL)
        subscription_key = (state_type, device_id, key)
        if (
            current_state == state
            and subscription_key not in stale_state
            and state_type not in (CameraState, Event)
            and not (
                state_type is SensorState
                and (platform_info := self.info.get(SensorInfo))
                and (entity_info := platform_info.get(state_key))
                and (cast(SensorInfo, entity_info)).force_update
            )
        ):
            return
        stale_state.discard(subscription_key)
        current_state_by_type[state_key] = state
        if subscription := self.state_subscriptions.get(subscription_key):
            try:
                subscription()
            except Exception:
                # If we allow this exception to raise it will
                # make it all the way to data_received in aioesphomeapi
                # which will cause the connection to be closed.
                _LOGGER.exception("Error while calling subscription")

    @callback
    def async_update_device_state(self) -> None:
        """Distribute an update of a core device state like availability."""
        for callback_ in self.device_update_subscriptions.copy():
            callback_()

    @property
    def has_deep_sleep(self) -> bool:
        """Return if the device is known to use deep sleep."""
        return bool(self.device_info and self.device_info.has_deep_sleep)

    @callback
    def _async_set_device_info(self, device_info: DeviceInfo) -> None:
        """Set the device info and index its supported sub devices."""
        self.device_info = device_info
        self.sub_device_ids = {
            sub_device.device_id
            for sub_device in device_info.devices
            if sub_device.relation in _SUPPORTED_DEVICE_RELATIONS
        }
        self.child_device_ids = {
            sub_device.device_id
            for sub_device in device_info.devices
            if sub_device.relation is DeviceRelation.CHILD
        }

    async def async_load_from_store(
        self, *, restore_states: bool
    ) -> tuple[list[EntityInfo], list[UserService]]:
        """Load the retained data from store and return de-serialized data.

        Deep sleep states are only seeded when restore_states is set, since
        they are only valid alongside the restored entity infos.
        """
        if (restored := await self.store.async_load()) is None:
            return [], []
        self._storage_contents = restored.copy()

        self._async_set_device_info(DeviceInfo.from_dict(restored.pop("device_info")))
        self.api_version = APIVersion.from_dict(restored.pop("api_version", {}))
        if (
            device_capabilities := restored.pop("device_capabilities", None)
        ) is not None:
            self.device_capabilities = DeviceCapabilities.from_dict(device_capabilities)
        if (device_wizard := restored.pop("device_wizard", None)) is not None:
            self.device_wizard = DeviceWizard.from_dict(device_wizard)
        self.wizard_inputs = {
            int(key): entity_ids
            for key, entity_ids in restored.pop("wizard_inputs", {}).items()
        }
        restored_states = restored.pop("states", {})
        expected_disconnect = restored.pop("expected_disconnect", False)
        infos: list[EntityInfo] = []
        for comp_type, restored_infos in restored.items():
            if TYPE_CHECKING:
                restored_infos = cast(list[dict[str, Any]], restored_infos)
            if comp_type not in COMPONENT_TYPE_TO_INFO:
                continue
            for info in restored_infos:
                cls = COMPONENT_TYPE_TO_INFO[comp_type]
                infos.append(cls.from_dict(info))
        services = [
            UserService.from_dict(service) for service in restored.pop("services", [])
        ]
        if restore_states and self.has_deep_sleep:
            self.expected_disconnect = expected_disconnect
            # Only states owned by a restored entity are seeded
            slots = {(type(info), info.device_id, info.key) for info in infos}
            for comp_type, comp_states in restored_states.items():
                if (state_cls := COMPONENT_TYPE_TO_STATE_TYPE.get(comp_type)) is None:
                    _LOGGER.debug("Skipping unknown stored state type %s", comp_type)
                    continue
                info_type = COMPONENT_TYPE_TO_INFO[comp_type]
                for state in comp_states:
                    obj = state_cls.from_dict(state)
                    if (info_type, obj.device_id, obj.key) in slots:
                        self.state[state_cls][(obj.device_id, obj.key)] = obj
            # The device is disconnected until it wakes, same as after a disconnect
            self.async_mark_states_stale()
        return infos, services

    @callback
    def async_record_disconnect(self, expected_disconnect: bool) -> None:
        """Remember how the session ended and persist deep sleep state."""
        self.expected_disconnect = expected_disconnect
        self.async_mark_states_stale()
        if self.has_deep_sleep:
            # States arrive after the connect-time save, so persist them here
            self.async_save_to_store()

    def async_save_to_store(self, delay: float = SAVE_DELAY) -> None:
        """Generate dynamic data to store and save it to the filesystem."""
        if self._cleaned_up:
            # A late on_disconnect must not overwrite a reloaded entry's store
            return
        if TYPE_CHECKING:
            assert self.device_info is not None
        store_data: StoreData = {
            "device_info": self.device_info.to_dict(),
            "services": [],
            "api_version": self.api_version.to_dict(),
        }
        if self.device_capabilities is not None:
            store_data["device_capabilities"] = self.device_capabilities.to_dict()
        if self.device_wizard is not None:
            store_data["device_wizard"] = self.device_wizard.to_dict()
        if self.wizard_inputs:
            store_data["wizard_inputs"] = {
                str(key): entity_ids for key, entity_ids in self.wizard_inputs.items()
            }
        for info_type, infos in self.info.items():
            comp_type = INFO_TO_COMPONENT_TYPE[info_type]
            store_data[comp_type] = [info.to_dict() for info in infos.values()]  # type: ignore[literal-required]

        store_data["services"] = [
            service.to_dict() for service in self.services.values()
        ]
        if self.has_deep_sleep:
            store_data["expected_disconnect"] = self.expected_disconnect
            store_data["states"] = {
                STATE_TYPE_TO_COMPONENT_TYPE[state_type]: [
                    state.to_dict() for state in states.values()
                ]
                for state_type, states in self.state.items()
                if states and state_type in STATE_TYPE_TO_COMPONENT_TYPE
            }
        # A pending save may still overwrite the store with stale data.
        if self._pending_storage is None and store_data == self._storage_contents:
            return

        def _memorized_storage() -> StoreData:
            self._pending_storage = None
            self._storage_contents = store_data
            return store_data

        self._pending_storage = _memorized_storage
        self.store.async_delay_save(_memorized_storage, delay)

    @callback
    def async_set_wizard_input(
        self, wizard_input: WizardInputField, entity_ids: list[str]
    ) -> None:
        """Store the pick of a wizard input and send it when the device is connected.

        Raises ValueError for a pick the device would reject; nothing is stored then.
        """
        if entity_ids:
            value = wizard_input.join_entity_ids(entity_ids)
            self.wizard_inputs[wizard_input.key] = entity_ids
        else:
            # The device ignores an empty entity id, so nothing is sent. It keeps
            # the old pick in RAM until it restarts.
            value = None
            self.wizard_inputs.pop(wizard_input.key, None)
        self.async_save_to_store(WIZARD_INPUT_SAVE_DELAY)
        if value is None or not self.available:
            return
        try:
            self.client.wizard_input_set(wizard_input.key, value)
        except APIConnectionError as err:
            _LOGGER.debug(
                "%s: Could not send wizard input %s, it is sent on the next connection: %s",
                self.name,
                wizard_input.key,
                err,
            )

    @callback
    def async_get_wizard_input_pick(self, wizard_input: WizardInputField) -> list[str]:
        """Return the stored pick of a wizard input the device would accept.

        The pick is empty when there is none, or when the input no longer takes it
        (it went from multiple to single, or its length limit shrank). Such a pick
        stays in the store, in case the input takes it again.
        """
        entity_ids = self.wizard_inputs.get(wizard_input.key, [])
        try:
            wizard_input.join_entity_ids(entity_ids)
        except ValueError as err:
            if entity_ids:
                _LOGGER.debug(
                    "%s: The stored pick of wizard input %s is not usable: %s",
                    self.name,
                    wizard_input.key,
                    err,
                )
            return []
        return entity_ids

    @callback
    def async_send_wizard_inputs(self) -> None:
        """Send the stored picks of the inputs the device's wizard still has.

        Picks of inputs the wizard no longer has are kept, in case the input comes back.
        A pick the client refuses is skipped, so it cannot break the connection setup.
        """
        if self.device_wizard is None:
            return
        for page in self.device_wizard.pages:
            for wizard_input in page.inputs:
                if not (entity_ids := self.async_get_wizard_input_pick(wizard_input)):
                    continue
                try:
                    self.client.wizard_input_set(
                        wizard_input.key, wizard_input.join_entity_ids(entity_ids)
                    )
                except ValueError as err:
                    _LOGGER.debug(
                        "%s: The client refused the pick of wizard input %s: %s",
                        self.name,
                        wizard_input.key,
                        err,
                    )

    async def async_cleanup(self) -> None:
        """Cleanup the entry data when disconnected or unloading."""
        self._cleaned_up = True
        if self._pending_storage:
            # Ensure we save the data if we are unloading before the
            # save delay has passed.
            await self.store.async_save(self._pending_storage())

    @callback
    def async_on_disconnect(self, hass: HomeAssistant) -> None:
        """Call when the entry has been disconnected.

        Safe to call multiple times.
        """
        self.available = False
        # The device's ports go with it, as a hub being unplugged takes its ports
        if self.serial_proxy_identities:
            self.serial_proxy_identities.clear()
            if not hass.is_stopping:
                async_notify_serial_ports_changed(hass)
        if self.bluetooth_device:
            # Fails pending BLE slot waiters and clears the dead
            # session's allocations in addition to closing the gate.
            self.bluetooth_device.async_set_unavailable()
        # Make a copy since calling the disconnect callbacks
        # may also try to discard/remove themselves.
        for disconnect_cb in self.disconnect_callbacks.copy():
            disconnect_cb()
        # Make sure to clear the set to give up the reference
        # to it and make sure all the callbacks can be GC'd.
        self.disconnect_callbacks.clear()
        self.disconnect_callbacks = set()

    @callback
    def async_on_connect(
        self, hass: HomeAssistant, device_info: DeviceInfo, api_version: APIVersion
    ) -> None:
        """Call when the entry has been connected."""
        self.available = True
        if self.bluetooth_device:
            self.bluetooth_device.available = True

        self._async_set_device_info(device_info)
        self.api_version = api_version
        # Reset expected disconnect flag on successful reconnect
        # as it will be flipped to False on unexpected disconnect.
        #
        # We use this to determine if a deep sleep device should
        # be marked as unavailable or not.
        self.expected_disconnect = True

        if not device_info.zwave_proxy_feature_flags:
            return

        assert self.client.connected_address

        # If the device does not have a zwave_home_id, it means
        # either the Z-Wave controller has never been connected
        # to the ESPHome device, or the Z-Wave controller has
        # never been provisioned with a home ID (brand new).
        # Since we cannot tell the difference, and it could
        # just be the cable is unplugged we only
        # automatically start the flow if we have a home ID.
        if not device_info.zwave_home_id:
            return

        self.async_create_zwave_js_flow(hass, device_info, device_info.zwave_home_id)

    def async_create_zwave_js_flow(
        self, hass: HomeAssistant, device_info: DeviceInfo, zwave_home_id: int
    ) -> None:
        """Create a zwave_js config flow for a Z-Wave JS Proxy device."""
        assert self.client.connected_address is not None
        entry = hass.config_entries.async_get_entry(self.entry_id)
        noise_psk = entry.data.get(CONF_NOISE_PSK) if entry else None
        discovery_flow.async_create_flow(
            hass,
            "zwave_js",
            {"source": config_entries.SOURCE_ESPHOME},
            ESPHomeServiceInfo(
                name=device_info.name,
                zwave_home_id=zwave_home_id,
                ip_address=self.client.connected_address,
                port=self.client.port,
                noise_psk=noise_psk or None,
            ),
            discovery_key=discovery_flow.DiscoveryKey(
                domain=DOMAIN,
                key=device_info.mac_address,
                version=1,
            ),
        )

    @callback
    def async_register_assist_satellite_config_updated_callback(
        self,
        callback_: Callable[[AssistSatelliteConfiguration], None],
    ) -> CALLBACK_TYPE:
        """Register callbacks when the Assist satellite's configuration is updated."""
        self.assist_satellite_config_update_callbacks.append(callback_)
        return partial(self.assist_satellite_config_update_callbacks.remove, callback_)

    @callback
    def async_assist_satellite_config_updated(
        self, config: AssistSatelliteConfiguration
    ) -> None:
        """Notify listeners that the Assist satellite configuration has been updated."""
        for callback_ in self.assist_satellite_config_update_callbacks.copy():
            callback_(config)

    @callback
    def async_register_assist_satellite_set_wake_words_callback(
        self,
        callback_: Callable[[list[str]], None],
    ) -> CALLBACK_TYPE:
        """Register callbacks when the Assist satellite's wake word is set."""
        self.assist_satellite_set_wake_words_callbacks.append(callback_)
        return partial(self.assist_satellite_set_wake_words_callbacks.remove, callback_)

    @callback
    def async_assist_satellite_set_wake_word(
        self, wake_word_index: int, wake_word_id: str | None
    ) -> None:
        """Notify listeners that the Assist satellite wake words have been set."""
        if wake_word_id:
            self.assist_satellite_wake_words[wake_word_index] = wake_word_id
        else:
            self.assist_satellite_wake_words.pop(wake_word_index, None)

        wake_word_ids = list(self.assist_satellite_wake_words.values())

        for callback_ in self.assist_satellite_set_wake_words_callbacks.copy():
            callback_(wake_word_ids)

    @callback
    def async_register_entity_removal_callback(
        self,
        info_type: type[EntityInfo],
        device_id: int,
        key: int,
        callback_: CALLBACK_TYPE,
    ) -> CALLBACK_TYPE:
        """Register to receive a callback when the entity should remove itself."""
        callback_key = (info_type, device_id, key)
        callbacks = self.entity_removal_callbacks.setdefault(callback_key, [])
        callbacks.append(callback_)
        return partial(callbacks.remove, callback_)

    @callback
    def async_signal_entity_removal(
        self, info_type: type[EntityInfo], device_id: int, key: int
    ) -> None:
        """Signal that an entity should remove itself."""
        callback_key = (info_type, device_id, key)
        for callback_ in self.entity_removal_callbacks.get(callback_key, []).copy():
            callback_()
