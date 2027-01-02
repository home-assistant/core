"""Support for AVM FRITZ!Box classes."""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any, TypedDict, cast, override
from xml.etree.ElementTree import ParseError

import aiohttp
from fritzconnection import FritzConnection
from fritzconnection.core.exceptions import FritzActionError, FritzConnectionException
from fritzconnection.lib.fritzcall import FritzCall
from fritzconnection.lib.fritzhosts import FritzHosts
from fritzconnection.lib.fritzstatus import FritzStatus
from fritzconnection.lib.fritzwlan import FritzGuestWLAN
from requests.exceptions import RequestException
import xmltodict

from homeassistant.components.device_tracker import (
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import slugify
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.json import JsonArrayType, JsonObjectType

from .const import (
    CONF_OLD_DISCOVERY,
    DEFAULT_CONF_FEATURE_DEVICE_TRACKING,
    DEFAULT_CONF_OLD_DISCOVERY,
    DEFAULT_HOST,
    DEFAULT_SSL,
    DEFAULT_USERNAME,
    DOMAIN,
    FRITZ_AUTH_EXCEPTIONS,
    FRITZ_EXCEPTIONS,
    LOGGER,
    SCAN_INTERVAL,
    MeshRoles,
)
from .helpers import ha_is_stopping, normalize_version
from .models import (
    ConnectionInfo,
    Device,
    FritzDevice,
    HostAttributes,
    HostInfo,
    Interface,
    LinkInfo,
)
from .profile import (
    DEFAULT_PROFILE_NAMES,
    DEFAULT_PROFILE_UID,
    GUEST_PROFILE_UID,
    FritzProfileBlockedError,
    FritzProfileClient,
    FritzProfileData,
    FritzProfileUnsupportedError,
)

FRITZ_DATA_KEY: HassKey[FritzData] = HassKey(DOMAIN)

type FritzConfigEntry = ConfigEntry[AvmWrapper]


@dataclass
class FritzData:
    """Storage class for platform global data."""

    link_sensors: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    tracked: dict[str, set[str]] = field(default_factory=dict)
    profile_switches: dict[str, set[str]] = field(default_factory=dict)
    profile_selects: dict[str, set[str]] = field(default_factory=dict)
    wol_buttons: dict[str, set[str]] = field(default_factory=dict)


class ClassSetupMissing(Exception):
    """Raised when a Class func is called before setup."""

    def __init__(self) -> None:
        """Init custom exception."""
        super().__init__("Function called before Class setup")


class UpdateCoordinatorDataType(TypedDict):
    """Update coordinator data type."""

    call_deflections: dict[int, dict]
    entity_states: dict[str, StateType | bool]
    wifi_networks: dict[int, dict[str, Any]]
    guest_wifi: int | None
    port_mappings: dict[int, dict[str, Any]]


def _empty_profile_data() -> FritzProfileData:
    """Return an empty profile data structure."""
    return {
        "profiles": {},
        "mac_to_landevice": {},
        "mac_to_profile": {},
        "guest_macs": set(),
    }


class FritzProfileCoordinator(DataUpdateCoordinator[FritzProfileData]):
    """Coordinator for optional FRITZ!Box REST access profile polling."""

    config_entry: FritzConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: FritzConfigEntry,
        avm_wrapper: FritzBoxTools,
        client: FritzProfileClient,
    ) -> None:
        """Initialize the profile coordinator."""
        super().__init__(
            hass=hass,
            logger=LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}-{avm_wrapper.host}-profile-coordinator",
            update_interval=timedelta(seconds=SCAN_INTERVAL),
        )
        self._avm_wrapper = avm_wrapper
        self._client = client
        self._op_lock = asyncio.Lock()
        self._profiles_supported = True
        self._auth_failed = False
        self.data = _empty_profile_data()

    @property
    def profiles_supported(self) -> bool:
        """Return whether the FRITZ!Box supports the profile REST API."""
        return self._profiles_supported

    @property
    def _auth_issue_id(self) -> str:
        """Return repair issue ID for REST profile authentication errors."""
        return f"profile_auth_failed_{self.config_entry.entry_id}"

    def _create_auth_issue(self) -> None:
        """Create an error repair issue when REST profile authentication fails."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._auth_issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="profile_auth_failed",
            translation_placeholders={"host": self._avm_wrapper.host},
        )

    def _delete_auth_issue(self) -> None:
        """Delete the REST profile authentication repair issue if present."""
        ir.async_delete_issue(self.hass, DOMAIN, self._auth_issue_id)

    @override
    async def _async_update_data(self) -> FritzProfileData:
        """Fetch access profiles and per-device assignments via REST API."""
        if (
            not self._avm_wrapper.device_discovery_enabled
            or "X_AVM-DE_HostFilter1" not in self._avm_wrapper.connection.services
        ):
            self._profiles_supported = False
            self.update_interval = None
            return _empty_profile_data()

        if not self._profiles_supported:
            return _empty_profile_data()

        if self._avm_wrapper.mesh_role is MeshRoles.SLAVE:
            return _empty_profile_data()

        if self._auth_failed:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="profile_auth_failed",
                translation_placeholders={"host": self._avm_wrapper.host},
            )

        async with self._op_lock:
            try:
                profile_data = await self._client.async_load_device_profiles()
            except FritzProfileUnsupportedError as ex:
                LOGGER.debug(
                    "Access profiles REST API is not supported by %s: %s",
                    self._avm_wrapper.host,
                    ex,
                )
                self._profiles_supported = False
                self.update_interval = None
                return _empty_profile_data()
            except PermissionError as ex:
                self._auth_failed = True
                self.update_interval = None
                self._create_auth_issue()
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="profile_auth_failed",
                    translation_placeholders={"host": self._avm_wrapper.host},
                ) from ex
            except (
                FritzProfileBlockedError,
                aiohttp.ClientError,
                TimeoutError,
                OSError,
                TypeError,
                ValueError,
                ParseError,
            ) as ex:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="profile_update_failed",
                    translation_placeholders={"error": str(ex)},
                ) from ex

            self._delete_auth_issue()
            return {
                "profiles": profile_data["profiles"],
                "mac_to_profile": {
                    dr.format_mac(mac): uid
                    for mac, uid in profile_data["mac_to_profile"].items()
                },
                "mac_to_landevice": {
                    dr.format_mac(mac): uid
                    for mac, uid in profile_data["mac_to_landevice"].items()
                },
                "guest_macs": {
                    dr.format_mac(mac) for mac in profile_data["guest_macs"]
                },
            }

    async def async_set_device_profile(
        self, formatted_mac: str, landevice_uid: str, profile_id: str
    ) -> None:
        """Set device access profile via REST API and update local state."""
        async with self._op_lock:
            try:
                await self._client.async_set_device_profile(landevice_uid, profile_id)
            except PermissionError as ex:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="error_set_device_profile_auth",
                ) from ex
            except (
                FritzProfileBlockedError,
                aiohttp.ClientError,
                TimeoutError,
                OSError,
                TypeError,
                ValueError,
                ParseError,
            ) as ex:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="error_set_device_profile",
                ) from ex

            updated_profiles = dict(self.data["mac_to_profile"])
            updated_profiles[formatted_mac] = profile_id
            self.async_set_updated_data(
                {
                    **self.data,
                    "mac_to_profile": updated_profiles,
                }
            )

    @override
    async def async_shutdown(self) -> None:
        """Stop polling, drain pending operations, delete issue, and log out SID."""
        await super().async_shutdown()
        async with self._op_lock:
            self._delete_auth_issue()
            await self._client.async_close()


class FritzConnectionCached(FritzConnection):  # type: ignore[misc]
    """FritzConnection with cached call action."""

    _call_cache: dict[str, dict[str, Any]]

    def clear_cache(self) -> None:
        """Clear cached calls."""
        self._call_cache = {}
        LOGGER.debug("Cleared FritzConnection call action cache")

    def call_action(
        self,
        service_name: str,
        action_name: str,
        *,
        arguments: dict | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Call action with cached services. Only get actions are cached."""
        if not action_name.lower().startswith(("get", "x_avm-de_get")):
            return super().call_action(  # type: ignore[no-any-return]
                service_name, action_name, arguments=arguments, **kwargs
            )

        if not hasattr(self, "_call_cache"):
            self._call_cache = {}

        kwargs_key = ",".join(f"{k}={v!r}" for k, v in sorted(kwargs.items()))

        cache_key = slugify(f"{service_name}:{action_name}:{arguments}:{kwargs_key}")
        if (result := self._call_cache.get(cache_key)) is not None:
            LOGGER.debug("Using cached result for %s %s", service_name, action_name)
            return result

        result = super().call_action(
            service_name, action_name, arguments=arguments, **kwargs
        )
        self._call_cache[cache_key] = result
        return result  # type: ignore[no-any-return]


class FritzBoxTools(DataUpdateCoordinator[UpdateCoordinatorDataType]):
    """FritzBoxTools class."""

    config_entry: FritzConfigEntry
    connection: FritzConnectionCached
    fritz_guest_wifi: FritzGuestWLAN
    fritz_hosts: FritzHosts
    fritz_status: FritzStatus
    fritz_call: FritzCall

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: FritzConfigEntry,
        password: str,
        port: int,
        username: str = DEFAULT_USERNAME,
        host: str = DEFAULT_HOST,
        use_tls: bool = DEFAULT_SSL,
        device_discovery_enabled: bool = DEFAULT_CONF_FEATURE_DEVICE_TRACKING,
    ) -> None:
        """Initialize FritzboxTools class."""
        super().__init__(
            hass=hass,
            config_entry=config_entry,
            logger=LOGGER,
            name=f"{DOMAIN}-{host}-coordinator",
            update_interval=timedelta(seconds=SCAN_INTERVAL),
        )

        self._devices: dict[str, FritzDevice] = {}
        self._options: Mapping[str, Any] | None = None
        self._unique_id: str | None = None
        self.host = host
        self.mesh_role = MeshRoles.NONE
        self.mesh_wifi_uplink = False
        self.device_conn_type: str | None = None
        self.device_is_router: bool = False
        self.hosts: dict[str, Device] | None = None
        self.password = password
        self.port = port
        self.username = username
        self.use_tls = use_tls
        self.device_discovery_enabled = device_discovery_enabled
        self.has_call_deflections: bool = False
        self.has_guest_wifi: bool = False
        self._model: str | None = None
        self._current_firmware: str | None = None
        self._latest_firmware: str | None = None
        self._update_available: bool = False
        self._release_url: str | None = None
        self._entity_update_functions: dict[
            str, Callable[[FritzStatus, StateType], Any]
        ] = {}
        self._wifi_network_indexes: set[int] = set()
        self._guest_wifi_registered = False
        self._port_mapping_indexes: set[int] = set()
        self._mesh_topology_raw: JsonObjectType | None = None
        self._hosts_attributes_raw: JsonArrayType | None = None
        self._profile_coordinator: FritzProfileCoordinator | None = None
        self._guest_wlan_macs: set[str] = set()

    async def _async_resolve_https_port(self) -> int:
        """Resolve the FRITZ!Box HTTPS web UI port via TR-064."""
        if "X_AVM-DE_RemoteAccess1" in self.connection.services:
            try:
                remote_info = await self.hass.async_add_executor_job(
                    partial(
                        self.connection.call_action,
                        "X_AVM-DE_RemoteAccess:1",
                        "GetInfo",
                    )
                )
                if remote_port := int(remote_info.get("NewPort") or 0):
                    return remote_port
            except (*FRITZ_EXCEPTIONS, RequestException, ValueError, TypeError):
                LOGGER.debug("Using default HTTPS port 443 for profile REST API")
        return 443

    async def async_setup(self, options: Mapping[str, Any] | None = None) -> None:
        """Wrap up FritzboxTools class setup."""
        self._options = options
        await self.hass.async_add_executor_job(self.setup)

        https_port = await self._async_resolve_https_port()
        profile_client = FritzProfileClient(
            host=self.host,
            port=https_port,
            username=self.username,
            password=self.password,
            session=async_get_clientsession(self.hass, verify_ssl=False),
            ssl_context=False,
        )
        self._profile_coordinator = FritzProfileCoordinator(
            hass=self.hass,
            config_entry=self.config_entry,
            avm_wrapper=self,
            client=profile_client,
        )

        fritz_data = self.hass.data[FRITZ_DATA_KEY]
        fritz_data.link_sensors[self.unique_id] = {}
        fritz_data.tracked[self.unique_id] = set()
        fritz_data.profile_switches[self.unique_id] = set()
        fritz_data.profile_selects[self.unique_id] = set()
        fritz_data.wol_buttons[self.unique_id] = set()

        device_registry = dr.async_get(self.hass)
        device_registry.async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            configuration_url=f"http://{self.host}",
            connections={(dr.CONNECTION_NETWORK_MAC, self.mac)},
            identifiers={(DOMAIN, self.unique_id)},
            manufacturer="FRITZ!",
            model=self.model,
            name=self.config_entry.title,
            sw_version=self.current_firmware,
        )
        self.connection.clear_cache()

    def setup(self) -> None:
        """Set up FritzboxTools class."""

        self.connection = FritzConnectionCached(
            address=self.host,
            port=self.port,
            user=self.username,
            password=self.password,
            use_tls=self.use_tls,
            timeout=60.0,
            pool_maxsize=30,
            redact_debug_log=True,
        )

        LOGGER.debug(
            "detected services on %s %s",
            self.host,
            list(self.connection.services.keys()),
        )

        self.fritz_hosts = FritzHosts(fc=self.connection)
        self.fritz_guest_wifi = FritzGuestWLAN(fc=self.connection)
        self.fritz_status = FritzStatus(fc=self.connection)
        self.fritz_call = FritzCall(fc=self.connection)
        try:
            info = self.fritz_status.get_device_info()
        except ParseError as ex:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="error_parse_device_info",
            ) from ex

        LOGGER.debug(
            "gathered device info of %s %s",
            self.host,
            {
                **vars(info),
                "NewDeviceLog": "***omitted***",
                "device_log": "***omitted***",
                "NewSerialNumber": "***omitted***",
                "serial_number": "***omitted***",
            },
        )

        if not self._unique_id:
            self._unique_id = info.serial_number

        self._model = info.model_name
        self._current_firmware = normalize_version(info.software_version)

        (
            _,
            self._update_available,
            self._latest_firmware,
            self._release_url,
        ) = self._update_device_info()

        if self.fritz_status.has_wan_support:
            self.device_conn_type = self.fritz_status.connection_service
            try:
                self.device_is_router = self.fritz_status.has_wan_enabled
            except FritzActionError:
                LOGGER.debug("assume that device has no wan enabled", exc_info=True)
                self.device_is_router = False

        self.has_call_deflections = "X_AVM-DE_OnTel1" in self.connection.services

        # Some firmwares advertise the guest Wi-Fi service but reject every call to it
        try:
            self.fritz_guest_wifi.get_info()
        except FritzConnectionException as ex:
            LOGGER.warning(
                "Guest Wi-Fi of %s is not accessible, skipping guest Wi-Fi entities: %s",
                self.host,
                ex,
            )
        else:
            self.has_guest_wifi = True

    async def async_register_entity_updates(
        self, key: str, update_fn: Callable[[FritzStatus, StateType], Any]
    ) -> Callable[[], None]:
        """Register an entity to be updated by coordinator."""

        def unregister_entity_updates() -> None:
            """Unregister an entity to be updated by coordinator."""
            if key in self._entity_update_functions:
                LOGGER.debug("unregister entity %s from updates", key)
                self._entity_update_functions.pop(key)

        if key not in self._entity_update_functions:
            LOGGER.debug("register entity %s for updates", key)
            self._entity_update_functions[key] = update_fn
            if self.fritz_status:
                self.data["entity_states"][
                    key
                ] = await self.hass.async_add_executor_job(
                    update_fn, self.fritz_status, self.data["entity_states"].get(key)
                )
        return unregister_entity_updates

    async def async_register_wifi_network(self, index: int) -> Callable[[], None]:
        """Register a Wi-Fi network to be updated by coordinator."""

        def unregister_wifi_network() -> None:
            """Unregister a Wi-Fi network from coordinator updates."""
            self._wifi_network_indexes.discard(index)
            self.data["wifi_networks"].pop(index, None)

        self._wifi_network_indexes.add(index)
        self.data["wifi_networks"][index] = await self.hass.async_add_executor_job(
            self._get_wifi_network, index
        )
        return unregister_wifi_network

    def _get_wifi_network(self, index: int) -> dict[str, Any]:
        """Get a Wi-Fi network configuration."""
        return self.connection.call_action(f"WLANConfiguration{index}", "GetInfo")

    def _wifi_networks_update(self) -> dict[int, dict[str, Any]]:
        """Update registered Wi-Fi networks."""
        return {
            index: self._get_wifi_network(index) for index in self._wifi_network_indexes
        }

    async def async_register_guest_wifi(self) -> Callable[[], None]:
        """Register the guest Wi-Fi to be updated by coordinator."""

        def unregister_guest_wifi() -> None:
            """Unregister the guest Wi-Fi from coordinator updates."""
            self._guest_wifi_registered = False
            self.data["guest_wifi"] = None

        self._guest_wifi_registered = True
        self.data["guest_wifi"] = await self.hass.async_add_executor_job(
            self._guest_wifi_update
        )
        return unregister_guest_wifi

    def _guest_wifi_update(self) -> int | None:
        """Return a fingerprint of the guest Wi-Fi QR code content."""
        if not self._guest_wifi_registered:
            return None
        # Hashed so the password doesn't end up in coordinator data or logs
        return hash(
            (
                self.fritz_guest_wifi.ssid,
                self.fritz_guest_wifi.beacontype,
                self.fritz_guest_wifi.is_hidden,
                self.fritz_guest_wifi.get_password(),
            )
        )

    async def async_register_port_mapping(self, index: int) -> Callable[[], None]:
        """Register a port mapping to be updated by coordinator."""

        def unregister_port_mapping() -> None:
            """Unregister a port mapping from coordinator updates."""
            self._port_mapping_indexes.discard(index)
            self.data["port_mappings"].pop(index, None)

        self._port_mapping_indexes.add(index)
        self.data["port_mappings"][index] = await self.hass.async_add_executor_job(
            self._get_port_mapping, index
        )
        return unregister_port_mapping

    def _get_port_mapping(self, index: int) -> dict[str, Any]:
        """Get a port mapping entry."""
        return self.connection.call_action(
            f"{self.device_conn_type}1",
            "GetGenericPortMappingEntry",
            NewPortMappingIndex=index,
        )

    def _port_mappings_update(self) -> dict[int, dict[str, Any]]:
        """Update registered port mappings."""
        return {
            index: self._get_port_mapping(index) for index in self._port_mapping_indexes
        }

    def _registered_entities_update(
        self,
    ) -> tuple[dict[int, dict[str, Any]], int | None, dict[int, dict[str, Any]]]:
        """Update registered Wi-Fi networks, guest Wi-Fi and port mappings."""
        return (
            self._wifi_networks_update(),
            self._guest_wifi_update(),
            self._port_mappings_update(),
        )

    def _entity_states_update(self) -> dict:
        """Run registered entity update calls."""
        entity_states = {}
        for key in list(self._entity_update_functions):
            if (update_fn := self._entity_update_functions.get(key)) is not None:
                LOGGER.debug("update entity %s", key)
                entity_states[key] = update_fn(
                    self.fritz_status, self.data["entity_states"].get(key)
                )
        return entity_states

    @override
    async def _async_update_data(self) -> UpdateCoordinatorDataType:
        """Update FritzboxTools data."""
        entity_data: UpdateCoordinatorDataType = {
            "call_deflections": {},
            "entity_states": {},
            "wifi_networks": {},
            "guest_wifi": None,
            "port_mappings": {},
        }
        self.connection.clear_cache()
        self.hosts = None
        try:
            await self.async_update_device_info()

            if self.device_discovery_enabled:
                await self.async_scan_devices()

            entity_data["entity_states"] = await self.hass.async_add_executor_job(
                self._entity_states_update
            )

            if self.has_call_deflections:
                entity_data[
                    "call_deflections"
                ] = await self.async_update_call_deflections()

            (
                entity_data["wifi_networks"],
                entity_data["guest_wifi"],
                entity_data["port_mappings"],
            ) = await self.hass.async_add_executor_job(self._registered_entities_update)
        except FRITZ_EXCEPTIONS as ex:
            LOGGER.debug(
                "Reload %s due to error '%s' to ensure proper re-login",
                self.config_entry.title,
                ex,
            )
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(ex)},
            ) from ex

        LOGGER.debug("entity_data: %s", entity_data)

        await self.async_trigger_cleanup()

        return entity_data

    @property
    def unique_id(self) -> str:
        """Return unique id."""
        if not self._unique_id:
            raise ClassSetupMissing
        return self._unique_id

    @property
    def model(self) -> str:
        """Return device model."""
        if not self._model:
            raise ClassSetupMissing
        return self._model

    @property
    def current_firmware(self) -> str:
        """Return current SW version."""
        if not self._current_firmware:
            raise ClassSetupMissing
        return self._current_firmware

    @property
    def latest_firmware(self) -> str | None:
        """Return latest SW version."""
        return self._latest_firmware

    @property
    def update_available(self) -> bool:
        """Return if new SW version is available."""
        return self._update_available

    @property
    def release_url(self) -> str | None:
        """Return the info URL for latest firmware."""
        return self._release_url

    @property
    def hosts_attributes_raw(self) -> JsonArrayType | None:
        """Return the hosts attributes, as received from the device."""
        return self._hosts_attributes_raw

    @property
    def mesh_topology_raw(self) -> JsonObjectType | None:
        """Return mesh topology, as received from the device."""
        return self._mesh_topology_raw

    @property
    def mac(self) -> str:
        """Return device Mac address."""
        if not self._unique_id:
            raise ClassSetupMissing
        # Unique ID is the serial number of the device
        # which is the MAC of the device without the colons
        return dr.format_mac(self._unique_id)

    @property
    def devices(self) -> dict[str, FritzDevice]:
        """Return devices."""
        return self._devices

    @property
    def profile_coordinator(self) -> FritzProfileCoordinator | None:
        """Return the optional REST access profile coordinator."""
        return self._profile_coordinator

    @property
    def profiles(self) -> dict[str, str]:
        """Return profile UID to name mapping."""
        if self._profile_coordinator is None:
            return {}
        return self._profile_coordinator.data["profiles"]

    @property
    def device_profiles(self) -> dict[str, str]:
        """Return MAC to profile UID mapping."""
        if self._profile_coordinator is None:
            return {}
        return self._profile_coordinator.data["mac_to_profile"]

    @property
    def device_landevice(self) -> dict[str, str]:
        """Return MAC to landeviceUID mapping."""
        if self._profile_coordinator is None:
            return {}
        return self._profile_coordinator.data["mac_to_landevice"]

    @property
    def guest_wlan_macs(self) -> set[str]:
        """Return MAC addresses of devices on guest network."""
        rest_guests = (
            self._profile_coordinator.data["guest_macs"]
            if self._profile_coordinator is not None
            else set()
        )
        return self._guest_wlan_macs | rest_guests

    def get_device_profile_name(self, mac: str) -> str | None:
        """Return the effective profile name for a device MAC."""
        formatted_mac = dr.format_mac(mac)
        is_guest = formatted_mac in self.guest_wlan_macs
        profile_id = self.device_profiles.get(formatted_mac)
        if profile_id is None or (is_guest and profile_id == DEFAULT_PROFILE_UID):
            if is_guest and self.profiles:
                return self.profiles.get(
                    GUEST_PROFILE_UID, DEFAULT_PROFILE_NAMES[GUEST_PROFILE_UID]
                )
            return None
        return self.profiles.get(profile_id)

    @property
    def profiles_supported(self) -> bool:
        """Return whether the FRITZ!Box supports the profile REST API."""
        return (
            self._profile_coordinator is not None
            and self._profile_coordinator.profiles_supported
        )

    @property
    def signal_device_new(self) -> str:
        """Event specific per FRITZ!Box entry to signal new device."""
        return f"{DOMAIN}-device-new-{self._unique_id}"

    @property
    def signal_device_update(self) -> str:
        """Event specific per FRITZ!Box entry to signal updates in devices."""
        return f"{DOMAIN}-device-update-{self._unique_id}"

    async def _async_get_wan_access(self, ip_address: str) -> bool | None:
        """Get WAN access rule for given IP address."""
        try:
            wan_access = await self.hass.async_add_executor_job(
                partial(
                    self.connection.call_action,
                    "X_AVM-DE_HostFilter:1",
                    "GetWANAccessByIP",
                    NewIPv4Address=ip_address,
                )
            )
            return not wan_access.get("NewDisallow")
        except FRITZ_EXCEPTIONS as ex:
            LOGGER.debug(
                (
                    "could not get WAN access rule for client device with IP '%s',"
                    " error: %s"
                ),
                ip_address,
                ex,
            )
            return None

    def _get_hosts(self) -> tuple[list[HostAttributes] | None, list[HostInfo]]:
        """Retrieve the hosts attributes, or the hosts info if they are unsupported."""
        try:
            return (
                cast(list[HostAttributes], self.fritz_hosts.get_hosts_attributes()),
                [],
            )
        except FritzActionError:
            return None, cast(list[HostInfo], self.fritz_hosts.get_hosts_info())

    async def _async_update_hosts_info(self) -> dict[str, Device]:
        """Retrieve latest hosts information from the FRITZ!Box."""
        try:
            hosts_attributes, hosts_info = await self.hass.async_add_executor_job(
                self._get_hosts
            )
        except Exception as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="error_refresh_hosts_info",
            ) from ex
        if hosts_attributes is not None:
            self._hosts_attributes_raw = cast(JsonArrayType, hosts_attributes)

        hosts: dict[str, Device] = {}
        self._guest_wlan_macs.clear()
        if hosts_attributes:
            for attributes in hosts_attributes:
                if not attributes.get("MACAddress"):
                    continue

                wan_access_result = None
                if (wan_access := attributes.get("X_AVM-DE_WANAccess")) is not None:
                    # wan_access can be "granted", "denied", "unknown" or "error"
                    if "granted" in wan_access:
                        wan_access_result = True
                    elif "denied" in wan_access:
                        wan_access_result = False

                # Track devices on guest WLAN (auto-assigned "Gast" profile)
                if attributes.get("X_AVM-DE_Guest"):
                    self._guest_wlan_macs.add(dr.format_mac(attributes["MACAddress"]))

                hosts[attributes["MACAddress"]] = Device(
                    name=attributes["HostName"],
                    connected=attributes["Active"],
                    connected_to="",
                    connection_type="",
                    ip_address=attributes["IPAddress"],
                    ssid=None,
                    wan_access=wan_access_result,
                )
        else:
            for info in hosts_info:
                if not info.get("mac"):
                    continue

                if info["ip"]:
                    wan_access_result = await self._async_get_wan_access(info["ip"])
                else:
                    wan_access_result = None

                hosts[info["mac"]] = Device(
                    name=info["name"],
                    connected=info["status"],
                    connected_to="",
                    connection_type="",
                    ip_address=info["ip"],
                    ssid=None,
                    wan_access=wan_access_result,
                )
        return hosts

    def _update_device_info(self) -> tuple[str | None, bool, str | None, str | None]:
        """Retrieve latest device information from the FRITZ!Box."""
        info = self.connection.call_action("UserInterface1", "GetInfo")
        version = normalize_version(info.get("NewX_AVM-DE_Version"))
        release_url = info.get("NewX_AVM-DE_InfoURL")
        device_info = self.connection.call_action("DeviceInfo1", "GetInfo")
        installed = normalize_version(device_info.get("NewSoftwareVersion"))
        return installed, bool(version), version, release_url

    async def _async_update_device_info(
        self,
    ) -> tuple[str | None, bool, str | None, str | None]:
        """Retrieve latest device information from the FRITZ!Box."""
        return await self.hass.async_add_executor_job(self._update_device_info)

    async def async_update_call_deflections(
        self,
    ) -> dict[int, dict[str, Any]]:
        """Call GetDeflections action from X_AVM-DE_OnTel service."""
        raw_data = await self.hass.async_add_executor_job(
            partial(self.connection.call_action, "X_AVM-DE_OnTel1", "GetDeflections")
        )
        if not raw_data:
            return {}

        xml_data = xmltodict.parse(raw_data["NewDeflectionList"])
        if xml_data.get("List") and (items := xml_data["List"].get("Item")) is not None:
            if not isinstance(items, list):
                items = [items]
            return {int(item["DeflectionId"]): item for item in items}
        return {}

    def manage_device_info(
        self, dev_info: Device, dev_mac: str, consider_home: float
    ) -> bool:
        """Update device lists and return if device is new."""
        LOGGER.debug("Client dev_info: %s", dev_info)

        device_registry = dr.async_get(self.hass)

        if dev_mac in self._devices:
            device = self._devices[dev_mac]
            previous_firmware = device.firmware_version
            device.update(dev_info, consider_home)
            if device.firmware_version != previous_firmware and (
                device_entry := device_registry.async_get_device_by_connection(
                    (CONNECTION_NETWORK_MAC, dr.format_mac(dev_mac)),
                    self.config_entry.entry_id,
                )
            ):
                device_registry.async_update_device(
                    device_entry.id, sw_version=device.firmware_version
                )
            return False

        device = FritzDevice(dev_mac, dev_info, consider_home)
        self._devices[dev_mac] = device

        # manually register device entry for new connected device
        device_registry.async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            connections={(CONNECTION_NETWORK_MAC, dev_mac)},
            manufacturer=dev_info.manufacturer or "FRITZ!",
            model=dev_info.model or "FRITZ!Box Tracked device",
            sw_version=dev_info.firmware_version,
            name=device.hostname,
            via_device_id=dr.async_get_device_id_by_identifier(
                self.hass,
                (DOMAIN, self.unique_id),
                config_entry_id=self.config_entry.entry_id,
            ),
        )
        return True

    async def async_send_signal_device_update(self, new_device: bool) -> None:
        """Signal device data updated."""
        async_dispatcher_send(self.hass, self.signal_device_update)
        if new_device:
            async_dispatcher_send(self.hass, self.signal_device_new)

    async def async_update_device_info(self, now: datetime | None = None) -> None:
        """Update own device information."""

        LOGGER.debug("Checking host info for FRITZ!Box device %s", self.host)
        (
            installed_firmware,
            self._update_available,
            self._latest_firmware,
            self._release_url,
        ) = await self._async_update_device_info()
        if installed_firmware and installed_firmware != self._current_firmware:
            self._current_firmware = installed_firmware
            device_registry = dr.async_get(self.hass)
            device = device_registry.async_get_device_by_identifier(
                (DOMAIN, self.unique_id), self.config_entry.entry_id
            )
            if device is not None:
                device_registry.async_update_device(
                    device.id, sw_version=installed_firmware
                )

    async def async_scan_devices(self, now: datetime | None = None) -> None:
        """Scan for new network devices."""

        LOGGER.debug("Checking devices for FRITZ!Box device %s", self.host)
        _default_consider_home = DEFAULT_CONSIDER_HOME.total_seconds()
        if self._options:
            consider_home = self._options.get(
                CONF_CONSIDER_HOME, _default_consider_home
            )
        else:
            consider_home = _default_consider_home

        new_device = False
        self._mesh_topology_raw = None
        self._hosts_attributes_raw = None

        if not self.fritz_status.device_has_mesh_support or (
            self._options
            and self._options.get(CONF_OLD_DISCOVERY, DEFAULT_CONF_OLD_DISCOVERY)
        ):
            self.hosts = await self._async_update_hosts_info()
            LOGGER.debug(
                "Using old hosts discovery method. (Mesh not supported or user option)"
            )
            self.mesh_role = MeshRoles.NONE
            for mac, info in self.hosts.items():
                # The box lists its own LAN MAC in the Hosts table; skip it so it
                # is not tracked as a child of itself, as the mesh path does.
                if dr.format_mac(mac) == self.mac:
                    continue
                if self.manage_device_info(info, mac, consider_home):
                    new_device = True
            await self.async_send_signal_device_update(new_device)
            return

        try:
            if not (
                topology := await self.hass.async_add_executor_job(
                    self.fritz_hosts.get_mesh_topology
                )
            ) or not isinstance(topology, dict):
                raise Exception("Mesh supported but empty topology reported")  # noqa: TRY002
            self._mesh_topology_raw = cast(JsonObjectType, topology)
        except FritzActionError:
            self.mesh_role = MeshRoles.SLAVE
            # Avoid duplicating device trackers
            return

        mesh_intf = {}
        self.hosts = await self._async_update_hosts_info()
        # first get all meshed devices
        for node in topology.get("nodes", []):
            if not node["is_meshed"]:
                continue

            for interf in node["node_interfaces"]:
                int_mac = interf["mac_address"]
                mesh_intf[interf["uid"]] = Interface(
                    device=node["device_name"],
                    mac=int_mac,
                    op_mode=interf.get("op_mode", ""),
                    ssid=interf.get("ssid", ""),
                    type=interf["type"],
                )

                if interf["type"].lower() == "wlan" and interf[
                    "name"
                ].lower().startswith("uplink"):
                    self.mesh_wifi_uplink = True

                if dr.format_mac(int_mac) == self.mac:
                    self.mesh_role = MeshRoles(node["mesh_role"])

                elif dev_info := self.hosts.get(int_mac):
                    dev_info.manufacturer = node["device_manufacturer"] or None
                    dev_info.model = node["device_model"] or None
                    dev_info.firmware_version = normalize_version(
                        node["device_firmware_version"] or None
                    )
                    if self.manage_device_info(dev_info, int_mac, consider_home):
                        new_device = True

        # second get all client devices
        for node in topology.get("nodes", []):
            if node["is_meshed"]:
                continue

            for interf in node["node_interfaces"]:
                dev_mac = interf["mac_address"]

                if dev_mac not in self.hosts:
                    continue

                dev_info = self.hosts[dev_mac]

                for link in interf["node_links"]:
                    if link.get("state") != "CONNECTED":
                        continue  # ignore orphan node links

                    intf = mesh_intf.get(link["node_interface_1_uid"])
                    if intf is not None:
                        if intf["op_mode"] == "AP_GUEST":
                            dev_info.wan_access = None

                        dev_info.connected_to = intf["device"]
                        dev_info.connection_type = intf["type"]
                        dev_info.ssid = intf.get("ssid")
                        dev_info.link_info = LinkInfo.from_node_link(link)

                if self.manage_device_info(dev_info, dev_mac, consider_home):
                    new_device = True

        await self.async_send_signal_device_update(new_device)

    async def async_trigger_firmware_update(self) -> bool:
        """Trigger firmware update."""
        results = await self.hass.async_add_executor_job(
            self.connection.call_action, "UserInterface:1", "X_AVM-DE_DoUpdate"
        )
        return cast(bool, results["NewX_AVM-DE_UpdateState"])

    async def async_trigger_reboot(self) -> None:
        """Trigger device reboot."""
        await self.hass.async_add_executor_job(self.connection.reboot)

    async def async_trigger_reconnect(self) -> None:
        """Trigger device reconnect."""
        try:
            await self.hass.async_add_executor_job(
                self.connection.call_action,
                f"{self.device_conn_type}1",
                "ForceTermination",
            )
        except FritzConnectionException as ex:
            # ignore UPnPError:
            # errorCode: 707
            # errorDescription: DisconnectInProgress
            if "disconnectinprogress" not in str(ex).lower():
                raise

    async def async_trigger_set_guest_password(
        self, password: str | None, length: int
    ) -> None:
        """Trigger service to set a new guest wifi password."""
        await self.hass.async_add_executor_job(
            self.fritz_guest_wifi.set_password, password, length
        )

    async def async_trigger_dial(self, number: str, max_ring_seconds: int) -> None:
        """Trigger service to dial a number."""
        try:
            await self.hass.async_add_executor_job(self.fritz_call.dial, number)
            await asyncio.sleep(max_ring_seconds)
        finally:
            await self.hass.async_add_executor_job(self.fritz_call.hangup)

    async def async_trigger_cleanup(self) -> None:
        """Trigger device trackers cleanup."""
        LOGGER.debug("Device tracker cleanup triggered")
        device_hosts = {self.mac: Device(True, "", "", "", "", None)}
        if self.device_discovery_enabled:
            if self.hosts is None:
                # Hosts were not fetched in this update, so clients can't be judged stale
                return
            device_hosts.update(self.hosts)
        entity_reg: er.EntityRegistry = er.async_get(self.hass)
        config_entry = self.config_entry

        entities: list[er.RegistryEntry] = er.async_entries_for_config_entry(
            entity_reg, config_entry.entry_id
        )
        # Legacy guest Wi-Fi image unique_ids are lowercase until migrated on platform setup
        box_prefix = self.unique_id.lower()
        for entity in entities:
            if entity.unique_id.lower().startswith(box_prefix):
                continue
            entry_mac = entity.unique_id.split("_")[0]
            # The box lists its own MAC in the Hosts table, but never tracks itself
            if entry_mac not in device_hosts or dr.format_mac(entry_mac) == self.mac:
                LOGGER.debug("Removing orphan entity entry %s", entity.entity_id)
                entity_reg.async_remove(entity.entity_id)

        # Forget devices the FRITZ!Box dropped, so they count as new if they return
        for mac in self._devices.keys() - device_hosts.keys():
            self._devices.pop(mac)

        device_reg = dr.async_get(self.hass)
        valid_connections = {
            (CONNECTION_NETWORK_MAC, dr.format_mac(mac)) for mac in device_hosts
        }
        for device in dr.async_entries_for_config_entry(
            device_reg, config_entry.entry_id
        ):
            if not any(con in device.connections for con in valid_connections):
                LOGGER.debug("Removing obsolete device entry %s", device.name)
                device_reg.async_remove_device(device.id)

        fritz_data = self.hass.data[FRITZ_DATA_KEY]

        link_sensors = fritz_data.link_sensors.get(self.unique_id, {})
        for mac in link_sensors.copy():
            if mac in device_hosts:
                continue
            LOGGER.debug("Removing orphan mac address %s from link sensors", mac)
            link_sensors.pop(mac)

        tracked = fritz_data.tracked.get(self.unique_id, set())
        for mac in tracked.copy():
            if mac in device_hosts:
                continue
            LOGGER.debug("Removing orphan mac address %s from device trackers", mac)
            tracked.remove(mac)

        profile_switches = fritz_data.profile_switches.get(self.unique_id, set())
        for mac in profile_switches.copy():
            if mac in device_hosts:
                continue
            LOGGER.debug("Removing orphan mac address %s from profile switches", mac)
            profile_switches.remove(mac)

        profile_selects = fritz_data.profile_selects.get(self.unique_id, set())
        for mac in profile_selects.copy():
            if mac in device_hosts:
                continue
            LOGGER.debug("Removing orphan mac address %s from profile selects", mac)
            profile_selects.remove(mac)

        wol_buttons = fritz_data.wol_buttons.get(self.unique_id, set())
        for mac in wol_buttons.copy():
            if mac in device_hosts:
                continue
            LOGGER.debug("Removing orphan mac address %s from WOL buttons", mac)
            wol_buttons.remove(mac)


class AvmWrapper(FritzBoxTools):
    """Setup AVM wrapper for API calls."""

    async def _async_service_call(
        self,
        service_name: str,
        service_suffix: str,
        action_name: str,
        **kwargs: Any,
    ) -> dict:
        """Return service details."""

        if self.hass.is_stopping:
            ha_is_stopping(f"{service_name}/{action_name}")
            return {}

        if f"{service_name}{service_suffix}" not in self.connection.services:
            return {}

        try:
            result: dict = await self.hass.async_add_executor_job(
                partial(
                    self.connection.call_action,
                    f"{service_name}:{service_suffix}",
                    action_name,
                    **kwargs,
                )
            )
        except FRITZ_AUTH_EXCEPTIONS:
            LOGGER.exception(
                "Authorization Error: Please check the provided credentials and"
                " verify that you can log into the web interface"
            )
            return {}
        except FRITZ_EXCEPTIONS:
            LOGGER.exception(
                "Service/Action Error: cannot execute service %s with action %s",
                service_name,
                action_name,
            )
            return {}
        return result

    async def async_get_upnp_configuration(self) -> dict[str, Any]:
        """Call X_AVM-DE_UPnP service."""

        return await self._async_service_call("X_AVM-DE_UPnP", "1", "GetInfo")

    async def async_get_wan_link_properties(self) -> dict[str, Any]:
        """Call WANCommonInterfaceConfig service."""

        return await self._async_service_call(
            "WANCommonInterfaceConfig",
            "1",
            "GetCommonLinkProperties",
        )

    async def async_ipv6_active(self) -> bool:
        """Check ip an ipv6 is active on the WAn interface."""

        def wrap_external_ipv6() -> str:
            return str(self.fritz_status.external_ipv6)

        if not self.device_is_router:
            return False

        return bool(await self.hass.async_add_executor_job(wrap_external_ipv6))

    async def async_addon_infos_supported(self) -> bool:
        """Check if the WAN interface provides transmission rate and traffic data."""

        if not self.device_is_router:
            return False

        try:
            await self.hass.async_add_executor_job(
                partial(self.connection.call_action, "WANCommonIFC1", "GetAddonInfos")
            )
        except FritzConnectionException:
            LOGGER.debug(
                "Transmission rate and traffic data not supported by the device"
            )
            return False
        return True

    async def async_get_connection_info(self) -> ConnectionInfo:
        """Return ConnectionInfo data."""

        link_properties = await self.async_get_wan_link_properties()
        connection_info = ConnectionInfo(
            connection=link_properties.get("NewWANAccessType", "").lower(),
            mesh_role=self.mesh_role,
            wan_enabled=self.device_is_router,
            ipv6_active=await self.async_ipv6_active(),
            addon_infos_supported=await self.async_addon_infos_supported(),
        )
        LOGGER.debug(
            "ConnectionInfo for FritzBox %s: %s",
            self.host,
            connection_info,
        )
        return connection_info

    async def async_get_num_port_mapping(self, con_type: str) -> dict[str, Any]:
        """Call GetPortMappingNumberOfEntries action."""

        return await self._async_service_call(
            con_type, "1", "GetPortMappingNumberOfEntries"
        )

    async def async_get_port_mapping(self, con_type: str, index: int) -> dict[str, Any]:
        """Call GetGenericPortMappingEntry action."""

        return await self._async_service_call(
            con_type, "1", "GetGenericPortMappingEntry", NewPortMappingIndex=index
        )

    async def async_get_wlan_configuration(self, index: int) -> dict[str, Any]:
        """Call WLANConfiguration service."""

        return await self._async_service_call(
            "WLANConfiguration", str(index), "GetInfo"
        )

    async def async_set_wlan_configuration(
        self, index: int, turn_on: bool
    ) -> dict[str, Any]:
        """Call SetEnable action from WLANConfiguration service."""

        return await self._async_service_call(
            "WLANConfiguration",
            str(index),
            "SetEnable",
            NewEnable="1" if turn_on else "0",
        )

    async def async_set_deflection_enable(
        self, index: int, turn_on: bool
    ) -> dict[str, Any]:
        """Call SetDeflectionEnable service."""

        return await self._async_service_call(
            "X_AVM-DE_OnTel",
            "1",
            "SetDeflectionEnable",
            NewDeflectionId=index,
            NewEnable="1" if turn_on else "0",
        )

    async def async_add_port_mapping(
        self, con_type: str, port_mapping: Any
    ) -> dict[str, Any]:
        """Call AddPortMapping service."""

        return await self._async_service_call(
            con_type,
            "1",
            "AddPortMapping",
            **port_mapping,
        )

    async def async_set_allow_wan_access(
        self, ip_address: str, turn_on: bool
    ) -> dict[str, Any]:
        """Call X_AVM-DE_HostFilter service."""

        return await self._async_service_call(
            "X_AVM-DE_HostFilter",
            "1",
            "DisallowWANAccessByIP",
            NewIPv4Address=ip_address,
            NewDisallow="0" if turn_on else "1",
        )

    async def async_get_current_user_rights(self) -> dict[str, Any]:
        """Call X_AVM-DE_GetCurrentUser service."""

        if "LANConfigSecurity1" not in self.connection.services:
            return {}

        result = await self._async_service_call(
            "LANConfigSecurity",
            "1",
            "X_AVM-DE_GetCurrentUser",
        )

        user_rights = xmltodict.parse(result["NewX_AVM-DE_CurrentUserRights"])["rights"]

        return {
            k: user_rights["access"][idx] for idx, k in enumerate(user_rights["path"])
        }

    async def async_wake_on_lan(self, mac_address: str) -> dict[str, Any]:
        """Call X_AVM-DE_WakeOnLANByMACAddress service."""

        return await self._async_service_call(
            "Hosts",
            "1",
            "X_AVM-DE_WakeOnLANByMACAddress",
            NewMACAddress=mac_address,
        )

    async def async_get_firmware_extra_infos(self) -> dict[str, Any]:
        """Return extra infos for firmware."""
        return await self._async_service_call("UserInterface", "1", "X_AVM-DE_GetInfo")

    async def async_get_device_uptime_hours(self) -> int:
        """Get device uptime in hours."""

        def _get_uptime_hours() -> int:
            return int(self.fritz_status.device_uptime // 3600)

        return await self.hass.async_add_executor_job(_get_uptime_hours)
