"""Support for Apple HomeKit."""

import asyncio
from collections import defaultdict
from collections.abc import Callable, Iterable
from copy import deepcopy
from functools import partial
import ipaddress
import logging
import os
import socket
from typing import Any, cast

from aiohttp import web
import probatio
from pyhap import util as pyhap_util
from pyhap.characteristic import Characteristic
from pyhap.const import STANDALONE_AID
from pyhap.loader import get_loader
from pyhap.service import Service
from zeroconf.asyncio import AsyncZeroconf

from homeassistant.components import device_automation, network, zeroconf
from homeassistant.components.device_automation import InvalidDeviceAutomationConfig
from homeassistant.components.device_automation.trigger import (  # pylint: disable=home-assistant-component-root-import
    async_validate_trigger_config,
)
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_DEVICES,
    CONF_IP_ADDRESS,
    CONF_NAME,
    CONF_PORT,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    instance_id,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entityfilter import (
    BASE_FILTER_SCHEMA,
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITIES,
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITIES,
    FILTER_SCHEMA,
)
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import IntegrationNotFound, async_get_integration

from . import (  # noqa: F401
    type_air_purifiers,
    type_cameras,
    type_covers,
    type_fans,
    type_heater_coolers,
    type_humidifiers,
    type_lights,
    type_locks,
    type_media_players,
    type_remotes,
    type_security_systems,
    type_sensors,
    type_switches,
    type_thermostats,
)
from .accessories import (
    RELOAD_ON_CHANGE_ATTRS,
    HomeAccessory,
    HomeBridge,
    HomeDriver,
    async_resolve_accessory_type,
    get_accessory,
    get_accessory_type,
)
from .aidmanager import AccessoryAidStorage
from .const import (
    ATTR_HW_VERSION,
    ATTR_INTEGRATION,
    ATTR_MANUFACTURER,
    ATTR_MODEL,
    ATTR_SW_VERSION,
    BRIDGE_NAME,
    BRIDGE_SERIAL_NUMBER,
    CONF_ADVERTISE_IP,
    CONF_ENTITY_CONFIG,
    CONF_FILTER,
    CONF_HOMEKIT_MODE,
    CONF_RULES,
    CONF_UNIQUE_LINKED_SENSORS,
    CONFIG_OPTIONS,
    DATA_MANAGER,
    DEFAULT_HOMEKIT_MODE,
    DEFAULT_PORT,
    DOMAIN,
    HOMEKIT_MODE_ACCESSORY,
    HOMEKIT_MODES,
    MANUFACTURER,
    MAX_DEVICES,
    PERSIST_LOCK_DATA,
    SHUTDOWN_TIMEOUT,
    SIGNAL_RELOAD_ENTITIES,
    SIGNAL_STATUS_CHANGED,
    STATUS_READY,
    STATUS_RUNNING,
    STATUS_STOPPED,
    STATUS_WAIT,
)
from .iidmanager import AccessoryIIDStorage
from .linked_sensors import DeviceLookup, async_device_lookup, linked_sensors
from .manager import AppleHomeManager, accessory_entity_id
from .models import (
    HomeKitConfigEntry,
    HomeKitEntryData,
    entry_config,
    entry_is_accessory,
)
from .rules import legacy_filter_shares
from .services import async_setup_services
from .type_triggers import DeviceTriggerAccessory
from .util import (
    accessory_friendly_name,
    async_dismiss_setup_message,
    async_import_new_bridges_from_yaml,
    async_port_is_available,
    async_show_setup_message,
    get_persist_fullpath_for_entry_id,
    remove_state_files_for_entry_id,
    validate_entity_config,
)

_LOGGER = logging.getLogger(__name__)

YAML_REMOVAL_VERSION = "2027.7.0"

PORT_CLEANUP_CHECK_INTERVAL_SECS = 1

_HOMEKIT_CONFIG_UPDATE_TIME = (
    10  # number of seconds to wait for homekit to see the c# change
)
_HAS_IPV6 = hasattr(socket, "AF_INET6")
_DEFAULT_BIND = ["0.0.0.0", "::"] if _HAS_IPV6 else ["0.0.0.0"]


def _has_all_unique_names_and_ports(
    bridges: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Validate that each homekit bridge configured has a unique name."""
    names = [bridge[CONF_NAME] for bridge in bridges]
    ports = [bridge[CONF_PORT] for bridge in bridges]
    probatio.Schema(probatio.Unique())(names)
    probatio.Schema(probatio.Unique())(ports)
    return bridges


BRIDGE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Optional(
                CONF_HOMEKIT_MODE, default=DEFAULT_HOMEKIT_MODE
            ): probatio.In(HOMEKIT_MODES),
            probatio.Optional(CONF_NAME, default=BRIDGE_NAME): probatio.All(
                cv.string, probatio.Length(min=3, max=25)
            ),
            probatio.Optional(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
            probatio.Optional(CONF_IP_ADDRESS): probatio.All(
                ipaddress.ip_address, cv.string
            ),
            probatio.Optional(CONF_ADVERTISE_IP): probatio.All(
                probatio.EnsureList(), [ipaddress.ip_address], [cv.string]
            ),
            probatio.Optional(CONF_FILTER, default={}): BASE_FILTER_SCHEMA,
            probatio.Optional(CONF_ENTITY_CONFIG, default={}): validate_entity_config,
            probatio.Optional(CONF_DEVICES): probatio.EnsureList(),
        },
        extra=probatio.ALLOW_EXTRA,
    ),
)

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.All(
            probatio.EnsureList(), [BRIDGE_SCHEMA], _has_all_unique_names_and_ports
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the HomeKit from yaml."""
    hass.data[PERSIST_LOCK_DATA] = asyncio.Lock()

    # Initialize the loader before loading entries to ensure
    # there is no race where multiple entries try to load it
    # at the same time.
    await hass.async_add_executor_job(get_loader)

    hass.http.register_view(HomeKitPairingQRView)
    async_setup_services(hass)
    manager = AppleHomeManager(hass)
    hass.data[DATA_MANAGER] = manager
    await manager.async_setup()

    @callback
    def _async_shutdown(_event: Event) -> None:
        manager.async_shutdown()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_shutdown)
    if DOMAIN not in config:
        return True

    # YAML only adds bridges once; after that the Apple Home page is in charge
    hass.async_create_task(_async_import_yaml(hass, config))
    return True


YAML_IMPORT_FAILURES = {"ambiguous", "port_name_in_use", "unknown"}


async def _async_import_yaml(hass: HomeAssistant, config: ConfigType) -> None:
    """Import the new YAML bridges and ask to remove the YAML."""
    try:
        failed_reasons = await async_import_new_bridges_from_yaml(hass, config)
    except Exception:
        _LOGGER.exception("Could not import the HomeKit bridges from YAML")
        failed_reasons = {"unknown"}
    # Issues persist, and this start's outcome can differ from the last one
    for reason in YAML_IMPORT_FAILURES - failed_reasons:
        ir.async_delete_issue(hass, DOMAIN, f"deprecated_yaml_import_issue_{reason}")
    if failed_reasons:
        ir.async_delete_issue(hass, HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}")
        for reason in failed_reasons:
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"deprecated_yaml_import_issue_{reason}",
                breaks_in_ha_version=YAML_REMOVAL_VERSION,
                is_fixable=False,
                issue_domain=DOMAIN,
                severity=ir.IssueSeverity.WARNING,
                translation_key=f"deprecated_yaml_import_issue_{reason}",
                translation_placeholders={
                    "domain": DOMAIN,
                    "integration_title": "HomeKit Bridge",
                },
            )
        # Removing the YAML as the shared issue asks would lose the failed bridges
        return
    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version=YAML_REMOVAL_VERSION,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": "HomeKit Bridge",
        },
    )


async def async_migrate_entry(hass: HomeAssistant, entry: HomeKitConfigEntry) -> None:
    """Migrate an entry to the current version."""
    if entry.version == 1:
        # Older entries keep linking the last sensor of each kind they find.
        # Imports used to get their name and port from YAML at each start.
        # Apple Home converts them once it starts.
        hass.config_entries.async_update_entry(
            entry,
            data={
                CONF_NAME: BRIDGE_NAME,
                CONF_PORT: DEFAULT_PORT,
                **entry.data,
                CONF_UNIQUE_LINKED_SENSORS: False,
            },
            version=2,
            minor_version=1,
        )


async def async_setup_entry(hass: HomeAssistant, entry: HomeKitConfigEntry) -> None:
    """Set up HomeKit from a config entry."""
    manager: AppleHomeManager = hass.data[DATA_MANAGER]
    await manager.async_take_entity_config(entry)
    _async_import_options_from_data_if_missing(hass, entry)

    conf = entry.data
    options = entry.options

    name: str = conf[CONF_NAME]
    port: int = conf[CONF_PORT]
    # ip_address and advertise_ip are yaml only
    ip_address: str | list[str] | None = conf.get(CONF_IP_ADDRESS, _DEFAULT_BIND)
    advertise_ips: list[str]
    advertise_ips = conf.get(
        CONF_ADVERTISE_IP
    ) or await network.async_get_announce_addresses(hass)

    homekit_mode: str = options.get(CONF_HOMEKIT_MODE, DEFAULT_HOMEKIT_MODE)
    entity_config = manager.entity_config_for(entry.entry_id)
    devices: list[str] = options.get(CONF_DEVICES, [])
    entity_ids: Callable[[], list[str]]
    if entry_is_accessory(entry):
        # The options flow can still switch a bridge to accessory mode
        if entry.entry_id in manager.data.bridges:
            manager.async_remove_bridge(entry)
        entity_ids = partial(_accessory_entity_ids, entry)
    else:
        # Apple Home decides what a bridge shares
        manager.async_add_bridge(entry)
        entity_ids = partial(manager.bridge_entities, entry.entry_id)

    homekit = HomeKit(
        hass,
        name,
        port,
        ip_address,
        entity_ids,
        entity_config,
        homekit_mode,
        advertise_ips,
        entry.entry_id,
        entry.title,
        devices=devices,
        unique_linked_sensors=entry.data[CONF_UNIQUE_LINKED_SENSORS],
    )

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, homekit.async_stop)
    )

    entry_data = HomeKitEntryData(
        homekit=homekit,
        pairing_qr=None,
        pairing_qr_secret=None,
        saved_config=_saved_config(entry),
    )
    entry.runtime_data = entry_data

    async def _async_start_homekit(hass: HomeAssistant) -> None:
        if entry_is_accessory(entry):
            if not _accessory_is_pinned(entry):
                _async_pin_legacy_accessory(hass, entry)
        # A legacy bridge would otherwise start without its accessories
        elif not await hass.data[DATA_MANAGER].async_wait_ready(entry.entry_id):
            return
        # Resuming sets it up again, which starts it
        if hass.data[DATA_MANAGER].paused:
            return
        # It may have been unloaded, or reloaded, while it waited
        if getattr(entry, "runtime_data", None) is entry_data and entry.state in (
            ConfigEntryState.SETUP_IN_PROGRESS,
            ConfigEntryState.LOADED,
        ):
            await homekit.async_start()

    entry.async_on_unload(async_at_started(hass, _async_start_homekit))


def _accessory_is_pinned(entry: HomeKitConfigEntry) -> bool:
    """Return if an accessory's filter names just the one entity it pairs."""
    entity_filter = entry_config(entry).get(CONF_FILTER, {})
    # Excluding a domain or pattern makes it take entities it does not name
    return len(entity_filter.get(CONF_INCLUDE_ENTITIES, [])) == 1 and not any(
        values for key, values in entity_filter.items() if key != CONF_INCLUDE_ENTITIES
    )


@callback
def _async_pin_legacy_accessory(hass: HomeAssistant, entry: HomeKitConfigEntry) -> None:
    """Store the entity a YAML accessory pairs, picked as it was at every start.

    That is the first state its filter takes, not the first entity it names.
    """
    config = entry_config(entry)
    entity_filter = FILTER_SCHEMA(config.get(CONF_FILTER, {}))
    ent_reg = er.async_get(hass)
    entity_id = next(
        (
            state.entity_id
            for state in hass.states.async_all()
            if legacy_filter_shares(
                entity_filter, state.entity_id, ent_reg.async_get(state.entity_id)
            )
        ),
        None,
    )
    if entity_id is None:
        _LOGGER.warning(
            "HomeKit accessory %s pairs no entity, nothing matches its filter: %s",
            entry.title,
            config.get(CONF_FILTER, {}),
        )
        return
    options = {
        **entry.options,
        CONF_FILTER: {
            CONF_INCLUDE_DOMAINS: [],
            CONF_INCLUDE_ENTITIES: [entity_id],
            CONF_EXCLUDE_DOMAINS: [],
            CONF_EXCLUDE_ENTITIES: [],
        },
    }
    # The accessory starts with it right away, so saved first to keep the
    # update listener from reloading it
    entry.runtime_data.saved_config = deepcopy({**entry.data, **options})
    hass.config_entries.async_update_entry(entry, options=options)
    hass.data[DATA_MANAGER].async_schedule_reconcile()


def _accessory_entity_ids(entry: HomeKitConfigEntry) -> list[str]:
    """Return the entity an accessory entry pairs, as the list it bridges."""
    entity_id = accessory_entity_id(entry)
    return [entity_id] if entity_id else []


def _saved_config(entry: HomeKitConfigEntry) -> dict[str, Any]:
    return deepcopy(entry_config(entry))


def _static_config(config: dict[str, Any]) -> dict[str, Any]:
    """Return the config that needs a restart of the bridge to change."""
    return {
        key: value
        for key, value in config.items()
        if key not in (CONF_ENTITY_CONFIG, CONF_RULES)
    }


async def _async_update_listener(
    hass: HomeAssistant, entry: HomeKitConfigEntry
) -> None:
    """Apply changed settings, restarting the bridge only when it has to."""
    # The options flow still edits entity options in the entry, all of them;
    # taking them changes the entry again, which comes back here
    manager: AppleHomeManager = hass.data[DATA_MANAGER]
    if await manager.async_take_entity_config(entry, replace=True):
        await manager.async_push_entity_config()
        return
    entry_data = entry.runtime_data
    old, new = entry_data.saved_config, _saved_config(entry)
    if _static_config(old) != _static_config(new):
        await hass.config_entries.async_reload(entry.entry_id)
        return
    entry_data.saved_config = new


async def async_unload_entry(hass: HomeAssistant, entry: HomeKitConfigEntry) -> None:
    """Unload a config entry."""
    async_dismiss_setup_message(hass, entry.entry_id)
    entry_data = entry.runtime_data
    homekit = entry_data.homekit
    await homekit.async_stop()

    logged_shutdown_wait = False
    for _ in range(SHUTDOWN_TIMEOUT):
        if async_port_is_available(entry.data[CONF_PORT]):
            break

        if not logged_shutdown_wait:
            _LOGGER.debug("Waiting for the HomeKit server to shutdown")
            logged_shutdown_wait = True

        await asyncio.sleep(PORT_CLEANUP_CHECK_INTERVAL_SECS)


async def async_remove_entry(hass: HomeAssistant, entry: HomeKitConfigEntry) -> None:
    """Remove a config entry."""
    if manager := hass.data.get(DATA_MANAGER):
        manager.async_entry_removed(entry)
        await manager.async_forget_storages(entry.entry_id)
    await hass.async_add_executor_job(
        remove_state_files_for_entry_id, hass, entry.entry_id
    )


@callback
def _async_import_options_from_data_if_missing(
    hass: HomeAssistant, entry: HomeKitConfigEntry
) -> None:
    options = deepcopy(dict(entry.options))
    data = deepcopy(dict(entry.data))
    modified = False
    for importable_option in CONFIG_OPTIONS:
        if importable_option not in entry.options and importable_option in entry.data:
            options[importable_option] = entry.data[importable_option]
            del data[importable_option]
            modified = True

    if modified:
        hass.config_entries.async_update_entry(entry, data=data, options=options)


class HomeKit:
    """Class to handle all actions between HomeKit and Home Assistant."""

    def __init__(
        self,
        hass: HomeAssistant,
        name: str,
        port: int,
        ip_address: list[str] | str | None,
        entity_ids: Callable[[], list[str]],
        entity_config: dict[str, Any],
        homekit_mode: str,
        advertise_ips: list[str],
        entry_id: str,
        entry_title: str,
        devices: list[str] | None = None,
        unique_linked_sensors: bool = False,
    ) -> None:
        """Initialize a HomeKit object."""
        self.hass = hass
        self._name = name
        self._port = port
        self._ip_address = ip_address
        # What to bridge, or the one entity to pair: Apple Home decides
        self._entity_ids = entity_ids
        # The options as set, and with what is filled in from the device
        self._entity_config = entity_config
        self._config: defaultdict[str, dict[str, Any]] = defaultdict(
            dict, deepcopy(entity_config)
        )
        self._advertise_ips = advertise_ips
        self._entry_id = entry_id
        self._entry_title = entry_title
        self._homekit_mode = homekit_mode
        self._devices = devices or []
        self._unique_linked_sensors = unique_linked_sensors
        self.aid_storage: AccessoryAidStorage | None = None
        self.iid_storage: AccessoryIIDStorage | None = None
        self.status = STATUS_READY
        self._changed_while_starting: set[str] = set()
        # Set once a start finished or gave up
        self._starting: asyncio.Event | None = None
        self.driver: HomeDriver | None = None
        self.bridge: HomeBridge | None = None
        self._reset_lock = asyncio.Lock()
        # Entities the bridge should share but could not add, already logged
        self.not_added: set[str] = set()
        self._cancel_reload_dispatcher: CALLBACK_TYPE | None = None
        self._cancel_wait_supported: CALLBACK_TYPE | None = None
        # True while running the first ever start of this entry (no
        # persisted pairing state yet); accessory mode uses it to tell a
        # brand new entry from one that predates the HeaterCooler.
        self._first_ever_start = False

    @callback
    def _async_set_status(self, status: int) -> None:
        """Set the status of the driver and tell the Apple Home page."""
        self.status = status
        async_dispatcher_send(self.hass, SIGNAL_STATUS_CHANGED, self._entry_id)

    def setup(self, async_zeroconf_instance: AsyncZeroconf, uuid: str) -> bool:
        """Set up bridge and accessory driver.

        Returns True if data was loaded from disk

        Returns False if the persistent data was not loaded
        """
        assert self.iid_storage is not None
        persist_file = get_persist_fullpath_for_entry_id(self.hass, self._entry_id)
        self.driver = HomeDriver(
            self.hass,
            self._entry_id,
            self._name,
            self._entry_title,
            loop=self.hass.loop,
            address=self._ip_address,
            port=self._port,
            persist_file=persist_file,
            advertised_address=self._advertise_ips,
            async_zeroconf_instance=async_zeroconf_instance,
            zeroconf_server=f"{uuid}-hap.local.",
            loader=get_loader(),
            iid_storage=self.iid_storage,
        )
        # If we do not load the mac address will be wrong
        # as pyhap uses a random one until state is restored
        if os.path.exists(persist_file):
            self.driver.load()
            return True

        # If there is no persist file, we need to generate a mac
        self.driver.state.mac = pyhap_util.generate_mac()
        return False

    async def async_reset_accessories(self, entity_ids: Iterable[str]) -> None:
        """Reset the accessory to load the latest configuration."""
        _LOGGER.debug("Resetting accessories: %s", entity_ids)
        async with self._reset_lock:
            if not self.bridge:
                # For accessory mode reset and reload are the same
                await self._async_reload_accessories_in_accessory_mode(entity_ids)
                return
            await self._async_reset_accessories_in_bridge_mode(entity_ids)

    async def async_reload_accessories(self, entity_ids: Iterable[str]) -> None:
        """Reload the accessory to load the latest configuration."""
        _LOGGER.debug("Reloading accessories: %s", entity_ids)
        async with self._reset_lock:
            if not self.bridge:
                await self._async_reload_accessories_in_accessory_mode(entity_ids)
                return
            await self._async_reload_accessories_in_bridge_mode(entity_ids)

    @callback
    def _async_shutdown_accessory(self, accessory: HomeAccessory) -> None:
        """Shutdown an accessory."""
        assert self.driver is not None
        accessory.async_stop()
        # Deallocate the IIDs for the accessory
        iid_manager = accessory.iid_manager
        services: list[Service] = accessory.services
        for service in services:
            iid_manager.remove_obj(service)
            characteristics: list[Characteristic] = service.characteristics
            for char in characteristics:
                iid_manager.remove_obj(char)

    async def _async_reload_accessories_in_accessory_mode(
        self, entity_ids: Iterable[str]
    ) -> None:
        """Reset accessories in accessory mode."""
        assert self.driver is not None

        acc = cast(HomeAccessory, self.driver.accessory)
        if acc.entity_id not in entity_ids:
            return
        if not (state := self.hass.states.get(acc.entity_id)):
            _LOGGER.warning(
                "The underlying entity %s disappeared during reload", acc.entity_id
            )
            return
        self._async_shutdown_accessory(acc)
        if new_acc := self._async_create_single_accessory([state]):
            self.driver.accessory = new_acc
            new_acc.run()
            self._async_update_accessories_hash()
        else:
            # Started again, it waits until the entity is supported
            self.hass.config_entries.async_schedule_reload(self._entry_id)

    def _async_remove_accessories_by_entity_id(
        self, entity_ids: Iterable[str]
    ) -> list[str]:
        """Remove accessories by entity id."""
        assert self.aid_storage is not None
        assert self.bridge is not None
        removed: list[str] = []
        acc: HomeAccessory | None
        for entity_id in entity_ids:
            # A lookup must not allocate; an allocation marks the entity as
            # previously bridged, which would suppress the automatic routing.
            aid = self.aid_storage.get_allocated_aid_for_entity_id(entity_id)
            if aid is None or aid not in self.bridge.accessories:
                continue
            if acc := self.async_remove_bridge_accessory(aid):
                self._async_shutdown_accessory(acc)
                removed.append(entity_id)
        return removed

    async def _async_reset_accessories_in_bridge_mode(
        self, entity_ids: Iterable[str]
    ) -> None:
        """Reset accessories in bridge mode."""
        if not (removed := self._async_remove_accessories_by_entity_id(entity_ids)):
            _LOGGER.debug("No accessories to reset in bridge mode for: %s", entity_ids)
            return
        # With a reset, we need to remove the accessories,
        # and force config change so iCloud deletes them from
        # the database.
        assert self.driver is not None
        self._async_update_accessories_hash()
        await asyncio.sleep(_HOMEKIT_CONFIG_UPDATE_TIME)
        await self._async_recreate_removed_accessories_in_bridge_mode(removed)

    async def _async_reload_accessories_in_bridge_mode(
        self, entity_ids: Iterable[str]
    ) -> None:
        """Reload accessories in bridge mode."""
        removed = self._async_remove_accessories_by_entity_id(entity_ids)
        await self._async_recreate_removed_accessories_in_bridge_mode(removed)

    async def _async_recreate_removed_accessories_in_bridge_mode(
        self, removed: list[str]
    ) -> None:
        """Recreate removed accessories in bridge mode."""
        for entity_id in removed:
            if not (state := self.hass.states.get(entity_id)):
                _LOGGER.warning(
                    "The underlying entity %s disappeared during reload", entity_id
                )
                continue
            if acc := self.add_bridge_accessory(state):
                acc.run()
        self._async_update_accessories_hash()

    @callback
    def _async_update_accessories_hash(self) -> bool:
        """Update the accessories hash."""
        assert self.driver is not None
        return self.driver.async_update_accessories_hash()

    def add_bridge_accessory(self, state: State) -> HomeAccessory | None:
        """Try adding accessory to bridge if configured beforehand."""
        assert self.driver is not None

        if self._would_exceed_max_devices(state.entity_id):
            self._async_set_not_added(state.entity_id, True)
            return None

        assert self.aid_storage is not None
        assert self.bridge is not None
        conf = self._config.get(state.entity_id, {}).copy()
        # Must run before the aid is allocated below so a never bridged
        # entity is still recognizable as new.
        pending_type = async_resolve_accessory_type(
            self.aid_storage, state, conf, allow_auto=True
        )
        newly_allocated = not self.aid_storage.entity_is_allocated(state.entity_id)
        aid = self.aid_storage.get_or_allocate_aid_for_entity_id(state.entity_id)
        # If an accessory cannot be created or added due to an exception
        # of any kind (usually in pyhap) it should not prevent
        # the rest of the accessories from being created
        try:
            acc = get_accessory(self.hass, self.driver, state, aid, conf)
            if acc is not None:
                self.bridge.add_accessory(acc)
                if pending_type:
                    self.aid_storage.async_set_accessory_type(
                        state.entity_id, pending_type
                    )
                self._async_set_not_added(state.entity_id, False)
                return acc
        except Exception:
            _LOGGER.exception(
                "Failed to create a HomeKit accessory for %s", state.entity_id
            )
        if newly_allocated:
            # A failed first attempt must not classify the entity as
            # existing on the next try.
            self.aid_storage.async_delete_aid_for_entity_id(state.entity_id)
        self._async_set_not_added(state.entity_id, True)
        return None

    @callback
    def _async_set_not_added(self, entity_id: str, not_added: bool) -> None:
        """Track an entity the bridge could not add, so the page shows it."""
        if (entity_id in self.not_added) == not_added:
            return
        if not_added:
            self.not_added.add(entity_id)
        else:
            self.not_added.discard(entity_id)
        if (manager := self.hass.data.get(DATA_MANAGER)) is not None:
            manager.async_notify()

    def _would_exceed_max_devices(self, name: str | None) -> bool:
        """Check if adding another devices would reach the limit and log."""
        # The bridge itself counts as an accessory
        assert self.bridge is not None
        if len(self.bridge.accessories) + 1 >= MAX_DEVICES:
            _LOGGER.warning(
                (
                    "Cannot add %s as this would exceed the %d device limit. Consider"
                    " using the filter option"
                ),
                name,
                MAX_DEVICES,
            )
            return True
        return False

    async def add_bridge_triggers_accessory(
        self, device: dr.DeviceEntry, device_triggers: list[dict[str, Any]]
    ) -> None:
        """Add device automation triggers to the bridge."""
        if self._would_exceed_max_devices(device.name):
            return

        assert self.aid_storage is not None
        assert self.bridge is not None
        aid = self.aid_storage.get_or_allocate_aid(device.id, device.id)
        # If an accessory cannot be created or added due to an exception
        # of any kind (usually in pyhap) it should not prevent
        # the rest of the accessories from being created
        config: dict[str, Any] = {}
        self._fill_config_from_device_registry_entry(device, config)
        trigger_accessory = DeviceTriggerAccessory(
            self.hass,
            self.driver,
            device.name,
            None,
            aid,
            config,
            device_id=device.id,
            device_triggers=device_triggers,
        )
        await trigger_accessory.async_attach()
        self.bridge.add_accessory(trigger_accessory)

    @callback
    def async_remove_bridge_accessory(self, aid: int) -> HomeAccessory | None:
        """Try adding accessory to bridge if configured beforehand."""
        assert self.bridge is not None
        if acc := self.bridge.accessories.pop(aid, None):
            return cast(HomeAccessory, acc)
        return None

    async def async_configure_accessories(self) -> list[State]:
        """Configure accessories for the shared entities."""
        states = [
            state
            for entity_id in self._entity_ids()
            if (state := self.hass.states.get(entity_id))
        ]
        device_lookup: dict[str, DeviceLookup] = {}
        for state in states:
            await self._async_prepare_entity(state, device_lookup)
        return states

    async def _async_prepare_entity(
        self,
        state: State,
        device_lookup: dict[str, DeviceLookup],
    ) -> None:
        """Fill the device info and linked sensors of an entity."""
        ent_reg = er.async_get(self.hass)
        if not (ent_reg_ent := ent_reg.async_get(state.entity_id)):
            return
        await self._async_set_device_info_attributes(
            ent_reg_ent, dr.async_get(self.hass), state.entity_id
        )
        if device_id := ent_reg_ent.device_id:
            if device_id not in device_lookup:
                device_lookup[device_id] = async_device_lookup(
                    ent_reg, device_id, self._unique_linked_sensors
                )
            self._async_configure_linked_sensors(
                ent_reg_ent, device_lookup[device_id], state
            )

    async def async_sync_bridged_entities(self) -> None:
        """Add and remove bridged accessories to match what Apple Home shares."""
        async with self._reset_lock:
            if self.status != STATUS_RUNNING or self.bridge is None:
                return
            entity_ids = self._entity_ids()
            desired = set(entity_ids)
            for entity_id in self.not_added - desired:
                self._async_set_not_added(entity_id, False)
            current: set[str] = set()
            changed = False
            dev_reg = dr.async_get(self.hass)
            # By the aid it runs under: the registry no longer knows a renamed
            # or removed entity by its old id
            for aid, acc in list(self.bridge.accessories.items()):
                if not isinstance(acc, HomeAccessory):
                    continue
                if not acc.entity_id:
                    # A deleted device with triggers frees its slot
                    if (
                        acc.device_id
                        and dev_reg.async_get(acc.device_id) is None
                        and (removed := self.async_remove_bridge_accessory(aid))
                    ):
                        self._async_shutdown_accessory(removed)
                        changed = True
                    continue
                if acc.entity_id in desired:
                    current.add(acc.entity_id)
                elif removed := self.async_remove_bridge_accessory(aid):
                    self._async_shutdown_accessory(removed)
                    changed = True
            device_lookup: dict[str, DeviceLookup] = {}
            for entity_id in entity_ids:
                if entity_id in current or not (
                    state := self.hass.states.get(entity_id)
                ):
                    continue
                # What was filled in when it was last shared can be outdated
                self._config[entity_id] = deepcopy(
                    self._entity_config.get(entity_id, {})
                )
                await self._async_prepare_entity(state, device_lookup)
                if acc := self.add_bridge_accessory(state):
                    acc.run()
                    changed = True
            if changed:
                self._async_update_accessories_hash()

    async def async_update_entity_config(
        self, entity_config: dict[str, dict[str, Any]]
    ) -> None:
        """Apply changed entity options, reloading only the affected accessories."""
        old_config, self._entity_config = self._entity_config, entity_config
        changed = {
            entity_id
            for entity_id in old_config.keys() | entity_config.keys()
            if old_config.get(entity_id) != entity_config.get(entity_id)
        }
        if not changed:
            return
        device_lookup: dict[str, DeviceLookup] = {}
        for entity_id in changed:
            self._config[entity_id] = deepcopy(entity_config.get(entity_id, {}))
            if state := self.hass.states.get(entity_id):
                await self._async_prepare_entity(state, device_lookup)
        if self.status == STATUS_RUNNING:
            await self.async_reload_accessories(changed)
            # Reloading only recreates accessories, so try the ones it could not add
            if not changed.isdisjoint(self.not_added):
                await self.async_sync_bridged_entities()
        elif self.start_stalled:
            # Options that made its entity unsupported can be fixed now; every
            # entry hears of every entity, so only its own counts
            if not changed.isdisjoint(self._entity_ids()):
                self.hass.config_entries.async_schedule_reload(self._entry_id)
        elif self.status == STATUS_WAIT:
            self._changed_while_starting |= changed

    @property
    def start_stalled(self) -> bool:
        """Return if it waits to start, for an entity missing or unsupported."""
        return self._cancel_wait_supported is not None

    async def async_start(self, *args: Any) -> None:
        """Load storage and start."""
        if self.status != STATUS_READY:
            return
        self._starting = asyncio.Event()
        try:
            await self._async_start()
        finally:
            self._starting.set()

    async def _async_start(self) -> None:
        self._async_set_status(STATUS_WAIT)
        self._cancel_reload_dispatcher = async_dispatcher_connect(
            self.hass,
            SIGNAL_RELOAD_ENTITIES.format(self._entry_id),
            self.async_reload_accessories,
        )
        async_zc_instance = await zeroconf.async_get_async_instance(self.hass)
        uuid = await instance_id.async_get(self.hass)
        # The copies Apple Home keeps, which renames change too
        manager = self.hass.data[DATA_MANAGER]
        self.aid_storage = await manager.async_aid_storage(self._entry_id)
        self.iid_storage = await manager.async_iid_storage(self._entry_id)
        loaded_from_disk = await self.hass.async_add_executor_job(
            self.setup, async_zc_instance, uuid
        )
        assert self.driver is not None
        self._first_ever_start = not loaded_from_disk

        if not await self._async_create_accessories():
            return
        # Stopped while starting, like when its entry is removed or reloaded
        if self.status != STATUS_WAIT:
            self._async_stop_accessories()
            return
        self._async_register_bridge()
        _LOGGER.debug("Driver start for %s", self._name)
        await self.driver.async_start()
        if not loaded_from_disk:
            # If the state was not loaded from disk, it means this is the
            # first time the bridge is ever starting up. In this case, we
            # need to make sure its persisted to disk.
            async with self.hass.data[PERSIST_LOCK_DATA]:
                await self.hass.async_add_executor_job(self.driver.persist)
        if self.status != STATUS_WAIT:
            await self.driver.async_stop()
            return
        # The pairing state is persisted now, so later reloads treat the
        # entry as existing.
        self._first_ever_start = False
        self._async_set_status(STATUS_RUNNING)
        # The accessories may have been made before these options changed
        if changed := self._changed_while_starting:
            self._changed_while_starting = set()
            await self.async_reload_accessories(changed)

        if self.driver.state.paired:
            return
        self._async_show_setup_message()

    @callback
    def _async_stop_accessories(self) -> None:
        """Stop the accessories a start made, which the driver never ran."""
        assert self.driver is not None
        if self.bridge is not None:
            accessories = list(self.bridge.accessories.values())
        else:
            accessories = [self.driver.accessory] if self.driver.accessory else []
        for accessory in accessories:
            if isinstance(accessory, HomeAccessory):
                accessory.async_stop()

    @callback
    def _async_show_setup_message(self) -> None:
        """Show the pairing setup message."""
        assert self.driver is not None

        async_show_setup_message(
            self.hass,
            self._entry_id,
            accessory_friendly_name(self._entry_title, self.driver.accessory),
            self.driver.state.pincode,
            self.driver.accessory.xhm_uri(),
        )

    @callback
    def async_unpair(self) -> None:
        """Remove all pairings for an accessory so it can be repaired."""
        assert self.driver is not None

        state = self.driver.state
        for client_uuid in list(state.paired_clients):
            # We need to check again since removing a single client
            # can result in removing all the clients that the client
            # granted access to if it was an admin, otherwise
            # remove_paired_client can generate a KeyError
            if client_uuid in state.paired_clients:
                state.remove_paired_client(client_uuid)
        self.driver.async_persist()
        self.driver.async_update_advertisement()
        self._async_show_setup_message()
        async_dispatcher_send(self.hass, SIGNAL_STATUS_CHANGED, self._entry_id)

    @callback
    def _async_register_bridge(self) -> None:
        """Register bridge as device for homekit_controller exclusion."""
        assert self.driver is not None
        dev_reg = dr.async_get(self.hass)
        formatted_mac = dr.format_mac(self.driver.state.mac)
        # Connections and identifiers are both used here.
        #
        # connections exists so homekit_controller can know the
        # virtual mac address of the bridge and know to not offer
        # it via discovery.
        #
        # identifiers is used as well since the virtual mac may change
        # because it will not survive manual pairing resets (deleting state file)
        # which we have trained users to do over the past few years
        # because this was the way you had to fix homekit when pairing
        # failed.
        #
        connection = (dr.CONNECTION_NETWORK_MAC, formatted_mac)
        identifier = (DOMAIN, self._entry_id, BRIDGE_SERIAL_NUMBER)
        self._async_purge_old_bridges(dev_reg, identifier, connection)
        accessory_type = type(self.driver.accessory).__name__
        dev_reg.async_get_or_create(
            config_entry_id=self._entry_id,
            identifiers={
                identifier  # type: ignore[arg-type]
            },  # this needs to be migrated as a 2 item tuple at some point
            connections={connection},
            manufacturer=MANUFACTURER,
            name=accessory_friendly_name(self._entry_title, self.driver.accessory),
            model=accessory_type,
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    @callback
    def _async_purge_old_bridges(
        self,
        dev_reg: dr.DeviceRegistry,
        identifier: tuple[str, str, str],
        connection: tuple[str, str],
    ) -> None:
        """Purge bridges that exist from failed pairing or manual resets."""
        devices_to_purge = [
            entry.id
            for entry in dr.async_entries_for_config_entry(dev_reg, self._entry_id)
            if (
                identifier not in entry.identifiers  # type: ignore[comparison-overlap]
                or connection not in entry.connections  # type: ignore[unreachable]
            )
        ]

        for device_id in devices_to_purge:
            dev_reg.async_remove_device(device_id)

    @callback
    def _async_create_single_accessory(
        self, entity_states: list[State]
    ) -> HomeAccessory | None:
        """Create a single HomeKit accessory (accessory mode)."""
        assert self.driver is not None

        if not entity_states:
            _LOGGER.error(
                "HomeKit %s cannot startup: entity not available: %s",
                self._name,
                self._entity_ids(),
            )
            if entity_ids := self._entity_ids():
                self._async_wait_until_supported(
                    entity_ids[0], None, self._config.get(entity_ids[0], {}).copy()
                )
            return None
        state = entity_states[0]
        conf = self._config.get(state.entity_id, {}).copy()
        # Accessory mode has no aid allocation to tell new from existing,
        # so only a brand new pairing picks its type automatically; anything
        # else keeps its current accessory.
        assert self.aid_storage is not None
        pending_type = async_resolve_accessory_type(
            self.aid_storage, state, conf, allow_auto=self._first_ever_start
        )
        acc = get_accessory(self.hass, self.driver, state, STANDALONE_AID, conf)
        if acc is None:
            _LOGGER.error(
                "HomeKit %s cannot startup: entity not supported: %s",
                self._name,
                state.entity_id,
            )
            self._async_wait_until_supported(state.entity_id, state, conf)
            return None
        if pending_type:
            self.aid_storage.async_set_accessory_type(state.entity_id, pending_type)
        return acc

    @callback
    def _async_wait_until_supported(
        self, entity_id: str, state_seen: State | None, conf: dict[str, Any]
    ) -> None:
        """Start again once the entity is there, and one HomeKit supports.

        A media player can tell its device class or controls only later.
        """

        @callback
        def _async_start_if_supported(state: State) -> None:
            # With the options as they are now, which can have been fixed
            if get_accessory_type(state, self._config.get(state.entity_id, conf)):
                self._async_stop_waiting_until_supported()
                self.hass.config_entries.async_schedule_reload(self._entry_id)

        @callback
        def _state_changed(event: Event[EventStateChangedData]) -> None:
            new_state = event.data["new_state"]
            old_state = event.data["old_state"]
            if new_state is None:
                return
            # Only what decides the accessory, as the lookup logs each time
            if old_state is not None and all(
                old_state.attributes.get(attr) == new_state.attributes.get(attr)
                for attr in RELOAD_ON_CHANGE_ATTRS
            ):
                return
            _async_start_if_supported(new_state)

        self._async_stop_waiting_until_supported()
        # Stopped while it started, so nothing is to start again
        if self.status != STATUS_WAIT:
            return
        self._cancel_wait_supported = async_track_state_change_event(
            self.hass, [entity_id], _state_changed
        )
        # It may have come or changed while the start looked at an older state
        if (state := self.hass.states.get(entity_id)) is not None and (
            state_seen is None or state.attributes != state_seen.attributes
        ):
            _async_start_if_supported(state)

    @callback
    def _async_stop_waiting_until_supported(self) -> None:
        if self._cancel_wait_supported:
            self._cancel_wait_supported()
            self._cancel_wait_supported = None

    async def _async_create_bridge_accessory(
        self, entity_states: Iterable[State]
    ) -> HomeAccessory:
        """Create a HomeKit bridge with accessories. (bridge mode)."""
        assert self.driver is not None

        self.bridge = HomeBridge(self.hass, self.driver, self._name)
        for state in entity_states:
            self.add_bridge_accessory(state)
        if self._devices:
            await self._async_add_trigger_accessories()
        return self.bridge

    async def _async_add_trigger_accessories(self) -> None:
        """Add devices with triggers to the bridge."""
        dev_reg = dr.async_get(self.hass)
        valid_device_ids = []
        for device_id in self._devices:
            device = dev_reg.async_get(device_id)
            if device is None:
                _LOGGER.warning(
                    (
                        "HomeKit %s cannot add device %s because it is missing from the"
                        " device registry"
                    ),
                    self._name,
                    device_id,
                )
            elif isinstance(device, dr.ChildDeviceEntry):
                _LOGGER.warning(
                    (
                        "HomeKit %s cannot add device %s because a child device cannot"
                        " be a HomeKit accessory"
                    ),
                    self._name,
                    device_id,
                )
            else:
                # A main or composite device is a valid HomeKit accessory
                valid_device_ids.append(device_id)
        for device_id, device_triggers in (
            await device_automation.async_get_device_automations(
                self.hass,
                device_automation.DeviceAutomationType.TRIGGER,
                valid_device_ids,
            )
        ).items():
            device = dev_reg.async_get(device_id, include_child_devices=False)
            assert device is not None
            valid_device_triggers: list[dict[str, Any]] = []
            for trigger in device_triggers:
                try:
                    validated_trigger = await async_validate_trigger_config(
                        self.hass, trigger
                    )
                except (probatio.Invalid, InvalidDeviceAutomationConfig) as ex:
                    _LOGGER.debug(
                        (
                            "%s: cannot add unsupported trigger %s because it requires"
                            " additional inputs which are not supported by HomeKit: %s"
                        ),
                        self._name,
                        trigger,
                        ex,
                    )
                    continue
                except Exception:
                    # A bug in the validator of an integration
                    _LOGGER.exception(
                        "%s: Unexpected error validating trigger %s",
                        self._name,
                        trigger,
                    )
                    continue
                valid_device_triggers.append(validated_trigger)
            await self.add_bridge_triggers_accessory(device, valid_device_triggers)

    async def _async_create_accessories(self) -> bool:
        """Create the accessories."""
        assert self.driver is not None

        entity_states = await self.async_configure_accessories()
        if self._homekit_mode == HOMEKIT_MODE_ACCESSORY:
            acc = self._async_create_single_accessory(entity_states)
        else:
            acc = await self._async_create_bridge_accessory(entity_states)

        if acc is None:
            return False
        # No need to load/persist as we do it in setup
        self.driver.accessory = acc
        return True

    async def async_stop(self, *args: Any) -> None:
        """Stop the accessory driver."""
        # The dispatcher is connected before the start can bail out early.
        if self._cancel_reload_dispatcher:
            self._cancel_reload_dispatcher()
            self._cancel_reload_dispatcher = None
        self._async_stop_waiting_until_supported()
        # Starting checks for this and gives up, and whoever stops it waits
        # for that, before its storage is used by the next start
        if self._starting is not None and not self._starting.is_set():
            if self.status == STATUS_WAIT:
                self._async_set_status(STATUS_STOPPED)
            await self._starting.wait()
        # One that ran by then stops as usual
        if self.status == STATUS_RUNNING:
            async with self._reset_lock:
                self._async_set_status(STATUS_STOPPED)
                _LOGGER.debug("Driver stop for %s", self._name)
                if self.driver:
                    await self.driver.async_stop()

    @callback
    def _async_configure_linked_sensors(
        self, ent_reg_ent: er.RegistryEntry, lookup: DeviceLookup, state: State
    ) -> None:
        config = self._config[state.entity_id]
        for key, value in linked_sensors(ent_reg_ent, lookup, state).items():
            config.setdefault(key, value)

    async def _async_set_device_info_attributes(
        self,
        ent_reg_ent: er.RegistryEntry,
        dev_reg: dr.DeviceRegistry,
        entity_id: str,
    ) -> None:
        """Set attributes that will be used for homekit device info."""
        ent_cfg = self._config[entity_id]
        if ent_reg_ent.device_id:
            dev_reg_ent = dev_reg.async_get(ent_reg_ent.device_id)
            if isinstance(dev_reg_ent, dr.ChildDeviceEntry):
                # A child device has no hardware info of its own; use the parent's
                dev_reg_ent = dev_reg.async_get(
                    dev_reg_ent.parent_device_id, include_child_devices=False
                )
            if dev_reg_ent is not None:
                self._fill_config_from_device_registry_entry(dev_reg_ent, ent_cfg)
        if ATTR_MANUFACTURER not in ent_cfg:
            try:
                integration = await async_get_integration(
                    self.hass, ent_reg_ent.platform
                )
                ent_cfg[ATTR_INTEGRATION] = integration.name
            except IntegrationNotFound:
                ent_cfg[ATTR_INTEGRATION] = ent_reg_ent.platform

    def _fill_config_from_device_registry_entry(
        self, device_entry: dr.DeviceEntry, config: dict[str, Any]
    ) -> None:
        """Populate a config dict from the registry."""
        if device_entry.manufacturer:
            config[ATTR_MANUFACTURER] = device_entry.manufacturer
        if device_entry.model:
            config[ATTR_MODEL] = device_entry.model
        if device_entry.sw_version:
            config[ATTR_SW_VERSION] = device_entry.sw_version
        if device_entry.hw_version:
            config[ATTR_HW_VERSION] = device_entry.hw_version
        if entry := self.hass.config_entries.async_get_entry(
            device_entry.config_entry_id
        ):
            config[ATTR_INTEGRATION] = entry.domain


class HomeKitPairingQRView(HomeAssistantView):
    """Display the homekit pairing code at a protected url."""

    url = "/api/homekit/pairingqr"
    name = "api:homekit:pairingqr"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Retrieve the pairing QRCode image."""
        if not request.query_string:
            raise Unauthorized
        entry_id, secret = request.query_string.split("-")
        hass = request.app[KEY_HASS]
        entry_data: HomeKitEntryData | None
        if (
            not (entry := hass.config_entries.async_get_entry(entry_id))
            or not (entry_data := getattr(entry, "runtime_data", None))
            or not secret
            or not entry_data.pairing_qr_secret
            or secret != entry_data.pairing_qr_secret
        ):
            raise Unauthorized
        return web.Response(
            body=entry_data.pairing_qr,
            content_type="image/svg+xml",
        )
